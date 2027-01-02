"""Every message to the owner passes one gate (gate/ownergate.py): a declared kind, the rules all kinds keep, and one
that breaks a rule laid out again with every word kept. The real store and send path; only Telegram is a stand-in."""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
from pathlib import Path

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import cardspec, ownergate as gate
from tests.test_permission_prompt import Sent

GATE = Path(cardspec.__file__).parent
B0, B1 = telegram.BOLD
BUTTONS = [[{"text": "Keep going", "callback_data": "follow:1:keep"}]]
LONG = ("The plan covers the hall, the chairs and the lights. Sam has the keys until Friday and Dana has the list of "
        "names. The caterer wants the final number two days ahead and the florist one day ahead. The sound desk is "
        "booked but nobody has checked that it fits through the side door. The rain plan is the small room, which holds "
        "eighty people and has its own kitchen with two ovens.")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def s(tmp_path, monkeypatch):
    for k in gate.COUNTS:
        monkeypatch.setitem(gate.COUNTS, k, 0)
    return Sent(tmp_path, monkeypatch)


def send(s, text, **kw):
    """(the text that went, its buttons, its meta) for one message sent the real way."""
    before = len(s.out)
    run(s.m.send_to_approver(text, channel="telegram", **kw))
    assert len(s.out) == before + 1, "exactly one message goes, never none"
    meta = json.loads(s.row()["meta_json"])
    return s.out[-1][0], [b["text"] for r in meta.get("telegram_buttons") or [] for b in r], meta


def words(text):
    return re.findall(r"[a-z0-9]+", telegram.visible(text).casefold())


GOOD = gate.message("The hall is booked for Friday", [("Found", "The hall holds eighty people."),
                                                      ("Next", "Send Dana the names")], source="Sam · Telegram · 2:10 PM")


@pytest.mark.parametrize("kind", [k for k in gate.KINDS])
def test_one_message_of_every_declared_kind_goes_through_and_keeps_its_rules(s, kind):
    buttons = BUTTONS if gate.KINDS[kind].get("buttons") else None
    text, _, meta = send(s, GOOD, kind="proactive", card_kind=kind, exact=True, buttons=buttons)
    assert text == GOOD and meta["_card_kind"] == kind
    assert cardspec.validate(kind, text, buttons or []) == []
    assert gate.COUNTS["as built"] == 1 and gate.COUNTS["unchecked"] == 0


@pytest.mark.parametrize("kind", [k for k, v in gate.KINDS.items() if not v.get("exempt")])
def test_plain_words_of_every_kind_are_laid_out_before_they_go(s, kind):
    buttons = BUTTONS if gate.KINDS[kind].get("buttons") else None
    said = "Sam moved the meeting to Friday.\n\nDana has the new room and the list.\n- bring the keys\n- bring the list"
    text, _, meta = send(s, said, kind="proactive", card_kind=kind, buttons=buttons)
    assert cardspec.validate(kind, text, buttons or []) == [], text
    assert text.startswith(B0) and set(words(said)) <= set(words(text))
    assert meta["_card_kind"] == kind and gate.COUNTS["unchecked"] == 0


@pytest.mark.parametrize("card_kind", ["", "no such kind"])
def test_a_message_of_no_declared_kind_is_never_sent_as_it_is(s, caplog, card_kind):
    with caplog.at_level(logging.WARNING):
        text, _, meta = send(s, "Sam moved the meeting to Friday. Dana has the room.", kind="proactive",
                             card_kind=card_kind)
    assert text != "Sam moved the meeting to Friday. Dana has the room." and meta["_card_kind"] == "notice"
    assert cardspec.validate("notice", text, []) == []
    assert gate.COUNTS["undeclared"] >= 1 and "no declared kind" in caplog.text


def test_a_path_that_goes_round_the_first_check_meets_the_second(s):
    run(s.m.send("tg:42", "Sam moved the meeting to Friday. Dana has the room.", "telegram",
                 {"telegram_chat_id": "42"}, kind="proactive"))
    text, meta = s.out[-1]
    assert meta["_card_kind"] == "notice" and cardspec.validate("notice", text, []) == []


