output "id" {
  description = "Key Vault resource ID."
  value       = azurerm_key_vault.this.id
}

output "name" {
  description = "Key Vault name."
  value       = azurerm_key_vault.this.name
}

output "secret_names" {
  description = "Secret key => full Key Vault secret name (names only, never values)."
  value       = { for k, s in azurerm_key_vault_secret.this : k => s.name }
}
