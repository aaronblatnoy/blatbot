"""Run lifecycle regressions. All services and message delivery are local stand-ins."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import convrecord, executor, hosttools, permhook
from inkbox_claude.gate.scopes import tools_for
from test_convrecord import owner_session, TG
from test_sent_context import make_manager, OWNER_TG


def request(m, state="running", name="Inventory report"):
    return m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner",
        mode="telegram", subject="", original_message=name, summary=name, scopes=["web"],
        prompt=name, state=state, task_id=m.store.create_task(name)["id"])


def test_owner_access_stays_in_run_without_native_defer(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    owner_session(m)
    req = request(m)
    monkeypatch.setenv("GATE_NATIVE_DEFER", "0")
    args = {"access": ["claude_sessions_read"], "why": "Inspect the requested session."}
    verdict = permhook.decide(req, "mcp__host__request_access", args,
        set(tools_for(req.scopes)) | {"mcp__host__request_access"}, from_owner=True,
        protected=[], manager=m, confirm_sends=False, owner_handle=lambda *a: False)
    assert verdict[0] == "allow"
    assert hosttools.request_access(args, m, req).startswith("Access granted")
    assert "claude_sessions_read" in req.scopes
    assert not req.status.get("access_request") and sent == []


@pytest.mark.parametrize("sid", ["saved-session", None])
def test_grant_reload_never_starts_fresh(tmp_path, sid):
    m, _ = make_manager(tmp_path)
    req = request(m)
    calls = []
    async def run(r, **kw):
        calls.append(kw)
        return {"ok": True}
    m.executor.run = run
    status = {"ok": False, "raw": "Need claude_sessions_read", "session_id": sid}
    result = asyncio.run(m._grant_what_it_asked_for(req, status, "context", None))
    if sid:
        assert calls[0]["resume_session"] == sid
        assert "Do not repeat finished steps" in calls[0]["continuation"]
    else:
        assert not calls and not result["ok"]


def test_live_timeout_progress_and_final_delivery(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    owner_session(m)
    req = request(m, "approved")
    monkeypatch.setenv("GATE_SLOW_ACK_AFTER_S", "0.005")
    monkeypatch.setattr(type(m), "PROGRESS_AFTER_S", .015)
    monkeypatch.setattr(type(m), "PROGRESS_EVERY_S", .025)
    async def scenario():
        finished = asyncio.Event()
        async def run(r, **kw):
            m.executor.late_runs = {r.id}
            async def later():
                await finished.wait()
                await m.deliver_late_result(r, {"ok": True, "summary": "The inventory has 12 entries.",
                    "engine": "claude:test", "tool_calls": ["inventory_read"], "finished_at": time.time()})
                m.executor.late_runs.discard(r.id)
            asyncio.create_task(later())
            return {"ok": False, "running": True, "timed_out": True, "tool_calls": ["inventory_read"]}
        m.executor.run = run
        await m.execute(req)
        assert m.store.get_request(req.id).state == "running"
        for _ in range(500):            # until the second progress line, however busy the machine
            lines = [x[1] for x in sent]
            if len([x for x in lines if x.startswith("Still on")]) >= 2:
                break
            await asyncio.sleep(.01)
        assert len([x for x in lines if x.startswith("Still on")]) >= 2
        finished.set()
        for _ in range(500):
            if m.store.get_request(req.id).state == "done":
                break
            await asyncio.sleep(.01)
        await asyncio.sleep(.03)         # longer than a progress line's wait: none may follow the result
        assert m.store.get_request(req.id).state == "done"
        count = len(sent)
        await asyncio.sleep(.05)
        assert len(sent) == count
        assert any("12 entries" in x[1] for x in sent)
    asyncio.run(scenario())
    assert m.store._db.execute("SELECT count(*) FROM outbox").fetchone()[0] >= 4


@pytest.mark.parametrize("fail", [False, True])
def test_executor_timeout_has_no_terminal_timestamp(tmp_path, monkeypatch, fail):
    m, _ = make_manager(tmp_path)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    e.timeout_s = .005
    statuses = []
    async def deliver(r, status):
        statuses.append(status)
    m.deliver_late_result = deliver
    async def query(**kw):
        await asyncio.sleep(.04)
        if fail:
            raise RuntimeError("worker stopped")
        yield executor.AssistantMessage(content=[executor.TextBlock(text="Inventory checked.")], model="test")
    monkeypatch.setattr(executor, "query", query)
    async def scenario():
        status = await e.run(req, from_owner=True)
        assert status.get("running") and not status.get("finished_at")
        assert req.id in e.late_runs
        await asyncio.sleep(.08)
        assert len(statuses) == 1
        assert not statuses[0].get("ok") if fail else statuses[0].get("ok")
        assert req.id not in e.late_runs
    asyncio.run(scenario())


def test_record_and_private_outbox_reject_pending_completion(tmp_path):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    req = request(m, "pending")
    rec = convrecord.build(s, "Is the inventory report done?")
    assert "Inventory report · pending" in rec.render()
    assert "completion evidence: none" in rec.render()
    assert any("Inventory report · pending" in x["text"] for x in s.owner_context())
    asyncio.run(s.send_to_sender("Inventory report is done. The weather is mild."))
    assert "Inventory report is pending; it has not run." in sent[-1][1]
    assert "The weather is mild." in sent[-1][1]
    row = m.store._db.execute("SELECT text FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
    assert "is done" not in row[0]
    m.store.set_state(req.id, "done", status={"finished_at": time.time()})
    assert convrecord.truthful_reply("Inventory report is done.", convrecord.request_states(s)) == "Inventory report is done."


def test_completion_check_is_narrow(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    request(m, "pending")
    for text in ("Inventory report is not done.", "Is Inventory report done?", "Another report is done."):
        assert convrecord.truthful_reply(text, convrecord.request_states(s)) == text


@pytest.mark.parametrize("chosen", [[], None])
def test_first_pass_adds_named_scope_within_workstream(tmp_path, monkeypatch, chosen):
    from inkbox_claude.gate import ownernamed, workscope
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    monkeypatch.setattr(ownernamed, "named_scopes", lambda text: ["lakeside_drive_write", "marlow_drive_write"])
    monkeypatch.setattr(workscope, "active", lambda: True)
    async def choice(text):
        return workscope.Choice()
    s._workstream_choice = choice
    monkeypatch.setattr(workscope, "plan_for", lambda *a: SimpleNamespace(keeps=lambda sc: sc == "lakeside_drive_write"))
    out = RouterOutput(request=RouterRequest(prompt="Create the requested file", summary="File", scopes=["web"]))
    result = {"scopes": chosen, "asks_change": 1}
    asyncio.run(s._owner_scopes(out, [], SimpleNamespace(judge_scopes_tree=True), result, "Create the requested file"))
    assert out.request.scopes == ["lakeside_drive_write"]


def test_private_guard_leaves_group_reply_alone(tmp_path):
    m, sent = make_manager(tmp_path)
    request(m, "pending")
    group = "tg:-555000"
    meta = {"conversation_kind": "group", "telegram_chat_id": "-555000"}
    m.store.set_thread(group, "idle", mode="telegram", meta=meta)
    asyncio.run(m.send(group, "Inventory report is done.", "telegram", meta))
    assert sent[-1][1] == "Inventory report is done."


def test_legacy_permission_callback_sees_grant_immediately(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    owner_session(m)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    monkeypatch.setenv("GATE_NATIVE_DEFER", "0")
    results = []
    async def query(*, options, **kw):
        assert hosttools.request_access({"access": ["claude_sessions_read"], "why": "Inspect requested session."}, m, req).startswith("Access granted")
        results.append(await options.can_use_tool("mcp__host__claude_sessions", {}, None))
        yield executor.AssistantMessage(content=[executor.TextBlock(text="Inspected the session.")], model="test")
    monkeypatch.setattr(executor, "query", query)
    asyncio.run(e.run(req, from_owner=True))
    assert results[0].behavior == "allow"


def test_missing_resume_transcript_never_falls_back_to_fresh(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    calls = []
    async def query(*, options, **kw):
        calls.append(options)
        raise RuntimeError("session not found")
        yield
    monkeypatch.setattr(executor, "query", query)
    result = asyncio.run(e.run(req, from_owner=True, resume_session="missing-session", continuation="Access granted. Continue."))
    assert len(calls) == 1 and result.get("resume_failed")


def test_scope_refusal_without_transcript_never_restarts(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    monkeypatch.setenv("GATE_NATIVE_DEFER", "0")
    calls = []
    async def query(*, options, **kw):
        calls.append(options)
        result = await options.can_use_tool("mcp__host__claude_sessions", {}, None)
        assert result.behavior == "deny"
        yield executor.AssistantMessage(content=[executor.TextBlock(text="")], model="test")
    monkeypatch.setattr(executor, "query", query)
    result = asyncio.run(e.run(req, from_owner=True))
    assert len(calls) == 1 and not result["ok"]


def test_error_result_for_missing_transcript_never_restarts(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    calls = []
    async def query(*, options, **kw):
        calls.append(options)
        yield executor.ResultMessage(subtype="error", duration_ms=1, duration_api_ms=1,
            is_error=True, num_turns=1, session_id="missing-session", result="session not found")
    monkeypatch.setattr(executor, "query", query)
    result = asyncio.run(e.run(req, from_owner=True, resume_session="missing-session", continuation="Access granted. Continue."))
    assert len(calls) == 1 and result.get("resume_failed")


def test_new_server_grant_resumes_even_without_denied_call(tmp_path):
    m, _ = make_manager(tmp_path)
    req = request(m)
    calls = []
    async def run(r, **kw):
        calls.append(kw)
        if len(calls) == 1:
            return {"ok": False, "reload_scopes": ["lakeside_drive_write"], "session_id": "same-session"}
        return {"ok": True, "tool_calls": ["write_file"]}
    m.executor.run = run
    asyncio.run(m._run_executor(req, "context"))
    assert len(calls) == 2 and calls[1]["resume_session"] == "same-session"


def test_background_delivery_does_not_erase_continuation_marker(tmp_path):
    m, _ = make_manager(tmp_path)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    async def delivery(r, status):
        assert r.id not in e.late_runs
        e.late_runs.add(r.id)  # a continuation exceeded its wait budget too
    m.deliver_late_result = delivery
    async def scenario():
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        await e._continue_after_timeout(req, future, lambda _: {"ok": True}, lambda _: {})
        assert req.id in e.late_runs
        e.late_runs.discard(req.id)
    asyncio.run(scenario())


def test_executor_marks_new_server_for_session_reload(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    owner_session(m)
    req = request(m)
    e = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    async def query(**kw):
        reply = hosttools.request_access({"access": ["lakeside_drive_write"], "why": "Create the requested document."}, m, req)
        assert reply.startswith("Access granted")
        yield executor.AssistantMessage(content=[executor.TextBlock(text="Ready to continue.")], model="test")
    monkeypatch.setattr(executor, "query", query)
    result = asyncio.run(e.run(req, from_owner=True))
    assert "lakeside_drive_write" in result.get("reload_scopes", [])


def test_corrected_reply_also_corrects_fallback(tmp_path):
    import json
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    request(m, "pending")
    text = "Inventory report is done."
    meta = {**s.reply_meta, "_fallback": {"target": "example", "mode": "imessage", "text": text}}
    asyncio.run(m.send(TG, text, "telegram", meta))
    row = m.store._db.execute("SELECT text, meta_json FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
    assert "has not run" in row[0]
    assert json.loads(row[1])["_fallback"]["text"] == row[0]


def test_deferred_access_with_lost_session_does_not_restart(tmp_path):
    m, _ = make_manager(tmp_path)
    req = request(m)
    m.store.set_state(req.id, "running", status={"deferred": {"kind": "access"},
                                                 "deferred_decision": {"allow": True}})
    calls = []
    async def run(*a, **kw):
        calls.append(kw)
        return {"ok": True}
    m.executor.run = run
    result = asyncio.run(m._fallback_deferred(m.store.get_request(req.id), "context"))
    assert not calls and result.get("resume_failed")