BREAKS = {
    "bold header": "The hall is booked for Friday\n\n" + f"{B0}Found:{B1} It holds eighty people.",
    "header says": f"{B0}Venue{B1}\n\n{B0}Found:{B1} The hall is booked for Friday.",
    "nothing bare": f"{B0}The hall is booked for Friday{B1}\n\nIt holds eighty people.",
    "no numbered steps": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Found:{B1}\n1. Called the hall\n2. Read the list",
    "no direction": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Found:{B1} It holds eighty.\n{B0}Note:{B1} "
                    "Tap the button below to change it",
    "no path": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Found:{B1} It is in /srv/plans/spring/hall.txt now.",
    "one name": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Result:{B1} It holds eighty people.",
    "one order": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Next:{B1} Ask Dana\n{B0}Found:{B1} It holds eighty.",
    "no rewritten link": f"{B0}The hall is booked for Friday{B1}\n\n{B0}Link:{B1} "
                         "https://urldefense.com/v3/__https://example.com/hall__;!!abc$",
}


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_each_rule_refuses_a_breaking_message_and_the_one_laid_out_again_passes(s, name):
    bad = BREAKS[name]
    broken = cardspec.validate("notice", bad, [])
    assert any(gate.RULES[name].split("{")[0] in p for p in broken), broken
    text, _, _ = send(s, bad, kind="notice", exact=True)
    assert text != bad and cardspec.validate("notice", text, []) == [], text
    if name not in ("no rewritten link", "no direction", "no path", "one name"):
        left = [w for w in words(bad) if not w.isdigit()]
        assert set(left) <= set(words(text)), "no word is lost"
    assert gate.COUNTS["laid out again"] == 1


def test_what_is_longer_than_two_lines_is_behind_more_whole(s):
    """At rest no value runs over two lines of a phone and no list over five; More opens all of it, and folds it back."""
    many = "\n".join(f"- chair {n} is in the hall" for n in range(9))
    text, buttons, meta = send(s, f"The hall is booked for Friday.\n\n{LONG}\n\nLeft to do:\n{many}", kind="notice")
    assert buttons == ["More"] and cardspec.validate("notice", text, []) == []
    full = meta["reply_full"]
    assert meta["reply_rest"] == text and set(words(LONG + many)) <= set(words(full))
    assert all(len(telegram.visible(ln)) <= gate.VALUE_MAX + 20 for ln in text.split("\n"))
    assert "chair 4" in text and "chair 5" not in text and "chair 8" in full


def test_more_opens_a_folded_notice_in_place_and_less_folds_it_back(s, monkeypatch):
    from inkbox_claude.gate import replystyle
    chairs = "\n".join(f"- chair {n} is in the hall" for n in range(9))
    text, _, meta = send(s, f"The hall is booked for Friday.\n\n{chairs}", kind="notice")
    s.m.store.set_outbox_state(s.row()["id"], "sent", provider_message_id="tg:42:77")
    s.m.approver_telegram_id = "42"
    tap = {"id": "1", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "77"}
    for data, shown, label in ((replystyle.MORE_DATA, meta["reply_full"], "Less"), (replystyle.LESS_DATA, text, "More")):
        run(replystyle.tap(s.m, {**tap, "data": data}))
        edit = s.tg.edits[-1]
        assert telegram.visible(edit.text) == telegram.visible(shown) and telegram.is_card(edit.text)
        assert [b["text"] for r in edit.buttons for b in r] == [label]


def test_a_reply_over_its_buttons_keeps_its_own_shape(s):
    said = "There are two halls.\n\nHalls with power:\n\nNorth: the bigger one\n- it has a kitchen\n\nWhich one do you want, north or south?"
    text, buttons, _ = send(s, said, kind="reply", buttons=[[{"text": "North", "callback_data": "offer:o0"}]])
    assert telegram.visible(text).replace("\u2022 ", "- ") == said and text.startswith(B0 + "There are two halls")


def test_a_heading_over_other_labels_is_kept(s):
    text, _, _ = send(s, "The halls were checked on Friday.\n\nHalls with power:\n\nNorth: the bigger one\n\nSouth: the cheaper one",
                      kind="notice")
    assert "\nHalls with power:\n" in telegram.visible(text)


