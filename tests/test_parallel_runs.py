"""Parallel chat requests use existing judgments and retain independent ownership."""
import asyncio

import pytest

from test_gate import FakePicker, approver_meta, make_manager
from inkbox_claude.gate import manager as gm, wording
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.router import RouterOutput
from inkbox_claude.gate.store import Store


class Picker(FakePicker):
    def __init__(self):
        super().__init__(choice="new")
        self.action = True
        self.clear = True

    async def judge_actionable(self, **kw):
        return {"actionable": self.clear, "p": 1.0}


class ExecutorBarrier:
    def __init__(self):
        self.started = {}
        self.release = {}
        self.steers = []
        self.failed = set()

    async def run(self, req, **kw):
        self.release[req.id] = asyncio.Event()
        self.started[req.id] = req
        await self.release[req.id].wait()
        return {"ok": req.id not in self.failed, "summary": f"result-{req.id}",
                "error": "nothing found" if req.id in self.failed else "",
                "raw": f"result-{req.id}", "tool_calls": ["WebSearch"]}

    def steer(self, rid, text):
        self.steers.append((rid, text))
        return True


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, sent = make_manager(tmp_path)
    m.task_picker = Picker()
    m.router_defines_requests = False
    m.executor = ExecutorBarrier()
    # Keep result phrasing deterministic while still exercising the real result path.
    async def route(**kw):
        if kw.get("action") is False:
            note = next((h["text"] for h in reversed(kw["history"])
                         if "Result:\nresult-" in h.get("text", "")), "")
            return RouterOutput(reply=note.split("Result:\n")[-1])
        return RouterOutput(reply="On it.", task_title=kw.get("message", "Work"))
    m.router.route = route
    return m, sent


async def wait_for(predicate):
    for _ in range(300):
        if predicate():
            return
        await asyncio.sleep(0.01)
    assert predicate(), "background work did not reach expected state"


async def ask(m, text):
    await m.get("robin").handle_inbound(text, "imessage", approver_meta(), raise_errors=True)
    await asyncio.sleep(0)


async def start_two(m):
    await ask(m, "Find a flight to Riverton")
    await wait_for(lambda: 1 in m.executor.started)
    await ask(m, "Research a replacement dishwasher")
    await wait_for(lambda: 2 in m.executor.started)


async def finish(m):
    for event in m.executor.release.values():
        event.set()
    await wait_for(lambda: not m._run_tasks)


def test_new_work_runs_concurrently_and_finishes_with_own_results(setup):
    m, sent = setup
    async def go():
        await start_two(m)
        assert len(m.store.running_requests_for_thread("robin")) == 2
        assert m.executor.steers == []
        assert m._run_sessions[1] is not m._run_sessions[2]
        await finish(m)
    asyncio.run(go())
    assert [m.store.get_request(i).state for i in (1, 2)] == ["done", "done"]
    assert {"result-1", "result-2"} <= {text for _, text, *_ in sent}
    for rid in (1, 2):
        assert "answer" in m.store.responses_to(m.store.get_request(rid).inbound_id)



def test_same_task_followup_steers_that_run(setup):
    m, _ = setup
    async def go():
        await start_two(m)
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"
        await ask(m, "Use Delta for the flight")
        assert m.executor.steers[-1][0] == 1
        assert m.store.get_request(3) is None
        await finish(m)
    asyncio.run(go())


@pytest.mark.parametrize("choice,confidence,action,clear", [
    ("none", 1, True, True), ("new", .4, True, True),
    ("new", 1, False, True), ("new", 1, True, False),
])
def test_ambiguous_fragment_steers_latest(setup, choice, confidence, action, clear):
    m, _ = setup
    async def go():
        await start_two(m)
        m.task_picker.choice, m.task_picker.conf = choice, confidence
        m.task_picker.action, m.task_picker.clear = action, clear
        await ask(m, "Lga")
        assert m.executor.steers[-1][0] == 2
        await finish(m)
    asyncio.run(go())


