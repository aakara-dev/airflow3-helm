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
    assert sets["cat-dev"]["labels"] == {
        "azure.workload.identity/use": "true",
        "airflow3.platform/team": "cat_dev",
        "airflow3.platform/executor": "celery",
    }


def test_roles_mapping(data):
    values, _, _ = r.render(data, "nonprod")
    cm = yaml.safe_load(values["extraConfigMaps"][r.PLATFORM_CONFIGMAP]["data"])
    mapping = json.loads(cm["AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING"])
    cat_group = data["teams"]["cat"]["entra_groups"]["nonprod"]
    assert mapping[cat_group] == ["User", "team__cat_dev", "team__cat_uat"]
    assert mapping[data["platform"]["admin_groups"]["nonprod"]] == ["Admin"]


@pytest.mark.parametrize("subenv", ["_dev", "dev_x", "dev-x", "Dev", "d"])
def test_rejects_bad_subenv(data, subenv):
    # "_" in a subenv would let cat_dev own cat_dev_x's DAG IDs, objects and blob paths.
    bad = copy.deepcopy(data)
    bad["teams"]["cat"]["envs"]["nonprod"] = {subenv: {}}
    with pytest.raises(r.ConfigError, match="subenv must match"):
        r.render(bad, "nonprod")


def test_kubernetes_executor_section_per_k8s_team(data):
    values, teams, _ = r.render(data, "nonprod")
    sections = {k: v for k, v in values["config"].items() if k.endswith("=kubernetes_executor")}
    assert sorted(sections) == [f"{t}=kubernetes_executor" for t in teams]
    cat = sections["cat_dev=kubernetes_executor"]
    assert cat["pod_template_file"] == f"{r.POD_TEMPLATES_ROOT}/cat_dev/pod_template_file.yaml"
    assert cat["namespace"] == "{{ .Release.Namespace }}"
    assert "defaultAirflowRepository" in cat["worker_container_repository"]


def test_kubernetes_executor_skipped_for_celery_only_team(data):
    only_celery = copy.deepcopy(data)
    only_celery["teams"]["fox"]["envs"]["nonprod"]["dev"] = {"executors": ["CeleryExecutor"]}
    values, _, _ = r.render(only_celery, "nonprod")
    assert "fox_dev=kubernetes_executor" not in values["config"]
    names = [v["name"] for v in values["scheduler"]["extraVolumes"]]
    assert "pod-template-fox-dev" not in names


def test_scheduler_mounts_pod_templates(data):
    values, _, _ = r.render(data, "nonprod")
    vols = {v["name"]: v for v in values["scheduler"]["extraVolumes"]}
    mounts = {m["name"]: m for m in values["scheduler"]["extraVolumeMounts"]}
    assert vols["pod-template-dog-intg"]["configMap"] == {
        "name": "airflow3-pod-template-dog-intg",
        "optional": True,
    }
    assert mounts["pod-template-dog-intg"]["mountPath"] == f"{r.POD_TEMPLATES_ROOT}/dog_intg"
    assert mounts["pod-template-dog-intg"]["readOnly"] is True


def test_team_ci_tfvars(data):
    _, _, tfvars = r.render(data, "nonprod")
    assert tfvars["team_ci"]["cat_dev"] == {"repo": "data-teams/cat-dags", "branch": "develop"}
    assert tfvars["team_ci"]["cat_uat"] == {"repo": "data-teams/cat-dags", "branch": "release/uat"}
    # fox has no dag_repo: no CI identity.
    assert "fox_dev" not in tfvars["team_ci"]
    _, _, prod = r.render(data, "prod")
    assert prod["team_ci"]["dog_prod"]["branch"] == "main"


def test_ci_branch_required_for_other_subenvs(data):
    bad = copy.deepcopy(data)
    bad["teams"]["cat"]["envs"]["nonprod"]["uat"] = {}
    with pytest.raises(r.ConfigError, match="ci_branch: required"):
        r.render(bad, "nonprod")


@pytest.mark.parametrize(("key", "value", "match"), [("dag_repo", "no-group", "dag_repo")])
def test_rejects_bad_dag_repo(data, key, value, match):
    bad = copy.deepcopy(data)
    bad["teams"]["cat"][key] = value
    with pytest.raises(r.ConfigError, match=match):
        r.render(bad, "nonprod")


def test_rejects_legacy_ci_principal_ids(data):
    bad = copy.deepcopy(data)
    bad["teams"]["cat"]["ci_principal_ids"] = {"nonprod": "00000000-0000-0000-0000-000000000001"}
    with pytest.raises(r.ConfigError, match="replaced by dag_repo"):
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
    assert tfvars["team_envs"][-1] == "fox_dev"
    assert set(tfvars) == {"team_envs", "team_ci"}
