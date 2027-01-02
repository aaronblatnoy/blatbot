"""A write the owner approved that fails is said to him, in that chat, at once, with its next step (gate/failedwrite.py).

The miss replayed on made-up data: an open merge card, his typed yes, and the code host refusing the merge because the
branch conflicts with the default branch. Before, the outcome was only written into the card (an edit: nothing sent),
the direct-message floor said "Got it. I'll come back to you on this." and nothing came back.

Now: exactly one message names what failed and why; under a conflict it carries Update and merge and Skip, each
press its own answer event in the inbox; the floor says nothing in a turn whose outcome was said, and says the outcome
itself when only a card showed it; the floor's line is written down once; and a failed approved write of another
kind is told the same way.

A real manager on a throwaway store; the router, the runner, the code host and the coding agent are fakes. Every
person, repository and address is invented. No network.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import cardanswer, codework, devwork, dmfloor, failedwrite, followbuttons, ignoretask, wording
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput

from test_gate import make_manager

TG = "700100"
CHAT = f"tg:{TG}"
TG_META = {"sender": f"telegram:{TG}", "to": TG, "telegram_chat_id": TG, "telegram_user_id": TG,
           "conversation_kind": "direct"}
PR = "https://github.com/club-org/tail-api/pull/9"
REFUSED = ("X Pull request club-org/tail-api#9 is not mergeable: the merge commit cannot be cleanly created. To have "
           "the pull request merged after all the requirements have been met, add the `--auto` flag.")
CAL = "mcp__example-calendar__create_event"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    dmfloor.reset()
    monkeypatch.setattr(dmfloor, "LATER_S", 0.0)
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "devwork"))
    monkeypatch.setenv("ASKS_CHANNEL", "telegram")          # his cards and updates in his Telegram chat with the bot
    monkeypatch.setenv("UPDATES_CHANNEL", "telegram")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")      # never used: every send goes to the fake
    codework._tasks.clear()
    edits, answers = [], []

    async def edit_message(chat_id, message_id, text, **kw):
        edits.append((str(chat_id), str(message_id), text))

    async def answer_tap(cid, text=""):
        answers.append(text)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    yield SimpleNamespace(edits=edits, answers=answers)
    dmfloor.reset()


@pytest.fixture
def host(monkeypatch):
    """The code host: merges refused for a conflict until `fixed`, then merged."""
    state = SimpleNamespace(fixed=False, merges=0, calls=[])

    async def gh(args, timeout=60.0):
        state.calls.append(args)
        if args[:2] == ["pr", "merge"]:
            state.merges += 1
            await asyncio.sleep(0.02)
            return (0, "merged") if state.fixed else (1, REFUSED)
        if args[:2] == ["pr", "view"]:
            merged = state.fixed and state.merges and "--jq" not in args
            if "--jq" in args:
                return 0, "blatbot/dev-7\n"
            return 0, json.dumps({"state": "MERGED" if merged else "OPEN"})
        return 1, "unexpected"
    monkeypatch.setattr(codework, "_gh", gh)
    return state


def owner_manager(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = TG
    m.jev_agent = None
    m.store.set_thread(CHAT, "idle", mode="telegram", meta={"telegram_chat_id": TG})
    return m, sent


def held(m, *, tool=codework.MERGE_TOOL, args=None, summary="Add Dana Lee to the member list", code=True):
    task = m.store.create_task("Club app member list", [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender=f"telegram:{TG}", sender_name="", mode="telegram",
                                 subject="", original_message="add dana to the member list", summary=summary,
                                 scopes=[], prompt="P", state="pending", task_id=task)
    if args is None:
        args = {"repo": "club-org/tail-api", "pr": PR, "summary": "adding Dana Lee to the member list"}
    status = {"confirm": {"tool": tool, "kind": "merge" if tool == codework.MERGE_TOOL else "write", "args": args}}
    if code:
        status["code"] = {"repo": "club-org/tail-api", "change": "Add Dana Lee to the member list.",
                          "branch": "blatbot/dev-7", "pr": PR, "state": "ready"}
    m.store.set_state(req.id, "pending", status=status)
    return m.store.get_request(req.id)


async def settle(n=40):
    for _ in range(n):
        await asyncio.sleep(0.02)


async def card_then_yes(m, req, words="yes"):
    """His card goes out (and is delivered, as the gateway does), then he types his yes in the same chat."""
    await m.send_approval_text(m.store.get_request(req.id))
    for row in m.store._db.execute("SELECT id FROM outbox WHERE status!='sent' OR provider_message_id IS NULL"):
        m.store.set_outbox_state(int(row["id"]), "sent", provider_message_id=f"{CHAT}:{500 + int(row['id'])}")
    mark = m.store._db.execute("SELECT COALESCE(MAX(id), 0) AS n FROM outbox").fetchone()["n"]
    await m.get(CHAT).handle_inbound(words, "telegram", dict(TG_META))
    await settle()
    return mark


def to_owner_after(m, mark):
    rows = m.store._db.execute("SELECT id, target, text, meta_json, provider_message_id FROM outbox WHERE id>? "
                               "ORDER BY id", (mark,)).fetchall()
    return [dict(r, meta=json.loads(r["meta_json"] or "{}")) for r in rows if r["target"] in (CHAT,)]


def buttons_of(row):
    return [b for line in row["meta"].get("telegram_buttons") or [] for b in line]


def floor_lines(m):
    lines = set(wording.DM_FLOOR_LINES.values())
    return [r for r in m.store._db.execute("SELECT text, role FROM messages WHERE kind='outbound'").fetchall()
            if r["text"] in lines]


def tap(rid, action, message_id):
    return {"id": f"cb-{rid}-{action}", "from_id": TG, "is_bot": False, "chat_id": TG, "chat_type": "private",
            "message_id": str(message_id), "data": f"code:{rid}:{action}"}


def answer_events(m, rid):
    rows = m.store._db.execute("SELECT * FROM inbox_events WHERE kind='answer' ORDER BY id").fetchall()
    return [json.loads(r["meta_json"])[cardanswer.FIELD] for r in rows if r["lane"] == cardanswer.lane(rid)]


# -- the miss: a merge he approved by a typed yes, refused for a conflict ---------------------------------------

def failed_merge(tmp_path, host):
    m, _sent = owner_manager(tmp_path)
    req = held(m)
    mark = asyncio.run(card_then_yes(m, req))
    return m, req, mark


def test_a_merge_refused_for_a_conflict_is_said_once_in_that_chat_with_what_and_why(tmp_path, host, _fresh):
    m, req, mark = failed_merge(tmp_path, host)
    assert host.merges == 1 and m.store.get_request(req.id).state == "failed"
    said = to_owner_after(m, mark)
    assert len(said) == 1, [r["text"] for r in said]
    text = telegram.visible(said[0]["text"])
    assert text.startswith(failedwrite.header({"tool": codework.MERGE_TOOL}))
    assert "Tried: Merge “adding Dana Lee to the member list” in club-org/tail-api" in text
    assert ("Blocked: The change conflicts with what is now on the default branch, so it cannot be merged as it is"
            in text)
    assert PR in text
    assert "--auto" not in text and "mcp__" not in text and "#9" not in text      # never the raw error
    assert said[0]["meta"].get("failure_request_id") == req.id
    # The card itself says it plainly too (an edit of the card; the message above is what he hears).
    assert any(failedwrite.header({"tool": codework.MERGE_TOOL}) in e[2] for e in _fresh.edits)


def test_the_floor_says_nothing_in_a_turn_whose_outcome_was_said(tmp_path, host):
    m, req, mark = failed_merge(tmp_path, host)
    assert not any(r["text"] == wording.dm_floor_line("taken") for r in to_owner_after(m, mark))
    assert floor_lines(m) == []


def test_a_conflict_offers_update_and_merge_and_skip(tmp_path, host):
    m, req, mark = failed_merge(tmp_path, host)
    shown = buttons_of(to_owner_after(m, mark)[0])
    assert [b["text"] for b in shown] == [failedwrite.UPDATE_LABEL, failedwrite.SKIP_LABEL]
    assert [b["callback_data"] for b in shown] == [codework.UPDATE_DATA.format(req.id),
                                                   codework.SKIP_DATA.format(req.id)]


def _message_id(m, mark):
    row = to_owner_after(m, mark)[0]
    m.store.set_outbox_state(int(row["id"]), "sent", provider_message_id=f"{CHAT}:900")
    return 900


def test_update_and_merge_is_its_own_approved_inbox_event_and_merges_when_the_branch_is_up_to_date(
        tmp_path, host, monkeypatch):
    m, req, mark = failed_merge(tmp_path, host)
    message_id = _message_id(m, mark)
    runs = []

    async def run(ask, **kw):
        runs.append((ask, kw))
        host.fixed = True                      # the session merged the default branch in and pushed
        return devwork.DevResult(True, pr_url=PR, branch=kw.get("branch") or "", summary="")
    monkeypatch.setattr(devwork, "run", run)
    after = m.store._db.execute("SELECT COALESCE(MAX(id), 0) AS n FROM outbox").fetchone()["n"]

    async def press():
        out = await followbuttons.tap(m, tap(req.id, "update", message_id))
        await codework._tasks[req.id]
        await settle()
        return out
    out = asyncio.run(press())
    assert out["result"] == "handled"
    events = answer_events(m, req.id)
    assert len(events) == 1
    assert events[0]["choice"] == cardanswer.CODE_UPDATE
    assert events[0]["approved"] is True and events[0]["ignored"] is False
    assert events[0]["origin"]["surface"] == "telegram card"
    # The session works on the PR's own branch, told to bring it up to date and resolve the conflicts.
    assert len(runs) == 1
    ask, kw = runs[0]
    assert kw["branch"] == "blatbot/dev-7" and kw["mode"] == "pr"
    assert codework.UPDATE_NOTE in ask.task
    # His press approved exactly that work: the merge follows with no second card, once, and he hears it.
    assert host.merges == 2
    fresh = m.store.get_request(req.id)
    assert fresh.state == "done"
    assert (fresh.status or {}).get(ignoretask.APPROVAL, {}).get("choice") == cardanswer.CODE_UPDATE
    said = [r["text"] for r in to_owner_after(m, after)]
    assert any("Bringing the branch up to date in club-org/tail-api" in telegram.visible(t) for t in said)
    assert any(t == f"Merged {PR}" for t in said)
    assert not any(r["meta"].get("ask_request_id") == req.id for r in to_owner_after(m, after))   # no new card


def test_skip_is_its_own_ignored_inbox_event_and_starts_nothing(tmp_path, host, monkeypatch):
    m, req, mark = failed_merge(tmp_path, host)
    message_id = _message_id(m, mark)
    run = AsyncMock()
    monkeypatch.setattr(devwork, "run", run)
    out = asyncio.run(followbuttons.tap(m, tap(req.id, "skip", message_id)))
    assert out["result"] == "handled"
    events = answer_events(m, req.id)
    assert [e["choice"] for e in events] == [cardanswer.CODE_SKIP]
    assert events[0]["ignored"] is True and events[0]["approved"] is False
    assert not run.called and req.id not in codework._tasks and host.merges == 1
    fresh = m.store.get_request(req.id)
    assert (fresh.status or {}).get(ignoretask.MARK) and not codework.can_update(fresh)
    # A second press of either button does nothing more.
    again = asyncio.run(followbuttons.tap(m, tap(req.id, "update", message_id)))
    assert again["result"] in ("already", "stale") and not run.called


def test_a_press_from_anyone_else_is_refused(tmp_path, host):
    m, req, mark = failed_merge(tmp_path, host)
    message_id = _message_id(m, mark)
    stranger = {**tap(req.id, "update", message_id), "from_id": "700999"}
    assert asyncio.run(followbuttons.tap(m, stranger))["result"] == "refused"
    assert answer_events(m, req.id) == []


# -- the floor ------------------------------------------------------------------------------------------------

def test_an_approved_merge_shown_only_on_its_card_is_said_by_the_floor_once(tmp_path, host):
    host.fixed = True
    m, _sent = owner_manager(tmp_path)
    req = held(m)
    mark = asyncio.run(card_then_yes(m, req))
    assert m.store.get_request(req.id).state == "done"
    said = [r["text"] for r in to_owner_after(m, mark)]
    assert said == [f"Merged {PR}"]                    # the outcome, not "I'll come back to you"
    assert [r["role"] for r in floor_lines(m)] == []


def test_the_floor_line_is_sent_once_and_written_down_once(tmp_path):
    import time
    m, sent = owner_manager(tmp_path)
    session = m.get(CHAT)
    session.mode, session.reply_meta = "telegram", dict(TG_META)
    arrived = time.time()
    session.inbound_id = m.store.add_message(session.record_id, "inbound", "and the receipts too", "telegram")
    task = m.store.create_task("Invoices", [])["id"]
    m.store.create_request(chat_id=OWNER_THREAD, sender=f"telegram:{TG}", sender_name="", mode="telegram",
                           subject="", original_message="pull the invoices", summary="Pull the invoices", scopes=[],
                           prompt="P", state="running", task_id=task)       # his message went into this work

    async def go():
        said = await dmfloor.after_inbound(m, session, "and the receipts too", arrived)
        await settle()
        return said
    assert asyncio.run(go()) == "taken"
    line = wording.dm_floor_line("taken")
    assert [t for c, t, _mode, _meta in sent if c == CHAT] == [line]           # sent once
    rows = m.store._db.execute("SELECT role FROM messages WHERE kind='outbound' AND text=?", (line,)).fetchall()
    assert [r["role"] for r in rows] == ["floor"]                              # and written down once


def test_an_answer_to_him_is_written_down_once(tmp_path):
    m, sent = owner_manager(tmp_path)
    m.router.next = RouterOutput(reply="Nothing new since this morning.", request=None)

    async def go():
        await m.get(CHAT).handle_inbound("anything new?", "telegram", dict(TG_META))
        await settle()
    asyncio.run(go())
    rows = m.store._db.execute("SELECT role FROM messages WHERE kind='outbound' AND text=?",
                               ("Nothing new since this morning.",)).fetchall()
    assert [r["role"] for r in rows] == ["answer"]


# -- every kind of approved write -----------------------------------------------------------------------------

def test_a_failed_approved_write_of_another_kind_is_told_the_same_way(tmp_path):
    m, sent = owner_manager(tmp_path)
    m.caller = SimpleNamespace(perform=AsyncMock(return_value={
        "ok": False, "error": "The calendar refused the event: the room is already booked at that time.",
        "tool_calls": [CAL]}))
    req = held(m, tool=CAL, args={"title": "Venue walkthrough", "start": "2030-03-07T10:00:00"},
               summary="Book the venue walkthrough", code=False)
    mark = asyncio.run(card_then_yes(m, req))
    assert m.store.get_request(req.id).state == "failed"
    said = to_owner_after(m, mark)
    assert len(said) == 1, [r["text"] for r in said]
    text = telegram.visible(said[0]["text"])
    assert text.startswith(failedwrite.header({"tool": CAL}))
    assert "Tried: " in text
    assert "Blocked: The calendar refused the event: the room is already booked at that time" in text
    assert buttons_of(said[0]) == []                  # no next step to offer here
    assert floor_lines(m) == []


def test_the_reason_is_the_tools_own_words_in_plain_form():
    merge = {"tool": codework.MERGE_TOOL, "args": {"repo": "club-org/tail-api", "pr": PR}}
    assert failedwrite.conflict(merge, {"error": f"Not merged: {REFUSED} {PR}"})
    assert not failedwrite.conflict(merge, {"error": f"Merged {PR}, but the deploy failed: build error"})
    said = failedwrite.reason(merge, {"error": f"Not merged: X Pull request is closed. {PR}"})
    assert said == "pull request is closed"
    other = {"tool": CAL}
    assert failedwrite.reason(other, {"error": "Timed out calling mcp__example-calendar__create_event."}) \
        .startswith("timed out calling")
    assert failedwrite.reason(other, {}) == wording.failure_in_words({})
