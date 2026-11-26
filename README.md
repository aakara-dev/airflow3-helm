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
helm/airflow-team/                 per-team_env chart: KubernetesExecutor ServiceAccount + pod template
helm/platform/                     Key Vault CSI SecretProviderClass + secret-sync pod
templates/team-dag-deploy.gitlab-ci.yml   reusable pipeline for team DAG repos
```

## How team isolation works

| Layer | Mechanism |
|---|---|
| DAG code | One `WasbDagBundle` per team, named after the team, reading only `dags/<team_env>/`. The team's CI identity may write only under that prefix (ABAC condition). Each team_env has its own dag-processor (`--bundle-name`) and triggerer (`--team-name`) from `helm/airflow-team`, running under the team's identity, so parse-time and trigger code never runs alongside another team's. |
| DAG IDs | `dag_policy` requires `<team_env>_` as the prefix. The team is taken from the bundle path, so a team cannot register DAG IDs in another team's namespace. |
| UI / REST API | `TeamAwareFabAuthManager` (`docker/platform_auth/`). It runs FAB's normal permission check and also requires membership of the resource's team. Membership comes from FAB roles `team__<team_env>`, which are mapped from Entra groups at every login. List endpoints for DAGs, Connections, Variables and Pools only return the caller's teams plus platform rows. Only `Admin` may create, change or delete platform (team-less) Connections, Variables and Pools. |
| Object names | Team Connections, Variables and Pools must be named `<team_env>_<name>` (lowercase, digits, `_`, `-`). ORM hooks in `airflow_local_settings.py` reject anything else with HTTP 400 from the UI/API, and with an error from the CLI. At parse time, `dag_policy` rejects tasks and callbacks that reference another team's `*conn_id` or pool. Allowed exceptions: `default_pool`, `default_pool_<team_env>`, and platform connections listed in `AIRFLOW_PLATFORM_CONN_IDS` (default `wasb_default`). |
| Execution | Each team gets its own Celery worker set on its own queue, scaled by KEDA from 0. `task_policy` forces `task.queue = <team_env>`. Heavy tasks use `executor="KubernetesExecutor"` and run in their own pod. |
| Azure storage | Each team_env's Celery workers and KubernetesExecutor pods run under its own managed identity (`terraform/identity.tf`). ABAC conditions limit that identity to read `dags/<team_env>/` and read/write `logs/task-logs/dag_id=<team_env>_*` and `temp/<team_env>/`. KubernetesExecutor pods use a per-team pod template (`helm/airflow-team`) without metadata-DB or Fernet credentials. Only the Key Vault CSI sync pod can read Airflow secrets. |
| Network | NetworkPolicies from the chart, plus per-team policies (`helm/airflow-team/templates/networkpolicy.yaml`). Team pods accept traffic only from their own team and the API server. Team task pods (Celery and KubernetesExecutor) can reach only DNS, the Execution API, StatsD and HTTPS; Celery workers can also reach Redis. No rule admits the metadata DB: Celery results live in Redis db 1. |
| Pods | `pod_mutation_hook` re-applies these to every launched pod, whatever `executor_config` asked for: the team's ServiceAccount and labels, the worker pool, no hostPath, no privileges and no host namespaces. Chart and team pods run non-root with RuntimeDefault seccomp and no capabilities. The namespace warns and audits on PSA `restricted` and enforces `baseline`. |
| Resources | Default limits for KubernetesExecutor pods, a namespace `ResourceQuota` and `LimitRange`, and per-set KEDA maximums. |

## Prerequisites (one time, per environment)

1. **AKS**:
   - OIDC issuer and Workload Identity enabled.
   - The Key Vault CSI add-on: `az aks enable-addons --addons azure-keyvault-secrets-provider -n <aks> -g <rg>`. Platform secrets reach the cluster only through it (`helm/platform/secret-sync.yaml`), and the deploy job stops if it is missing.
   - The KEDA add-on (or KEDA) installed; it provides the `ScaledObject` CRDs.
   - An internal ingress controller (class `nginx-internal`) with a private IP. That IP goes into `ingress_private_ip`. Set its namespace in `apiServer.networkPolicy.ingress.from` in `helm/values-base.yaml` (placeholder `ingress-nginx-internal`), otherwise the API server NetworkPolicy blocks the UI.
   - A CNI that enforces NetworkPolicy (Azure CNI with Azure or Cilium network policy, or Calico).
   - Prod with private storage: set the private endpoint subnet in `networkPolicy.platformCidrs` in `helm/airflow-team/values-prod.yaml` (placeholder `10.255.255.0/27`).
2. **Key Vault** (RBAC mode) must already contain:
   - The PG admin password, named by `postgres_admin_password_secret_name`.
   - The Entra app client secret, named by `entra_client_secret_name`.
3. **Entra app registration**:
   - Redirect URI: `https://<ui_fqdn>/auth/oauth-authorized/azure`.
   - ID token must include the `groups` claim (security groups, as object IDs).
   - Put the client ID into `entra_client_id` in `envs/<env>.tfvars`.
