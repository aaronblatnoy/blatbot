"""Check-backs that find nothing say nothing; a group hears only news it asked for; a run sees only
the images of the message it answers; a question asked in a group gets no "still working" note in
the owner's private chat (2026-12-09).

The evening this came from: a follow-up in a group posted "Nothing new yet: the agent ... hasn't
reported back" (it had written CHANGED: no, then made one more tool call, so the closing text no
longer carried it); a plain question in the same group was sent to the image model with a picture
someone else had posted; and when that run passed its live budget, its "still working" note was
refused in the group (the question already had its acknowledgement) and went to the owner's private
chat instead. Fictional chats and people only; the channel is a recording stub."""
from __future__ import annotations

import asyncio
import os
import time

import pytest

from inkbox_claude.gate import executor, notify, outcomes, wording
from test_gate import make_manager

GROUP = "tg:-1009990001"
GROUP_META = {"to": "-1009990001", "telegram_chat_id": "-1009990001", "conversation_kind": "group",
              "group_title": "Study group"}
DM = "imessage:person"


# --- the rule, in one place --------------------------------------------------------------------

@pytest.mark.parametrize("status,text,in_group,either,expect", [
    ({"changed": False}, "Nothing new yet: the agent hasn't reported back.", True, False, ""),
    ({"changed": False}, "Nothing new yet.", True, True, ""),          # a group never hears no-change
    ({"changed": None}, "Nothing new yet: still waiting on the agent.", True, False, ""),
    ({"changed": None}, "The deploy finished and the check passed.", True, False, ""),  # group: only CHANGED: yes
    ({"changed": True}, "The deploy finished and the check passed.", True, False, "send"),
    ({"changed": False}, "Nothing changed.", False, False, ""),
    ({"changed": False}, "Nothing changed.", False, True, "line"),   # asked either way: one line, private
    ({"changed": None}, "The deploy finished and the check passed.", False, False, "send"),
    ({"changed": None}, "No update: it has not finished.", False, False, ""),
])
def test_what_a_finished_checkback_sends(status, text, in_group, either, expect):
    assert notify.checkback_may_post(status, text, in_group=in_group, either_way=either) == expect


def test_either_way_is_only_an_explicit_ask():
    assert notify.told_either_way("check the build and tell me either way")
    assert notify.told_either_way("let me know even if nothing changed")
    assert not notify.told_either_way("check whether the build works and tell the group")


def test_changed_no_before_the_last_tool_call_still_counts():
    raw = ("CHANGED: no\n\nNothing new to report.\n"
           "Nothing new yet: the agent hasn't reported back.")
    assert executor.closing_changed(None, raw) is False
    assert executor.closing_changed(None, "All done.\nCHANGED: yes") is True
    assert executor.closing_changed(True, "CHANGED: no") is True      # the closing text wins
    assert executor.closing_changed(None, "no marker here") is None


# --- follow-ups -------------------------------------------------------------------------------

def _original(m, chat_id, meta, mode="telegram", text="check the deploy"):
    task = m.store.create_task("Deploy check")
    m.store.set_thread(chat_id, "idle", mode=mode, meta=meta)
    original = m.store.create_request(
        chat_id=chat_id, sender="telegram:500100", sender_name="Pat Example", mode=mode, subject="",
        original_message=("[telegram group: Study group | from: Pat Example | your reply goes to the whole "
                          f"group; answer only what was asked of you]\n{text}" if chat_id == GROUP else text),
        summary="Deploy check", scopes=["host_read"], prompt=text, state="done", task_id=task["id"])
    return task, original


def _fire(m, task, original, note):
    fid, _ = m.store.add_followup(task_id=task["id"], request_id=original.id, chat_id=original.chat_id,
                                  requester=original.sender, scopes=["host_read"], due_at=time.time() + 600,
                                  note=note)
    assert m.store.mark_followup_fired(fid)
    asyncio.run(m._run_followup(m.store.get_followup(fid)))
    return fid


def test_a_group_followup_that_found_nothing_posts_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, GROUP, GROUP_META)
    m.executor.result = {"ok": True, "changed": False, "tool_calls": ["mcp__host__code_log"],
                         "summary": "CHANGED: no\nNothing new yet.",
                         "final_status": "Nothing new yet: the agent hasn't reported back, so there's nothing "
                                         "to tell the group beyond what was already said."}
    sent.clear()
    _fire(m, task, original, "check whether the deploy works, then tell the group in one line")
    assert sent == []


