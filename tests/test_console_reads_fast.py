"""The console's read routes answer fast and never wait for one another (owner, 2026-12-21: pages sat blank for five
to seven seconds; "slow means broken").

Two causes, each caught here:
- a read built its answer on the gateway's one event loop, so a page's reads (and the bot's own message handling)
  waited for each other in turn: a deliberately slow read must not delay a fast one asked for at the same moment,
  nor the loop itself;
- a read that is slow in itself: the schedules list took seconds because every schedule shown recompiled a word
  pattern for each of thousands of tool names. Every read below is timed against a store holding a realistic
  number of made-up rows, under a stated budget.

Made-up names and texts only."""

from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import access, api
from inkbox_claude.console import routes as console_routes
from inkbox_claude.gate import schedules as sched_mod
from inkbox_claude.gate import suggestions
from inkbox_claude.gate.store import WATCH_TIMER, Store

# A read the console asks for on page load must answer well inside a second on a full store.
READ_BUDGET_S = 1.0

READS = [
    "/console/api/requests?state=pending",
    "/console/api/approvals/ledger?limit=200",
    "/console/api/goals",
    "/console/api/scopes",
    "/console/api/workstreams?manual=1",
    "/console/api/proofs/open",
    "/console/api/tasks?from=console",
    "/console/api/schedules",
    "/console/api/suggestions",
    "/console/api/roles/summary",
    "/console/api/followups",
    "/console/api/tasks",
    "/console/api/inbox",
    "/console/api/inbox?limit=1000",
    "/console/api/outbox",
    "/console/api/settings",
]

PROMPTS = [
    "Each morning look over the shared inbox for anything from the Larkspur team and tell me what needs an answer.",
    "Check the release page of the demo app and send a note when a new version appears. Use send_message for it.",
    "Every Friday read the week's calendar and list the meetings that have no notes yet, with who asked for them.",
    "Watch the price page for the Orchard plan; when it changes, write down the old and new price and the date.",
    "Read the team tracker and tell me which items have had no update for a week, oldest first, one line each.",
]


def _fast_sqlite(store: Store) -> None:
    store._db.execute("PRAGMA synchronous=OFF")
    store._db.execute("PRAGMA journal_mode=MEMORY")


