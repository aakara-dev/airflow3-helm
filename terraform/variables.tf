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
  type = string
}

variable "acr_name" {
  description = "Existing Azure Container Registry."
  type        = string
}

variable "acr_resource_group_name" {
  type = string
}

variable "private_dns_zone_name" {
  description = "Existing Private DNS zone for the Airflow 3 UI record, e.g. internal.example.com."
  type        = string
}

variable "private_dns_zone_resource_group_name" {
  type = string
}

variable "postgres_server_name" {
  description = "Existing PG16 Flexible Server (also hosts the live Airflow 2 DB - untouched)."
  type        = string
}

variable "postgres_resource_group_name" {
  type = string
}

variable "postgres_admin_username" {
  description = "PG admin login used only to create the airflow3 role and database."
  type        = string
}

variable "postgres_admin_password_secret_name" {
  description = "Name of the Key Vault secret holding the PG admin password."
  type        = string
}

variable "key_vault_name" {
  description = "Existing Key Vault (RBAC mode) that stores Airflow 3 secrets."
  type        = string
}

variable "key_vault_resource_group_name" {
  type = string
}

# ---------------------------------------------------------------- storage
variable "storage_account_name" {
  description = "Globally unique name, 3-24 lower-case alphanumerics."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.storage_account_name))
    error_message = "storage_account_name must be 3-24 lower-case alphanumerics."
  }
}

variable "storage_replication_type" {
  type    = string
  default = "ZRS"
}

variable "storage_public_network_access_enabled" {
  description = "Keep true if GitLab runners reach blob storage over the public endpoint (restricted by IP rules)."
  type        = bool
  default     = false
}

variable "storage_allowed_ip_ranges" {
  description = "Public IP ranges (runner egress) allowed through the storage firewall. With public access enabled, at least one range or subnet is required (see storage.tf precondition)."
  type        = list(string)
  default     = []
}

variable "storage_allowed_subnet_ids" {
  description = "Subnets (e.g. AKS node subnet with Microsoft.Storage service endpoint) allowed through the firewall."
  type        = list(string)
  default     = []
}

variable "create_private_endpoint" {
  description = "Create a blob private endpoint (required when the cluster reaches storage privately)."
  type        = bool
  default     = true
}

variable "private_endpoint_subnet_id" {
  type    = string
  default = null
}

variable "blob_private_dns_zone_id" {
  description = "Existing privatelink.blob.core.windows.net zone ID for the private endpoint."
  type        = string
  default     = null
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

# ---------------------------------------------------------------- kubernetes / identity
variable "kubernetes_namespace" {
  description = "Namespace of the Airflow 3 Helm release."
  type        = string
  default     = "airflow3"
}

variable "platform_service_accounts" {
  description = "Shared control-plane ServiceAccounts federated to the platform identity (names set in helm/values-base.yaml). Team workers and task pods use per-team identities instead."
  type        = list(string)
  default = [
    "airflow3-scheduler",
    "airflow3-dag-processor",
    "airflow3-api-server",
    "airflow3-triggerer",
  ]
}

variable "secret_sync_service_account" {
  description = "ServiceAccount of the Key Vault CSI sync pod (helm/platform/secret-sync.yaml); the only identity allowed to read Airflow secrets."
  type        = string
  default     = "airflow3-secret-sync"
}

variable "remote_log_prefix" {
  description = "Folder inside the logs container that holds task logs; must match config.logging.remote_base_log_folder (wasb://<prefix>) in helm/values-base.yaml."
  type        = string
  default     = "task-logs"
}

variable "gitlab_oidc_issuer" {
  description = "GitLab instance URL used as the OIDC issuer for team DAG-deploy pipelines, e.g. https://gitlab.example.com (no trailing slash)."
  type        = string
  validation {
    condition     = can(regex("^https://[^/]+$", var.gitlab_oidc_issuer))
    error_message = "gitlab_oidc_issuer must be https://<host> without a path or trailing slash."
  }
}

# The two variables below are generated by scripts/render_team_config.py into
# build/<env>/terraform.auto.tfvars.json - do not set them by hand.
variable "team_envs" {
  description = "Team sub-environments hosted by this instance (from config/teams.yaml)."
  type        = list(string)
  validation {
    condition     = alltrue([for t in var.team_envs : can(regex("^[a-z][a-z0-9]{1,20}_[a-z][a-z0-9]{1,9}$", t))])
    error_message = "Each team_env must be <team>_<subenv> without further underscores (see config/teams.yaml)."
  }
}

variable "team_ci" {
  description = "team_env => GitLab project path and branch allowed to publish that team_env's DAGs (from config/teams.yaml dag_repo/ci_branch)."
  type = map(object({
    repo   = string
    branch = string
  }))
  default = {}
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

# ---------------------------------------------------------------- secrets
variable "entra_client_secret_name" {
  description = "Key Vault secret (created manually) holding the Entra app registration client secret for UI login."
  type        = string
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
  type    = list(string)
  default = ["1", "2", "3"]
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
  description = "Pool for task execution (Celery worker sets and KubernetesExecutor pods)."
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
