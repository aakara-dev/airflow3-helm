# Identity and storage-guard tests with mocked providers: no Azure, Postgres or state access.
#   terraform init -backend=false && terraform test
# `apply` against mocks only builds the graph and fills computed values; nothing is created.

mock_provider "random" {}
mock_provider "postgresql" {}

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id       = "22222222-2222-2222-2222-222222222222"
      object_id       = "44444444-4444-4444-4444-444444444444"
      subscription_id = "00000000-0000-0000-0000-000000000000"
    }
  }
  mock_data "azurerm_resource_group" {
    defaults = {
      id       = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-airflow3-test"
      name     = "rg-airflow3-test"
      location = "westeurope"
    }
  }
  mock_data "azurerm_kubernetes_cluster" {
    defaults = {
      id              = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-aks/providers/Microsoft.ContainerService/managedClusters/aks-test"
      name            = "aks-test"
      oidc_issuer_url = "https://oidc.example.test/issuer/"
      agent_pool_profile = [{
        vnet_subnet_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-net/providers/Microsoft.Network/virtualNetworks/vnet/subnets/aks"
      }]
    }
  }
  mock_data "azurerm_container_registry" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-shared/providers/Microsoft.ContainerRegistry/registries/acrtest"
      login_server = "acrtest.azurecr.io"
    }
  }
  mock_data "azurerm_private_dns_zone" {
    defaults = {
      id   = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-dns/providers/Microsoft.Network/privateDnsZones/internal.example.test"
      name = "internal.example.test"
    }
  }
  mock_data "azurerm_postgresql_flexible_server" {
    defaults = {
      id   = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-data/providers/Microsoft.DBforPostgreSQL/flexibleServers/psql-test"
      fqdn = "psql-test.postgres.database.azure.com"
    }
  }
  mock_data "azurerm_key_vault" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-data/providers/Microsoft.KeyVault/vaults/kv-test"
    }
  }
  mock_data "azurerm_key_vault_secret" {
    defaults = { value = "not-a-real-password" }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-airflow3-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-test"
      principal_id = "55555555-5555-5555-5555-555555555555"
      client_id    = "66666666-6666-6666-6666-666666666666"
    }
  }
  mock_resource "azurerm_storage_account" {
    defaults = {
      id                    = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-airflow3-test/providers/Microsoft.Storage/storageAccounts/stairflow3test"
      primary_blob_endpoint = "https://stairflow3test.blob.core.windows.net/"
    }
  }
  mock_resource "azurerm_storage_container" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-airflow3-test/providers/Microsoft.Storage/storageAccounts/stairflow3test/blobServices/default/containers/c"
    }
  }
  mock_resource "azurerm_key_vault_secret" {
    defaults = {
      id                      = "https://kv-test.vault.azure.net/secrets/s/0123456789abcdef0123456789abcdef"
      resource_versionless_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-data/providers/Microsoft.KeyVault/vaults/kv-test/secrets/s"
    }
  }
}

variables {
  environment                           = "nonprod"
  location                              = "westeurope"
  resource_group_name                   = "rg-airflow3-test"
  aks_name                              = "aks-test"
  aks_resource_group_name               = "rg-aks"
  acr_name                              = "acrtest"
  acr_resource_group_name               = "rg-shared"
  private_dns_zone_name                 = "internal.example.test"
  private_dns_zone_resource_group_name  = "rg-dns"
  dns_record_name                       = "airflow3-test"
  ingress_private_ip                    = "10.0.0.10"
  postgres_server_name                  = "psql-test"
  postgres_resource_group_name          = "rg-data"
  postgres_admin_username               = "pgadmin"
  postgres_admin_password_secret_name   = "pg-admin"
  key_vault_name                        = "kv-test"
  key_vault_resource_group_name         = "rg-data"
  entra_client_id                       = "33333333-3333-3333-3333-333333333333"
  entra_client_secret_name              = "airflow3-test-entra-client-secret"
  storage_account_name                  = "stairflow3test"
  storage_public_network_access_enabled = true
  storage_allowed_ip_ranges             = ["203.0.113.0/24"]
  create_private_endpoint               = false
  gitlab_oidc_issuer                    = "https://gitlab.example.test"
  platform_node_pool                    = { name = "af3sys", vm_size = "Standard_D4s_v5", min_count = 1, max_count = 3 }
  worker_node_pool                      = { name = "af3work", vm_size = "Standard_D8s_v5", min_count = 1, max_count = 10 }
  team_envs                             = ["cat_dev", "dog_uat"]
  team_ci = {
    cat_dev = { repo = "data-teams/cat-dags", branch = "develop" }
  }
}

