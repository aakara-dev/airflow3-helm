# Secrets generated here reach Kubernetes through the Key Vault CSI driver
# (helm/platform/secretproviderclass.yaml); only the secret-sync identity can read them.
resource "random_bytes" "fernet" {
  length = 32
}

resource "random_password" "api_secret_key" {
  length  = 64
  special = false
}

resource "random_password" "redis" {
  length  = 32
  special = false
}

resource "random_password" "jwt_secret" {
  length  = 64
  special = false
}

locals {
  # Plain postgresql:// so the same URL works for SQLAlchemy (psycopg2 default) and for the
  # KEDA postgres scaler, which reads the chart's AIRFLOW_CONN_AIRFLOW_DB as a libpq URL.
  metadata_connection = format(
    "postgresql://%s:%s@%s:5432/%s?sslmode=require",
    postgresql_role.airflow.name,
    random_password.db.result,
    data.azurerm_postgresql_flexible_server.this.fqdn,
    postgresql_database.airflow.name,
  )

  generated_secrets = {
    metadata-connection = local.metadata_connection
    # Fernet needs URL-safe base64 of 32 random bytes.
    fernet-key     = replace(replace(random_bytes.fernet.base64, "+", "-"), "/", "_")
    api-secret-key = random_password.api_secret_key.result
    jwt-secret     = random_password.jwt_secret.result
    redis-password = random_password.redis.result
    # Chart-internal Redis service is <release>-redis; release name is fixed to airflow3.
    broker-url = "redis://:${random_password.redis.result}@airflow3-redis:6379/0"
    # Celery results in Redis db 1, not the metadata DB, so Celery workers need no DB
    # access and NetworkPolicy can deny it (helm/airflow-team/templates/networkpolicy.yaml).
    result-backend-url = "redis://:${random_password.redis.result}@airflow3-redis:6379/1"
  }
}

resource "azurerm_key_vault_secret" "generated" {
  for_each = local.generated_secrets

  name         = "${local.name_prefix}-${each.key}"
  value        = each.value
  key_vault_id = data.azurerm_key_vault.this.id
  content_type = "text/plain"
  tags         = local.tags
}
