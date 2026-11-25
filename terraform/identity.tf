resource "azurerm_user_assigned_identity" "airflow" {
  name                = "${local.name_prefix}-wi"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  tags                = local.tags
}

# One federated credential per ServiceAccount (max 20 per identity).
resource "azurerm_federated_identity_credential" "sa" {
  for_each = local.service_accounts

  name      = each.key
  parent_id = azurerm_user_assigned_identity.airflow.id
  audience  = ["api://AzureADTokenExchange"]
  issuer    = data.azurerm_kubernetes_cluster.this.oidc_issuer_url
  subject   = "system:serviceaccount:${var.kubernetes_namespace}:${each.key}"

  lifecycle {
    precondition {
      condition     = length(local.service_accounts) <= 20
      error_message = "A user-assigned identity supports at most 20 federated credentials."
    }
  }
}

resource "azurerm_role_assignment" "pods_blob" {
  scope                = azurerm_storage_account.airflow.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.airflow.principal_id
}

# Scoped to the secrets this stack creates, not the whole vault: the vault also holds the
# PG admin password, which Airflow pods must never be able to read.
resource "azurerm_role_assignment" "pods_kv_secret" {
  for_each = azurerm_key_vault_secret.generated

  scope                = each.value.resource_versionless_id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.airflow.principal_id
}

resource "azurerm_role_assignment" "pods_acr" {
  scope                = data.azurerm_container_registry.this.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.airflow.principal_id
}

# The CI SP manages containers/policies with Entra auth (shared keys are disabled).
resource "azurerm_role_assignment" "ci_blob" {
  scope                = azurerm_storage_account.airflow.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.current.object_id
}

# Team DAG pipelines: write/delete only under dags/<team_env>/ (ABAC). Read is left
# unconditioned because List Blobs cannot be filtered by the blob path attribute.
resource "azurerm_role_assignment" "team_ci_dags" {
  for_each = var.team_ci_principals

  scope                = azurerm_storage_container.this["dags"].id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = each.value
  condition_version    = "2.0"
  condition            = <<-EOT
    (
      (
        !(ActionMatches{'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/write'})
        AND !(ActionMatches{'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/add/action'})
        AND !(ActionMatches{'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/delete'})
        AND !(ActionMatches{'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/move/action'})
      )
      OR
      (
        @Resource[Microsoft.Storage/storageAccounts/blobServices/containers/blobs:path] StringStartsWith '${each.key}/'
      )
    )
  EOT
}
