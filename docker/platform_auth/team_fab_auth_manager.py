"""Team-aware FAB auth manager for Airflow 3.4 multi-team mode.

EXPERIMENTAL. FabAuthManager (fab provider 3.10.x) does not implement the multi-team hooks:
BaseAuthManager.is_authorized_team raises NotImplementedError, and FAB ignores the team_name
carried by Dag/Connection/Variable/Pool details. This subclass adds team scoping on top of
FAB's normal permission checks, modelled on SimpleAuthManager._is_authorized (3.4.0):
a resource that belongs to a team is only visible to members of that team (or Admin).
It also narrows FAB's get_authorized_* list answers by team, and limits writes to team-less
(platform) Connections/Variables/Pools to Admin.

Team membership = FAB roles named "team__<team_env>". Those roles are assigned at login from
Entra ID group claims through AUTH_ROLES_MAPPING (see helm/webserver_config.py), and created
by the bootstrap Job. The set of teams comes from AIRFLOW_PLATFORM_TEAM_ENVS (rendered from
config/teams.yaml).

Verified against: apache-airflow 3.4.0, apache-airflow-providers-fab 3.10.2.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from typing import TYPE_CHECKING

from airflow.models import Connection, DagModel, Pool, Variable
from airflow.models.dagbundle import DagBundleModel
from airflow.models.team import dag_bundle_team_association_table
from airflow.providers.fab.auth_manager.fab_auth_manager import FabAuthManager
from airflow.utils.session import NEW_SESSION, provide_session
from sqlalchemy import select

if TYPE_CHECKING:
    from airflow.api_fastapi.auth.managers.base_auth_manager import ResourceMethod
    from airflow.api_fastapi.auth.managers.models.resource_details import (
        AccessView,
        ConnectionDetails,
        DagAccessEntity,
        DagDetails,
        PoolDetails,
        TeamDetails,
        VariableDetails,
    )
    from airflow.providers.fab.auth_manager.models import User
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TEAM_ROLE_PREFIX = "team__"
ADMIN_ROLE = "Admin"
READ_METHODS = frozenset({"GET"})


class TeamAwareFabAuthManager(FabAuthManager):
    """FabAuthManager plus team membership checks for multi-team mode."""

    # --- team membership -------------------------------------------------------------------

    @staticmethod
    def _role_names(user: User) -> set[str]:
        return {role.name for role in (getattr(user, "roles", None) or [])}

    def _user_teams(self, user: User) -> set[str]:
        return {
            name.removeprefix(TEAM_ROLE_PREFIX)
            for name in self._role_names(user)
            if name.startswith(TEAM_ROLE_PREFIX)
        }

    def _is_admin(self, user: User) -> bool:
        return ADMIN_ROLE in self._role_names(user)

    def _team_allowed(self, user: User, team_name: str | None) -> bool:
        # Resources without a team are global (platform-owned) and fall through to FAB perms.
        if not team_name or self._is_admin(user):
            return True
        allowed = team_name in self._user_teams(user)
        if not allowed:
            logger.debug("team denied user=%s team=%s", getattr(user, "username", "?"), team_name)
        return allowed

    def _object_allowed(self, user: User, method: str, team_name: str | None) -> bool:
        """Team check for Connections/Variables/Pools.

        Team-less rows are platform objects visible to everyone, so only Admin may create,
        change or delete them; otherwise any Op could publish a global connection to all teams.
        """
        if not team_name and method not in READ_METHODS:
            return self._is_admin(user)
        return self._team_allowed(user, team_name)

    def _filter_by_team(self, user: User, names: set[str], rows) -> set[str]:
        """Keep names whose every owning team is visible to the user (rows: (name, team_name))."""
        if self._is_admin(user):
            return names
        teams_by_name: dict[str, set[str | None]] = defaultdict(set)
        for name, team_name in rows:
            teams_by_name[name].add(team_name)
        return {n for n in names if all(self._team_allowed(user, t) for t in teams_by_name.get(n, {None}))}

    def _get_teams(self) -> set[str]:
        raw = os.environ.get("AIRFLOW_PLATFORM_TEAM_ENVS", "")
        return {t.strip() for t in raw.split(",") if t.strip()}

    def is_authorized_team(
        self,
        *,
        method: ResourceMethod,
        user: User,
        details: TeamDetails | None = None,
    ) -> bool:
        if not details:
            return False
        return self._team_allowed(user, details.name)

    # --- team-scoped resources: FAB permission AND team membership --------------------------

    def is_authorized_dag(
        self,
        *,
        method: ResourceMethod,
        user: User,
        access_entity: DagAccessEntity | None = None,
        details: DagDetails | None = None,
    ) -> bool:
        team_name = details.team_name if details else None
        return self._team_allowed(user, team_name) and super().is_authorized_dag(
            method=method, user=user, access_entity=access_entity, details=details
        )

    def is_authorized_connection(
        self,
        *,
        method: ResourceMethod,
        user: User,
        details: ConnectionDetails | None = None,
    ) -> bool:
        team_name = details.team_name if details else None
        return self._object_allowed(user, method, team_name) and super().is_authorized_connection(
            method=method, user=user, details=details
        )

    def is_authorized_variable(
        self,
        *,
        method: ResourceMethod,
        user: User,
        details: VariableDetails | None = None,
    ) -> bool:
        team_name = details.team_name if details else None
        return self._object_allowed(user, method, team_name) and super().is_authorized_variable(
            method=method, user=user, details=details
        )

    def is_authorized_pool(
        self,
        *,
        method: ResourceMethod,
        user: User,
        details: PoolDetails | None = None,
    ) -> bool:
        team_name = details.team_name if details else None
        return self._object_allowed(user, method, team_name) and super().is_authorized_pool(
            method=method, user=user, details=details
        )

    def is_authorized_view(
        self, *, access_view: AccessView, user: User, team_name: str | None = None
    ) -> bool:
        # Accepting team_name makes BaseAuthManager.authorize_view treat this manager as team-aware.
        return self._team_allowed(user, team_name) and super().is_authorized_view(
            access_view=access_view, user=user, team_name=team_name
        )

    # --- list endpoints ---------------------------------------------------------------------
    # FAB 3.10.2 returns every Connection/Variable/Pool for these and ignores teams for DAGs,
    # so list endpoints would show other teams' names. Narrow FAB's answer by team.

    @provide_session
    def get_authorized_connections(
        self, *, user: User, method: ResourceMethod = "GET", session: Session = NEW_SESSION
    ) -> set[str]:
        names = super().get_authorized_connections(user=user, method=method, session=session)
        rows = session.execute(select(Connection.conn_id, Connection.team_name)).all()
        return self._filter_by_team(user, names, rows)

    @provide_session
    def get_authorized_variables(
        self, *, user: User, method: ResourceMethod = "GET", session: Session = NEW_SESSION
    ) -> set[str]:
        names = super().get_authorized_variables(user=user, method=method, session=session)
        rows = session.execute(select(Variable.key, Variable.team_name)).all()
        return self._filter_by_team(user, names, rows)

    @provide_session
    def get_authorized_pools(
        self, *, user: User, method: ResourceMethod = "GET", session: Session = NEW_SESSION
    ) -> set[str]:
        names = super().get_authorized_pools(user=user, method=method, session=session)
        rows = session.execute(select(Pool.pool, Pool.team_name)).all()
        return self._filter_by_team(user, names, rows)

    @provide_session
    def get_authorized_dag_ids(
        self, *, user: User, method: ResourceMethod = "GET", session: Session = NEW_SESSION
    ) -> set[str]:
        names = super().get_authorized_dag_ids(user=user, method=method, session=session)
        # Same team lookup as BaseAuthManager.get_authorized_dag_ids (3.4.0).
        stmt = (
            select(DagModel.dag_id, dag_bundle_team_association_table.c.team_name)
            .join(DagBundleModel, DagModel.bundle_name == DagBundleModel.name)
            .join(
                dag_bundle_team_association_table,
                DagBundleModel.name == dag_bundle_team_association_table.c.dag_bundle_name,
                isouter=True,
            )
        )
        return self._filter_by_team(user, names, session.execute(stmt).all())
