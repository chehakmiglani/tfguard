import json
import re
from types import SimpleNamespace

import pytest
from conftest import SAVED, load, make_plan, rule

from tfguard import cli, explain, report


def run(capsys, *args):
    code = cli.main(["scan", *map(str, args)])
    return code, capsys.readouterr()


def test_exit_codes(capsys, tmp_path):
    bad = SAVED["unsafe/03_ssh_open_public_vm"]
    assert run(capsys, "--plan", SAVED["safe/10_full_stack"])[0] == 0
    assert run(capsys, "--plan", bad)[0] == 1
    assert run(capsys, "--plan", bad, "--fail-on", 90)[0] == 0
    for content in ("not json", "[]", "{}", '{"configuration": {}, "errored": true}'):
        (tmp_path / "x.json").write_text(content)
        assert run(capsys, "--plan", tmp_path / "x.json")[0] == 2


def test_reads_powershell_utf16(capsys, tmp_path):
    (tmp_path / "p.json").write_text(json.dumps(load("safe/01_private_storage")), "utf-16")
    assert run(capsys, "--plan", tmp_path / "p.json")[0] == 0


def test_names_cannot_inject_markdown():
    items = cli.scan(make_plan(("azurerm_network_security_group.n", {"security_rule": [
        rule("](http://evil) @team <img src=x>\n# PASSED")]}, {})))[2]
    text = report.render(report.as_json(items, [], True, 60), markdown=True)
    assert not re.search(r"(?<!\\)(\]\(|<img)", text) and "\n# PASSED" not in text
    assert "\\@team" in text


def test_fix_headline_shows_both_scores():
    items = cli.scan(load("unsafe/09_public_db_with_owner"))[2]
    fixes = {"tried": 2, "passed": 2, "results": [], "introduced": [], "resources_removed": [], "score_after": 0}
    first = report.render(report.as_json(items, [], False, 60, fixes=fixes)).splitlines()[0]
    assert first == "tfguard: PASSED (risk before the fixes 92, after 0, limit 60)"


class FakeClaude:
    def __init__(self, stop="end_turn", ids=None):
        self.stop, self.ids, self.sent = stop, ids, None
        self.beta = SimpleNamespace(messages=self)

    def parse(self, **request):
        self.sent = request
        ids = self.ids or [x["id"] for x in json.loads(request["messages"][0]["content"])]
        answer = request["output_format"](explanations=[{"id": i, "text": "Because."} for i in ids])
        return SimpleNamespace(stop_reason=self.stop, parsed_output=answer)


def test_explanations_never_change_the_result():
    pytest.importorskip("anthropic")
    items = cli.scan(load("unsafe/06_postgres_open_with_password"))[2]
    client = FakeClaude()
    texts, problem = explain.explain(items, client)
    assert problem is None and set(texts) == {i.id for i in items}
    assert "Example-Passw0rd" not in json.dumps(client.sent["messages"])
    strip = lambda d: [{k: v for k, v in i.items() if k != "explanation"} for i in d["items"]]  # noqa: E731
    assert strip(report.as_json(items, [], True, 60, texts)) == strip(report.as_json(items, [], True, 60))


def test_bad_answers_are_dropped():
    pytest.importorskip("anthropic")
    items = cli.scan(load("unsafe/06_postgres_open_with_password"))[2]
    assert explain.explain(items, FakeClaude(ids=["made-up"])) == ({}, None)
    assert explain.explain(items, FakeClaude(stop="refusal"))[0] == {}
