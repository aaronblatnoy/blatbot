"""A message to the owner that Telegram could not take because it could not be reached is tried
again on Telegram, where a card's buttons work, before it moves to iMessage (manager._deliver_outbox).

2026-12-17: one connection error moved an approval card to iMessage. Now a connection-level failure
(connect error, timeout, 5xx, "retry after") is retried up to 4 times over about 20 seconds; only
then does the iMessage fallback happen, with one line saying why, and the card is sent on Telegram
too, once, when a later send there works. A refusal no retry can fix falls back at once, as before.
"""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import manager as gm

OWNER_TG = "6755550123"


class Channel:
    """The gateway's send: Telegram fails the way the test says, iMessage always works."""

    def __init__(self):
        self.failures = []          # exceptions to raise on the next Telegram sends, in order
        self.sends = []

    async def __call__(self, target, text, mode, meta):
        self.sends.append((target, text, mode, dict(meta or {})))
        if mode == "telegram" and self.failures:
            raise self.failures.pop(0)
        return {"message_id": f"tg:{OWNER_TG}:{len(self.sends)}"} if mode == "telegram" else {}

    def on(self, mode):
        return [s for s in self.sends if s[2] == mode]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    channel = Channel()
    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id="conv-owner")
    m = gm.GateSessionManager(cfg=cfg, send_fn=channel, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.approver_telegram_id = OWNER_TG
    m.store.set_thread(f"tg:{OWNER_TG}", "idle", "telegram", {"telegram_chat_id": OWNER_TG,
                                                             "conversation_kind": "direct"})
    waits = []

    async def fake_sleep(seconds):
        waits.append(float(seconds))

    m._outbox_sleep = fake_sleep
    task = m.store.create_task("Book the boardroom")
    req = m.store.create_request(chat_id="tg:-300", sender="telegram:777", sender_name="Sam Lowe", mode="telegram",
                                 subject="", original_message="book the boardroom", summary="Book the boardroom",
                                 scopes=["web"], prompt="book it", state="pending", task_id=task["id"])
    return SimpleNamespace(m=m, channel=channel, waits=waits, req=req)


async def card(t):
    rid = t.req.id
    await t.m.send_to_approver("Book the boardroom for Sam Lowe", kind="approval",
                               buttons=[[{"text": "Go", "callback_data": f"ask:{rid}:yes"}]],
                               extra_meta={"ask_request_id": rid, "card_for": f"#{rid}"})


def test_one_connection_error_then_success_stays_on_telegram(setup):
    t = setup
    t.channel.failures = [httpx.ConnectError("")]
    asyncio.run(card(t))
    assert len(t.channel.on("telegram")) == 2
    assert t.channel.on("imessage") == []
    assert t.waits == [gm.TELEGRAM_RETRY_WAITS[0]]


def test_four_failures_fall_back_with_the_line_and_the_card_comes_back_on_telegram(setup):
    t = setup

    async def go():
        t.channel.failures = [httpx.ConnectError(""), httpx.ReadTimeout(""),
                              RuntimeError("telegram sendMessage failed (502): Bad Gateway"), httpx.ConnectError("")]
        await card(t)
        assert len(t.channel.on("telegram")) == 4
        fallback, = t.channel.on("imessage")
        assert fallback[1].endswith(gm.TELEGRAM_UNREACHABLE_LINE)
        assert t.waits == list(gm.TELEGRAM_RETRY_WAITS) and sum(t.waits) <= 20
        # Telegram works again: the next send there goes, and the card follows it, once, with its buttons.
        await t.m.send_to_approver("Your flight is confirmed", kind="notice")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if len(t.channel.on("telegram")) >= 6:
                break
        resent = [s for s in t.channel.on("telegram") if s[3].get("_delivered_on") == "imessage"]
        assert len(resent) == 1
        assert resent[0][3]["telegram_buttons"] and "_fallback" not in resent[0][3]
        await t.m.send_to_approver("Another note", kind="notice")
        await asyncio.sleep(0.05)
        assert len([s for s in t.channel.on("telegram") if s[3].get("_delivered_on")]) == 1
        assert len(t.channel.on("imessage")) == 1
    asyncio.run(go())


def test_a_bad_request_falls_back_at_once(setup):
    t = setup
    t.channel.failures = [RuntimeError("telegram sendMessage failed (400): Bad Request: chat not found")]
    asyncio.run(card(t))
    assert len(t.channel.on("telegram")) == 1
    fallback, = t.channel.on("imessage")
    assert gm.TELEGRAM_UNREACHABLE_LINE not in fallback[1]
    assert t.waits == []


def test_retry_after_is_honoured(setup):
    t = setup
    t.channel.failures = [RuntimeError("telegram sendMessage failed (429): Too Many Requests: retry after 9")]
    asyncio.run(card(t))
    assert len(t.channel.on("telegram")) == 2 and t.channel.on("imessage") == []
    assert t.waits == [9.0]
