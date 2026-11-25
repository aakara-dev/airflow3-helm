# Remote state for the nonprod Airflow 3 platform. The state container must already exist.
resource_group_name  = "rg-tfstate"
storage_account_name = "sttfstateplatform"
container_name       = "tfstate"
key                  = "airflow3/nonprod.tfstate"
use_azuread_auth     = true
