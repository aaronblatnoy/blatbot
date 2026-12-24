"""Work survives a restart (gate/carryon.py): every request that was under way carries on as itself.

The miss (2026-12-23): two steps of a goal, made ready and never started, were set to failed at a deploy, and a run cut
off mid-way was failed too, with a Try again button handed to its owner. Each test here leaves a request the way a
stopped service leaves it, builds a new manager over the same store (the restart), and looks at what became of it."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import carryon, codework, goals, goalwork, runguard, steplimit
from inkbox_claude.gate.manager import OWNER_THREAD
from scripts import restart_check
from tests.test_followup_phrases import RecordingExecutor, _base_manager

OWNER, OTHER, GROUP = "42", "4242", "-100"
ANSWER = {"ok": True, "engine": "claude:opus", "summary": "The park is free on Sunday.", "raw": "x",
          "final_status": "The park is free on Sunday.", "tool_calls": []}
READ, WRITE = "mcp__notes__search_notes", "mcp__crm__update_record"


class Executor(RecordingExecutor):
    """Remembers how each run was started, so a run that goes on is told from one that starts over."""

    def __init__(self, result=None):
        super().__init__(result)
        self.how = []
        self.late_runs = set()

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.how.append((req.id, kw.get("resume_session"), kw.get("continuation") or ""))
        return await super().run(req, context=context, prior_work=prior_work, model=model, **kw)


def start(tmp_path, result=None):
    """A service start over the store in tmp_path: a new manager, nothing in memory."""
    m, sent = _base_manager(tmp_path)
    m.approver_telegram_id = OWNER
    m.executor = Executor(result)
    return m, sent


@pytest.fixture(autouse=True)
def sessions(tmp_path, monkeypatch):
    """Saved sessions live in a folder of their own; `sessions(id)` makes one."""
    home = tmp_path / "claude"
    (home / "projects" / "p").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "dev"))
    monkeypatch.setenv("GATE_VAULT_CONTEXT", "off")
    runguard.reset()

    def make(sid, *lines):
        (home / "projects" / "p" / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        return sid
    return make


_N = [0]


def ask(m, state, status=None, *, chat=f"tg:{OWNER}", user=OWNER, age=0.0, summary="Plan the picnic", schedule=None):
    _N[0] += 1
    summary = f"{summary} {_N[0]}"
    task = m.store.create_task(summary)
    group = chat == f"tg:{GROUP}"
    m.store.set_thread(chat, "idle", "telegram", {
        "sender": f"telegram:{user}", "to": chat[3:], "telegram_chat_id": chat[3:],
        "conversation_kind": "group" if group else "direct", **({"group_title": "Picnic club"} if group else {})})
    req = m.store.create_request(chat_id=chat, sender=f"telegram:{user}", sender_name="Robin", mode="telegram",
                                 subject="", original_message=summary.lower(), summary=summary, scopes=[],
                                 prompt=summary, state=state, task_id=task["id"])
    if status is not None:
        m.store.set_state(req.id, state, status=status)
    if age:
        m.store._db.execute("UPDATE requests SET created_at=?, updated_at=? WHERE id=?",
                            (time.time() - age, time.time() - age, req.id))
        m.store._db.commit()
    return req.id


async def restart(m):
    await m.recover_interrupted()
    for _ in range(40):
        tasks = [t for t in list(m.__dict__.get("_carry_tasks") or ()) if not t.done()]
        if not tasks:
            break
        await asyncio.wait(tasks, timeout=3)


def go(tmp_path, leave, result=None):
    """leave(manager) -> request id, then the restart. Returns (new manager, what it sent, the request)."""
    before, _ = start(tmp_path)
    rid = leave(before)

    async def run():
        m, sent = start(tmp_path, result)
        await restart(m)
        return m, sent
    m, sent = asyncio.run(run())
    return m, sent, m.store.get_request(rid)


def words(sent):
    return " | ".join(str(row[1]) for row in sent)


# -- running -----------------------------------------------------------------------------------------------------

def test_a_run_cut_off_goes_on_in_its_own_session_and_answers(tmp_path, sessions):
    sid = sessions("live-1", {"type": "user"})
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {"tool_calls": [READ], carryon.LIVE_SESSION: sid}),
                      ANSWER)
    assert m.executor.how == [(req.id, sid, carryon.GO_ON)]
    assert req.state == "done"
    assert "restart" not in words(sent).lower() and len(m.store.recent_requests()) == 1


def test_a_run_with_no_session_left_starts_over_when_it_changed_nothing(tmp_path):
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {"tool_calls": [READ]}))
    assert m.executor.how == [(req.id, None, "")] and req.state == "done"
    assert "restart" not in words(sent).lower()


def test_a_run_that_changed_something_and_lost_its_session_waits_on_keep_going(tmp_path):
    before, _ = start(tmp_path)
    rid = ask(before, "running", {"tool_calls": [WRITE]})

    async def run():
        m, sent = start(tmp_path)
        await restart(m)
        req = m.store.get_request(rid)
        assert (m.executor.ran, req.state) == ([], "waiting") and len(sent) == 1        # never failed, never done twice
        assert await steplimit.decide(m, req, steplimit.KEEP)
        for _ in range(100):
            if m.store.get_request(rid).state == "done":
                break
            await asyncio.sleep(0.02)
        return m
    m = asyncio.run(run())
    assert m.executor.ran == [rid] and m.store.get_request(rid).state == "done"


def test_the_session_that_cannot_be_opened_again_gives_way_to_a_fresh_start(tmp_path, sessions):
    sid = sessions("live-2", {"type": "user"})
    before, _ = start(tmp_path)
    rid = ask(before, "running", {"tool_calls": [READ], carryon.LIVE_SESSION: sid})

    async def run():
        m, sent = start(tmp_path)
        answers = [{"ok": False, "resume_failed": True, "error": "no such session"},
                   {"ok": True, "summary": "Sunday.", "tool_calls": [], "raw": "x"}]

        async def executor_run(req, **kw):
            m.executor.how.append(kw.get("resume_session"))
            return answers.pop(0)
        m.executor.run = executor_run
        await restart(m)
        return m
    m = asyncio.run(run())
    assert m.executor.how == [sid, ""] and m.store.get_request(rid).state == "done"


def test_a_run_past_its_live_wait_goes_on_too(tmp_path, sessions):
    sid = sessions("live-3", {"type": "user"})
    m, _, req = go(tmp_path, lambda b: ask(b, "running", {"running": True, "timed_out": True, "ok": False,
                                                          "tool_calls": [READ], carryon.LIVE_SESSION: sid}))
    assert req.state == "done" and m.executor.how[0][1] == sid


def test_a_service_that_keeps_stopping_waits_before_it_starts_the_run_again(tmp_path):
    now = time.time()
    before, _ = start(tmp_path)
    rid = ask(before, "running", {carryon.KEY: {"at": [now - 60, now - 40, now - 20], "asked_at": now - 90}})

    async def run():
        m, _ = start(tmp_path)
        await m.recover_interrupted()
        await asyncio.sleep(0.05)
        return m
    m = asyncio.run(run())
    assert m.executor.ran == [] and m.store.get_request(rid).state == "approved"


def test_a_run_whose_caller_delivers_its_result_is_carried_on_quietly(tmp_path):
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {carryon.QUIET: True}))
    assert req.state == "done" and sent == []


def test_work_the_system_started_itself_starts_over_from_its_own_prompt(tmp_path, sessions):
    sid = sessions("feed", {"type": "user"})
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {"feed_source": "mail", carryon.LIVE_SESSION: sid}))
    assert [(rid, words) for rid, _, words in m.executor.how] == [(req.id, "")] and req.state == "done"


# -- approved ----------------------------------------------------------------------------------------------------

def test_an_approved_request_that_never_started_starts(tmp_path):
    m, _, req = go(tmp_path, lambda b: ask(b, "approved"))
    assert m.executor.ran == [req.id] and req.state == "done"


def _answered(m, monkeypatch=None):
    calls = []

    class Caller:
        async def perform(self, tool, args):
            calls.append((tool, args))
            return {"ok": True, "summary": "Changed.", "tool_calls": [tool], "raw": ""}
    m.caller, m.jev_agent = Caller(), None
    return calls


@pytest.mark.parametrize("state,extra,age,done", [
    ("approved", {}, 0, True),                                              # his yes landed, nothing had begun
    ("approved", {}, 3600, False),                                          # the same, long ago: he presses again
    ("running", {carryon.CARRYING: {"tool": WRITE, "at": 1.0}}, 0, False),  # cut in the middle: never twice
])
def test_an_approved_write(tmp_path, state, extra, age, done):
    before, _ = start(tmp_path)
    status = {"confirm": {"tool": WRITE, "args": {"id": 7}, "kind": "destructive", "about": ["The guest list"]}, **extra}
    rid = ask(before, state, status, age=age)

    async def run():
        m, sent = start(tmp_path)
        calls = _answered(m)
        await restart(m)
        return m, sent, calls
    m, sent, calls = asyncio.run(run())
    req = m.store.get_request(rid)
    assert calls == ([(WRITE, {"id": 7})] if done else [])
    assert req.state == ("done" if done else "pending")
    if not done:
        assert (req.status["confirm"]["args"], carryon.CARRYING in req.status) == ({"id": 7}, False)
        assert "its card is open again" in words(sent)


def test_a_merge_cut_off_is_carried_out_again_because_a_merged_one_is_found_merged(tmp_path, monkeypatch):
    asked = []

    async def merge(manager, req, args):
        asked.append(args["pr"])
        return {"ok": True, "summary": "Merged", "tool_calls": [codework.MERGE_TOOL]}
    monkeypatch.setattr(codework, "perform_merge", merge)
    pr = "https://github.com/example/picnic/pull/3"
    _, _, req = go(tmp_path, lambda b: ask(b, "running", {
        "confirm": {"tool": codework.MERGE_TOOL, "args": {"pr": pr, "repo": "example/picnic"}, "kind": "merge"},
        carryon.CARRYING: {"tool": codework.MERGE_TOOL}}))
    assert asked == [pr] and req.state == "done"


def test_an_agent_session_left_running_is_picked_up_never_started_twice(tmp_path, monkeypatch):
    from inkbox_claude.gate import agentmux, devwork, reporesolve, workactions
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0", "pid": "1"})
    monkeypatch.setattr(workactions, "agent_available", lambda repo=False: True)
    runs = []

    async def resolve(repo, brief=""):
        return reporesolve.Resolution(slug="example/picnic")

    async def dev(asked, **kw):
        runs.append(kw)
        return devwork.DevResult(ok=True, summary="Built", session=kw.get("session", ""))
    monkeypatch.setattr(reporesolve, "resolve", resolve)
    monkeypatch.setattr(devwork, "run", dev)
    monkeypatch.setattr(devwork, "repo_guard_blocked", lambda ask: False)

    def leave(b):
        rid = ask(b, "running", {"confirm": {"tool": workactions.START_AGENT, "kind": "agent",
                                             "args": {"brief": "Build the page", "repo": "example/picnic"}},
                                 carryon.CARRYING: {"tool": workactions.START_AGENT}})
        name = agentmux.reserve("code", rid)
        (tmp_path / "wt").mkdir()
        agentmux._save({"name": name, "dir": str(agentmux._folder(name)), "cwd": str(tmp_path / "wt"), "req_id": rid,
                        "state": "running", "started_at": time.time()})
        return rid
    _, _, req = go(tmp_path, leave)
    assert runs == [{"req_id": req.id, "session": f"{agentmux.prefix()}-code-{req.id}"}] and req.state == "done"


# -- waiting on a card or a question -----------------------------------------------------------------------------

HIS = f"tg:{OWNER}"


def _carded(m, rid):
    """Its card went out: the row a card leaves in the outbox."""
    m.store.set_outbox_state(m.store.add_outbox(HIS, HIS, "telegram", "Do it?", {"ask_request_id": rid}, "approval"), "sent")


def test_a_waiting_card_is_untouched_and_its_yes_still_carries_it_out(tmp_path):
    before, _ = start(tmp_path)
    status = {"confirm": {"tool": WRITE, "args": {"id": 9}, "kind": "destructive", "about": ["The guest list"]}}
    rid = ask(before, "pending", status)
    _carded(before, rid)

    async def run():
        m, sent = start(tmp_path)
        calls = _answered(m)
        await restart(m)
        kept = m.store.get_request(rid)
        assert (kept.state, kept.status["confirm"], sent) == ("pending", status["confirm"], [])
        assert (await m.decide_request(rid, "yes"))["ok"]
        for _ in range(100):
            if m.store.get_request(rid).state == "done":
                break
            await asyncio.sleep(0.02)
        return m, calls
    m, calls = asyncio.run(run())
    assert calls == [(WRITE, {"id": 9})] and m.store.get_request(rid).state == "done"


def test_an_answer_that_never_reached_its_run_is_given_to_it(tmp_path, sessions):
    sid = sessions("parked", {"attachment": {"type": "hook_deferred_tool", "toolUseID": "t1"}})
    m, _, req = go(tmp_path, lambda b: ask(b, "approved", {
        "deferred": {"id": "t1", "kind": "ask", "session_id": sid, "input": {"question": "Which park?"}},
        "deferred_decision": {"id": "t1", "allow": True, "answer": "The north one"}}))
    assert m.executor.how[0][:2] == (req.id, sid) and req.state == "done"


def test_an_approved_send_of_a_paused_run_cut_off_in_the_middle_comes_back_as_a_card(tmp_path, sessions):
    sid = sessions("parked", {"attachment": {"type": "hook_deferred_tool", "toolUseID": "t2"}})
    held = {"tool": "mcp__mail__send_message", "args": {"to": "dana@example.com", "text": "Sunday?"}, "kind": "send",
            "about": ["dana@example.com"]}
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {
        "confirm": held, "deferred": {"id": "t2", "kind": "send", "session_id": sid, "name": held["tool"],
                                      "input": held["args"]},
        "deferred_decision": {"id": "t2", "allow": True}}))
    assert m.executor.ran == [] and req.state == "pending" and "deferred_decision" not in req.status
    assert "its card is open again" in words(sent)


def test_the_same_run_goes_on_when_its_send_had_been_carried_out(tmp_path, sessions):
    sid = sessions("done", {"attachment": {"type": "hook_deferred_tool", "toolUseID": "t3"}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t3"}]}})
    m, _, req = go(tmp_path, lambda b: ask(b, "running", {
        "deferred": {"id": "t3", "kind": "send", "session_id": sid}, "tool_calls": [],
        "deferred_decision": {"id": "t3", "allow": True}}))
    assert m.executor.how == [(req.id, sid, carryon.GO_ON)] and req.state == "done"


# -- a goal's step -----------------------------------------------------------------------------------------------

def _goal_step(m, **status):
    """A goal of the owner's with one step made ready as a request (goalwork.start_event leaves it so)."""
    gid = int(goals.create(m.store, title="Picnic page", outcome="The picnic page is live")["id"])
    task = m.store.create_task("Picnic page: read the bookings")
    req = m.store.create_request(chat_id=OWNER_THREAD, sender=f"goal:{gid}", sender_name="Goal", mode="imessage",
                                 subject="", original_message="step", summary="Read the bookings", scopes=[],
                                 prompt="step", state="approved", task_id=task["id"])
    m.store.set_state(req.id, "approved", status={"origin": goalwork.ORIGIN, "goal_event": {
        "goal_id": gid, "activity": {"id": "read", "text": "Read the bookings"}, "attempt": 1}, **status})
    goals._set(m.store, gid, status="active", checklist=[
        {"id": "read", "text": "Read the bookings", "kind": "action", "state": "running", "request_id": req.id,
         "after": [], "hours": 1}])
    return req.id


