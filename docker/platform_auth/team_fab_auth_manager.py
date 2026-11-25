"""Team-aware FAB auth manager for Airflow 3.4 multi-team mode.

EXPERIMENTAL. FabAuthManager (fab provider 3.10.x) does not implement the multi-team hooks:
BaseAuthManager.is_authorized_team raises NotImplementedError, and FAB ignores the team_name
carried by Dag/Connection/Variable/Pool details. This subclass adds team scoping on top of
FAB's normal permission checks, modelled on SimpleAuthManager._is_authorized (3.4.0):
a resource that belongs to a team is only visible to members of that team (or Admin).

Team membership = FAB roles named "team__<team_env>". Those roles are assigned at login from
Entra ID group claims through AUTH_ROLES_MAPPING (see helm/webserver_config.py), and created
by the bootstrap Job. The set of teams comes from AIRFLOW_PLATFORM_TEAM_ENVS (rendered from
config/teams.yaml).

Verified against: apache-airflow 3.4.0, apache-airflow-providers-fab 3.10.2.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from airflow.providers.fab.auth_manager.fab_auth_manager import FabAuthManager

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

logger = logging.getLogger(__name__)

TEAM_ROLE_PREFIX = "team__"
ADMIN_ROLE = "Admin"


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
        return self._team_allowed(user, team_name) and super().is_authorized_connection(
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
        return self._team_allowed(user, team_name) and super().is_authorized_variable(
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
        return self._team_allowed(user, team_name) and super().is_authorized_pool(
            method=method, user=user, details=details
        )

    def is_authorized_view(
        self, *, access_view: AccessView, user: User, team_name: str | None = None
    ) -> bool:
        # Accepting team_name makes BaseAuthManager.authorize_view treat this manager as team-aware.
        return self._team_allowed(user, team_name) and super().is_authorized_view(
            access_view=access_view, user=user, team_name=team_name
        )
