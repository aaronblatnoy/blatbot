"""The conversation record (gate/convrecord.py): one ordered record of the owner's recent conversation, for the
understanding step. Two layers: the chat his message arrived in (whole, in order) and the background (his other
chats, sends to other people), brief and marked. Plus what is open, running, his tasks and his event inbox.

Every name, chat and text here is invented. No network."""

from __future__ import annotations

import time

from inkbox_claude.gate import convrecord, sentcontext

from test_sent_context import OWNER_TG, make_manager, sent_row

TG = f"tg:{OWNER_TG}"


def owner_session(m, *, reply_to: str = ""):
    s = m.get(TG)
    s.mode = "telegram"
    s.reply_meta = {"sender": f"telegram:{OWNER_TG}", "telegram_user_id": OWNER_TG,
                    "telegram_chat_id": OWNER_TG, "conversation_kind": "direct"}
    if reply_to:
        s.reply_meta["reply_to_message_id"] = reply_to
    return s


def his_message(m, text, *, mode="telegram", ago=60.0):
    mid = m.store.add_message("owner", "inbound", text, mode)
    m.store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (time.time() - ago, mid))
    m.store._db.commit()
    return mid


def test_the_arriving_chat_is_the_conversation_and_the_rest_is_background(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    his_message(m, "draft a response for the courier vendor", ago=600)
    sent_row(m, "owner", TG, "Which mailbox is the vendor's email in?", ago=540, kind="reply")
    his_message(m, "the shop one, as always", mode="imessage", ago=500)
    sent_row(m, "grp-1", "grp-1", "Posted the weekly numbers here.", ago=300,
             meta={"group_title": "Shop Team", "conversation_kind": "group"})
    s.inbound_id = his_message(m, "read his most recent email.", ago=1)
    rec = convrecord.build(s, "read his most recent email.")
    text = rec.render()
    here = text.split("=== BACKGROUND")[0]
    background = text.split("=== BACKGROUND")[1]
    assert "draft a response for the courier vendor" in here
    assert "Which mailbox is the vendor's email in?" in here
    assert here.index("draft a response") < here.index("Which mailbox")            # oldest first
    assert "the shop one, as always" in background and "on his iMessage chat with you" in background
    assert "Posted the weekly numbers here." in background and "Shop Team" in background
    assert "his words do not point here" in background
    # the message itself is shown once, in its own section, never as a line of the conversation
    assert text.count("read his most recent email.") == 1
    assert "=== HIS NEW MESSAGE (on Telegram" in text


def test_a_card_shows_its_buttons_and_stays_marked_open_while_its_ask_waits(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    task = m.store.create_task("courier vendor reply")
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                 subject="", original_message="draft it", summary="Reply to the courier vendor",
                                 scopes=["web"], prompt="p", state="pending", task_id=task["id"])
    m.store.set_state(req.id, "pending", status={"deferred": {"kind": "ask", "id": "x", "input": {
        "question": "Which mailbox should I read it from?"}}, "ask": {"question": "Which mailbox should I read it from?",
                                                                      "options": ["Shop mail", "Home mail"]}})
    sent_row(m, "owner", TG, "Which mailbox should I read it from?", ago=120, kind="approval",
             meta={"ask_request_id": req.id, "telegram_buttons": [[{"text": "Shop mail"}, {"text": "Home mail"}]]})
    s.inbound_id = his_message(m, "you should know this", ago=1)
    rec = convrecord.build(s, "you should know this")
    text = rec.render()
    assert "buttons: Shop mail | Home mail" in text
    assert f"this card: still open (Q{req.id})" in text
    assert rec.open_asks and rec.open_asks[0]["request_id"] == req.id
    assert rec.open_asks[0]["question"] == "Which mailbox should I read it from?"
    assert rec.open_asks[0]["options"] == ["Shop mail", "Home mail"] and rec.open_asks[0]["card_here"]
    assert f"T{task['id']}" in rec.open_asks[0]["task"]
    assert "=== OPEN: waiting on him now" in text and "its choices: Shop mail | Home mail" in text


def test_running_work_tasks_his_decisions_and_the_event_inbox_are_in_the_record(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    task = m.store.create_task("weekly numbers")
    run = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                 subject="", original_message="pull the numbers", summary="Pull the weekly numbers",
                                 scopes=["web"], prompt="p", state="running", task_id=task["id"])
    m.store.task_event(task["id"], "approved", "Owner approved #9 from a card", chat_id="owner", request_id=run.id)
    m.store.task_event(task["id"], "inbound", "pull the numbers", chat_id="owner")
    later = m.store.insert_inbox_event("owner", "telegram", "ev-2", "telegram", "and the courier totals too", {},
                                       lane="owner")
    now_ev = m.store.insert_inbox_event("owner", "telegram", "ev-1", "telegram", "status of the numbers?", {},
                                        lane="owner")
    s.reply_meta["_inbox_event_ids"] = [now_ev]
    s.inbound_id = his_message(m, "status of the numbers?", ago=1)
    rec = convrecord.build(s, "status of the numbers?")
    text = rec.render()
    assert [r["request_id"] for r in rec.running] == [run.id]
    assert f"R{run.id} · Pull the weekly numbers · running" in text
    assert any(t["id"] == task["id"] for t in rec.tasks)
    assert "Owner approved #9 from a card" in text and "his decision" in text
    assert [e["id"] for e in rec.inbox] == [later]                     # this very message is not listed again
    assert "and the courier totals too" in text


def test_a_reply_is_shown_whole_in_a_section_of_its_own(tmp_path):
    m, _ = make_manager(tmp_path)
    row = sent_row(m, "owner", TG, "Checkout flow, the courier box redrawn", ago=7200, pid=f"tg:{OWNER_TG}:55",
                   meta={"generated_videos": ["/tmp/x.mp4"], "proof_about": "the shop console's diagram"})
    s = owner_session(m, reply_to=f"tg:{OWNER_TG}:55")
    s.inbound_id = his_message(m, "not quite there yet. please fix.", ago=1)
    rec = convrecord.build(s, "not quite there yet. please fix.")
    text = rec.render()
    assert rec.replied is not None and rec.replied.get("id") == row
    assert "=== HIS MESSAGE IS A REPLY. THE MESSAGE IT REPLIES TO" in text
    section = text.split("=== HIS MESSAGE IS A REPLY.")[1]
    assert "the shop console's diagram" in section and sentcontext.REPLIED_MARK in section
    assert rec.sent_views[2]                                            # the run's prompt gets the same reply view


def test_the_last_stretch_is_whole_and_older_items_one_line(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    monkeypatch.setattr(convrecord, "LAST_ITEMS", 1)
    s = owner_session(m)
    long_old = "an old message " + "with many words " * 30
    his_message(m, long_old, ago=10 * 3600)
    his_message(m, "a recent one", ago=600)
    s.inbound_id = his_message(m, "go", ago=1)
    rec = convrecord.build(s, "go")
    text = rec.render()
    assert "with many words " * 30 not in text and "…" in text                    # older: one line, marked cut
    assert "a recent one" in text


def test_his_stored_reply_is_shown_as_his_words_with_a_pointer():
    stored = ("--- THE MESSAGE THIS REPLIES TO: Assistant (a bot), Sat 04:50 ---\n(a clip)\nthe courier box\n"
              "--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\nthis is not right yet")
    words, pointer = convrecord.his_words(stored)
    assert words == "this is not right yet"
    assert "Assistant (a bot), Sat 04:50" in pointer and "(a clip)" in pointer
    assert convrecord.his_words("plain words") == ("plain words", "")


def test_a_store_that_fails_leaves_that_part_out_and_never_raises(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)

    def broken(*a, **kw):
        raise RuntimeError("down")
    monkeypatch.setattr(m.store, "history_rows", broken)
    monkeypatch.setattr(m.store, "pending", broken)
    rec = convrecord.build(s, "hello")
    assert rec.render() and convrecord.summary(rec)["his_messages"] == 0


def test_the_record_reads_his_inbox_with_its_other_events(tmp_path):
    """The loop's own record of what reached the gate: his messages by surface, and his inbox's other events
    (a proof's review, a feed item) as part of the conversation."""
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    m.store.insert_inbox_event(TG, "telegram", "a1", "telegram", "ship the courier page", {}, lane="owner")
    m.store.insert_inbox_event("owner", "timer", "t1", "telegram", "Approved: Courier page. On Approve: merge it.",
                               {}, kind="timer", lane="owner")
    m.store.insert_inbox_event("imsg-1", "imessage", "i1", "imessage", "and the receipts too", {}, lane="owner")
    now_ev = m.store.insert_inbox_event(TG, "telegram", "a2", "telegram", "merge and deploy", {}, lane="owner")
    s.reply_meta["_inbox_event_ids"] = [now_ev]
    rec = convrecord.build(s, "merge and deploy")
    text = rec.render()
    here = text.split("=== BACKGROUND")[0]
    assert "ship the courier page" in here and "Approved: Courier page. On Approve: merge it." in here
    assert "a follow-up or a review of a proof" in here
    assert "and the receipts too" in text.split("=== BACKGROUND")[1]
    assert here.count("merge and deploy") == 1                         # this event is shown once, as the new one
    assert rec.event["kind"] == "message" and rec.event["inbox_ids"] == [now_ev]
    assert rec.event["origin"]["channel"] == "Telegram"
