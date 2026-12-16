"""The goal check reads what is new in memory (gate/goalmemory.py): each full beat compares the open goals with
the facts created since each was last compared; one quick model turn names the goals something new bears on,
and each gets one follow-up through the follow-up queue and the event inbox, which wakes it with the reason in
its log. A fake memory and a fake model turn; every goal, person and fact here is invented."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import deps, goalbeat, goallook, goalmemory, goals, goalwork, settings
from inkbox_claude.gate.manager import OWNER_THREAD, GateSessionManager
from tests.test_goalbeat import beat, manager  # noqa: F401


class Memory:
    """Facts as the graph returns them; every search returns all of them, as a broad recall might."""

    def __init__(self):
        self.facts = []
        self.queries = []

    def add(self, text, at, uid=None):
        self.facts.append({"uuid": uid or f"f{len(self.facts) + 1}", "fact": text, "created_at": at})

    async def recall(self, query):
        self.queries.append(query)
        return list(self.facts)


class Model:
    """The one model turn: answers with what `pick(data)` returns, and keeps every prompt."""

    def __init__(self, pick=None):
        self.pick = pick or (lambda data: {"goals": []})
        self.prompts = []

    async def __call__(self, system, prompt):
        data = json.loads(prompt)
        self.prompts.append(data)
        return json.dumps(self.pick(data))


@pytest.fixture
def mem(manager, monkeypatch):  # noqa: F811
    memory, model = Memory(), Model()
    monkeypatch.setattr(goalmemory, "recall", memory.recall)
    monkeypatch.setattr(goalmemory, "ask_model", model)
    monkeypatch.setattr(goalmemory, "_memory_on", lambda: True)
    return SimpleNamespace(m=manager, store=manager.store, memory=memory, model=model)


def compare(m, now, timer=None):
    async def go():
        if timer is not None:
            goalwork.TIMER.set(timer)
        return await goalmemory.compare(m, now)
    return asyncio.run(go())


def garden(store):
    return goals.create(store, title="Garden ready for spring", outcome="The community garden beds are ready by March")


def name_all(data, reason="The seed order arrived, so the planting step can start."):
    return {"goals": [{"id": g["id"], "reason": reason, "facts": [f["id"] for f in g["new facts"]]}
                      for g in data["goals"]]}


def memory_followups(store):
    return [f for f in store.pending_followups() if f.get("kind") == deps.READY_KIND]


def test_a_new_fact_raises_one_followup_and_the_goals_next_look_carries_the_reason(mem):
    g = garden(mem.store)
    t0 = time.time()
    first = compare(mem.m, t0)
    assert first["result"] == "nothing new" and mem.memory.queries == []      # its first comparison sets its time
    mem.memory.add("The seed order for the community garden arrived on Tuesday", t0 + 60, uid="seed-1")
    mem.model.pick = name_all
    out = compare(mem.m, t0 + 120, timer=77)
    assert out["result"] == "raised" and len(mem.model.prompts) == 1
    assert "Garden ready for spring" in mem.memory.queries[0]
    (f,) = memory_followups(mem.store)
    assert out["raised"] == [{"goal": g["id"], "followup": f["id"]}]
    # Into the event inbox with its origin: memory, the fact ids, the goal check timer.
    queued = []
    fake = SimpleNamespace(store=mem.store, queue_timer=lambda chat, source, meta, body="": queued.append(
        (chat, source, meta, body)) or True)
    assert GateSessionManager.release_followup(fake, f) is True
    chat, source, meta, body = queued[0]
    assert (chat, source) == (OWNER_THREAD, f"followup:{f['id']}")
    origin = meta["origin"]
    assert origin["kind"] == "memory" and origin["fact_ids"] == ["seed-1"] and origin["goal_check_timer_id"] == 77
    assert origin["waiter"] == f"goal:{g['id']}" and "seed order arrived" in body
    # The inbox reaches its handler: the reason and the fact land in the goal's log, the goal wakes.
    assert asyncio.run(deps.on_ready(SimpleNamespace(store=mem.store), f)) == "woke its goal"
    (ev,) = [e for e in goals.events(mem.store, g["id"]) if e["kind"] == "memory"]
    assert "seed order arrived, so the planting step can start" in ev["text"]
    assert "arrived on Tuesday" in ev["text"]
    wakes = goals.get(mem.store, g["id"])["look"]["wakes"]
    assert wakes[-1]["kind"] == "memory" and "planting step" in wakes[-1]["why"]
    # The goal's next look takes it through the existing path: its run sees the reason under "recent".
    out = beat(mem.m, only=g["id"])["goals"][0]
    assert out["result"] == "run"
    item = mem.store.get_request(out["request"]).status["prepare"]["item"]
    assert any(r.startswith("memory: The seed order arrived") and "Tuesday" in r for r in item["recent"])
    # Nothing went to the owner on its own.
    mem.m.send_to_approver.assert_not_called()


def test_a_planned_goals_look_takes_a_memory_wake_as_news_for_its_plan():
    snap = {"new": [{"kind": "memory", "text": "the venue moved the date"}]}
    reasons = goallook.plan_reasons([], snap, time.time(), force=False, looked=True, reads_in_plan_run=True,
                                    late_by_code=True)
    assert reasons == ["something new in memory: the venue moved the date"]


def test_the_same_fact_on_the_next_beat_raises_nothing(mem):
    garden(mem.store)
    t0 = time.time()
    compare(mem.m, t0)
    mem.memory.add("The seed order for the community garden arrived", t0 + 60)
    mem.model.pick = name_all
    compare(mem.m, t0 + 120)
    assert len(memory_followups(mem.store)) == 1
    out = compare(mem.m, t0 + 1800)
    assert out["result"] == "nothing new" and len(mem.model.prompts) == 1      # old fact: no model turn
    # Even if its time were lost, the same facts never raise twice (keyed on their ids).
    goalbeat._save_state(mem.store, **{goalmemory.MARKS: {str(g["id"]): t0 for g in goals.active(mem.store)}})
    out = compare(mem.m, t0 + 3600)
    assert out["raised"] == [] and len(memory_followups(mem.store)) == 1


def test_no_new_facts_means_no_model_call(mem):
    garden(mem.store)
    t0 = time.time()
    mem.memory.add("The garden has twelve raised beds", t0 - 86400)
    compare(mem.m, t0)
    out = compare(mem.m, t0 + 1800)
    assert out == {"result": "nothing new", "model": False, "raised": [], "later": []}
    assert mem.model.prompts == [] and memory_followups(mem.store) == []


def test_the_model_naming_nothing_raises_nothing_and_still_advances_the_time(mem):
    g = garden(mem.store)
    t0 = time.time()
    compare(mem.m, t0)
    mem.memory.add("A neighbour mentioned the garden in passing", t0 + 60)
    out = compare(mem.m, t0 + 120)
    assert out["result"] == "silent" and len(mem.model.prompts) == 1 and memory_followups(mem.store) == []
    marks = goalbeat._state(mem.store)[goalmemory.MARKS]
    assert marks[str(g["id"])] == t0 + 120
    compare(mem.m, t0 + 1800)
    assert len(mem.model.prompts) == 1                                          # not asked about it again


def test_more_than_three_named_goals_raise_three_and_keep_the_rest_for_the_next_beat(mem):
    made = [goals.create(mem.store, title=f"Goal number {i}", outcome=f"Outcome number {i} is true") for i in range(5)]
    t0 = time.time()
    compare(mem.m, t0)
    mem.memory.add("The club's annual budget was approved", t0 + 60)
    mem.model.pick = lambda data: name_all(data, "The approved budget pays for it.")
    out = compare(mem.m, t0 + 120)
    assert len(out["raised"]) == 3 and len(out["later"]) == 2
    raised = {r["goal"] for r in out["raised"]}
    marks = goalbeat._state(mem.store)[goalmemory.MARKS]
    for g in made:
        assert (marks[str(g["id"])] == t0 + 120) == (g["id"] in raised)        # the rest keep their time
    rest = {g["id"] for g in made} - raised
    out = compare(mem.m, t0 + 1800)
    assert len(rest) == 2 and {r["goal"] for r in out["raised"]} == rest
    assert len(memory_followups(mem.store)) == 5


def test_the_setting_off_does_nothing(mem, monkeypatch):
    garden(mem.store)
    monkeypatch.setenv("GOAL_MEMORY", "0")
    settings.invalidate()
    t0 = time.time()
    mem.memory.add("The seed order arrived", t0 + 60)
    assert compare(mem.m, t0)["result"] == "off"
    assert compare(mem.m, t0 + 120)["result"] == "off"
    assert mem.memory.queries == [] and mem.model.prompts == [] and memory_followups(mem.store) == []
    assert goalmemory.MARKS not in goalbeat._state(mem.store)


def test_a_patient_data_fact_is_never_passed_to_the_model(mem):
    garden(mem.store)
    t0 = time.time()
    compare(mem.m, t0)
    mem.memory.add("A patient chart for the clinic was updated", t0 + 60, uid="p-1")
    mem.memory.add("The garden's soil delivery is booked for Friday", t0 + 70, uid="soil-1")
    compare(mem.m, t0 + 120)
    (prompt,) = mem.model.prompts
    shown = json.dumps(prompt)
    assert "patient" not in shown.lower() and "p-1" not in shown and "soil delivery" in shown
    # Only patient facts new: nothing goes to the model at all.
    mem.memory.facts = [{"uuid": "p-2", "fact": "Another patient record changed", "created_at": t0 + 600}]
    compare(mem.m, t0 + 900)
    assert len(mem.model.prompts) == 1


def test_a_goal_held_by_a_dependency_or_paused_is_skipped(mem):
    held = goals.create(mem.store, title="Paint the shed", outcome="The shed is painted")
    paused = goals.create(mem.store, title="Fix the gate", outcome="The gate closes", status="paused")
    other = garden(mem.store)
    tid = int(mem.store.create_task("Buy the paint", [])["id"])
    deps.add(mem.store, f"goal:{held['id']}", f"task:{tid}")
    t0 = time.time()
    compare(mem.m, t0)
    marks = goalbeat._state(mem.store)[goalmemory.MARKS]
    assert set(marks) == {str(other["id"])}
    mem.memory.add("The paint, the gate latch and the seeds all arrived", t0 + 60)
    mem.model.pick = name_all
    compare(mem.m, t0 + 120)
    (prompt,) = mem.model.prompts
    assert [g["id"] for g in prompt["goals"]] == [other["id"]]
    assert [f["requester"] for f in memory_followups(mem.store)] == [f"goal:{other['id']}"]


def test_the_full_beat_runs_the_comparison(mem):
    g = garden(mem.store)
    out = beat(mem.m)
    assert out["memory"]["result"] == "nothing new"
    assert str(g["id"]) in goalbeat._state(mem.store)[goalmemory.MARKS]
    # A look at one goal (only=) is not a full beat: no comparison.
    assert beat(mem.m, only=g["id"])["memory"] == {}


def test_fact_times_read_as_epoch_seconds():
    assert goalmemory.when("2026-12-16T10:00:00Z") == goalmemory.when("2026-12-16T10:00:00+00:00")
    assert goalmemory.when("2026-12-16T10:00:00") == goalmemory.when("2026-12-16T10:00:00Z")
    assert goalmemory.when(12.5) == 12.5 and goalmemory.when("") is None and goalmemory.when("soon") is None
