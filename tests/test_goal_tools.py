"""A goal's network through tools (gate/goaltools.py; the owner, 2026-12-21: "also steps and dependencies and all that
shit should be addable via mcp", "so like when i say to do one of these configurationey things, it should go through
the runner as an event, then try to do it, not have access to the hard write, then request ... then i hit approve and
then the write has access and metadata passes throgugh the event inbox and all the things and then the task executes").

- Reading a plan is a read; starting a ready step is work, like his Run (it does not ask); every change to a plan, a
  goal's rhythm or the goal itself is a hard write held for his press on one card built from the call's own arguments.
- Every change goes through the console's own functions (goals.update, goals.create), so the same rules hold: a loop is
  refused, a step that waits on an open one cannot start.
- The card: one template per tool with named slots, the fields filled from the call, the named verb, Edit and Skip.
- His press is an event in the inbox; the exact call he saw runs once; Skip changes nothing; a second press nothing.

Every goal, step and person is invented; no model is called."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import (alwaysrules, askcard, cardtemplates, executor, goalplan, goals, goaltools,
                                hosttools, jevagent, permhook, scopes, toolseed, writekinds)
from tests import cardcases
from tests.test_goal_drive import inbox, run  # noqa: F401
from tests.test_goalbeat import manager  # noqa: F401

GOAL = "Open the garden shop"
ADD, CHANGE, REMOVE = goaltools.ADD_TOOL, goaltools.CHANGE_TOOL, goaltools.REMOVE_TOOL
LINK, UNLINK, START = goaltools.LINK_TOOL, goaltools.UNLINK_TOOL, goaltools.START_TOOL
# The slide's example: A(3); B(12) after A; C(4) after A; D(6) after C; E(5) after B and D.
SLIDE = [("Sign the lease", [], 3), ("Fit out the shop", ["Sign the lease"], 12),
         ("Find a supplier", ["Sign the lease"], 4), ("Order the first stock", ["Find a supplier"], 6),
         ("Open the doors", ["Fit out the shop", "Order the first stock"], 5)]


def apply(m, tool, args):
    """The held call carried out after his press (the confirm path: approved)."""
    return run(goaltools.call(m, tool, args, approved=True))


def slide_goal(m):
    out = apply(m, goaltools.CREATE_TOOL, {"title": GOAL, "outcome": "The garden shop is open to customers",
                                           "every_hours": 24})
    assert out == f"Created {GOAL}."
    for name, after, hours in SLIDE:
        assert apply(m, ADD, {"goal": GOAL, "step": name, "after": after, "hours": hours, "kind": "action"}
                     ).startswith(f"Added {name} in {GOAL}")
    return goaltools.goal_of(m.store, GOAL)


def names(g, ids):
    by = {a["id"]: a["text"] for a in goalplan.activities(g["checklist"])}
    return [by[i] for i in ids]


# -- the slide's example, built only through the tools -----------------------------------------------------------

def test_the_slide_example_built_through_the_tools_finishes_at_20_on_the_critical_path_a_b_e(manager):
    g = slide_goal(manager)
    v = goalplan.view(g["checklist"])
    assert v["timed"] and v["finish_hours"] == 20
    assert names(g, v["path"]) == ["Sign the lease", "Fit out the shop", "Open the doors"]
    slack = {r["text"]: r["slack_hours"] for r in v["activities"]}
    assert slack["Find a supplier"] == 2 and slack["Order the first stock"] == 2
    # Read back through the read tool: names only, never the steps' own ids for what they wait on.
    import json
    plan = json.loads(run(goaltools.call(manager, goaltools.READ_TOOL, {"goal": GOAL}, approved=False)))
    assert plan["finish_hours"] == 20 and plan["critical_path"] == ["Sign the lease", "Fit out the shop", "Open the doors"]
    assert {s["step"]: s["waits_on"] for s in plan["steps"]}["Open the doors"] == ["Fit out the shop",
                                                                                   "Order the first stock"]


def test_a_loop_made_through_the_tools_is_refused_and_nothing_changes(manager):
    g = slide_goal(manager)
    before = goals.get(manager.store, g["id"])["checklist"]
    out = apply(manager, LINK, {"goal": GOAL, "step": "Sign the lease", "waits_on": "Open the doors"})
    assert out == "Not changed: that would make a loop."
    assert goals.get(manager.store, g["id"])["checklist"] == before
    assert goaltools.card(manager.store, LINK, {"goal": GOAL, "step": "Sign the lease", "waits_on": "Open the doors"}
                          )["content"] == "This cannot be done: that would make a loop."


def test_starting_the_last_step_early_through_the_tool_is_refused_and_a_ready_one_is_pressed(manager, inbox):  # noqa: F811
    slide_goal(manager)
    out = run(goaltools.call(manager, START, {"goal": GOAL, "step": "Open the doors"}, approved=False))
    assert out == "Not started: it waits on another step."
    assert inbox == []
    out = run(goaltools.call(manager, START, {"goal": GOAL, "step": "Sign the lease"}, approved=False))
    assert out == f"Starting Sign the lease in {GOAL}."
    [(_chat, _sid, meta, body)] = inbox
    assert meta["fire"]["by"] == "a run" and "a run started Sign the lease" in body


def test_rhythm_create_and_change_go_through_the_consoles_own_functions(manager):
    g = slide_goal(manager)
    assert g["cadence_s"] == 24 * 3600
    assert apply(manager, goaltools.RHYTHM_TOOL, {"goal": GOAL, "every_hours": 12}) == f"{GOAL}: worked on every 12 hours."
    assert goals.get(manager.store, g["id"])["cadence_s"] == 12 * 3600
    assert apply(manager, goaltools.RHYTHM_TOOL, {"goal": GOAL, "paused": True}) == f"Paused {GOAL}."
    assert goals.get(manager.store, g["id"])["status"] == "paused"
    assert apply(manager, goaltools.RHYTHM_TOOL, {"goal": GOAL, "paused": False}).endswith("; resumed.")
    assert goals.get(manager.store, g["id"])["status"] == "active"
    assert apply(manager, goaltools.GOAL_CHANGE_TOOL, {"goal": GOAL, "title": "Open the plant shop"}) == \
        "Changed Open the plant shop."
    assert apply(manager, goaltools.RHYTHM_TOOL, {"goal": "Open the plant shop", "every_hours": 12}) == \
        "Not changed: that changes nothing."
    assert apply(manager, goaltools.CREATE_TOOL, {"title": "Open the plant shop", "outcome": "x"}) == \
        "Not changed: a goal by that name is there already."


def test_a_change_without_his_approval_changes_nothing(manager):
    g = slide_goal(manager)
    before = goals.get(manager.store, g["id"])
    for tool, args in ((ADD, {"goal": GOAL, "step": "Print the price tags"}),
                       (goaltools.RHYTHM_TOOL, {"goal": GOAL, "paused": True}),
                       (goaltools.CREATE_TOOL, {"title": "Plant a hedge", "outcome": "A hedge grows"})):
        out = run(goaltools.call(manager, tool, args, approved=False))
        assert out == "Not changed: a change to a goal needs the owner's yes on its card."
    after = goals.get(manager.store, g["id"])
    assert (after["checklist"], after["status"]) == (before["checklist"], before["status"])
    assert [x["title"] for x in goals.listing(manager.store)] == [GOAL]


# -- the permission hook: reads run, a start is work, a change is held for his press -------------------------------

class FakeStore:
    def settings(self):
        return {}

    def get_request(self, _rid):
        return None

    def thread_route(self, _chat):
        return {"meta": {}}

    def trust_for(self, _handles):
        return {"scopes": []}


class FakeManager:
    def __init__(self, owner=True):
        self.store = FakeStore()
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


def decide(name, args=None, *, allowed=None, status=None, schedule_id=None, from_owner=True):
    req = SimpleNamespace(id=9, status=dict(status or {}), schedule_id=schedule_id, chat_id="owner", scopes=[],
                          mode="telegram", sender="telegram:1", prompt="", original_message="", summary="")
    return permhook.decide(req, name, args if args is not None else {"goal": GOAL, "step": "Paint the sign"},
                           [name] if allowed is None else allowed, from_owner=from_owner, protected=[],
                           manager=FakeManager(owner=from_owner), confirm_sends=False,
                           owner_handle=lambda v, p: False)


@pytest.mark.parametrize("tool", sorted(goaltools.CONFIG_TOOLS))
@pytest.mark.parametrize("in_scope", [True, False])
def test_every_change_on_his_own_request_is_held_for_his_press_in_or_outside_the_runs_access(tool, in_scope):
    d = decide(tool, allowed=[tool] if in_scope else [])
    assert d[0] == "defer" and d[2] == "destructive"


@pytest.mark.parametrize("status,schedule_id,from_owner", [
    ({}, 5, True), ({"goal_id": 3}, None, True), ({"followup_id": 2}, None, True),
    ({"feed_source": "mail"}, None, True), ({}, None, False)])
def test_nothing_but_his_own_request_may_use_the_goal_tools(status, schedule_id, from_owner):
    for tool in sorted(goaltools.TOOLS):
        d = decide(tool, status=status, schedule_id=schedule_id, from_owner=from_owner)
        assert d[0] == "deny" and d[1] == goaltools.REFUSAL, tool


def test_the_tool_table_classes_them_read_work_and_hard_write():
    assert toolseed._today(goaltools.READ_TOOL)[0] == toolseed.READ
    assert toolseed._today(START)[0] == toolseed.WRITE
    for tool in goaltools.CONFIG_TOOLS:
        assert toolseed._today(tool)[:2] == (toolseed.HARD, "run"), tool
    # Never pre-approved in a run (every call reaches the hook), never planned by the Jev agent, never "always".
    assert hosttools.OWN_GOAL_CHANGES == goaltools.CONFIG_TOOLS
    src = executor.__file__
    assert "t not in hosttools.OWN_GOAL_CHANGES" in open(src).read()
    assert not any(alwaysrules.offer(t, {"goal": GOAL}) for t in goaltools.CONFIG_TOOLS)
    for tool in goaltools.TOOLS:
        assert tool in jevagent.VIRTUAL_TOOLS and tool in scopes.TOOL_PURPOSE
        assert not jevagent.is_outbound_message(tool, {"goal": GOAL})


def test_the_confirm_path_carries_a_change_out_only_when_confirmed(manager):
    slide_goal(manager)
    box = jevagent.ToolBox.__new__(jevagent.ToolBox)
    box._request, box._manager = None, manager
    args = {"goal": GOAL, "step": "Print the price tags", "after": ["Order the first stock"], "hours": 2}
    assert run(box._call_impl(ADD, args)) == "Not changed: a change to a goal needs the owner's yes on its card."
    box._confirmed = True
    assert run(box._call_impl(ADD, args)).startswith(f"Added Print the price tags in {GOAL}")


def test_a_resumed_run_runs_only_the_exact_call_he_approved():
    call = {"goal": GOAL, "step": "Paint the sign", "after": ["Fit out the shop"], "hours": 2}
    req = SimpleNamespace(status={"deferred": {"id": "tu-1", "name": ADD, "input": dict(call)},
                                  "deferred_decision": {"id": "tu-1", "allow": True}})
    assert goaltools.approved_call(req, ADD, call)
    assert not goaltools.approved_call(req, ADD, {**call, "hours": 3})
    assert not goaltools.approved_call(req, CHANGE, call)
    req.status["deferred_decision"]["allow"] = False
    assert not goaltools.approved_call(req, ADD, call)


# -- the card: one held call, one card, its fields equal to the call's arguments -----------------------------------

def _shop(m):
    """The slide's goal in the card manager's own store, its steps given as he would on the page."""
    goals._ensure(m.store)
    g = goals.create(m.store, title=GOAL, outcome="The garden shop is open to customers")
    ids = {}
    items = []
    for n, (name, after, hours) in enumerate(SLIDE, 1):
        ids[name] = f"a{n}"
        items.append({"id": f"a{n}", "text": name, "after": [ids[x] for x in after], "hours": hours, "kind": "action"})
    goals.update(m.store, g["id"], {"checklist": items})
    return goals.get(m.store, g["id"])


def test_add_a_step_after_b_is_one_held_call_and_one_card_whose_fields_are_the_calls_arguments(tmp_path, monkeypatch):
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    g = _shop(m)
    before = goals.get(m.store, g["id"])["checklist"]
    call = {"goal": GOAL, "step": "Paint the sign", "after": ["Fit out the shop"], "hours": 2, "kind": "action"}
    req = cardcases.held(m, "add a step after fit out the shop: paint the sign, two hours", ADD, call)
    got = cardcases.read_back(m, sent, req)
    lines = [ln for ln in got["telegram"].split("\n") if ln.strip()]
    assert lines[0] == f"Approval needed: Add Paint the sign to {GOAL}"
    for field in (f"Goal: {GOAL}", "Step: Paint the sign", "Waits on: Fit out the shop", "Takes: 2 hours",
                  "Who: I do it, with your yes", "Finish: 20 hours → 20 hours",
                  "Critical path: Sign the lease → Fit out the shop → Open the doors"):
        assert field in got["telegram"], field
    assert got["buttons"][:3] == ["Add step", "Edit", "Skip"]
    assert not set(got["buttons"]) & set(writekinds.BANNED) and "Always allow" not in got["buttons"]
    for shown in (got["telegram"], got["opened"], got["imessage"]):
        assert "goal_step_add" not in shown and "a2" not in shown.split() and "#" not in shown
    assert got["console"]["headline"] == f"Approval needed: Add Paint the sign to {GOAL}"
    # One held call, nothing changed before his press.
    held = [r for r in m.store.list_requests() if (r.status or {}).get("confirm")] \
        if hasattr(m.store, "list_requests") else [m.store.get_request(req.id)]
    assert len(held) == 1 and held[0].status["confirm"]["tool"] == ADD and held[0].status["confirm"]["args"] == call
    assert goals.get(m.store, g["id"])["checklist"] == before


@pytest.mark.parametrize("tool,args,head,verb", [
    (CHANGE, {"goal": GOAL, "step": "Find a supplier", "hours": 6}, f"Change Find a supplier in {GOAL}", "Change step"),
    (REMOVE, {"goal": GOAL, "step": "Find a supplier", "how": "skip"}, f"Skip Find a supplier in {GOAL}", "Skip step"),
    (REMOVE, {"goal": GOAL, "step": "Find a supplier"}, f"Remove Find a supplier from {GOAL}", "Remove step"),
    (LINK, {"goal": GOAL, "step": "Find a supplier", "waits_on": "Fit out the shop"},
     "Make Find a supplier wait on Fit out the shop", "Link steps"),
    (UNLINK, {"goal": GOAL, "step": "Open the doors", "waits_on": "Order the first stock"},
     "Stop Open the doors waiting on Order the first stock", "Unlink steps"),
    (goaltools.RHYTHM_TOOL, {"goal": GOAL, "every_hours": 12}, f"Change how often I work on {GOAL}", "Set rhythm"),
    (goaltools.RHYTHM_TOOL, {"goal": GOAL, "paused": True}, f"Pause {GOAL}", "Pause goal"),
    (goaltools.GOAL_CHANGE_TOOL, {"goal": GOAL, "title": "Open the plant shop"}, f"Change the goal {GOAL}",
     "Change goal"),
    (goaltools.CREATE_TOOL, {"title": "Plant a hedge", "outcome": "A hedge grows along the fence"},
     "Create the goal Plant a hedge", "Create goal"),
])
def test_every_change_has_its_own_template_headline_and_named_verb(tmp_path, monkeypatch, tool, args, head, verb):
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    _shop(m)
    got = cardcases.read_back(m, sent, cardcases.held(m, "change the shop's plan", tool, args))
    # The header names the change, the goal with it when all of it fits; the goal is always in the block below.
    assert got["telegram"].split("\n")[0] == "Approval needed: " + head and "\nI would change\n" in got["telegram"]
    assert got["buttons"][:3] == [verb, "Edit", "Skip"]


def test_a_change_card_shows_before_and_after_and_the_new_finish_and_path(tmp_path, monkeypatch):
    m, _ = cardcases.owner_manager(tmp_path, monkeypatch)
    _shop(m)
    c = goaltools.card(m.store, CHANGE, {"goal": GOAL, "step": "Order the first stock", "hours": 14})
    assert c["fields"] == [f"Goal: {GOAL}", "Step: Order the first stock", "Takes: 6 hours → 14 hours",
                           "Finish: 20 hours → 26 hours",
                           "Critical path: Sign the lease → Fit out the shop → Open the doors → now Sign the lease → "
                           "Find a supplier → Order the first stock → Open the doors"]
    r = goaltools.card(m.store, goaltools.RHYTHM_TOOL, {"goal": GOAL, "every_hours": 12, "paused": True})
    assert r["fields"] == [f"Goal: {GOAL}", "Every: 6 hours → 12 hours", "Working: on → paused"]


def test_every_goal_kind_is_a_template_and_known_to_the_card():
    for kind in set(goaltools.CARD_KINDS) | {"goal pause", "goal resume"}:
        assert kind in cardtemplates.TEMPLATES and kind in cardtemplates.GOAL_KINDS
        assert cardtemplates.TEMPLATES[kind].buttons == ("{verb}", cardtemplates.EDIT, cardtemplates.SKIP)
        assert cardtemplates.verb(kind) not in writekinds.BANNED


# -- his press: the exact call once, through the inbox; Skip nothing; a second press nothing -----------------------

@pytest.fixture
def pressed(tmp_path, monkeypatch):
    from tests.test_card_answer_event import settle_tasks, tap
    from tests.test_askcard import deliver_card, tap_of  # noqa: F401
    from inkbox_claude import telegram
    from tests.test_askcard import OWNER_TG
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    m.approver_telegram_id = OWNER_TG

    async def quiet(*a, **k):
        return None
    monkeypatch.setattr(telegram, "edit_message", quiet)
    monkeypatch.setattr(telegram, "answer_tap", quiet)
    g = _shop(m)
    performed = []

    async def perform(tool, args):
        # The confirm path's caller (JevAgent.perform: a ToolBox with _confirmed) carrying out the held call.
        performed.append((tool, dict(args)))
        return {"ok": True, "summary": await goaltools.call(m, tool, args, approved=True)}
    m.caller = SimpleNamespace(perform=perform)
    m._asked_by_owner = lambda req: True
    call = {"goal": GOAL, "step": "Paint the sign", "after": ["Fit out the shop"], "hours": 2, "kind": "action"}
    req = cardcases.held(m, "add a step after fit out the shop: paint the sign", ADD, call)
    body = deliver_card(m, req.id, f"Add Paint the sign to {GOAL}", msg_id=str(500 + req.id))

    def press(choice):
        async def go():
            out = await askcard.tap(m, tap(req, choice, body))
            await settle_tasks()
            return out
        return asyncio.run(go())
    return SimpleNamespace(m=m, g=g, req=req, call=call, performed=performed, press=press)


def test_his_press_applies_exactly_that_call_once_and_the_network_recomputes(pressed):
    p = pressed
    p.press("yes")
    assert p.performed == [(ADD, p.call)]
    g = goals.get(p.m.store, p.g["id"])
    v = goalplan.view(g["checklist"])
    added = [a for a in goalplan.activities(g["checklist"]) if a["text"] == "Paint the sign"]
    assert len(added) == 1 and added[0]["hours"] == 2 and added[0].get("hours_set")
    assert v["finish_hours"] == 20 and v["timed"]
    assert p.m.store.get_request(p.req.id).state == "done"
    p.press("yes")                                      # a second press does nothing
    assert p.performed == [(ADD, p.call)]
    assert sum(a["text"] == "Paint the sign" for a in goalplan.activities(goals.get(p.m.store, p.g["id"])["checklist"])) == 1


def test_skip_changes_nothing(pressed):
    p = pressed
    before = goals.get(p.m.store, p.g["id"])["checklist"]
    p.press("no")
    assert p.performed == []
    assert goals.get(p.m.store, p.g["id"])["checklist"] == before
    assert p.m.store.get_request(p.req.id).state != "pending"