def test_a_bottom_line_has_two_items_under_it_at_rest(s):
    found = "The hall is free.\n\n- It holds eighty people.\n- It has two ovens.\n- It has a side door.\n- It is warm."
    text, buttons, meta = send(s, f"The hall was checked on Friday.\n\n{found}", kind="notice")
    assert telegram.visible(text).endswith("Found: The hall is free.\n\u2022 It holds eighty people.\n\u2022 It has two ovens.")
    assert buttons == ["More"] and "It is warm." in meta["reply_full"]


def test_a_direction_becomes_the_button_it_describes(s):
    text, buttons, meta = send(s, 'The plan could not finish.\n\nThe hall did not answer.\n\nSay "run now" to try again.',
                               kind="schedule")
    assert buttons == ["Run now"] and "say" not in words(text) and meta["reply_options"] == ["run now"]


@pytest.mark.parametrize("line", ["Tap the button below", "Reply to this message to answer", 'Say "run now" when it is fixed',
                                  "Tap Send to go on", "You can reply in your own words", "Choose one of these", "Reply yes or no",
                                  "Click on the link below", "Press Yes to start it"])
def test_wording_on_how_to_work_the_message_is_a_direction(line):
    assert gate.is_direction(line)


@pytest.mark.parametrize("line", ["Reply to Dana by Friday", "Press release is out", "Send Dana the list", "Click rates fell",
                                  "Answer Sam about the hall", "Write to the caterer", "Choose the hall by Friday",
                                  "Tap water is off until nine", "Say nothing to Sam yet", "Select committee meets at two"])
def test_what_he_has_to_do_himself_is_never_taken_for_one(s, line):
    assert not gate.is_direction(line)
    text, _, _ = send(s, f"The hall is booked for Friday.\n\nNext: {line}", kind="notice")
    assert line in telegram.visible(text)


def test_a_message_that_needs_his_decision_never_goes_without_a_button(s):
    assert gate.rule("a decision has buttons") in cardspec.validate("step limit", GOOD, [])
    _, buttons, _ = send(s, GOOD, kind="proactive", card_kind="step limit", exact=True)
    assert buttons == [gate.ANY_ANSWER]


def test_a_card_with_one_bare_line_keeps_its_own_layout():
    card = f"{B0}Reply to Dana{B1}\n\n{B0}When:{B1} Friday\n\nThe hall is shut.\n\nTap Send to go on."
    assert len(gate.card_problems(card)) == 2
    assert telegram.visible(gate.card_tidied(card)) == "Reply to Dana\n\nWhen: Friday\n\nNote: The hall is shut."
    assert gate.card_problems(gate.card_tidied(card)) == []


def test_an_identifier_never_goes(s):
    text, _, _ = send(s, "The hall is booked for Friday.\n\nRecord 123e4567-e89b-42d3-a456-426614174000 was updated.",
                      kind="notice")
    assert "123e4567" not in text and cardspec.validate("notice", text, []) == []


def test_somebodys_own_words_are_kept_as_written_however_long(s):
    body = LONG + "\n1. the chairs\n2. the lights"
    orig = cardspec.original_block({"kind": "email", "lines": [("From", "Dana <dana@example.com>"), ("To", "Sam"),
                                                               ("Date", "Fri, Jan 1, 2:10 PM"), ("Subject", "Hall")],
                                    "body": body})
    text, _, _ = send(s, gate.message("The hall is booked for Friday", [("Found", "It holds eighty people.")],
                                      original=orig), kind="proactive", card_kind="result", exact=True)
    assert body in telegram.visible(text) and gate.COUNTS["as built"] == 1


@pytest.mark.parametrize("original", [
    f"{B0}Original message{B1}\n{B0}Dana Lee, Fri 1/2 5:40 PM:{B1} is the hall free?\n\nand the kitchen?",
    f"{B0}Original email{B1}\n{B0}From:{B1} Dana Lee\n{B0}Subject:{B1} Hall\n\n{B0}Message:{B1}\nIs the hall free?\n\nDana"])
def test_what_stands_under_an_original_is_checked_whatever_its_label(s, original):
    """The card that answers several things one message asked labels each part with that thing, in any words."""
    parts = "\n\n".join(f"{B0}{name}:{B1} It is free.\n" + "\n".join(f"\u2022 fact {n}" for n in range(6))
                        for name in ("Check the hall", "Ask about the kitchen"))
    text, buttons, meta = send(s, f"{B0}What came of the 2 things Dana asked{B1}\n\n{original}\n\n{parts}", kind="proactive",
                               card_kind="result", exact=True)
    assert original in text and buttons == ["More"]
    assert telegram.visible(text).count("\u2022 fact") == 4 and meta["reply_full"].count("\u2022 fact") == 12


