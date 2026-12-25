resource "azurerm_resource_group" "main" {
  name     = "rg-demo"
  location = "japaneast"
}

variable "db_password" {
  type      = string
  sensitive = true
}

resource "azurerm_postgresql_flexible_server" "main" {
  name                          = "psql-demo-20261225"
  resource_group_name           = azurerm_resource_group.main.name
  location                      = azurerm_resource_group.main.location
  version                       = "16"
  administrator_login           = "psqladmin"
  administrator_password        = var.db_password
  sku_name                      = "B_Standard_B1ms"
  zone                          = "1"
  public_network_access_enabled = false
}
