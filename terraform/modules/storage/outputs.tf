output "id" {
  description = "Storage account resource ID."
  value       = azurerm_storage_account.this.id
}

output "name" {
  description = "Storage account name."
  value       = azurerm_storage_account.this.name
}

output "primary_blob_endpoint" {
  description = "https://<name>.blob.core.windows.net/"
  value       = azurerm_storage_account.this.primary_blob_endpoint
}

output "container_ids" {
  description = "Container name => resource ID (for role assignment scopes)."
  value       = { for k, c in azurerm_storage_container.this : k => c.id }
}
