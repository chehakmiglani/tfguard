resource "azurerm_resource_group" "main" {
  name     = "rg-demo"
  location = "japaneast"
}

resource "azurerm_storage_account" "main" {
  name                            = "stdemo20261225"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  allow_nested_items_to_be_public = true
}

# Only one of the two containers is public, and it also lists its files.
resource "azurerm_storage_container" "data" {
  for_each = {
    invoices = "container"
    backups  = "private"
  }

  name                  = each.key
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = each.value
}
