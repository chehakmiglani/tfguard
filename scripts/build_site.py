"""Build the demo page: python scripts/build_site.py OUT_FOLDER

The page runs the real tfguard package in the browser, so nothing here is a copy of its logic.
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from changes import source  # noqa: E402
from tfguard import cli, fixes as fixing, report, risk  # noqa: E402


def read(folder, pattern):
    return {p.relative_to(folder).as_posix(): p.read_text("utf-8") for p in sorted(folder.rglob(pattern))}


def changes():
    """The change at the top of the page, for every mix of mistakes, with the answer the checks give."""
    saved, result = json.loads((ROOT / "site/changes.json").read_text("utf-8")), {}
    for mask, change in saved.items():
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "src"
            folder.mkdir()
            files = {"main.tf": source(int(mask))}
            (folder / "main.tf").write_text(files["main.tf"], "utf-8")
            plan, findings, ranked, notes = cli.scan(change["plan"], fixing.Source(folder))
            copy, variables, removed = fixing.copy_source(folder, Path(temp) / "fixed"), {}, set()
            for finding in findings:
                fixing.apply(copy, plan, finding, variables, removed)
            blocked = max((i.score for i in ranked), default=0) >= risk.THRESHOLD
            out = {**report.as_json(ranked, notes, blocked, risk.THRESHOLD), "diff": fixing.diff(folder, Path(temp) / "fixed")}
        result[mask] = {"plan": json.dumps(change["plan"], separators=(",", ":")), "source": files, "fix": change["fix"], "out": out}
    return result


def outside():
    """Every Microsoft quickstart folder with its risk (None if it could not be scanned) and the checks that found something."""
    results = json.loads((ROOT / "results/outside.json").read_text("utf-8"))["results"]
    return [[r["folder"].split("/")[-1], r.get("highest_score"), sorted({f["check"] for f in r.get("findings", [])})]
            for r in results]


def bundle():
    fixes = json.loads((ROOT / "results/fixes.json").read_text("utf-8"))
    examples = {}
    for plan in sorted((ROOT / "tests/plans").glob("*.json")):
        name = plan.stem.replace("-", "/", 1)
        examples[name] = {"plan": plan.read_text("utf-8"), "source": read(ROOT / "examples" / name, "*.tf"),
                          "fixes": fixes.get(name)}
    return {"package": read(ROOT / "tfguard", "*.py"), "examples": examples, "changes": changes(),
            "outside": outside()}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps(bundle()), "utf-8")
    shutil.copy(ROOT / "site/index.html", out)
    (out / ".nojekyll").touch()
