data "azurerm_client_config" "current" {}

data "azurerm_resource_group" "platform" {
  name = var.resource_group_name
}

data "azurerm_kubernetes_cluster" "this" {
  name                = var.aks_name
  resource_group_name = var.aks_resource_group_name
}

data "azurerm_container_registry" "this" {
  name                = var.acr_name
  resource_group_name = var.acr_resource_group_name
}

data "azurerm_private_dns_zone" "ui" {
  name                = var.private_dns_zone_name
  resource_group_name = var.private_dns_zone_resource_group_name
}

data "azurerm_postgresql_flexible_server" "this" {
  name                = var.postgres_server_name
  resource_group_name = var.postgres_resource_group_name
}
