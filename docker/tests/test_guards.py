"""Team naming guards: parse-time pool/conn_id references and write-time ORM checks.

The ORM tests use real Airflow 3.4 models on in-memory SQLite, so the mapper listeners in
airflow_local_settings run exactly as they do against Postgres.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import airflow_local_settings as pol
import pytest
from airflow.exceptions import AirflowClusterPolicyViolation

STORAGE = "/opt/airflow/dag_bundles"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AIRFLOW_PLATFORM_TEAM_ENVS", "cat_dev,dog_uat")
    monkeypatch.setenv("AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_STORAGE_PATH", STORAGE)
    monkeypatch.delenv("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV", raising=False)
    monkeypatch.delenv("AIRFLOW_PLATFORM_CONN_IDS", raising=False)


def _dag(dag_id: str = "cat_dev_x", team_env: str = "cat_dev", **kwargs):
    from airflow.sdk import DAG

    dag = DAG(dag_id, schedule=None, start_date=datetime(2026, 1, 1), tags=["etl"], **kwargs)
    dag.fileloc = str(Path(STORAGE, team_env, "dags", "x.py"))
    return dag


def _query_operator():
    from airflow.sdk import BaseOperator

    class QueryOperator(BaseOperator):
        def __init__(self, *, conn_id: str, sql: str = "select 1", **kwargs):
            super().__init__(**kwargs)
            self.conn_id = conn_id
            self.sql = sql

        def execute(self, context):  # pragma: no cover - never executed
            pass

    return QueryOperator


def _sql(dag, task_id: str = "t", **kwargs):
    with dag:
        return _query_operator()(task_id=task_id, **kwargs)


# --- parse time --------------------------------------------------------------------------


def test_own_and_platform_references_allowed():
    dag = _dag()
    _sql(dag, "a", conn_id="cat_dev_warehouse", pool="cat_dev_heavy")
    _sql(dag, "b", conn_id="wasb_default", pool="default_pool")
    _sql(dag, "c", conn_id="cat_dev_warehouse", pool="default_pool_cat_dev")
    pol.dag_policy(dag)


def test_templated_conn_id_is_skipped():
    dag = _dag()
    _sql(dag, conn_id="{{ var.value.cat_dev_conn }}")
    pol.dag_policy(dag)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"conn_id": "dog_uat_warehouse"}, "conn_id='dog_uat_warehouse'"),
        ({"conn_id": "warehouse"}, "conn_id='warehouse'"),
        ({"conn_id": "cat_dev_"}, "conn_id='cat_dev_'"),
        ({"conn_id": "cat_dev_x", "pool": "dog_uat_heavy"}, "pool='dog_uat_heavy'"),
        ({"conn_id": "cat_dev_x", "pool": "default_pool_dog_uat"}, "pool='default_pool_dog_uat'"),
    ],
)
def test_foreign_references_rejected(kwargs, match):
    dag = _dag()
    _sql(dag, **kwargs)
    with pytest.raises(AirflowClusterPolicyViolation, match=match):
        pol.dag_policy(dag)


def test_all_problems_reported_together():
    dag = _dag()
    _sql(dag, "a", conn_id="dog_uat_x")
    _sql(dag, "b", conn_id="cat_dev_x", pool="shared")
    with pytest.raises(AirflowClusterPolicyViolation) as exc:
        pol.dag_policy(dag)
    assert "'a'" in str(exc.value) and "'b'" in str(exc.value)


def test_mapped_task_partial_kwargs_checked():
    dag = _dag()
    with dag:
        _query_operator().partial(task_id="m", conn_id="dog_uat_x").expand(sql=["select 1"])
    with pytest.raises(AirflowClusterPolicyViolation, match="dog_uat_x"):
        pol.dag_policy(dag)


def test_callback_conn_id_checked():
    class Notifier:
        def __init__(self, conn_id):
            self.smtp_conn_id = conn_id

        def __call__(self, context):  # pragma: no cover - never executed
            pass

    dag = _dag(on_failure_callback=Notifier("dog_uat_smtp"))
    with pytest.raises(AirflowClusterPolicyViolation, match="DAG callback smtp_conn_id"):
        pol.dag_policy(dag)
    pol.dag_policy(_dag(on_failure_callback=Notifier("cat_dev_smtp")))


def test_platform_conn_allowlist_from_env(monkeypatch):
    monkeypatch.setenv("AIRFLOW_PLATFORM_CONN_IDS", "smtp_default, wasb_default")
    dag = _dag()
    _sql(dag, conn_id="smtp_default")
    pol.dag_policy(dag)


# --- write time --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "name", "team"),
    [
        ("variable", "cat_dev_marker", "cat_dev"),
        ("connection", "cat_dev_sales-db", "cat_dev"),
        ("pool", "default_pool_cat_dev", "cat_dev"),
        ("variable", "anything", None),
    ],
)
def test_name_accepted(kind, name, team):
    assert pol.team_object_name_error(kind, name, team) is None


@pytest.mark.parametrize(
    ("kind", "name", "team"),
    [
        ("variable", "marker", "cat_dev"),
        ("variable", "dog_uat_marker", "cat_dev"),
        ("variable", "cat_dev_", "cat_dev"),
        ("connection", "cat_dev_Upper", "cat_dev"),
        ("pool", "default_pool_dog_uat", "cat_dev"),
        ("pool", None, "cat_dev"),
    ],
)
def test_name_rejected(kind, name, team):
    assert f"'{team}_<name>'" in pol.team_object_name_error(kind, name, team)


@pytest.fixture
def db():
    from airflow.models.connection import Connection
    from airflow.models.pool import Pool
    from airflow.models.variable import Variable
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    for model in (Variable, Connection, Pool):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session, Variable, Connection, Pool


def test_orm_insert_rejected_with_400(db):
    session, _, Connection, Pool = db
    for make in (
        lambda: Connection(conn_id="dog_uat_db", conn_type="postgres", team_name="cat_dev"),
        lambda: Pool(pool="heavy", slots=1, team_name="cat_dev", include_deferred=False),
    ):
        with pytest.raises(pol.TeamObjectNameError, match="must be named 'cat_dev_<name>'") as exc:
            session.add(make())
            session.flush()
        assert exc.value.status_code == 400
        assert isinstance(exc.value, ValueError)
        session.rollback()


def test_orm_valid_and_platform_rows_accepted(db):
    session, Variable, Connection, Pool = db
    session.add_all(
        [
            Variable(key="cat_dev_marker", val="x", team_name="cat_dev"),
            Variable(key="platform_thing", val="x"),
            Connection(conn_id="cat_dev_db", conn_type="postgres", team_name="cat_dev"),
            Connection(conn_id="wasb_default", conn_type="wasb"),
            Pool(pool="default_pool_cat_dev", slots=8, team_name="cat_dev", include_deferred=False),
            Pool(pool="cat_dev_heavy", slots=2, team_name="cat_dev", include_deferred=False),
        ]
    )
    session.flush()


def test_orm_team_change_rejected(db):
    session, Variable, *_ = db
    var = Variable(key="cat_dev_marker", val="x", team_name="cat_dev")
    session.add(var)
    session.flush()
    var.team_name = "dog_uat"
    with pytest.raises(pol.TeamObjectNameError):
        session.flush()


def test_variable_set_upsert_path_rejected_at_construction(db):
    # Variable.set() upserts without a flush; construction is where it is caught.
    _, Variable, _, Pool = db
    with pytest.raises(pol.TeamObjectNameError, match="variable 'marker'"):
        Variable(key="marker", val="x", team_name="cat_dev")
    with pytest.raises(pol.TeamObjectNameError, match="pool 'heavy'"):
        Pool(pool="heavy", slots=1, team_name="cat_dev")
    Variable(key="cat_dev_marker", val="x", team_name="cat_dev")
    Variable(key="anything", val="x")


def test_orm_attributes_set_after_construction_rejected(db):
    session, Variable, *_ = db
    var = Variable()
    var.key, var.val, var.team_name = "marker", "x", "cat_dev"
    session.add(var)
    with pytest.raises(pol.TeamObjectNameError):
        session.flush()


def test_only_policies_are_public():
    assert set(pol.__all__) == {"dag_policy", "pod_mutation_hook", "task_policy"}
