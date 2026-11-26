variable "name" {
  description = "User-assigned identity name."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group for the identity."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "oidc_issuer_url" {
  description = "AKS OIDC issuer URL."
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace of the ServiceAccounts."
  type        = string
}

variable "service_accounts" {
  description = "ServiceAccounts federated to the identity (max 20 per identity)."
  type        = list(string)
  validation {
    condition     = length(var.service_accounts) <= 20
    error_message = "A user-assigned identity supports at most 20 federated credentials."
  }
}

variable "role_assignments" {
  description = "Key => { scope, role } granted to the identity."
  type = map(object({
    scope = string
    role  = string
  }))
  default = {}
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
