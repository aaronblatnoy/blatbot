"""A run's closing text never goes to a group or to anyone but Aaron (2026-12-10).

Mark Morrison wrote "@bh_blatbot do thee above texts" in the Corgi NYC Team Chat. The run ended
without choosing how (no send, no nothing_to_send, no ask), and its closing note, written for
Aaron, was posted to the whole team chat. Real manager, throwaway store, recording channel and a
model stub: nothing is sent anywhere. Fictional ids only."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.gate import blob, buildreq, grouppost, prepare, settings
from tests.test_group_headsup import BOT, GROUP, MARK, MENTION, group_meta, to_group, to_owner
from tests.test_owner_channel import build

CLOSING = (
    "I've stopped. Here's where things stand:\n\n"
    "- Logged in the CRM: task 2, \"Bullpen: Buyers tab under My desk, MVP (buyer database, buyer view, list builder)\", "
    "urgent, recommended to Aaron, with Mark's full 1–3 spec and the \"demo to Mark before the ranking phase\" "
    "condition.\n"
    "- Not logged: the phase-2 spec (search, appetite signals, scoring and tiers, controls, outreach handoff), that "
    "post returned an internal error, and the follow-up check to see whether it landed was declined.\n"
    "- Not logged: Mark's dashboard comments from 23:11–23:17 (prospecting emails sent daily/weekly, Pete showing "
    "0 sent this week, squished layout, scroll down to company research, totals should read \"we sent 100\").\n\n"
    "Tell me how you want to proceed, re-post phase 2 (small duplicate risk since I couldn't verify), log the UI "
    "comments, or leave both to Aaron and Sean, who already said they're taking the UI items.")

CARD = ("I would read your Telegram chats, send from your Telegram account, look up Corgi Command, search the web, "
        "read your email, and post to Slack.")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setenv("GATE_GROUP_PLAIN_TALK", "0")
    settings.invalidate()

    async def no_model(system, prompt):
        raise RuntimeError("model not available in tests")
    monkeypatch.setattr(prepare, "ask_model", no_model)
    yield
    settings.bind(None)
    settings.invalidate()


# --- the two real examples cannot go out in that shape -----------------------------------------------

def test_the_team_chat_text_is_a_blob_and_fails_the_group_check():
    assert blob.is_blob(CLOSING)
    problems = " | ".join(grouppost.check(CLOSING, "Mark Morrison"))
    for part in ("internal mechanics", "how Blatbot should proceed", "too long"):
        assert part in problems, problems
    assert "teammate will or will not do" in problems


def test_the_card_body_is_a_blob_and_becomes_a_lead_line_with_bullets():
    assert blob.is_blob(CARD)
    out = blob.restructure(CARD)
    assert not blob.is_blob(out)
    lines = out.splitlines()
    assert lines[0] == "I would:" and len(lines) <= 6
    assert len([ln for ln in lines if ln.startswith("• ")]) <= blob.MAX_BULLETS
    for fact in ("Telegram chats", "your Telegram account", "Corgi Command", "search the web", "email", "Slack"):
        assert fact.lower() in out.lower()


def test_many_items_never_drop_a_fact_or_pass_five_bullets():
    items = [f"item{i}" for i in range(9)]
    out = blob.restructure("I would " + ", ".join(items) + ".")
    assert len([ln for ln in out.splitlines() if ln.startswith("• ")]) == blob.MAX_BULLETS
    assert all(i in out.lower() for i in items)


def test_a_short_clean_message_is_untouched_and_the_question_stays_last():
    assert not blob.is_blob("Done. The deck is in your drafts.")
    out = blob.restructure("Sean asked for the deck. It is ready. The numbers match the filing. "
                           "The cover changed. Send it to Mark?")
    assert out.splitlines()[-1] == "Send it to Mark?" and not blob.is_blob(out)


@pytest.mark.asyncio
async def test_ensure_uses_one_model_rewrite_when_code_cannot_restructure():
    long_one = ("This is one very long sentence without any list in it that just keeps going and going about the "
                "state of the project and the work that is left and who is waiting on whom and what the next big "
                "thing is going to be when it all lands next week or the week after that though nobody has "
                "confirmed any of it with the people who are actually doing the work this month.")
    calls = []

    async def model(system, prompt):
        calls.append(prompt)
        return "The project is waiting on the next release.\n• Work is left\n• Landing in a week or two"
    out = await blob.ensure(long_one, model=model)
    assert len(calls) == 1 and not blob.is_blob(out)


# --- the group-reply check --------------------------------------------------------------------------

def test_a_short_reply_to_the_asker_passes():
    ok = "Mark, I'm starting the Buyers tab now. I'll send you a demo when it's ready."
    assert grouppost.check(ok, "Mark Morrison") == []


@pytest.mark.parametrize("bad", [
    "Mark, I've stopped.", "Mark, the post returned an internal error.", "Mark, task #2 is logged.",
    "Mark, how would you like me to proceed?", "Mark, Sean will take the UI items.",
    "Mark, the follow-up check was declined, so there is a small duplicate risk.",
])
def test_working_notes_fail_the_group_check(bad):
    assert grouppost.check(bad, "Mark Morrison")


@pytest.mark.asyncio
async def test_a_failing_draft_is_rewritten_once_and_a_second_failure_is_not_sent():
    calls = []

    async def good(system, prompt):
        calls.append(1)
        return "Mark, the Buyers tab is on its way. I'll send you a demo when it's ready."

    async def bad(system, prompt):
        calls.append(1)
        return "Mark, I've stopped. How should I proceed?"
    ok, text = await grouppost.ensure(CLOSING, "Mark Morrison", model=good)
    assert ok and text.startswith("Mark,") and len(calls) == 1
    calls.clear()
    ok, text = await grouppost.ensure(CLOSING, "Mark Morrison", model=bad)
    assert not ok and len(calls) == 1


# --- the fallback: Mark's 23:39 message ---------------------------------------------------------------

def mark_request(m):
    tid = m.store.create_task("Buyers", [])["id"]
    req = m.store.create_request(chat_id=GROUP, sender=f"telegram:{MARK}", sender_name="Mark Morrison",
                                 mode="telegram", subject="", original_message=MENTION, summary="do the above texts",
                                 scopes=["calendar"], prompt="build it", state="approved", task_id=tid)
    m.store.set_thread(GROUP, "idle", mode="telegram", meta=group_meta())
    return req


@pytest.mark.asyncio
async def test_a_run_that_ends_without_choosing_tells_aaron_only_and_the_group_nothing(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = mark_request(m)

    async def restructure(system, prompt):
        return ("Mark's request ended without an answer to him.\n\u2022 The Buyers tab MVP is logged as a task\n"
                "\u2022 The phase-2 spec is not logged\n\u2022 Mark's dashboard comments are not logged")
    monkeypatch.setattr(prepare, "ask_model", restructure)
    m.executor.result = {"ok": False, "final_status": CLOSING, "outcome": "none", "answered_requester": False,
                         "tool_calls": [], "raw": CLOSING, "summary": ""}
    await m.execute(req)
    await asyncio.sleep(0.2)
    assert to_group(channel) == [], to_group(channel)
    mine = to_owner(channel)
    assert mine, "Aaron must hear about it"
    said = "\n".join(t for _, t, _ in mine)
    assert "I've stopped" not in said
    assert not any(blob.is_blob(t) for _, t, _ in mine), mine
    # One question, with buttons for the real choices (at most four).
    asked = [x for x in mine if "ask_request_id" in x[2] or x[2].get("telegram_buttons")]
    assert asked, mine
    labels = [b["text"] for row in asked[-1][2].get("telegram_buttons", []) for b in row]
    assert 1 <= len([lb for lb in labels if lb in ("Tell Mark what was done", "Try again", "Leave it")]) <= 4
    assert m.store.get_request(req.id).state == "pending"
    await m.close_all()


@pytest.mark.asyncio
async def test_a_group_reply_that_fails_the_check_is_not_posted(tmp_path, monkeypatch):
    from inkbox_claude.gate import runguard
    m, channel = build(tmp_path, monkeypatch)
    req = mark_request(m)
    token = runguard.bind(req.id)
    try:
        sent = await m.send(GROUP, CLOSING, "telegram", group_meta())
    finally:
        runguard.unbind(token)
    assert sent is not None and to_group(channel) == []
    assert any("Not posted" in t for _, t, _ in to_owner(channel))
    await m.close_all()


@pytest.mark.asyncio
async def test_a_good_group_reply_still_goes_to_the_asker(tmp_path, monkeypatch):
    from inkbox_claude.gate import runguard
    m, channel = build(tmp_path, monkeypatch)
    req = mark_request(m)
    token = runguard.bind(req.id)
    try:
        await m.send(GROUP, "Mark, I'm starting the Buyers tab now. I'll send you a demo when it's ready.",
                     "telegram", group_meta())
    finally:
        runguard.unbind(token)
    assert [t for _, t in to_group(channel)] == [
        "Mark, I'm starting the Buyers tab now. I'll send you a demo when it's ready."]
    await m.close_all()


@pytest.mark.asyncio
async def test_nothing_aaron_reads_is_a_blob(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver(CARD, kind="notice")
    sent = to_owner(channel)
    assert sent and not any(blob.is_blob(t) for _, t, _ in sent), sent
    await m.close_all()


# --- build requests ---------------------------------------------------------------------------------

def test_do_the_above_from_a_teammate_is_a_build_request():
    assert buildreq.is_build_request(MENTION)
    assert buildreq.is_build_request("Send me a demo when it's ready.")
    assert not buildreq.is_build_request(MENTION, from_owner=True)
    assert not buildreq.is_build_request("what time is the meeting")
    q = buildreq.question("Mark Morrison", MENTION)
    assert q.startswith("Mark wants this built") and len(buildreq.OPTIONS) <= 4
    assert buildreq.OPTIONS == ["Start the build", "Log it as a task", "Leave it"]


def test_the_run_prompt_carries_the_build_and_partial_failure_rules():
    assert "ask_aaron" in buildreq.RUN_RULE and "Log it as a task" in buildreq.RUN_RULE
    assert "Never report the failure" in buildreq.PARTIAL_FAILURE_RULE
