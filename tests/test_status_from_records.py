"""A status ask in the owner's chat is answered from the records and from what is alive right now: the ask he made last
first, then other live work, then the cards that wait on him; nothing is listed as owed unless it is still broken after
every try. Made-up data.

The miss (2026-12-23): seven minutes after asking for a deck he asked "Status?", and got five older things "owed an
answer", one of them called off by himself, and "the pages are being built now" about a session that never started; the
deck was not mentioned."""
import asyncio
import re
import time

import pytest

from inkbox_claude.gate import agentmux, cardrules, carryon, codework, runstatus, steplimit, workactions
from test_gate import make_manager, approver_meta
from test_limithold import ask

PR = "https://github.com/example-org/example-app/pull/9"


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setattr(agentmux, "sessions", lambda: [])
    manager, sent = make_manager(tmp_path)
    manager.approver_telegram_id = "4242"
    return manager, sent


def made(manager, text, state, status=None, ago=0, **kw):
    req = ask(manager, text=text, **kw)
    manager.store.set_state(req.id, state, status=status or {})
    manager.store._db.execute("UPDATE requests SET created_at=?, updated_at=? WHERE id=?",
                              (time.time() - ago, time.time() - ago, req.id))
    manager.store._db.commit()
    return manager.store.get_request(req.id)


def status_answer(manager, sent, question="status?"):
    asyncio.run(manager.get("owner").handle_inbound(question, "imessage", approver_meta()))
    text, meta = sent[-1][1], sent[-1][3]
    return text, meta.get("telegram_buttons") or []


def header(text):
    """The header line, in iMessage's own bold (gate/channels.py: one asterisk on each side)."""
    line = text.split("\n", 1)[0].strip()
    assert line.startswith("*") and line.endswith("*"), line
    return line[1:-1]


def bullets(text):
    """The lines under the header (iMessage takes the bullet marks off)."""
    return [line.lstrip("") for line in text.split("\n")[1:] if line.strip()]


def labels(buttons):
    return [b["text"] for row in buttons for b in row]


HELD = {"confirm": {"tool": workactions.START_AGENT, "args": {"brief": "a deck"}, "kind": "agent", "about": []}}


def carded(manager, req):
    """Its card went out: the row every card leaves in the outbox."""
    row = manager.store.add_outbox("c", "c", "telegram", "Start it?", {"ask_request_id": req.id}, "approval")
    manager.store.set_outbox_state(row, "sent")


def test_the_ask_he_made_last_leads_and_nothing_he_ended_or_was_told_is_listed(owner):
    manager, sent = owner
    made(manager, "Read the bookings", "failed", {"ok": False, "error": "interrupted by a restart"}, ago=9000)
    made(manager, "The wrong command", "done", {"ok": True, "outcome": "quiet", "quiet_reason": "sent by mistake"}, ago=8000)
    made(manager, "Paint the shed", "rejected", {"called_off": "never mind"}, ago=7000)
    made(manager, "Build the booking pages", "done", {
        "ok": True, "summary": "I'm wrapping up this check. The pages are being built now.",
        "code": {"state": "failed", "repo": "example-org/example-app", "change": "pages",
                 "error": "the coding agent did not start, although it was tried 3 times", "failed_at": time.time()}}, ago=4800)
    deck = made(manager, "Make the picnic deck", "pending", HELD, ago=420)
    carded(manager, deck)
    text, _ = status_answer(manager, sent)
    assert header(text) == "Make the picnic deck is waiting on your yes"
    assert bullets(text) == ["Make the picnic deck: waiting on your yes to start its agent."]
    assert not re.search(r"owed|never reached|being built", text)


def test_nothing_is_said_to_wait_on_a_card_that_never_went_out(owner):
    """The deck itself: its agent start was held and no card was ever sent. The answer has the card sent, then says so;
    an older one like it is not claimed to be waiting on him."""
    manager, sent = owner
    made(manager, "Paint the fence", "waiting", HELD, ago=9000)
    deck = made(manager, "Make the picnic deck", "waiting", HELD, ago=420, who="telegram:5550002", chat="owner")
    text, _ = status_answer(manager, sent)
    assert "fence" not in text
    now = manager.store.get_request(deck.id)
    assert (now.state == "pending" and header(text) == "Make the picnic deck is waiting on your yes") or now.state == "done"


@pytest.mark.parametrize("state,says", [("running", "Make the picnic deck is running now"),
                                        ("failed", "Make the picnic deck did not go through")])
def test_an_ask_whose_agent_works_on_its_own_is_in_the_state_of_that_agent(owner, state, says):
    manager, sent = owner
    asked = made(manager, "Make the picnic deck", "done", {"ok": True, "final_status": "I'm on it."}, ago=420)
    agent = made(manager, "Build it", state, {"action_parent_id": asked.id, "error": "it hit an error"}, ago=400)
    if state == "running":
        manager._run_tasks[agent.id] = object()
    text, _ = status_answer(manager, sent)
    assert header(text) == says and len(bullets(text)) == 1


def test_a_coding_agent_that_is_not_there_is_never_said_to_be_building(owner):
    manager, sent = owner
    made(manager, "Build the booking pages", "done", {"ok": True, "summary": "The pages are being built now.",
                                                      "code": {"state": "running", "repo": "o/r", "change": "x"}})
    text, _ = status_answer(manager, sent)
    assert "being built" not in text and "running" not in text
    assert header(text) == "Build the booking pages did not go through"


