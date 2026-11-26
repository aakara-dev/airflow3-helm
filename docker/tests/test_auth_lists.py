"""TeamAwareFabAuthManager: team-filtered list endpoints and Admin-only platform writes.

Rows live in real Airflow 3.4 tables on in-memory SQLite. FAB's own get_authorized_dag_ids
needs a Flask app, so it is replaced by "every DAG" to isolate the team filter.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from airflow.api_fastapi.auth.managers.models.resource_details import ConnectionDetails, VariableDetails
from platform_auth.team_fab_auth_manager import TeamAwareFabAuthManager


def _user(*roles: str):
    return SimpleNamespace(username="u", roles=[SimpleNamespace(name=r) for r in roles])


CAT = _user("Op", "team__cat_dev")
ADMIN = _user("Admin")


@pytest.fixture
def am():
    return TeamAwareFabAuthManager.__new__(TeamAwareFabAuthManager)


@pytest.fixture
def session():
    from airflow.models import Connection, DagModel, Pool, Variable
    from airflow.models.dagbundle import DagBundleModel
    from airflow.models.team import Team, dag_bundle_team_association_table
    from sqlalchemy import create_engine, insert
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    for table in (
        Team.__table__,
        DagBundleModel.__table__,
        dag_bundle_team_association_table,
        DagModel.__table__,
        Variable.__table__,
        Connection.__table__,
        Pool.__table__,
    ):
        table.create(engine)
    with Session(engine) as s:
        s.add_all(
            [
                Connection(conn_id="cat_dev_db", conn_type="postgres", team_name="cat_dev"),
                Connection(conn_id="dog_uat_db", conn_type="postgres", team_name="dog_uat"),
                Connection(conn_id="wasb_default", conn_type="wasb"),
                Variable(key="cat_dev_v", val="x", team_name="cat_dev"),
                Variable(key="dog_uat_v", val="x", team_name="dog_uat"),
                Pool(pool="cat_dev_p", slots=1, team_name="cat_dev", include_deferred=False),
                Pool(pool="dog_uat_p", slots=1, team_name="dog_uat", include_deferred=False),
                Pool(pool="default_pool", slots=128, include_deferred=False),
                DagBundleModel(name="cat_dev"),
                DagBundleModel(name="dog_uat"),
                DagModel(dag_id="cat_dev_load", bundle_name="cat_dev"),
                DagModel(dag_id="dog_uat_load", bundle_name="dog_uat"),
            ]
        )
        s.flush()
        s.execute(
            insert(dag_bundle_team_association_table),
            [
                {"dag_bundle_name": "cat_dev", "team_name": "cat_dev"},
                {"dag_bundle_name": "dog_uat", "team_name": "dog_uat"},
            ],
        )
        yield s


def test_connections_filtered(am, session):
    assert am.get_authorized_connections(user=CAT, session=session) == {"cat_dev_db", "wasb_default"}
    assert am.get_authorized_connections(user=ADMIN, session=session) == {
        "cat_dev_db",
        "dog_uat_db",
        "wasb_default",
    }


def test_variables_filtered(am, session):
    assert am.get_authorized_variables(user=CAT, session=session) == {"cat_dev_v"}


def test_pools_filtered(am, session):
    assert am.get_authorized_pools(user=CAT, session=session) == {"cat_dev_p", "default_pool"}


def test_dag_ids_filtered(am, session, monkeypatch):
    from airflow.providers.fab.auth_manager.fab_auth_manager import FabAuthManager

    monkeypatch.setattr(
        FabAuthManager,
        "get_authorized_dag_ids",
        lambda self, *, user, method="GET", session: {"cat_dev_load", "dog_uat_load"},
    )
    assert am.get_authorized_dag_ids(user=CAT, session=session) == {"cat_dev_load"}
    assert am.get_authorized_dag_ids(user=ADMIN, session=session) == {"cat_dev_load", "dog_uat_load"}


def test_filter_never_widens_fab_answer(am):
    # A name FAB did not return stays hidden even if the team would allow it.
    assert am._filter_by_team(CAT, {"a"}, [("a", "cat_dev"), ("b", "cat_dev")]) == {"a"}


def test_shared_name_hidden_if_any_owner_is_foreign(am):
    assert am._filter_by_team(CAT, {"x"}, [("x", "cat_dev"), ("x", "dog_uat")]) == set()


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_platform_object_writes_admin_only(am, method):
    # Denied before FAB's own check, so no Flask app is needed for the negative case.
    assert not am.is_authorized_connection(
        method=method, user=CAT, details=ConnectionDetails(conn_id="wasb_default", team_name=None)
    )
    assert not am.is_authorized_variable(method=method, user=CAT, details=None)
    assert am._object_allowed(ADMIN, method, None)


def test_platform_object_reads_and_own_team_writes_pass_team_check(am):
    assert am._object_allowed(CAT, "GET", None)
    assert am._object_allowed(CAT, "POST", "cat_dev")
    assert not am._object_allowed(CAT, "POST", "dog_uat")
    assert not am.is_authorized_variable(
        method="GET", user=CAT, details=VariableDetails(key="dog_uat_v", team_name="dog_uat")
    )
