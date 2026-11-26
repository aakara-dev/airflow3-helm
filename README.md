# Airflow 3.4 multi-team platform on AKS

This repo deploys a shared Apache Airflow 3.4.0 instance per environment (`nonprod`, `prod`) onto an existing AKS cluster. Every team uses the instance for its environment, and teams are isolated from each other by Airflow's multi-team mode.

It runs alongside the existing Airflow 2 deployment without touching it:
- It creates its own database on the shared PG16 server and never references the Airflow 2 database.
- It has its own namespace (`airflow3`).
- It can optionally run on its own tainted node pools.

| Environment | Branch | Team sub-environments (= Airflow teams) |
|---|---|---|
| nonprod | `develop` (automatic) | `cat_dev`, `cat_uat`, `dog_dev`, `dog_intg`, `dog_uat`, `fox_dev` |
| prod | `main` (manual approval) | `cat_prod`, `dog_prod` |

## Layout

```
config/teams.yaml                  single source of truth for teams
scripts/render_team_config.py      teams.yaml -> Helm values, teams.txt, Terraform tfvars
scripts/tf_outputs_to_values.py    terraform outputs -> Helm values (non-secret identifiers only)
scripts/ci/                        CI job scripts (build, deploy, verify)
terraform/                         storage, PG role+DB, identity/RBAC, DNS, optional node pools
docker/                            platform image: providers, cluster policies, team-aware auth, plugins
helm/                              chart 1.22.0 values, webserver_config.py, bootstrap Job
templates/team-dag-deploy.gitlab-ci.yml   reusable pipeline for team DAG repos
```

## How team isolation works

| Layer | Mechanism |
|---|---|
| DAG code | One `WasbDagBundle` per team, named after the team, reading only `dags/<team_env>/`. The team's CI identity may write only under that prefix (ABAC condition). |
| DAG IDs | `dag_policy` requires `<team_env>_` as the prefix. The team is taken from the bundle path, so a team cannot register DAG IDs in another team's namespace. |
| UI / REST API | `TeamAwareFabAuthManager` (`docker/platform_auth/`). It runs FAB's normal permission check and also requires membership of the resource's team. Membership comes from FAB roles `team__<team_env>`, which are mapped from Entra groups at every login. List endpoints for DAGs, Connections, Variables and Pools only return the caller's teams plus platform rows. Only `Admin` may create, change or delete platform (team-less) Connections, Variables and Pools. |
| Object names | Team Connections, Variables and Pools must be named `<team_env>_<name>` (lowercase, digits, `_`, `-`). ORM hooks in `airflow_local_settings.py` reject anything else with HTTP 400 from the UI/API, and with an error from the CLI. At parse time, `dag_policy` rejects tasks and callbacks that reference another team's `*conn_id` or pool. Allowed exceptions: `default_pool`, `default_pool_<team_env>`, and platform connections listed in `AIRFLOW_PLATFORM_CONN_IDS` (default `wasb_default`). |
| Execution | Each team gets its own Celery worker set on its own queue, scaled by KEDA from 0. `task_policy` forces `task.queue = <team_env>`. Heavy tasks use `executor="KubernetesExecutor"` and run in their own pod. |
| Resources | Default limits for KubernetesExecutor pods, a namespace `ResourceQuota` and `LimitRange`, and per-set KEDA maximums. |

## Prerequisites (one time, per environment)

1. **AKS**:
   - OIDC issuer and Workload Identity enabled.
   - The KEDA add-on (or KEDA) installed; it provides the `ScaledObject` CRDs.
   - An internal ingress controller (class `nginx-internal`) with a private IP. That IP goes into `ingress_private_ip`.
2. **Key Vault** (RBAC mode) must already contain:
   - The PG admin password, named by `postgres_admin_password_secret_name`.
   - The Entra app client secret, named by `entra_client_secret_name`.
3. **Entra app registration**:
   - Redirect URI: `https://<ui_fqdn>/auth/oauth-authorized/azure`.
   - ID token must include the `groups` claim (security groups, as object IDs).
   - Put the client ID into `entra_client_id` in `envs/<env>.tfvars`.
4. **Deployment SP** (GitLab variables `ARM_*`) needs these roles:
   - Contributor on the platform resource group.
   - Contributor on the AKS cluster (for the node pools).
   - User Access Administrator, or Role Based Access Control Administrator, for the role assignments.
   - Key Vault Secrets Officer.
   - Private DNS Zone Contributor.
   - Network Contributor on the node and private-endpoint subnets.
   - AcrPush on ACR, plus permission to run ACR Tasks.
   - AKS RBAC to deploy into the namespace.
