"""A run that reaches its step limit, or repeats one call, stops and asks once (gate/steplimit.py)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from inkbox_claude import telegram
from inkbox_claude.gate import cardtemplates, followbuttons, steplimit
from tests.test_followup_phrases import _base_manager
from tests.test_restored_private_chat import _last_message_there
from tests.quiet import until_quiet

OWNER = "42"


# ---- the repeat watch ----------------------------------------------------------------------------

def test_the_same_call_gets_one_nudge_then_the_run_stops():
    w = steplimit.RepeatWatch()
    seen = [w.see("mcp__x__get_status", {"id": 1}) for _ in range(steplimit.NUDGE_AT + 1)]
    assert seen == [""] * (steplimit.NUDGE_AT - 1) + ["nudge", "stop"]
    assert w.stopped == "mcp__x__get_status"


def test_a_different_call_in_between_starts_the_count_again():
    w = steplimit.RepeatWatch()
    for _ in range(steplimit.NUDGE_AT - 1):
        assert w.see("Read", {"file_path": "/a"}) == ""
    assert w.see("Read", {"file_path": "/b"}) == ""
    for _ in range(steplimit.NUDGE_AT - 2):
        assert w.see("Read", {"file_path": "/a"}) == ""
    # Same tool, other arguments: not a repeat.
    assert all(w.see("mcp__x__get_status", {"id": i}) == "" for i in range(20))
    assert not w.stopped


def test_after_its_one_nudge_a_run_that_loops_again_is_stopped():
    w = steplimit.RepeatWatch()
    for _ in range(steplimit.NUDGE_AT):
        w.see("Bash", {"command": "sleep 5; curl x"})
    assert w.nudged and not w.stopped
    w.see("mcp__x__other", {})
    out = [w.see("Bash", {"command": "ls"}) for _ in range(steplimit.NUDGE_AT)]
    assert out[-1] == "stop" and w.stopped == "Bash"


def test_the_hook_refuses_with_a_nudge_and_then_ends_the_run():
    w = steplimit.RepeatWatch()
    for _ in range(steplimit.NUDGE_AT - 1):
        assert w.hook_output("mcp__x__list_things", {"q": "a"}) == {}
    nudge = w.hook_output("mcp__x__list_things", {"q": "a"})
    assert nudge["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "list_things" in nudge["hookSpecificOutput"]["permissionDecisionReason"]
    assert "continue_" not in nudge
    stop = w.hook_output("mcp__x__list_things", {"q": "a"})
    assert stop["continue_"] is False and stop["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_why_a_run_ended_early():
    w = steplimit.RepeatWatch()
    assert steplimit.reason_of(SimpleNamespace(subtype="error_max_turns"), w) == steplimit.TURNS
    assert steplimit.reason_of(SimpleNamespace(subtype="success"), w) == ""
    assert steplimit.reason_of(None, None) == ""
    w.stopped = "Bash"
    assert steplimit.reason_of(SimpleNamespace(subtype="success"), w) == steplimit.LOOP


# ---- the card ------------------------------------------------------------------------------------

def test_the_card_is_a_headline_and_two_buttons():
    t = cardtemplates.TEMPLATES["step limit"]
    assert t.verb == "Keep going" and t.buttons == ("{verb}", "Stop here")
    req = SimpleNamespace(id=9, summary="Find the quarterly deck", original_message="")
    assert steplimit.headline(req, steplimit.TURNS) == f"“Find the quarterly deck” stopped early — {steplimit.MAX_TURNS} steps used"
    assert steplimit.headline(req, steplimit.LOOP) == "“Find the quarterly deck” stopped early — same step repeated"
    assert [[b["text"] for b in r] for r in steplimit.buttons(9)] == [["Keep going", "Stop here"]]
    assert [b["callback_data"] for b in steplimit.buttons(9)[0]] == ["follow:9:keep", "follow:9:stop"]


def test_only_ordinary_requests_are_asked():
    st = {"step_limit": "turns"}
    assert steplimit.applies(SimpleNamespace(schedule_id=None, status={}), st)
    assert not steplimit.applies(SimpleNamespace(schedule_id=3, status={}), st)
    for key in ("followup_id", "goal_event", "feed_source", "prepare"):
        assert not steplimit.applies(SimpleNamespace(schedule_id=None, status={key: 1}), st)
    assert not steplimit.applies(SimpleNamespace(schedule_id=None, status={}), {})


# ---- end to end: the run stops, the card goes, Keep going resumes the same session ---------------

class StopsOnceExecutor:
    def __init__(self, reason):
        self.calls = []
        self.reason = reason

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            return {"ok": False, "step_limit": self.reason, "session_id": "sess-1", "session_saved_at": 9e12,
                    "summary": "half way", "final_status": "half way", "raw": "half way", "tool_calls": ["x"] * 30}
        return {"ok": True, "summary": "finished", "final_status": "finished", "raw": "finished", "tool_calls": ["x"]}


def _setup(tmp_path, reason):
    m, sent = _base_manager(tmp_path)
    m.approver_telegram_id = OWNER
    m.executor = StopsOnceExecutor(reason)
    chat = f"tg:{OWNER}"
    _last_message_there(m, chat, OWNER)
    task = m.store.create_task("Find the quarterly deck")
    from inkbox_claude.gate.manager import OWNER_THREAD
    inbound = m.store.add_message(OWNER_THREAD, "inbound", "find the quarterly deck", "telegram")
    req = m.store.create_request(chat_id=chat, sender=f"telegram:{OWNER}", sender_name="Owner", mode="telegram",
                                 subject="", original_message="find the quarterly deck",
                                 summary="Find the quarterly deck", scopes=[], prompt="find the quarterly deck",
                                 state="approved", task_id=task["id"], inbound_id=inbound)
    return m, sent, req


def _card(m, sent):
    rows = [s for s in sent if (s[3] or {}).get("telegram_buttons")]
    assert len(rows) == 1, sent
    return rows[0]


def _tap(m, monkeypatch, req, action, message_id="31"):
    row = m.store._db.execute("SELECT id, meta_json FROM outbox WHERE meta_json LIKE ? ORDER BY id DESC",
                              (f"%follow:{req.id}:keep%",)).fetchone()
    if row is not None and not m.store.outbox_by_provider_id(f"tg:{OWNER}:{message_id}"):
        m.store.set_outbox_state(row["id"], "sent", provider_message_id=f"tg:{OWNER}:{message_id}")

    async def answer(*_a, **_k):
        return None

    async def edit(*_a, **_k):
        return None
    monkeypatch.setattr(telegram, "answer_tap", answer)
    monkeypatch.setattr(telegram, "edit_message", edit)
    return {"id": "t", "from_id": OWNER, "is_bot": False, "chat_id": OWNER, "chat_type": "private",
            "message_id": message_id, "data": f"follow:{req.id}:{action}"}


def _telegram_on(monkeypatch):
    from inkbox_claude.gate import ownerroute
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda m: True)


def test_a_run_out_of_steps_asks_once_and_keep_going_resumes_its_session(tmp_path, monkeypatch):
    _telegram_on(monkeypatch)
    m, sent, req = _setup(tmp_path, steplimit.TURNS)

    async def go():
        await m.execute(m.store.get_request(req.id))
        chat, text, mode, meta = _card(m, sent)
        assert telegram.visible(text) == f"“Find the quarterly deck” stopped early\n\nBlocked: {steplimit.MAX_TURNS} steps used"
        assert [b["callback_data"] for r in meta["telegram_buttons"] for b in r] == [
            f"follow:{req.id}:keep", f"follow:{req.id}:stop"]
        assert m.store.get_request(req.id).state == "waiting"
        tap = _tap(m, monkeypatch, req, "keep")
        assert (await followbuttons.tap(m, tap))["result"] == "handled"
        for _ in range(200):
            if len(m.executor.calls) == 2 and m.store.get_request(req.id).state == "done":
                break
            await asyncio.sleep(0.02)
        assert (await followbuttons.tap(m, tap))["result"] == "already"
    asyncio.run(go())
    assert len(m.executor.calls) == 2
    again = m.executor.calls[1]
    assert again.get("resume_session") == "sess-1" and again.get("continuation") == "continue"
    assert m.store.get_request(req.id).state == "done"


def test_stop_here_ends_the_request_and_runs_nothing(tmp_path, monkeypatch):
    _telegram_on(monkeypatch)
    m, sent, req = _setup(tmp_path, steplimit.LOOP)

    async def go():
        await m.execute(m.store.get_request(req.id))
        _, text, _, _ = _card(m, sent)
        assert "Blocked: Same step repeated" in telegram.visible(text)
        assert (await followbuttons.tap(m, _tap(m, monkeypatch, req, "stop")))["result"] == "handled"
        await until_quiet()
    asyncio.run(go())
    assert len(m.executor.calls) == 1
    done = m.store.get_request(req.id)
    assert done.state == "done" and (done.status or {}).get("stopped_at_step_limit") == steplimit.LOOP
    assert not json.dumps(done.status or {}).count('"step_limit":')