def test_a_goal_step_that_never_started_starts_as_itself(tmp_path):
    """The two requests of 2026-12-23: made ready, their inbox event ended without starting them, then a deploy."""
    async def run():
        before, _ = start(tmp_path)
        rid = _goal_step(before)
        m, sent = start(tmp_path)
        await m.recover_interrupted()
        for _ in range(100):
            if m.store.get_request(rid).state == "done":
                break
            await asyncio.sleep(0.02)
        return m, sent, rid
    m, sent, rid = asyncio.run(run())
    assert m.executor.ran == [rid] and m.store.get_request(rid).state == "done"
    assert "restart" not in words(sent).lower() and len(m.store.recent_requests()) == 1


def test_a_goal_step_waiting_on_its_card_is_untouched_and_its_yes_works(tmp_path):
    async def run():
        before, _ = start(tmp_path)
        rid = _goal_step(before, confirm={"tool": WRITE, "args": {"id": 1}, "kind": "destructive", "about": ["Bookings"]})
        before.store.set_state(rid, "pending")
        _carded(before, rid)
        m, sent = start(tmp_path)
        calls = _answered(m)
        await restart(m)
        assert m.store.get_request(rid).state == "pending" and sent == []
        assert (await m.decide_request(rid, "yes"))["ok"]
        for _ in range(100):
            if m.store.get_request(rid).state == "done":
                break
            await asyncio.sleep(0.02)
        return m.store.get_request(rid).state, calls
    assert asyncio.run(run()) == ("done", [(WRITE, {"id": 1})])


