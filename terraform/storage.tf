resource "azurerm_storage_account" "airflow" {
  name                     = var.storage_account_name
  resource_group_name      = data.azurerm_resource_group.platform.name
  location                 = var.location
  account_kind             = "StorageV2"
  account_tier             = "Standard"
  account_replication_type = var.storage_replication_type

  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  # Secretless: no account keys / SAS. Pods use Workload Identity, CI uses its SP.
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  public_network_access_enabled   = var.storage_public_network_access_enabled

  blob_properties {
    # Recover from a bad `az storage blob sync --delete-destination true`.
    delete_retention_policy {
      days = 7
    }
    container_delete_retention_policy {
      days = 7
    }
  }

  network_rules {
    default_action             = length(var.storage_allowed_ip_ranges) + length(var.storage_allowed_subnet_ids) > 0 ? "Deny" : "Allow"
    bypass                     = ["AzureServices"]
    ip_rules                   = var.storage_allowed_ip_ranges
    virtual_network_subnet_ids = var.storage_allowed_subnet_ids
  }

  tags = local.tags

  lifecycle {
    # An empty firewall with public access would resolve to default_action = Allow, i.e.
    # every DAG, log and temp file reachable from the internet with any Entra token.
    precondition {
      condition = !var.storage_public_network_access_enabled || (
        length(var.storage_allowed_ip_ranges) + length(var.storage_allowed_subnet_ids) > 0
      )
      error_message = "storage_public_network_access_enabled = true requires storage_allowed_ip_ranges or storage_allowed_subnet_ids (empty would allow all networks)."
    }
  }
}

# dags: team folders <team_env>/ are created by the first team pipeline sync.
resource "azurerm_storage_container" "this" {
  for_each = toset(["dags", "logs", "temp"])

  name                  = each.key
  storage_account_id    = azurerm_storage_account.airflow.id
  container_access_type = "private"
}

resource "azurerm_storage_management_policy" "airflow" {
  storage_account_id = azurerm_storage_account.airflow.id

  rule {
    name    = "temp-expiry"
    enabled = true
    filters {
      prefix_match = ["temp/"]
      blob_types   = ["blockBlob", "appendBlob"]
    }
    actions {
      base_blob {
        delete_after_days_since_modification_greater_than = var.temp_retention_days
      }
    }
  }

  rule {
    name    = "logs-expiry"
    enabled = true
    filters {
      prefix_match = ["logs/"]
      blob_types   = ["blockBlob", "appendBlob"]
    }
    actions {
      base_blob {
        delete_after_days_since_modification_greater_than = var.logs_retention_days
      }
    }
  }
}

resource "azurerm_private_endpoint" "blob" {
  count = var.create_private_endpoint ? 1 : 0

  name                = "${local.name_prefix}-blob-pe"
  resource_group_name = data.azurerm_resource_group.platform.name
  location            = var.location
  subnet_id           = var.private_endpoint_subnet_id

  private_service_connection {
    name                           = "${local.name_prefix}-blob"
    private_connection_resource_id = azurerm_storage_account.airflow.id
    subresource_names              = ["blob"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "blob"
    private_dns_zone_ids = [var.blob_private_dns_zone_id]
  }

  tags = local.tags

  lifecycle {
    precondition {
      condition     = var.private_endpoint_subnet_id != null && var.blob_private_dns_zone_id != null
      error_message = "create_private_endpoint requires private_endpoint_subnet_id and blob_private_dns_zone_id."
    }
  }
}
