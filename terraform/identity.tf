# Workload identities. Blob access for team identities is limited to the team_env's own
# prefixes with ABAC conditions, so one storage account serves every team without
# cross-team reads or writes in Azure (not only in Airflow).
#
#   platform      scheduler, api-server, dag-processor, triggerer. Reads every team's DAGs
#                 (shared dag-processor) and writes logs (shared triggerer).
#   team[t]       one per team_env: its Celery worker set and its KubernetesExecutor pods.
#   secret-sync   only the Key Vault CSI sync pod; the one identity that can read secrets.
#   team_ci[t]    one per team_env with a dag_repo: GitLab pipelines publishing DAGs.

locals {
  blob_action = "Microsoft.Storage/storageAccounts/blobServices/containers/blobs"

  # %[1]s = blob path prefix. Read + list limited to the prefix. List requests carry no blob
  # path, so they are matched on the request's prefix parameter instead.
  abac_read = <<-EOT
    (
     (
      !(ActionMatches{'${local.blob_action}/read'} AND NOT SubOperationMatches{'Blob.List'})
     )
     OR
     (
      @Resource[${local.blob_action}:path] StringStartsWith '%[1]s'
     )
    )
    AND
    (
     (
      !(ActionMatches{'${local.blob_action}/read'} AND SubOperationMatches{'Blob.List'})
     )
     OR
     (
      @Request[${local.blob_action}:prefix] StringStartsWith '%[1]s'
     )
    )
  EOT

  abac_read_write = <<-EOT
    (
     (
      !(ActionMatches{'${local.blob_action}/read'} AND NOT SubOperationMatches{'Blob.List'})
      AND !(ActionMatches{'${local.blob_action}/write'})
      AND !(ActionMatches{'${local.blob_action}/delete'})
      AND !(ActionMatches{'${local.blob_action}/add/action'})
      AND !(ActionMatches{'${local.blob_action}/move/action'})
     )
     OR
     (
      @Resource[${local.blob_action}:path] StringStartsWith '%[1]s'
     )
    )
    AND
    (
     (
      !(ActionMatches{'${local.blob_action}/read'} AND SubOperationMatches{'Blob.List'})
     )
     OR
     (
      @Request[${local.blob_action}:prefix] StringStartsWith '%[1]s'
     )
    )
  EOT

  team_k8s_names = { for t in var.team_envs : t => replace(t, "_", "-") }

  # Two ServiceAccounts per team_env, both federated to the team identity:
  #   airflow3-team-<k8s>    KubernetesExecutor pods (helm/airflow-team)
  #   airflow3-worker-<k8s>  Celery worker set (chart workers.celery.sets)
  team_federations = merge([
    for t, k in local.team_k8s_names : {
      "${t}-team"   = { team_env = t, service_account = "airflow3-team-${k}" }
      "${t}-worker" = { team_env = t, service_account = "airflow3-worker-${k}" }
    }
  ]...)

  # Remote task logs land at logs/<remote_base_log_folder>/dag_id=<dag_id>/... and dag_policy
  # forces dag_id to start with "<team_env>_", so the prefix confines a team to its own logs.
  team_blob_grants = merge([
    for t in var.team_envs : {
      "${t}-dags" = { team_env = t, container = "dags", role = "Storage Blob Data Reader", condition = format(local.abac_read, "${t}/") }
      "${t}-logs" = { team_env = t, container = "logs", role = "Storage Blob Data Contributor", condition = format(local.abac_read_write, "${var.remote_log_prefix}/dag_id=${t}_") }
      "${t}-temp" = { team_env = t, container = "temp", role = "Storage Blob Data Contributor", condition = format(local.abac_read_write, "${t}/") }
    }
  ]...)

  # Key Vault secrets the CSI driver syncs into Kubernetes (helm/platform/secretproviderclass.yaml).
  # The Entra client secret is created outside Terraform; its ID is built, not read, so the
  # secret value never enters the state.
  synced_secret_ids = merge(
    { for k, s in azurerm_key_vault_secret.generated : k => s.resource_versionless_id },
    { entra-client-secret = "${data.azurerm_key_vault.this.id}/secrets/${var.entra_client_secret_name}" },
  )
}