# -- never late ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("age,goes", [(60, True), (3600, False)])
def test_an_answer_owed_to_a_group_goes_out_only_while_the_ask_is_fresh(tmp_path, age, goes):
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {"tool_calls": [READ]}, chat=f"tg:{GROUP}", age=age),
                      ANSWER)
    there = [row for row in sent if row[0] == f"tg:{GROUP}"]
    held = [r for r in m.store.pending() if (r.status or {}).get("held_message")]
    assert bool(there) is goes and bool(held) is not goes
    if held:
        assert "The park is free" in held[0].status["held_message"]["text"]


def test_his_own_old_ask_is_answered_in_his_own_chat(tmp_path):
    m, sent, req = go(tmp_path, lambda b: ask(b, "running", {"tool_calls": [READ]}, age=7200),
                      ANSWER)
    assert req.state == "done" and not m.store.pending()


# -- what a deploy would disturb ----------------------------------------------------------------------------------

def test_the_check_before_a_deploy(tmp_path, sessions):
    m, _ = start(tmp_path)
    ask(m, "running", {"tool_calls": [READ], carryon.LIVE_SESSION: sessions("s", {"type": "user"})})
    ask(m, "approved")
    ask(m, "pending", {"confirm": {"tool": WRITE, "args": {}}})
    assert restart_check.lines(m.store)[0] == []
    busy = ask(m, "running", {"confirm": {"tool": WRITE, "args": {}}, carryon.CARRYING: {"tool": WRITE}})
    bad, fine = restart_check.lines(m.store)
    assert len(bad) == 1 and bad[0].startswith(f"#{busy} running") and len(fine) == 2
