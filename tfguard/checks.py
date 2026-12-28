"""The five checks. Each returns findings that carry the facts risk.py links on."""
import ipaddress
import re
from dataclasses import dataclass, field

from . import hcl
from .plan import references

CHECKS = {
    "storage_public": "Storage open to the public",
    "ssh_open": "SSH open to the whole internet",
    "database_public": "Database reachable from the internet",
    "broad_permissions": "Overly broad permissions",
    "secret_in_code": "Password written in the code",
}


@dataclass
class Finding:
    check: str
    address: str
    score: int
    summary: str
    advice: str
    key: str = ""                              # tells apart findings on one address
    edits: list = field(default_factory=list)  # see fixes.py
    links: set = field(default_factory=set)    # config addresses this finding is about
    scope: str = ""                            # broad_permissions: "all" or a resource group

    @property
    def id(self):
        return ":".join(p for p in (self.check, self.address, self.key) if p)


def run(plan, source=None):
    """Return (findings, notes). Notes are settings the plan cannot show yet."""
    notes = []
    findings = [*storage(plan, notes), *ssh(plan, notes), *databases(plan, notes),
                *permissions(plan, notes), *secrets(plan, source)]
    return findings, notes


def _unknown(notes, resource, *names):
    for name in names:
        if resource.is_unknown(name) and not resource.values.get(name):
            notes.append(f"{resource.address}: `{name}` is only known after apply, so it was not checked")


# 1 ------------------------------------------------------------------ storage

def storage(plan, notes):
    accounts = plan.of_type("azurerm_storage_account")
    rules = plan.of_type("azurerm_storage_account_network_rules")
    exposed = set()

    def fenced(account):
        if account.values.get("public_network_access_enabled") is False:
            return True
        inline = account.values.get("network_rules") or []
        separate = [r.values for r in rules if plan.linked(r, "storage_account_id", account, "id")]
        return any(r.get("default_action") == "Deny" for r in [*inline, *separate])

    for c in plan.of_type("azurerm_storage_container"):
        _unknown(notes, c, "container_access_type")
        access = c.values.get("container_access_type")
        if access not in ("blob", "container"):
            continue
        owners = [a for a in accounts if plan.linked(c, "storage_account_id", a, "id")
                  or plan.linked(c, "storage_account_name", a)]
        if any(a.values.get("allow_nested_items_to_be_public") is False for a in owners):
            continue   # the account overrides the container, nothing is public
        exposed |= {a.config for a in owners}
        behind_fence = bool(owners) and all(fenced(a) for a in owners)
        score = 20 if behind_fence else 80 if access == "container" else 70
        what = "list and download every file" if access == "container" else "download any file by its URL"
        who = "Anyone on an allowed network" if behind_fence else "Anyone on the internet"
        edits = [("set", c.config, (), "container_access_type", '"private"')]
        edits += [("set", a.config, (), "allow_nested_items_to_be_public", "false") for a in owners]
        yield Finding("storage_public", c.address, score, f"{who} can {what} without signing in.",
                      "Make the container private and turn off public access on the account. "
                      "Share files with short-lived SAS links instead.",
                      edits=edits, links={c.config} | {a.config for a in owners})

    for a in accounts:
        if a.config in exposed or fenced(a) or not a.values.get("allow_nested_items_to_be_public"):
            continue
        yield Finding("storage_public", a.address, 25,
                      "No public container found, but the account lets anyone who manages it make one public. "
                      "This is the provider's default.",
                      "Set allow_nested_items_to_be_public to false.",
                      edits=[("set", a.config, (), "allow_nested_items_to_be_public", "false")],
                      links={a.config})


# 2 ---------------------------------------------------------------------- SSH

ANYWHERE = {"*", "any", "internet", "0.0.0.0/0", "::/0"}


def _values(rule, name):
    plural = name + ("es" if name.endswith("prefix") else "s")
    return [str(v) for v in [rule.get(name), *(rule.get(plural) or [])] if v not in (None, "")]


def _broad(prefix):
    if prefix.lower() in ANYWHERE:
        return True
    try:
        net = ipaddress.ip_network(prefix, strict=False)
    except ValueError:
        return False   # a service tag such as VirtualNetwork
    # /0 split into a few halves or quarters is still the whole internet.
    return net.prefixlen <= (4 if net.version == 4 else 8) and not net.is_private


