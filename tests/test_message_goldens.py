"""What lands in the owner's chat is a screen, and is held to the rules of one (2027-01-01). One whole example of every
kind of message, made by the code that makes the real one (tests/messagecases.py) and sent through the real gate, is
pinned here as he sees it: its words with what is bold marked **so**, and its buttons.

The suite fails when a kind breaks a rule, when what it looks like changes, and when a kind is added with no example. To
look at a change, set WRITE_GOLDENS=1 and read the difference; pictures are made from the same examples."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import cardspec, ownergate as gate
from tests import cardcases, messagecases
from tests.test_permission_prompt import Sent

FILE = Path(__file__).parent / "fixtures" / "message_goldens.json"
GOLDENS = json.loads(FILE.read_text()) if FILE.exists() else {}
# The kinds whose whole cards are pinned elsewhere (a card about a suggested task or an email has its own sections).
CARD_EXAMPLES = {
    "email offer": "test_cards_golden", "email ready": "test_cards_golden", "email result": "test_cards_golden",
    "email draft": "test_card_spec", "email own": "test_card_spec", "email own result": "test_card_spec",
    "email settled": "test_card_spec", "suggestion": "test_card_spec", "offers": "test_suggested_task_format",
    "ready": "test_suggested_task_format", "fix": "test_card_spec", "school": "test_card_spec", "card": "test_card_spec",
    "held": "test_approval_card_format",
}


def marked(text: str) -> str:
    return telegram.visible(text.replace(telegram.BOLD[0], "**").replace(telegram.BOLD[1], "**"))


def example(tmp_path, monkeypatch, kind):
    got = messagecases.sent(Sent(tmp_path, monkeypatch), kind)
    shown = {"text": marked(got["text"]), "buttons": got["buttons"]}
    return got, {**shown, "more": marked(got["more"])} if got["more"] else shown


def test_every_kind_has_its_example():
    assert set(messagecases.CASES) == set(gate.KINDS), "a kind of message with no example, or an example of none"
    assert set(GOLDENS) == set(gate.KINDS)
    others = set(cardspec.SPECS) - set(gate.KINDS) - {cardspec.ANSWER}
    assert others == set(CARD_EXAMPLES), "a kind of card with no example"
    for kind, name in CARD_EXAMPLES.items():
        said = (Path(__file__).parent / f"{name}.py").read_text()
        assert f'"{kind}"' in said or f"'{kind}'" in said, (kind, name)


@pytest.mark.parametrize("kind", list(gate.KINDS))
def test_it_looks_as_it_did_and_keeps_every_rule(kind, tmp_path, monkeypatch):
    got, shown = example(tmp_path, monkeypatch, kind)
    if os.environ.get("WRITE_GOLDENS"):
        kept = json.loads(FILE.read_text()) if FILE.exists() else {}
        kept[kind] = shown
        FILE.write_text(json.dumps({k: kept[k] for k in gate.KINDS if k in kept}, indent=1, ensure_ascii=False) + "\n")
        return
    assert shown == GOLDENS[kind]
    rows = [[{"text": b} for b in r] for r in got["buttons"]]
    assert cardspec.validate(kind, got["text"], rows) == []
    assert got["meta"]["_card_kind"] == kind


@pytest.mark.parametrize("kind", list(cardcases.KINDS))
def test_every_approval_card_keeps_them_too(kind, tmp_path, monkeypatch):
    got = cardcases.KINDS[kind](tmp_path, monkeypatch)
    assert gate.card_problems(got["raw"]) == [] and got["buttons"]
