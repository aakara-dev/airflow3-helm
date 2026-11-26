# Airflow 3.4 multi-team platform on AKS

One shared Apache Airflow 3.4.0 instance per environment (`nonprod`, `prod`) on an existing AKS
cluster. All teams share the backend (scheduler, workers, storage, identity). Airflow's
multi-team mode plus a team-aware auth manager give each team its own view: in the UI and REST
API a team sees only its own DAGs, connections, variables and pools.

It runs alongside the existing Airflow 2 deployment without touching it: its own database on the
shared PG16 server, its own namespace (`airflow3`), optionally its own tainted node pools.

| Environment | Branch | Airflow teams (`<team>_<subenv>`) |
|---|---|---|
| nonprod | `develop` (automatic) | `cat_dev`, `cat_uat`, `dog_dev`, `dog_intg`, `dog_uat`, `fox_dev` |
| prod | `main` (manual approval) | `cat_prod`, `dog_prod` |

## Layout

```
terraform/                 main.tf wires the modules; postgres.tf, dns.tf, nodepools.tf
  modules/storage/         storage account, containers, lifecycle, blob private endpoint
  modules/keyvault/        Key Vault, Airflow secrets, vault private endpoint
  modules/identity/        one workload identity, federated credentials, role assignments
  envs/*.tfvars.example    per-environment inputs (copy to envs/<env>.tfvars)
docker/                    platform image: providers, DAG policy, team-aware auth manager
k8s/                       namespace, shared worker ServiceAccount, Key Vault CSI secret sync
helm/                      chart 1.22.0 overrides; values-<env>.yaml holds the teams
templates/team-dag-deploy.gitlab-ci.yml   reusable pipeline for team DAG repos
scripts/ci/                CI job scripts (build, deploy, verify)
```

## How team separation works

| What | How |
|---|---|
| Team membership | Entra group -> FAB roles at every login (`AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING` in `helm/values-<env>.yaml`). `team__<team_env>` decides which team's resources a user sees. The base role (`User`, `Viewer`, `Op`) decides what they can do with them. `Admin` sees everything. |
| UI / REST API | `TeamAwareFabAuthManager` (`docker/platform_auth/`) checks team membership on top of FAB's permission check. It also filters the DAG, connection, variable and pool lists to the user's teams. Team-less (platform) connections, variables and pools are visible to all, and only `Admin` can change them. |
| DAGs | One `WasbDagBundle` per team_env reads `dags/<team_env>/`, and its `team_name` ties those DAGs to the team. `dag_policy` requires DAG IDs to start with `<team_env>_`. |
| Execution | Each team_env has its own Celery worker set on its own queue, scaled by KEDA from 0. `task_policy` forces `task.queue = <team_env>`. Heavy tasks use `executor="KubernetesExecutor"`. |
| Backend | Shared: one workload identity, one storage account, one Redis, one metadata DB. This is intentional, because the teams are internal. |

## Add a team or sub-environment

Edit `helm/values-<env>.yaml`. Each step is a line or two:
1. Add a bundle to `config.dag_processor.dag_bundle_config_list` (`name` = `team_name` = `<team_env>`, prefix `<team_env>/`).
2. Add `<team_env>=CeleryExecutor,KubernetesExecutor` to `AIRFLOW__CORE__EXECUTOR`, and the name to `AIRFLOW_PLATFORM_TEAM_ENVS`.
3. Add `team__<team_env>` to the team's Entra group in `AIRFLOW_PLATFORM_AUTH_ROLES_MAPPING` (new team = new group entry).
4. Add a worker set with `queue: <team_env>` under `workers.celery.sets`.
5. Optional: add the team's CI principal to `team_ci_principals` in `terraform/envs/<env>.tfvars`. It can then write only to `dags/<team_env>/`.

Merge. The deploy creates the Airflow team and its `team__<team_env>` role (`helm/bootstrap/`). The team adds the CI template to its repo; see the header of `templates/team-dag-deploy.gitlab-ci.yml`.

## Prerequisites (one time, per environment)

1. **AKS**:
   - OIDC issuer and Workload Identity enabled.
   - The Key Vault CSI add-on: `az aks enable-addons --addons azure-keyvault-secrets-provider -n <aks> -g <rg>`.
   - KEDA (add-on or chart).
   - An internal ingress controller (class `nginx-internal`) whose private IP goes into `ingress_private_ip`.
2. **Entra app registration for UI login**:
   - Redirect URI `https://<ui_fqdn>/auth/oauth-authorized/azure`, with the `groups` claim in the ID token.
   - Its client ID goes into `entra_client_id`.
   - Its client secret goes into the masked CI variable `TF_VAR_entra_client_secret`. Terraform stores it in Key Vault.
3. **Deployment app registration** for CI (`ARM_CLIENT_ID`, `ARM_TENANT_ID`, `ARM_SUBSCRIPTION_ID`; no secret):
   - Federated credentials for this project: issuer = your GitLab URL, audience `api://AzureADTokenExchange`, subjects `project_path:<group>/<repo>:ref_type:branch:ref:develop` and `...:ref:main`.
   - Roles: Contributor on the platform resource group and on AKS (node pools); User Access Administrator or Role Based Access Control Administrator; Private DNS Zone Contributor; Network Contributor on the node and private-endpoint subnets; AcrPush plus ACR Tasks; AKS RBAC to deploy into the namespace.
