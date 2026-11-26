# Consumed by the helm-deploy CI job (terraform output -json).
output "platform_workload_identity_client_id" {
  description = "Client ID annotated on the shared control-plane ServiceAccounts."
  value       = azurerm_user_assigned_identity.platform.client_id
}

output "team_workload_identity_client_ids" {
  description = "team_env => client ID annotated on that team's Celery worker and KubernetesExecutor ServiceAccounts."
  value       = { for t, id in azurerm_user_assigned_identity.team : t => id.client_id }
}

output "secret_sync_client_id" {
  description = "Client ID used by the Key Vault CSI SecretProviderClass."
  value       = azurerm_user_assigned_identity.secret_sync.client_id
}

output "team_ci" {
  description = "team_env => non-secret values a team DAG pipeline needs (hand these to the team)."
  value = {
    for t, id in azurerm_user_assigned_identity.team_ci : t => {
      client_id       = id.client_id
      tenant_id       = data.azurerm_client_config.current.tenant_id
      storage_account = azurerm_storage_account.airflow.name
      dags_prefix     = "${t}/"
      repo            = var.team_ci[t].repo
      branch          = var.team_ci[t].branch
    }
  }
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
  description = "Key Vault secret names (not values) the CSI SecretProviderClass syncs into Kubernetes."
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