@pytest.mark.parametrize("cap", [1, 2])
def test_cap_falls_back_to_existing_steering(setup, monkeypatch, cap):
    m, _ = setup
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", str(cap))
    async def go():
        await ask(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        if cap == 2:
            await ask(m, "Research a replacement dishwasher")
            await wait_for(lambda: 2 in m.executor.started)
        await ask(m, "Research a new camera")
        assert m.store.get_request(cap + 1) is None
        assert m.executor.steers[-1][0] == cap
        await finish(m)
    asyncio.run(go())


def test_failure_only_replays_its_own_messages(setup):
    m, _ = setup
    async def go():
        await start_two(m)
        m.task_picker.choice = f"T{m.store.task_id_for_request(2)}"
        await ask(m, "Use the narrower size")
        second_inbound = m.get("robin").inbound_id
        m.executor.failed.add(1)
        m.executor.release[1].set()
        await wait_for(lambda: 1 not in m._run_tasks)
        assert m.store.get_request(3) is None
        assert m.store.inbound_for_run(m.store.get_request(1), gm.OWNER_THREAD) == []
        assert [x["id"] for x in m.store.inbound_for_run(m.store.get_request(2), gm.OWNER_THREAD)] == [second_inbound]
        await finish(m)
    asyncio.run(go())


def test_progress_and_stop_disambiguate_two_runs(setup):
    m, sent = setup
    async def go():
        await start_two(m)
        m.task_picker.choice = "none"
        await ask(m, "status")
        assert "dishwasher" in sent[-1][1] and "Riverton" in sent[-1][1] and "#" not in sent[-1][1]
        await ask(m, "stop")
        assert sent[-1][1].startswith("Which one should I stop: ")
        assert len(m.store.running_requests_for_thread("robin")) == 2
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"
        await ask(m, "stop")
        assert m.store.get_request(1).state == "rejected"
        assert m.store.get_request(2).state == "running"
        await finish(m)
    asyncio.run(go())


def test_store_excludes_feeds_schedules_and_stale_runs(tmp_path):
    s = Store(str(tmp_path / "store.db"))
    def create(**kw):
        task_id = s.create_task("ask")["id"]
        return s.create_request(chat_id="chat", sender="s", sender_name="S", mode="email",
                                subject="", original_message=f"ask {task_id}", summary="ask", scopes=["web"],
                                prompt=f"ask {task_id}", state="approved", task_id=task_id, **kw)
    a, b, feed = create(), create(), create()
    s.set_state(feed.id, "running", status={"feed_source": "mail"})
    scheduled = create(schedule_id=42)
    assert [r.id for r in s.running_requests_for_thread("chat")] == [b.id, a.id]
    with s._lock:
        s._db.execute("UPDATE requests SET updated_at=0 WHERE id=?", (b.id,))
        s._db.commit()
    assert s.running_for_thread("chat").id == a.id
    assert s.get_request(b.id).state == "failed"
    assert s.get_request(scheduled.id).state == "approved"


def test_sessions_and_steer_channels_are_request_scoped(setup, monkeypatch):
    m, _ = setup
    async def go():
        await start_two(m)
        ex = Executor(mcp_server=None, cwd=".")
        a, b = m.executor.started.values()
        assert ex._session_key(a) != ex._session_key(b)
        qa, qb = ex._open_steer_queue(a), ex._open_steer_queue(b)
        assert ex.steer(a.id, "first only")
        assert qa.get_nowait() == "first only" and qb.empty()
        ex._close_steer_queue(a.id)
        ex._close_steer_queue(b.id)
        monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "1")
        assert ex._session_key(a) == ex._session_key(b) == a.chat_id
        await finish(m)
    asyncio.run(go())