5. **Network**:
   - The GitLab runners must reach the PG server (5432) for the `postgresql` provider.
   - They must also reach the storage account. Add runner egress IPs to `storage_allowed_ip_ranges`, or use private runners.
6. **TLS**: the Secret `airflow3-tls` must exist in the namespace, from cert-manager or a pre-provisioned certificate. The deploy job fails fast if it is missing.
7. **Team CI identities**:
   - Each team's managed identity or SP (`ci_principal_ids` in `teams.yaml`) needs a federated credential for its GitLab project (issuer = your GitLab URL, subject = `project_path:<group>/<repo>:ref_type:branch:ref:<branch>`).
   - Terraform grants the ABAC-scoped blob role; it does not create these identities.
8. **Real values**: replace the placeholder names and GUIDs (`00000000-...`) in `terraform/envs/*.tfvars`, `terraform/envs/*.backend.hcl` and `config/teams.yaml`.

## Pipeline

`validate` → `build-image` → `terraform-plan` → `terraform-apply` (+ `render-tf-values`) → `helm-deploy` → `verify`

- **Image tag**: `3.4.0-py3.12-<sha of last commit touching docker/>`.
  - `build-image` skips the build if the tag already exists. Otherwise it runs the image tests in ACR (`--target test`), then builds and pushes.
- **helm-deploy**:
  1. Syncs Key Vault secrets into Kubernetes Secrets without echoing them.
  2. Runs bootstrap phase `pre` (`airflow db migrate` + `airflow teams create`). This must happen before `helm upgrade`, because the scheduler rejects executor config for teams that are not in the DB.
  3. Runs `helm upgrade --install --rollback-on-failure --wait`.
  4. Runs bootstrap phase `post` (`airflow teams sync`, `team__*` roles, `airflow teams verify`).
- **prod**: `terraform-apply` and `helm-deploy` are manual. Protect the `prod` environment in GitLab so only approvers can run them.

### Local checks (no Azure changes)

```bash
uv sync --frozen
uv run ruff check . && uv run ruff format --check . && uv run pytest     # expect: 13 passed
uv run scripts/render_team_config.py --env nonprod                        # writes build/nonprod/
terraform -chdir=terraform init -backend=false && terraform -chdir=terraform validate
docker build --target test docker/                                        # runs policy/auth tests
uv run scripts/tf_outputs_to_values.py scripts/tests/fixtures/tf-outputs.sample.json build/nonprod/tf-values.yaml
helm template airflow3 apache-airflow/airflow --version 1.22.0 -n airflow3 \
  -f helm/values-base.yaml -f helm/values-nonprod.yaml \
  -f build/nonprod/team-values.yaml -f build/nonprod/tf-values.yaml \
  --set-string defaultAirflowTag=local --set-file apiServer.apiServerConfig=helm/webserver_config.py
```

## Runbook

### Add a team or sub-environment
1. Add it to `config/teams.yaml`, then run `uv run scripts/render_team_config.py --env nonprod --check`.
2. Merge to `develop`. Terraform adds the worker ServiceAccount federated credential and the CI ABAC role. The deploy creates the team, its bundle, its worker set and its role.
3. The team adds the CI template to its repo (see the header of `templates/team-dag-deploy.gitlab-ci.yml`).

Limit: one managed identity holds at most 20 federated credentials. The platform uses 7, so there is room for 13 team sub-environments per instance.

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
The usual cause is a cluster policy violation, e.g. `must be prefixed with '<team_env>_'`.

## Known limitations

- **Multi-team is experimental in Airflow 3.4.** FAB is not on the list of multi-team auth managers. `TeamAwareFabAuthManager` fills that gap, was checked against Airflow 3.4.0 / FAB 3.10.2, and must be re-checked on every Airflow or FAB upgrade.
- **One shared managed identity for all pods in an instance.** Any team's task can technically read any blob in the account through Workload Identity, including other teams' DAG folders, logs and temp files. Team isolation for storage is enforced in Airflow (bundles, policies, auth), not in Azure RBAC. If that's not acceptable, give each worker set its own identity with ABAC conditions: the chart allows a per-set ServiceAccount, and the renderer already names them per team.
- **`wasb_default` is a global connection** (environment-provided, `team_name` NULL), so every team can use it. Team-specific connections should be created with a team assigned.
- **The ABAC condition limits team CI writes and deletes, not reads.** `List Blobs` cannot be filtered by blob path.
- **Bundle storage path**: the cluster policies derive the team from `[dag_processor] dag_bundle_storage_path` (`/opt/airflow/dag_bundles`). Do not change it in one place only.
