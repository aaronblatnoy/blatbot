"""The original of an item that is neither mail, chat, note nor coursework: labelled lines only.

Such an item's stored record holds the fields its source filled (a title, a verb with a shortened copy of the title, a
time the record was prepared), and they used to reach a card joined as bare lines, raw timestamp included. Made-up
names throughout; nothing is read or sent."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardspec, originals, readycard

B0, B1 = telegram.BOLD
TITLE = "Call Acme Fund (no reply yet, try next week) and Birch Trust (Sam Lee back 1/2)."
STAMP = "2026-01-05T20:03:16.641556Z"
ITEM = {"key": "deal_tasks:note-1:row-1", "title": TITLE, "when": "2026-01-05T19:30:35Z",
        "detail": "Do it; Call Acme Fund and Birch Trust", "from": "no reply yet, try next week Sam Lee back 1/2",
        "gist": STAMP, "task_kind": "meeting", "verb": "Do it"}
WHEN = askcard.short_when(ITEM["when"])


def _read(item=ITEM):
    originals._CACHE.clear()
    return asyncio.run(originals.read("deal_tasks", dict(item)))


def _req(att, result):
    return SimpleNamespace(id=7, state="running", chat_id="owner", summary="Put together call notes",
                           original_message="", status={"feed_source": "deal_tasks", "prepare": {
                               "item": dict(ITEM), "original": att, "result": result}})


RESULT = {"header": "Your two calls are ready", "source": "Planning meeting · notes · 2:30 PM",
          "plan": [], "result": "Ask for Sam Lee."}


def test_the_original_is_labelled_lines_only():
    att = _read()
    assert att["text"].split("\n") == [f"Task: {TITLE}", f"When: {WHEN}"]
    assert att["head"] == ""


def test_real_words_of_an_item_are_a_labelled_note_and_a_real_sender_is_from():
    att = _read(dict(ITEM, **{"from": "Riley Park", "gist": "Ask about\nthe spring date " + STAMP}))
    rows = att["text"].split("\n")
    assert rows[:2] == [f"Task: {TITLE}", "From: Riley Park"]
    assert rows[2].startswith("Note: Ask about the spring date ")
    assert STAMP not in att["text"] and "Do it" not in att["text"]


def _rows(card):
    return telegram.visible(card).split("\n")


def test_a_result_card_shows_the_labelled_original():
    card = readycard.result_text(_req(_read(), RESULT), RESULT)
    rows = _rows(card)
    at = rows.index("Original task")
    assert rows[at:at + 3] == ["Original task", f"Task: {TITLE}", f"When: {WHEN}"]
    assert STAMP not in card and "Do it;" not in card
    assert cardspec.validate("result", card) == []


def test_a_record_kept_before_is_shown_labelled_too():
    old = {"kind": "original", "of": "item", "head": "no reply yet · 2:30 PM",
           "opening": f"{TITLE}\nDo it; Call Acme Fund\n{STAMP}"}
    card = readycard.result_text(_req(old, RESULT), RESULT)
    assert STAMP not in card and f"Task: {TITLE}" in _rows(card)


def test_the_check_refuses_a_bare_line_and_a_raw_time_in_an_original():
    head = f"{B0}Your two calls are ready{B1}\n\n↩ Planning meeting · notes · 2:30 PM\n\n"
    bare = head + f"{B0}Original task{B1}\n{TITLE}\n{B0}When:{B1} {STAMP}\n\nAsk for Sam Lee."
    said = " / ".join(cardspec.validate("result", bare))
    assert "no label" in said and "raw timestamp" in said
    no_heading = head + f"{TITLE}\nDo it; Call Acme Fund\n{STAMP}\n\nAsk for Sam Lee."
    assert "raw timestamp" in " / ".join(cardspec.validate("result", no_heading))


def test_a_refused_card_is_repaired_and_still_sent():
    bare = (f"{B0}Your two calls are ready{B1}\n\n↩ Planning meeting · notes · 2:30 PM\n\n"
            f"{B0}Original task{B1}\n{TITLE}\n{B0}When:{B1} {STAMP}\n\nAsk for Sam Lee.")
    card, _buttons, _files = cardspec.checked(None, None, bare, None, None, kind="result")
    assert STAMP not in card and "Your two calls are ready" in card and "Ask for Sam Lee." in card
    assert cardspec.validate("result", card) == []


def test_a_suggested_task_never_shows_the_time_or_the_verb_as_its_words():
    got = cardspec.original_of("deal_tasks", dict(ITEM), _read(), {"says": STAMP, "from": ITEM["from"]})
    assert got is not None
    shown = " ".join([got["body"]] + [v for _n, v in got["lines"]])
    assert STAMP not in shown and "Do it" not in shown
    assert ("Task", TITLE) in got["lines"] and "From" not in dict(got["lines"])
    assert got["body"] == ""
