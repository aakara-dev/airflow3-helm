# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0", "pytest>=8"]
# ///
"""Tests for render_team_config.py. Run: uv run --with pyyaml --with pytest pytest scripts/tests"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import render_team_config as r

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def data() -> dict:
    return r.load(REPO / "config" / "teams.yaml")


def test_nonprod_team_envs(data):
    _, teams, _ = r.render(data, "nonprod")
    assert teams == ["cat_dev", "cat_uat", "dog_dev", "dog_intg", "dog_uat", "fox_dev"]


def test_prod_team_envs(data):
    _, teams, _ = r.render(data, "prod")
    assert teams == ["cat_prod", "dog_prod"]


def test_executor_string(data):
    values, _, _ = r.render(data, "nonprod")
    cm = yaml.safe_load(values["extraConfigMaps"][r.PLATFORM_CONFIGMAP]["data"])
    ex = cm["AIRFLOW__CORE__EXECUTOR"]
    assert "executor" not in values["config"]["core"]
    assert ex.startswith("CeleryExecutor,KubernetesExecutor;")
    assert "dog_dev=KubernetesExecutor,CeleryExecutor" in ex
    assert "cat_dev=CeleryExecutor,KubernetesExecutor" in ex


def test_bundles_are_team_scoped(data):
    values, teams, _ = r.render(data, "nonprod")
    bundles = json.loads(values["config"]["dag_processor"]["dag_bundle_config_list"])
    assert [b["name"] for b in bundles] == teams
    for b in bundles:
        assert b["team_name"] == b["name"]
        assert b["kwargs"]["prefix"] == f"{b['name']}/"
        assert b["kwargs"]["container_name"] == "dags"


def test_worker_sets_per_celery_team(data):
    values, _, _ = r.render(data, "nonprod")
    sets = {s["name"]: s for s in values["workers"]["celery"]["sets"]}
    assert sets["cat-dev"]["queue"] == "cat_dev"
    assert sets["cat-dev"]["serviceAccount"]["name"] == "airflow3-worker-cat-dev"
    assert sets["cat-dev"]["keda"]["enabled"] is True
    assert sets["cat-dev"]["labels"]["azure.workload.identity/use"] == "true"


def test_roles_mapping(data):
    values, _, _ = r.render(data, "nonprod")
    cm = yaml.safe_load(values["extraConfigMaps"][r.PLATFORM_CONFIGMAP]["data"])
    mapping = json.loads(cm["AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING"])
    cat_group = data["teams"]["cat"]["entra_groups"]["nonprod"]
    assert mapping[cat_group] == ["User", "team__cat_dev", "team__cat_uat"]
    assert mapping[data["platform"]["admin_groups"]["nonprod"]] == ["Admin"]


def test_rejects_double_underscore(data):
    bad = copy.deepcopy(data)
    bad["teams"]["cat"]["envs"]["nonprod"] = {"_dev": {}}
    with pytest.raises(r.ConfigError, match="team name rule"):
        r.render(bad, "nonprod")


def test_rejects_unknown_executor(data):
    bad = copy.deepcopy(data)
    bad["teams"]["cat"]["envs"]["nonprod"]["dev"] = {"executors": ["LocalExecutor"]}
    with pytest.raises(r.ConfigError, match="unsupported executor"):
        r.render(bad, "nonprod")


def test_rejects_missing_group(data):
    bad = copy.deepcopy(data)
    del bad["teams"]["cat"]["entra_groups"]["nonprod"]
    with pytest.raises(r.ConfigError, match="entra_groups.nonprod"):
        r.render(bad, "nonprod")


def test_cli_writes_outputs(tmp_path):
    assert r.main(["--env", "nonprod", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "teams.txt").read_text().splitlines()[0] == "cat_dev"
    tfvars = json.loads((tmp_path / "terraform.auto.tfvars.json").read_text())
    assert "airflow3-worker-fox-dev" in tfvars["worker_service_accounts"]
