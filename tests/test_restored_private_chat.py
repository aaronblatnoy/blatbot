"""After a restart the owner's private chat still counts as his, although the stored route keeps no Telegram user id
(2026-12-12): what is said there carries its buttons."""
from __future__ import annotations

from inkbox_claude.gateway import InkboxGateway
from tests.test_followup_phrases import _base_manager

OWNER = "42"
OTHER = "4242"


def _last_message_there(m, chat, user, *, group=False):
    """The route a real Telegram message leaves behind on its thread (as the inbound path stores it)."""
    session = m.get(chat)
    session.mode = "telegram"
    session.reply_meta = InkboxGateway._telegram_meta({
        "chat_id": chat.split(":", 1)[1], "from_id": user, "name": "Someone", "is_group": group,
        "group_title": "Team" if group else "", "message_id": 5})
    m.store.set_thread(chat, "routing", "telegram", session.reply_meta_for_store())


def test_a_restored_private_chat_counts_as_his_only_when_it_is_his(tmp_path):
    """Only the owner's own private chat, whose stored sender is his Telegram id, is restored as his."""
    m, _ = _base_manager(tmp_path)
    m.approver_telegram_id = OWNER
    # Someone else's route stored under his chat id cannot make it his (the sender must be him too).
    m.store.set_thread(f"tg:{OWNER}", "idle", "telegram", {"sender": f"telegram:{OTHER}", "to": OWNER,
                                                           "conversation_kind": "direct"})
    assert not m.get(f"tg:{OWNER}").is_approver()