# ---------------------------------------------------------------- platform
resource "azurerm_user_assigned_identity" "platform" {
  name                = "${local.name_prefix}-platform"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "platform" {
  for_each = toset(var.platform_service_accounts)

  name                      = each.key
  user_assigned_identity_id = azurerm_user_assigned_identity.platform.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = data.azurerm_kubernetes_cluster.this.oidc_issuer_url
  subject                   = "system:serviceaccount:${var.kubernetes_namespace}:${each.key}"
}

resource "azurerm_role_assignment" "platform_dags" {
  scope                = azurerm_storage_container.this["dags"].id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azurerm_user_assigned_identity.platform.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "platform_logs" {
  scope                = azurerm_storage_container.this["logs"].id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.platform.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "platform_acr" {
  scope                = data.azurerm_container_registry.this.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.platform.principal_id
  principal_type       = "ServicePrincipal"
}

# ---------------------------------------------------------------- teams (runtime)
resource "azurerm_user_assigned_identity" "team" {
  for_each = local.team_k8s_names

  name                = "${local.name_prefix}-${each.value}"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  tags                = merge(local.tags, { team-env = each.key })
}

resource "azurerm_federated_identity_credential" "team" {
  for_each = local.team_federations

  name                      = each.value.service_account
  user_assigned_identity_id = azurerm_user_assigned_identity.team[each.value.team_env].id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = data.azurerm_kubernetes_cluster.this.oidc_issuer_url
  subject                   = "system:serviceaccount:${var.kubernetes_namespace}:${each.value.service_account}"
}

resource "azurerm_role_assignment" "team_blob" {
  for_each = local.team_blob_grants

  scope                = azurerm_storage_container.this[each.value.container].id
  role_definition_name = each.value.role
  principal_id         = azurerm_user_assigned_identity.team[each.value.team_env].principal_id
  principal_type       = "ServicePrincipal"
  condition_version    = "2.0"
  condition            = each.value.condition
}

# ---------------------------------------------------------------- secret sync (Key Vault CSI)
resource "azurerm_user_assigned_identity" "secret_sync" {
  name                = "${local.name_prefix}-secret-sync"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "secret_sync" {
  name                      = var.secret_sync_service_account
  user_assigned_identity_id = azurerm_user_assigned_identity.secret_sync.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = data.azurerm_kubernetes_cluster.this.oidc_issuer_url
  subject                   = "system:serviceaccount:${var.kubernetes_namespace}:${var.secret_sync_service_account}"
}

# Scoped to each synced secret, not the vault: the vault also holds the PG admin password.
resource "azurerm_role_assignment" "secret_sync_kv" {
  for_each = local.synced_secret_ids

  scope                = each.value
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.secret_sync.principal_id
  principal_type       = "ServicePrincipal"
}

# ---------------------------------------------------------------- platform CI
# The platform CI principal manages containers/policies with Entra auth (shared keys are disabled).
resource "azurerm_role_assignment" "ci_blob" {
  scope                = azurerm_storage_account.airflow.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.current.object_id
}

# ---------------------------------------------------------------- team DAG-deploy CI
resource "azurerm_user_assigned_identity" "team_ci" {
  for_each = var.team_ci

  name                = "${local.name_prefix}-${local.team_k8s_names[each.key]}-ci"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  tags                = merge(local.tags, { team-env = each.key })

  lifecycle {
    precondition {
      condition     = contains(var.team_envs, each.key)
      error_message = "team_ci key ${each.key} is not in team_envs."
    }
  }
}

# Only pipelines on the team_env's branch of the team's own project can assume it.
resource "azurerm_federated_identity_credential" "team_ci" {
  for_each = var.team_ci

  name                      = "gitlab-${local.team_k8s_names[each.key]}"
  user_assigned_identity_id = azurerm_user_assigned_identity.team_ci[each.key].id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = var.gitlab_oidc_issuer
  subject                   = "project_path:${each.value.repo}:ref_type:branch:ref:${each.value.branch}"
}

# Write/delete only under dags/<team_env>/ (ABAC). Reads stay unconditioned: the pipeline
# only needs to list its own prefix, and DAG code is not secret between teams.
resource "azurerm_role_assignment" "team_ci_dags" {
  for_each = var.team_ci

  scope                = azurerm_storage_container.this["dags"].id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.team_ci[each.key].principal_id
  principal_type       = "ServicePrincipal"
  condition_version    = "2.0"
  condition            = <<-EOT
    (
      (
        !(ActionMatches{'${local.blob_action}/write'})
        AND !(ActionMatches{'${local.blob_action}/add/action'})
        AND !(ActionMatches{'${local.blob_action}/delete'})
        AND !(ActionMatches{'${local.blob_action}/move/action'})
      )
      OR
      (
        @Resource[${local.blob_action}:path] StringStartsWith '${each.key}/'
      )
    )
  EOT
}
