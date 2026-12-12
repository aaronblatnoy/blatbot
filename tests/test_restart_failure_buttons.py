"""A request a restart interrupted is reported with the same Try again any other failure of the owner's
carries, and the tap really runs it again (2026-12-12 04:44).

The live case: one request was running when the service restarted. Startup reported it to the owner's
private Telegram chat as "... didn't go through — interrupted by a restart." with no button. After a
restart the chat's session is rebuilt from the stored route, which keeps no Telegram user id, so the
owner's own private chat did not count as his and the failure went out bare. Groups and other people
still get no buttons: a tap is accepted in his private chat only.
"""
from __future__ import annotations

import asyncio
import json

from inkbox_claude import telegram
from inkbox_claude.gate import followbuttons
from inkbox_claude.gateway import InkboxGateway
from tests.test_followup_phrases import RecordingExecutor, _base_manager

OWNER = "42"
OTHER = "4242"


def _restarted(tmp_path):
    m, sent = _base_manager(tmp_path)
    m.approver_telegram_id = OWNER
    m.executor = RecordingExecutor()
    return m, sent


def _last_message_there(m, chat, user, *, group=False):
    """The route a real Telegram message leaves behind on its thread (as the inbound path stores it)."""
    session = m.get(chat)
    session.mode = "telegram"
    session.reply_meta = InkboxGateway._telegram_meta({
        "chat_id": chat.split(":", 1)[1], "from_id": user, "name": "Someone", "is_group": group,
        "group_title": "Team" if group else "", "message_id": 5})
    m.store.set_thread(chat, "routing", "telegram", session.reply_meta_for_store())


def _running(m, chat, user, summary="Start that build now"):
    task = m.store.create_task(summary)
    return m.store.create_request(chat_id=chat, sender=f"telegram:{user}", sender_name="Someone", mode="telegram",
                                  subject="", original_message=summary.lower(), summary=summary, scopes=[],
                                  prompt=summary, state="running", task_id=task["id"])


def _interrupted(tmp_path, chat, user, *, group=False):
    """A request running in `chat` when the service stopped; then a fresh start reports it."""
    before, _ = _restarted(tmp_path)
    _last_message_there(before, chat, user, group=group)
    req = _running(before, chat, user)
    m, sent = _restarted(tmp_path)          # the restart: a new manager over the same store
    asyncio.run(m.recover_interrupted())
    return m, sent, req


def _report(sent, chat):
    rows = [s for s in sent if s[0] == chat]
    assert len(rows) == 1, rows                     # one message, never a second one
    return rows[0]


def _buttons(meta):
    return [b.get("callback_data") for r in (meta or {}).get("telegram_buttons") or [] for b in r]


def test_an_interrupted_request_reported_in_his_private_chat_has_try_again_and_the_tap_runs_it(tmp_path, monkeypatch):
    chat = f"tg:{OWNER}"
    m, sent, req = _interrupted(tmp_path, chat, OWNER)
    _, text, mode, meta = _report(sent, chat)
    assert mode == "telegram"
    assert telegram.visible(text) == "Start that build now didn't go through — interrupted by a restart."
    assert _buttons(meta) == [f"follow:{req.id}:retry"]
    assert m.store.get_request(req.id).state == "failed"

    # The message as delivered: its outbox row known by its Telegram id, holding the button.
    row = m.store._db.execute("SELECT id, meta_json FROM outbox WHERE target=? ORDER BY id DESC", (chat,)).fetchone()
    assert _buttons(json.loads(row["meta_json"])) == [f"follow:{req.id}:retry"]
    m.store.set_outbox_state(row["id"], "sent", provider_message_id=f"tg:{OWNER}:17")
    edits, said = [], []

    async def edit(chat_id, message_id, text, buttons=None, html=False):
        edits.append(buttons or [])

    async def answer(callback_id, text=""):
        said.append(text)

    monkeypatch.setattr(telegram, "edit_message", edit)
    monkeypatch.setattr(telegram, "answer_tap", answer)
    tap = {"id": "t", "from_id": OWNER, "is_bot": False, "chat_id": OWNER, "chat_type": "private",
           "message_id": "17", "data": f"follow:{req.id}:retry"}

    async def go():
        assert (await followbuttons.tap(m, tap))["result"] == "handled"
        for _ in range(200):                # the retried run starts in the background
            if m.executor.ran:
                break
            await asyncio.sleep(0.02)
        # Tapped again: answered, nothing runs a second time.
        assert (await followbuttons.tap(m, tap))["result"] == "already"
    asyncio.run(go())
    assert len(m.executor.ran) == 1
    rerun = m.store.get_request(m.executor.ran[0])
    assert rerun.id != req.id and rerun.chat_id == chat and rerun.original_message == req.original_message
    assert edits and edits[-1] == [] and said[-1] == "Already handled."
    stored = json.loads(m.store.outbox_by_provider_id(f"tg:{OWNER}:17")["meta_json"])
    assert _buttons(stored) == []


def test_the_same_report_in_a_group_has_no_buttons(tmp_path):
    chat = "tg:-100"
    m, sent, req = _interrupted(tmp_path, chat, OWNER, group=True)
    _, text, _, meta = _report(sent, chat)
    shown = telegram.visible(text)
    assert "didn't go through" in shown and "interrupted by a restart" in shown
    assert not _buttons(meta)


def test_the_same_report_to_another_person_has_no_buttons(tmp_path):
    chat = f"tg:{OTHER}"
    m, sent, req = _interrupted(tmp_path, chat, OTHER)
    _, text, _, meta = _report(sent, chat)
    shown = telegram.visible(text)
    assert "didn't go through" in shown and "interrupted by a restart" in shown
    assert not _buttons(meta)
    assert not m.get(chat).is_approver()


def test_a_restored_private_chat_counts_as_his_only_when_it_is_his(tmp_path):
    """Only the owner's own private chat, whose stored sender is his Telegram id, is restored as his."""
    m, _ = _restarted(tmp_path)
    # Someone else's route stored under his chat id cannot make it his (the sender must be him too).
    m.store.set_thread(f"tg:{OWNER}", "idle", "telegram", {"sender": f"telegram:{OTHER}", "to": OWNER,
                                                           "conversation_kind": "direct"})
    assert not m.get(f"tg:{OWNER}").is_approver()
