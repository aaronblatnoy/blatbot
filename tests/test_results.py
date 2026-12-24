"""What finished work produced (gate/results.py) and the console read over it
(`GET /console/api/results`). Every request, person, repo and message here is invented."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import codework, results, workactions
from inkbox_claude.gate.store import Store
from tests.test_askcard import cards  # noqa: F401
from tests.test_email_card_whole import DRAFT, _owner_card
from tests.test_prepare import make_request, manager, park  # noqa: F401
from tests.test_referent import owner, owner_session  # noqa: F401

PR = "https://github.com/example-org/example-app/pull/12"


def _store(tmp_path):
    return Store(str(tmp_path / "results.db"))


def _request(store, *, mode="telegram", summary="Look into the invented thing", state="running", schedule_id=None):
    task = store.create_task(summary)
    return store.create_request(chat_id=f"{mode}:chat-1", sender="sender-1", sender_name="Example Person", mode=mode,
                                subject=summary, original_message=summary, summary=summary, scopes=[],
                                prompt=summary, state=state, task_id=task["id"], schedule_id=schedule_id)


def _finish(store, state, status, **kw):
    req = _request(store, **kw)
    store.set_state(req.id, state, status=status)
    return store.get_request(req.id)


RUN = {"started_at": 1.0, "finished_at": 2.0, "engine": "claude:model", "steps": []}

# (expected kind, state, stored status, request fields)
CASES = [
    ("merged", "done", {"ok": True, "summary": f"Merged {PR}", "raw": "", "tool_calls": [codework.MERGE_TOOL]}, {}),
    ("merged", "failed", {"ok": False, "error": f"Merged {PR}, but the deploy failed: x", "tool_calls": [codework.MERGE_TOOL]}, {}),
    ("failed", "failed", {"ok": False, "error": "the run stopped", "tool_calls": []}, {}),
    ("draft", "drafted", {"drafted": {"draft_id": "d-1"}, "confirm": {"tool": "mcp__example-google__send_gmail_message"}}, {}),
    ("draft", "done", {**RUN, "ok": True, "tool_calls": ["mcp__example-google__draft_gmail_message"],
                       "tool_results": [{"tool": "mcp__example-google__draft_gmail_message", "ok": True}]}, {}),
    ("coursework", "done", {"ok": True, "summary": "Submitted", "tool_calls": ["mcp__host__submit_quiz"]}, {}),
    ("agent", "done", {"ok": True, "summary": "Made the report.", "confirm": {"tool": workactions.START_AGENT, "kind": "agent"},
                       "prepare": {}, "files": []}, {}),
    ("code", "done", {"code": {"repo": "example-org/example-app", "state": "done"}}, {}),
    ("email", "done", {"ok": True, "summary": "sent", "tool_calls": ["mcp__example-google__send_gmail_message"]}, {}),
    ("email", "done", {**RUN, "ok": True, "tool_calls": ["mcp__host__send_message"], "tool_results": [],
                       "sends": [{"to": "Example Two", "surface": "email", "requester": False}]}, {}),
    ("message", "done", {"ok": True, "summary": "Sent to Example Two", "tool_calls": ["mcp__host__send_message"]}, {}),
    ("message", "done", {"held_message": {"label": "Example Two"}, "sent_by": "owner"}, {}),
    ("message", "done", {**RUN, "ok": True, "tool_calls": ["mcp__host__send_message"], "tool_results": [],
                         "sends": [{"to": "Example Two", "surface": "telegram", "requester": False}]}, {}),
    ("calendar", "done", {**RUN, "ok": True, "tool_calls": ["mcp__example-google__manage_event"],
                          "tool_results": [{"tool": "mcp__example-google__manage_event", "ok": True}]}, {}),
    ("calendar", "done", {**RUN, "ok": True, "confirm": {"tool": "mcp__example-google__manage_event", "kind": "write", "prepared": True},
                          "tool_calls": ["mcp__example-google__get_events"],
                          "tool_results": [{"tool": "mcp__example-google__get_events", "ok": True}], "feed_source": "calendar"}, {}),
    ("file", "done", {**RUN, "ok": True, "tool_calls": ["mcp__host__make_page"],
                      "tool_results": [{"tool": "mcp__host__make_page", "ok": True}]}, {}),
    ("record", "done", {**RUN, "ok": True, "tool_calls": ["mcp__example-crm__update_record"],
                        "tool_results": [{"tool": "mcp__example-crm__update_record", "ok": True}]}, {}),
    ("record", "done", {"admin_hold": {"what": "a role"}, "result": "Done."}, {}),
    ("other", "done", {"ok": True, "summary": "ok", "tool_calls": ["mcp__example-ci__rerun_pipeline_now"]}, {}),
    ("other", "done", {**RUN, "ok": True, "confirm": {"tool": "mcp__example-ci__get_pipeline_run", "kind": "write", "prepared": True},
                       "tool_calls": [], "tool_results": [], "outcome": "quiet", "feed_source": "code"}, {}),
    ("answer", "done", {**RUN, "ok": True, "tool_calls": ["mcp__host__send_message"], "tool_results": [],
                        "sends": [{"to": "requester", "surface": "telegram", "requester": True}], "answered_requester": True}, {}),
    ("answer", "done", {**RUN, "ok": True, "summary": "The invented answer.", "tool_calls": []}, {"mode": "imessage"}),
    ("nothing", "done", {**RUN, "ok": True, "tool_calls": ["mcp__host__nothing_to_send"], "tool_results": [],
                         "outcome": "quiet", "feed_source": "mail"}, {}),
]


@pytest.mark.parametrize("kind,state,status,fields", CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)])
def test_every_kind_from_stored_fields(tmp_path, kind, state, status, fields):
    store = _store(tmp_path)
    req = _finish(store, state, status, **fields)
    got = results.of_request(store, req)
    assert got["kind"] == kind and got["name"] == results.KIND_NAMES[kind]
    assert got["recorded"] is False          # finished before results were recorded: worked out


def test_every_kind_is_covered_and_named():
    assert {c[0] for c in CASES} == set(results.KIND_KEYS)
    assert all(results.KIND_NAMES[k] for k in results.KIND_KEYS)


def test_a_reads_only_run_is_not_a_result_of_its_tools():
    assert results.tool_kind("mcp__example-google__search_gmail_messages") == ""
    assert results.tool_kind("mcp__host__set_followup") == ""
    assert results.tool_kind("mcp__host__send_message") == ""        # the requester's answer: read from sends
    assert results.tool_kind("mcp__example-google__delete_draft") == "record"


def test_only_a_pull_request_link_is_given(tmp_path):
    store = _store(tmp_path)
    merged = _finish(store, "done", {"ok": True, "summary": f"Merged {PR}", "tool_calls": [codework.MERGE_TOOL]})
    assert results.of_request(store, merged)["link"] == PR
    page = _finish(store, "done", {**RUN, "ok": True, "summary": "Made https://pages.example.com/p/secret-token",
                                   "tool_calls": ["mcp__host__make_page"], "tool_results": [{"tool": "mcp__host__make_page", "ok": True}]})
    assert results.of_request(store, page)["link"] == ""
    sent = _finish(store, "done", {"ok": True, "summary": "Sent to someone@example.com +15550009999",
                                   "tool_calls": ["mcp__example-google__send_gmail_message"]})
    row = results.of_request(store, sent)
    assert row["link"] == "" and "example.com" not in repr(row) and "5550009999" not in repr(row)


def test_where_it_came_from_and_approval(tmp_path):
    store = _store(tmp_path)
    feed = _finish(store, "done", {**RUN, "ok": True, "feed_source": "mail", "outcome": "quiet"})
    assert results.of_request(store, feed)["source"] == {"kind": "source", "key": "mail"}
    timer = _finish(store, "done", {**RUN, "ok": True}, mode="schedule")
    assert results.of_request(store, timer)["source"] == {"kind": "timer", "key": "schedule"}
    chat = _finish(store, "done", {**RUN, "ok": True, "summary": "x"}, mode="whatsapp")
    row = results.of_request(store, chat)
    assert row["source"] == {"kind": "surface", "key": "whatsapp"} and row["approved"] is False
    # a held call performed after a yes: the ledger's "approved" event says so
    held = _finish(store, "done", {"ok": True, "summary": "sent", "tool_calls": ["mcp__example-google__send_gmail_message"]})
    store.task_event(store.task_id_for_request(held.id), "approved", "Approved by the owner", request_id=held.id)
    assert results.of_request(store, held)["approved"] is True
    # a run that paused for his yes and went on
    went_on = _finish(store, "done", {**RUN, "ok": True, "deferred_decision": {"allow": True}})
    assert results.of_request(store, went_on)["approved"] is True
    refused = _finish(store, "done", {**RUN, "ok": True, "deferred_decision": {"allow": False}})
    assert results.of_request(store, refused)["approved"] is False


def test_the_title_is_the_plain_title(tmp_path):
    from inkbox_claude.gate import wording
    store = _store(tmp_path)
    req = _finish(store, "done", {**RUN, "ok": True, "summary": "x"}, summary="Check the invented report for the club")
    assert results.of_request(store, req)["title"] == wording.plain_title(store, req) != ""


def test_unfinished_requests_have_no_result(tmp_path):
    store = _store(tmp_path)
    for state in ("pending", "approved", "running", "rejected", "expired"):
        req = _request(store, state=state)
        assert results.of_request(store, req) is None
        assert results.record(store, req.id) is None
        assert "work_result" not in (store.get_request(req.id).status or {})


def test_record_keeps_the_result_and_later_reads_take_it(tmp_path):
    store = _store(tmp_path)
    req = _finish(store, "done", {"ok": True, "summary": "Sent to Example Two", "tool_calls": ["mcp__host__send_message"]})
    kept = results.record(store, req.id, before={"confirm": {"tool": "mcp__host__send_message", "args": {}}})
    assert kept["kind"] == "message" and kept["approved"] is True
    fresh = store.get_request(req.id)
    assert fresh.state == "done" and fresh.status["summary"] == "Sent to Example Two"   # nothing else changed
    row = results.of_request(store, fresh)
    assert row["recorded"] is True and row["kind"] == "message" and row["approved"] is True


def test_the_decorator_records_after_and_never_changes_the_return(tmp_path):
    store = _store(tmp_path)
    req = _request(store)

    class Holder:
        pass
    holder = Holder()
    holder.store = store

    @results.recorded
    async def finish(self, r):
        store.set_state(r.id, "done", status={**RUN, "ok": True, "summary": "x"})
        return "kept"

    assert asyncio.run(finish(holder, req)) == "kept"
    assert store.get_request(req.id).status["work_result"]["kind"] == "answer"

    @results.recorded
    async def broken(self, r):
        raise RuntimeError("the work failed")
    with pytest.raises(RuntimeError):
        asyncio.run(broken(holder, req))


# ---- each finish path records a result of the right kind ------------------------------------

def test_a_performed_held_call_records_its_result(manager):  # noqa: F811
    req, _ = make_request(manager, kind="other")
    asyncio.run(park(manager, req, tool="mcp__example-google__manage_event", args={"event_id": "ev-1", "response": "accepted"}))
    assert manager.store.get_request(req.id).state == "pending"

    async def yes():
        assert (await manager.decide_request(req.id, "yes"))["ok"]
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(yes())
    fresh = manager.store.get_request(req.id)
    assert fresh.state == "done"
    kept = fresh.status["work_result"]
    assert kept["kind"] == "calendar" and kept["approved"] is True
    assert results.of_request(manager.store, fresh)["recorded"] is True


def test_an_agent_started_on_a_yes_records_agent(manager, monkeypatch):  # noqa: F811
    req, _ = make_request(manager, kind="agent")
    perform = AsyncMock(return_value={"ok": True, "summary": "Made the report.", "files": []})
    monkeypatch.setattr(workactions, "perform_agent", perform)

    async def run():
        await park(manager, req, workactions.START_AGENT, {
            "brief": "Research five invented companies.",
            "outline": ["Research five companies", "Write one page on each", "List the sources"]})
        assert (await manager.decide_request(req.id, "yes"))["ok"]
        await asyncio.sleep(0)
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(run())
    kept = manager.store.get_request(req.id).status["work_result"]
    assert kept["kind"] == "agent" and kept["approved"] is True


def test_a_merge_on_a_yes_records_merged_with_its_link(manager, monkeypatch):  # noqa: F811
    calls = []

    async def gh(args, timeout=60.0):
        calls.append(args)
        if args[:2] == ["pr", "merge"]:
            return 0, "merged"
        if args[:2] == ["pr", "view"]:
            return 0, '{"state": "MERGED"}'
        return 1, "unexpected"
    monkeypatch.setattr(codework, "_gh", gh)
    req = _request(manager.store, state="pending")
    manager.store.set_state(req.id, "pending", status={
        "code": {"repo": "example-org/example-app", "pr": PR, "state": "ready"},
        "confirm": {"tool": codework.MERGE_TOOL, "kind": "merge", "args": {"repo": "example-org/example-app", "pr": PR}}})
    manager.card_outcome = AsyncMock()
    manager._asked_by_owner = lambda r: True

    async def yes():
        assert (await manager.decide_request(req.id, "yes"))["ok"]
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(yes())
    fresh = manager.store.get_request(req.id)
    assert fresh.state == "done"
    kept = fresh.status["work_result"]
    assert kept == {**kept, "kind": "merged", "link": PR, "approved": True}


def test_a_draft_made_from_an_ask_records_draft(owner):  # noqa: F811
    req = _owner_card(owner, tool=DRAFT)
    asyncio.run(__import__("inkbox_claude.gate.referent", fromlist=["x"]).make_draft(owner, owner_session(owner), req))
    fresh = owner.store.get_request(req.id)
    assert fresh.state == "drafted"
    assert fresh.status["work_result"]["kind"] == "draft" and fresh.status["work_result"]["approved"] is True
    assert "drafted" in fresh.status                              # what make_draft stored is untouched


def test_a_finished_run_records_its_result(manager):  # noqa: F811
    req, _ = make_request(manager)

    async def run(*a, **kw):
        return {**RUN, "ok": True, "outcome": "quiet", "tool_calls": ["mcp__example-google__draft_gmail_message"],
                "tool_results": [{"tool": "mcp__example-google__draft_gmail_message", "ok": True}]}
    manager._run_executor = run
    asyncio.run(manager._execute(req, notify=False))
    fresh = manager.store.get_request(req.id)
    assert fresh.state == "done"
    kept = fresh.status["work_result"]
    assert kept["kind"] == "draft" and kept["approved"] is False      # allowed outright, no ask
    assert results.of_request(manager.store, fresh)["source"] == {"kind": "source", "key": "mail"}


def test_every_finish_path_carries_the_hook():
    from inkbox_claude.gate import manager as manager_module, referent
    cls = manager_module.GateSessionManager
    for name in ("perform_confirmed", "_execute", "deliver_late_result", "_decide_held_message", "decide_request"):
        assert getattr(getattr(cls, name), "__wrapped__", None) is not None, name
    assert getattr(referent.make_draft, "__wrapped__", None) is not None
    assert getattr(codework.redeploy, "__wrapped__", None) is not None


# ---- the console read -------------------------------------------------------------------------

def test_the_console_read_is_what_results_says(tmp_path, monkeypatch):
    store = _store(tmp_path)
    now = time.time()
    monkeypatch.setattr(results.time, "time", lambda: now)
    merged = _finish(store, "done", {"ok": True, "summary": f"Merged {PR}", "tool_calls": [codework.MERGE_TOOL]})
    results.record(store, merged.id, before={"confirm": {"tool": codework.MERGE_TOOL}})
    _finish(store, "done", {**RUN, "ok": True, "feed_source": "mail", "outcome": "quiet"})
    _finish(store, "done", {**RUN, "ok": True, "summary": "x"}, mode="whatsapp")
    old = _finish(store, "done", {**RUN, "ok": True, "summary": "x"})
    with store._lock:
        store._db.execute("UPDATE requests SET updated_at=? WHERE id=?", (now - 10 * 86400, old.id))
        store._db.commit()
    _request(store, state="pending")
    out = api.results(None, store)
    want = results.summary(store)
    assert [k["key"] for k in out["kinds"]] == list(results.KIND_KEYS)
    assert out["kinds"] == want["kinds"] and out["today"] == want["today"] and out["week"] == want["week"]
    assert [r["id"] for r in out["results"]] == [r["id"] for r in want["results"]]
    for got, exp in zip(out["results"], want["results"]):
        assert {k: v for k, v in got.items() if k != "source"} == {k: v for k, v in exp.items() if k != "source"}
        assert {k: v for k, v in got["source"].items() if k != "name"} == exp["source"] and got["source"]["name"]
    assert old.id not in [r["id"] for r in out["results"]]           # older than 7 days
    assert out["week"]["total"] == 3 and out["week"]["by_kind"]["merged"] == 1
    by_id = {r["id"]: r for r in out["results"]}
    assert by_id[merged.id]["link"] == PR and by_id[merged.id]["approved"] is True and by_id[merged.id]["recorded"] is True
    names = {r["source"]["name"] for r in out["results"]}
    assert "WhatsApp" in names
    for row in out["results"]:
        assert set(row) == {"id", "kind", "name", "title", "at", "source", "approved", "link", "recorded"}


def test_the_route_is_registered_and_gated(tmp_path):
    from aiohttp import web
    from inkbox_claude.console import routes
    app = web.Application()
    gateway = type("Gw", (), {})()
    gateway.sessions = type("S", (), {"store": _store(tmp_path)})()
    routes.register(app, gateway)
    paths = {r.resource.canonical for r in app.router.routes() if r.method == "GET"}
    assert "/console/api/results" in paths