def _span(port):
    if port == "*":
        return 0, 65535
    low, _, high = port.partition("-")
    return int(low), int(high or low)


def _covers_ssh(rule):
    return str(rule.get("protocol")).lower() in ("*", "tcp") and any(
        low <= 22 <= high for low, high in map(_span, _values(rule, "destination_port_range")))


def _is(rule, direction, access):
    return (str(rule.get("direction")).lower(), str(rule.get("access")).lower()) == (direction, access)


def without_ssh(ports):
    """The same port list with 22 cut out."""
    out = []
    for port in ports:
        low, high = _span(port)
        if not low <= 22 <= high:
            out.append(port)
            continue
        for a, b in ((low, 21), (23, high)):
            if a <= b:
                out.append(str(a) if a == b else f"{a}-{b}")
    return out


def _attached(plan, group):
    """(is it attached to anything, VMs behind it, does one have a public IP)"""
    nics = plan.of_type("azurerm_network_interface")
    subnets, direct = set(), set()
    for a in plan.of_type("azurerm_subnet_network_security_group_association"):
        if group in plan.refs(a.config, "network_security_group_id"):
            subnets |= plan.refs(a.config, "subnet_id") or {a.config}
    for a in plan.of_type("azurerm_network_interface_security_group_association"):
        if group in plan.refs(a.config, "network_security_group_id"):
            direct |= plan.refs(a.config, "network_interface_id") or {a.config}
    behind = {n.config for n in nics if n.config in direct or plan.refs(n.config) & subnets}
    public = {n.config for n in nics if n.config in behind and any(
        "azurerm_public_ip" in ref for ref in plan.refs(n.config, "ip_configuration"))}
    public |= {n.config for n in nics if n.config in behind and any(
        ip.get("public_ip_address_id") for ip in n.values.get("ip_configuration") or [])}
    machines = plan.of_type("azurerm_linux_virtual_machine", "azurerm_windows_virtual_machine",
                            "azurerm_virtual_machine")
    reach = {m.config: plan.refs(m.config, "network_interface_ids") for m in machines}
    return (bool(subnets or direct), {m for m, n in reach.items() if n & behind},
            any(n & public for n in reach.values()))


def ssh(plan, notes):
    separate = plan.of_type("azurerm_network_security_rule")
    groups = []   # (config address of the group, [(resource, rule, is it inline)])
    claimed = set()
    for g in plan.of_type("azurerm_network_security_group"):
        rules = [(g, rule, True) for rule in g.values.get("security_rule") or []]
        for r in separate:
            if plan.linked(r, "network_security_group_name", g):
                rules.append((r, r.values, False))
                claimed.add(r.address)
        groups.append((g.config, rules))
    groups += [("", [(r, r.values, False)]) for r in separate if r.address not in claimed]

    for group, rules in groups:
        blocked_at = min((rule.get("priority") or 9999 for _, rule, _ in rules
                          if _is(rule, "inbound", "deny") and _covers_ssh(rule)
                          and any(s.lower() in ANYWHERE - {"::/0"} for s in _values(rule, "source_address_prefix"))
                          and "*" in _values(rule, "destination_address_prefix")
                          and "*" in _values(rule, "source_port_range")), default=9999)
        attached, machines, public_ip = _attached(plan, group) if group else (False, set(), False)
        for resource, rule, inline in rules:
            if not inline:
                _unknown(notes, resource, "source_address_prefix", "source_address_prefixes")
            if not (_is(rule, "inbound", "allow") and _covers_ssh(rule)):
                continue
            if not any(map(_broad, _values(rule, "source_address_prefix"))):
                continue
            if blocked_at < (rule.get("priority") or 0):
                continue   # a deny with a lower number is applied first
            if public_ip:
                score, where = 80, "a machine with a public IP address"
            elif attached:
                score, where = 65, "a network in this plan, though no public IP address is visible here"
            else:
                score, where = 40, "nothing in this plan yet"
            ports = _values(rule, "destination_port_range")
            path = ("security_rule", rule.get("name")) if inline else ()
            if without_ssh(ports):   # the rule also serves other ports: keep those open
                quoted = ", ".join(f'"{p}"' for p in without_ssh(ports))
                edits = [("set", resource.config, path, "destination_port_ranges", f"[{quoted}]"),
                         ("unset", resource.config, path, "destination_port_range")]
                advice = "Cut port 22 out of the range and leave the other ports as they are."
            else:
                edits = [("set", resource.config, path, "source_address_prefix", '"VirtualNetwork"'),
                         ("unset", resource.config, path, "source_address_prefixes")]
                advice = "Allow SSH only from inside the network."
            yield Finding("ssh_open", resource.address, score,
                          f"Rule '{rule.get('name')}' lets the whole internet reach port 22 "
                          f"({', '.join(ports)}). It applies to {where}.",
                          advice + " Connect through Azure Bastion, a VPN or your office address range.",
                          key=str(rule.get("name")), edits=edits,
                          links={resource.config, group} - {""} | machines)


