import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SAVED = {p.stem.replace("-", "/", 1): p for p in sorted((ROOT / "tests/plans").glob("*.json"))}


def load(name):
    return json.loads(SAVED[name].read_text("utf-8"))


def ref(*names):
    return {"references": list(names)}


def make_plan(*resources, variables=None):
    """resources: (address, values, expressions[, unknown])"""
    changes, blocks = [], []
    for address, values, expressions, *unknown in resources:
        type_, name = address.split(".")
        changes.append({"address": address, "mode": "managed", "type": type_, "name": name,
                        "change": {"actions": ["create"], "after": values, "after_unknown": (unknown or [{}])[0]}})
        blocks.append({"address": address, "mode": "managed", "type": type_, "name": name, "expressions": expressions})
    return {"format_version": "1.2", "resource_changes": changes,
            "configuration": {"root_module": {"resources": blocks, "variables": variables or {}}}}


def rule(name="r", priority=100, access="Allow", source="*", ports="22", protocol="Tcp", direction="Inbound", **extra):
    return {"name": name, "priority": priority, "access": access, "direction": direction, "protocol": protocol,
            "source_port_range": "*", "destination_port_range": ports, "source_address_prefix": source,
            "destination_address_prefix": "*", **extra}


@pytest.fixture
def folder(tmp_path):
    def write(text, name="main.tf"):
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / name).write_bytes(text.encode())
        return tmp_path / "src"
    return write
