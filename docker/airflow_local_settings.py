"""Platform cluster policies for the shared multi-team Airflow 3.4 instance.

Baked into the image at /opt/airflow/config (on PYTHONPATH). Airflow calls these hooks
for every DAG/task loaded by the DAG processor, workers and CI import checks.

Team resolution: each team_env has its own WasbDagBundle named after it, synced under
[dag_processor] dag_bundle_storage_path/<bundle_name>/. The first path component below the
storage root is therefore the team_env. CI import checks (no bundle path) set
AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV instead.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta
from pathlib import Path

from airflow.exceptions import AirflowClusterPolicyViolation

logger = logging.getLogger(__name__)

DEFAULT_BUNDLE_STORAGE = "/opt/airflow/dag_bundles"
MAX_RETRIES = 5
DEFAULT_EXECUTION_TIMEOUT = timedelta(hours=6)
MAX_EXECUTION_TIMEOUT = timedelta(hours=24)
# Applied to KubernetesExecutor task pods that declare no resources of their own.
DEFAULT_K8S_RESOURCES = {
    "requests": {"cpu": "250m", "memory": "512Mi"},
    "limits": {"cpu": "1", "memory": "2Gi"},
}


def _allowed_team_envs() -> set[str]:
    raw = os.environ.get("AIRFLOW_PLATFORM_TEAM_ENVS", "")
    return {t.strip() for t in raw.split(",") if t.strip()}


def _bundle_storage_root() -> Path:
    return Path(
        os.environ.get("AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_STORAGE_PATH", DEFAULT_BUNDLE_STORAGE)
    ).resolve()


def resolve_team_env(fileloc: str | None) -> str | None:
    """Return the team_env owning a DAG file, or None if it cannot be determined."""
    expected = os.environ.get("AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV")
    if expected:
        return expected
    if not fileloc:
        return None
    try:
        rel = Path(fileloc).resolve().relative_to(_bundle_storage_root())
    except ValueError:
        return None
    return rel.parts[0] if rel.parts else None


def dag_policy(dag) -> None:
    """Enforce <team_env>_ DAG ID prefixes so teams cannot collide in the shared metadata DB."""
    team_env = resolve_team_env(getattr(dag, "fileloc", None))
    if team_env is None:
        raise AirflowClusterPolicyViolation(
            f"DAG {dag.dag_id!r}: cannot determine owning team bundle from {dag.fileloc!r}"
        )
    allowed = _allowed_team_envs()
    if allowed and team_env not in allowed:
        raise AirflowClusterPolicyViolation(
            f"DAG {dag.dag_id!r}: team_env {team_env!r} is not registered in teams.yaml"
        )
    if not dag.dag_id.startswith(f"{team_env}_"):
        raise AirflowClusterPolicyViolation(
            f"DAG {dag.dag_id!r} must be prefixed with '{team_env}_' (bundle {team_env!r})"
        )
    if not dag.tags:
        raise AirflowClusterPolicyViolation(f"DAG {dag.dag_id!r}: at least one tag is required")


def task_policy(task) -> None:
    """Route tasks to the team's Celery queue and apply safe resource defaults."""
    dag = getattr(task, "dag", None)
    team_env = resolve_team_env(getattr(dag, "fileloc", None)) if dag else None

    # Each team_env has a dedicated Celery worker set listening on a queue of the same name.
    # Forcing it here keeps one team's tasks out of another team's worker processes.
    if team_env:
        if task.queue not in ("default", team_env):
            logger.warning(
                "overriding queue task=%s.%s queue=%s team_env=%s",
                task.dag_id,
                task.task_id,
                task.queue,
                team_env,
            )
        task.queue = team_env

    if task.retries is not None and task.retries > MAX_RETRIES:
        task.retries = MAX_RETRIES

    if task.execution_timeout is None:
        task.execution_timeout = DEFAULT_EXECUTION_TIMEOUT
    elif task.execution_timeout > MAX_EXECUTION_TIMEOUT:
        raise AirflowClusterPolicyViolation(
            f"Task {task.dag_id}.{task.task_id}: execution_timeout exceeds {MAX_EXECUTION_TIMEOUT}"
        )

    if getattr(task, "executor", None) == "KubernetesExecutor":
        _apply_k8s_defaults(task)


def _apply_k8s_defaults(task) -> None:
    """Add default requests/limits to the base container when the task sets none."""
    from kubernetes.client import models as k8s

    executor_config = dict(task.executor_config or {})
    pod_override = executor_config.get("pod_override")
    if pod_override is None:
        pod_override = k8s.V1Pod(spec=k8s.V1PodSpec(containers=[k8s.V1Container(name="base")]))
    containers = pod_override.spec.containers or []
    base = next((c for c in containers if c.name == "base"), None)
    if base is None:
        base = k8s.V1Container(name="base")
        containers.append(base)
        pod_override.spec.containers = containers
    if base.resources is None or not (base.resources.requests or base.resources.limits):
        base.resources = k8s.V1ResourceRequirements(**DEFAULT_K8S_RESOURCES)
    executor_config["pod_override"] = pod_override
    task.executor_config = executor_config
