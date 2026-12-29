"""The change at the top of the demo page: every mix of mistakes gets the right answer and a fix that works."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_site  # noqa: E402

SAVED = json.loads((ROOT / "site/changes.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def changes():
    return build_site.changes()


def test_only_the_change_without_mistakes_is_approved(changes):
    assert len(changes) == 16
    assert {mask for mask, c in changes.items() if c["out"]["result"] == "pass"} == {"0"}


def test_connected_mistakes_score_higher(changes):
    score = {int(mask): c["out"]["highest_score"] for mask, c in changes.items()}
    assert (score[1], score[3], score[7]) == (80, 92, 97)
    assert score[6] == 60   # a password and a role, with no way in


def test_every_fix_passed_the_second_scan(changes):
    for mask, c in SAVED.items():
        found = [i for i in changes[mask]["out"]["items"] if i["kind"] == "finding"]
        assert len(found) == bin(int(mask)).count("1")
        if c["fix"]:
            assert c["fix"] == {"tried": len(found), "passed": len(found), "introduced": [], "score_after": 0}


def test_the_mail_never_shows_the_password(changes):
    assert all("Passw0rd" not in json.dumps(c["out"]) for c in changes.values())


def test_the_page_quotes_the_microsoft_results_correctly():
    scores = [score for _, score, _ in build_site.outside()]
    scanned = [s for s in scores if s is not None]
    assert (len(scores), len(scanned), sum(s >= 60 for s in scanned)) == (154, 129, 18)
