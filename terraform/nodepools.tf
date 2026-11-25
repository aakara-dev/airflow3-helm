# Optional dedicated pools on the EXISTING cluster. Both are mode=User and tainted, so the
# existing (Airflow 2) pools and their workloads are untouched, and nothing else lands here.
# Airflow 3 pods select them with nodeSelector + tolerations in helm/values-base.yaml.
resource "azurerm_kubernetes_cluster_node_pool" "platform" {
  count = var.create_node_pools ? 1 : 0

  name                  = var.platform_node_pool.name
  kubernetes_cluster_id = data.azurerm_kubernetes_cluster.this.id
  mode                  = "User"
  vm_size               = var.platform_node_pool.vm_size
  auto_scaling_enabled  = true
  min_count             = var.platform_node_pool.min_count
  max_count             = var.platform_node_pool.max_count
  max_pods              = var.platform_node_pool.max_pods
  zones                 = var.node_pool_zones
  vnet_subnet_id        = local.node_pool_subnet_id
  orchestrator_version  = data.azurerm_kubernetes_cluster.this.kubernetes_version
  os_type               = "Linux"
  os_sku                = "AzureLinux"

  node_labels = { "airflow3.platform/pool" = "platform" }
  node_taints = ["airflow3.platform/pool=platform:NoSchedule"]

  upgrade_settings {
    max_surge = "33%"
  }

  tags = local.tags

  lifecycle {
    ignore_changes = [node_count] # owned by the cluster autoscaler
  }
}

resource "azurerm_kubernetes_cluster_node_pool" "worker" {
  count = var.create_node_pools ? 1 : 0

  name                  = var.worker_node_pool.name
  kubernetes_cluster_id = data.azurerm_kubernetes_cluster.this.id
  mode                  = "User"
  vm_size               = var.worker_node_pool.vm_size
  auto_scaling_enabled  = true
  min_count             = var.worker_node_pool.min_count
  max_count             = var.worker_node_pool.max_count
  max_pods              = var.worker_node_pool.max_pods
  zones                 = var.node_pool_zones
  vnet_subnet_id        = local.node_pool_subnet_id
  orchestrator_version  = data.azurerm_kubernetes_cluster.this.kubernetes_version
  os_type               = "Linux"
  os_sku                = "AzureLinux"

  node_labels = { "airflow3.platform/pool" = "worker" }
  node_taints = ["airflow3.platform/pool=worker:NoSchedule"]

  upgrade_settings {
    max_surge = "33%"
  }

  tags = local.tags

  lifecycle {
    ignore_changes = [node_count]
  }
}
