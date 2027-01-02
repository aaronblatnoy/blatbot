"""Public lookups never wait for the owner (2026-12-17).

The owner: "public records like linkedin shouldn't require permission." A colleague in a group asked
the assistant to research someone's public background. Plain talk answered with its sentinel ("this
needs work"), and that flag alone held the ask for his yes; her next messages, sent while a run was
going in the room, skipped plain talk and ran. Whether a public lookup waited depended on whether
something else happened to be running.

Now an ask from someone who is not the owner waits for him only when (a) it is his to decide for a
reason other than needing a tool (it is about him, private information, his opinion or decision,
permissions and roles), or (b) the work needs a scope that person may not use: neither their roles
nor the public set (GATE_PUBLIC_SCOPES, "Lookups anyone may ask for"; by default the read scopes of
the registry's public web system).
"""
import asyncio
import re
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import manager as gm, scopes
from inkbox_claude.gate.router import Router, RouterOutput, RouterRequest
from test_gate import FakeExecutor
from test_group_plain_talk import OWNER_TG, _group_meta, _manager

ASK = "does Lee Marsh at Finch Partners have a fintech background. please do research and report back to us"
ANSWER = "Dana, Lee Marsh led payments at a lender for six years."


class LookupRouter:
    """The usual flow's router: a public lookup, or whatever the test sets."""

    def __init__(self, plain):
        self.plain = plain
        self.plain_calls = []
        self.calls = []
        self.next = RouterOutput(reply="Looking into it.", task_title="Research Lee Marsh",
                                 request=RouterRequest(prompt="Research Lee Marsh's background", scopes=["web"],
                                                       summary="Research Lee Marsh"))

    async def plain_talk(self, **kw):
        self.plain_calls.append(kw)
        return self.plain

    async def plan_query(self, **kw):
        return None

    async def route(self, **kw):
        self.calls.append(kw)
        if kw.get("action") is False:
            return RouterOutput(reply=ANSWER)
        return self.next.model_copy(deep=True)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("GATE_GROUP_PLAIN_TALK", raising=False)
    monkeypatch.delenv("GATE_PUBLIC_SCOPES", raising=False)
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, sent = _manager(tmp_path, Router.PLAIN_TALK_SENTINEL)
    m.router = LookupRouter(Router.PLAIN_TALK_SENTINEL)
    m.executor = FakeExecutor()
    m.executor.result = {"ok": True, "summary": ANSWER, "tool_calls": ["WebSearch"], "raw": ANSWER}
    return SimpleNamespace(m=m, sent=sent)


async def in_group(m, text, user_id="4242", name="Dana Ruiz"):
    s = m.get("tg:-100")
    s.room = "--- WHERE YOU ARE ---\nThis is a group conversation on Telegram."
    meta = {**_group_meta(user_id), "group_title": "Harbor Team", "contact": {"name": name}}
    await s.handle_inbound(text, "telegram", meta)
    for _ in range(100):
        await asyncio.sleep(0.01)
        if all(r.state not in ("approved", "running") for r in requests(m)):
            break


def requests(m):
    with m.store._lock:
        rows = m.store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()
    return [m.store.get_request(int(r["id"])) for r in rows]


def cards(t):
    return [x for x in t.sent if (x[3] or {}).get("ask_request_id")]


def room(t):
    return [x[1] for x in t.sent if x[0] == "tg:-100"]


def test_the_incident_ask_runs_with_no_card(setup):
    t = setup
    asyncio.run(in_group(t.m, ASK))
    req, = requests(t.m)
    assert req.state == "done" and not (req.status or {}).get("owner_deferral")
    # Exactly the public set: what it asked for of it, the rest of it added, every run's own reads aside.
    assert set(req.scopes) | set(scopes.DEFAULT_SCOPES) == set(scopes.public_scopes()) | set(scopes.DEFAULT_SCOPES)
    assert cards(t) == [] and t.m.store.pending() == []
    # The run posts its answer in the group itself (the existing group reply path); the owner is told it ran,
    # with no ask card.
    assert not any((x[3] or {}).get("ask_request_id") for x in t.sent)
    assert t.m.router.plain_calls, "plain talk was asked first and said it needs work"


