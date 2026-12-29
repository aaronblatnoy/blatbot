"""The owner's coding harness reads and changes his tasks as the assistant's own runs do: the console endpoints behind it
(console/api.py read_task, update_task, set_task_state by name) and the stdio tools (scripts/task_mcp.py).

The owner, 2026-12-29: it "should have access to the tasks and be able to manipulate those as blatbot would".

A real manager on a throwaway store, the real routes with their cleaning on the way out; made-up names only."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.console import routes
from inkbox_claude.gate import outside, settings, taskprogress, tasktools, todos
from inkbox_claude.gate import workstreams as ws
from tests.test_owner_channel import build

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "task_mcp.py"
API = "/console/api/tasks/"


@pytest.fixture
def m(monkeypatch, tmp_path):
    monkeypatch.setenv("TODO_LOG", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    ws._RULES_CACHE.clear()

    async def fresh(manager, wait=0):
        return {}
    monkeypatch.setattr(outside, "fresh", fresh)
    yield build(tmp_path, monkeypatch)[0]
    settings.bind(None)
    settings.invalidate()


def calls(m, *steps):
    """Each (method, path, body) through the real routes, in turn: [(status, answer)]."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        app = web.Application(middlewares=[routes.clean_responses])
        app["console.gateway"] = SimpleNamespace(sessions=m)
        R = routes
        app.router.add_get(API + "read", R._endpoint(R.get_task_read))
        app.router.add_post(API + "update", R._endpoint(R.post_task_update, mutation=True))
        app.router.add_post(API + "create", R._endpoint(R.post_task_create, mutation=True))
        app.router.add_post(API + "state", R._endpoint(R.post_task_state, mutation=True))
        out = []
        async with TestClient(TestServer(app)) as client:
            origin = {"Origin": str(client.make_url("")).rstrip("/")}
            for method, path, body, *headers in steps:
                kw = {"params": body} if method == "GET" else {"json": body}
                resp = await client.request(method, API + path, headers=headers[0] if headers else origin, **kw)
                out.append((resp.status, await resp.json()))
        return out
    return asyncio.run(go())


def task(m, title="Send Dana the board figures"):
    return int(m.store.create_task(title, [])["id"])


def test_a_change_goes_through_the_runs_own_tool_and_a_read_gives_it_back(m, monkeypatch):
    tid = task(m)
    used = []
    real = tasktools.run_update

    async def spy(args, manager, request, **kw):
        used.append((args["ref"], kw))
        return await real(args, manager, request, **kw)
    monkeypatch.setattr(tasktools, "run_update", spy)
    (s1, a), (s2, b) = calls(
        m, ("POST", "update", {"task": f"T{tid}", "done": ["Found the figures"], "left": ["Send them to Dana"],
                               "note": "Dana moved the meeting.", "due": "tomorrow", "priority": "high"}),
        ("GET", "read", {"task": "the board figures"}))
    assert (s1, a["ok"]) == (200, True) and "kept its progress note" in a["said"] and "noted" in a["said"]
    assert used == [(f"T{tid}", {"by": "owner"})]
    t = m.store.get_task(tid)
    assert t.priority == "high" and t.due_at
    note = taskprogress.of(t)
    assert (note["done"], note["left"], note["by"]) == (["Found the figures"], ["Send them to Dana"], "owner")
    assert (s2, b["ok"]) == (200, True) and f"task T{tid}:" in b["said"]
    assert "progress note (kept by the owner" in b["said"] and "\n" in b["said"]
    assert "done: Found the figures" in b["said"] and "left: Send them to Dana" in b["said"]
    assert "Dana moved the meeting." in b["said"]


def test_closing_on_evidence_is_the_owners_and_still_needs_what_shows_it(m):
    tid = task(m)
    todos.add_for_task(m.store, tid, by="Console")
    (_, bare), (_, closed) = calls(
        m, ("POST", "update", {"task": f"T{tid}", "state": "done"}),
        ("POST", "update", {"task": f"T{tid}", "state": "done", "why": "The figures went out on Monday."}))
    assert bare["said"].startswith("Not changed: closing an item needs")
    assert closed["said"].endswith("closed it as done.")
    t = m.store.get_task(tid)
    assert (t.state, t.meta["state_by"]) == ("done", "owner")
    entry, _ = tasktools.find(m.store, f"T{tid}")
    assert entry["closed_by"] == "owner"