run "per_team_identities" {
  command = apply

  assert {
    condition     = toset(keys(azurerm_user_assigned_identity.team)) == toset(["cat_dev", "dog_uat"])
    error_message = "expected exactly one runtime identity per team_env"
  }

  assert {
    condition = toset([for f in azurerm_federated_identity_credential.team : f.subject]) == toset([
      "system:serviceaccount:airflow3:airflow3-team-cat-dev",
      "system:serviceaccount:airflow3:airflow3-worker-cat-dev",
      "system:serviceaccount:airflow3:airflow3-team-dog-uat",
      "system:serviceaccount:airflow3:airflow3-worker-dog-uat",
    ])
    error_message = "team identities must federate exactly the team and worker ServiceAccounts"
  }

  assert {
    condition     = toset([for f in azurerm_federated_identity_credential.platform : f.name]) == toset(["airflow3-scheduler", "airflow3-api-server"])
    error_message = "platform identity must federate only the scheduler and api-server (no component that runs team code)"
  }

  assert {
    condition     = azurerm_role_assignment.platform_logs.role_definition_name == "Storage Blob Data Reader"
    error_message = "platform identity must only read logs"
  }
}

run "abac_conditions_are_team_scoped" {
  command = apply

  assert {
    condition = alltrue([
      for k, g in azurerm_role_assignment.team_blob :
      strcontains(g.condition, "'${split("-", k)[0]}/'") || strcontains(g.condition, "'task-logs/dag_id=${split("-", k)[0]}_'")
    ])
    error_message = "every team grant must be conditioned on that team_env's own prefix"
  }

  assert {
    condition = alltrue([
      for k, g in azurerm_role_assignment.team_blob :
      !strcontains(g.condition, startswith(k, "cat_dev") ? "dog_uat" : "cat_dev")
    ])
    error_message = "a team grant must not mention another team_env"
  }

  assert {
    condition     = azurerm_role_assignment.team_blob["cat_dev-dags"].role_definition_name == "Storage Blob Data Reader"
    error_message = "team DAG access must be read-only"
  }

  assert {
    condition     = alltrue([for g in azurerm_role_assignment.team_blob : g.condition_version == "2.0"])
    error_message = "team grants must carry an ABAC condition"
  }
}

run "only_secret_sync_reads_key_vault" {
  command = apply

  assert {
    condition     = toset(keys(azurerm_role_assignment.secret_sync_kv)) == toset(["metadata-connection", "fernet-key", "api-secret-key", "jwt-secret", "redis-password", "broker-url", "result-backend-url", "entra-client-secret"])
    error_message = "secret-sync must be granted exactly the synced secrets"
  }

  assert {
    condition     = endswith(azurerm_role_assignment.secret_sync_kv["entra-client-secret"].scope, "/vaults/kv-test/secrets/airflow3-test-entra-client-secret")
    error_message = "entra client secret scope must be the secret's resource ID"
  }

  assert {
    condition = alltrue([
      for r in [azurerm_role_assignment.platform_logs, azurerm_role_assignment.platform_acr] :
      !strcontains(r.role_definition_name, "Key Vault")
    ])
    error_message = "the platform identity must not read Key Vault"
  }

  assert {
    condition     = azurerm_federated_identity_credential.secret_sync.subject == "system:serviceaccount:airflow3:airflow3-secret-sync"
    error_message = "secret-sync identity must trust only the sync pod's ServiceAccount"
  }
}

run "team_ci_identity" {
  command = apply

  assert {
    condition     = keys(azurerm_user_assigned_identity.team_ci) == ["cat_dev"]
    error_message = "CI identities only for team_envs with a dag_repo"
  }

  assert {
    condition     = azurerm_federated_identity_credential.team_ci["cat_dev"].subject == "project_path:data-teams/cat-dags:ref_type:branch:ref:develop"
    error_message = "CI federation must pin project and branch"
  }

  assert {
    condition     = azurerm_federated_identity_credential.team_ci["cat_dev"].issuer == "https://gitlab.example.test"
    error_message = "CI federation must use the GitLab issuer"
  }
}

run "open_storage_firewall_is_rejected" {
  command = plan

  variables {
    storage_allowed_ip_ranges = []
  }

  expect_failures = [azurerm_storage_account.airflow]
}
