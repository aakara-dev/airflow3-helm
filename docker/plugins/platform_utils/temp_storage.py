"""Team-scoped helpers for the ephemeral `temp` blob container.

Blobs in `temp` are deleted by a lifecycle rule 7 days after last modification
(terraform/storage.tf). Every team writes under its own `<team_env>/` prefix.
Authentication uses the pod's Workload Identity through the `wasb_default` connection.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

TEMP_CONTAINER = "temp"


def temp_blob_name(team_env: str, *parts: str) -> str:
    """Return `<team_env>/<parts...>`, refusing path traversal outside the team prefix."""
    if not team_env or "/" in team_env:
        raise ValueError(f"invalid team_env {team_env!r}")
    cleaned = [p.strip("/") for p in parts if p and p.strip("/")]
    if any(seg in ("..", ".") for p in cleaned for seg in p.split("/")):
        raise ValueError("path traversal is not allowed in temp blob names")
    return "/".join([team_env, *cleaned])


def upload_temp_file(team_env: str, local_path: str, *parts: str, conn_id: str = "wasb_default") -> str:
    """Upload a local file to temp/<team_env>/<parts...> and return the blob name."""
    from airflow.providers.microsoft.azure.hooks.wasb import WasbHook

    blob_name = temp_blob_name(team_env, *parts)
    WasbHook(wasb_conn_id=conn_id).load_file(local_path, TEMP_CONTAINER, blob_name, overwrite=True)
    logger.info("uploaded temp blob container=%s blob=%s", TEMP_CONTAINER, blob_name)
    return blob_name
