"""Waits that get recorded by themselves (gate/waitfor.py): a run records what its own task waits on (the host tool
wait_for), and the owner's "do X after Y" is kept waiting on Y and starts by itself when Y is done.

A throwaway store, the made-up workstreams of tests/fixtures/instance/private/todos.yaml, made-up names only. The
understanding step's model is never called (understand.ask_model is replaced by a fixed answer). No network."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import consolechat, deps, goalwork, hosttools, jevagent, permhook, results, todos, understand
from inkbox_claude.gate import waitfor
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.scopes import tools_for
from inkbox_claude.gate.store import Store

from test_convrecord import owner_session
from test_sent_context import make_manager
from test_understand import decision, model, switch  # noqa: F401 - the model fixture


@pytest.fixture(autouse=True)
def todo_log(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "gate.db"))
    deps.watch(s)
    return s


def _task(store, title):
    return int(store.create_task(title, [])["id"])


def _ask(store, tid, text, state="running", scopes=("mail_read",)):
    return store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin Vale", mode="telegram",
                                subject="", original_message=text, summary=text, scopes=list(scopes), prompt=text,
                                state=state, task_id=tid)


def _ready(store):
    return [f for f in store.pending_followups() if f.get("kind") == deps.READY_KIND]


def _owner(store):
    return SimpleNamespace(store=store, _asked_by_owner=lambda r: True)


# -- a run records what its own task waits on ----------------------------------------------------------------

def test_a_runs_call_records_the_wait_for_its_own_task_and_holds_it(store):
    mine = _task(store, "Write the board summary")
    req = _ask(store, mine, "write the board summary")
    other = _task(store, "Collect the quarterly figures")
    _ask(store, other, "collect the quarterly figures")
    out = waitfor.run_tool({"on": f"T{other}", "why": "the summary needs the figures"}, _owner(store), req)
    assert out.startswith("Recorded") and "Collect the quarterly figures" in out and "End this run" in out
    assert deps.held(store, f"task:{mine}")
    (link,) = deps.waits_on(store, f"task:{mine}")
    assert (link["ref"], link["origin"], link["link"]) == (f"task:{other}", "run", "open")
    # It recorded the one link for its own task and nothing else: the other task waits on nothing.
    assert deps.waits_on(store, f"task:{other}") == [] and not deps.held(store, f"task:{other}")
    assert "Waiting on Collect the quarterly figures" in json.dumps(store.task_with_events(mine), default=str)
    # The same call again changes nothing.
    assert waitfor.run_tool({"on": f"task:{other}"}, _owner(store), req).startswith("Recorded")
    assert len(deps.waits_on(store, f"task:{mine}")) == 1


def test_someone_elses_run_is_never_told_the_title_of_what_it_waits_on(store):
    mine = _task(store, "Their question")
    req = _ask(store, mine, "their question")
    other = _task(store, "A private matter")
    out = waitfor.run_tool({"on": f"task:{other}"}, SimpleNamespace(store=store), req)
    assert out.startswith("Recorded") and "A private matter" not in out and f"task:{other}" in out


def test_a_run_with_no_task_an_unknown_thing_or_a_loop_is_refused_with_a_usable_reason(store):
    loose = SimpleNamespace(id=987654, status={}, schedule_id=None, chat_id="")       # a run with no task
    assert "no task" in waitfor.run_tool({"on": "task:1"}, _owner(store), loose)
    mine = _task(store, "Draft the reply")
    req = _ask(store, mine, "draft the reply")
    out = waitfor.run_tool({"on": "task:9999"}, _owner(store), req)
    assert out.startswith("Not recorded") and "task:9999" in out
    out = waitfor.run_tool({"on": "the thing from yesterday"}, _owner(store), req)
    assert out.startswith("Not recorded") and "task:<id>" in out
    assert "itself" in waitfor.run_tool({"on": f"task:{mine}"}, _owner(store), req)
    other = _task(store, "Check the contract")
    deps.add(store, f"task:{other}", f"task:{mine}")
    out = waitfor.run_tool({"on": f"task:{other}"}, _owner(store), req)
    assert out.startswith("Not recorded") and "loop" in out
    assert not deps.held(store, f"task:{mine}")
    done = _task(store, "Already finished")
    store.set_task_state(done, "done")
    assert "already done" in waitfor.run_tool({"on": f"task:{done}"}, _owner(store), req)
    assert not deps.held(store, f"task:{mine}")


def test_wait_for_is_offered_beside_the_follow_up_tools_and_blocked_where_they_are(store, monkeypatch):
    offered = tools_for(["host_read"])
    assert waitfor.TOOL in offered and offered.index(waitfor.TOOL) == offered.index("mcp__host__cancel_followup") + 1
    # Recording a wait is the assistant's own bookkeeping: a write in the tool table, never a hard one.
    assert waitfor.TOOL in jevagent.VIRTUAL_TOOLS and not jevagent.is_destructive(waitfor.TOOL, {})
    assert waitfor.TOOL in goalwork._BLOCKED_HOST and results.tool_kind(waitfor.TOOL) == ""
    m = SimpleNamespace(store=store)
    mine = _task(store, "A step of a goal")
    step = _ask(store, mine, "a step")
    store.set_state(step.id, "running", status={"goal_event": {"goal_id": 1, "activity": {"id": "B"}}})
    step = store.get_request(step.id)
    decide = lambda req: permhook.decide(req, waitfor.TOOL, {"on": "task:1"}, set(offered), from_owner=True,  # noqa: E731
                                         protected=[], manager=m, confirm_sends=True, owner_handle=lambda *a: False)
    assert decide(step)[0] == "deny"
    # Inside an ordinary run of his it is bookkeeping, like set_followup: it runs without a card.
    plain = _ask(store, _task(store, "Plain work"), "plain work")
    assert decide(plain)[0] == "allow"
    # And the tool itself refuses a goal's step, should the permission ever let one through.
    assert "cannot record" in waitfor.run_tool({"on": "task:1"}, _owner(store), step)


def test_the_host_server_carries_wait_for(store, monkeypatch):
    import claude_agent_sdk
    seen = {}
    real = claude_agent_sdk.tool

    def tool(name, desc, schema):
        made = real(name, desc, schema)

        def wrap(fn):
            seen[name] = fn
            return made(fn)
        return wrap
    monkeypatch.setattr(claude_agent_sdk, "tool", tool)
    mine = _task(store, "Wait on the vendor")
    req = _ask(store, mine, "wait on the vendor")
    other = _task(store, "Vendor quote")
    hosttools.sdk_server(manager=_owner(store), request=req, owner_asked=True)
    out = asyncio.run(seen["wait_for"]({"on": f"task:{other}"}))
    assert out["content"][0]["text"].startswith("Recorded") and deps.held(store, f"task:{mine}")


def test_a_held_task_carries_on_by_itself_through_the_queue_and_the_inbox(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    deps.watch(m.store)
    mine = _task(m.store, "Write the board summary")
    req = _ask(m.store, mine, "write the board summary", state="done", scopes=("web",))
    other = _task(m.store, "Collect the quarterly figures")
    theirs = _ask(m.store, other, "collect the quarterly figures")
    assert waitfor.run_tool({"on": f"task:{other}"}, _owner(m.store), req).startswith("Recorded")
    assert _ready(m.store) == []
    m.store.set_state(theirs.id, "done")
    (row,) = _ready(m.store)
    queued = []
    m.gateway = SimpleNamespace(inbox=SimpleNamespace(submit=lambda *a, **kw: queued.append((a, kw))))
    assert m.store.mark_followup_fired(row["id"]) is True          # the follow-up loop's claim, then the inbox
    assert m.release_followup(row) is True
    (args, kw), = queued
    meta = args[5]
    assert meta["origin"]["waiter"] == f"task:{mine}" and meta["origin"]["finished"] == f"task:{other}"
    asyncio.run(m.handle_timer_event({"meta_json": json.dumps(meta)}))
    assert m.executor.ran, "the waiting task did not carry on"
    follow = m.store.get_request(m.executor.ran[-1])
    assert m.store.task_id_for_request(follow.id) == mine and follow.scopes == ["web"]
    assert not deps.held(m.store, f"task:{mine}")


# -- the owner's "do X after Y" ---------------------------------------------------------------------------

def _his_after(m, monkeypatch, model, after, **kw):
    switch(monkeypatch, "on")
    deps.watch(m.store)
    model["answer"] = decision(wants="work", name="Send the board summary", reads=["web"], workstream="Work",
                               context="Write the board summary from the quarterly figures and send it to Robin.",
                               after=after, **kw)
    s = owner_session(m)
    asyncio.run(s.handle_inbound("send the board summary once the figures are in", "telegram",
                                 dict(s.reply_meta)))
    return model["seen"][-1]


def test_his_after_keeps_the_work_waiting_says_so_once_and_starts_it_when_that_is_done(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    other = _task(m.store, "Collect the quarterly figures")
    theirs = _ask(m.store, other, "collect the quarterly figures")
    before = {r.id for r in m.store.recent_requests()}
    ev = _his_after(m, monkeypatch, model, {"ref": f"T{other}", "what": "the quarterly figures"})
    assert ev["action"].startswith(f"held until task:{other}")
    assert m.executor.ran == [] and {r.id for r in m.store.recent_requests()} == before      # nothing started
    lines = [t for _, t, *_ in sent]
    assert lines == ["Send the board summary: starts by itself once the quarterly figures is done."]
    (e,) = [x for x in todos.entries(m.store, None) if x["title"] == "Send the board summary"]
    assert e["path"] == "bot" and e["workstream"] == "Work" and e["source"] == "owner"
    assert "quarterly figures and send it" in e["item"]["run"]
    assert deps.held(m.store, f"todo:{e['id']}")
    (link,) = deps.waits_on(m.store, f"todo:{e['id']}")
    assert (link["ref"], link["origin"]) == (f"task:{other}", "owner")
    # While it waits, nothing starts it.
    assert asyncio.run(todos.start(m, int(e["id"]))) is False
    # The figures are done: one follow-up, into the inbox, and its handler starts the entry as his own message.
    m.store.set_state(theirs.id, "done")
    (row,) = _ready(m.store)
    queued, submitted = [], []
    m.gateway = SimpleNamespace(inbox=SimpleNamespace(submit=lambda *a, **kw: queued.append(a)))

    async def submit(gateway, manager, body):
        submitted.append(body)
        return {"ok": True}
    monkeypatch.setattr(consolechat, "submit", submit)
    assert m.store.mark_followup_fired(row["id"]) is True
    assert m.release_followup(row) is True
    meta = queued[0][5]
    assert meta["origin"]["waiter"] == f"todo:{e['id']}"
    asyncio.run(m.handle_timer_event({"meta_json": json.dumps(meta)}))
    assert len(submitted) == 1 and "quarterly figures and send it" in submitted[0]["text"]
    assert todos.get(m.store, int(e["id"]))["forwarded"] == "started"
    assert m.store.get_followup(row["id"])["result"] == "started"


@pytest.mark.parametrize("after", ["T99999", "the thing next week", {"ref": "S12"}])
def test_an_after_that_resolves_to_nothing_starts_the_work_now(tmp_path, monkeypatch, model, after):
    m, sent = make_manager(tmp_path)
    ev = _his_after(m, monkeypatch, model, after)
    assert ev["action"].startswith("started #")
    assert todos.entries(m.store, None) == [] or all(x["title"] != "Send the board summary"
                                                      for x in todos.entries(m.store, None))


def test_an_after_on_something_already_done_starts_the_work_now(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    other = _task(m.store, "Collect the quarterly figures")
    m.store.set_task_state(other, "done")
    ev = _his_after(m, monkeypatch, model, {"ref": f"T{other}", "what": "the figures"})
    assert ev["action"].startswith("started #")


def test_a_decision_without_after_takes_the_unchanged_path(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    deps.watch(m.store)
    called = []
    real = waitfor.hold_owner_work

    async def spy(*a, **kw):
        called.append(a)
        return await real(*a, **kw)
    monkeypatch.setattr(waitfor, "hold_owner_work", spy)
    model["answer"] = decision(wants="work", name="Send the board summary", reads=["web"], workstream="Work")
    s = owner_session(m)
    asyncio.run(s.handle_inbound("send the board summary", "telegram", dict(s.reply_meta)))
    assert model["seen"][-1]["action"].startswith("started #") and called == []
    assert "after" not in model["seen"][-1]["decision"]


def test_the_reading_step_names_the_new_field_and_nothing_else_changed():
    text = understand.SYSTEM
    assert '"after": {"ref": "<T78 | R56 | Q34, or reply T78 for a reply on that task>", "what": "<it, in his words>"}' \
        in text
    assert 'name that thing in "after".' in text


@pytest.mark.parametrize("raw,want", [
    ("task:12", "task:12"), ("T12", "task:12"), ("#12", "task:12"), ("task 12", "task:12"), ("todo:3", "todo:3"),
    ("goal 4", "goal:4"), ("step:4:a2", "step:4:a2"), ("reply T12", "reply:12"), ("reply:12", "reply:12"),
    ("sam's email", None), ("", None), ("12", None),
])
def test_references_resolve_in_both_spellings(store, raw, want):
    assert waitfor.resolve(store, raw) == want


def test_a_request_reference_resolves_to_its_task(store):
    tid = _task(store, "Order the catering")
    req = _ask(store, tid, "order the catering")
    assert waitfor.resolve(store, f"R{req.id}") == f"task:{tid}" == waitfor.resolve(store, f"Q{req.id}")
    assert waitfor.resolve(store, f"reply R{req.id}") == f"reply:{tid}"