def test_a_run_is_still_recorded_as_the_run(m):
    tid = task(m)
    req = m.store.create_request(chat_id="owner", sender="Robin", sender_name="Robin Vale", mode="telegram", subject="",
                                 original_message="x", summary="x", scopes=[], prompt="x", state="running",
                                 task_id=task(m, "What is open"))
    asyncio.run(tasktools.run_update({"ref": f"T{tid}", "left": [], "state": "dropped",
                                      "why": "It is another person's to do."}, m, req))
    t = m.store.get_task(tid)
    assert (t.state, t.meta["state_by"], taskprogress.of(t)["by"]) == ("closed", "run", "run")


def test_without_a_task_the_read_is_the_open_list(m):
    ((_, made), (_, got)) = calls(m, ("POST", "create", {"title": "Book the hall by tomorrow", "priority": "high"}),
                                  ("GET", "read", {}))
    assert made["said"].startswith(f"Added T{made['id']}: Book the hall")
    entry, _ = tasktools.find(m.store, f"T{made['id']}")
    assert f"[E{entry['id']}] Book the hall" in got["said"] and "due tomorrow" in got["said"]


def test_make_close_reopen_and_drop_by_name(m):
    tid = calls(m, ("POST", "create", {"title": "Order the club shirts"}))[0][1]["id"]
    got = calls(m, *(("POST", "state", {"task": w, "action": a}) for w, a in (
        ("club shirts", "close"), (f"T{tid}", "close"), ("club shirts", "reopen"), (f"T{tid}", "reopen"), (f"T{tid}", "drop"))))
    assert [a["ok"] for _, a in got] == [True, False, True, False, True]
    assert [a["said"].split()[0] for _, a in got][::2] == ["Closed:", "Reopened:", "Dropped:"]
    assert "already closed" in got[1][1]["said"] and "already open" in got[3][1]["said"]
    t = m.store.get_task(tid)
    assert (t.state, t.meta["state_by"]) == ("closed", "owner")


def test_a_list_line_with_no_task_closes_and_comes_back(m):
    e = todos.add(m.store, "Outline the club newsletter", "club")
    (_, a), (_, b), (_, c) = calls(m, ("POST", "state", {"task": "newsletter outline", "action": "close"}),
                                   ("POST", "state", {"task": f"E{e['id']}", "action": "close"}),
                                   ("POST", "state", {"task": f"E{e['id']}", "action": "reopen"}))
    assert a["said"] == "Closed: Outline the club newsletter" and "already closed" in b["said"]
    assert "put it back on the list" in c["said"] and todos.get(m.store, int(e["id"]))["closed_at"] is None


def test_an_unknown_task_says_so_two_that_fit_are_named_and_a_shared_thread_is_left_alone(m):
    a, b = task(m, "Book the hall for the dinner"), task(m, "Book the hall for the seminar")
    shared = task(m, "Prepared actions")
    got = calls(m, ("GET", "read", {"task": "T999"}), ("GET", "read", {"task": "the quarterly review"}),
                ("POST", "update", {"task": "T999", "note": "x"}), ("POST", "state", {"task": "T999", "action": "close"}),
                ("POST", "state", {"task": "book the hall", "action": "close"}),
                ("POST", "state", {"task": f"T{shared}", "action": "close"}),
                ("POST", "state", {"task": f"T{a}", "action": "explode"}), ("POST", "update", {"note": "x"}))
    for status, answer in got[:4]:
        assert status == 200 and not answer["ok"] and answer["said"].startswith("No task goes by that")
    assert not got[4][1]["ok"] and f"T{a}: Book the hall" in got[4][1]["said"] and f"T{b}: " in got[4][1]["said"]
    assert not got[5][1]["ok"] and "standing thread" in got[5][1]["said"]
    assert [s for s, _ in got[6:]] == [400, 400]
    assert all(m.store.get_task(t).is_open for t in (a, b, shared))


