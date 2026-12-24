"""A request he starts in one of his private chats stays in that chat (gate/ownerroute.py).

The owner's rule (2026-12-12): a request started on iMessage continues on iMessage, its later
questions included, even though asks otherwise go to ASKS_CHANNEL.

Now everything about a request he started in one of his own chats goes to that chat for the life
of the request (its question, its result, its failure or restart notice), read from the stored
request, so it holds 45 minutes later and after a restart; when he writes about it on his other
chat, what follows goes there; approval cards keep to ASKS_CHANNEL unless that is "start"; groups,
goal notices, feed notices and schedule reports are as before; one ask goes to one place.

A real manager on a throwaway store; the channel is a recording stub, so nothing is sent anywhere.
Every person, address and id here is made up."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import sendpress

from inkbox_claude.gate import ownerroute, runguard, settings
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_gate import APPROVER_CONV, approver_meta
from tests.test_owner_channel import IM, OWNER_TG, TG, build

TG_META = {"telegram_chat_id": OWNER_TG, "telegram_user_id": OWNER_TG, "conversation_kind": "direct",
           "sender": f"telegram:{OWNER_TG}"}
ASKED = "Send a calendar invite to Dana and Lee for the 19th"


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    for name in ("UPDATES_CHANNEL", "ASKS_CHANNEL"):
        monkeypatch.delenv(name, raising=False)
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def ask_status(question):
    return {"ok": False, "ask": {"kind": "input", "question": question, "options": []},
            "deferred": {"kind": "ask", "id": f"call-{abs(hash(question)) % 1000}", "session_id": "s",
                         "name": "mcp__host__ask_owner", "input": {"question": question}},
            "summary": "", "raw": "", "tool_calls": ["mcp__host__ask_owner"]}


class Steps:
    """The run: each time it is executed it returns the next of these statuses."""

    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.ran = []

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.ran.append(req.id)
        return self.statuses.pop(0) if self.statuses else {"ok": True, "summary": "done", "raw": "done",
                                                           "tool_calls": []}


DONE = {"ok": True, "summary": "Invite sent to Dana and Lee for the 19th at 3pm.",
        "raw": "Invite sent to Dana and Lee for the 19th at 3pm.",
        "tool_calls": ["mcp__lakeside-drive__manage_event"]}


def start(m, steps):
    m.executor = steps
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Invite",
                                 request=RouterRequest(prompt="invite", scopes=["lakeside_drive_read"],
                                                       summary=ASKED))
    m.router.next_note = RouterOutput(reply="Invite sent to Dana and Lee for the 19th at 3pm.", task="T1")


async def say(m, surface, text):
    if surface == "imessage":
        await m.get("robin").handle_inbound(text, "imessage", approver_meta())
    else:
        await m.get(TG).handle_inbound(text, "telegram", dict(TG_META))
    # A fresh Telegram run shows typing for 1.5 s before it starts (manager.execute).
    await asyncio.sleep(1.8 if surface == "telegram" else 0.15)


def asks(channel, rid):
    """(mode, text) of every message that asked him about request `rid`."""
    return [(mode, text) for _, text, mode, meta in channel.sent if (meta or {}).get("ask_request_id") == rid]


def modes(channel):
    return [mode for _, _, mode, _ in channel.sent]


def the_request(m):
    rows = m.store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()
    return m.store.get_request(int(rows[-1]["id"]))


# --- the live case, end to end -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_live_case_stays_on_imessage_end_to_end(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)              # updates and asks: Telegram, as live
    monkeypatch.setenv("ASKS_CHANNEL", "telegram")
    settings.invalidate()
    start(m, Steps(ask_status("What time on the 19th, and which Dana and Lee (their emails)?"),
                   ask_status("What time on the 19th, and what's Dana Reyes's email?"), DONE))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    assert ownerroute.started_in(m, req) == "imessage"
    assert asks(channel, req.id) == [("imessage", "What time on the 19th, and which Dana and Lee (their emails)?")]
    m.router.next = RouterOutput(reply=None, request=None)
    await say(m, "imessage", "Dana Reyes. Find Lee's email in the club roster.")
    assert asks(channel, req.id)[-1] == ("imessage", "What time on the 19th, and what's Dana Reyes's email?")
    await say(m, "imessage", "3pm, dana.reyes@example.org")
    for _ in range(300):                                    # it is done a moment before its answer goes out
        if any("Invite sent" in text for _, text, _, _ in channel.sent):
            break
        await asyncio.sleep(0.02)
    assert m.store.get_request(req.id).state == "done"
    assert "telegram" not in modes(channel), channel.sent
    assert any("Invite sent to Dana and Lee" in text for _, text, mode, _ in channel.sent if mode == "imessage")
    assert len(asks(channel, req.id)) == 2                  # each question once, on one chat
    await m.close_all()


@pytest.mark.asyncio
async def test_started_on_telegram_it_stays_on_telegram(tmp_path, monkeypatch):
    monkeypatch.setenv("UPDATES_CHANNEL", "imessage")      # the settings point the other way
    monkeypatch.setenv("ASKS_CHANNEL", "imessage")
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("Which Dana?"), DONE))
    await say(m, "telegram", ASKED)
    req = the_request(m)
    assert ownerroute.started_in(m, req) == "telegram"
    assert [mode for mode, _ in asks(channel, req.id)] == ["telegram"]
    m.router.next = RouterOutput(reply=None, request=None)
    await say(m, "telegram", f"#{req.id} Dana Reyes")
    assert m.store.get_request(req.id).state == "done"
    assert set(modes(channel)) == {"telegram"}, channel.sent
    await m.close_all()


# --- no time limit, and a restart does not lose it ------------------------------------------------

@pytest.mark.asyncio
async def test_a_question_and_a_result_45_minutes_later_still_go_to_the_starting_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)              # updates and asks: Telegram
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    channel.sent.clear()
    later = time.time() + 45 * 60
    monkeypatch.setattr(ownerroute, "time", SimpleNamespace(time=lambda: later))
    assert ownerroute.OWNER_TURN.get() is None              # no turn of his is open
    # The run asks again, 45 minutes on, outside any turn of his.
    await m.handle_ask(m.store.get_request(req.id), ask_status("Still need the time on the 19th."))
    # Its result, from inside its run, when the session did not phrase one (manager._finish's fallback).
    token = runguard.bind(req.id)
    try:
        await m.send_to_approver(m.result_notice(req, req.summary, "Invite sent.", ok=True, own=True))
    finally:
        runguard.unbind(token)
    assert modes(channel) == ["imessage", "imessage"], channel.sent
    await m.close_all()


@pytest.mark.asyncio
async def test_after_a_restart_it_still_goes_to_the_starting_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    await m.close_all()
    m2, channel2 = build(tmp_path, monkeypatch)            # same store on disk, nothing in memory
    await m2.handle_ask(m2.store.get_request(req.id), ask_status("And the room?"))
    assert [mode for mode, _ in asks(channel2, req.id)] == ["imessage"]
    await m2.close_all()


@pytest.mark.asyncio
async def test_a_run_carried_on_after_a_restart_answers_in_the_chat_he_moved_it_to(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    m.router.next = RouterOutput(reply=None, request=None)
    m.execute = _never_finishes                            # his answer resumes it; the process dies mid-run
    await say(m, "telegram", f"#{req.id} 3pm")
    assert m.store.get_request(req.id).status[ownerroute.OWNER_CHAT] == "telegram"
    m.store.set_state(req.id, "running")
    await m.close_all()
    m2, channel2 = build(tmp_path, monkeypatch)
    start(m2, Steps(DONE))
    await m2.recover_interrupted()                         # it goes on with his answer; no word about a restart
    for _ in range(300):
        if channel2.sent:
            break
        await asyncio.sleep(0.02)
    assert m2.store.get_request(req.id).state == "done"
    assert channel2.sent and {mode for _, _, mode, _ in channel2.sent} == {"telegram"}, channel2.sent
    assert not [t for _, t, _, _ in channel2.sent if "restart" in t.lower()]
    await m2.close_all()


async def _never_finishes(*a, **kw):
    return ""


# --- he moves the conversation --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_he_answers_on_the_other_chat_and_what_follows_goes_there(tmp_path, monkeypatch):
    monkeypatch.setenv("UPDATES_CHANNEL", "imessage")      # so only the move can put it on Telegram
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("What time on the 19th?"), ask_status("Which room?"), DONE))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    assert [mode for mode, _ in asks(channel, req.id)] == ["imessage"]
    m.router.next = RouterOutput(reply=None, request=None)
    channel.sent.clear()
    await say(m, "telegram", f"#{req.id} 3pm")             # answered on Telegram
    assert [mode for mode, _ in asks(channel, req.id)] == ["telegram"]
    await say(m, "telegram", f"#{req.id} the big room")
    assert m.store.get_request(req.id).state == "done"
    assert set(modes(channel)) == {"telegram"}, channel.sent   # the result too, never iMessage
    # A tap is not writing: tapping on Telegram never moves a request (only typed words do).
    assert ownerroute.request_channel(m, m.store.get_request(req.id)) == "telegram"
    await m.close_all()


@pytest.mark.asyncio
async def test_a_tap_does_not_move_the_request(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    token = ownerroute.begin_turn("telegram")              # what askcard.tap opens for his tap
    try:
        ownerroute.note_wrote(m, req)
    finally:
        ownerroute.end_turn(token)
    assert ownerroute.request_channel(m, m.store.get_request(req.id)) == "imessage"
    await m.close_all()


# --- approval cards --------------------------------------------------------------------------------

def held(m, req):
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": "mcp__inkbox__inkbox_send_email",
                                                             "args": {"to": "dana.reyes@example.org",
                                                                      "subject": "19th", "body": "See you at 3."}}})
    return m.store.get_request(req.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("setting,expect", [(None, "telegram"), ("telegram", "telegram"),
                                            ("start", "imessage")])
async def test_an_approval_card_keeps_to_asks_channel_unless_it_is_start(tmp_path, monkeypatch, setting, expect):
    if setting:
        monkeypatch.setenv("ASKS_CHANNEL", setting)
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = held(m, the_request(m))
    channel.sent.clear()
    await m.send_to_approver("email → Dana Reyes\n\nSee you at 3.", kind="approval", ask=req.id)
    sent = asks(channel, req.id)
    meta = channel.sent[-1][3]
    if expect == "imessage":
        # An email's card on iMessage, which has no buttons: its Telegram card with the Send button goes too, and
        # the iMessage card says where the button is (gate/sendpress.py).
        assert [mode for mode, _ in sent] == ["telegram", "imessage"]
        assert "telegram_buttons" not in meta               # the iMessage card form
        assert sent[-1][1].rstrip().endswith(sendpress.SEND_ON_TELEGRAM)
    else:
        ((mode, text),) = sent
        assert mode == expect
        assert meta.get("telegram_buttons")
    await m.close_all()


def test_start_is_a_value_of_the_asks_setting():
    spec = next(k for k in settings.KNOBS if k["name"] == "ASKS_CHANNEL")
    assert "start" in spec["choices"] and spec["default"] == "same"
    assert "where the task started" in spec["help"].lower()


# --- unchanged -------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_group_request_is_unchanged(tmp_path, monkeypatch):
    # Someone else's request in a group: its question comes to him on the asks channel, as before. His own
    # request in a group is asked in that group since 2026-12-14 (tests/test_group_ask.py), except a question
    # that would show the group something from his private reads, which still comes here.
    monkeypatch.setenv("UPDATES_CHANNEL", "imessage")
    m, channel = build(tmp_path, monkeypatch)
    group = "tg:-100555"
    m.store.set_thread(group, "idle", mode="telegram", meta={"telegram_chat_id": "-100555",
                                                            "conversation_kind": "group", "group_title": "Book Club"})
    inbound = m.store.add_message(group, "inbound", "@helper book the room", "telegram")
    tid = m.store.create_task("Room", [])["id"]
    req = m.store.create_request(chat_id=group, sender="telegram:555001", sender_name="Dana Guest",
                                 mode="telegram", subject="", original_message="book the room", summary="Room",
                                 scopes=[], prompt="p", state="running", task_id=tid, inbound_id=inbound)
    assert ownerroute.started_in(m, req) == ""
    await m.handle_ask(req, ask_status("Which room?"))
    assert [mode for mode, _ in asks(channel, req.id)] == ["imessage"]     # the asks channel, as before
    own = m.store.create_request(chat_id=group, sender=f"telegram:{OWNER_TG}", sender_name="Sam Owner",
                                 mode="telegram", subject="", original_message="book the big room", summary="Room",
                                 scopes=[], prompt="p2", state="running", task_id=tid, inbound_id=inbound)
    assert own.id != req.id
    assert ownerroute.started_in(m, own) == ""
    status = ask_status("Which room, the Harbor Room from your mail?")
    status["private_reads"] = {"terms": ["harbor"], "overflow": False, "unknown": False, "segments": 1}
    await m.handle_ask(own, status)
    assert [mode for mode, _ in asks(channel, own.id)] == ["imessage"]     # private: the asks channel
    await m.close_all()


@pytest.mark.asyncio
async def test_goal_feed_and_schedule_notices_are_unchanged(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)              # updates: Telegram
    start(m, Steps(ask_status("What time on the 19th?")))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    channel.sent.clear()
    token = runguard.bind(req.id)                          # even sent from inside his request's run
    try:
        await m.send_to_approver("I'm keeping this as a goal: the club inbox stays empty.", kind="proactive",
                                 unprompted=True, topic="goals")
        await m.send_to_approver("Two people joined the club roster.", kind="notice", topic="people")
    finally:
        runguard.unbind(token)
    await m.send_to_approver("A new email from the landlord.", kind="proactive")         # a feed notice
    sched = SimpleNamespace(id=4, chat_id=OWNER_THREAD, origin_mode="imessage",
                            origin_chat_id=json.dumps({"chat_id": APPROVER_CONV, "meta": approver_meta()}))
    await m.send_schedule_notice(sched, "Weekly summary: nothing new.")
    assert modes(channel) == ["telegram"] * 4, channel.sent
    await m.close_all()


@pytest.mark.asyncio
async def test_an_instance_with_only_one_chat_uses_it(tmp_path, monkeypatch):
    # iMessage only (the bot has no Telegram chat with him): everything on iMessage.
    m, channel = build(tmp_path, monkeypatch, tg_chat=False)
    start(m, Steps(ask_status("What time?"), DONE))
    await say(m, "imessage", ASKED)
    req = the_request(m)
    m.router.next = RouterOutput(reply=None, request=None)
    await say(m, "imessage", "3pm")
    assert set(modes(channel)) == {"imessage"} and m.store.get_request(req.id).state == "done"
    await m.close_all()
    # Telegram only (no iMessage line): everything on Telegram, asks setting or not.
    monkeypatch.setenv("ASKS_CHANNEL", "start")
    settings.invalidate()
    m2, channel2 = build(tmp_path, monkeypatch, conv="", path="sidekick.db")
    start(m2, Steps(ask_status("What time?"), DONE))
    await say(m2, "telegram", ASKED)
    req2 = the_request(m2)
    m2.router.next = RouterOutput(reply=None, request=None)
    await say(m2, "telegram", f"#{req2.id} 3pm")
    assert set(modes(channel2)) == {"telegram"} and m2.store.get_request(req2.id).state == "done"
    assert not any("_fallback" in meta for *_, meta in channel2.sent)
    await m2.close_all()


@pytest.mark.asyncio
async def test_one_ask_is_never_sent_to_both_chats(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    start(m, Steps(ask_status("Which Dana?")))
    await say(m, "telegram", ASKED)
    req = the_request(m)
    assert [mode for mode, _ in asks(channel, req.id)] == ["telegram"]
    # Telegram refuses the next one for good: it goes once on iMessage instead, never on both.
    channel.refuse[TG] = RuntimeError("Telegram sendMessage failed (400): Bad Request: chat not found")
    await m.handle_ask(m.store.get_request(req.id), ask_status("Which room?"))
    assert [mode for mode, _ in asks(channel, req.id)] == ["telegram", "imessage"]
    with m.store._lock:
        rows = [dict(r) for r in m.store._db.execute(
            "SELECT target,status,meta_json FROM outbox WHERE meta_json LIKE ? ORDER BY id",
            (f'%"ask_request_id": {req.id}%',))]
    assert [(r["target"], r["status"]) for r in rows] == [(TG, "sent"), (TG, "failed"), (IM, "sent")]
    await m.close_all()
