"""Build the demo page: python scripts/build_site.py OUT_FOLDER

The page runs the real tfguard package in the browser, so nothing here is a copy of its logic.
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tfguard import cli, fixes as fixing, risk  # noqa: E402


def read(folder, pattern):
    return {p.relative_to(folder).as_posix(): p.read_text("utf-8") for p in sorted(folder.rglob(pattern))}


def chain():
    """The top score of the VM example for every mix of fixed parts, from the real scorer."""
    name = "unsafe/10_vm_takeover_chain"
    data = json.loads((ROOT / f"tests/plans/{name.replace('/', '-')}.json").read_text("utf-8"))
    plan, findings, _, _ = cli.scan(data, fixing.Source(ROOT / "examples" / name))
    parts, result = ["ssh_open", "secret_in_code", "broad_permissions"], {}
    for mask in range(8):
        left = [f for f in findings if f.check in parts and mask >> parts.index(f.check) & 1]
        result[mask] = max((i.score for i in risk.rank(plan, left)), default=0)
    return result


def bundle():
    fixes = json.loads((ROOT / "results/fixes.json").read_text("utf-8"))
    examples = {}
    for plan in sorted((ROOT / "tests/plans").glob("*.json")):
        name = plan.stem.replace("-", "/", 1)
        examples[name] = {"plan": plan.read_text("utf-8"), "source": read(ROOT / "examples" / name, "*.tf"),
                          "fixes": fixes.get(name)}
    return {"package": read(ROOT / "tfguard", "*.py"), "examples": examples, "chain": chain()}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(bundle()), "utf-8")
    shutil.copy(ROOT / "site/index.html", out)
    (out / ".nojekyll").touch()