def test_existing_idle_task_can_start_in_parallel(setup):
    m, _ = setup
    async def go():
        await ask(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        other = m.store.create_task("Research a camera")
        m.task_picker.choice = f"T{other['id']}"
        await ask(m, "Research a camera")
        await wait_for(lambda: 2 in m.executor.started)
        assert m.store.task_id_for_request(2) == other["id"]
        await finish(m)
    asyncio.run(go())


def test_targeted_progress_and_judged_cancellation(setup):
    m, sent = setup
    async def go():
        await start_two(m)
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"
        await ask(m, "status")
        assert "#2" not in sent[-1][1]
        m.task_picker.event = {"kind": "declined_or_cancelled", "kind_conf": .95}
        m.task_picker.choice = "none"
        await ask(m, "I no longer want that work")
        assert sent[-1][1].startswith("Which one should I stop: ")
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"
        await ask(m, "I no longer want that work")
        assert m.store.get_request(1).state == "rejected"
        assert m.store.get_request(2).state == "running"
        await finish(m)
    asyncio.run(go())


def test_unqualified_fast_progress_shows_every_run(setup):
    m, sent = setup
    async def go():
        await start_two(m)
        await ask(m, "any update?")
        assert "dishwasher" in sent[-1][1] and "Riverton" in sent[-1][1] and "#" not in sent[-1][1]
        await finish(m)
    asyncio.run(go())


def test_new_work_keeps_its_approval_path_for_another_sender(setup):
    m, _ = setup
    async def go():
        await ask(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.scopes = ["email_send"]
        await m.get("robin").handle_inbound(
            "Email the event invitation", "email", {"sender": "guest@example.com"}, raise_errors=True)
        assert m.store.get_request(2).state == "pending"
        assert m.store.get_request(1).state == "running"
        assert m.executor.steers == []
        await finish(m)
    asyncio.run(go())


def test_inbox_starts_second_work_before_first_finishes(setup, monkeypatch):
    from inkbox_claude.gate.inbox import Inbox
    m, _ = setup
    monkeypatch.setenv("INBOX_SETTLE_SECONDS", "0")
    async def go():
        inbox = Inbox(m.store, lambda chat_id, mode, meta: m.get(chat_id))
        try:
            inbox.submit("robin", "test", "first", "imessage", "Find a flight to Riverton", approver_meta())
            await wait_for(lambda: 1 in m.executor.started)
            inbox.submit("robin", "test", "second", "imessage", "Research a replacement dishwasher", approver_meta())
            await wait_for(lambda: 2 in m.executor.started)
            assert m.store.get_request(1).state == "running"
            assert m.store.get_request(2).state == "running"
            assert inbox.submit("robin", "test", "second", "imessage", "Research a replacement dishwasher", approver_meta()) == "duplicate"
            await finish(m)
        finally:
            await inbox.close()
    asyncio.run(go())


def test_executor_refuses_another_live_runs_saved_session(setup, monkeypatch):
    from tests.test_schedule_executor import ScriptedQuery
    from inkbox_claude.gate import executor as exmod
    m, _ = setup
    async def go():
        await start_two(m)
        ex = Executor(mcp_server=None, cwd=".", manager=m)
        first, second = m.executor.started.values()
        m.store.set_session(ex._session_key(first), "first-live-session")
        script = ScriptedQuery([{"closing_texts": ["Done."]}], session_id="second-session")
        monkeypatch.setattr(exmod, "query", script)
        out = await ex.run(second, resume_session="first-live-session")
        assert script.captured_options.resume is None
        assert out["session_id"] == "second-session"
        assert m.store.get_session(ex._session_key(first)) == "first-live-session"
        assert m.store.get_session(ex._session_key(second)) == "second-session"
        await finish(m)
    asyncio.run(go())


def test_duplicate_new_ask_does_not_create_or_execute_twice(setup):
    m, sent = setup
    async def go():
        await ask(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        await ask(m, "Find a flight to Riverton")
        assert m.store.get_request(2) is None
        assert len(m.executor.started) == 1
        await finish(m)
    asyncio.run(go())
    assert sum(text == "result-1" for _, text, *_ in sent) == 1


def test_group_run_only_accepts_steers_from_its_starter(setup):
    m, _ = setup
    async def go():
        meta = dict(approver_meta(), conversation_kind="group", group_title="Travel")
        group = m.get("group")
        await group.handle_inbound("Find a flight to Riverton", "imessage", meta, raise_errors=True)
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"
        stranger = dict(meta, conversation_id="group-id", sender="guest@example.com")
        await group.handle_inbound("Use the afternoon flight", "imessage", stranger, raise_errors=True)
        assert m.executor.steers == []
        assert m.store.inbound_for_run(m.store.get_request(1), "group") == []
        await finish(m)
    asyncio.run(go())


def test_finishing_one_run_keeps_the_other_typing_pulse(setup):
    m, _ = setup
    async def typing(chat_id, mode, meta):
        pass
    m.typing_fn = typing
    async def go():
        await start_two(m)
        first, second = m._run_sessions[1], m._run_sessions[2]
        assert first._typing is not None and second._typing is not None
        assert first._typing is not second._typing
        m.executor.release[1].set()
        await wait_for(lambda: 1 not in m._run_tasks)
        assert first._typing is None
        assert second._typing is not None and not second._typing.done()
        await finish(m)
    asyncio.run(go())
