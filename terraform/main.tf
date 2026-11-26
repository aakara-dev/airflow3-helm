# Airflow 3 platform resources on the existing AKS cluster: storage, Key Vault (each with a
# private endpoint), one shared workload identity, and the Airflow secrets.
# PG role/database: postgres.tf. UI DNS record: dns.tf. Optional node pools: nodepools.tf.

module "storage" {
  source = "./modules/storage"

  name                          = var.storage_account_name
  resource_group_name           = data.azurerm_resource_group.platform.name
  location                      = var.location
  replication_type              = var.storage_replication_type
  containers                    = ["dags", "logs", "temp"]
  retention_days                = { temp = var.temp_retention_days, logs = var.logs_retention_days }
  public_network_access_enabled = var.public_network_access_enabled
  allowed_ip_ranges             = var.allowed_ip_ranges
  allowed_subnet_ids            = var.allowed_subnet_ids
  private_endpoint = var.private_endpoint_subnet_id == null ? null : {
    subnet_id           = var.private_endpoint_subnet_id
    private_dns_zone_id = var.blob_private_dns_zone_id
  }
  tags = local.tags
}

module "keyvault" {
  source = "./modules/keyvault"

  name                          = var.key_vault_name
  resource_group_name           = data.azurerm_resource_group.platform.name
  location                      = var.location
  tenant_id                     = data.azurerm_client_config.current.tenant_id
  deployer_object_id            = data.azurerm_client_config.current.object_id
  secrets                       = local.airflow_secrets
  secret_prefix                 = "${local.name_prefix}-"
  public_network_access_enabled = var.public_network_access_enabled
  allowed_ip_ranges             = var.allowed_ip_ranges
  allowed_subnet_ids            = var.allowed_subnet_ids
  private_endpoint = var.private_endpoint_subnet_id == null ? null : {
    subnet_id           = var.private_endpoint_subnet_id
    private_dns_zone_id = var.vault_private_dns_zone_id
  }
  tags = local.tags
}

# One identity for every Airflow pod: teams share the backend; UI/API separation is done by
# the team-aware auth manager in the image.
module "identity" {
  source = "./modules/identity"

  name                = "${local.name_prefix}-wi"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  oidc_issuer_url     = data.azurerm_kubernetes_cluster.this.oidc_issuer_url
  namespace           = var.kubernetes_namespace
  service_accounts    = var.service_accounts
  role_assignments = {
    blob = { scope = module.storage.id, role = "Storage Blob Data Contributor" }
    # Read by the Key Vault CSI driver for k8s/secret-sync.yaml.
    kv  = { scope = module.keyvault.id, role = "Key Vault Secrets User" }
    acr = { scope = data.azurerm_container_registry.this.id, role = "AcrPull" }
  }
  tags = local.tags
}

# The CI principal manages blobs with Entra auth (shared keys are disabled).
resource "azurerm_role_assignment" "ci_blob" {
  scope                = module.storage.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.current.object_id
}

# Team DAG pipelines may write/delete only under dags/<team_env>/ (ABAC). Read stays
# unconditioned because List Blobs cannot be filtered by blob path.
resource "azurerm_role_assignment" "team_ci_dags" {
  for_each = var.team_ci_principals

  scope                = module.storage.container_ids["dags"]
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
