"""Test tfguard on Terraform its author did not write: Microsoft's Azure quickstarts and TerraGoat.

    python scripts/outside.py run OUT.json SHARD SHARDS   # needs git and Terraform; run by outside.yml
    python scripts/outside.py merge OUT.json PART...      # join the parts

Plans offline, so a folder that must read existing Azure resources is recorded as not planned.
"""
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tfguard import cli, fixes, report, risk, terraform  # noqa: E402

SOURCES = {
    "Azure/terraform": ("0206a4628082679b55132736c7ffd83a4aa097b5", "quickstart"),
    "bridgecrewio/terragoat": ("master", "terraform/azure"),
}
LIMIT = 240   # seconds per folder


def one(folder):
    """Plan, scan, and when something is found also fix a copy and scan that."""
    with terraform.session(offline=True) as run_plan:
        data = run_plan(folder)
        plan, findings, ranked, notes = cli.scan(data, fixes.Source(folder))
        result = {"resources": len(plan.resources), "types": dict(Counter(r.type for r in plan.resources)),
                  **report.as_json(ranked, notes, False, risk.THRESHOLD)}
        result.pop("result")
        if findings:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                try:
                    result["fixes"] = cli.fix_and_rescan(folder, Path(temp) / "fixed", run_plan, data)[2]
                except (terraform.TerraformError, ValueError, KeyError) as error:
                    result["fix_error"] = str(error)[-600:]
    return result


def attempt(item):
    repo, name, folder = item
    started = time.time()
    try:
        done = subprocess.run([sys.executable, __file__, "one", str(folder)], capture_output=True, text=True,
                              encoding="utf-8", timeout=LIMIT)
        result = json.loads(done.stdout) if done.returncode == 0 else {"error": done.stderr.strip()[-900:]}
    except subprocess.TimeoutExpired:
        result = {"error": f"no answer in {LIMIT} seconds"}
    result = {"repo": repo, "folder": name, "seconds": round(time.time() - started, 1), **result}
    print(name, result.get("highest_score", result.get("error", "")[:160]), flush=True)
    return result


def run(out, shard, shards):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        todo, commits = [], {}
        for repo, (ref, start) in SOURCES.items():
            clone = Path(temp) / repo.replace("/", "-")
            git = ["git", "-C", str(clone)]
            subprocess.run(["git", "init", "-q", str(clone)], check=True)
            subprocess.run([*git, "fetch", "-q", "--depth=1", f"https://github.com/{repo}", ref], check=True)
            subprocess.run([*git, "checkout", "-q", "FETCH_HEAD"], check=True)
            commits[repo] = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            for folder in sorted({p.parent for p in (clone / start).rglob("*.tf")}):
                # Folders of a module are planned through the configuration that calls them.
                if "modules" not in folder.relative_to(clone).parts and folder.name != "template":
                    todo.append((repo, folder.relative_to(clone).as_posix(), folder))
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(attempt, todo[shard::shards]))
    Path(out).write_text(json.dumps({"commits": commits, "results": results}, indent=1) + "\n", "utf-8")


def merge(out, parts):
    parts = [json.loads(Path(p).read_text("utf-8")) for p in parts]
    results = sorted((r for p in parts for r in p["results"]), key=lambda r: (r["repo"], r["folder"]))
    Path(out).write_text(json.dumps({"commits": parts[0]["commits"], "results": results}, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "one":
        try:
            print(json.dumps(one(args[0])))
        except terraform.TerraformError as error:
            sys.exit(str(error))
    elif mode == "run":
        run(args[0], int(args[1]), int(args[2]))
    else:
        merge(args[0], args[1:])