def test_a_group_followup_without_changed_yes_posts_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, GROUP, GROUP_META)
    m.executor.result = {"ok": True, "changed": None, "tool_calls": ["mcp__host__code_log"],
                         "summary": "Still waiting on the agent.", "final_status": "Still waiting on the agent."}
    sent.clear()
    _fire(m, task, original, "check the deploy and tell the group")
    assert sent == []


def test_a_group_followup_with_news_posts_it_in_the_group(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, GROUP, GROUP_META)
    m.executor.result = {"ok": True, "changed": True, "tool_calls": ["mcp__host__code_log"],
                         "summary": "CHANGED: yes\nThe server works now.", "final_status": "The server works now."}
    sent.clear()
    _fire(m, task, original, "check the deploy and tell the group whether it works")
    assert [(c, t) for c, t, _mode, _meta in sent] == [(GROUP, "The server works now.")]


def test_a_failed_group_followup_tells_the_owner_only(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, GROUP, GROUP_META)
    m.executor.result = {"ok": False, "error": "the connection is down", "tool_calls": ["mcp__host__code_log"],
                         "summary": "the connection is down"}
    sent.clear()
    _fire(m, task, original, "check the deploy and tell the group")
    assert sent and all(c != GROUP for c, _t, _mode, _meta in sent)


def test_a_private_followup_asked_either_way_says_one_short_line(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, DM, {"conversation_id": "person"}, mode="imessage")
    m.executor.result = {"ok": True, "changed": False, "tool_calls": ["mcp__host__code_log"],
                         "summary": "CHANGED: no\nNothing changed.", "final_status": "Nothing changed."}
    sent.clear()
    _fire(m, task, original, "check the build and tell me either way")
    assert len(sent) == 1 and sent[0][1].startswith("Checked again: nothing new on")


def test_a_private_followup_not_asked_either_way_says_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, DM, {"conversation_id": "person"}, mode="imessage")
    m.executor.result = {"ok": True, "changed": False, "tool_calls": ["mcp__host__code_log"],
                         "summary": "CHANGED: no\nNothing changed.", "final_status": "Nothing changed."}
    sent.clear()
    _fire(m, task, original, "check the build")
    assert sent == []


@pytest.mark.asyncio
async def test_a_checkback_runs_own_no_change_message_is_refused(tmp_path):
    m, sent = make_manager(tmp_path)
    task, original = _original(m, GROUP, GROUP_META)
    req = m.store.create_request(chat_id=GROUP, sender=original.sender, sender_name="Pat Example",
                                 mode="telegram", subject="", original_message="Follow-up", summary="Follow-up",
                                 scopes=["host_read"], prompt="Follow-up", state="approved", task_id=task["id"])
    m.store.set_state(req.id, "running", status={"followup_id": 1})
    req = m.store.get_request(req.id)
    log = {}
    out = await outcomes.send_message({"text": "Nothing new yet: the agent hasn't reported back."}, m, req, log)
    assert out.startswith("Nothing new is never sent") and log.get("quiet")
    assert sent == []


# --- images -----------------------------------------------------------------------------------

def test_a_run_gets_only_the_images_of_the_message_it_answers(tmp_path):
    own = tmp_path / "own.png"
    other = tmp_path / "other.png"
    for p in (own, other):
        p.write_bytes(b"\x89PNG\r\n\x1a\n")
    plain = ("--- THEIR MESSAGE (verbatim) ---\ndo i have anything due?\n\n"
             f"--- RECENT CONVERSATION WITH THEM ---\n[inbound] Sam: look (image file: {other})\n")
    assert executor.prompt_images(plain) == []
    with_own = ("--- THEIR MESSAGE (verbatim) ---\n"
                f"what is this? (image file: {own})\n\n"
                f"--- RECENT CONVERSATION WITH THEM ---\n[inbound] Sam: look (image file: {other})\n")
    assert executor.prompt_images(with_own) == [str(own)]


