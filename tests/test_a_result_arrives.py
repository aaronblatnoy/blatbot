"""An answer or a card that was not delivered is sent again by itself until it arrives (gate/manager.py outbox,
gate/carryon.py deliver_owed); it is never parked for its owner to find.

The misses (2026-12-23): a group ask was answered, its run then paused on a call, and what the run came to after his yes
was dropped as "a second answer" to a message already answered. And the answer of a goal's step he had tried again was
addressed to his record, which is not a chat, and refused."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import carryon
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate.inbox import Inbox
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_carry_on import ANSWER, GROUP, OWNER, WRITE, ask, sessions, start  # noqa: F401

HIS = f"tg:{OWNER}"


def inbound(m, rid, words="is the park free?", answered=None):
    """The message the request came from, answered already when `answered` is given."""
    req = m.store.get_request(rid)
    mid = m.store.add_message(req.chat_id, "inbound", words, "telegram")
    m.store._db.execute("UPDATE requests SET inbound_id=? WHERE id=?", (mid, rid))
    m.store._db.commit()
    if answered:
        m.store.add_message(req.chat_id, "outbound", answered, "telegram", reply_to=mid, role="answer")
    return mid


@pytest.mark.parametrize("his_yes", [True, False])
def test_what_his_yes_started_is_delivered_though_the_message_had_an_answer(tmp_path, his_yes):
    async def go():
        m, sent = start(tmp_path, ANSWER)
        rid = ask(m, "approved", {"deferred": {"id": "t", "kind": "destructive", "session_id": "s"},
                                  "deferred_decision": {"id": "t", "allow": True}} if his_yes else {}, chat=f"tg:{GROUP}")
        inbound(m, rid, answered="I'm checking the park now.")
        await asyncio.sleep(0.01)
        await m.execute(m.store.get_request(rid), continuation="continue" if his_yes else "", resume_session="s")
        return sent
    sent = asyncio.run(go())
    assert [row[1] for row in sent if row[0] == f"tg:{GROUP}"] == (["The park is free on Sunday."] if his_yes else [])


def test_a_message_to_his_record_goes_to_his_own_chat(tmp_path):
    async def go():
        m, sent = start(tmp_path)
        await m.send(OWNER_THREAD, "The step is finished.", "imessage", {})
        return m, sent
    m, sent = asyncio.run(go())
    from inkbox_claude.gate import ownerroute
    assert len(sent) == 1 and sent[0][0] in {t for t, _ in ownerroute.targets(m).values()}


def _refusing(m, exc, times):
    """The channel refuses the first `times` sends; returns every try's (target, text)."""
    tried, real = [], m.send_fn

    async def send_fn(target, text, mode, meta):
        tried.append((target, text))
        if len(tried) <= times:
            raise exc
        return await real(target, text, mode, meta)
    m.send_fn = send_fn
    return tried


@pytest.mark.parametrize("target,arrives", [("imessage", True), ("tg:777", False)])
def test_a_message_to_him_is_tried_long_after_one_to_somebody_else_is_given_up(tmp_path, monkeypatch, target, arrives):
    monkeypatch.setattr(gm, "OUTBOX_BACKOFF", (0, 0, 0, 0, 0))

    async def go():
        m, sent = start(tmp_path)
        from inkbox_claude.gate import ownerroute
        to, meta = ownerroute.targets(m)["imessage"] if target == "imessage" else (target, {})
        _refusing(m, ConnectionError("connection reset"), 6)
        row = m.store.add_outbox("c", to, "imessage" if target == "imessage" else "telegram", "Sunday.", meta, "reply")
        for _ in range(10):
            await m._dispatch_outbox()
            await asyncio.gather(*list(m._outbox_target_tasks.values()), return_exceptions=True)
        return m.store.get_outbox(row)["status"], sent
    status, sent = asyncio.run(go())
    assert (status == "sent") is arrives and bool(sent) is arrives


def test_a_message_his_chat_refuses_for_good_goes_to_his_other_chat_once(tmp_path):
    async def go():
        m, sent = start(tmp_path)
        from inkbox_claude.gate import ownerroute
        chats = ownerroute.targets(m)
        to, meta = chats["imessage"]
        tried = _refusing(m, ValueError("400 Bad Request: refused"), 1)
        await m.send(to, "Sunday.", "imessage", dict(meta))
        return sent, tried, chats
    sent, tried, chats = asyncio.run(go())
    assert [row[0] for row in sent] == [chats["telegram"][0]] and len(tried) == 2


def test_a_restart_in_the_middle_of_a_send_to_him_sends_it_and_never_one_to_somebody_else(tmp_path):
    async def go():
        before, _ = start(tmp_path)
        his = before.store.add_outbox("owner", HIS, "telegram", "Sunday.", {}, "reply", status="sending")
        theirs = before.store.add_outbox("c", "tg:777", "telegram", "Sunday?", {}, "reply", status="sending")
        m, sent = _base_again(tmp_path)
        await m._dispatch_outbox()
        await asyncio.gather(*list(m._outbox_target_tasks.values()), return_exceptions=True)
        return m.store.get_outbox(his)["status"], m.store.get_outbox(theirs)["status"], [row[0] for row in sent]
    assert asyncio.run(go()) == ("sent", "failed", [HIS])