def test_a_link_keeps_its_address_when_its_line_is_laid_out_again(s):
    for said in ('The plan is <a href="https://example.com/plan">in the shared folder</a> now.',
                 'Plan: <a href="https://example.com/plan">in the shared folder</a>',
                 '- <a href="https://example.com/plan">in the shared folder</a>'):
        text, _, _ = send(s, "Sam moved the meeting to Friday.\n\n" + said, kind="notice")
        assert telegram.LINK[0] + "https://example.com/plan" + telegram.LINK[1] in text
        assert cardspec.validate("notice", text, []) == [], text


@pytest.mark.parametrize("said", [
    'The <a href="https://example.com/pr/5">pull request</a> is merged now.',
    '<b><a href="https://example.com/pr/5">The sheet</a></b>\n\nIt has the new names.',
    "The [pull request](https://example.com/pr/5) is merged now."])
def test_a_link_in_the_first_line_keeps_its_address_everywhere(s, said):
    text, _, meta = send(s, said, kind="notice")
    assert telegram.LINK[0] + "https://example.com/pr/5" in text and cardspec.validate("notice", text, []) == []
    assert "https://example.com/pr/5" in gate.plain_form(text)


def test_code_a_table_and_odd_names_are_left_as_they_are():
    code = "def go():\n    if ready:\n        return 1"
    table = "| name | day |\n| Sam | Friday |"
    out = telegram.visible(gate.relay(f"The script is ready for you.\n\n```python\n{code}\n```\n\n{table}\n\nRun `go_all` with "
                                      "the <b> tag.\n\nOrder for Sam: iPhone cases are on the way", "notice"))
    assert code in out and table in out and "```" not in out
    assert "Run go_all with the <b> tag." in out and "iPhone" in out


def test_the_rest_of_a_message_sent_under_his_rule_is_not_laid_out_again(s):
    piece = "and the third point is the lease.\n\n1. Sign page 4\n2. Sign page 9\n\nCan you send it back by Friday?"
    text, labels, _ = send(s, piece, exact=True, unprompted=True, card_kind="sent", extra_meta={"card_piece": True})
    assert text == piece and labels == []


def test_a_laid_out_message_under_a_picture_has_no_stray_marks():
    from inkbox_claude.gate import replystyle
    plain, ents = replystyle.entities(GOOD)
    assert plain == telegram.visible(GOOD) and not telegram.is_card(plain)
    assert {"type": "bold", "offset": 0, "length": len("The hall is booked for Friday")} in ents


# -- a question ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("question,want", [
    ("Should I book the small room?", ["Yes", "No"]),
    ("The hall is free on Friday. Do you want it?", ["Yes", "No"]),
    ("Should it be on Friday or Monday?", ["Friday", "Monday"]),
    ("Which one: the hall, the garden, or the small room?", ["The hall", "The garden", "The small room"]),
    ("Should the card go in the blue envelope or in the white one?", ["In the blue envelope", "In the white one"]),
])
def test_a_question_carries_its_choices_or_yes_and_no(s, question, want):
    for kw in ({"kind": "notice"}, {"kind": "reply"}):
        text, labels, meta = send(s, question, **kw)
        assert labels == want, (kw, text)
        assert meta["reply_options"] == want, "a tap is his own answer, which code carries out (ownerdelivery.tap)"


@pytest.mark.parametrize("said", [
    "Should I email Dana or call?", "Should I cancel the meeting or move it?", "Any questions or concerns?",
    "Do you want tea, coffee or water?", "Is the report more or less done?", "Can you tell me which account to use?",
    "Do you know who has the keys?", "Dana asked: can you come Friday?", "Here is the draft:\n\nHi Dana,\nCan you send the file?",
])
def test_no_button_is_guessed_for_a_question_code_cannot_answer_for_him(s, said):
    _, labels, _ = send(s, said, kind="reply")
    assert labels == []


