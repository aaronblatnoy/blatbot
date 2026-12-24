"""A sentence that quotes someone's words is never cut at a full stop inside the quotation.

The console's answer on a request already under way read `Your “Make a deck for the harbour project.`: the error
field's one-sentence rule (cleantext.failure_line) split at the first full stop, which stood inside the quote."""
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import askcard, cleantext, ownertext
from inkbox_claude.gate.manager import GateSessionManager

SAID = "Make a deck for the harbour project. I want it for Monday"


def test_the_consoles_error_keeps_the_whole_sentence():
    line = f"Your “{SAID}” is already running."
    assert cleantext.clean_data({"ok": False, "error": line})["error"] == line


@pytest.mark.parametrize("o,c", [("“", "”"), ('"', '"')])
def test_no_splitter_cuts_inside_a_quotation(o, c):
    first = f"Your {o}{SAID}. Thanks.{c} is already running."
    text = first + " Nothing else was done."
    assert cleantext.sentences(text) == [first, "Nothing else was done."]
    assert ownertext.sentences(text) == [first, "Nothing else was done."]
    assert askcard.first_sentence(text) == first


def test_a_quote_mark_that_never_closes_is_not_a_quotation():
    assert cleantext.sentences('The 5" pipe burst. It was replaced.') == ['The 5" pipe burst.', "It was replaced."]


def _label(words):
    me = SimpleNamespace(_ask_who=lambda r: "You", _ask_words=lambda r: words)
    me.ask_label = lambda r: GateSessionManager.ask_label(me, r)
    return GateSessionManager.already_text(me, SimpleNamespace(status={}, state="running", id=1))


def test_his_words_are_quoted_as_a_whole_sentence_never_cut():
    assert _label(SAID) == "Your “Make a deck for the harbour project” is already running."
    long = ("Compare the three quotes for the boat shed roof and tell me which builder can start before the spring "
            "regatta without going over the budget we agreed")
    said = _label(long)
    assert "…" not in said and long in said
    assert cleantext.clean_data({"error": said})["error"] == said
