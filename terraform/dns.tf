resource "azurerm_private_dns_a_record" "ui" {
  name                = var.dns_record_name
  zone_name           = data.azurerm_private_dns_zone.ui.name
  resource_group_name = data.azurerm_private_dns_zone.ui.resource_group_name
  ttl                 = 300
  records             = [var.ingress_private_ip]
  tags                = local.tags
}
