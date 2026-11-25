"""FAB auth config for the Airflow 3 API server: Microsoft Entra ID (OIDC) login.

Injected via the chart's apiServer.apiServerConfig (helm --set-file). Values come from env:
  AIRFLOW3_ENTRA_TENANT_ID / AIRFLOW3_ENTRA_CLIENT_ID    non-secret, from Helm values
  AIRFLOW3_ENTRA_CLIENT_SECRET                           Kubernetes Secret (synced from Key Vault)
  AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING                    rendered from config/teams.yaml

Entra app registration requirements:
  - Redirect URI: https://<ui_fqdn>/auth/oauth-authorized/azure
  - Token configuration: emit "groups" claim (Security groups, as group object IDs) in the ID token.
    Users in >200 groups get an overage claim instead; assign the app's groups explicitly
    ("Groups assigned to the application") to avoid that.
"""

from __future__ import annotations

import json
import os

from flask_appbuilder.security.manager import AUTH_OAUTH

AUTH_TYPE = AUTH_OAUTH

# Unmapped users get "Public" (no access). Roles are recomputed from groups on every login,
# so removing someone from an Entra group revokes access at their next login.
AUTH_USER_REGISTRATION = True
AUTH_USER_REGISTRATION_ROLE = "Public"
AUTH_ROLES_SYNC_AT_LOGIN = True
PERMANENT_SESSION_LIFETIME = 8 * 3600

# Entra group object ID -> ["User", "team__cat_dev", ...]. "team__<team_env>" roles are read by
# platform_auth.team_fab_auth_manager.TeamAwareFabAuthManager to scope team access.
AUTH_ROLES_MAPPING = json.loads(os.environ["AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING"])
# FAB (provider 3.10.x) reads role keys for azure from this claim of the validated ID token.
AUTH_OAUTH_ROLE_KEYS = {"azure": "groups"}

_TENANT = os.environ["AIRFLOW3_ENTRA_TENANT_ID"]
_AUTHORITY = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0"

OAUTH_PROVIDERS = [
    {
        "name": "azure",
        "icon": "fa-windows",
        "token_key": "access_token",
        "remote_app": {
            "client_id": os.environ["AIRFLOW3_ENTRA_CLIENT_ID"],
            "client_secret": os.environ["AIRFLOW3_ENTRA_CLIENT_SECRET"],
            # Tenant-specific endpoints: FAB derives the expected token issuer from them.
            "api_base_url": f"{_AUTHORITY}/",
            "access_token_url": f"{_AUTHORITY}/token",
            "authorize_url": f"{_AUTHORITY}/authorize",
            "request_token_url": None,
            "client_kwargs": {"scope": "openid email profile", "tenant_id": _TENANT},
        },
    }
]
