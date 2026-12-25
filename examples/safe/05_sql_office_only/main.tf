resource "azurerm_resource_group" "main" {
  name     = "rg-demo"
  location = "japaneast"
}

variable "db_password" {
  type      = string
  sensitive = true
}

resource "azurerm_mssql_server" "main" {
  name                         = "sql-demo-20261225"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = azurerm_resource_group.main.location
  version                      = "12.0"
  administrator_login          = "sqladmin"
  administrator_login_password = var.db_password
}

resource "azurerm_mssql_firewall_rule" "office" {
  name             = "office"
  server_id        = azurerm_mssql_server.main.id
  start_ip_address = "203.0.113.10"
  end_ip_address   = "203.0.113.20"
}
