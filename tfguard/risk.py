"""Rank findings, scoring linked ones together.

Each finding has its own score from checks.py. An open door (SSH or a database)
is then joined with the leaked passwords and broad roles that belong to it:

    combined = 1 - (1 - a)(1 - b)...

so the combination always scores above each part, and never above 100. Findings
are joined only when the plan shows they are connected. The numbers are
judgement, not measured probabilities: use them for ordering.
"""
from dataclasses import dataclass

LEVELS = ((85, "critical"), (60, "high"), (35, "medium"), (0, "low"))
THRESHOLD = 60


def level(score):
    return next(name for limit, name in LEVELS if score >= limit)


@dataclass
class Path:
    """An attack that uses several findings together."""
    findings: list
    score: int
    summary: str

    @property
    def id(self):
        return "path:" + self.findings[0].id


def combine(scores):
    safe = 1.0
    for s in scores:
        safe *= 1 - s / 100
    return round(100 * (1 - safe))


def _role_reaches(plan, role, finding):
    if finding.check == "ssh_open":
        # Logging in gives an attacker the machine's identity, so the role must belong
        # to the machine or to an identity attached to it.
        machines = {c for c in finding.links if "virtual_machine." in c}
        identities = machines.union(*(plan.refs(m, "identity") for m in machines))
        return bool(role.links & identities)
    if role.scope == "all":
        return True
    for config in finding.links:
        if role.scope and role.scope in plan.refs(config, "resource_group_name"):
            return True
        names = {r.values.get("resource_group_name") for r in plan.resources if r.config == config}
        if role.scope.startswith("/") and role.scope.rstrip("/").rsplit("/", 1)[-1] in names:
            return True
    return False


def paths(plan, findings):
    result = []
    for door in findings:
        if door.check not in ("ssh_open", "database_public"):
            continue
        targets = door.links - {door.address}
        leaks = [f for f in findings if f.check == "secret_in_code" and f.links & targets]
        roles = [f for f in findings if f.check == "broad_permissions" and _role_reaches(plan, f, door)]
        if not leaks and not roles:
            continue
        place = "port 22" if door.check == "ssh_open" else "the database"
        story = f"The internet can reach {place}"
        if leaks:
            story += ", its password is in the code"
        if roles and door.check == "ssh_open":
            story += ", and the machine's identity has far-reaching rights. One login could lead to everything it manages"
        elif roles:
            story += ", and an identity with far-reaching rights covers it too. There are two separate ways to take it over"
        parts = [door, *leaks, *roles]
        result.append(Path(parts, combine(p.score for p in parts), story + "."))
    return result


def rank(plan, findings):
    """Everything worth reading, worst first. Paths come before their own parts."""
    items = [*paths(plan, findings), *findings]
    return sorted(items, key=lambda i: (-i.score, i.id))
