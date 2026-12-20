"""The owner, 2026-12-20: wherever the question is from, that is where the answer goes, unless told otherwise.
A real manager on a throwaway store; the channel is a recording stub, nothing is sent. Names are made up."""
from __future__ import annotations

import pytest

from inkbox_claude.gate.manager import CONSOLE_CHAT
from tests.test_owner_channel import OWNER_TG, TG, build, where

PHONE = "15550001111"
WA = "wa:thread-1"


def asked(m, chat, mode, sender, text="what is the status of the launch?"):
    m.store.set_thread(chat, "idle", mode=mode, meta={"sender": sender, "_console_owner": mode == "console"})
    inbound = m.store.add_message(chat, "inbound", text, mode)
    tid = m.store.create_task("Launch status", [])["id"]
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name="Sam Owner", mode=mode, subject="",
                                 original_message=text, summary=text, scopes=[], prompt=text, state="running",
                                 task_id=tid)
    with m.store._lock:
        m.store._db.execute("UPDATE requests SET inbound_id=? WHERE id=?", (inbound, req.id))
        m.store._db.commit()
    return m.store.get_request(req.id)


@pytest.mark.asyncio
async def test_a_question_typed_in_the_console_is_answered_in_the_console(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = asked(m, CONSOLE_CHAT, "console", CONSOLE_CHAT)
    await m.send_to_approver("The launch is on track.", about=req)
    assert where(channel) == [(CONSOLE_CHAT, "console")]


@pytest.mark.asyncio
async def test_a_question_on_any_other_surface_of_his_is_answered_there(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    m.approver_phone = PHONE
    req = asked(m, WA, "whatsapp", PHONE)
    await m.send_to_approver("The launch is on track.", about=req)
    assert where(channel) == [(WA, "whatsapp")]


@pytest.mark.asyncio
async def test_told_otherwise_it_goes_where_it_was_told(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = asked(m, CONSOLE_CHAT, "console", CONSOLE_CHAT)
    await m.send_to_approver("The launch is on track.", about=req, channel="telegram")
    await m.send_to_approver("A goal changed.", about=req, unprompted=True)
    assert where(channel) == [(TG, "telegram"), (TG, "telegram")]


@pytest.mark.asyncio
async def test_someone_elses_message_on_that_surface_is_not_his_question(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    m.approver_phone = PHONE
    req = asked(m, WA, "whatsapp", "15559998888")
    await m.send_to_approver("Robin asked about the launch.", about=req)
    assert where(channel) == [(TG, "telegram")]
    assert OWNER_TG


def test_a_runs_own_message_to_him_goes_where_he_asked_and_only_there(tmp_path, monkeypatch):
    from inkbox_claude.gate import outcomes
    m, _ = build(tmp_path, monkeypatch)
    req = asked(m, CONSOLE_CHAT, "console", CONSOLE_CHAT)
    for dest in (outcomes._to_requester(m, req, None), outcomes._to_owner(m, req, None)):
        assert (dest["target"], dest["mode"], dest["owner"]) == (CONSOLE_CHAT, "console", True)
    assert outcomes._to_owner(m, req, "telegram")["mode"] == "telegram"     # told otherwise
