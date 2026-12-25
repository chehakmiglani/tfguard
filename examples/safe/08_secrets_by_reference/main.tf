resource "azurerm_resource_group" "main" {
  name     = "rg-demo"
  location = "japaneast"
}

variable "db_password" {
  type      = string
  sensitive = true
}

resource "azurerm_mssql_server" "main" {
  name                          = "sql-demo-20261225"
  resource_group_name           = azurerm_resource_group.main.name
  location                      = azurerm_resource_group.main.location
  version                       = "12.0"
  administrator_login           = "sqladmin"
  administrator_login_password  = var.db_password
  public_network_access_enabled = false
}

resource "azurerm_service_plan" "main" {
  name                = "plan-demo"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  os_type             = "Linux"
  sku_name            = "B1"
}

resource "azurerm_linux_web_app" "main" {
  name                = "app-demo-20261225"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  service_plan_id     = azurerm_service_plan.main.id

  site_config {}

  app_settings = {
    # These look like secrets by name but only point at one.
    DB_PASSWORD         = "@Microsoft.KeyVault(SecretUri=https://kv-demo.vault.azure.net/secrets/db/)"
    PASSWORD_MIN_LENGTH = "14"
    SECRET_NAME         = "db"
    TOKEN_URL           = "https://login.example.com/token"
  }
}