def test_a_plain_question_after_someone_elses_picture_uses_the_usual_model(tmp_path):
    m, _sent = make_manager(tmp_path)
    other = tmp_path / "other.png"
    other.write_bytes(b"\x89PNG\r\n\x1a\n")
    task = m.store.create_task("School")
    prompt = ("--- THEIR MESSAGE (verbatim) ---\ndo i have anything due?\n\n"
              f"--- RECENT CONVERSATION WITH THEM ---\n[inbound] Sam: (image file: {other})\n")
    req = m.store.create_request(chat_id=GROUP, sender="telegram:500100", sender_name="Pat Example",
                                 mode="telegram", subject="", original_message="do i have anything due?",
                                 summary="Due work", scopes=["host_read"], prompt=prompt, state="approved",
                                 task_id=task["id"])
    model = asyncio.run(m._pick_model(req))
    assert model != (os.getenv("GATE_STRONG_MODEL") or m.STRONG_MODEL)


# --- progress notes ---------------------------------------------------------------------------

def test_an_acknowledged_question_gets_no_still_working_note_anywhere(tmp_path):
    m, sent = make_manager(tmp_path)
    m.store.set_thread(GROUP, "idle", mode="telegram", meta=GROUP_META)
    session = m.get(GROUP)
    inbound = m.store.add_message(session.record_id, "inbound", "do i have anything due for school?", "telegram")
    m.store.add_message(session.record_id, "outbound", "Checking now.", "telegram", reply_to=inbound, role="ack")
    sent.clear()
    replied = asyncio.run(session.notify_failure(wording.still_working_message(), "timed out", inbound_id=inbound))
    assert replied is True and sent == []


def _owner_group_request(m, *, acked):
    m.store.set_thread(GROUP, "idle", mode="telegram", meta=GROUP_META)
    session = m.get(GROUP)
    inbound = m.store.add_message(session.record_id, "inbound", "do i have anything due for school?", "telegram")
    if acked:
        m.store.add_message(session.record_id, "outbound", "Checking now.", "telegram", reply_to=inbound, role="ack")
    task = m.store.create_task("School")
    req = m.store.create_request(chat_id=GROUP, sender="telegram:500100", sender_name="Pat Example",
                                 mode="telegram", subject="", original_message="do i have anything due for school?",
                                 summary="Due work", scopes=["host_read"], prompt="do i have anything due for school?",
                                 state="approved", task_id=task["id"], inbound_id=inbound)
    m.executor.result = {"ok": False, "timed_out": True, "error": "timed out after 120s", "tool_calls": ["mcp__host__code_log"],
                         "summary": wording.still_working_message(),
                         "final_status": wording.still_working_message()}
    m._is_owner_request = lambda r: True
    return session, req


def test_an_owner_question_past_its_budget_sends_nothing_more_once_acknowledged(tmp_path):
    m, sent = make_manager(tmp_path)
    _session, req = _owner_group_request(m, acked=True)
    sent.clear()
    asyncio.run(m.execute(m.store.get_request(req.id)))
    assert sent == []


def test_a_refused_still_working_note_is_not_moved_to_the_private_chat(tmp_path):
    m, sent = make_manager(tmp_path)
    session, req = _owner_group_request(m, acked=False)

    async def refused(*a, **k):
        return False
    session.send_to_sender = refused
    sent.clear()
    asyncio.run(m.execute(m.store.get_request(req.id)))
    # Wherever the note went, it was the chat the question was asked in, never his private chat.
    assert all(chat == GROUP for chat, _t, _mode, _meta in sent)


# --- coursework due within a day and a half --------------------------------------------------

def _due(hours, now, **extra):
    from datetime import datetime, timezone
    at = datetime.fromtimestamp(now + hours * 3600, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"key": f"due:{hours}", "title": f"Quiz {hours}", "when": at, "detail": "Statistics",
            "course_id": 501, "item_id": hours, "course_name": "Statistics", "due_date": at, **extra}


def test_coursework_due_within_36_hours_is_told_once_by_code(tmp_path):
    from inkbox_claude.gate import feeds
    m, sent = make_manager(tmp_path)
    now = time.time()
    items = [_due(20, now), _due(30, now, submission_count=1), _due(60, now), _due(-2, now),
             {"key": "news:1", "title": "Room change", "when": ""}]
    sent.clear()
    assert asyncio.run(feeds.tell_due_soon(m, "coursework", items, now)) == 1
    assert len(sent) == 1
    text = sent[0][1]
    assert text.startswith("Due soon") and "Quiz 20" in text and "Statistics" in text and "\nDue " in text
    # The next poll, and a restart, tell nothing again; another source is never told.
    assert asyncio.run(feeds.tell_due_soon(m, "coursework", items, now + 300)) == 0
    assert asyncio.run(feeds.tell_due_soon(m, "mail", items, now)) == 0
    assert len(sent) == 1
