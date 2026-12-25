"""Read `terraform show -json` output into resources that know what they refer to."""
import re
from dataclasses import dataclass, field


@dataclass
class Resource:
    address: str          # one instance, such as azurerm_x.y["a"]
    config: str           # the block it came from, without instance keys
    type: str
    values: dict
    unknown: dict

    def is_unknown(self, name):
        return bool(self.unknown.get(name))


@dataclass
class Module:
    path: str             # "" for the root, "module.a.module.b" below it
    directory: str        # relative to the root; None when not a local folder
    config: dict
    call: dict = None
    parent: "Module" = None
    children: dict = field(default_factory=dict)

    def qualify(self, address):
        return f"{self.path}.{address}" if self.path else address


def _without_keys(address):
    return re.sub(r'\[(?:"(?:[^"\\]|\\.)*"|\d+)\]', "", address)


def references(expression):
    """Every reference anywhere inside a plan JSON expression."""
    if isinstance(expression, dict):
        if isinstance(expression.get("references"), list):
            yield from expression["references"]
        for key, value in expression.items():
            if key not in ("references", "constant_value"):
                yield from references(value)
    elif isinstance(expression, list):
        for value in expression:
            yield from references(value)


class Plan:
    def __init__(self, data):
        if not isinstance(data, dict) or "configuration" not in data:
            raise ValueError("not a Terraform plan: run `terraform show -json <planfile>`")
        if data.get("errored"):
            raise ValueError("this plan is incomplete because terraform plan failed")
        self.modules = {}
        self.blocks = {}   # config address -> (module, block)
        self._load(Module("", "", data["configuration"].get("root_module", {})))
        self.resources = []
        for change in data.get("resource_changes", []):
            after = change["change"].get("after")
            if change.get("mode") != "managed" or after is None:
                continue   # data sources, and resources about to be deleted
            unknown = change["change"].get("after_unknown")
            self.resources.append(Resource(
                change["address"], _without_keys(change["address"]), change["type"],
                after, unknown if isinstance(unknown, dict) else {}))

    def _load(self, module):
        self.modules[module.path] = module
        for block in module.config.get("resources", []):
            self.blocks[module.qualify(block["address"])] = (module, block)
        for name, call in module.config.get("module_calls", {}).items():
            source = call.get("source", "")
            local = source.startswith(("./", "../")) and module.directory is not None
            directory = f"{module.directory}/{source}".lstrip("/") if local else None
            child = Module(module.qualify(f"module.{name}"), directory,
                           call.get("module", {}), call, module)
            module.children[name] = child
            self._load(child)

    def of_type(self, *types):
        return [r for r in self.resources if r.type in types]

    def expressions(self, config):
        return self.blocks[config][1].get("expressions", {}) if config in self.blocks else {}

    def refs(self, config, attribute=None):
        """Config addresses that a block, or one attribute of it, points at.

        Follows variables up to the module call and module outputs down to the
        resource behind them.
        """
        if config not in self.blocks:
            return set()
        module, block = self.blocks[config]
        expressions = block.get("expressions", {})
        found = list(references(expressions.get(attribute, {}) if attribute else expressions))
        if any(r.startswith("each.") for r in found):
            found += references(block.get("for_each_expression", {}))
        return self._resolve(module, found, set())

    def _resolve(self, module, names, seen):
        result = set()
        for name in names:
            parts = _without_keys(name).split(".")
            key = (module.path, tuple(parts))
            if key in seen or len(parts) < 2:
                continue
            seen.add(key)
            if parts[0] == "var":
                if module.parent:
                    argument = module.call.get("expressions", {}).get(parts[1], {})
                    result |= self._resolve(module.parent, references(argument), seen)
            elif parts[0] == "module":
                child = module.children.get(parts[1])
                if child and len(parts) > 2:
                    output = child.config.get("outputs", {}).get(parts[2], {})
                    result |= self._resolve(child, references(output.get("expression", {})), seen)
            elif parts[0] == "data" and len(parts) > 2:
                result.add(module.qualify(".".join(parts[:3])))
            elif parts[0] not in ("local", "each", "count", "path", "self", "terraform"):
                result.add(module.qualify(".".join(parts[:2])))
        return result

    def linked(self, resource, attribute, target, target_attribute="name"):
        """Does this attribute point at the target, by reference or by equal value?"""
        if target.config in self.refs(resource.config, attribute):
            return True
        value = resource.values.get(attribute)
        return bool(value) and value == target.values.get(target_attribute)
