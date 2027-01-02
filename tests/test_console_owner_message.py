"""The owner typing in the console (gate/consolechat.py): the same inbox and the same owner session
as his Telegram messages, surface "Console", a reply written back for the console (never mirrored to
Telegram), and the context it was typed in (a workstream's view, a session's view, Everything).
A real manager and a throwaway store; nothing is sent anywhere."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.gate import consolechat, workstreams
from inkbox_claude.gate.manager import CONSOLE_CHAT, GateSession, OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_gate import make_manager
from tests.quiet import until_quiet

META = {"sender": CONSOLE_CHAT, "_console_owner": True}


def turn(m, text, meta=None):
    async def go():
        await m.get(CONSOLE_CHAT).handle_inbound(text, "console", dict(meta or META))
        await until_quiet()
    asyncio.run(go())


def test_a_console_turn_is_the_owner_and_the_reply_stays_in_the_console(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="Here you go.", request=None)
    turn(m, "what is on today")
    assert (CONSOLE_CHAT, "Here you go.", "console") in [(c, t, mode) for c, t, mode, _ in sent]
    assert not [x for x in sent if x[2] in ("telegram", "imessage", "sms", "email")]   # no mirror, no FYI
    rows = m.store._db.execute("SELECT chat_id, kind, mode, text FROM messages ORDER BY id").fetchall()
    inbound = [r for r in rows if r["kind"] == "inbound"]
    assert [(r["chat_id"], r["mode"], r["text"]) for r in inbound] == [(OWNER_THREAD, "console", "what is on today")]
    assert m.store.owner_threads() == []     # a console turn does not mark its chat as a channel


def test_only_the_console_endpoint_marker_makes_a_console_session_the_owner(tmp_path):
    m, _ = make_manager(tmp_path)
    for chat, meta in ((CONSOLE_CHAT, {"sender": CONSOLE_CHAT}), ("console:other", META), ("tg:1", META)):
        s = GateSession(chat, m)
        s.mode, s.reply_meta = "console", meta
        assert not s.is_approver()
    s = GateSession(CONSOLE_CHAT, m)
    s.mode, s.reply_meta = "console", META
    assert s.is_approver() and s.record_id == OWNER_THREAD
    s.mode = "telegram"           # the marker means nothing on any other surface
    assert not s.is_approver()


def test_a_console_request_runs_as_his_own_without_asking_him(tmp_path):
    m, _ = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(prompt="P", scopes=["calendar"], summary="s"))
    turn(m, "book it")
    assert m.executor.ran and m.store.pending() == []


def test_typed_in_a_workstream_the_new_task_is_created_there(tmp_path):
    m, _ = make_manager(tmp_path)
    workstreams.get_or_create(m.store, "Cobalt")
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(prompt="P", scopes=["calendar"], summary="plan the week"))
    turn(m, "plan the week", {**META, "console_workstream": "Cobalt"})
    task = m.store.get_task(m.store._db.execute("SELECT id FROM tasks ORDER BY id DESC").fetchone()["id"])
    ws_id, by = workstreams.task_workstream(m.store, int(task["id"]))
    assert workstreams.by_id(m.store, ws_id)["name"] == "Cobalt" and by == "owner"


def test_typed_in_a_session_it_continues_that_sessions_task(tmp_path):
    m, _ = make_manager(tmp_path)
    task = m.store.create_task("Existing work", [])
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(prompt="P", scopes=["calendar"], summary="more"))
    turn(m, "keep going", {**META, "console_task": int(task["id"])})
    events = m.store._db.execute("SELECT kind, text FROM task_events WHERE task_id = ?", (int(task["id"]),)).fetchall()
    assert ("inbound", "keep going") in [(e["kind"], e["text"]) for e in events]
    assert m.store._db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 1


class Gateway:
    """The part of the gateway the endpoint calls: the inbox intake. Records what it was handed."""

    def __init__(self, store):
        self.store, self.calls = store, []

    async def _inbox_or_direct(self, chat_id, source, source_event_id, mode, body, meta):
        self.calls.append((chat_id, source, mode, body, meta))
        if self.store.insert_inbox_event(chat_id, source, source_event_id, mode, body, meta) is None:
            return "duplicate"
        return "queued"


def test_the_endpoint_feeds_the_inbox_as_the_owner_with_surface_console(tmp_path):
    m, _ = make_manager(tmp_path)
    g = Gateway(m.store)
    out = asyncio.run(consolechat.submit(g, m, {"text": "  hello  ", "client_id": "abc-1"}))
    assert out["ok"] and out["intake"] == "queued" and out["event"] and out["state"] == "pending"
    chat, source, mode, body, meta = g.calls[0]
    assert (chat, source, mode, body) == (CONSOLE_CHAT, "console", "console", "hello")
    assert meta == {"sender": CONSOLE_CHAT, "_console_owner": True}
    again = asyncio.run(consolechat.submit(g, m, {"text": "hello", "client_id": "abc-1"}))
    assert again["intake"] == "duplicate"          # the same typed message is never run twice
    from inkbox_claude.console import api
    ev = api.inbox_view(m.store)["lanes"][0]["events"][0]
    assert ev["surface"] == "Console"


def test_the_endpoint_carries_the_context_and_refuses_what_does_not_exist(tmp_path):
    m, _ = make_manager(tmp_path)
    g = Gateway(m.store)
    workstreams.get_or_create(m.store, "Cobalt")
    task = m.store.create_task("Existing work", [])
    asyncio.run(consolechat.submit(g, m, {"text": "a", "workstream": "Cobalt"}))
    asyncio.run(consolechat.submit(g, m, {"text": "b", "task": task["id"]}))
    assert g.calls[0][4]["console_workstream"] == "Cobalt" and g.calls[1][4]["console_task"] == task["id"]
    for bad in ({"text": ""}, {"text": "x" * 9000}, {"text": "x", "workstream": "Nope"}, {"text": "x", "task": 99999}):
        with pytest.raises(ValueError):
            asyncio.run(consolechat.submit(g, m, bad))
    assert len(g.calls) == 2


def test_a_console_reply_is_delivered_by_the_gateway_without_a_channel():
    from inkbox_claude.gateway import InkboxGateway
    import inspect
    src = inspect.getsource(InkboxGateway.send_to_contact)
    assert 'mode == "console"' in src
