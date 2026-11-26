"""Tests for tf_outputs_to_values.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import render_team_config as r
import tf_outputs_to_values as t

REPO = Path(__file__).resolve().parents[2]
OUTPUTS = json.loads((Path(__file__).parent / "fixtures" / "tf-outputs.sample.json").read_text())
PLATFORM_ID = OUTPUTS["platform_workload_identity_client_id"]["value"]
TEAM_IDS = OUTPUTS["team_workload_identity_client_ids"]["value"]


@pytest.fixture
def team_values() -> dict:
    values, _, _ = r.render(r.load(REPO / "config" / "teams.yaml"), "nonprod")
    return values


def test_platform_identity_on_control_plane_only():
    v = t.build_values(OUTPUTS)
    for comp in t.SA_COMPONENTS:
        assert v[comp]["serviceAccount"]["annotations"][t.WI_ANNOTATION] == PLATFORM_ID
    # Nothing that runs team code may inherit the platform identity.
    for comp in ("workers", "dagProcessor", "triggerer", "migrateDatabaseJob"):
        assert comp not in v


def test_worker_sets_get_their_team_identity(team_values):
    v = t.build_values(OUTPUTS, team_values)
    sets = {s["name"]: s for s in v["workers"]["celery"]["sets"]}
    assert sets["cat-dev"]["serviceAccount"] == {
        "name": "airflow3-worker-cat-dev",
        "annotations": {t.WI_ANNOTATION: TEAM_IDS["cat_dev"]},
    }
    assert len({s["serviceAccount"]["annotations"][t.WI_ANNOTATION] for s in sets.values()}) == len(sets)
    # The rendered input is not mutated.
    assert "annotations" not in team_values["workers"]["celery"]["sets"][0]["serviceAccount"]


def test_worker_set_without_identity_fails(team_values):
    outputs = json.loads(json.dumps(OUTPUTS))
    del outputs["team_workload_identity_client_ids"]["value"]["dog_uat"]
    with pytest.raises(KeyError, match="dog_uat"):
        t.build_values(outputs, team_values)


def test_wasb_connection_and_ingress():
    v = t.build_values(OUTPUTS)
    env = {e["name"]: e["value"] for e in yaml.safe_load(v["extraEnv"])}
    conn = json.loads(env["AIRFLOW_CONN_WASB_DEFAULT"])
    assert conn == {"conn_type": "wasb", "host": "https://stairflow3nonprod.blob.core.windows.net/"}
    assert v["ingress"]["apiServer"]["hosts"][0]["name"] == "airflow3-nonprod.internal.example.com"
    assert v["defaultAirflowRepository"] == "acrdataplatform.azurecr.io/airflow3-platform"


def test_team_chart_values():
    v = t.build_team_chart_values(OUTPUTS)
    assert v["workloadIdentityClientIds"] == TEAM_IDS
    assert v["image"]["repository"] == "acrdataplatform.azurecr.io/airflow3-platform"
    assert json.loads(v["wasbConnection"])["conn_type"] == "wasb"


def test_missing_output_fails():
    with pytest.raises(KeyError, match="tenant_id"):
        t.build_values({k: v for k, v in OUTPUTS.items() if k != "tenant_id"})


def test_fixture_covers_every_rendered_team_env():
    # validate:helm renders with this fixture; it must know every team_env in teams.yaml.
    data = r.load(REPO / "config" / "teams.yaml")
    rendered = {te for env in r.ENVIRONMENTS for te in r.render(data, env)[1]}
    assert rendered <= set(TEAM_IDS)


def test_cli_writes_both_files(tmp_path, team_values):
    tv = tmp_path / "team-values.yaml"
    tv.write_text(yaml.safe_dump(team_values))
    fixture = Path(__file__).parent / "fixtures" / "tf-outputs.sample.json"
    rc = t.main(
        [
            str(fixture),
            str(tmp_path / "v.yaml"),
            "--team-values",
            str(tv),
            "--team-chart-values",
            str(tmp_path / "c.yaml"),
        ]
    )
    assert rc == 0
    assert yaml.safe_load((tmp_path / "c.yaml").read_text())["tenantId"] == OUTPUTS["tenant_id"]["value"]