def test_a_question_only_his_words_answer_can_still_be_put_away(s):
    _, labels, _ = send(s, "What time suits you?", kind="notice")
    assert labels == [gate.ANY_ANSWER]
    _, labels, _ = send(s, "What time suits you?", kind="reply")
    assert labels == [], "a reply's own question is answered by typing"


def test_a_question_with_no_button_breaks_the_rule():
    text = f"{B0}The hall is free on Friday{B1}\n\n{B0}Question:{B1} Should I book it?"
    assert gate.rule("a question has its buttons") in cardspec.validate("notice", text, [])
    assert cardspec.validate("notice", text, BUTTONS) == []


def test_his_yes_reaches_the_chat_as_an_answer_to_that_message(s, monkeypatch):
    from inkbox_claude.gate import ownerdelivery
    from tests.test_stale_buttons import tap
    send(s, "Should I book the small room?", kind="notice")
    s.m.store.set_outbox_state(s.row()["id"], "sent", provider_message_id="tg:42:77")
    heard = []

    class Session:
        async def handle_inbound(self, text, mode, meta):
            heard.append((text, meta.get("reply_to_message_id")))
    monkeypatch.setattr(s.m, "get", lambda chat: Session())
    assert run(ownerdelivery.tap(s.m, tap("offer:o0", mid="77")))["result"] == "started"
    assert heard == [("Yes", "77")]


# -- a reply to what he just said ----------------------------------------------------------------------------------------

def test_a_plain_reply_keeps_its_shape(s):
    text, labels, meta = send(s, "Sent to Dana.")
    assert text == "Sent to Dana." and labels == [] and "_card_kind" not in meta and gate.COUNTS["sent"] == 0


def test_a_long_paragraph_in_a_reply_is_broken_at_its_sentences():
    out = gate.reply_shaped(LONG)
    assert all(len(p) <= gate.PROSE_MAX for p in out.split("\n")) and words(out) == words(LONG)
    draft = "Here is the draft:\n\n" + LONG
    assert gate.reply_shaped(draft) == draft, "a text he may copy is left as it is"


# -- the numbers, and the callers --------------------------------------------------------------------------------------------

def test_what_the_gate_did_is_counted_and_logged(s, caplog):
    with caplog.at_level(logging.INFO):
        send(s, GOOD, kind="notice", exact=True)
        send(s, "Sam moved the meeting to Friday. Dana has the room.", kind="notice")
    assert gate.report()["sent"] == 2 and gate.report()["unchecked"] == 0
    lines = [r.getMessage() for r in caplog.records if "[cards] gate:" in r.getMessage()]
    assert "notice, as built" in lines[0] and "laid out again" in lines[-1] and lines[-1].endswith("2 message(s) that are not "
                                                                                                    "replies since the start, 0 unchecked")


def test_a_fault_in_the_check_never_loses_a_message(s, monkeypatch):
    def fail(*a, **kw):
        raise RuntimeError("the check broke")
    monkeypatch.setattr(cardspec, "validate", fail)
    text, _, _ = send(s, "Sam moved the meeting to Friday.", kind="notice")
    assert "Sam moved the meeting to Friday." in text and gate.COUNTS["unchecked"] >= 1


def _calls():
    for path in sorted(GATE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "send_to_approver":
                yield path.name, node.lineno, {k.arg: k.value for k in node.keywords}


def test_every_caller_that_is_not_a_plain_reply_names_its_kind():
    """A new message to him that names no kind fails here, before it ever reaches him badly laid out."""
    missing = []
    for name, line, kw in _calls():
        if None in kw or kw.get("ask") is not None or "follow_on" in kw:
            continue            # a card (its request says its kind), or a call passing its arguments on
        kind = kw.get("kind")
        kind = kind.value if isinstance(kind, ast.Constant) else "reply" if kind is None else "?"
        said = kw.get("card_kind")
        if said is not None:
            for c in ast.walk(said):
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    assert c.value in cardspec.SPECS, (name, line, c.value)
            continue
        always = isinstance(kw.get("unprompted"), ast.Constant) and kw["unprompted"].value is True
        if (kind not in ("reply", *gate.BY_OUTBOX)) or (kw.get("buttons") is not None and kind == "reply") or (
                always and kind == "reply") or ("topic" in kw and kind == "reply"):
            missing.append(f"{name}:{line}")
    assert missing == []
