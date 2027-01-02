"""Which of the owner's chats a message to him goes to (gate/ownerroute.py).

What it sends him on its own goes to UPDATES_CHANNEL (Telegram by default), asks follow it unless
ASKS_CHANNEL is set, a reply to what he just said goes back where he said it, a call's follow-up
stays on iMessage, a send Telegram refuses goes once on iMessage and never on both, nothing is
repeated across the two chats (restarts included), and the two chats are one conversation for the
next turn. A real manager and a throwaway store; the channel is a recording stub, so nothing is
sent anywhere. Fictional ids only."""
from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import chatfiles, telegram
from inkbox_claude.gate import accesscmd, outcomes, ownerroute, referent, settings
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_gate import APPROVER_CONV, FakeExecutor, FakeRouter, approver_meta

OWNER_TG = "700100"
TG = f"tg:{OWNER_TG}"
IM = f"imessage:{APPROVER_CONV}"


class Channel:
    """The gateway's send_fn: records every delivery; a target in `refuse` raises."""

    def __init__(self):
        self.sent = []
        self.refuse = {}
        self.n = 0

    async def __call__(self, target, text, mode, meta):
        if target in self.refuse:
            raise self.refuse[target]
        self.n += 1
        self.sent.append((target, text, mode, dict(meta or {})))
        if mode == "telegram":
            return {"id": f"{target}:{100 + self.n}"}
        return {"id": f"im-{self.n}"}


def build(tmp_path, monkeypatch, *, conv=APPROVER_CONV, tg_chat=True, path="gate.db"):
    monkeypatch.setenv("GATE_APPROVER_TELEGRAM_ID", OWNER_TG)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    channel = Channel()
    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=conv)
    m = gm.GateSessionManager(cfg=cfg, send_fn=channel, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / path), exec_cwd=str(tmp_path))
    m.router = FakeRouter()
    m.executor = FakeExecutor()
    if tg_chat:
        m.store.set_thread(TG, "idle", mode="telegram", meta={"telegram_chat_id": OWNER_TG,
                                                              "telegram_user_id": OWNER_TG})
    settings.invalidate()
    return m, channel


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    for name in ("UPDATES_CHANNEL", "ASKS_CHANNEL"):
        monkeypatch.delenv(name, raising=False)
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def where(channel):
    return [(t, mode) for t, _, mode, _ in channel.sent]


def pending_request(m, text="send the notes"):
    tid = m.store.create_task("Notes", [])["id"]
    return m.store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin", mode="imessage",
                                  subject="", original_message=text, summary=text, scopes=[], prompt="p",
                                  state="pending", task_id=tid)


# --- every kind of automatic message, by the setting ------------------------------------------

