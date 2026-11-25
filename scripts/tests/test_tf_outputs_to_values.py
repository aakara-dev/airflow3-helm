"""Tests for tf_outputs_to_values.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tf_outputs_to_values as t

OUTPUTS = {
    "workload_identity_client_id": {"value": "11111111-1111-1111-1111-111111111111"},
    "tenant_id": {"value": "22222222-2222-2222-2222-222222222222"},
    "storage_blob_endpoint": {"value": "https://stairflow3nonprod.blob.core.windows.net/"},
    "ui_fqdn": {"value": "airflow3-nonprod.internal.example.com"},
    "acr_login_server": {"value": "acrdataplatform.azurecr.io"},
    "entra_client_id": {"value": "33333333-3333-3333-3333-333333333333"},
}


def test_annotations_on_every_component():
    v = t.build_values(OUTPUTS)
    cid = OUTPUTS["workload_identity_client_id"]["value"]
    for comp in t.SA_COMPONENTS:
        assert v[comp]["serviceAccount"]["annotations"][t.WI_ANNOTATION] == cid
    assert v["workers"]["serviceAccount"]["annotations"][t.WI_ANNOTATION] == cid
    assert v["workers"]["kubernetes"]["serviceAccount"]["annotations"][t.WI_ANNOTATION] == cid


def test_wasb_connection_and_ingress():
    v = t.build_values(OUTPUTS)
    env = {e["name"]: e["value"] for e in yaml.safe_load(v["extraEnv"])}
    conn = json.loads(env["AIRFLOW_CONN_WASB_DEFAULT"])
    assert conn == {"conn_type": "wasb", "host": "https://stairflow3nonprod.blob.core.windows.net/"}
    assert v["ingress"]["apiServer"]["hosts"][0]["name"] == "airflow3-nonprod.internal.example.com"
    assert v["defaultAirflowRepository"] == "acrdataplatform.azurecr.io/airflow3-platform"


def test_missing_output_fails():
    with pytest.raises(KeyError, match="tenant_id"):
        t.build_values({k: v for k, v in OUTPUTS.items() if k != "tenant_id"})
