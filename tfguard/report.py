import re

from .checks import CHECKS
from .risk import Path, level


def _title(item):
    if isinstance(item, Path):
        return "Attack path: " + " + ".join(dict.fromkeys(CHECKS[f.check] for f in item.findings))
    return CHECKS[item.check]


def as_json(items, notes, blocked, threshold, explanations=None, fixes=None):
    return {
        "result": "block" if blocked else "pass", "threshold": threshold,
        "highest_score": max((i.score for i in items), default=0),
        "items": [{
            "id": i.id, "kind": "path" if isinstance(i, Path) else "finding", "score": i.score,
            "level": level(i.score), "title": _title(i), "summary": i.summary,
            "resources": [f.address for f in i.findings] if isinstance(i, Path) else [i.address],
            **({} if isinstance(i, Path) else {"check": i.check, "advice": i.advice}),
            **({"explanation": explanations[i.id]} if explanations and i.id in explanations else {}),
        } for i in items],
        "not_checked": notes, **({"fixes": fixes} if fixes is not None else {}),
    }


def _md(text):
    """Names come from the pull request: keep them from becoming markup or @mentions."""
    return re.sub(r"([\\`*_\[\]<>|#@])", r"\\\1", " ".join(str(text).split()))


def _code(text):
    return "`" + " ".join(str(text).split()).replace("`", "'") + "`"


def render(data, markdown=False):
    esc, code = (_md, _code) if markdown else (str, str)
    head = "BLOCKED" if data["result"] == "block" else "PASSED"
    risk = (f"risk before the fixes {data['highest_score']}, after {data['fixes']['score_after']}"
            if "fixes" in data else f"highest risk {data['highest_score']}")
    lines = [f"{'## ' if markdown else ''}tfguard: {head} ({risk}, limit {data['threshold']})", ""]
    if not data["items"]:
        lines += ["No problems found by the five checks.", ""]
    for i in data["items"]:
        mark = f"**{i['score']} {i['level']}** · " if markdown else f"[{i['score']:>3} {i['level']}] "
        lines.append(f"{'- ' if markdown else ''}{mark}{i['title']}: {', '.join(map(code, i['resources']))}")
        pad = "  " if markdown else "      "
        lines.append(pad + esc(i["summary"]) + ("  " if markdown else ""))
        if "advice" in i:
            lines.append(f"{pad}Fix: {esc(i['advice'])}" + ("  " if markdown else ""))
        if "explanation" in i:
            lines.append(f"{pad}Explained by Claude: {esc(i['explanation'])}")
        lines.append("")
    if data["not_checked"]:
        lines += ["Not checked:"] + [f"- {esc(n)}" for n in data["not_checked"]] + [""]
    if "fixes" in data:
        f = data["fixes"]
        lines += [f"Fixes tried on a copy: {f['passed']} of {f['tried']} findings gone after the second scan."]
        lines += [f"- {code(r['id'])}: {r['result']}{' (' + esc(r['reason']) + ')' if r['reason'] else ''}"
                  for r in f["results"]]
        lines += [f"- New finding caused by a fix: {code(n)}" for n in f["introduced"]]
        lines += [f"- Resource no longer in the plan: {code(n)}" for n in f["resources_removed"]]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
