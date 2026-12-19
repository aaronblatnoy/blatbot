"""A status ask in the owner's chat: what he is owed first, then what runs, then the newest failure and finished
work; a plain statement with a header that says the state; buttons only for real next actions. Made-up data."""
import asyncio
import re
import time

import pytest

from inkbox_claude.gate import agentmux, cardrules, codework, runstatus
from test_gate import make_manager, approver_meta
from test_limithold import ask

PR = "https://github.com/example-org/example-app/pull/9"


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setattr(agentmux, "sessions", lambda: [])
    manager, sent = make_manager(tmp_path)
    manager.approver_telegram_id = "4242"
    return manager, sent


def aged(manager, req, seconds):
    manager.store._db.execute("UPDATE requests SET updated_at=? WHERE id=?", (time.time() - seconds, req.id))
    manager.store._db.commit()
    return manager.store.get_request(req.id)


def status_answer(manager, sent, question="status?"):
    asyncio.run(manager.get("owner").handle_inbound(question, "imessage", approver_meta()))
    text, meta = sent[-1][1], sent[-1][3]
    return text, meta.get("telegram_buttons") or []


def header(text):
    return text.split("\n", 1)[0].strip()


def labels(buttons):
    return [b["text"] for row in buttons for b in row]


def the_miss(manager):
    """An older failure in his chat that he was told about, then a merge he said yes to, asked in a group, that the
    code host refused, of which he was only told "I'll come back to you on this"."""
    older = ask(manager, text="Delete the last three team chat messages")
    manager.store.set_state(older.id, "failed", status={
        "ok": False, "final_status": "I couldn't delete the three messages in the team chat, so they're still up."
                                     "\nSTATUS: FAILED"})
    asyncio.run(manager.send_to_approver("I couldn't delete the three messages.",
                                         failure=manager.store.get_request(older.id)))
    older = aged(manager, older, 6 * 3600)
    merge = ask(manager, who="telegram:4242", chat="group-example", text="Event stream page and jitter fix")
    manager.store.set_state(merge.id, "failed", status={
        "ok": False, "error": f"Not merged: pull request example-org/example-app#9 is not mergeable: the merge "
                              f"commit cannot be cleanly created. {PR}", "tool_calls": [codework.MERGE_TOOL],
        "work_result": {"kind": "failed", "approved": True, "link": PR}})
    manager.store.add_message("owner", "outbound", "Got it. I'll come back to you on this.", "telegram", role="floor")
    merge = aged(manager, merge, 49 * 60)
    return older, merge


def test_a_status_ask_names_the_newest_failure_an_approved_merge_after_an_older_one(owner):
    manager, sent = owner
    older, merge = the_miss(manager)
    assert runstatus.told_end(manager, older, {"owner", "conv-robin"})
    assert not runstatus.told_end(manager, merge, {"owner", "conv-robin"})
    text, buttons = status_answer(manager, sent)
    assert header(text) == "An ask of yours failed and you were not told"
    assert "Event stream page and jitter fix" in text and "conflicts" in text
    assert "Delete the last three team chat messages" not in text
    # Said once, it is told: the next status ask does not say it again as owed.
    assert runstatus.told_end(manager, merge, {"owner", "conv-robin"})
    # The refused merge has its link and no Try again: the branch has to change first.
    assert labels(buttons) == ["Open the PR"] and buttons[0][0]["url"] == PR


def test_an_acknowledged_ask_that_never_got_its_answer_leads_the_status(owner):
    manager, sent = owner
    taken = ask(manager, text="Summarise the vendor contract")
    manager.store.set_state(taken.id, "done", status={"ok": True, "summary": "Three clauses to watch."})
    manager.store.add_message("owner", "outbound", "Got it. I'll come back to you on this.", "telegram", role="floor")
    running = ask(manager, text="Export the quarterly report")
    text, buttons = status_answer(manager, sent)
    lines = text.split("\n")
    owed = next(i for i, ln in enumerate(lines) if "Summarise the vendor contract" in ln)
    runs = next(i for i, ln in enumerate(lines) if "Export the quarterly report" in ln)
    assert owed < runs and "never reached you" in lines[owed]
    assert header(text) == "An ask of yours finished but its answer never reached you"
    assert labels(buttons) == ["Stop"] and buttons[0][0]["callback_data"] == f"control:{running.id}:stop"


def test_a_card_waiting_on_his_yes_is_owed(owner):
    manager, sent = owner
    card = ask(manager, text="Send the weekly update")
    manager.store.set_state(card.id, "pending", status={"confirm": {"tool": "mcp__host__send_message", "args": {}}})
    text, _ = status_answer(manager, sent)
    assert header(text) == "Send the weekly update is waiting on your yes"
    assert "Waiting on your yes: Send the weekly update." in text


def scenarios(manager):
    yield "nothing", None
    req = ask(manager, text="Rename the shared folder")
    manager.store.set_state(req.id, "failed", status={"ok": False, "error": "timed out after 300s"})
    yield "failed", req
    manager.store.set_state(req.id, "done", status={"ok": True, "summary": "Renamed."})
    yield "done", req
    manager.store.set_state(req.id, "running")
    yield "running", req


@pytest.mark.parametrize("question", ["status?", "is it running", "any updates?", "still going?"])
def test_a_status_answer_never_opens_with_yes_or_no_and_its_header_says_the_state(owner, question):
    manager, sent = owner
    for _, _req in scenarios(manager):
        text, _ = status_answer(manager, sent, question)
        assert not re.match(r"\W*(?:yes|no)\b", text, re.I), text
        head = header(text)
        assert len(head.split()) >= 4 and head.lower() != "status"
        assert cardrules.header_problem(head) == "", head
        assert "—" not in text


def test_no_try_again_for_a_failure_nothing_here_can_do(owner):
    manager, sent = owner
    req = ask(manager, text="Delete the bot's messages in the team chat")
    manager.store.set_state(req.id, "failed", status={
        "ok": False, "final_status": "There is no tool here that can delete messages in that chat.\nSTATUS: FAILED"})
    asyncio.run(manager.send_to_approver("That could not be done.", failure=manager.store.get_request(req.id)))
    text, buttons = status_answer(manager, sent)
    assert "Last failed: Delete the bot's messages in the team chat." in text
    assert "Try again" not in labels(buttons)
    assert runstatus.cannot_be_retried(manager.store.get_request(req.id).status)


def test_a_retryable_failure_keeps_try_again(owner):
    manager, sent = owner
    req = ask(manager, text="Pull the weekly numbers")
    manager.store.set_state(req.id, "failed", status={"ok": False, "error": "timed out after 300s",
                                                      "final_status": "found two of three"})
    text, buttons = status_answer(manager, sent)
    assert "Pull the weekly numbers. Request timed out." in text
    assert labels(buttons)[0] == "Try again"


def test_nothing_running_and_nothing_owed_is_one_plain_statement(owner):
    manager, sent = owner
    text, buttons = status_answer(manager, sent)
    assert text.strip() == "Nothing is running and nothing is owed to you"
    assert buttons == []


def test_a_status_answer_is_written_down_once(owner):
    manager, sent = owner
    status_answer(manager, sent)
    rows = manager.store._db.execute(
        "SELECT role FROM messages WHERE chat_id='owner' AND kind='outbound'").fetchall()
    assert [r["role"] for r in rows] == ["answer"]
