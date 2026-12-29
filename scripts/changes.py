"""Plan every mix of the four mistakes on the demo page, fix each one, and scan it again.

    python scripts/changes.py    # needs Terraform; writes site/changes.json
"""
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import examples
from tfguard import cli, terraform

BASE = examples.ROOT / "site/change"
OUT = examples.ROOT / "site/changes.json"

# Each mistake: the safe text and what replaces it. The bit is its place in this list.
MISTAKES = [
    [('source_address_prefix      = "VirtualNetwork"', 'source_address_prefix      = "*"')],
    [("admin_password                  = var.vm_password", 'admin_password                  = "Example-Passw0rd-7"')],
    [("scope                = azurerm_resource_group.main.id",
      'scope                = "/subscriptions/00000000-0000-0000-0000-000000000000"'),
     ('role_definition_name = "Reader"', 'role_definition_name = "Contributor"')],
    [("public_network_access_enabled = false\n}\n", '''public_network_access_enabled = true
}

resource "azurerm_mssql_firewall_rule" "all" {
  name             = "allow-all"
  server_id        = azurerm_mssql_server.orders.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "255.255.255.255"
}
''')],
]


def source(mask):
    text = (BASE / "main.tf").read_text("utf-8")
    for bit, swaps in enumerate(MISTAKES):
        for safe, unsafe in swaps if mask >> bit & 1 else ():
            assert text.count(safe) == 1, safe
            text = text.replace(safe, unsafe)
    return text


def main():
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="tfg-", ignore_cleanup_errors=True) as temp:
        seed, data = Path(temp) / "seed", Path(temp) / "data"
        shutil.copytree(BASE, seed)
        (seed / "tfguard_override.tf").write_text(terraform.OVERRIDE)
        terraform._run(["init", "-input=false", "-no-color"], seed, {**terraform.os.environ, "TF_DATA_DIR": str(data)})

        def work(mask):
            folder = Path(temp) / f"src{mask}"
            shutil.copytree(BASE, folder)
            (folder / "main.tf").write_text(source(mask), "utf-8")
            shutil.copy(seed / ".terraform.lock.hcl", folder)
            with terraform.session(offline=True, data_dir=data) as run_plan:
                plan = examples.slim(run_plan(folder))
                fix = cli.fix_and_rescan(folder, Path(temp) / f"out{mask}", run_plan, plan)[2] if mask else None
            return mask, {"plan": plan, "fix": fix and {k: fix[k] for k in ("tried", "passed", "introduced", "score_after")}}

        with ThreadPoolExecutor(examples.WORKERS) as pool:
            results = dict(pool.map(work, range(1 << len(MISTAKES))))
    OUT.write_text(json.dumps(results, separators=(",", ":")) + "\n", "utf-8")
    print(f"{len(results)} changes in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
