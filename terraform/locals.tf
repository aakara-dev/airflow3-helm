locals {
  name_prefix = "airflow3-${var.environment}"
  tags = merge(var.tags, {
    platform    = "airflow3"
    environment = var.environment
    managed-by  = "terraform"
  })

  # Workload Identity federation subjects for every ServiceAccount that runs Airflow code.
  service_accounts = toset(concat(var.platform_service_accounts, var.worker_service_accounts))

  node_pool_subnet_id = coalesce(
    var.node_pool_subnet_id,
    data.azurerm_kubernetes_cluster.this.agent_pool_profile[0].vnet_subnet_id,
  )
}