@pytest.fixture(scope="module")
def full_store(tmp_path_factory):
    """Thousands of requests and messages, hundreds of schedules, timers, follow-ups and suggestions."""
    store = Store(str(tmp_path_factory.mktemp("reads") / "gate.db"))
    _fast_sqlite(store)
    now = time.time()
    tasks = [store.create_task(f"Made-up task {i}")["id"] for i in range(300)]
    for i in range(3000):
        tid = tasks[i % len(tasks)]
        store.create_request(
            chat_id=f"chat-{i % 40}", sender=f"person-{i % 60}", sender_name=f"Person {i % 60}", mode="console",
            subject="", original_message=f"Please look at item {i}", summary=f"Look at item {i}", scopes=["web"],
            prompt=f"look at item {i}", state=("pending" if i % 50 == 0 else "done"), task_id=tid)
    for i in range(3000):
        store.add_message(f"chat-{i % 40}", "inbound" if i % 2 else "outbound", f"Made-up message {i}", "console")
    for i in range(200):
        sched = store.create_schedule(
            chat_id="owner", task_id=tasks[i], title=f"Made-up schedule {i}", prompt=PROMPTS[i % len(PROMPTS)],
            kind="every", scopes=["web"], timezone="America/New_York", report_mode="changed", cadence_kind="every",
            cadence={"minutes": 60 + i}, report_every_time=False, origin_mode="console", origin_chat_id="owner")
        store.update_schedule(sched.id, state="active", next_run=now + 600 + i)
        for r in range(4):
            run_id = store.create_schedule_run(sched.id, None, now - 3600 * (r + 1))
            store.finish_schedule_run(run_id, finished_at=now - 3600 * (r + 1) + 30, complete=True,
                                      outcome="complete", result_line="Nothing new.", final_status="OK",
                                      denied=[], note="", changed=False, cost_usd=0.01)
    for i in range(300):
        store.create_system_timer(kind=WATCH_TIMER, title=f"Made-up watch {i}",
                                  cadence={"seconds": 300, "source": f"source-{i}"},
                                  state="active", next_run=now + 300)
    for i in range(100):
        for k in range(3):
            store.add_followup(task_id=tasks[i], request_id=0, chat_id="owner", requester="Person 1",
                               scopes=[], due_at=now + 3600 * (k + 1), note=f"Check back on item {i}.{k}")
    # The event inbox: a thousand events of every kind, most of them tied to the request, schedule, follow-up or
    # proof they belong to, so the inbox read works out every subject and outcome (console/inboxfacts.py).
    scheds = [s.id for s in store.schedules()][:50]
    fups = [f["id"] for f in store.pending_followups()][:50]
    for i in range(1000):
        k = i % 5
        if k == 0:
            eid = store.insert_inbox_event(f"chat-{i % 40}", "telegram", f"m-{i}", "telegram", f"Made-up note {i}",
                                           {"sender": f"person-{i % 60}"})
            store.claim_inbox_event(eid)
            mid = store.add_message(f"chat-{i % 40}", "inbound", f"Made-up note {i}", "telegram")
            store.record_inbound_arrival(mid, arrived_at=float(store.inbox_event(eid)["created_at"]),
                                         sender=f"person-{i % 60}", chat_id=f"chat-{i % 40}")
            store.create_request(
                chat_id=f"chat-{i % 40}", sender=f"person-{i % 60}", sender_name=f"Person {i % 60}", mode="telegram",
                subject="", original_message=f"Made-up note {i}", summary=f"Answer note {i}", scopes=[],
                prompt=f"note {i}", state="done", task_id=tasks[i % len(tasks)], inbound_id=mid)
            store.finish_inbox_event(eid, "done")
        elif k == 1:
            store.insert_inbox_event("owner", "schedule", f"s-{i}", "schedule", f"Made-up run {i}",
                                     {"schedule_id": scheds[i % len(scheds)] if scheds else 0,
                                      "request_id": 1 + i % 3000}, kind="timer")
        elif k == 2:
            store.insert_inbox_event("owner", "followup", f"f-{i}", "followup", f"Made-up check {i}",
                                     {"followup_id": fups[i % len(fups)] if fups else 0}, kind="timer")
        elif k == 3:
            store.insert_inbox_event("owner", "proof", f"p-{i}", "proof", f"Made-up review {i}",
                                     {"proof": {"caption": f"Made-up proof {i}"}}, kind="timer")
        else:
            store.insert_inbox_event(f"chat-{i % 40}", "telegram", f"x-{i}", "telegram", f"Steer {i}",
                                     {"sender": "person-1", "request_id": 1 + (i * 7) % 3000})
    assert suggestions._ensure(store)
    for i in range(500):
        suggestions._write(store, "INSERT INTO suggestions(id, pass_slot, text, task, why, source_refs, dedupe_key, "
                                  "kind, status, created_at) VALUES(?,?,?,?,?,?,?,?,'pending',?)",
                           (100000 + i, "events", f"Offer {i}", f"Do thing {i}", "It came up", "[]", f"offer-{i}",
                            "other", now - i))
        suggestions._write(store, "INSERT INTO suggestion_items(key, considered_at, suggestion_id) VALUES(?,?,?)",
                           (f"item-{i}", now - i, 100000 + i))
    return store


class _Gateway:
    def __init__(self, store: Store):
        self.cfg = SimpleNamespace()
        manager = SimpleNamespace(store=store)
        manager.schedules = sched_mod.ScheduleService(manager)
        self.sessions = manager


def _app(store: Store) -> web.Application:
    app = web.Application()
    console_routes.register(app, _Gateway(store))
    return app


@pytest.mark.slow
@pytest.mark.parametrize("path", READS)
def test_each_read_answers_inside_its_budget_on_a_full_store(full_store, monkeypatch, path):
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)

    async def go():
        async with TestClient(TestServer(_app(full_store))) as client:
            await (await client.get(path)).read()   # the first call may make a table; time the next ones
            took = []
            for _ in range(20):     # its own speed, not the machine's load: the best of two, on a busy machine of more
                if len(took) >= 2:
                    if min(took) < READ_BUDGET_S:
                        break
                    await asyncio.sleep(0.25)
                t = time.perf_counter()
                resp = await client.get(path)
                await resp.read()
                took.append(time.perf_counter() - t)
                assert resp.status == 200, (path, resp.status)
            return min(took)

    took = asyncio.run(go())
    assert took < READ_BUDGET_S, f"{path} took {took:.2f}s (budget {READ_BUDGET_S}s)"


@pytest.mark.slow
def test_the_schedules_read_lists_every_schedule_and_timer(full_store, monkeypatch):
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)

    async def go():
        async with TestClient(TestServer(_app(full_store))) as client:
            return await (await client.get("/console/api/schedules")).json()

    rows = asyncio.run(go())["schedules"]
    assert sum(1 for r in rows if not r.get("system")) == 200
    assert sum(1 for r in rows if r.get("system")) == 300


@pytest.mark.slow
def test_the_inbox_read_names_and_follows_every_event_it_can(full_store, monkeypatch):
    """The inbox read on the full store works out a subject for the events whose records name them, and the
    request each became, inside the same budget as every other read (one batch of queries, never one per row)."""
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)

    async def go():
        async with TestClient(TestServer(_app(full_store))) as client:
            return await (await client.get("/console/api/inbox?limit=1000")).json()

    events = [e for lane in asyncio.run(go())["lanes"] for e in lane["events"]]
    assert len(events) == 1000
    named = [e for e in events if e.get("subject")]
    followed = [e for e in events if e.get("outcome")]
    assert len(named) >= 800, len(named)
    assert len(followed) >= 600, len(followed)
    assert all(e["outcome"]["state"] for e in followed)


