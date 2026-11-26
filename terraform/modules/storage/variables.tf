variable "name" {
  description = "Globally unique storage account name, 3-24 lower-case alphanumerics."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.name))
    error_message = "name must be 3-24 lower-case alphanumerics."
  }
}

variable "resource_group_name" {
  description = "Resource group for the account and its private endpoint."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "replication_type" {
  description = "Account replication: LRS, ZRS, GRS, GZRS, ..."
  type        = string
  default     = "ZRS"
}

variable "containers" {
  description = "Blob containers to create."
  type        = list(string)
}

variable "retention_days" {
  description = "Container name => delete blobs this many days after last modification."
  type        = map(number)
  default     = {}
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
  description = "Subnets with a Microsoft.Storage service endpoint allowed through the firewall."
  type        = list(string)
  default     = []
}

variable "private_endpoint" {
  description = "Blob private endpoint; null to skip."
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
