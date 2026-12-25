"""Plan every example, and optionally try the fixes, a few at a time.

    python scripts/examples.py plans   # refresh tests/plans/*.json
    python scripts/examples.py fixes   # fix, re-plan and re-scan; writes results/fixes.json
"""
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tfguard import cli, terraform  # noqa: E402

EXAMPLES = ROOT / "examples"
PLANS = ROOT / "tests" / "plans"
WORKERS = 4   # each provider process uses a few hundred MB


def names():
    return sorted(p.relative_to(EXAMPLES).as_posix() for p in EXAMPLES.glob("*/*/") if (p / "main.tf").exists())


def slim(plan):
    """Drop what tfguard and Checkov do not read, and anything that changes on each run."""
    return {k: plan[k] for k in ("format_version", "terraform_version", "planned_values", "resource_changes",
                                 "configuration") if k in plan}


def main(mode):
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="tfg-", ignore_cleanup_errors=True) as temp:
        # Initialise once, in an example that uses the local module; the rest share the result.
        seed, data = Path(temp) / "seed", Path(temp) / "data"
        shutil.copytree(EXAMPLES / "safe/10_full_stack", seed)
        (seed / "tfguard_override.tf").write_text(terraform.OVERRIDE)
        env = {**terraform.os.environ, "TF_DATA_DIR": str(data)}
        terraform._run(["init", "-input=false", "-no-color"], seed, env)

        def work(name):
            folder = Path(temp) / "src" / name
            shutil.copytree(EXAMPLES / name, folder)
            shutil.copy(seed / ".terraform.lock.hcl", folder)
            with terraform.session(offline=True, data_dir=data) as run_plan:
                if mode == "plans":
                    return name, slim(run_plan(folder))
                saved = json.loads((PLANS / f"{name.replace('/', '-')}.json").read_text("utf-8"))
                return name, cli.fix_and_rescan(folder, Path(temp) / "out" / name, run_plan, saved)[2]

        todo = names() if mode == "plans" else [n for n in names() if n.startswith("unsafe")]
        with ThreadPoolExecutor(WORKERS) as pool:
            results = dict(pool.map(work, todo))
    if mode == "plans":
        PLANS.mkdir(exist_ok=True)
        for name, plan in results.items():
            (PLANS / f"{name.replace('/', '-')}.json").write_text(json.dumps(plan, indent=1) + "\n", "utf-8")
    else:
        (ROOT / "results").mkdir(exist_ok=True)
        (ROOT / "results/fixes.json").write_text(json.dumps(results, indent=2) + "\n", "utf-8")
        for name, r in results.items():
            print(f"{name}: {r['passed']}/{r['tried']} fixed, risk after {r['score_after']}, "
                  f"new {r['introduced']}, removed {r['resources_removed']}")
            for x in r["results"]:
                if x["result"] != "fixed":
                    print("   ", x)
    print(f"{mode}: {len(results)} examples in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main(sys.argv[1])