def test_a_change_from_another_origin_is_refused(m):
    tid = task(m)
    got = calls(m, ("POST", "update", {"task": f"T{tid}", "note": "x"}, {"Origin": "https://evil.example.com"}),
                ("POST", "update", {"task": f"T{tid}", "note": "x"}, {}))
    assert [s for s, _ in got] == [403, 403]


def test_the_routes_are_registered_before_the_one_that_takes_a_number():
    src = Path(routes.__file__).read_text(encoding="utf-8")
    assert 0 < src.index('add_get("/console/api/tasks/read", _endpoint(get_task_read))') < src.index('"/console/api/tasks/{id}"')
    assert 'add_post("/console/api/tasks/update", _endpoint(post_task_update, mutation=True))' in src


# -- the stdio tools -------------------------------------------------------------------------------------------

@pytest.fixture
def mcp():
    spec = importlib.util.spec_from_file_location("task_mcp_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def talk(mcp, monkeypatch, *messages):
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(json.dumps(x) for x in messages) + "\n"))
    monkeypatch.setattr(sys, "stdout", out)
    mcp.serve()
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_the_tools_and_one_call_over_stdio(mcp, monkeypatch):
    asked = []

    def http(method, path, body=None):
        asked.append((method, path, body))
        return {"ok": True, "id": 12, "said": "Send Dana the figures: kept its progress note."}
    monkeypatch.setattr(mcp, "http", http)
    init, listed, called, unknown = talk(
        mcp, monkeypatch, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "task_update", "arguments": {"task": "T12", "left": [], "other": 1}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "explode"}})
    assert init["result"]["serverInfo"]["name"] == "blatbot-tasks"
    assert [t["name"] for t in listed["result"]["tools"]] == [
        "open_tasks", "task_read", "task_update", "task_make", "task_close", "task_drop", "task_reopen"]
    assert asked == [("POST", API + "update", {"task": "T12", "left": []})]
    assert called["result"] == {"content": [{"type": "text", "text": "Send Dana the figures: kept its progress note."}]}
    assert unknown["result"]["isError"] is True


def test_each_tool_calls_its_endpoint_and_a_refusal_is_plain_text(mcp, monkeypatch):
    asked = []
    monkeypatch.setattr(mcp, "http", lambda *a: asked.append(a) or {"ok": True, "said": "ok"})
    for name, args in (("open_tasks", {}), ("task_read", {"task": "board figures"}),
                       ("task_make", {"title": "Book the hall", "due": "2031-01-04"}),
                       ("task_close", {"task": "T1"}), ("task_drop", {"task": "T1"}), ("task_reopen", {"task": "T1"})):
        assert mcp.call(name, args) == ("ok", True)
    assert asked == [("GET", API + "read"), ("GET", API + "read?task=board+figures"),
                     ("POST", API + "create", {"title": "Book the hall", "due_at": "2031-01-04"}),
                     *(("POST", API + "state", {"task": "T1", "action": a}) for a in ("close", "drop", "reopen"))]
    assert mcp.call("task_read", {}) == ("Say the task.", False)
    monkeypatch.setattr(mcp, "http", lambda *a: {"error": "The gateway could not be reached."})
    assert mcp.call("task_read", {"task": "T1"}) == ("The gateway could not be reached.", False)


def test_a_change_names_the_gateways_own_origin_at_the_address_it_was_given(mcp, monkeypatch):
    seen = []

    class Resp(io.BytesIO):
        pass

    def urlopen(req, timeout=0):
        seen.append((req.full_url, req.get_method(), req.get_header("Origin"), json.loads(req.data)))
        return Resp(b'{"ok": true, "said": "Closed: Book the hall"}')
    monkeypatch.setenv("BLATBOT_CONSOLE_URL", "http://gateway.example:9/")
    monkeypatch.setattr(mcp.urllib.request, "urlopen", urlopen)
    assert mcp.call("task_close", {"task": "T1"}) == ("Closed: Book the hall", True)
    assert seen == [("http://gateway.example:9" + API + "state", "POST", "http://gateway.example:9",
                     {"task": "T1", "action": "close"})]
