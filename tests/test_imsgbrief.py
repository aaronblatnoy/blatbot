"""Aaron's texts as one card (gate/imsgbrief.py), the Mac's brief and thread reads behind it, and the guarantees on
a send from his Messages: never without his yes, never twice, never patient data, never in the foreground.
Synthetic chat.db and Contacts fixtures only (tests/test_macmessages.py); osascript is replaced in every send test."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude.gate import hosttools, imsgbrief, macmessages, permhook, replystyle
from tests.test_macmessages import mac, run  # noqa: F401  (fixture)


# ---------------------------------------------------------------------------
# the Mac's brief and thread
# ---------------------------------------------------------------------------

def test_brief_lists_what_waits_on_him_and_never_patient_data(mac, monkeypatch):
    out = run("brief", hours=24 * 3650, limit=25)
    assert out["ok"]
    items = {it["title"]: it for it in out["items"]}
    dana = items["Dana Whitfield"]
    # Aaron wrote at 18:05; after it: two messages, the second withheld (patient data), the reaction left out.
    assert not dana["answered"] and [w["text"] for w in dana["waiting"]] == ["See you at the usual place", "[withheld]"]
    assert dana["waiting"][0]["first"] == "Dana"
    assert items["Weekend Crew"]["group"] and items["Weekend Crew"]["waiting"][0]["text"] == "Who is bringing snacks for dinner?"
    # The chat with a patient-data contact name and the one on deny.txt are never there.
    assert "Sam Patient Intake" not in items and not any("+1646" in it["chat"] for it in out["items"])
    assert "chat=" in out["text"] and "waiting on Aaron" in out["text"]


def test_sign_in_codes_never_leave_the_mac():
    for text in ("375091 is your Link verification code.", "Your Chase security code is 1234",
                 "Use code: 884213 to log in", "Your one-time passcode: 99812"):
        assert macmessages._shown_text(text) == macmessages.CODE_WITHHELD, text
    for text in ("the dress code is casual", "call me at 5", "room 2401 is yours"):
        assert macmessages._shown_text(text) == text, text


def test_brief_window_and_thread(mac):
    assert run("brief", hours=1)["items"] == []
    out = macmessages.handle({"op": "thread", "args": {"chat": "Dana Whitfield", "limit": 3}})
    assert out["ok"] and out["title"] == "Dana Whitfield"
    assert [m["first"] for m in out["messages"]] == ["You", "Dana", "Dana"]
    assert out["messages"][-1]["text"] == "[withheld]"
    assert not macmessages.handle({"op": "thread", "args": {"chat": "Sam Patient Intake"}})["ok"]


# ---------------------------------------------------------------------------
# a send: key, once, never patient data, dry run
# ---------------------------------------------------------------------------

@pytest.fixture
def osa(monkeypatch):
    calls = []
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: calls.append(argv) or SimpleNamespace(returncode=0, stdout="sent", stderr=""))
    return calls


def send(args, confirmed=True):
    return macmessages.handle({"op": "send", "args": args, "confirmed": confirmed})


def test_a_retried_send_never_goes_out_twice(mac, osa):
    args = {"chat": "Dana Whitfield", "text": "On my way", "key": "req-1:tu-1"}
    assert send(args)["text"] == "Sent to Dana Whitfield."
    again = send(args)
    assert again["ok"] and again.get("duplicate") and len(osa) == 1
    # a different approval (key) of the same words is a new send
    assert send({**args, "key": "req-2:tu-9"})["ok"] and len(osa) == 2


def test_a_send_that_may_have_gone_out_is_not_retried(mac, monkeypatch):
    def timeout(argv, **k):
        raise macmessages.subprocess.TimeoutExpired(argv, 60)
    monkeypatch.setattr(macmessages.subprocess, "run", timeout)
    args = {"chat": "Dana Whitfield", "text": "Running late", "key": "req-3:tu-1"}
    assert "may not have been sent" in send(args)["reason"]
    ran = []
    monkeypatch.setattr(macmessages.subprocess, "run", lambda argv, **k: ran.append(argv))
    out = send(args)
    assert not out["ok"] and "may already have gone out" in out["reason"] and ran == []


def test_a_refused_send_can_be_tried_again(mac, monkeypatch):
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: SimpleNamespace(returncode=1, stdout="", stderr="no buddy"))
    args = {"chat": "Dana Whitfield", "text": "hello", "key": "req-4:tu-1"}
    assert "refused" in send(args)["reason"]
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: SimpleNamespace(returncode=0, stdout="sent", stderr=""))
    assert send(args)["ok"]


def test_patient_data_words_are_never_sent(mac, osa):
    for text in ("the patient chart is ready", "your insurance claim went through"):
        out = send({"chat": "Dana Whitfield", "text": text, "key": "k-phi"})
        assert not out["ok"] and "patient data" in out["reason"]
    assert osa == []
    assert macmessages.send({"chat": "Dana Whitfield", "text": "billing for the clinic"}, True).startswith("ERROR")


def test_dry_run_resolves_but_sends_nothing(mac, osa, tmp_path, monkeypatch):
    out = send({"chat": "Dana Whitfield", "text": "hi", "dry_run": True})
    assert out["ok"] and out["dry_run"] and out["text"] == "Dry run: would send to Dana Whitfield." and osa == []
    assert not send({"chat": "Sam Patient Intake", "text": "hi", "dry_run": True})["ok"]


def test_messages_is_opened_hidden_never_activated():
    script = macmessages.SEND_SCRIPT
    assert 'open -g -j -a Messages' in script and "activate" not in script and "quit" not in script


def test_gateway_send_carries_the_approval_key_and_dry_run(monkeypatch, tmp_path):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    seen = []
    monkeypatch.setattr(macmessages, "request", lambda op, args, **k: seen.append((op, args, k))
                        or {"ok": True, "text": "Dry run: would send to Dana.", "chat": "Dana", "dry_run": True})
    monkeypatch.setenv("MAC_MESSAGES_DRY_RUN", "1")
    out = macmessages.send({"chat": "Dana", "text": "hi"}, True, "71:tu-1")
    op, args, kw = seen[0]
    assert op == "send" and kw["confirmed"] is True and args["dry_run"] is True
    assert args["key"] == macmessages.send_key("Dana", "hi", "71:tu-1") != macmessages.send_key("Dana", "hi", "72:tu-1")
    assert out.startswith("Dry run")
    logged = (tmp_path / "state" / "imessage-dryrun.jsonl").read_text().strip().splitlines()
    assert json.loads(logged[-1])["text"] == "hi"


def test_no_send_without_his_yes(monkeypatch):
    """The tool body sends only for the exact deferred call he approved; anything else is refused unsent."""
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")
    fake = Mock(return_value="Sent.")
    monkeypatch.setattr(macmessages, "send", fake)
    out = asyncio.run(hosttools.imessage_send({"chat": "Dana", "text": "hi"}, confirmed=False))
    assert out.startswith("ERROR: Not sent") and not fake.called
    assert asyncio.run(hosttools.imessage_send({"chat": "Dana", "text": "hi"}, confirmed=True, key="9:tu"))
    assert fake.call_args.args == ({"chat": "Dana", "text": "hi"}, True, "9:tu")


# ---------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------

ITEMS = [
    {"chat": "+19703174884", "who": "Mimi", "ask": "yup", "reply": False},
    {"chat": "1918a43f", "who": "Pete", "ask": "Set up a Weds noon PST invite with Harry.", "reply": True},
    {"chat": "5e1c942b", "who": "Podcast group", "ask": "who records tomorrow?", "reply": True},
]


def test_card_reads_like_duet():
    items = imsgbrief.clean_items(ITEMS)
    assert [i["who"] for i in items] == ["Pete", "Podcast group", "Mimi"]          # replies first
    text = imsgbrief.render("Pete and the podcast group need you; the rest can wait", items)
    assert text == ("Pete and the podcast group need you; the rest can wait.\n\n"
                    "<b>Needs your reply</b>\n\n"
                    "1. <b>Pete.</b> Set up a Weds noon PST invite with Harry.\n\n"
                    "2. <b>Podcast group.</b> Who records tomorrow?\n\n"
                    "<b>FYI</b>\n\n"
                    "3. <b>Mimi.</b> Yup.")
    plain, ents = replystyle.entities(text)
    assert "<b>" not in plain and {e["type"] for e in ents} == {"bold"}
    assert "(" not in plain and ":" not in plain.split("\n", 1)[1]                 # no timestamps, no labels


def test_card_escapes_and_clips_what_the_run_wrote():
    items = imsgbrief.clean_items([{"chat": "c", "who": "<script>", "ask": "a & b " + "x" * 200, "reply": True},
                                   {"chat": "", "who": "nobody"}])
    assert len(items) == 1
    text = imsgbrief.render("lead", items)
    assert "&lt;script&gt;" in text and "A &amp; b" in text and text.endswith("…")
    plain, _ = replystyle.entities(text)
    assert "<script>" in plain


def test_buttons_reply_and_open():
    items = imsgbrief.clean_items(ITEMS)
    rows = imsgbrief.buttons(items)
    assert rows[0] == [{"text": "Reply to Pete", "callback_data": "im:d:0"}, {"text": "Open", "callback_data": "im:o:0"}]
    assert rows[1][0]["text"] == "Reply to Podcast group"
    assert rows[2] == [{"text": "Open Mimi", "callback_data": "im:o:2"}]
    assert all(len(b["callback_data"]) <= 64 for r in rows for b in r)


def test_thread_view_names_days_not_times():
    now = datetime.fromisoformat("2026-12-10T20:00-05:00")
    msgs = [{"first": "Pete", "text": "set up another invite for harry", "at": "2026-12-09T15:46-05:00"},
            {"first": "You", "text": "on it", "at": "2026-12-10T09:00-05:00"},
            {"first": "Pete", "text": "", "files": ["deck.pdf"], "at": "2026-12-10T09:05-05:00"}]
    text = imsgbrief.render_thread("Sean, Pete, Mark", msgs, now=now)
    assert text == ("<b>Sean, Pete, Mark</b>\n\n<i>Yesterday</i>\n\n<b>Pete</b>  set up another invite for harry"
                    "\n\n<i>Today</i>\n\n<b>You</b>  on it\n\n<b>Pete</b>  sent deck.pdf")
    assert ":" not in replystyle.entities(text)[0]


# ---------------------------------------------------------------------------
# the tool and the taps: Aaron only
# ---------------------------------------------------------------------------

@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")


def test_show_is_aaron_only_and_goes_out_as_a_card(switched_on, monkeypatch):
    from inkbox_claude.gate import outcomes
    sent = AsyncMock(return_value="Sent to Aaron on Telegram.")
    monkeypatch.setattr(outcomes, "send_message", sent)
    assert asyncio.run(imsgbrief.show({"lead": "x", "items": ITEMS}, None, None, False)) == imsgbrief.REFUSAL
    sent.assert_not_called()
    out = asyncio.run(imsgbrief.show({"lead": "Pete needs you", "items": ITEMS}, "m", "r", True))
    assert out.startswith("Sent") and "end the run" in out
    args, kw = sent.await_args.args, sent.await_args.kwargs
    assert args[0]["to"] == "requester" and args[0]["text"].startswith("Pete needs you.")
    assert kw["card_meta"]["telegram_buttons"][0][0]["callback_data"] == "im:d:0"
    assert kw["card_meta"]["imsg_brief"]["items"][0]["who"] == "Pete"


def test_permission_hook_refuses_the_card_to_anyone_else(monkeypatch):
    import inspect
    src = inspect.getsource(permhook)
    assert '"mcp__host__texts_brief"' in src
    from inkbox_claude.gate import executor
    assert '"mcp__host__texts_brief"' in inspect.getsource(executor)


def test_card_goes_only_to_aaron(monkeypatch):
    from inkbox_claude.gate import outcomes
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    monkeypatch.setattr(outcomes, "resolve", lambda *a, **k: {"owner": False, "mode": "telegram", "meta": {},
                                                              "target": "x", "record": "x", "who": "Bob",
                                                              "requester": True})
    req = SimpleNamespace(id=1, status={}, schedule_id=None, inbound_id=None)
    out = asyncio.run(outcomes.send_message({"text": "hi"}, Mock(), req, card_meta={"telegram_buttons": []}))
    assert out == "A card goes only to Aaron."


class Store:
    def __init__(self, meta):
        self.meta = meta

    def outbox_by_provider_id(self, pid):
        return {"meta_json": json.dumps(self.meta)}


def _tap(data, who="42", chat="42", chat_type="private"):
    return {"id": "cb1", "from_id": who, "is_bot": False, "chat_id": chat, "chat_type": chat_type,
            "message_id": "900", "data": data}


@pytest.fixture
def tg(monkeypatch):
    from inkbox_claude import telegram
    calls = {"edit": [], "ack": []}
    monkeypatch.setattr(telegram, "answer_tap", AsyncMock(side_effect=lambda i, t="": calls["ack"].append(t)))
    monkeypatch.setattr(telegram, "edit_message", AsyncMock(side_effect=lambda *a, **k: calls["edit"].append((a, k))))
    return calls


def _manager():
    items = imsgbrief.clean_items(ITEMS)
    return SimpleNamespace(approver_telegram_id="42", store=Store({"imsg_brief": {
        "lead": "l", "items": items, "text": imsgbrief.render("l", items)}}))


def test_taps_are_honoured_only_from_aaron_in_his_chat(switched_on, tg):
    m = _manager()
    for t in (_tap("im:d:0", who="7"), _tap("im:d:0", chat="-100", chat_type="group")):
        assert asyncio.run(imsgbrief.tap(m, t))["result"] == "refused"
    assert tg["edit"] == []


def test_reply_tap_asks_for_a_draft_held_for_his_yes(switched_on, tg):
    out = asyncio.run(imsgbrief.tap(_manager(), _tap("im:d:0")))
    assert out["result"] == "draft" and "chat id 1918a43f" in out["say"] and "hold the text for my yes" in out["say"]


def test_open_and_back(switched_on, tg, monkeypatch):
    monkeypatch.setattr(macmessages, "request", lambda op, args, **k: {
        "ok": True, "title": "Sean, Pete, Mark", "messages": [{"first": "Pete", "text": "invite harry", "at": ""}]})
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:o:0")))["result"] == "opened"
    (args, kw) = tg["edit"][-1]
    assert "<b>Pete</b>  invite harry" in args[2] and kw["buttons"] == imsgbrief.thread_buttons(0) and kw["html"]
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:b")))["result"] == "back"
    (args, kw) = tg["edit"][-1]
    assert args[2].startswith("l.") and kw["buttons"][0][0]["text"] == "Reply to Pete"


def test_a_reply_tap_enters_the_gate_as_his_own_message():
    from inkbox_claude import telegram
    from inkbox_claude.gateway import InkboxGateway
    upd = InkboxGateway._typed_by_owner(_tap("im:d:0"), "Draft a reply to Pete")
    u = telegram.parse_update(upd)
    assert u["from_id"] == "42" and u["chat_id"] == "42" and u["text"] == "Draft a reply to Pete" and not u["is_group"]
    assert telegram.parse_tap(upd) is None
