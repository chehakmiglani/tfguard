"""Build the demo page: python scripts/build_site.py OUT_FOLDER

The page runs the real tfguard package in the browser, so nothing here is a copy of its logic.
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(folder, pattern):
    return {p.relative_to(folder).as_posix(): p.read_text("utf-8") for p in sorted(folder.rglob(pattern))}


def bundle():
    fixes = json.loads((ROOT / "results/fixes.json").read_text("utf-8"))
    examples = {}
    for plan in sorted((ROOT / "tests/plans").glob("*.json")):
        name = plan.stem.replace("-", "/", 1)
        examples[name] = {"plan": plan.read_text("utf-8"), "source": read(ROOT / "examples" / name, "*.tf"),
                          "fixes": fixes.get(name)}
    return {"package": read(ROOT / "tfguard", "*.py"), "examples": examples}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(bundle()), "utf-8")
    shutil.copy(ROOT / "site/index.html", out)
    (out / ".nojekyll").touch()