@pytest.mark.slow
def test_a_slow_read_does_not_hold_up_a_fast_one_or_the_loop(tmp_path, monkeypatch):
    """Two reads asked for at the same moment: the fast one answers at its own speed while the slow one is still
    building, and the event loop (where the bot handles its messages) keeps turning the whole time."""
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    store = Store(str(tmp_path / "gate.db"))
    slow_s = 2.0

    def slow_roles_summary(_store):
        time.sleep(slow_s)   # a read that blocks for two seconds, the way a heavy one used to
        return {"roles": []}

    monkeypatch.setattr(api, "roles_summary", slow_roles_summary)

    async def go():
        async with TestClient(TestServer(_app(store))) as client:
            await (await client.get("/console/api/tasks")).read()
            gaps = []

            async def ticker():
                last = time.perf_counter()
                while True:
                    await asyncio.sleep(0.02)
                    now = time.perf_counter()
                    gaps.append(now - last)
                    last = now

            async def timed(path):
                t = time.perf_counter()
                resp = await client.get(path)
                await resp.read()
                assert resp.status == 200
                return time.perf_counter() - t

            tick = asyncio.create_task(ticker())
            start = time.perf_counter()
            slow = asyncio.create_task(timed("/console/api/roles/summary"))
            await asyncio.sleep(0.05)   # the slow read is under way first
            await timed("/console/api/tasks")
            # Measured from the moment both were under way: the test's client shares the server's loop, so a loop
            # held by the slow read would hold the fast one's clock too.
            fast_done = time.perf_counter() - start
            slow_took = await slow
            tick.cancel()
            return fast_done, slow_took, time.perf_counter() - start, max(gaps)

    fast_done, slow_took, total, worst_gap = asyncio.run(go())
    assert slow_took >= slow_s
    assert fast_done < 0.6, f"the fast read answered {fast_done:.2f}s after the slow one began"
    assert worst_gap < 0.5, f"the event loop stood still for {worst_gap:.2f}s"
    assert total < slow_s + 1.0


def test_a_read_off_the_loop_carries_exactly_what_it_did_on_it(tmp_path, monkeypatch):
    """Same bytes and the same Content-Type as _json() followed by clean_responses, the path every read took
    before; and a body the loop built is still cleaned (off the loop) on its way out."""
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    data = {"title": "Café plan — draft", "rows": [{"n": 1, "text": "token sk-test-0000000000000000000000 here",
                                                    "path": "/srv/demo/projects/notes.md"}],
            "count": 3, "none": None, "ok": True, "x": 1.5}

    async def old(request):
        return console_routes._json(data)

    async def new(request):
        return await console_routes._json_off(lambda: data)

    async def old_raw(request):
        return web.json_response(data)

    async def new_raw(request):
        return await console_routes._json_off(lambda: data, display=False)

    async def go():
        app = web.Application()
        app.middlewares.append(console_routes.clean_responses)
        for name, fn in (("old", old), ("new", new), ("old-raw", old_raw), ("new-raw", new_raw)):
            app.router.add_get(f"/console/api/{name}", fn)
        async with TestClient(TestServer(app)) as client:
            out = {}
            for name in ("old", "new", "old-raw", "new-raw"):
                resp = await client.get(f"/console/api/{name}")
                out[name] = (resp.headers["Content-Type"], await resp.read())
            return out

    out = asyncio.run(go())
    assert out["old"] == out["new"]
    assert out["old-raw"] == out["new-raw"]
    assert out["old"][0] == "application/json; charset=utf-8"
    assert "sk-test-0000000000000000000000" not in out["new"][1].decode("utf-8")   # still cleaned
    json.loads(out["new"][1])


def test_names_tool_finds_exactly_what_the_word_pattern_finds():
    def old(prompt, tool):
        short = tool.rsplit("__", 1)[-1]
        if "_" not in short and short.lower() == short:
            return ""
        return short if re.search(r"\b" + re.escape(short) + r"\b", prompt) else ""

    tools = ["mcp__demo__send_message", "mcp__demo__send_message_v2", "mcp__x__ReadPage", "mcp__x__logs",
             "mcp__y__get_page", "Bash", "mcp__z__list_items"]
    prompts = ["Use send_message to tell me.", "use send_message_v2 now", "call ReadPage then ReadPages",
               "check the logs", "xget_page and get_pagex", "run Bash", "list_items, list_items.", "", "nothing"]
    for p in prompts:
        for t in tools:
            assert sched_mod.names_tool(p, t) == old(p, t), (p, t)
