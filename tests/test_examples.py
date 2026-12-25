import json

import pytest
from conftest import ROOT, SAVED, load

from tfguard import cli, explain, fixes, report

EXPECTED = json.loads((ROOT / "examples/expected.json").read_text("utf-8"))


def scan(name):
    return cli.scan(load(name), fixes.Source(ROOT / "examples" / name))


def test_there_are_ten_of_each():
    assert sum(n.startswith("safe/") for n in SAVED) == sum(n.startswith("unsafe/") for n in SAVED) == 10


@pytest.mark.parametrize("name", SAVED)
def test_findings_match_the_labels_exactly(name):
    _, findings, ranked, _ = scan(name)
    assert sorted([f.check, f.address] for f in findings) == sorted(EXPECTED.get(name, []))
    assert (max((i.score for i in ranked), default=0) >= 60) == name.startswith("unsafe/")


@pytest.mark.parametrize("name", [n for n in SAVED if n.startswith("unsafe/")])
def test_no_secret_value_leaves_the_tool(name, tmp_path):
    plan, findings, ranked, notes = scan(name)
    copy, variables, removed = fixes.copy_source(ROOT / "examples" / name, tmp_path / "out"), {}, set()
    for f in findings:
        fixes.apply(copy, plan, f, variables, removed)
    data = report.as_json(ranked, notes, True, 60)
    everything = (json.dumps(data) + report.render(data) + report.render(data, True)
                  + json.dumps(explain.payload(ranked)) + fixes.diff(ROOT / "examples" / name, tmp_path / "out"))
    for value in ("Example-Passw0rd", "example-token", "example-secret"):
        assert value not in everything
        assert value not in "".join(p.read_text("utf-8") for p in (tmp_path / "out").rglob("*.tf"))


def test_public_database_with_owner_ranks_above_either_part():
    _, findings, ranked, _ = scan("unsafe/09_public_db_with_owner")
    assert ranked[0].id.startswith("path:") and ranked[0].score > max(f.score for f in findings)