def _base_again(tmp_path):
    """A start that knows his Telegram chat from its first line, as the service does."""
    from inkbox_claude import telegram
    real, telegram.approver_id = telegram.approver_id, lambda: OWNER
    try:
        return start(tmp_path)
    finally:
        telegram.approver_id = real


def test_a_result_whose_delivery_broke_is_handed_over_once(tmp_path, monkeypatch):
    monkeypatch.setattr(carryon, "OWED_WAIT_S", 0.0)

    async def go():
        m, sent = start(tmp_path, ANSWER)
        rid = ask(m, "approved")
        inbound(m, rid)
        real = gm.GateSession.deliver_run_text

        async def breaks(self, *a, **kw):
            raise RuntimeError("the store was away")
        monkeypatch.setattr(gm.GateSession, "deliver_run_text", breaks)
        with pytest.raises(RuntimeError):
            await m.execute(m.store.get_request(rid))
        assert sent == [] and m.store.get_request(rid).state == "done"
        monkeypatch.setattr(gm.GateSession, "deliver_run_text", real)
        first = await carryon.deliver_owed(m)
        again = await carryon.deliver_owed(m)
        return sent, first, again, m.store.get_request(rid)
    sent, first, again, req = asyncio.run(go())
    assert (first, again) == (1, 0) and carryon.OWED not in req.status
    assert len(sent) == 1 and "free on Sunday" in sent[0][1]


def test_a_late_result_whose_delivery_broke_is_handed_over_too(tmp_path, monkeypatch):
    monkeypatch.setattr(carryon, "OWED_WAIT_S", 0.0)

    async def go():
        m, sent = start(tmp_path)
        rid = ask(m, "running", {})
        real = gm.GateSession.deliver_run_text

        async def breaks(self, *a, **kw):
            raise RuntimeError("the store was away")
        monkeypatch.setattr(gm.GateSession, "deliver_run_text", breaks)
        await m.deliver_late_result(m.store.get_request(rid), dict(ANSWER))
        assert sent == []
        monkeypatch.setattr(gm.GateSession, "deliver_run_text", real)
        return await carryon.deliver_owed(m), await carryon.deliver_owed(m), sent
    first, again, sent = asyncio.run(go())
    assert (first, again, len(sent)) == (1, 0, 1)


def test_a_result_that_was_delivered_is_never_owed(tmp_path):
    async def go():
        m, sent = start(tmp_path, ANSWER)
        rid = ask(m, "approved")
        await m.execute(m.store.get_request(rid))
        return m.store.get_request(rid), sent
    req, sent = asyncio.run(go())
    assert carryon.OWED not in req.status and len(sent) == 1


def test_a_goals_event_whose_step_broke_is_taken_again(tmp_path, monkeypatch):
    from inkbox_claude.gate import inbox as inbox_module
    monkeypatch.setattr(inbox_module, "AGAIN_WAITS", (0.0, 0.0))

    async def go():
        m, _ = start(tmp_path)
        taken = []

        async def handler(event):
            taken.append(event["id"])
            if len(taken) < 3:
                raise RuntimeError("the goal store was away")
        box = Inbox(m.store, session_factory=lambda *a: None, goal_handler=handler)
        box.submit(OWNER_THREAD, "goal", "goal:1:1", "goal", "a step", {}, kind="goal")
        for _ in range(100):
            if m.store.inbox_counts()["done"]:
                break
            await asyncio.sleep(0.01)
        return taken, m.store.inbox_counts()
    taken, counts = asyncio.run(go())
    assert len(taken) == 3 and (counts["done"], counts["failed"]) == (1, 0)


@pytest.mark.parametrize("ago,cards", [(60, 1), (36000, 0)])
def test_a_restart_between_a_hold_and_its_card_sends_the_card(tmp_path, ago, cards):
    """The call was held and saved, and the restart came before its card went out. One held long before is not this
    restart's: nothing old comes back by itself."""
    async def go():
        m, sent = start(tmp_path)
        rid = ask(m, "waiting", {"confirm": {"tool": WRITE, "args": {"id": 9}, "kind": "destructive",
                                              "about": ["The guest list"]}})
        m.store._db.execute("UPDATE requests SET updated_at=? WHERE id=?", (time.time() - ago, rid))
        m.store._db.commit()
        await carryon.recover(m)
        await carryon.recover(m)
        return m, rid, sent
    m, rid, sent = asyncio.run(go())
    assert len(sent) == cards and m.store.get_request(rid).state == ("pending" if cards else "waiting")
