"""Choices and approvals reach Aaron as buttons, never as numbered text (2026-12-12: "if it asks for
approval i want the damn button", after Blatbot sent "Approve a browser probe of ... 1. Probe it now
2. Not now" as plain text). Fictional people and addresses only."""
import asyncio
import types

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, goals, ownerdelivery, replystyle

ASK = "Approve a browser probe of https://example.org/mcp to confirm the server is live?"
NUMBERED = ASK + "\n\n1. Probe it now\n2. Not now"


def test_numbered_answers_are_lifted_from_a_question():
    text, opts = askcard.lift_options(NUMBERED)
    assert text == ASK and opts == ["Probe it now", "Not now"]
    text, opts = askcard.lift_options("Which login?\n\n1. the shared admin\n\n2) Dana adds me")
    assert text == "Which login?" and opts == ["the shared admin", "Dana adds me"]


def test_a_list_that_is_not_a_choice_stays_text():
    assert askcard.lift_options("Steps\n\n1. one\n2. two\n3. three\n4. four\n5. five")[1] == []
    assert askcard.lift_options("1. Probe it now\n2. Not now")[1] == []              # no question above it
    assert askcard.lift_options("Which?\n\n2. b\n3. c")[1] == []                      # does not start at 1
    assert askcard.lift_options("Which?\n\n1. " + "x" * 90 + "\n2. y")[1] == []         # an item is a paragraph


def test_a_goals_choices_are_its_answer_buttons():
    req = types.SimpleNamespace(status={"goal_ask": 4, "choices": ["Probe it now", "Not now"]})
    assert askcard.options_of(req) == ["Probe it now", "Not now"]
    assert askcard.wants_words(req)
    rows = askcard.option_rows(9, askcard.options_of(req))
    assert [b["text"] for r in rows for b in r] == ["Probe it now", "Not now"]
    assert rows[0][1]["callback_data"] == "ask:9:o1"


def test_a_reply_that_lists_answers_gets_buttons():
    shown, choices, listed = replystyle.options_in("Which one first?\n\n1. Probe it now\n2. Not now")
    assert shown == "Which one first?" and choices == ["Probe it now", "Not now"] and listed
    for q in ("Bullpen what: open it, check its status, or the Buyers tab build?",
              "Pick one: the shared admin, or Dana adds me?"):
        shown, choices, listed = replystyle.options_in(q)
        assert shown == q and len(choices) >= 2 and not listed
    assert replystyle.options_in("Bullpen what: open it, check its status, or the Buyers tab build?")[1] == [
        "Open it", "Check its status", "The Buyers tab build"]


def test_ordinary_questions_and_lists_are_not_turned_into_buttons():
    for text in ("Is it live or down?",
                 "Do you want me to check the logs or restart the service?",
                 "Both pieces finished.\n\n1. AdvancedMD is live.\n2. The test message went out.\n3. Nothing is left.",
                 "Where did you see it?",
                 "The deploy finished. Want the logs?"):
        assert replystyle.options_in(text)[1] == [], text


def test_prepare_puts_the_choices_on_the_message_and_only_on_telegram_in_a_direct_chat():
    meta = {"conversation_kind": "direct"}
    text, out = replystyle.prepare(NUMBERED, "telegram", dict(meta))
    assert text == ASK
    rows = out["telegram_buttons"]
    assert [b["text"] for r in rows for b in r] == ["Probe it now", "Not now"]
    assert [b["callback_data"] for r in rows for b in r] == ["offer:o0", "offer:o1"]
    assert out["reply_options"] == ["Probe it now", "Not now"]
    text, out = replystyle.prepare(NUMBERED, "imessage", dict(meta))
    assert "1. Probe it now" in text and "telegram_buttons" not in out
    text, out = replystyle.prepare(NUMBERED, "telegram", {"conversation_kind": "group"})
    assert "telegram_buttons" not in out and "1. Probe it now" in text


def test_a_tap_on_a_listed_choice_is_that_choice_from_him(monkeypatch):
    edits, said, inbound = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    meta = {"reply_options": ["Open it", "Check its status"],
            "telegram_buttons": [[{"text": "Open it", "callback_data": "offer:o0"},
                                  {"text": "Check its status", "callback_data": "offer:o1"}]]}
    row = {"text": "Bullpen what?", "meta_json": __import__("json").dumps(meta)}
    settings = {}

    class Session:
        async def handle_inbound(self, text, mode, m):
            inbound.append((text, mode))

    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, settings=lambda: settings,
                                  set_setting=lambda k, v: settings.__setitem__(k, v))
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store, get=lambda cid: Session())
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "offer:o1"}
    out = asyncio.run(ownerdelivery.tap(mgr, tap))
    assert out["result"] == "started" and inbound == [("Check its status", "telegram")]
    again = asyncio.run(ownerdelivery.tap(mgr, tap))
    assert again["result"] == "already" and len(inbound) == 1
    # An index the message never offered is refused.
    bad = asyncio.run(ownerdelivery.tap(mgr, {**tap, "message_id": "8", "data": "offer:o5"}))
    assert bad["result"] == "unknown" and len(inbound) == 1


def test_tapping_a_goal_answer_button_answers_the_goal(monkeypatch):
    said, edits, decided = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    async def decide(manager, req, answer):
        decided.append((req.id, answer))
        return {"ok": True, "reply": "Got it, going on with that."}

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    monkeypatch.setattr(goals, "decide", decide)
    req = types.SimpleNamespace(id=7, state=goals.ASKED_STATE, status={"goal_ask": 3, "choices": ["Probe it now", "Not now"]})
    row = {"id": 3, "meta_json": '{"ask_request_id": 7, "ask_options": ["Probe it now", "Not now"]}', "text": ASK}
    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, get_request=lambda rid: req,
                                  newest_card=lambda rid: row)
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store)
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "ask:7:o0", "text": ASK}
    out = asyncio.run(askcard.tap(mgr, tap))
    assert out["result"] == "answered" and decided == [(7, "Probe it now")]
    assert edits and edits[-1].endswith("Probe it now")
