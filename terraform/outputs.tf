# Consumed by the helm-deploy CI job (terraform output -json).
output "workload_identity_client_id" {
  value = azurerm_user_assigned_identity.airflow.client_id
}

output "tenant_id" {
  value = data.azurerm_client_config.current.tenant_id
}

output "entra_client_id" {
  value = var.entra_client_id
}

output "storage_account_name" {
  value = azurerm_storage_account.airflow.name
}

output "storage_blob_endpoint" {
  value = azurerm_storage_account.airflow.primary_blob_endpoint
}

output "database_name" {
  value = postgresql_database.airflow.name
}

output "key_vault_name" {
  value = data.azurerm_key_vault.this.name
}

output "key_vault_secret_names" {
  description = "Key Vault secret names (not values) the deploy job syncs into Kubernetes."
  value = merge(
    { for k, s in azurerm_key_vault_secret.generated : k => s.name },
    { entra-client-secret = var.entra_client_secret_name },
  )
}

output "ui_fqdn" {
  value = trimsuffix(azurerm_private_dns_a_record.ui.fqdn, ".")
}

output "kubernetes_namespace" {
  value = var.kubernetes_namespace
}

output "aks_name" {
  value = data.azurerm_kubernetes_cluster.this.name
}

output "aks_resource_group_name" {
  value = var.aks_resource_group_name
}

output "acr_login_server" {
  value = data.azurerm_container_registry.this.login_server
}

output "dedicated_node_pools" {
  value = var.create_node_pools
}

output "team_envs" {
  description = "Team sub-environments hosted by this instance (rendered from config/teams.yaml)."
  value       = var.team_envs
}
