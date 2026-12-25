"""tfguard: check a Terraform plan for five Azure mistakes, rank them and try fixes.

Exit codes: 0 pass, 1 blocked, 2 could not run.
"""
import argparse
import json
import sys
from pathlib import Path

from . import checks, explain, fixes, report, risk, terraform
from .plan import Plan


def scan(data, source=None):
    plan = Plan(data)
    findings, notes = checks.run(plan, source)
    return plan, findings, risk.rank(plan, findings), notes


def fix_and_rescan(folder, target, run_plan, data=None, variables=None, var_files=()):
    """Copy, fix, plan and scan again. Returns the first scan and what each fix did."""
    variables = dict(variables or {})
    data = data or run_plan(folder, variables, var_files)
    plan, findings, ranked, notes = scan(data, fixes.Source(folder))
    copy = fixes.copy_source(folder, target)
    reasons, removed = {}, set()
    for finding in findings:
        try:
            fixes.apply(copy, plan, finding, variables, removed)
        except fixes.NoFix as error:
            reasons[finding.id] = str(error)
    after, left, ranked_after, _ = scan(run_plan(target, variables, var_files), copy)
    left_ids, before_ids = {f.id for f in left}, {f.id for f in findings}
    results = [{"id": f.id, "result": "still there" if f.id in left_ids else "fixed",
                "reason": reasons.get(f.id, "")} for f in findings]
    gone = {r.address for r in plan.resources} - {r.address for r in after.resources}
    return ranked, notes, {
        "tried": len(findings), "passed": sum(r["result"] == "fixed" for r in results), "results": results,
        "introduced": sorted(left_ids - before_ids), "resources_removed": sorted(gone),
        "score_after": max((i.score for i in ranked_after), default=0),
    }


def _parser():
    p = argparse.ArgumentParser(prog="tfguard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fail-on", type=int, default=risk.THRESHOLD, metavar="SCORE",
                        help="block at this score or above (default %(default)s)")
    common.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    common.add_argument("--explain", action="store_true", help="add explanations from Claude; never affects the result")
    common.add_argument("--offline", action="store_true", help="plan without an Azure login")
    common.add_argument("--var-file", action="append", default=[])
    s = sub.add_parser("scan", parents=[common], help="scan a plan or a folder")
    s.add_argument("--plan", help="output of `terraform show -json`")
    s.add_argument("--dir", help="Terraform folder. With --plan it is only read, to find passwords in locals and maps")
    f = sub.add_parser("fix", parents=[common], help="fix a copy of a folder and scan it again")
    f.add_argument("--dir", required=True)
    f.add_argument("--out", required=True, help="new folder for the fixed copy")
    return p


def main(argv=None):
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    result = None
    try:
        if args.command == "scan":
            if not (args.plan or args.dir):
                raise ValueError("give --plan, --dir or both")
            if args.plan:
                # PowerShell 5 writes UTF-16 when output is redirected.
                raw = Path(args.plan).read_bytes()
                data = json.loads(raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"))
            else:
                with terraform.session(args.offline) as run_plan:
                    data = run_plan(args.dir, None, args.var_file)
            _, _, ranked, notes = scan(data, fixes.Source(args.dir) if args.dir else None)
        else:
            with terraform.session(args.offline) as run_plan:
                ranked, notes, result = fix_and_rescan(args.dir, args.out, run_plan, var_files=args.var_file)
        texts = {}
        if args.explain:
            texts, problem = explain.explain(ranked)
            if problem:
                print(f"No explanations: {problem}", file=sys.stderr)
    except (OSError, ValueError, KeyError, terraform.TerraformError) as error:
        print(f"tfguard could not finish: {error}", file=sys.stderr)
        return 2
    # `fix` reports the original's findings but is judged on the fixed copy.
    score = result["score_after"] if result else max((i.score for i in ranked), default=0)
    blocked = score >= args.fail_on
    out = report.as_json(ranked, notes, blocked, args.fail_on, texts, result)
    print(json.dumps(out, indent=2, ensure_ascii=False) if args.format == "json"
          else report.render(out, args.format == "markdown"))
    if result and args.format == "text":
        print(fixes.diff(args.dir, args.out))
    return int(blocked)
