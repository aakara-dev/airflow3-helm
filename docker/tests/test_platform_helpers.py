"""platform_utils.temp_storage and platform_ci.validate_dags."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/opt/airflow/plugins")
sys.path.insert(0, "/opt/airflow/platform_ci")

from platform_utils.temp_storage import temp_blob_name, upload_temp_file

# --- temp_storage ------------------------------------------------------------------------


def test_temp_blob_name_joins_under_team_prefix():
    assert temp_blob_name("cat_dev", "run1", "/out/", "file.csv") == "cat_dev/run1/out/file.csv"


@pytest.mark.parametrize("parts", [("..", "dog_uat", "x"), ("a/../../dog_uat",), ("./x",)])
def test_temp_blob_name_rejects_traversal(parts):
    with pytest.raises(ValueError, match="traversal"):
        temp_blob_name("cat_dev", *parts)


@pytest.mark.parametrize("team_env", ["", "cat/dev"])
def test_temp_blob_name_rejects_bad_team(team_env):
    with pytest.raises(ValueError, match="invalid team_env"):
        temp_blob_name(team_env, "x")


def test_upload_temp_file_uses_temp_container(monkeypatch, tmp_path):
    calls = {}

    class FakeHook:
        def __init__(self, wasb_conn_id):
            calls["conn"] = wasb_conn_id

        def load_file(self, path, container, blob, overwrite):
            calls.update(path=path, container=container, blob=blob, overwrite=overwrite)

    from airflow.providers.microsoft.azure.hooks import wasb

    monkeypatch.setattr(wasb, "WasbHook", FakeHook)
    src = tmp_path / "f.csv"
    src.write_text("a")
    assert upload_temp_file("cat_dev", str(src), "r1", "f.csv") == "cat_dev/r1/f.csv"
    assert calls == {
        "conn": "wasb_default",
        "path": str(src),
        "container": "temp",
        "blob": "cat_dev/r1/f.csv",
        "overwrite": True,
    }


# --- validate_dags -----------------------------------------------------------------------

GOOD_DAG = """
from datetime import datetime
from airflow.sdk import DAG
from airflow.providers.standard.operators.empty import EmptyOperator

with DAG("cat_dev_ok", schedule=None, start_date=datetime(2026, 1, 1), tags=["etl"]):
    EmptyOperator(task_id="t")
"""


@pytest.fixture
def validate(monkeypatch):
    import validate_dags

    monkeypatch.setenv("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV", "cat_dev")
    monkeypatch.setenv("AIRFLOW_PLATFORM_TEAM_ENVS", "cat_dev")
    # main() calls basicConfig; keep pytest's handlers in charge.
    monkeypatch.setattr(logging, "basicConfig", lambda **_: None)
    return validate_dags.main


def _write(folder: Path, source: str, name: str = "d.py") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(source)
    return folder


def test_validate_passes_good_dag(validate, tmp_path):
    assert validate(str(_write(tmp_path / "dags", GOOD_DAG))) == 0


def test_validate_fails_on_policy_violation(validate, tmp_path):
    bad = GOOD_DAG.replace('"cat_dev_ok"', '"dog_uat_ok"')
    assert validate(str(_write(tmp_path / "dags", bad))) == 1


def test_validate_fails_on_import_error(validate, tmp_path):
    assert validate(str(_write(tmp_path / "dags", "import does_not_exist\n"))) == 1


def test_validate_fails_on_empty_folder(validate, tmp_path):
    (tmp_path / "dags").mkdir()
    assert validate(str(tmp_path / "dags")) == 1


def test_validate_requires_expected_team(validate, tmp_path, monkeypatch):
    monkeypatch.delenv("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV")
    assert validate(str(tmp_path)) == 2


def test_validate_missing_folder(validate, tmp_path):
    assert validate(str(tmp_path / "nope")) == 2