AUTOMATIC = ["notice", "proactive", "schedule", "late_result", "reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("setting,expect", [(None, "telegram"), ("telegram", "telegram"), ("imessage", "imessage")])
async def test_each_automatic_kind_goes_to_the_updates_channel(tmp_path, monkeypatch, setting, expect):
    if setting:
        monkeypatch.setenv("UPDATES_CHANNEL", setting)
    m, channel = build(tmp_path, monkeypatch)
    for i, kind in enumerate(AUTOMATIC):
        await m.send_to_approver(f"Update {i} ({kind}).", kind=kind)
    assert [mode for _, mode in where(channel)] == [expect] * len(AUTOMATIC)
    assert {t for t, _ in where(channel)} == {TG if expect == "telegram" else IM}
    await m.close_all()


@pytest.mark.asyncio
async def test_without_a_telegram_chat_updates_stay_on_imessage(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch, tg_chat=False)
    await m.send_to_approver("A feed notice.", kind="notice")
    assert where(channel) == [(IM, "imessage")]
    await m.close_all()


@pytest.mark.asyncio
async def test_a_notice_is_silent_on_telegram_and_an_ask_is_not(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    await m.send_to_approver("How someone's request went.", kind="notice")
    await m.send_to_approver("Something worth your time.", kind="proactive")
    await m.send_to_approver(f"text → Riley\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    silent = [bool(meta.get("telegram_silent")) for _, _, _, meta in channel.sent]
    assert silent == [True, False, False]
    await m.close_all()


def test_telegram_send_passes_disable_notification(monkeypatch):
    calls = []

    async def fake_call(method, payload, timeout=20.0):
        calls.append((method, dict(payload)))
        return {"message_id": 9}

    monkeypatch.setattr(telegram, "_call", fake_call)
    asyncio.run(telegram.send_message("700100", "quiet one", silent=True))
    asyncio.run(telegram.send_message("700100", "loud one"))
    assert calls[0][1].get("disable_notification") is True
    assert "disable_notification" not in calls[1][1]


# --- asks follow the setting unless ASKS_CHANNEL says otherwise -------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("asks,updates,expect", [
    (None, None, "telegram"), (None, "imessage", "imessage"), ("same", "imessage", "imessage"),
    ("telegram", "imessage", "telegram"), ("imessage", "telegram", "imessage")])
async def test_asks_follow_updates_unless_asks_channel_is_set(tmp_path, monkeypatch, asks, updates, expect):
    if asks:
        monkeypatch.setenv("ASKS_CHANNEL", asks)
    if updates:
        monkeypatch.setenv("UPDATES_CHANNEL", updates)
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    await m.send_to_approver(f"text → Riley\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    (target, text, mode, meta), = channel.sent
    assert mode == expect
    if expect == "telegram":
        assert meta["telegram_buttons"] and not re.search(r"(?m)^#\d+", text)
    else:
        assert "telegram_buttons" not in meta and not re.search(r"(?m)^#\d+ yes", text)
    await m.close_all()


# --- a reply goes back where he wrote ---------------------------------------------------------

@pytest.mark.asyncio
async def test_a_reply_goes_back_on_the_channel_he_wrote_on(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)                  # updates: Telegram
    token = ownerroute.begin_turn("imessage")
    try:
        await m.send_to_approver("Here is what you asked for.")
        req = pending_request(m)
        # An ask inside his turn still goes to the asks channel, never two places.
        await m.send_to_approver(f"x → y\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    finally:
        ownerroute.end_turn(token)
    await m.send_to_approver("Something it noticed on its own.", kind="notice")
    assert where(channel) == [(IM, "imessage"), (TG, "telegram"), (TG, "telegram")]
    await m.close_all()


@pytest.mark.asyncio
async def test_a_telegram_reply_stays_on_telegram_when_updates_are_on_imessage(tmp_path, monkeypatch):
    monkeypatch.setenv("UPDATES_CHANNEL", "imessage")
    m, channel = build(tmp_path, monkeypatch)
    token = ownerroute.begin_turn("telegram")
    try:
        await m.send_to_approver("Answer to your Telegram message.")
    finally:
        ownerroute.end_turn(token)
    assert where(channel) == [(TG, "telegram")]
    await m.close_all()


def test_a_turn_older_than_the_window_is_no_longer_a_reply(monkeypatch):
    token = ownerroute.begin_turn("imessage")
    try:
        assert ownerroute.reply_channel() == "imessage"
        ownerroute.OWNER_TURN.get()["at"] = time.time() - ownerroute.REPLY_WINDOW_S - 5
        assert ownerroute.reply_channel() == ""
    finally:
        ownerroute.end_turn(token)
    assert ownerroute.reply_channel() == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["imessage", "telegram"])
async def test_an_owner_command_is_answered_on_the_channel_it_came_in_on(tmp_path, monkeypatch, surface):
    # Updates go to the other channel, so only the reply rule can put the answer here.
    monkeypatch.setenv("UPDATES_CHANNEL", "telegram" if surface == "imessage" else "imessage")
    m, channel = build(tmp_path, monkeypatch)
    if surface == "imessage":
        await m.get("robin").handle_inbound("prepared", "imessage", approver_meta())
    else:
        await m.get(TG).handle_inbound("prepared", "telegram", {"telegram_chat_id": OWNER_TG,
                                                                "telegram_user_id": OWNER_TG})
    answers = [(t, mode) for t, text, mode, _ in channel.sent if text == "No prepared asks waiting."]
    assert answers == [(IM if surface == "imessage" else TG, surface)]
    assert ownerroute.reply_channel() == ""            # the turn is over; nothing leaks
    await m.close_all()


@pytest.mark.asyncio
async def test_a_call_follow_up_stays_on_imessage(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver("The answer from your call.", channel="imessage")
    assert where(channel) == [(IM, "imessage")]
    await m.close_all()


# --- Sidekick: Telegram only, nothing changes ------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "imessage"])
async def test_a_telegram_only_instance_always_uses_telegram(tmp_path, monkeypatch, setting):
    if setting:
        monkeypatch.setenv("UPDATES_CHANNEL", setting)
        monkeypatch.setenv("ASKS_CHANNEL", setting)
    m, channel = build(tmp_path, monkeypatch, conv="")
    req = pending_request(m)
    await m.send_to_approver("A feed notice.", kind="proactive")
    await m.send_to_approver(f"x → y\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    token = ownerroute.begin_turn("telegram")
    try:
        await m.send_to_approver("A reply.")
    finally:
        ownerroute.end_turn(token)
    assert [mode for _, mode in where(channel)] == ["telegram"] * 3
    assert not any("_fallback" in meta for *_, meta in channel.sent)
    await m.close_all()


# --- delivered once: fallback, and never twice -----------------------------------------------

@pytest.mark.asyncio
async def test_a_message_telegram_refuses_goes_once_on_imessage(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    channel.refuse[TG] = RuntimeError("Telegram sendMessage failed (400): Bad Request: chat not found")
    req = pending_request(m)
    await m.send_to_approver("A feed notice.", kind="proactive")
    await m.send_to_approver(f"text → Riley\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    assert [(t, mode) for t, _, mode, _ in channel.sent] == [(IM, "imessage"), (IM, "imessage")]
    # The ask arrives in its iMessage form with no printed id and no buttons.
    assert not re.search(r"(?m)^#\d+ yes", channel.sent[1][1]) and "telegram_buttons" not in channel.sent[1][3]
    with m.store._lock:
        rows = [dict(r) for r in m.store._db.execute("SELECT target,status,last_error FROM outbox ORDER BY id")]
    assert [(r["target"], r["status"]) for r in rows] == [(TG, "failed"), (IM, "sent"), (TG, "failed"), (IM, "sent")]
    assert "sent on iMessage instead" in rows[0]["last_error"]
    # The dispatcher never sends either again.
    m._outbox_wake.set()
    await asyncio.sleep(0.05)
    assert len(channel.sent) == 2
    # Written down as what actually happened: on iMessage, in his one record.
    modes = [h["mode"] for h in m.store.history(OWNER_THREAD) if h["kind"] == "outbound"]
    assert modes == ["imessage", "imessage"]
    await m.close_all()


@pytest.mark.asyncio
async def test_a_passing_telegram_outage_is_retried_there_not_sent_twice(tmp_path, monkeypatch):
    # 2026-12-17: tried again on Telegram within about 20 seconds (manager.TELEGRAM_RETRY_WAITS), never moved to
    # iMessage by one failure; before, it was queued for a later retry and his caller saw the error.
    m, channel = build(tmp_path, monkeypatch)
    channel.refuse[TG] = TimeoutError("timed out")
    waits = []

    async def outage_passes(seconds):
        waits.append(seconds)
        channel.refuse.pop(TG, None)
    m._outbox_sleep = outage_passes
    await m.send_to_approver("A feed notice.", kind="proactive")
    assert where(channel) == [(TG, "telegram")]       # once, on Telegram; nothing on iMessage
    assert waits == [gm.TELEGRAM_RETRY_WAITS[0]]
    with m.store._lock:
        rows = [dict(r) for r in m.store._db.execute("SELECT target,status FROM outbox ORDER BY id")]
    assert rows == [{"target": TG, "status": "sent"}]
    await m.close_all()


@pytest.mark.asyncio
async def test_a_notice_delivered_on_one_chat_is_not_repeated_on_the_other(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver("Coolify reports two unhealthy services.", kind="notice")
    monkeypatch.setenv("UPDATES_CHANNEL", "imessage")
    settings.invalidate()
    await m.send_to_approver("Coolify reports two unhealthy services.", kind="notice")
    assert where(channel) == [(TG, "telegram")]
    await m.close_all()
    # After a restart: the outbox is on disk, so the same notice is still not sent again.
    m2, channel2 = build(tmp_path, monkeypatch)
    await m2.send_to_approver("Coolify reports two unhealthy services.", kind="notice")
    assert channel2.sent == []
    await m2.close_all()


# --- one conversation across both chats -------------------------------------------------------

@pytest.mark.asyncio
async def test_a_telegram_notice_is_in_the_record_the_next_turn_reads(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver("Reed replied about the CRM export.", kind="proactive")
    hist = m.store.history(OWNER_THREAD)
    assert [(h["kind"], h["mode"], h["text"]) for h in hist] == [
        ("outbound", "telegram", "Reed replied about the CRM export")], "its words, without the marks it was sent with"
    assert m.store.history(TG) == []
    # His iMessage turn reads that record (session.record_id), so the notice is in its view.
    s = m.get("robin")
    s.mode, s.reply_meta = "imessage", approver_meta()
    assert s.record_id == OWNER_THREAD
    await m.close_all()


@pytest.mark.asyncio
async def test_an_imessage_message_is_in_the_telegram_chat_context(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    token = ownerroute.begin_turn("imessage")
    try:
        await m.send_to_approver("The draft is in your Drafts folder.")
    finally:
        ownerroute.end_turn(token)
    m.store.add_message(OWNER_THREAD, "inbound", "send it", "telegram")
    text = await chatfiles.recent_chat(OWNER_TG, is_group=False, store=m.store, record=OWNER_THREAD)
    assert "[iMessage] Blatbot: The draft is in your Drafts folder." in text
    assert "[Telegram] send it" in text
    await m.close_all()


@pytest.mark.asyncio
async def test_a_bare_yes_only_answers_the_card_in_its_own_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    await m.send_to_approver(f"text → Riley\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    assert where(channel) == [(TG, "telegram")]
    im_session = m.get("robin")
    im_session.mode, im_session.reply_meta = "imessage", approver_meta()
    tg_session = m.get(TG)
    tg_session.mode, tg_session.reply_meta = "telegram", {"telegram_chat_id": OWNER_TG, "telegram_user_id": OWNER_TG}
    assert m._approval_just_asked(im_session) is None
    assert m._approval_just_asked(tg_session).id == req.id
    for s in (im_session, tg_session):
        assert referent.newest_cards(m, referent.chat_target(m, s)) == [req.id]
    # Anything said after the card (on either chat) means the card is no longer the last thing.
    token = ownerroute.begin_turn("imessage")
    try:
        await m.send_to_approver("Something else.")
    finally:
        ownerroute.end_turn(token)
    assert m._approval_just_asked(tg_session).id == req.id
    await m.close_all()


@pytest.mark.asyncio
async def test_a_tap_and_an_inline_reply_still_find_their_ask(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    await m.send_to_approver(f"text → Riley\n\nHi.\n\n#{req.id} yes / no", kind="approval", ask=req.id)
    provider = m.store.newest_card(req.id)["provider_message_id"]
    assert provider.startswith(f"tg:{OWNER_TG}:")
    assert m.ask_pointed_at({"reply_to_message_id": provider}) == {"request": req.id}
    await m.close_all()


# --- runs that message him, and schedule reports ------------------------------------------------

@pytest.mark.asyncio
async def test_a_run_nobody_asked_for_messages_him_on_the_updates_channel(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    tid = m.store.create_task("Feed", [])["id"]
    feed = m.store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin", mode="imessage",
                                  subject="", original_message="feed", summary="Feed: mail", scopes=[],
                                  prompt="p", state="approved", task_id=tid)
    m.store.set_state(feed.id, "approved", status={"feed_source": "mail"})
    feed = m.store.get_request(feed.id)
    assert outcomes._to_owner(m, feed, None)["target"] == TG
    inbound = m.store.add_message(OWNER_THREAD, "inbound", "what's on my calendar", "imessage")
    asked = m.store.create_request(chat_id=APPROVER_CONV, sender="Robin", sender_name="Robin", mode="imessage",
                                   subject="", original_message="what's on my calendar", summary="calendar",
                                   scopes=[], prompt="p", state="approved", task_id=tid, inbound_id=inbound)
    monkeypatch.setattr(m, "_is_owner_request", lambda r: True)
    assert outcomes._to_owner(m, asked, None)["target"] == IM      # his own question: answered where asked
    assert outcomes._to_owner(m, feed, "imessage")["target"] == IM  # a surface he named still wins
    await m.close_all()


@pytest.mark.asyncio
async def test_a_schedule_report_from_his_own_chat_goes_to_the_updates_channel(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    import json
    sched = SimpleNamespace(id=4, chat_id=OWNER_THREAD, origin_mode="imessage",
                            origin_chat_id=json.dumps({"chat_id": APPROVER_CONV, "meta": approver_meta()}))
    await m.send_schedule_notice(sched, "Weekly summary: nothing new.")
    group = SimpleNamespace(id=5, chat_id="tg:-100777", origin_mode="telegram",
                            origin_chat_id=json.dumps({"chat_id": "tg:-100777", "meta": {
                                "telegram_chat_id": "-100777", "conversation_kind": "group",
                                "group_title": "Book Club"}}))
    await m.send_schedule_notice(group, "Reading for Thursday: chapter 4.")
    assert where(channel) == [(TG, "telegram"), ("tg:-100777", "telegram")]
    await m.close_all()


# --- a progress note that moves on is updated in place ------------------------------------------

@pytest.mark.asyncio
async def test_a_later_result_replaces_its_progress_note_in_place(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    edits = []

    async def edit_message(chat_id, message_id, text):
        edits.append((str(chat_id), str(message_id), text))

    monkeypatch.setattr(telegram, "edit_message", edit_message)
    await m.send_to_approver("Still working for Riley, all good", kind="notice", update_key="result:7")
    await m.send_to_approver("Finished late for Riley", kind="late_result", update_key="result:7")
    assert len(channel.sent) == 1 and [(c, i, telegram.visible(t)) for c, i, t in edits] == [
        (OWNER_TG, "101", "Finished late for Riley")]
    assert [h["text"] for h in m.store.history(OWNER_THREAD)] == [
        "Still working for Riley, all good", "Finished late for Riley"]
    # Something said in between: the result is a new message, not an edit far up the chat.
    await m.send_to_approver("Still working for Casey, all good", kind="notice", update_key="result:8")
    await m.send_to_approver("A feed notice.", kind="proactive")
    await m.send_to_approver("Finished late for Casey", kind="late_result", update_key="result:8")
    assert len(edits) == 1 and channel.sent[-1][1] == "Finished late for Casey"
    await m.close_all()


# --- changed from chat, in plain words ------------------------------------------------------------

@pytest.mark.parametrize("text,setting,value", [
    ("send updates to imessage", "UPDATES_CHANNEL", "imessage"),
    ("send my notifications on telegram", "UPDATES_CHANNEL", "telegram"),
    ("put automatic messages on iMessage instead", "UPDATES_CHANNEL", "imessage"),
    ("updates should go to telegram", "UPDATES_CHANNEL", "telegram"),
    ("use imessage for notifications", "UPDATES_CHANNEL", "imessage"),
    ("send asks to imessage", "ASKS_CHANNEL", "imessage"),
    ("approvals on telegram", "ASKS_CHANNEL", "telegram"),
])
def test_where_updates_arrive_is_changed_in_plain_words(tmp_path, text, setting, value):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "words.db"))
    settings.bind(store)
    settings.invalidate()
    cmd = accesscmd.match(text, store)
    assert cmd and cmd["action"] == "set_setting" and cmd["setting"] == setting and cmd["value"] == value
    reply = accesscmd.handle(store, SimpleNamespace(**{k: cmd.get(k) for k in (
        "action", "person", "role", "abilities", "chat", "mode", "setting", "value")}))
    assert settings.get(setting) == value
    assert ("Telegram" if value == "telegram" else "iMessage") in reply


@pytest.mark.parametrize("text", ["send it to telegram", "what updates do you have", "send me the notes on imessage"])
def test_ordinary_talk_is_not_taken_for_a_channel_change(tmp_path, text):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "talk.db"))
    cmd = accesscmd.match(text, store)
    assert not cmd or cmd.get("setting") not in ("UPDATES_CHANNEL", "ASKS_CHANNEL")


def test_where_do_updates_go_reads_the_setting(tmp_path, monkeypatch):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "show.db"))
    settings.bind(store)
    settings.invalidate()
    cmd = accesscmd.match("where do my updates go?", store)
    assert cmd["action"] == "show_setting" and cmd["setting"] == "UPDATES_CHANNEL"
    assert accesscmd.show_setting(cmd["setting"]) == "Where updates arrive: Telegram."


# --- meeting links follow the updates channel ---------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("updates,expect", [(None, "telegram"), ("imessage", "imessage")])
async def test_a_meeting_link_goes_where_updates_go_not_where_asks_go(tmp_path, monkeypatch, updates, expect):
    from inkbox_claude.gate import meetlinks
    monkeypatch.setenv("ASKS_CHANNEL", "imessage" if expect == "telegram" else "telegram")
    if updates:
        monkeypatch.setenv("UPDATES_CHANNEL", updates)
    m, channel = build(tmp_path, monkeypatch)
    start = time.time() + 240
    meeting = meetlinks.Meeting(event_id="evt-1", title="Weekly sync", start=start,
                                link="https://example.zoom.us/j/12345550101", server="example-google",
                                account="owner@example.org", calendar_id="primary")
    ml = meetlinks.MeetLinks(m, reader=None, clock=lambda: start - 240)
    assert await ml.send(meeting, start - 240)
    (target, text, mode, meta), = channel.sent
    assert mode == expect and "https://example.zoom.us/j/12345550101" in text
    assert bool(meta.get("telegram_buttons")) == (expect == "telegram")
    await m.close_all()


# --- follow-ups he set in his own chat report to the updates channel -----------------------------

@pytest.mark.asyncio
async def test_a_follow_up_in_his_own_chat_reports_to_the_updates_channel(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    m.store.set_thread(APPROVER_CONV, "idle", mode="imessage", meta=approver_meta())
    m.store.set_thread("tg:-100777", "idle", mode="telegram", meta={
        "telegram_chat_id": "-100777", "conversation_kind": "group", "group_title": "Book Club"})
    original = pending_request(m)
    await m._deliver_followup_text({"chat_id": APPROVER_CONV, "requester": "Robin"}, original,
                                   "Still working on that one: the CRM export.", kind="proactive")
    await m._deliver_followup_text({"chat_id": "tg:-100777", "requester": "Robin"}, original,
                                   "Checking back: the reading list.", kind="proactive")
    assert where(channel) == [(TG, "telegram"), ("tg:-100777", "telegram")]
    # A follow-up run's report to "requester" goes there too.
    tid = m.store.create_task("Follow-up", [])["id"]
    fup = m.store.create_request(chat_id=APPROVER_CONV, sender="Robin", sender_name="Robin", mode="imessage",
                                 subject="", original_message="check back", summary="Follow-up", scopes=[],
                                 prompt="p", state="approved", task_id=tid)
    m.store.set_state(fup.id, "approved", status={"followup_id": 3})
    monkeypatch.setattr(m, "_is_owner_request", lambda r: True)
    assert outcomes._to_requester(m, m.store.get_request(fup.id), None)["target"] == TG
    await m.close_all()