# 3 ---------------------------------------------------------------- databases

FIREWALLS = {   # firewall rule type -> (server type, attribute that names the server)
    "azurerm_mssql_firewall_rule": ("azurerm_mssql_server", "server_id"),
    "azurerm_postgresql_flexible_server_firewall_rule": ("azurerm_postgresql_flexible_server", "server_id"),
    "azurerm_mysql_flexible_server_firewall_rule": ("azurerm_mysql_flexible_server", "server_name"),
    "azurerm_postgresql_firewall_rule": ("azurerm_postgresql_server", "server_name"),
}


def databases(plan, notes):
    for r in plan.of_type(*FIREWALLS):
        server_type, attribute = FIREWALLS[r.type]
        target = "id" if attribute == "server_id" else "name"
        _unknown(notes, r, "start_ip_address", "end_ip_address")
        try:
            low = int(ipaddress.IPv4Address(r.values.get("start_ip_address")))
            high = int(ipaddress.IPv4Address(r.values.get("end_ip_address")))
        except ValueError:
            continue
        servers = [s for s in plan.of_type(server_type) if plan.linked(r, attribute, s, target)]
        if servers and all(s.values.get("public_network_access_enabled") is False
                           or s.values.get("public_network_access") == "Disabled"
                           or s.values.get("delegated_subnet_id") for s in servers):
            continue   # the server ignores its firewall rules
        if low == high == 0:
            score, who = 40, "Any service running in Azure, including other customers' subscriptions,"
        elif high - low + 1 >= 2 ** 24:
            score, who = 75, "The whole internet, or a very large part of it,"
        elif high - low + 1 >= 2 ** 16:
            score, who = 45, f"A range of {high - low + 1:,} addresses"
        else:
            continue
        yield Finding("database_public", r.address, score,
                      f"{who} can reach the database login "
                      f"({r.values['start_ip_address']} to {r.values['end_ip_address']}).",
                      "Remove this firewall rule. Use a private endpoint, or a rule for the exact "
                      "addresses that need access.",
                      edits=[("remove", r.config)],
                      links={r.config} | {s.config for s in servers})

    for c in plan.of_type("azurerm_cosmosdb_account"):
        if (c.values.get("public_network_access_enabled") is False or c.values.get("ip_range_filter")
                or c.values.get("is_virtual_network_filter_enabled")):
            continue
        yield Finding("database_public", c.address, 65,
                      "Every network can reach this Cosmos DB account, so a leaked key is enough to read it.",
                      "Turn off public network access and use a private endpoint.",
                      edits=[("set", c.config, (), "public_network_access_enabled", "false")],
                      links={c.config})


# 4 -------------------------------------------------------------- permissions

ROLE_IDS = {
    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635": "Owner",
    "b24988ac-6180-42a0-ab88-20f7382dd24c": "Contributor",
    "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9": "User Access Administrator",
    "f58310d9-a9f6-439a-9e8d-f62e7b41a168": "Role Based Access Control Administrator",
}
ROLE_SCORES = {   # role -> (score on a subscription or above, score on a resource group)
    "Owner": (70, 45),
    "User Access Administrator": (70, 45),
    "Role Based Access Control Administrator": (65, 40),
    "Contributor": (60, 0),
}
WILDCARDS = {"*", "*/write", "microsoft.authorization/*", "microsoft.authorization/roleassignments/write"}


