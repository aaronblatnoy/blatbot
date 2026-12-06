"""The chat's recent messages must never make a reply late: files already kept are not fetched
again, files never hold the text, and a failing account read falls back to Blatbot's own record."""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import chatfiles, filestore, media
from inkbox_claude.gate import tgread
from inkbox_claude.gate.manager import GateSession

CHAT = "-5275613007"
NOW = time.time()
ROWS = [
    {"id": 12, "at": NOW - 30, "name": "Stanley", "is_bot": False, "username": "", "text": "see the plan", "media": ""},
    {"id": 11, "at": NOW - 60, "name": "Stanley", "is_bot": False, "username": "", "text": "",
     "media": "file", "file_name": "plan.txt", "size": 12},
    {"id": 10, "at": NOW - 90, "name": "Aaron", "is_bot": False, "username": "", "text": "hello", "media": ""},
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("TELEGRAM_LEDGER", "LEDGER_FILES", "FILE_STORE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("INKBOX_CLAUDE_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(chatfiles, "MEDIA_DIR", tmp_path / "media" / "telegram")
    for d in (chatfiles._mem, chatfiles._filling, chatfiles._gave_up):
        d.clear()
    monkeypatch.setattr(chatfiles, "_account_lock", None)
    calls = SimpleNamespace(text=0, files=0, fail=False)

    async def fake_run(self, script, args, timeout=None):
        if calls.fail:
            raise tgread.ReaderError("the Telegram reader is unavailable: boom")
        if script is chatfiles._CONTEXT_SCRIPT:
            calls.text += 1
            return {"messages": [dict(r) for r in ROWS]}
        calls.files += 1
        out = []
        for mid in args["ids"]:
            p = tmp_path / f"dl{mid}.txt"
            p.write_bytes(b"quarterly plan")
            out.append({"id": mid, "path": str(p)})
        return {"files": out}

    monkeypatch.setattr(tgread.SubprocessTransport, "_run", fake_run)

    async def read_bytes(name, data):
        return "the plan reads: quarterly"
    monkeypatch.setattr(chatfiles, "read_bytes", read_bytes)
    return calls


def _chat(store=None):
    return chatfiles.recent_chat(CHAT, is_group=True, store=store, before=NOW)


def test_repeat_call_downloads_nothing_even_after_a_restart(env):
    async def go():
        first = await _chat()
        assert "the plan reads: quarterly" in first and "see the plan" in first
        assert env.files == 1
        again = await _chat()
        assert env.files == 1 and "plan.txt" in again
        # a restart: nothing in memory, the store alone remembers
        for d in (chatfiles._mem, chatfiles._filling, chatfiles._gave_up):
            d.clear()
        await asyncio.sleep(0.05)
        after = await _chat()
        assert env.files == 1, "a kept file must not be fetched again"
        assert "plan.txt" in after
    asyncio.run(go())
    assert [e["message_id"] for e in filestore.load_index().values()] == ["11"]


def test_slow_file_read_does_not_delay_the_messages(env, monkeypatch):
    monkeypatch.setattr(chatfiles, "FILES_WAIT_S", 0.3)

    async def slow(name, data):
        await asyncio.sleep(5)
        return "late text"
    monkeypatch.setattr(chatfiles, "read_bytes", slow)

    async def go():
        t = time.monotonic()
        out = await _chat()
        took = time.monotonic() - t
        assert took < 2, took
        assert "see the plan" in out and "hello" in out
        assert "plan.txt" in out and "not read yet" in out
        for task in list(chatfiles._filling.values()):
            task.cancel()
    asyncio.run(go())


def test_account_read_failure_falls_back_to_the_record_fast(env, caplog):
    env.fail = True
    store = SimpleNamespace(history=lambda key, n: [
        {"kind": "inbound", "text": "[telegram group: x | from: Stanley] ping", "created_at": NOW - 20}])

    async def go():
        t = time.monotonic()
        with caplog.at_level(logging.WARNING):
            out = await _chat(store)
        assert time.monotonic() - t < 2
        assert "Stanley: ping" in out
    asyncio.run(go())
    assert any("boom" in r.getMessage() for r in caplog.records)


def test_a_timeout_is_logged_with_its_reason(monkeypatch, caplog):
    import inkbox_claude.gate.manager as mgr
    monkeypatch.setattr(mgr, "CHAT_CONTEXT_TIMEOUT_S", 0.1)

    async def never(*a, **k):
        await asyncio.sleep(30)
    monkeypatch.setattr(chatfiles, "recent_chat", never)
    s = GateSession.__new__(GateSession)
    s.chat_id = "tg:-5275613007"
    s.m = SimpleNamespace(store=None)
    with caplog.at_level(logging.WARNING):
        asyncio.run(s._read_chat_context({"_context_chat": {"chat_id": CHAT, "is_group": True}}))
    assert s.chat_context == ""
    assert any("timed out after 0.1 s" in r.getMessage() for r in caplog.records)


def test_a_file_the_store_already_holds_under_another_message_id_is_fetched_once(env):
    """The store keeps one entry per file content and chat, under the message id it met it with first
    (the Bot API's, not the account's), so the account's id is recorded and never fetched again."""
    filestore.keep_bytes(b"quarterly plan", original_name="plan.txt", channel="telegram", chat_id=f"tg:{CHAT}",
                         message_id="777")

    async def go():
        await _chat()
        for task in list(chatfiles._filling.values()):
            await task
        assert env.files == 1
        for d in (chatfiles._mem, chatfiles._filling, chatfiles._gave_up):
            d.clear()
        out = await _chat()
        assert env.files == 1 and "plan.txt" in out
    asyncio.run(go())
