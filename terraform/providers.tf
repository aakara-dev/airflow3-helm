terraform {
  required_version = ">= 1.9.0, < 2.0.0"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.81"
    }
    postgresql = {
      source  = "cyrilgdn/postgresql"
      version = "~> 1.27"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }

  # Partial config: terraform init -backend-config=envs/<env>.backend.hcl
  backend "azurerm" {}
}

# Authenticates as the deployment app registration with GitLab OIDC: ARM_USE_OIDC=true,
# ARM_OIDC_TOKEN (the job's id_token), ARM_CLIENT_ID / ARM_TENANT_ID / ARM_SUBSCRIPTION_ID.
# No client secret exists. Locally, `az login` works through the provider's Azure CLI auth.
provider "azurerm" {
  features {
    key_vault {
      # Secrets are owned by this stack; never purge on destroy (soft-delete keeps them recoverable).
      purge_soft_deleted_secrets_on_destroy = false
      recover_soft_deleted_secrets          = true
    }
  }
  # The storage account disables shared keys, so data-plane calls must use Entra ID.
  storage_use_azuread = true
}

# Talks to the EXISTING PG16 Flexible Server. Only creates the airflow3 role and database;
# the Airflow 2 database is never referenced. Requires the runner to reach the server.
provider "postgresql" {
  host            = data.azurerm_postgresql_flexible_server.this.fqdn
  port            = 5432
  database        = "postgres"
  username        = var.postgres_admin_username
  password        = data.azurerm_key_vault_secret.postgres_admin_password.value
  sslmode         = "require"
  superuser       = false # Azure Flexible Server admins are not superusers
  connect_timeout = 15
}