def test_what_runs_is_said_only_while_it_exists_and_with_what_it_is_doing(owner, monkeypatch):
    manager, sent = owner
    older = made(manager, "Export the quarterly report", "running", {}, ago=600)
    latest = made(manager, "Build the booking pages", "done", {"code": {"state": "running", "repo": "o/r"}}, ago=300)
    monkeypatch.setattr(agentmux, "sessions", lambda: [
        {"req_id": latest.id, "state": "running", "name": "s", "started_at": time.time() - 240}])
    monkeypatch.setattr(agentmux, "capture", lambda *a: "⏺ Read(app/pages.tsx)\n")
    manager._run_tasks[older.id] = object()
    text, buttons = status_answer(manager, sent)
    assert header(text) == "Build the booking pages is running now"
    assert "coding agent running, 4 min in. Read(app/pages.tsx)" in bullets(text)[0]
    assert bullets(text)[1].startswith("Export the quarterly report: running")
    assert buttons[0][0]["callback_data"] == f"control:{latest.id}:stop" and len(buttons) == 2
    manager._run_tasks.clear()
    text, _ = status_answer(manager, sent)
    assert "Export the quarterly report" not in text


def test_a_finished_ask_says_what_came_of_it_never_what_was_still_going_on(owner):
    manager, sent = owner
    made(manager, "Summarise the vendor contract", "done", {
        "ok": True, "final_status": "I'm still checking clause four. Three clauses need a look."})
    text, _ = status_answer(manager, sent)
    assert header(text) == "Summarise the vendor contract is finished"
    assert bullets(text) == ["Summarise the vendor contract: Three clauses need a look."]


def test_a_result_still_broken_after_every_try_is_the_one_thing_owed(owner):
    manager, sent = owner
    owed = {"text": "Forty chairs.", "ok": True, "at": time.time(), "tries": carryon.OWED_TRIES}
    made(manager, "Count the chairs", "done", {"ok": True, "final_status": "Forty chairs.", carryon.OWED: owed}, ago=900)
    made(manager, "Book the hall", "done", {"ok": True, "final_status": "Booked for Friday."}, ago=60)
    text, _ = status_answer(manager, sent)
    assert bullets(text) == ["Book the hall: Booked for Friday.",
                             "Count the chairs: finished, but its result could not be delivered. Forty chairs"]
    manager.store.put_status(1, carryon.OWED, {**owed, "tries": 1})     # still being tried: not his to know
    assert len(bullets(status_answer(manager, sent)[0])) == 1


def test_other_cards_follow_by_name_then_by_count(owner):
    manager, sent = owner
    for n in range(6):
        carded(manager, made(manager, f"Invite guest number {n}", "pending",
                             {"confirm": {"tool": "mcp__mail__send", "args": {}}}, ago=100 + n))
    made(manager, "Read the plan", "waiting", {"step_limit": steplimit.TURNS}, ago=5)
    text, _ = status_answer(manager, sent)
    lines = bullets(text)
    assert lines[0] == "Read the plan: waiting on your Keep going or Stop here."
    assert len(lines) == 2 + runstatus.WAITING_MAX and lines[-1] == "And 2 more cards waiting on you."


def test_a_refused_merge_has_its_link_and_no_try_again(owner):
    manager, sent = owner
    made(manager, "Event stream page and jitter fix", "failed", {
        "ok": False, "error": f"Not merged: pull request example-org/example-app#9 is not mergeable: the merge "
                              f"commit cannot be cleanly created. {PR}", "tool_calls": [codework.MERGE_TOOL]},
         who="telegram:4242", chat="group-example")
    text, buttons = status_answer(manager, sent)
    assert "Event stream page and jitter fix" in text and "conflicts" in text
    assert labels(buttons) == ["Open the PR"] and buttons[0][0]["url"] == PR


def test_try_again_only_where_a_second_run_could_get_past_it(owner):
    manager, sent = owner
    made(manager, "Delete the bot's messages in the team chat", "failed", {
        "ok": False, "final_status": "There is no tool here that can delete messages in that chat.\nSTATUS: FAILED"}, ago=60)
    assert "Try again" not in labels(status_answer(manager, sent)[1])
    made(manager, "Pull the weekly numbers", "failed", {"ok": False, "error": "timed out after 300s"})
    text, buttons = status_answer(manager, sent)
    assert "Pull the weekly numbers: Request timed out." in text and labels(buttons)[0] == "Try again"


@pytest.mark.parametrize("question", ["status?", "is it running", "any updates?", "still going?"])
@pytest.mark.parametrize("state,status", [(None, None), ("failed", {"ok": False, "error": "timed out after 300s"}),
                                          ("done", {"ok": True, "summary": "Renamed."}), ("running", {}), ("rejected", {})])
def test_it_never_opens_with_yes_or_no_and_its_header_says_the_state(owner, question, state, status):
    manager, sent = owner
    if state:
        made(manager, "Rename the shared folder", state, status)
    text, _ = status_answer(manager, sent, question)
    head = header(text)
    assert not re.match(r"\W*(?:yes|no)\b", text, re.I) and "—" not in text
    assert len(head.split()) >= 4 and cardrules.header_problem(head) == "", head


def test_with_nothing_at_all_it_is_one_plain_statement_written_down_once(owner):
    manager, sent = owner
    text, buttons = status_answer(manager, sent)
    assert header(text) == "Nothing is running and nothing is waiting on you" and buttons == []
    rows = manager.store._db.execute("SELECT role FROM messages WHERE chat_id='owner' AND kind='outbound'").fetchall()
    assert [r["role"] for r in rows] == ["answer"]
