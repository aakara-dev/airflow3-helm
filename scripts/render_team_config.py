#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
"""Render per-environment Airflow team config from config/teams.yaml.

Outputs (in --out, default build/<env>/):
  team-values.yaml  Helm values fragment: multi-team core config, per-team executors,
                    one WasbDagBundle per team_env, one Celery worker set per team_env,
                    one [<team_env>=kubernetes_executor] section + pod template mount per
                    team_env, and a ConfigMap with platform env vars (team list, role mapping).
  teams.txt         One team_env per line, consumed by the bootstrap Job and the per-team
                    helm/airflow-team releases.
  terraform.auto.tfvars.json  team_envs + DAG-deploy CI (repo, branch) for terraform/identity.tf.

Usage:
  uv run scripts/render_team_config.py --env nonprod [--out build/nonprod] [--check]

--check validates teams.yaml and exits without writing files.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

import yaml

ENVIRONMENTS = ("nonprod", "prod")
# Mirrors airflow.models.team.TEAM_NAME_PATTERN (Airflow 3.4.0), used with re.fullmatch.
TEAM_NAME_PATTERN = r"(?!.*__)[a-z0-9_-]{3,50}"
TEAM_KEY_PATTERN = r"[a-z][a-z0-9]{1,20}"
# No "_" in team keys or subenvs: "<team_env>_" must be an unambiguous prefix for DAG IDs,
# object names and blob paths (cat_dev must not own cat_dev_x's names).
SUBENV_PATTERN = r"[a-z][a-z0-9]{1,9}"
# GitLab project path and branch, as they appear in the OIDC token subject.
REPO_PATTERN = r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+"
BRANCH_PATTERN = r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*"
DEFAULT_CI_BRANCHES = {"dev": "develop", "prod": "main"}
# Kubernetes object names (worker sets, ServiceAccounts) cannot contain underscores.
K8S_NAME_PATTERN = r"[a-z0-9]([-a-z0-9]*[a-z0-9])?"
ALLOWED_EXECUTORS = ("CeleryExecutor", "KubernetesExecutor")
ALLOWED_FAB_ROLES = ("Viewer", "User", "Op")
GUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

RELEASE_PREFIX = "airflow3"
WASB_BUNDLE_CLASSPATH = "airflow.providers.microsoft.azure.bundles.wasb.WasbDagBundle"
DAGS_CONTAINER = "dags"
BUNDLE_REFRESH_SECONDS = 60
TEAM_ROLE_PREFIX = "team__"  # FAB role that marks team membership, e.g. team__cat_dev
PLATFORM_CONFIGMAP = f"{RELEASE_PREFIX}-platform-teams"
# Per-team KubernetesExecutor pod templates (ConfigMaps from helm/airflow-team), mounted
# into the scheduler at <root>/<team_env>/pod_template_file.yaml.
POD_TEMPLATES_ROOT = "/opt/airflow/pod_templates/teams"

logger = logging.getLogger(__name__)


class ConfigError(ValueError):
    """Raised when teams.yaml is invalid."""


def k8s_name(team_env: str) -> str:
    return team_env.replace("_", "-")


def worker_sa_name(team_env: str) -> str:
    return f"{RELEASE_PREFIX}-worker-{k8s_name(team_env)}"


def pod_template_configmap(team_env: str) -> str:
    """Must match helm/airflow-team/templates/pod-template.yaml."""
    return f"{RELEASE_PREFIX}-pod-template-{k8s_name(team_env)}"


def load(path: Path) -> dict:
    with path.open() as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or "teams" not in data or "platform" not in data:
        raise ConfigError(f"{path}: top-level 'platform' and 'teams' keys are required")
    return data


def _guid(value: object, where: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(GUID_PATTERN, value):
        raise ConfigError(f"{where}: expected an Entra object ID (GUID), got {value!r}")
    return value


def _executors(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: executors must be a non-empty list")
    for ex in value:
        if ex not in ALLOWED_EXECUTORS:
            raise ConfigError(f"{where}: unsupported executor {ex!r}; allowed {ALLOWED_EXECUTORS}")
    if len(set(value)) != len(value):
        raise ConfigError(f"{where}: duplicate executors are not allowed by Airflow")
    return list(value)


def team_envs(data: dict, env: str) -> list[dict]:
    """Return validated, flattened team sub-environments for one platform env."""
    platform = data["platform"]
    default_execs = _executors(platform.get("default_executors"), "platform.default_executors")
    default_ws = platform.get("default_worker_set") or {}
    result: list[dict] = []
    seen: set[str] = set()

    for team, spec in sorted((data.get("teams") or {}).items()):
        where = f"teams.{team}"
        if not re.fullmatch(TEAM_KEY_PATTERN, str(team)):
            raise ConfigError(f"{where}: team key must be lower-case alphanumeric (no '_' or '-')")
        spec = spec or {}
        fab_role = spec.get("fab_role", "User")
        if fab_role not in ALLOWED_FAB_ROLES:
            raise ConfigError(f"{where}.fab_role: {fab_role!r} not in {ALLOWED_FAB_ROLES}")
        if "ci_principal_ids" in spec:
            raise ConfigError(
                f"{where}.ci_principal_ids: replaced by dag_repo (Terraform creates the CI identity)"
            )
        dag_repo = spec.get("dag_repo")
        if dag_repo is not None and not re.fullmatch(REPO_PATTERN, str(dag_repo)):
            raise ConfigError(f"{where}.dag_repo: expected a GitLab project path, got {dag_repo!r}")
        subenvs = (spec.get("envs") or {}).get(env) or {}
        if subenvs:
            group = _guid((spec.get("entra_groups") or {}).get(env), f"{where}.entra_groups.{env}")

        for subenv, sub in sorted(subenvs.items()):
            sub = sub or {}
            team_env = f"{team}_{subenv}"
            swhere = f"{where}.envs.{env}.{subenv}"
            if not re.fullmatch(SUBENV_PATTERN, str(subenv)):
                raise ConfigError(f"{swhere}: subenv must match {SUBENV_PATTERN} (no '_' or '-')")
            ci_branch = sub.get("ci_branch", DEFAULT_CI_BRANCHES.get(subenv))
            if dag_repo and ci_branch is None:
                raise ConfigError(
                    f"{swhere}.ci_branch: required for subenvs other than {sorted(DEFAULT_CI_BRANCHES)}"
                )
            if ci_branch is not None and not re.fullmatch(BRANCH_PATTERN, str(ci_branch)):
                raise ConfigError(f"{swhere}.ci_branch: invalid branch name {ci_branch!r}")
            if not re.fullmatch(TEAM_NAME_PATTERN, team_env):
                raise ConfigError(f"{swhere}: {team_env!r} violates Airflow team name rule")
            if not re.fullmatch(K8S_NAME_PATTERN, k8s_name(team_env)):
                raise ConfigError(f"{swhere}: {team_env!r} is not a valid Kubernetes name")
            if team_env in seen:
                raise ConfigError(f"{swhere}: duplicate team_env {team_env!r}")
            seen.add(team_env)
            ws = {**default_ws, **(sub.get("worker_set") or {})}
            if int(ws.get("min_replicas", 0)) > int(ws.get("max_replicas", 1)):
                raise ConfigError(f"{swhere}.worker_set: min_replicas > max_replicas")
            result.append(
                {
                    "team": team,
                    "team_env": team_env,
                    "executors": _executors(sub.get("executors", default_execs), f"{swhere}.executors"),
                    "entra_group": group,
                    "fab_role": fab_role,
                    "ci": {"repo": dag_repo, "branch": ci_branch} if dag_repo else None,
                    "worker_set": ws,
                }
            )
    if not result:
        raise ConfigError(f"no team sub-environments defined for env {env!r}")
    return result


def executor_string(platform: dict, envs: list[dict]) -> str:
    # Format verified against airflow/executors/executor_loader.py (3.4.0):
    # "<global list>;<team>=<list>;..." where the first executor of each list is the default.
    parts = [",".join(platform["default_executors"])]
    parts += [f"{e['team_env']}={','.join(e['executors'])}" for e in envs]
    return ";".join(parts)


def bundle_config(envs: list[dict]) -> list[dict]:
    return [
        {
            "name": e["team_env"],
            "classpath": WASB_BUNDLE_CLASSPATH,
            "kwargs": {
                "wasb_conn_id": "wasb_default",
                "container_name": DAGS_CONTAINER,
                "prefix": f"{e['team_env']}/",
                "refresh_interval": BUNDLE_REFRESH_SECONDS,
            },
            "team_name": e["team_env"],
        }
        for e in envs
    ]


def roles_mapping(data: dict, env: str, envs: list[dict]) -> dict[str, list[str]]:
    """FAB AUTH_ROLES_MAPPING: Entra group object ID -> FAB role names."""
    mapping: dict[str, list[str]] = {}
    for e in envs:
        roles = mapping.setdefault(e["entra_group"], [e["fab_role"]])
        if e["fab_role"] not in roles:
            roles.append(e["fab_role"])
        roles.append(f"{TEAM_ROLE_PREFIX}{e['team_env']}")
    admin = _guid((data["platform"].get("admin_groups") or {}).get(env), f"platform.admin_groups.{env}")
    mapping.setdefault(admin, []).append("Admin")
    return mapping


def worker_sets(envs: list[dict]) -> list[dict]:
    sets = []
    for e in envs:
        if "CeleryExecutor" not in e["executors"]:
            continue
        ws = e["worker_set"]
        sets.append(
            {
                "name": k8s_name(e["team_env"]),
                # task_policy in airflow_local_settings.py forces task.queue = team_env.
                "queue": e["team_env"],
                "serviceAccount": {"name": worker_sa_name(e["team_env"])},
                # Set items replace (not merge) workers.labels, so repeat the WI label here.
                # team + executor labels select the team's NetworkPolicies (helm/airflow-team).
                "labels": {
                    "azure.workload.identity/use": "true",
                    "airflow3.platform/team": e["team_env"],
                    "airflow3.platform/executor": "celery",
                },
                "keda": {
                    "enabled": True,
                    "minReplicaCount": int(ws.get("min_replicas", 0)),
                    "maxReplicaCount": int(ws.get("max_replicas", 5)),
                },
            }
        )
    return sets


def kubernetes_executor_config(envs: list[dict]) -> dict[str, dict]:
    """One [<team_env>=kubernetes_executor] section per team_env.

    Team-scoped executor sections do not fall back to [kubernetes_executor], so every key the
    executor needs is repeated, with the same templated values the chart uses (values.yaml).
    The pod template comes from the team's helm/airflow-team release: it runs as the team's
    ServiceAccount (team Azure identity) and carries no metadata-DB credentials.
    """
    return {
        f"{e['team_env']}=kubernetes_executor": {
            "namespace": "{{ .Release.Namespace }}",
            "pod_template_file": f"{POD_TEMPLATES_ROOT}/{e['team_env']}/pod_template_file.yaml",
            "worker_container_repository": "{{ .Values.images.airflow.repository | default .Values.defaultAirflowRepository }}",
            "worker_container_tag": "{{ .Values.images.airflow.tag | default .Values.defaultAirflowTag }}",
            "multi_namespace_mode": "False",
            "delete_worker_pods": "True",
            "delete_worker_pods_on_failure": "False",
            "worker_pods_creation_batch_size": 16,
        }
        for e in envs
        if "KubernetesExecutor" in e["executors"]
    }


def scheduler_pod_template_mounts(envs: list[dict]) -> dict:
    k8s_envs = [e["team_env"] for e in envs if "KubernetesExecutor" in e["executors"]]
    return {
        # optional: the scheduler must start before a new team's release exists.
        "extraVolumes": [
            {
                "name": f"pod-template-{k8s_name(t)}",
                "configMap": {"name": pod_template_configmap(t), "optional": True},
            }
            for t in k8s_envs
        ],
        "extraVolumeMounts": [
            {
                "name": f"pod-template-{k8s_name(t)}",
                "mountPath": f"{POD_TEMPLATES_ROOT}/{t}",
                "readOnly": True,
            }
            for t in k8s_envs
        ],
    }


def render(data: dict, env: str) -> tuple[dict, list[str], dict]:
    envs = team_envs(data, env)
    team_list = [e["team_env"] for e in envs]
    values = {
        "config": {
            "core": {"multi_team": "True"},
            "dag_processor": {
                # Set directly: chart 1.22.0's dagProcessor.dagBundleConfigList schema has no team_name.
                "dag_bundle_config_list": json.dumps(bundle_config(envs), separators=(",", ":")),
            },
            **kubernetes_executor_config(envs),
        },
        "scheduler": scheduler_pod_template_mounts(envs),
        "workers": {"celery": {"sets": worker_sets(envs)}},
        "extraConfigMaps": {
            PLATFORM_CONFIGMAP: {
                "data": yaml.safe_dump(
                    {
                        # Chart 1.22.0 rejects ';team=' in `executor` (schema) and any
                        # config.core.executor that differs from it (NOTES.txt), so the per-team
                        # string is delivered as an env var, which overrides airflow.cfg.
                        "AIRFLOW__CORE__EXECUTOR": executor_string(data["platform"], envs),
                        "AIRFLOW_PLATFORM_TEAM_ENVS": ",".join(team_list),
                        "AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING": json.dumps(
                            roles_mapping(data, env, envs), sort_keys=True
                        ),
                    },
                    sort_keys=True,
                ),
            }
        },
    }
    tfvars = {
        "team_envs": team_list,
        "team_ci": {e["team_env"]: e["ci"] for e in envs if e["ci"]},
    }
    return values, team_list, tfvars


def main(argv: list[str] | None = None) -> int:
    repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--teams-file", type=Path, default=repo / "config" / "teams.yaml")
    parser.add_argument("--out", type=Path, help="output dir (default build/<env>)")
    parser.add_argument("--check", action="store_true", help="validate only, write nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)-20s | %(filename)s:%(lineno)-4d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        values, team_list, tfvars = render(load(args.teams_file), args.env)
    except ConfigError:
        logger.exception("invalid teams file=%s", args.teams_file)
        return 1

    if args.check:
        logger.info("valid env=%s teams=%s", args.env, ",".join(team_list))
        return 0

    out = args.out or repo / "build" / args.env
    out.mkdir(parents=True, exist_ok=True)
    header = "# GENERATED by scripts/render_team_config.py from config/teams.yaml. Do not edit.\n"
    (out / "team-values.yaml").write_text(header + yaml.safe_dump(values, sort_keys=False, width=1000))
    (out / "teams.txt").write_text("\n".join(team_list) + "\n")
    (out / "terraform.auto.tfvars.json").write_text(json.dumps(tfvars, indent=2) + "\n")
    logger.info("rendered env=%s teams=%d out=%s", args.env, len(team_list), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