4. **Deployment app registration** (GitLab variables `ARM_CLIENT_ID`, `ARM_TENANT_ID`, `ARM_SUBSCRIPTION_ID`; no secret):
   - Federated credentials for this project's pipelines: issuer = your GitLab URL, audience `api://AzureADTokenExchange`, subjects `project_path:<group>/<this-repo>:ref_type:branch:ref:develop` and `...:ref:main`.
   - Delete any client secret it still has; CI no longer uses one.

   It needs these roles:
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
7. **Team CI identities**: Terraform creates one per team_env that has `dag_repo` in `teams.yaml`. Each is federated to that project on that subenv's `ci_branch`, and set `gitlab_oidc_issuer` in `envs/<env>.tfvars`. Give each team the values from `terraform output team_ci` (client IDs and tenant ID; no secrets).
8. **Real values**: replace the placeholder names and GUIDs (`00000000-...`), the `203.0.113.0/24` firewall placeholder and `gitlab.example.com` in `terraform/envs/*.tfvars`, `terraform/envs/*.backend.hcl` and `config/teams.yaml`. With public network access on, an empty `storage_allowed_ip_ranges` and `storage_allowed_subnet_ids` fails the plan.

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
2. Merge to `develop`. Terraform creates the team_env's runtime identity, which has ABAC-scoped access to `dags/<team_env>/`, `logs/task-logs/dag_id=<team_env>_*` and `temp/<team_env>/`, plus its CI identity. The deploy creates the team, its bundle, its worker set, its role and its `helm/airflow-team` release `airflow3-<team-env>`: dag-processor, triggerer, KubernetesExecutor ServiceAccount and pod template, and NetworkPolicies.

### Remove a team or sub-environment
Destructive for that team; get a second reviewer.
1. Delete it from `config/teams.yaml` and merge. Terraform removes its identities and role assignments. The next deploy no longer renders its bundle, worker set or executor section.
2. Remove its per-team release and its Airflow team, which the deploy does not delete:
   ```bash
   helm -n airflow3 uninstall airflow3-<team-env>
   kubectl -n airflow3 exec deploy/airflow3-scheduler -c scheduler -- airflow teams delete <team_env>
   ```
   Scoped dag-processors never deactivate bundles. If the team's DAGs still show as active, pause or delete them as Admin.
3. Its blobs (`dags/<team_env>/`, logs, temp) stay until the lifecycle rules expire them, or until you delete them.
3. The team adds the CI template to its repo with `ci_client_ids` and `tenant_id` from `terraform output team_ci` (see the header of `templates/team-dag-deploy.gitlab-ci.yml`).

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
kubectl -n airflow3 logs deploy/airflow3-dp-<team-env> -c dag-processor --tail=200
kubectl -n airflow3 exec deploy/airflow3-scheduler -c scheduler -- airflow dags list-import-errors -B <team_env>
```
The usual cause is a cluster policy violation, e.g. `must be prefixed with '<team_env>_'`.

## Known limitations

- **Multi-team is experimental in Airflow 3.4.** FAB is not on the list of multi-team auth managers. `TeamAwareFabAuthManager` fills that gap, was checked against Airflow 3.4.0 / FAB 3.10.2, and must be re-checked on every Airflow or FAB upgrade.
- **Per-team dag-processors and triggerers hold metadata-DB credentials and the Fernet key** (Airflow 3.4 requires it for those components). They run only their own team's code, but team parse-time or trigger code could read those values. Task pods never get them.
- **Celery workers still receive the DB URL and Fernet key in env** (the chart's standard worker env). NetworkPolicy blocks the DB from them, so the values are unusable there, but they are visible to task code.
- **A removed team's bundle is not deactivated automatically**: scoped dag-processors never deactivate bundles. See the offboarding steps in the runbook.
- **Platform secrets live in Kubernetes Secrets** (synced by the Key Vault CSI driver). Control-plane pods mount them as env vars; team task pods do not get them. After rotating a secret in Key Vault, restart the consuming deployments once the CSI rotation poll has refreshed the Secret.
- **`wasb_default` is a global connection** (environment-provided, `team_name` NULL), so every team can use it. It holds no credentials: it authenticates as the pod's own Workload Identity, so ABAC limits it to the caller's team prefixes.
- **The ABAC condition limits team CI writes and deletes, not reads.** `List Blobs` cannot be filtered by blob path.
- **Bundle storage path**: the cluster policies derive the team from `[dag_processor] dag_bundle_storage_path` (`/opt/airflow/dag_bundles`). Do not change it in one place only.
