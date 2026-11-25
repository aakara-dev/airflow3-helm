# New role + database on the EXISTING PG16 server. Nothing here references the Airflow 2 DB.
locals {
  db_name = "airflow3_${var.environment}"
  db_role = "airflow3_${var.environment}"
}

# Alphanumeric only so the password is safe inside a SQLAlchemy URL without escaping.
resource "random_password" "db" {
  length  = 40
  special = false
}

resource "postgresql_role" "airflow" {
  name     = local.db_role
  login    = true
  password = random_password.db.result
}

# The role owns its database. On PG15+ the public schema belongs to pg_database_owner,
# so the owner can create Airflow's tables without extra grants.
resource "postgresql_database" "airflow" {
  name              = local.db_name
  owner             = postgresql_role.airflow.name
  encoding          = "UTF8"
  lc_collate        = "en_US.utf8"
  lc_ctype          = "en_US.utf8"
  template          = "template0"
  connection_limit  = -1
  allow_connections = true

  lifecycle {
    prevent_destroy = true
  }
}

# Nobody but the owner may connect.
resource "postgresql_grant" "revoke_public_connect" {
  database    = postgresql_database.airflow.name
  role        = "public"
  object_type = "database"
  privileges  = []
}