def _scope(plan, r):
    """'all' for a subscription or above, a resource group address or id, or None."""
    value = r.values.get("scope")
    if isinstance(value, str):
        if re.fullmatch(r"/|/subscriptions/[^/]+/?|/providers/Microsoft\.Management/managementGroups/[^/]+/?",
                        value, re.I):
            return "all"
        return value if re.fullmatch(r"/subscriptions/[^/]+/resourceGroups/[^/]+/?", value, re.I) else None
    refs = plan.refs(r.config, "scope")
    if any(re.search(r"\bazurerm_(subscription|management_group)\.", ref) for ref in refs):
        return "all"
    return next((ref for ref in refs if re.search(r"(^|\.)azurerm_resource_group\.", ref)
                 and not re.search(r"(^|\.)data\.", ref)), None)


def permissions(plan, notes):
    for r in plan.of_type("azurerm_role_assignment"):
        if not r.values.get("role_definition_id"):
            _unknown(notes, r, "role_definition_name")
        role = r.values.get("role_definition_name")
        by_id = str(r.values.get("role_definition_id") or "").rstrip("/").rsplit("/", 1)[-1].lower()
        role = role or ROLE_IDS.get(by_id)
        if role not in ROLE_SCORES:
            continue
        if role not in ("Owner", "Contributor") and r.values.get("condition"):
            continue   # limited to the roles named in the condition
        scope = _scope(plan, r)
        if not scope:
            if not isinstance(r.values.get("scope"), str) and not plan.refs(r.config, "scope"):
                notes.append(f"{r.address}: could not tell what `scope` covers, so it was not checked")
            continue
        score = ROLE_SCORES[role][0 if scope == "all" else 1]
        if not score:
            continue
        area = "a whole subscription or more" if scope == "all" else "a whole resource group"
        power = "change or delete everything" if role == "Contributor" else "take full control, including access rights,"
        yield Finding("broad_permissions", r.address, score,
                      f"{role} on {area}: whoever holds this identity can {power} there.",
                      "Grant the smallest role that does the job, on the one resource that needs it. "
                      "Reader is a safe starting point, not a drop-in replacement.",
                      edits=[("set", r.config, (), "role_definition_name", '"Reader"'),
                             ("unset", r.config, (), "role_definition_id")],
                      links={r.config} | plan.refs(r.config, "principal_id"), scope=scope)

    for r in plan.of_type("azurerm_role_definition"):
        actions = [a for p in r.values.get("permissions") or [] for a in p.get("actions") or []]
        wide = [a for a in actions if a.lower() in WILDCARDS]
        if wide:
            yield Finding("broad_permissions", r.address, 60,
                          f"This custom role allows {', '.join(wide)}, which is close to Owner under another name.",
                          "List only the actions that are needed.",
                          edits=[("set", r.config, ("permissions", None), "actions", '["*/read"]')],
                          links={r.config}, scope=_scope(plan, r) or "")


# 5 ------------------------------------------------------------------ secrets

SECRET_KEY = re.compile(r"(password|passwd|pwd|secret|token|api_?key|access_?key|private_?key|shared_?key"
                        r"|account_?key|connection_?string|credentials?)(_wo)?(_?\d+)?$", re.I)
SECRET_VALUE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(AccountKey|SharedAccessKey|SharedAccessSignature|Password|Pwd)=[^;\s]{6,}"
                          r"|://[^/\s:@]+:[^/\s:@]+@", re.I)
CONNECTION = re.compile(r"connection_?string$", re.I)   # often holds no password, so only its value counts
HARMLESS = re.compile(r"\s*$|<[^<>]*>$|@Microsoft\.KeyVault\(|https?://[^@\s]*$|true$|false$|null$", re.I)


def is_secret(key, value, resource_type=""):
    if not isinstance(value, str) or HARMLESS.match(value):
        return False
    named = (SECRET_KEY.search(key) and not CONNECTION.search(key)) or (resource_type == "azurerm_key_vault_secret" and key == "value")
    return bool(named or SECRET_VALUE.search(value))


