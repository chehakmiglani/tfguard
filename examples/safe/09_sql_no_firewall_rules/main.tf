resource "azurerm_resource_group" "main" {
  name     = "rg-demo"
  location = "japaneast"
}

variable "db_password" {
  type      = string
  sensitive = true
}

# Public access is on by default, but with no firewall rule Azure refuses every address.
resource "azurerm_mssql_server" "main" {
  name                         = "sql-demo-20261225"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = azurerm_resource_group.main.location
  version                      = "12.0"
  administrator_login          = "sqladmin"
  administrator_login_password = var.db_password
}
