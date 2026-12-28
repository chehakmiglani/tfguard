"""Cases the examples do not cover."""
import pytest
from conftest import make_plan, ref, rule

from tfguard import cli
from tfguard.checks import is_secret, without_ssh

NSG = "azurerm_network_security_group.n"


def found(*resources, **kw):
    return cli.scan(make_plan(*resources, **kw))[1]


def ssh(*rules):
    return [f.key for f in found((NSG, {"name": "n", "security_rule": list(rules)}, {}))]


@pytest.mark.parametrize("bad", [
    rule(source="0.0.0.0/0"), rule(source="Internet"), rule(source="::/0"), rule(source="0.0.0.0/1"),
    rule(ports="*"), rule(ports="0-1024"), rule(protocol="*"), rule(protocol="TCP", direction="inbound"),
    rule(source=None, source_address_prefixes=["10.0.0.0/8", "*"]),
    rule(ports=None, destination_port_ranges=["80", "22"]),
])
def test_ssh_open(bad):
    assert ssh(bad) == ["r"]


@pytest.mark.parametrize("good", [
    rule(source="10.0.0.0/8"), rule(source="VirtualNetwork"), rule(source="AzureCloud"), rule(source=""),
    rule(ports="2222"), rule(ports="23-100"), rule(protocol="Udp"), rule(protocol="Icmp"),
    rule(access="Deny"), rule(direction="Outbound"),
])
def test_ssh_not_open(good):
    assert ssh(good) == []


def test_deny_only_helps_when_it_is_first_and_covers_everyone():
    assert ssh(rule("d", 90, "Deny"), rule("a", 100)) == []
    assert ssh(rule("d", 110, "Deny"), rule("a", 100)) == ["a"]
    assert ssh(rule("d", 90, "Deny", source="198.51.100.0/24"), rule("a", 100)) == ["a"]
    assert ssh(rule("d", 90, "Deny", protocol="Udp"), rule("a", 100)) == ["a"]


def test_cutting_ssh_out_of_a_port_list():
    assert without_ssh(["*"]) == ["0-21", "23-65535"]
    assert without_ssh(["22-23", "443"]) == ["23", "443"]
    assert without_ssh(["22"]) == []


def db(low, high, **server):
    return found(("azurerm_mssql_server.s", {"name": "s", **server}, {}),
                 ("azurerm_mssql_firewall_rule.f", {"start_ip_address": low, "end_ip_address": high},
                  {"server_id": ref("azurerm_mssql_server.s.id", "azurerm_mssql_server.s")}))


def test_database_ranges():
    assert db("0.0.0.0", "255.255.255.255")[0].score == 75
    assert db("0.0.0.0", "127.255.255.255")[0].score == 75
    assert db("0.0.0.0", "0.0.0.0")[0].score == 40      # every Azure customer
    assert db("203.0.113.1", "203.0.113.9") == []
    assert db("0.0.0.0", "255.255.255.255", public_network_access_enabled=False) == []


def storage(access="blob", **account):
    return found(("azurerm_storage_account.a", {"name": "a", "allow_nested_items_to_be_public": True, **account}, {}),
                 ("azurerm_storage_container.c", {"container_access_type": access},
                  {"storage_account_id": ref("azurerm_storage_account.a.id", "azurerm_storage_account.a")}))


def test_storage_context():
    assert [f.score for f in storage()] == [70]
    assert storage(allow_nested_items_to_be_public=False) == []
    assert [f.score for f in storage(network_rules=[{"default_action": "Deny"}])] == [20]
    assert [f.address for f in storage("private")] == ["azurerm_storage_account.a"]   # low, not blocked


def role(scope, name="Owner", expressions=None, **extra):
    return found(("azurerm_role_assignment.r", {"role_definition_name": name, **({"scope": scope} if scope else {}),
                                                **extra}, expressions or {}))


