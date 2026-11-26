# ---------------------------------------------------------------- environment
variable "environment" {
  description = "Platform environment: nonprod or prod. One shared Airflow instance per environment."
  type        = string
  validation {
    condition     = contains(["nonprod", "prod"], var.environment)
    error_message = "environment must be nonprod or prod."
  }
}

variable "location" {
  description = "Azure region for new resources."
  type        = string
}

variable "resource_group_name" {
  description = "Existing resource group that will hold the new Airflow 3 resources."
  type        = string
}

variable "tags" {
  description = "Tags applied to every new resource."
  type        = map(string)
  default     = {}
}

# ---------------------------------------------------------------- existing resources
variable "aks_name" {
  description = "Existing AKS cluster (OIDC issuer + Workload Identity enabled)."
  type        = string
}

variable "aks_resource_group_name" {
  description = "Resource group of the AKS cluster."
  type        = string
}

variable "acr_name" {
  description = "Existing Azure Container Registry."
  type        = string
}

variable "acr_resource_group_name" {
  description = "Resource group of the ACR."
  type        = string
}

variable "private_dns_zone_name" {
  description = "Existing Private DNS zone for the Airflow 3 UI record, e.g. internal.example.com."
  type        = string
}

variable "private_dns_zone_resource_group_name" {
  description = "Resource group of the UI private DNS zone."
  type        = string
}

variable "postgres_server_name" {
  description = "Existing PG16 Flexible Server (also hosts the live Airflow 2 DB - untouched)."
  type        = string
}

variable "postgres_resource_group_name" {
  description = "Resource group of the PG server."
  type        = string
}

variable "postgres_admin_username" {
  description = "PG admin login used only to create the airflow3 role and database."
  type        = string
}

variable "postgres_admin_password" {
  description = "PG admin password. Pass as TF_VAR_postgres_admin_password (protected, masked CI variable)."
  type        = string
  sensitive   = true
}

# ---------------------------------------------------------------- storage + key vault
variable "storage_account_name" {
  description = "Globally unique storage account name, 3-24 lower-case alphanumerics."
  type        = string
}

variable "storage_replication_type" {
  description = "Storage replication: ZRS for nonprod, GZRS for prod."
  type        = string
  default     = "ZRS"
}

variable "temp_retention_days" {
  description = "Blobs in the temp container are deleted this many days after last modification."
  type        = number
  default     = 7
}

variable "logs_retention_days" {
  description = "Task logs are deleted this many days after last modification."
  type        = number
  default     = 90
}

variable "key_vault_name" {
  description = "Globally unique name for the new Key Vault holding the Airflow secrets."
  type        = string
}

variable "public_network_access_enabled" {
  description = "Public endpoint on storage and Key Vault, limited to allowed_ip_ranges/allowed_subnet_ids. Keep true if CI runners are not on the VNet."
  type        = bool
  default     = false
}

variable "allowed_ip_ranges" {
  description = "Public IP ranges (CI runner egress) allowed through the storage and Key Vault firewalls."
  type        = list(string)
  default     = []
}

variable "allowed_subnet_ids" {
  description = "Subnets (with service endpoints) allowed through the storage and Key Vault firewalls."
  type        = list(string)
  default     = []
}

variable "private_endpoint_subnet_id" {
  description = "Subnet for the blob and vault private endpoints. Null = no private endpoints."
  type        = string
  default     = null
}

variable "blob_private_dns_zone_id" {
  description = "Existing privatelink.blob.core.windows.net zone ID (required with private endpoints)."
  type        = string
  default     = null
}

variable "vault_private_dns_zone_id" {
  description = "Existing privatelink.vaultcore.azure.net zone ID (required with private endpoints)."
  type        = string
  default     = null
}

# ---------------------------------------------------------------- kubernetes / identity
variable "kubernetes_namespace" {
  description = "Namespace of the Airflow 3 Helm release."
  type        = string
  default     = "airflow3"
}

variable "service_accounts" {
  description = "ServiceAccounts federated to the shared workload identity (names set in helm/values-base.yaml and k8s/)."
  type        = list(string)
  default = [
    "airflow3-scheduler",
    "airflow3-dag-processor",
    "airflow3-api-server",
    "airflow3-triggerer",
    "airflow3-worker",
    "airflow3-worker-k8s",
    "airflow3-migrate-db",
    "airflow3-secret-sync",
  ]
}

variable "team_ci_principals" {
  description = "team_env => object ID of that team's DAG-deploy CI principal (write access only to dags/<team_env>/)."
  type        = map(string)
  default     = {}
}

# ---------------------------------------------------------------- DNS
variable "dns_record_name" {
  description = "Record name in the private zone, e.g. airflow3-nonprod."
  type        = string
}

variable "ingress_private_ip" {
  description = "Private IP of the existing internal ingress controller that serves the Airflow 3 UI."
  type        = string
}

# ---------------------------------------------------------------- Entra ID login
variable "entra_client_id" {
  description = "Application (client) ID of the Entra app registration used for UI/API login (not a secret)."
  type        = string
}

variable "entra_client_secret" {
  description = "Client secret of that app registration. Pass as TF_VAR_entra_client_secret (protected, masked CI variable); stored in Key Vault."
  type        = string
  sensitive   = true
}

# ---------------------------------------------------------------- dedicated node pools (optional)
variable "create_node_pools" {
  description = "Create dedicated, tainted Airflow 3 node pools so existing (Airflow 2) pools are not touched."
  type        = bool
  default     = false
}

variable "node_pool_subnet_id" {
  description = "Subnet for new node pools. Null = same subnet as the cluster's first existing pool."
  type        = string
  default     = null
}

variable "node_pool_zones" {
  description = "Availability zones for new node pools."
  type        = list(string)
  default     = ["1", "2", "3"]
}

variable "platform_node_pool" {
  description = "Pool for Airflow control-plane pods (scheduler, api-server, dag-processor, triggerer, redis)."
  type = object({
    name      = string
    vm_size   = string
    min_count = number
    max_count = number
    max_pods  = optional(number, 50)
  })
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{0,11}$", var.platform_node_pool.name))
    error_message = "Linux node pool names are 1-12 lower-case alphanumerics starting with a letter."
  }
}

variable "worker_node_pool" {
  description = "Pool for task execution (Celery workers and KubernetesExecutor pods)."
  type = object({
    name      = string
    vm_size   = string
    min_count = number
    max_count = number
    max_pods  = optional(number, 50)
  })
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{0,11}$", var.worker_node_pool.name))
    error_message = "Linux node pool names are 1-12 lower-case alphanumerics starting with a letter."
  }
}