def _constants(expression, key=""):
    """(key, literal) pairs in a plan JSON expression."""
    if isinstance(expression, dict):
        if "constant_value" in expression:
            yield from _flatten(expression["constant_value"], key)
        for name, value in expression.items():
            if name not in ("constant_value", "references"):
                yield from _constants(value, name)
    elif isinstance(expression, list):
        for value in expression:
            yield from _constants(value, key)


def _flatten(value, key):
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from _flatten(inner, name)
    elif isinstance(value, list):
        for inner in value:
            yield from _flatten(inner, key)
    else:
        yield key, value


def source_literals(text, items):
    """(attribute, string) for every plain string under these items, maps included."""
    for item in items:
        if isinstance(item, hcl.Block):
            yield from source_literals(text, item.items)
            continue
        value = hcl.literal(text, item)
        if value is not None:
            yield item, value
        elif text[item.value_start] == "{" and text[item.value_end - 1] == "}":
            try:
                inner = hcl.parse(text, item.value_start + 1, item.value_end - 1, hcl.mask(text))
            except ValueError:
                continue   # a for expression, not a plain map
            yield from source_literals(text, inner)


def secrets(plan, source=None):
    """Literals from the plan, plus locals and mixed maps when the source is given."""
    found = {}   # address -> set of keys
    for config, (module, block) in plan.blocks.items():
        if block.get("mode") == "managed":
            for key, value in _constants(block.get("expressions", {})):
                if is_secret(key, value, block["type"]):
                    found.setdefault(config, set()).add(key)
    for module in plan.modules.values():
        for name, variable in module.config.get("variables", {}).items():
            if is_secret(name, variable.get("default")) or (
                    isinstance(variable.get("default"), str) and variable.get("default")
                    and not HARMLESS.match(variable["default"]) and _fills_secret(plan, module, name)):
                found.setdefault(module.qualify(f"var.{name}"), set()).add("default")
        for name, child in module.children.items():
            for key, value in _constants(child.call.get("expressions", {})):
                if is_secret(key, value):
                    found.setdefault(child.path, set()).add(key)
    for module, _, text, items in (source.files(plan) if source else ()):
        for item in items:
            if not isinstance(item, hcl.Block):
                continue
            if item.type == "locals":
                for attr, value in source_literals(text, item.items):
                    if is_secret(attr.name, value):
                        found.setdefault(module.qualify(f"local.{attr.name}"), set()).add(attr.name)
            elif item.type == "resource" and len(item.labels) == 2:
                for attr, value in source_literals(text, item.items):
                    if is_secret(attr.name, value, item.labels[0]):
                        found.setdefault(module.qualify(".".join(item.labels)), set()).add(attr.name)

    for address, keys in found.items():
        module = plan.blocks[address][0] if address in plan.blocks else None
        variable = re.search(r"(^|\.)var\.([^.]+)$", address)
        users = {address} if module else _users(plan, address)
        advice = "Take it from a variable or Key Vault. Then change the password, because it stays in the Git history."
        yield Finding("secret_in_code", address, 60,
                      ("The default value of this variable is a password that anyone with the code can read."
                       if variable else
                       f"{', '.join(sorted(keys))} {'is' if len(keys) == 1 else 'are'} written as plain text, "
                       "so anyone with the code can read it."),
                      advice, edits=[("secret", address, tuple(sorted(keys)))], links=users)


def _inputs(expression, key=""):
    """(attribute, references) for every attribute, those in nested blocks included."""
    if isinstance(expression, list):
        for inner in expression:
            yield from _inputs(inner, key)
    elif isinstance(expression, dict):
        if "references" in expression:
            yield key, references(expression)
        else:
            for name, inner in expression.items():
                yield from _inputs(inner, name)


def _fills_secret(plan, module, name):
    for owner, block in plan.blocks.values():
        if owner is module:
            for key, used in _inputs(block.get("expressions", {})):
                if SECRET_KEY.search(key) and not CONNECTION.search(key) and f"var.{name}" in used:
                    return True
    return False


def _users(plan, address):
    """Blocks in the same module that read this variable or local."""
    path, _, name = address.rpartition(".var.") if ".var." in address else address.rpartition(".local.")
    wanted = address[len(path) + 1:] if path else address
    return {address} | {config for config, (module, block) in plan.blocks.items()
                        if module.path == path and wanted in references(block.get("expressions", {}))}