def test_permission_scopes():
    sub = "/subscriptions/0"
    assert role(sub)[0].score == 70
    assert role("/providers/Microsoft.Management/managementGroups/m")[0].score == 70
    assert role(sub + "/resourceGroups/g")[0].score == 45
    assert role(sub + "/resourceGroups/g", "Contributor") == []
    assert role(sub + "/resourceGroups/g/providers/Microsoft.Storage/storageAccounts/a") == []
    assert role(sub, None, role_definition_id="/providers/x/8E3AF657-A8FF-443C-A75C-2FE8C4BCB635")[0].score == 70
    assert role(sub, "User Access Administrator", condition="...") == []
    assert role(None, expressions={"scope": ref("data.azurerm_subscription.c.id", "data.azurerm_subscription.c")})[0].scope == "all"


@pytest.mark.parametrize("key,value,expected", [
    ("admin_password", "x1", True), ("DB_PASSWORD", "abc", True), ("apiKey", "abc", True),
    ("conn", "Server=a;Password=abcdef1;", True), ("url", "postgres://u:pw@host/db", True),
    ("password_wo", "abc", True), ("password", "", False), ("password", None, False),
    ("disable_password_authentication", "false", False), ("secret_name", "db", False),
    ("key_vault_secret_id", "https://kv/secrets/x", False), ("token_url", "https://a/b", False),
    ("client_secret", "<client-secret>", False), ("connection_string", "Server=s;Integrated Security=SSPI", False),
    ("connection_string", "AccountName=a;AccountKey=abcdefgh", True),
    ("API_TOKEN", "@Microsoft.KeyVault(SecretUri=x)", False), ("public_key", "ssh-rsa AAAA", False),
])
def test_secret_names_and_values(key, value, expected):
    assert is_secret(key, value) is expected


def test_variable_default_counts_only_when_it_is_or_fills_a_password():
    server = ("azurerm_mssql_server.s", {}, {"administrator_login_password": ref("var.x"), "name": ref("var.y")})
    ids = [f.address for f in found(server, variables={"x": {"default": "abc"}, "y": {"default": "abc"}})]
    assert ids == ["var.x"]


def test_connection_string_without_a_password_is_quiet():
    """Seen in Microsoft's 101-app-service-app-deploy."""
    app = ("azurerm_app_service.a", {}, {"connection_string": [{"name": ref("var.n"), "value": ref("var.v")}]})
    assert not found(app, variables={"n": {"default": "Database"}, "v": {"default": "Server=s;Integrated Security=SSPI"}})
    assert found(app, variables={"v": {"default": "Server=s;User=u;Password=abcdef1"}})[0].address == "var.v"
    nested = ("azurerm_linux_virtual_machine_scale_set.v", {}, {"os_profile": [{"admin_password": ref("var.x")}]})
    assert [f.address for f in found(nested, variables={"x": {"default": "abc"}})] == ["var.x"]


def test_unrelated_findings_are_not_joined():
    items = cli.scan(make_plan(
        ("azurerm_mssql_server.s", {"name": "s"}, {}),
        ("azurerm_mssql_firewall_rule.f", {"start_ip_address": "0.0.0.0", "end_ip_address": "255.255.255.255"},
         {"server_id": ref("azurerm_mssql_server.s")}),
        ("azurerm_linux_virtual_machine.v", {}, {"admin_password": {"constant_value": "abcdef"}}),
        ("azurerm_role_assignment.r", {"role_definition_name": "Owner"},
         {"scope": ref("azurerm_resource_group.other.id")})))[2]
    assert len(items) == 3 and not any(i.id.startswith("path:") for i in items)


def test_unknown_values_are_reported_not_ignored():
    notes = cli.scan(make_plan(("azurerm_storage_container.c", {}, {}, {"container_access_type": True})))[3]
    assert "only known after apply" in notes[0]


def test_deleted_resources_are_skipped():
    data = make_plan((NSG, {"name": "n", "security_rule": [rule()]}, {}))
    data["resource_changes"][0]["change"] = {"actions": ["delete"], "after": None}
    assert cli.scan(data)[1] == []
