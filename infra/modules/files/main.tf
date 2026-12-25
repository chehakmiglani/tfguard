variable "resource_group_name" {
  type = string
}

variable "location" {
  type = string
}

variable "access" {
  type = string
}

resource "azurerm_storage_account" "main" {
  name                            = "stfiles20261225"
  resource_group_name             = var.resource_group_name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  allow_nested_items_to_be_public = false
}

resource "azurerm_storage_container" "main" {
  name                  = "files"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = var.access
}
