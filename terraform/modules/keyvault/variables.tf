variable "name" {
  description = "Globally unique Key Vault name, 3-24 characters."
  type        = string
  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]$", var.name))
    error_message = "name must be 3-24 alphanumerics or hyphens, starting with a letter."
  }
}

variable "resource_group_name" {
  description = "Resource group for the vault and its private endpoint."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "tenant_id" {
  description = "Entra tenant of the vault."
  type        = string
}

variable "deployer_object_id" {
  description = "Object ID of the principal running Terraform (gets Key Vault Secrets Officer)."
  type        = string
}

variable "secrets" {
  description = "Secret name (without prefix) => value."
  type        = map(string)
  sensitive   = true
}

variable "secret_prefix" {
  description = "Prefix for every secret name, e.g. airflow3-nonprod-."
  type        = string
  default     = ""
}

variable "public_network_access_enabled" {
  description = "Keep true if CI runners reach the public endpoint (still limited by the IP/subnet rules)."
  type        = bool
  default     = false
}

variable "allowed_ip_ranges" {
  description = "Public IP ranges allowed through the firewall (e.g. CI runner egress)."
  type        = list(string)
  default     = []
}

variable "allowed_subnet_ids" {
  description = "Subnets with a Microsoft.KeyVault service endpoint allowed through the firewall."
  type        = list(string)
  default     = []
}

variable "private_endpoint" {
  description = "Vault private endpoint; null to skip."
  type = object({
    subnet_id           = string
    private_dns_zone_id = string
  })
  default = null
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
