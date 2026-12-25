"""Apply suggested fixes to a copy of the source. The original is never written."""
import difflib
import re
import secrets as random
import shutil
from pathlib import Path

from . import hcl
from .checks import is_secret, source_literals

IGNORE = shutil.ignore_patterns(".terraform", "*.tfstate*", ".git", "*.tfplan", ".venv", "node_modules")


class NoFix(Exception):
    """This one needs a person."""


class Source:
    def __init__(self, root):
        self.root = Path(root)

    def folder(self, module):
        return None if module.directory is None else self.root / module.directory

    def files(self, plan):
        """(module, path, text, items) for each .tf file, each folder once."""
        seen = set()
        for module in plan.modules.values():
            folder = self.folder(module)
            if folder is None or not folder.is_dir() or folder.resolve() in seen:
                continue
            seen.add(folder.resolve())
            for path in sorted(folder.glob("*.tf")):
                text = path.read_bytes().decode("utf-8-sig")
                yield module, path, text, hcl.parse(text)

    def find(self, plan, config):
        """The file and block of a config address such as module.a.azurerm_x.y or var.z."""
        if config in plan.blocks:
            module, block = plan.blocks[config]
            kind, labels = "resource", [block["type"], block["name"]]
        elif config in plan.modules:
            module, kind, labels = plan.modules[config].parent, "module", [config.rsplit(".", 1)[-1]]
        else:
            path, _, rest = config.rpartition("var.")
            module, kind, labels = plan.modules[path.rstrip(".")], "variable", [rest]
        folder = self.folder(module)
        if folder is None:
            raise NoFix("it is inside a module that is not a local folder")
        for path in sorted(folder.glob("*.tf")):
            text = path.read_bytes().decode("utf-8-sig")
            for item in hcl.parse(text):
                if isinstance(item, hcl.Block) and item.type == kind and item.labels == labels:
                    return module, path, text, item
        raise NoFix("its block was not found in the source")


def copy_source(source, target):
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"{target} is not empty")
    shutil.copytree(source, target, ignore=IGNORE, dirs_exist_ok=True)
    return Source(target)


def _write(path, text):
    path.write_bytes(text.encode())


def _step_into(text, block, path):
    if not path:
        return block
    kind, name = path
    for inner in block.blocks(kind):
        attr = inner.attr("name")
        if name is None or (attr and hcl.literal(text, attr) == name):
            return inner
    raise NoFix(f"its {kind} block is generated, so there is no single place to edit")


def _new_variable(source, plan, wanted):
    taken = set(plan.modules[""].config.get("variables", {}))
    for path in source.root.glob("*.tf"):
        taken |= {i.labels[0] for i in hcl.parse(path.read_bytes().decode("utf-8-sig"))
                  if isinstance(i, hcl.Block) and i.type == "variable"}
    name, number = wanted, 2
    while name in taken:
        name, number = f"{wanted}_{number}", number + 1
    return name


def _dummy():
    return f"Rescan-{random.token_hex(8)}-aA1"


def _move_secrets(source, plan, address, new_variables):
    """Replace literals with sensitive variables, or drop a variable's default."""
    if re.match(r"(.*\.)?var\.[^.]+$", address):
        module, path, text, block = source.find(plan, address)
        if module.path:
            raise NoFix("the variable belongs to a module, so the caller has to pass a value")
        text = hcl.remove_item(text, block.attr("default"))
        block = next(b for b in hcl.parse(text) if isinstance(b, hcl.Block) and b.labels == block.labels
                     and b.type == "variable")
        _write(path, hcl.set_attr(text, block, "sensitive", "true"))
        new_variables[block.labels[0]] = _dummy()
        return
    if address.startswith("module.") and address not in plan.modules:
        raise NoFix("it is inside a module, so the caller has to pass a value")
    local = re.match(r"local\.([^.]+)$", address)
    if local:
        for path in sorted(source.root.glob("*.tf")):
            text = path.read_bytes().decode("utf-8-sig")
            blocks = [b for b in hcl.parse(text) if isinstance(b, hcl.Block) and b.type == "locals"]
            hits = [a for a, v in source_literals(text, blocks) if a.name == local[1] and is_secret(a.name, v)]
            if hits:
                break
        else:
            raise NoFix("the local value was not found in the source")
        prefix, kind = "", ""
    else:
        module, path, text, block = source.find(plan, address)
        if module.path:
            raise NoFix("it is inside a module, so the caller has to pass a value")
        kind = block.labels[0] if block.type == "resource" else ""
        hits = [a for a, v in source_literals(text, block.items) if is_secret(a.name, v, kind)]
        prefix = block.labels[-1] + "_"
        if not hits:
            raise NoFix("the value is not a plain string in the source")
    added = ""
    for attr in sorted(hits, key=lambda a: -a.value_start):
        name = _new_variable(source, plan, re.sub(r"\W", "_", prefix + attr.name).lower())
        while name in new_variables:
            name += "_2"
        text = text[:attr.value_start] + f"var.{name}" + text[attr.value_end:]
        added += f'\nvariable "{name}" {{\n  type      = string\n  sensitive = true\n}}\n'
        new_variables[name] = _dummy()
    _write(path, text.rstrip("\n") + "\n" + added)


def apply(source, plan, finding, new_variables, removed):
    """Apply every edit of one finding, or none of them."""
    if not finding.edits:
        raise NoFix("there is no automatic fix")
    before = {p: p.read_bytes() for p in source.root.rglob("*.tf")}
    known = dict(new_variables)
    try:
        for kind, config, *rest in finding.edits:
            if kind == "secret":
                _move_secrets(source, plan, config, new_variables)
                continue
            if kind == "remove" and config in removed:
                continue
            _, path, text, block = source.find(plan, config)
            if kind == "remove":
                _write(path, hcl.remove_item(text, block))
                removed.add(config)
                continue
            block = _step_into(text, block, rest[0])
            if kind == "set":
                _write(path, hcl.set_attr(text, block, rest[1], rest[2]))
            elif kind == "unset" and block.attr(rest[1]):
                _write(path, hcl.remove_item(text, block.attr(rest[1])))
    except (NoFix, ValueError) as error:
        for path, content in before.items():
            path.write_bytes(content)
        new_variables.clear()
        new_variables.update(known)
        raise NoFix(str(error)) from error


def diff(original, fixed):
    """Unified diff of every changed .tf file. Removed secrets are blanked out."""
    lines = []
    for path in sorted(Path(fixed).rglob("*.tf")):
        name = path.relative_to(fixed).as_posix()
        old = (Path(original) / name).read_bytes().decode("utf-8-sig")
        new = path.read_bytes().decode("utf-8-sig")
        lines += difflib.unified_diff(redact(old), redact(new), f"a/{name}", f"b/{name}", lineterm="")
    return "\n".join(lines)


def redact(text):
    """Source lines with every secret literal replaced."""
    spans = []
    for item in hcl.parse(text):
        if isinstance(item, hcl.Block):
            kind = item.labels[0] if item.type == "resource" and item.labels else ""
            for attr, value in source_literals(text, item.items):
                key = item.labels[0] if item.type == "variable" and attr.name == "default" else attr.name
                if is_secret(key, value, kind):
                    spans.append((attr.value_start, attr.value_end))
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + '"(hidden)"' + text[end:]
    return text.splitlines()
