# Airflow secrets, generated here and stored in Key Vault (module.keyvault). They reach the
# cluster through the Key Vault CSI driver (k8s/secret-sync.yaml); CI never reads them.
resource "random_bytes" "fernet" {
  length = 32
}

resource "random_password" "api_secret_key" {
  length  = 64
  special = false
}

resource "random_password" "jwt_secret" {
  length  = 64
  special = false
}

resource "random_password" "redis" {
  length  = 32
  special = false
}

locals {
  # Plain postgresql:// so the same URL works for SQLAlchemy and the KEDA postgres scaler.
  metadata_connection = format(
    "postgresql://%s:%s@%s:5432/%s?sslmode=require",
    postgresql_role.airflow.name,
    random_password.db.result,
    data.azurerm_postgresql_flexible_server.this.fqdn,
    postgresql_database.airflow.name,
  )

  airflow_secrets = {
    metadata-connection = local.metadata_connection
    # Fernet needs URL-safe base64 of 32 random bytes.
    fernet-key     = replace(replace(random_bytes.fernet.base64, "+", "-"), "/", "_")
    api-secret-key = random_password.api_secret_key.result
    jwt-secret     = random_password.jwt_secret.result
    redis-password = random_password.redis.result
    # Chart-internal Redis service is <release>-redis; the release name is fixed to airflow3.
    broker-url = "redis://:${random_password.redis.result}@airflow3-redis:6379/0"
    # Entra app client secret for UI login, passed in as TF_VAR_entra_client_secret.
    entra-client-secret = var.entra_client_secret
  }
}
