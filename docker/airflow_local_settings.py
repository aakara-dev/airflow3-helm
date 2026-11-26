"""Platform cluster policies for the shared multi-team Airflow 3.4 instance.

Baked into the image at /opt/airflow/config (on PYTHONPATH). Airflow calls these hooks
for every DAG/task loaded by the DAG processor, workers and CI import checks.

Team resolution: each team_env has its own WasbDagBundle named after it, synced under
[dag_processor] dag_bundle_storage_path/<bundle_name>/. The first path component below the
storage root is therefore the team_env. CI import checks (no bundle path) set
AIRFLOW_PLATFORM_EXPECTED_TEAM_ENV instead.

Team-owned Variables, Connections and Pools must be named "<team_env>_<name>". This is
enforced twice:
  * parse time: a task's pool and every literal *conn_id (tasks, mapped tasks, callbacks)
    must carry the DAG's own team_env prefix, or be a platform connection;
  * write time: ORM hooks refuse team-owned rows with another name, whether they come
    from the UI, the REST API or the CLI (a 400 in the API).
Platform rows (team_name NULL) and the per-team default_pool_<team_env> are exempt.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import timedelta
from pathlib import Path

from airflow.exceptions import AirflowClusterPolicyViolation
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.orm import Mapper

# airflow.settings copies every public name of this module into its own namespace; keep
# that to the hooks Airflow looks up.
__all__ = ["dag_policy", "pod_mutation_hook", "task_policy"]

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
# Connections the platform provides to every team (team_name NULL), usable from any DAG.
DEFAULT_PLATFORM_CONN_IDS = "wasb_default"
# What may follow "<team_env>_" in a team-owned object name.
OBJECT_SUFFIX_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
# <team>_<subenv>: neither part contains "_" (scripts/render_team_config.py), so the team_env
# is always the first two "_"-separated parts of a dag_id.
TEAM_ENV_RE = re.compile(r"[a-z][a-z0-9]{1,20}_[a-z][a-z0-9]{1,9}")
# Must match helm/airflow-team and helm/values-base.yaml.
TEAM_LABEL = "airflow3.platform/team"
EXECUTOR_LABEL = "airflow3.platform/executor"
WORKLOAD_IDENTITY_LABEL = "azure.workload.identity/use"
POOL_LABEL = "airflow3.platform/pool"
WORKER_POOL = "worker"


def _allowed_team_envs() -> set[str]:
    raw = os.environ.get("AIRFLOW_PLATFORM_TEAM_ENVS", "")
    return {t.strip() for t in raw.split(",") if t.strip()}


def _platform_conn_ids() -> set[str]:
    raw = os.environ.get("AIRFLOW_PLATFORM_CONN_IDS", DEFAULT_PLATFORM_CONN_IDS)
    return {c.strip() for c in raw.split(",") if c.strip()}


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

    problems = _dag_reference_problems(dag, team_env)
    if problems:
        raise AirflowClusterPolicyViolation(
            f"DAG {dag.dag_id!r}: team pools/connections must be named '{team_env}_<name>': "
            + "; ".join(problems)
        )


def _callbacks(obj) -> list:
    found = []
    for attr in ("on_success_callback", "on_failure_callback", "on_retry_callback", "on_execute_callback"):
        cb = getattr(obj, attr, None)
        found.extend(cb if isinstance(cb, (list, tuple)) else [cb] if cb else [])
    return found


def _conn_ids(obj) -> list[tuple[str, str]]:
    """(attribute, value) for every literal *conn_id attribute of an operator or notifier."""
    attrs = dict(getattr(obj, "__dict__", {}))
    attrs.update(getattr(obj, "partial_kwargs", None) or {})  # mapped operators
    return [
        (k, v)
        for k, v in attrs.items()
        # Templated ids are resolved at run time and cannot be checked here.
        if k.endswith("conn_id") and isinstance(v, str) and v and "{{" not in v
    ]


def _owned_by(name: str, team_env: str) -> bool:
    prefix = f"{team_env}_"
    return name.startswith(prefix) and bool(OBJECT_SUFFIX_RE.fullmatch(name[len(prefix) :]))


def _dag_reference_problems(dag, team_env: str) -> list[str]:
    platform_conns = _platform_conn_ids()
    allowed_pools = {"default_pool", f"default_pool_{team_env}"}

    def bad_conns(owner) -> list[tuple[str, str]]:
        return [(k, v) for k, v in _conn_ids(owner) if v not in platform_conns and not _owned_by(v, team_env)]

    problems = [f"DAG callback {k}={v!r}" for cb in _callbacks(dag) for k, v in bad_conns(cb)]
    for task in getattr(dag, "tasks", []):
        pool = getattr(task, "pool", None) or (getattr(task, "partial_kwargs", None) or {}).get("pool")
        if pool and pool not in allowed_pools and not _owned_by(pool, team_env):
            problems.append(f"task {task.task_id!r} pool={pool!r}")
        for owner in (task, *_callbacks(task)):
            problems += [f"task {task.task_id!r} {k}={v!r}" for k, v in bad_conns(owner)]
    return problems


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


# --------------------------------------------------------------- pod mutation hook ----


def team_env_of_dag_id(dag_id: str | None) -> str | None:
    """The registered team_env that owns a dag_id ("cat_dev_load" -> "cat_dev"), or None."""
    if not dag_id:
        return None
    candidate = "_".join(dag_id.split("_")[:2])
    if not TEAM_ENV_RE.fullmatch(candidate) or not dag_id.startswith(f"{candidate}_"):
        return None
    allowed = _allowed_team_envs()
    if allowed and candidate not in allowed:
        return None
    return candidate


def _pod_team_env(pod) -> str | None:
    # KubernetesExecutor sets the full dag_id as an annotation; labels hold a sanitised copy
    # (KubernetesPodOperator only sets the label). dag_policy guarantees the team prefix.
    meta = pod.metadata
    for source in ((meta.annotations or {}), (meta.labels or {})):
        team_env = team_env_of_dag_id(source.get("dag_id"))
        if team_env:
            return team_env
    return None


def pod_mutation_hook(pod) -> None:
    """Re-assert team isolation on every pod Airflow launches.

    Runs on the final pod (pod template + executor_config pod_override) for KubernetesExecutor
    tasks and KubernetesPodOperator pods. Whatever the DAG asked for, the pod runs as its own
    team's ServiceAccount (team Azure identity) on the worker pool, without host access or
    privileges, and carries the labels its team's NetworkPolicies select on.
    """
    from kubernetes.client import models as k8s

    team_env = _pod_team_env(pod)
    if team_env is None:
        raise AirflowClusterPolicyViolation(
            f"pod {getattr(pod.metadata, 'name', None)!r}: cannot determine the owning team_env from its dag_id"
        )

    pod.metadata.labels = {
        **(pod.metadata.labels or {}),
        TEAM_LABEL: team_env,
        EXECUTOR_LABEL: "kubernetes",
        WORKLOAD_IDENTITY_LABEL: "true",
    }

    spec = pod.spec
    spec.service_account_name = f"airflow3-team-{team_env.replace('_', '-')}"
    spec.automount_service_account_token = False
    spec.host_network = False
    spec.host_pid = False
    spec.host_ipc = False

    host_paths = {v.name for v in (spec.volumes or []) if v.host_path is not None}
    if host_paths:
        logger.warning("removing hostPath volumes pod=%s volumes=%s", pod.metadata.name, sorted(host_paths))
    spec.volumes = [v for v in (spec.volumes or []) if v.name not in host_paths] or None
    for container in [*(spec.containers or []), *(spec.init_containers or [])]:
        container.volume_mounts = [
            m for m in (container.volume_mounts or []) if m.name not in host_paths
        ] or None
        security = container.security_context or k8s.V1SecurityContext()
        security.privileged = False
        security.allow_privilege_escalation = False
        container.security_context = security

    # Pin to the worker pool: tasks never land on the platform pool or Airflow 2 pools.
    spec.node_selector = {POOL_LABEL: WORKER_POOL}
    spec.tolerations = [
        k8s.V1Toleration(key=POOL_LABEL, operator="Equal", value=WORKER_POOL, effect="NoSchedule")
    ]
    if spec.affinity is not None:
        spec.affinity.node_affinity = None


# ------------------------------------------------------------ write-time name guard ----


class TeamObjectNameError(HTTPException, ValueError):
    """400 in the REST API/UI (raised during the request's flush); a ValueError elsewhere."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=400, detail=message)

    def __str__(self) -> str:
        return self.detail


def team_object_name_error(kind: str, name: str | None, team: str | None) -> str | None:
    """Why a team-owned Variable/Connection/Pool name is not allowed, or None if it is."""
    if not team:
        return None  # platform object; the auth manager limits these writes to Admin
    if kind == "pool" and name == f"default_pool_{team}":
        return None  # created by `airflow teams create/sync`
    if not _owned_by(name or "", team):
        return (
            f"{kind} {name!r} of team {team!r} must be named '{team}_<name>' "
            f"(lowercase letters, digits, '_' or '-'), e.g. '{team}_sales_db'"
        )
    return None


# table -> (name column, kind). Matched on the table name so this module does not import
# airflow.models while airflow.settings is still initialising.
_GUARDED_TABLES = {
    "variable": ("key", "variable"),
    "connection": ("conn_id", "connection"),
    "slot_pool": ("pool", "pool"),
}


def _check(table: str | None, name: str | None, team: str | None) -> None:
    column_kind = _GUARDED_TABLES.get(table or "")
    if column_kind is None:
        return
    error = team_object_name_error(column_kind[1], name, team)
    if error:
        raise TeamObjectNameError(error)


def _guard_on_init(target, args, kwargs) -> None:
    # Variable.set() writes with a raw upsert (no flush, so no before_insert), but it first
    # builds Variable(key=..., team_name=...); checking construction covers that path.
    table = getattr(getattr(type(target), "__table__", None), "name", None)
    if table in _GUARDED_TABLES:
        _check(table, kwargs.get(_GUARDED_TABLES[table][0]), kwargs.get("team_name"))


def _guard_on_flush(mapper, connection, target) -> None:
    # Objects filled in after construction, renames and team changes.
    table = getattr(mapper.local_table, "name", None)
    if table in _GUARDED_TABLES:
        _check(table, getattr(target, _GUARDED_TABLES[table][0], None), getattr(target, "team_name", None))


for _event, _fn in (
    ("init", _guard_on_init),
    ("before_insert", _guard_on_flush),
    ("before_update", _guard_on_flush),
):
    if not event.contains(Mapper, _event, _fn):
        event.listen(Mapper, _event, _fn)
