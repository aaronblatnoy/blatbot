"""A message that arrives while work from the same chat is in progress: the steer
burst rule or judgment (taskpick.judge_steer_or_parallel) decides whether it steers
that work or runs in parallel. Stop, scope and sender rules stay code."""
import asyncio
import logging

import httpx
import pytest

from test_gate import approver_meta
from test_parallel_runs import ExecutorBarrier, Picker, finish, wait_for
from inkbox_claude.gate import manager as gm, taskpick
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.router import RouterOutput


class SteerPicker(Picker):
    """The test's stand-in for Jev: returns whatever verdict the test sets."""
    def __init__(self):
        super().__init__()
        self.verdict = {"choice": "parallel", "steer_id": None, "confidence": 0.9, "probabilities": {}}
        self.steer_calls = []
        self.fail = False

    async def judge_steer_or_parallel(self, **kw):
        self.steer_calls.append(kw)
        if self.fail:
            raise RuntimeError("judgment service down")
        return dict(self.verdict)

    def steer_to(self, rid):
        self.verdict = {"choice": f"R{rid}", "steer_id": rid, "confidence": 0.9, "probabilities": {}}

    def parallel(self):
        self.verdict = {"choice": "parallel", "steer_id": None, "confidence": 0.9, "probabilities": {}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from test_gate import make_manager
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, sent = make_manager(tmp_path)
    m.task_picker = SteerPicker()
    m.router_defines_requests = False
    m.executor = ExecutorBarrier()

    async def route(**kw):
        if kw.get("action") is False:
            note = next((h["text"] for h in reversed(kw["history"])
                         if "Result:\nresult-" in h.get("text", "")), "")
            return RouterOutput(reply=note.split("Result:\n")[-1])
        return RouterOutput(reply="On it.", task_title=kw.get("message", "Work"))
    m.router.route = route
    return m, sent


GROUP = dict(approver_meta(), conversation_kind="group", group_title="Founders")


async def say(m, text, chat="robin", meta=None):
    await m.get(chat).handle_inbound(text, "imessage", meta or approver_meta(), raise_errors=True)
    await asyncio.sleep(0)


def test_separate_questions_in_a_group_run_in_parallel(setup):
    """01:07 and 01:11 in the founders group: same sender, same subject, two asks."""
    m, _ = setup
    async def go():
        await say(m, "how does brightpath as a product compare to docketwise", "group", GROUP)
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.choice = f"T{m.store.task_id_for_request(1)}"   # same task by subject
        m.task_picker.parallel()
        await say(m, "re our call with alex, what was docketwise 'missing' / what were gaps?", "group", GROUP)
        await wait_for(lambda: 2 in m.executor.started)
        assert m.executor.steers == []
        call = m.task_picker.steer_calls[-1]
        assert [r["id"] for r in call["runs"]] == [1]
        assert call["runs"][0]["asked"].startswith("how does brightpath")
        assert call["runs"][0]["seconds_since_last_message"] >= 0
        assert call["in_group"] is True
        await finish(m)
    asyncio.run(go())
    assert m.store.get_request(2).original_message.startswith("re our call with alex")


def test_amendment_steers_the_run_it_amends(setup):
    m, sent = setup
    async def go():
        await say(m, "tell the session that these last three screenshots are really great")
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.steer_to(1)
        await say(m, "however, one card with three FANTASTIC tables is not the radical upgrade "
                     "i was looking for. be more aggressive")
        assert m.store.get_request(2) is None
        assert m.executor.steers[-1][0] == 1
        assert "be more aggressive" in m.executor.steers[-1][1]
        await finish(m)
    asyncio.run(go())
    assert "Got it, adding that." in [t for _, t, *_ in sent]


def test_stop_still_stops_and_is_never_judged(setup):
    m, _ = setup
    async def go():
        await say(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, "stop")
        assert m.store.get_request(1).state == "rejected"
        assert m.task_picker.steer_calls == []
        await finish(m)
    asyncio.run(go())


def test_other_person_in_a_group_never_steers_and_is_not_judged(setup):
    m, _ = setup
    async def go():
        await say(m, "Find a flight to Riverton", "group", GROUP)
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.steer_to(1)   # even a judgment that says steer cannot hand it over
        stranger = dict(GROUP, conversation_id="group-id", sender="guest@example.com")
        await say(m, "what is the weather in Lisbon this weekend", "group", stranger)
        assert m.executor.steers == []
        assert m.task_picker.steer_calls == []
        r2 = m.store.get_request(2)
        assert r2 is not None and r2.sender == "guest@example.com"
        assert m.store.get_request(1).state == "running"
        await finish(m)
    asyncio.run(go())


def test_several_runs_the_judgment_picks_which_one(setup):
    m, _ = setup
    async def go():
        await say(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, "Research a replacement dishwasher")
        await wait_for(lambda: 2 in m.executor.started)
        with m.store._lock:
            m.store._db.execute("UPDATE messages SET created_at=created_at-100")
            m.store._db.commit()
        m.task_picker.steer_to(1)
        await say(m, "only nonstop, and Delta if possible")
        assert m.executor.steers[-1][0] == 1
        assert {r["id"] for r in m.task_picker.steer_calls[-1]["runs"]} == {1, 2}
        m.task_picker.steer_to(2)
        await say(m, "it has to fit an 18 inch slot")
        assert m.executor.steers[-1][0] == 2
        assert m.store.get_request(3) is None
        await finish(m)
    asyncio.run(go())


def test_judgment_failure_runs_in_parallel(setup):
    m, _ = setup
    async def go():
        await say(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.fail = True
        await say(m, "Research a replacement dishwasher")
        await wait_for(lambda: 2 in m.executor.started)
        assert m.executor.steers == []
        await finish(m)
    asyncio.run(go())


def test_parallel_verdict_at_the_cap_waits_and_never_steers(setup, monkeypatch):
    m, sent = setup
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "1")
    async def go():
        await say(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.parallel()
        await say(m, "Research a replacement dishwasher")
        assert m.store.get_request(2) is None
        assert m.executor.steers == []
        assert m.store.get_request(1).state == "running"
        await finish(m)
    asyncio.run(go())
    assert "Noted. I will pick that up when this finishes." in [t for _, t, *_ in sent]


def test_scope_rule_still_queues_a_judged_steer(setup, caplog):
    m, _ = setup
    caplog.set_level(logging.INFO)
    async def go():
        await say(m, "Find a flight to Riverton", "group", GROUP)
        await wait_for(lambda: 1 in m.executor.started)
        with m.store._lock:   # a run given only the public web
            m.store._db.execute("UPDATE requests SET scopes_json=? WHERE id=1", ('["web"]',))
            m.store._db.commit()
        m.task_picker.steer_to(1)
        await say(m, "also send an email with the options to bob", "group", GROUP)
        assert m.executor.steers == []
        assert m.store.get_request(1).state == "running"
        await finish(m)
    asyncio.run(go())
    assert "names scopes the run lacks" in caplog.text


def test_executor_folds_a_message_in_before_the_run_opens():
    ex = Executor(mcp_server=None, cwd=".")
    class R:
        id = 11
        schedule_id = None
    assert ex.hold_steer(11, "and make it Friday") is True       # accepted, not opened yet
    q = ex._open_steer_queue(R)
    assert q.get_nowait() == "and make it Friday"                 # the run starts with it
    ex._close_steer_queue(11)
    assert ex.hold_steer(11, "too late") is False                 # finishing: refused
    assert ex.drop_held(11) == []


def test_message_before_the_run_opens_is_folded_into_it(setup, monkeypatch):
    """The first request is accepted but its run has not opened its input yet."""
    m, _ = setup
    monkeypatch.setenv("GATE_EXECUTOR", "claude")
    held = []
    m.executor.steer = lambda rid, text: False                    # input not open yet
    m.executor.hold_steer = lambda rid, text: held.append((rid, text)) or True
    async def go():
        await say(m, "Find a flight to Riverton")
        await wait_for(lambda: 1 in m.executor.started)
        m.task_picker.steer_to(1)
        await say(m, "make it a Friday departure")
        assert held and held[-1][0] == 1 and "Friday" in held[-1][1]
        assert m.store.get_request(2) is None
        await finish(m)
    asyncio.run(go())


class _Resp:
    def __init__(self, payload):
        self.payload = payload
    def raise_for_status(self):
        pass
    def json(self):
        return self.payload


def _client(payload=None, error=None, seen=None):
    class C:
        def __init__(self, *a, **k):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, headers=None, json=None):
            if seen is not None:
                seen.append(json)
            if error:
                raise error
            return _Resp(payload)
    return C


RUN = {"id": 7, "asked": "how does brightpath compare to docketwise", "summary": "Compare to Docketwise",
       "asked_by": "Robin", "started": True, "asked_seconds_ago": 240, "seconds_since_last_message": 240,
       "doing_now": "Working on it."}


def test_judgment_reads_the_model_and_logs_probabilities(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    seen = []
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", _client(
        {"answers": {"route": {"choice": "R7", "confidence": 0.82,
                               "probabilities": {"R7": 0.82, "parallel": 0.18}}}}, seen=seen))
    p = taskpick.TaskPicker(api_key="k")
    out = asyncio.run(p.judge_steer_or_parallel(message="be more aggressive", sender_label="Robin",
                                                runs=[RUN], history=[]))
    assert out["steer_id"] == 7 and out["choice"] == "R7"
    assert "steer judgment: steer R7" in caplog.text and "0.82" in caplog.text
    criteria = seen[0]["questions"]["route"]["criteria"]
    assert set(criteria) == {"R7", "parallel"}
    assert criteria["R7"]["last_message_on_this_work"] == "4 minutes ago"


def test_judgment_unsure_or_failed_is_parallel(monkeypatch):
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", _client(
        {"answers": {"route": {"choice": "R7", "confidence": 0.41, "probabilities": {}}}}))
    p = taskpick.TaskPicker(api_key="k")
    out = asyncio.run(p.judge_steer_or_parallel(message="x", sender_label="A", runs=[RUN], history=[]))
    assert out["steer_id"] is None and out["choice"] == "parallel"
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", _client(error=httpx.ConnectError("down")))
    out = asyncio.run(p.judge_steer_or_parallel(message="x", sender_label="A", runs=[RUN], history=[]))
    assert out["steer_id"] is None and out["reason"].startswith("error")