def test_a_public_lookup_is_not_held_whether_or_not_a_run_is_going(setup):
    t = setup
    m = t.m
    from test_follow_up_joins import JudgePicker
    m.task_picker = JudgePicker()        # judges it its own ask, beside the run going in the room
    m.router_defines_requests = False
    task = m.store.create_task("Something else")
    other = m.store.create_request(chat_id="tg:-100", sender="telegram:5151", sender_name="Omar Pike",
                                   mode="telegram", subject="", original_message="unrelated", summary="Unrelated",
                                   scopes=["web"], prompt="x", state="running", task_id=task["id"])
    asyncio.run(in_group(m, "what does Finch Partners invest in? look at their site"))
    mine = [r for r in requests(m) if r.id != other.id]
    assert [r.state for r in mine] == ["done"] and cards(t) == []


def test_an_ask_that_needs_something_of_the_owners_is_held_with_one_line(setup):
    t = setup
    m = t.m
    m.router.next = RouterOutput(reply="Let me check.", task_title="Free time", request=RouterRequest(
        prompt="Look at the calendar for Tuesday", scopes=["calendar"], summary="Look at Tuesday"))
    asyncio.run(in_group(m, "can we get time with the boss on tuesday"))
    req, = m.store.pending()
    assert req.status["outside_roles"] == ["calendar"]
    card, = cards(t)
    assert re.search(r"Needs: .*calendar.*, which Dana Ruiz may not use", card[1], re.I)


@pytest.mark.parametrize("words,needs_owner", [
    ("what does Robin think of the Finch deal", True),
    ("what permissions has Robin given me and the team?", False),
])
def test_an_ask_about_him_or_permissions_is_held_as_today(setup, words, needs_owner):
    t = setup
    m = t.m
    m.router.next = RouterOutput(reply="One moment.", needs_owner=needs_owner,
                                 owner_action="Share his view.", request=None)
    asyncio.run(in_group(m, words))
    req, = m.store.pending()
    assert req.status["owner_deferral"]
    assert cards(t)


def test_small_talk_is_still_answered_by_plain_talk(setup):
    t = setup
    t.m.router.plain = "Ha, fair point. Mondays are rough."
    asyncio.run(in_group(t.m, "blatbot mondays are the worst right"))
    assert room(t) == ["Ha, fair point. Mondays are rough."]
    assert requests(t.m) == [] and t.m.router.calls == []


def test_the_setting_can_empty_the_public_set_and_then_the_lookup_is_held(setup, monkeypatch):
    t = setup
    monkeypatch.setenv("GATE_PUBLIC_SCOPES", "none")
    assert scopes.public_scopes() == []
    asyncio.run(in_group(t.m, ASK))
    req, = t.m.store.pending()
    assert "web" in req.status["outside_roles"]
    assert cards(t)


def test_the_default_public_set_is_the_public_web_systems_reads(monkeypatch):
    monkeypatch.delenv("GATE_PUBLIC_SCOPES", raising=False)
    from inkbox_claude.gate import workscope
    assert scopes.public_scopes() == [s for s in workscope.system_scopes(scopes.PUBLIC_SYSTEM)
                                      if s in scopes.READ_SCOPES]
    monkeypatch.setattr(scopes, "SCOPE_TREE_SYSTEMS", {})
    assert scopes.public_scopes() == []
    from inkbox_claude.gate import settings
    knob = settings.spec("GATE_PUBLIC_SCOPES")
    assert knob["label"] == "Lookups anyone may ask for" and knob["default"] == ""


def test_a_role_members_read_inside_their_role_runs_without_a_card(setup, monkeypatch):
    t = setup
    m = t.m
    read = next(s for s in scopes.READ_SCOPES if s not in scopes.public_scopes()
                and s not in scopes.OWNER_ONLY_SCOPES)
    monkeypatch.setattr(m.store, "trust_for",
                        lambda handles: {"role": "analyst", "scopes": [read], "person": "Dana Ruiz"})
    m.router.next = RouterOutput(reply="Looking.", task_title="Read it", request=RouterRequest(
        prompt="Read it", scopes=[read], summary="Read it"))
    asyncio.run(in_group(m, "pull the latest numbers for me"))
    req, = requests(m)
    assert req.state == "done" and cards(t) == []
    assert set(req.scopes) - set(scopes.DEFAULT_SCOPES) == {read} | (set(scopes.public_scopes())
                                                                     - set(scopes.DEFAULT_SCOPES))


def test_a_named_public_set_with_the_web_in_it_still_runs_a_web_lookup(setup, monkeypatch):
    t = setup
    monkeypatch.setenv("GATE_PUBLIC_SCOPES", "web")
    assert scopes.public_scopes() == ["web"] and scopes.implied_for_anyone() == []
    asyncio.run(in_group(t.m, ASK))
    req, = requests(t.m)
    assert req.state == "done" and cards(t) == []
