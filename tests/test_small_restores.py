"""Small rules put back on 2026-12-12: no dead buttons in a group, no button for a vague offer."""
import asyncio

from inkbox_claude import telegram
from inkbox_claude.gate import replystyle, wording
from test_group_plain_talk import _manager, _group_meta, OWNER_TG


def _failed(m, chat_id, sender):
    task = m.store.create_task("x")
    req = m.store.create_request(chat_id=chat_id, sender=sender, sender_name="Robin", mode="telegram", subject="",
                                 original_message="diagnose the frontend", summary="diagnose the frontend",
                                 scopes=[], prompt="p", state="running", task_id=task["id"])
    m.store.set_state(req.id, "failed", status={"ok": False, "error": "TimeoutError: request timed out",
                                                "final_status": "partial notes"})
    return m.store.get_request(req.id)


def _send_failure(m, session, meta, failed):
    session.mode, session.reply_meta = "telegram", meta
    text = wording.failure_message(wording.plain_title(m.store, failed), failed.status or {})
    asyncio.run(session.send_to_sender(text, role="answer"))
    return text


def test_failure_buttons_go_to_his_private_chat_only(tmp_path):
    m, sent = _manager(tmp_path, "")
    # His own chat: the failure line carries its buttons.
    private = m.get("tg:" + OWNER_TG)
    meta = {"telegram_user_id": OWNER_TG, "telegram_chat_id": OWNER_TG, "sender": "telegram:" + OWNER_TG,
            "conversation_kind": "direct"}
    failed = _failed(m, private.chat_id, "telegram:" + OWNER_TG)
    _send_failure(m, private, meta, failed)
    row = [s for s in sent if s[0] == private.chat_id][-1]
    assert "didn't go through" in telegram.visible(row[1])
    assert [b["text"] for r in row[3]["telegram_buttons"] for b in r] == ["Try again", "Send what you have"]
    # A group, with him speaking: a tap is accepted in a private chat only, so no buttons there.
    sent.clear()
    group = m.get("tg:-100")
    failed = _failed(m, group.chat_id, "telegram:" + OWNER_TG)
    _send_failure(m, group, _group_meta(OWNER_TG), failed)
    row = [s for s in sent if s[0] == group.chat_id][-1]
    assert "didn't go through" in telegram.visible(row[1])
    assert not (row[3] or {}).get("telegram_buttons")


def test_a_vague_offer_stays_as_written_and_a_concrete_one_is_a_button():
    text, meta = replystyle.prepare("Hey! Want me to check anything?", "telegram", {})
    assert telegram.visible(text) == "Hey! Want me to check anything?" and not meta.get("telegram_buttons")
    text, meta = replystyle.prepare("Hey. Shall I look into something for you?", "telegram", {})
    assert "Shall I look into something for you?" in telegram.visible(text) and not meta.get("telegram_buttons")
    # A named action is still taken out of the text and offered as a button.
    text, meta = replystyle.prepare("The spec is ready.\n\nSay the word and I'll start the MVP slice.", "telegram", {})
    assert "Say the word" not in text
    assert [b["text"] for r in meta["telegram_buttons"] for b in r][-1] == "Not now"
    text, meta = replystyle.prepare("Donors tab is not built.\n\nSay the word and I'll start it.", "telegram", {})
    assert "Say the word" not in text and meta.get("telegram_buttons")


def test_a_trailing_offer_line_goes_whole_with_its_bullet_and_through_tags():
    text, action = replystyle.offer("Not live yet.\n\n• Donors tab is waiting.\n\n• Say the word and I'll restart the backend fix.")
    assert action == "Restart the backend fix"
    # The offer sentence goes whole, its bullet with it, and one line says what the button does.
    assert text == "Not live yet.\n\n• Donors tab is waiting.\n• I can restart the backend fix."
    text, action = replystyle.offer("Not live yet.\n\n• <b>Say the word</b> and I'll restart the backend fix.")
    assert action == "Restart the backend fix" and text == "Not live yet.\n• I can restart the backend fix."
    text, action = replystyle.offer("Donors tab is not built. Want me to start it?")
    assert action == "Start it" and text == "Donors tab is not built.\nI can start it."
    assert replystyle.offer("Nothing is running.") == ("Nothing is running.", "")


def test_a_quick_reply_that_ends_in_an_offer_gets_a_button_in_his_private_chat(tmp_path):
    m, sent = _manager(tmp_path, "")
    private = m.get("tg:" + OWNER_TG)
    private.mode = "telegram"
    private.reply_meta = {"telegram_user_id": OWNER_TG, "telegram_chat_id": OWNER_TG,
                          "sender": "telegram:" + OWNER_TG, "conversation_kind": "direct"}
    reply = "Mostly, yes. The backend fix is the one thing still open.\n\n• Say the word and I'll restart the backend fix."
    asyncio.run(private.send_to_sender(reply, role="answer"))
    row = [s for s in sent if s[0] == private.chat_id][-1]
    shown = telegram.visible(row[1])
    assert "Say the word" not in shown and shown.rstrip().endswith("still open.")
    assert [b["text"] for r in row[3]["telegram_buttons"] for b in r] == ["Restart the backend fix", "Not now"]
    assert row[3]["reply_options"] == ["Restart the backend fix"]
    # A group, with him speaking: the line stays as written and carries no buttons.
    sent.clear()
    group = m.get("tg:-100")
    group.mode, group.reply_meta = "telegram", _group_meta(OWNER_TG)
    asyncio.run(group.send_to_sender(reply, role="answer"))
    row = [s for s in sent if s[0] == group.chat_id][-1]
    assert not (row[3] or {}).get("telegram_buttons")
