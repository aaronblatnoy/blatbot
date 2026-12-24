"""Typing shows only in the chat an answer is being written for, and it always ends. Invented text, throwaway stores."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.gate import manager as gm
from test_gate import make_manager
from test_parallel_runs import finish, setup, wait_for  # noqa: F401
from test_proof_comment_flow import SENTENCE, comment_tapped
from test_proof_review import env, say  # noqa: F401

OWNER, GROUP = "777", "-100200300"


def direct():
    return {"sender": f"telegram:{OWNER}", "telegram_user_id": OWNER, "telegram_chat_id": OWNER,
            "conversation_kind": "direct"}


def group():
    return {**direct(), "telegram_chat_id": GROUP, "conversation_kind": "group", "addressed": True}


def pulses():
    return [t for t in asyncio.all_tasks() if t.get_name().startswith("typing-") and not t.done()]


def record(m):
    shown = []

    async def typing(chat_id, mode, meta):
        shown.append(meta["telegram_chat_id"])
    m.typing_fn = typing
    return shown


def session_in(m, chat, meta):
    s = m.get(f"tg:{chat}")
    s.mode, s.reply_meta = "telegram", meta
    return s


@pytest.fixture
def manager(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    monkeypatch.setattr(gm.GateSession, "TYPING_EVERY_S", 0.01, raising=False)
    return m


def test_a_proof_comment_leaves_no_pulse(env, monkeypatch):  # noqa: F811
    shown, left, real = record(env.m), [], gm.GateSession.handle_inbound

    async def watched(self, *a, **kw):
        try:
            return await real(self, *a, **kw)
        finally:
            await asyncio.sleep(0.02)
            left.extend(pulses())
    monkeypatch.setattr(gm.GateSession, "handle_inbound", watched)
    comment_tapped(env)
    assert shown == []                      # waiting for his words is not typing
    out = say(env, SENTENCE)
    assert out[0][1].startswith("Saved")
    assert left == []


def test_a_group_run_types_in_the_group_only(setup):  # noqa: F811
    m, _ = setup
    m.approver_telegram_id = OWNER
    shown = record(m)

    async def go():
        session_in(m, OWNER, direct())
        await m.get(f"tg:{GROUP}").handle_inbound("Write three taglines", "telegram", group(), raise_errors=True)
        await wait_for(lambda: 1 in m.executor.started)
        await asyncio.sleep(0.02)
        assert pulses()
        await finish(m)
        await asyncio.sleep(0.02)
        assert pulses() == []
    asyncio.run(go())
    assert shown and set(shown) == {GROUP}


def test_the_sessions_own_chat_wins_over_other_routing_details(manager):
    shown = record(manager)

    async def go():
        s = session_in(manager, GROUP, direct())
        s.typing_start()
        await asyncio.sleep(0.02)
        s.typing_stop()
    asyncio.run(go())
    assert set(shown) == {GROUP}


def test_a_pulse_nobody_stops_ends_at_the_cap(manager, monkeypatch):
    assert gm.GateSession.TYPING_CAP_S == 90
    monkeypatch.setattr(gm.GateSession, "TYPING_CAP_S", 0.05, raising=False)
    record(manager)

    async def go():
        session_in(manager, OWNER, direct()).typing_start()
        assert pulses()
        await asyncio.sleep(0.15)
        assert pulses() == []
    asyncio.run(go())


def test_a_fresh_start_moves_the_cap(manager, monkeypatch):
    monkeypatch.setattr(gm.GateSession, "TYPING_CAP_S", 0.1)
    record(manager)

    async def go():
        s = session_in(manager, OWNER, direct())
        for _ in range(4):
            s.typing_start()
            await asyncio.sleep(0.05)
        assert len(pulses()) == 1
        await asyncio.sleep(0.2)
        assert pulses() == []
    asyncio.run(go())


def test_a_pulse_whose_cancel_was_lost_ends_itself(manager):
    async def swallows(chat_id, mode, meta):
        try:
            await asyncio.sleep(0.03)
        except asyncio.CancelledError:
            pass
    manager.typing_fn = swallows

    async def go():
        s = session_in(manager, OWNER, direct())
        s.typing_start()
        await asyncio.sleep(0.01)
        s.typing_stop()
        await asyncio.sleep(0.1)
        assert pulses() == []
    asyncio.run(go())


def test_an_error_in_the_turn_stops_typing(manager, monkeypatch):
    record(manager)

    async def broken(self, *a, **kw):
        assert pulses()
        raise RuntimeError("broken")
    monkeypatch.setattr(gm.GateSession, "_inbound_chain", broken)

    async def go():
        with pytest.raises(RuntimeError):
            await manager.get(f"tg:{OWNER}").handle_inbound("hello there", "telegram", direct(), raise_errors=True)
        await asyncio.sleep(0.02)
        assert pulses() == []
    asyncio.run(go())


def test_an_error_in_the_run_stops_typing(setup):  # noqa: F811
    m, _ = setup
    m.approver_telegram_id = OWNER
    record(m)
    ran = []

    async def broken(req, **kw):
        ran.append(len(pulses()))
        raise RuntimeError("broken")
    m.executor.run = broken

    async def go():
        await m.get(f"tg:{OWNER}").handle_inbound("Look up the venue", "telegram", direct(), raise_errors=True)
        for _ in range(400):                # his own run starts after a short wait of its own
            if ran and not m._run_tasks:
                break
            await asyncio.sleep(0.01)
        assert ran and ran[0] == 1 and not m._run_tasks
        await asyncio.sleep(0.05)
        assert pulses() == []
    asyncio.run(go())


@pytest.mark.parametrize("extra", [{"feed_source": "calendar"}, {}])
def test_background_work_never_types(setup, extra):  # noqa: F811
    m, _ = setup
    shown = record(m)

    ran = []

    async def run(req, **kw):
        ran.append(req.id)
        return {"ok": True, "summary": "nothing new", "raw": "nothing new", "tool_calls": []}
    m.executor.run = run

    async def go():
        session_in(m, OWNER, direct())
        task = m.store.create_task("Check")
        req = m.store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="", mode="telegram",
                                     subject="", original_message="check", summary="Check", scopes=["web"],
                                     prompt="check", state="approved", task_id=task["id"],
                                     **({} if extra else {"schedule_id": 5}))
        if extra:
            m.store.set_state(req.id, "approved", status=extra)
        await m.execute(m.store.get_request(req.id))
        assert ran == [req.id]
        await asyncio.sleep(0.02)
        assert pulses() == []
    asyncio.run(go())
    assert shown == []
