"""Policy and auth-manager tests. Run inside the platform image:

docker run --rm -v "$PWD/docker/tests:/tests:ro" --entrypoint bash airflow3-platform:local \
  -c "pip install -q pytest && python -m pytest -q /tests"
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import airflow_local_settings as pol
import pytest
from airflow.exceptions import AirflowClusterPolicyViolation

STORAGE = "/opt/airflow/dag_bundles"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AIRFLOW_PLATFORM_TEAM_ENVS", "cat_dev,dog_uat")
    monkeypatch.setenv("AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_STORAGE_PATH", STORAGE)
    monkeypatch.delenv("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV", raising=False)


def _dag(dag_id: str, team_env: str = "cat_dev", tags=("etl",)):
    from airflow.sdk import DAG

    dag = DAG(dag_id, schedule=None, start_date=datetime(2026, 1, 1), tags=list(tags))
    dag.fileloc = str(Path(STORAGE, team_env, "dags", "x.py"))
    return dag


def test_resolve_team_from_bundle_path():
    assert pol.resolve_team_env(f"{STORAGE}/dog_uat/sub/a.py") == "dog_uat"
    assert pol.resolve_team_env("/somewhere/else.py") is None


def test_expected_team_env_override(monkeypatch):
    monkeypatch.setenv("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV", "cat_dev")
    assert pol.resolve_team_env("/builds/repo/dags/a.py") == "cat_dev"


def test_dag_prefix_ok():
    pol.dag_policy(_dag("cat_dev_daily_load"))


@pytest.mark.parametrize(
    ("dag_id", "team_env", "match"),
    [
        ("dog_uat_load", "cat_dev", "must be prefixed"),
        ("daily_load", "cat_dev", "must be prefixed"),
        ("fox_dev_load", "fox_dev", "not registered"),
    ],
)
def test_dag_prefix_violations(dag_id, team_env, match):
    with pytest.raises(AirflowClusterPolicyViolation, match=match):
        pol.dag_policy(_dag(dag_id, team_env))


def test_dag_requires_tags():
    with pytest.raises(AirflowClusterPolicyViolation, match="tag"):
        pol.dag_policy(_dag("cat_dev_x", tags=()))


def test_unknown_bundle_rejected():
    dag = _dag("cat_dev_x")
    dag.fileloc = "/tmp/elsewhere/x.py"
    with pytest.raises(AirflowClusterPolicyViolation, match="cannot determine"):
        pol.dag_policy(dag)


def test_task_policy_routes_queue_and_defaults():
    from airflow.providers.standard.operators.empty import EmptyOperator

    dag = _dag("cat_dev_x")
    with dag:
        t = EmptyOperator(task_id="t", retries=50, queue="dog_uat")
    pol.task_policy(t)
    assert t.queue == "cat_dev"
    assert t.retries == pol.MAX_RETRIES
    assert t.execution_timeout == pol.DEFAULT_EXECUTION_TIMEOUT


def test_task_policy_rejects_huge_timeout():
    from airflow.providers.standard.operators.empty import EmptyOperator

    with _dag("cat_dev_x"):
        t = EmptyOperator(task_id="t", execution_timeout=timedelta(days=3))
    with pytest.raises(AirflowClusterPolicyViolation, match="execution_timeout"):
        pol.task_policy(t)


def test_task_policy_k8s_defaults():
    from airflow.providers.standard.operators.empty import EmptyOperator

    with _dag("cat_dev_x"):
        t = EmptyOperator(task_id="t", executor="KubernetesExecutor")
    pol.task_policy(t)
    base = t.executor_config["pod_override"].spec.containers[0]
    assert base.name == "base"
    assert base.resources.limits["memory"] == "2Gi"


# --- auth manager -------------------------------------------------------------------------


def _user(*roles: str):
    return SimpleNamespace(username="u", roles=[SimpleNamespace(name=r) for r in roles])


def test_team_membership():
    from platform_auth.team_fab_auth_manager import TeamAwareFabAuthManager

    am = TeamAwareFabAuthManager.__new__(TeamAwareFabAuthManager)
    member = _user("User", "team__cat_dev")
    assert am._team_allowed(member, "cat_dev")
    assert not am._team_allowed(member, "dog_uat")
    assert am._team_allowed(member, None)
    assert am._team_allowed(_user("Admin"), "dog_uat")
    assert am._get_teams() == {"cat_dev", "dog_uat"}


def test_is_authorized_team():
    from airflow.api_fastapi.auth.managers.models.resource_details import TeamDetails
    from platform_auth.team_fab_auth_manager import TeamAwareFabAuthManager

    am = TeamAwareFabAuthManager.__new__(TeamAwareFabAuthManager)
    member = _user("User", "team__cat_dev")
    assert am.is_authorized_team(method="GET", user=member, details=TeamDetails(name="cat_dev"))
    assert not am.is_authorized_team(method="GET", user=member, details=TeamDetails(name="dog_uat"))
    assert not am.is_authorized_team(method="GET", user=member, details=None)


def test_dag_denied_before_fab_check():
    from airflow.api_fastapi.auth.managers.models.resource_details import DagDetails
    from platform_auth.team_fab_auth_manager import TeamAwareFabAuthManager

    am = TeamAwareFabAuthManager.__new__(TeamAwareFabAuthManager)
    # FAB's own check is never reached for a foreign team, so no Flask app is needed here.
    assert not am.is_authorized_dag(
        method="GET", user=_user("User", "team__cat_dev"), details=DagDetails(id="d", team_name="dog_uat")
    )


def test_view_is_team_aware():
    # BaseAuthManager.authorize_view only passes team_name to managers whose override accepts it.
    import inspect

    from platform_auth.team_fab_auth_manager import TeamAwareFabAuthManager

    assert "team_name" in inspect.signature(TeamAwareFabAuthManager.is_authorized_view).parameters
