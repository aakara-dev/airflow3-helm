"""Import-check a team's DAG folder against the platform image and its cluster policies.

Runs inside the platform image in team CI. Fails on any import error or policy violation
(wrong <team_env>_ prefix, missing tags, oversized timeouts, ...).

  AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV=cat_dev python /opt/airflow/platform_ci/validate_dags.py dags/
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("validate_dags")


def main(dag_folder: str) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)-20s | %(filename)s:%(lineno)-4d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    team_env = os.environ.get("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV")
    if not team_env:
        logger.error("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV is not set")
        return 2
    os.environ.setdefault("AIRFLOW__CORE__LOAD_EXAMPLES", "False")
    # Same executors as the platform, so task-level executor="KubernetesExecutor" resolves.
    os.environ.setdefault("AIRFLOW__CORE__EXECUTOR", "CeleryExecutor,KubernetesExecutor")
    # The policies only accept registered teams; in CI the expected team is the only one.
    os.environ.setdefault("AIRFLOW_PLATFORM_TEAM_ENVS", team_env)

    from airflow.dag_processing.dagbag import DagBag

    folder = Path(dag_folder).resolve()
    if not folder.is_dir():
        logger.error("dag folder not found path=%s", folder)
        return 2
    # Examples are disabled via AIRFLOW__CORE__LOAD_EXAMPLES=False (3.4 DagBag has no include_examples).
    bag = DagBag(dag_folder=str(folder), safe_mode=False)

    for path, err in sorted(bag.import_errors.items()):
        logger.error("import error file=%s\n%s", path, err)
    if bag.import_errors:
        logger.error("FAILED team_env=%s import_errors=%d", team_env, len(bag.import_errors))
        return 1
    if not bag.dags:
        logger.error("FAILED team_env=%s: no DAGs found in %s", team_env, folder)
        return 1
    for dag_id in sorted(bag.dags):
        logger.info("ok dag_id=%s", dag_id)
    logger.info("PASSED team_env=%s dags=%d", team_env, len(bag.dags))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "dags"))