4. **PG admin password** in the masked CI variable `TF_VAR_postgres_admin_password`.
5. **Network**:
   - Runners must reach the PG server (5432), and the storage account and Key Vault data planes. Use `allowed_ip_ranges` (runner egress) or private runners.
   - With `public_network_access_enabled = true` and empty allow-lists, nothing gets through.
   - Prod uses private endpoints: set `private_endpoint_subnet_id`, `blob_private_dns_zone_id` and `vault_private_dns_zone_id`.
6. **TLS**: the Secret `airflow3-tls` must exist in the namespace, from cert-manager or a pre-provisioned certificate.
7. **Inputs**: copy `terraform/envs/<env>.tfvars.example` to `terraform/envs/<env>.tfvars` and replace every placeholder. CI reads that file, so commit it, or provide it to the pipeline. It contains no secrets. Do the same for the placeholder group IDs in `helm/values-<env>.yaml`.

On a brand-new Key Vault, the first `terraform apply` can fail writing secrets while the role assignment propagates. Re-run the pipeline.

## Pipeline

`validate` → `build-image` → `terraform-plan` → `terraform-apply` (+ `render-tf-values`) → `helm-deploy` → `verify`

- **Image tag**: `3.4.0-py3.12-<sha of last commit touching docker/>`. `build-image` skips existing tags. Otherwise it runs the image tests in ACR (`--target test`), then builds and pushes.
- **helm-deploy**:
  1. Applies `k8s/` (namespace, ServiceAccount, Key Vault CSI secret sync) and waits for the secrets.
  2. Runs bootstrap `pre` (`airflow db migrate` + create teams).
  3. Runs `helm upgrade --install --rollback-on-failure --wait`.
  4. Runs bootstrap `post` (`teams sync`, `team__*` roles, `teams verify`).
- **prod**: `terraform-apply` and `helm-deploy` are manual. Protect the `prod` environment in GitLab.
- **Azure auth**: GitLab OIDC only. No client secret is stored anywhere.

### Local checks (no Azure changes)

```bash
uv sync --frozen
uv run ruff check . && uv run ruff format --check . && uv run pytest
terraform -chdir=terraform init -backend=false && terraform -chdir=terraform validate
docker build --target test docker/                       # policy + auth manager tests in the image
mkdir -p build/nonprod
uv run scripts/tf_outputs_to_values.py scripts/tests/fixtures/tf-outputs.sample.json build/nonprod/tf-values.yaml
helm template airflow3 apache-airflow/airflow --version 1.22.0 -n airflow3 \
  -f helm/values-base.yaml -f helm/values-nonprod.yaml -f build/nonprod/tf-values.yaml \
  --set-string defaultAirflowTag=local --set-file apiServer.apiServerConfig=helm/webserver_config.py
```

## Runbook

### Roll back a release
```bash
helm -n airflow3 history airflow3
helm -n airflow3 rollback airflow3 <REVISION> --wait
```
Database migrations are forward-only. Do not roll the image back across an Airflow minor version.

### Restore DAGs deleted by a bad sync
Blob soft delete keeps deleted blobs for 7 days. In the portal, open the `dags` container, choose "Show deleted blobs", and undelete under `<team_env>/`. Alternatively, re-run the team pipeline from a good commit.

### A team's DAGs do not show up
```bash
kubectl -n airflow3 logs deploy/airflow3-dag-processor -c dag-processor --tail=200 | grep -i <team_env>
kubectl -n airflow3 exec deploy/airflow3-scheduler -c scheduler -- airflow dags list-import-errors -B <team_env>
```
The usual cause is a DAG policy violation, e.g. `must be prefixed with '<team_env>_'`.

### Secrets are missing or the deploy waits on "secret sync"
```bash
kubectl -n airflow3 describe pod -l app.kubernetes.io/name=airflow3-secret-sync | tail -20
```
The events name the cause: the identity lacks `Key Vault Secrets User`, the vault firewall blocks AKS, or a secret name is wrong. After rotating a secret in Key Vault, restart the Airflow deployments once the CSI driver has refreshed the Secret.

## Known limitations

- **Multi-team is experimental in Airflow 3.4.** FAB is not on the list of multi-team auth managers. `TeamAwareFabAuthManager` fills that gap, was checked against Airflow 3.4.0 / FAB 3.10.2, and must be re-checked on every Airflow or FAB upgrade.
- **Separation is in the UI/API, not the backend.** By design, any team's task can read any blob and use the shared identity. That is fine for internal teams; it is not a security boundary.
- **`wasb_default` is a global connection** (`team_name` NULL), usable by every team.
- **Bundle storage path**: the DAG policy derives the team from `[dag_processor] dag_bundle_storage_path` (`/opt/airflow/dag_bundles`). Do not change it in one place only.
