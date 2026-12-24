"""A step held for the owner after an in-run grant reaches him as its card, and nothing resumes the
session until he answers. The grant used to make the run look like it needed a restart to load a new
server, so the session was resumed at once: the held call's card was dropped, and the resumed run met
the still-pending call as a second hold ("another step is already waiting") with nothing for him to
answer. All services and message delivery are local stand-ins."""
import asyncio

import pytest
from claude_agent_sdk import AssistantMessage, DeferredToolUse, ResultMessage, TextBlock, UserMessage
from claude_agent_sdk import ToolResultBlock, ToolUseBlock

from inkbox_claude.gate import executor, hosttools, permhook, yescheck
from test_convrecord import owner_session
from test_run_lifecycle import request
from test_sent_context import make_manager

GRANTED = "lakeside_drive_write"
REFUSED_FIRST = "mcp__lakeside-drive__create_doc"
HELD_TOOL = "mcp__lakeside-drive__modify_doc_text"
HELD_ARGS = {"document_id": "doc-1", "text": "Quarterly totals"}


def _granted_run(**hold):
    """A first run's status: access granted in the run after a scope refusal, then a hold."""
    return {"ok": False, "session_id": "sess-1", "access_granted": [GRANTED], "reload_scopes": [],
            "denied": [{"tool": REFUSED_FIRST, "reason": "scope"}],
            "tool_calls": ["mcp__host__request_access"], "raw": "Working on it.", **hold}


_DESTRUCTIVE = {"deferred": {"id": "held-1", "name": HELD_TOOL, "input": HELD_ARGS, "kind": "destructive",
                             "session_id": "sess-1"},
                "confirm": {"tool": HELD_TOOL, "args": HELD_ARGS, "about": ["Edit the doc"], "kind": "destructive"},
                "held": True, "outcome": "deferred"}
_ASK = {"deferred": {"id": "held-2", "name": "mcp__host__ask_owner", "input": {"question": "Which doc?"},
                     "kind": "ask", "session_id": "sess-1"},
        "ask": {"question": "Which doc?", "kind": "input", "options": []}, "held": True, "outcome": "deferred"}
_ACCESS = {"deferred": {"id": "held-3", "name": "mcp__host__request_access", "input": {"access": ["web"]},
                        "kind": "access", "session_id": "sess-1"},
           "access_request": {"scopes": ["web"], "why": "Look it up."}, "held": True}
_SEND_SHOWN = {"confirm": {"tool": "mcp__mail__send", "args": {"to": "someone@example.com"},
                           "about": ["someone@example.com"], "kind": "send"}, "held": True}
_HELD_MESSAGE = {"held_sends": [{"to": "a colleague", "text": "Draft"}], "outcome": "held"}


@pytest.mark.parametrize("hold", [_DESTRUCTIVE, _ASK, _ACCESS, _SEND_SHOWN, _HELD_MESSAGE],
                         ids=["destructive", "ask", "access", "send-shown", "held-message"])
@pytest.mark.parametrize("reload", [[], [GRANTED]], ids=["granted-loaded", "granted-needs-reload"])
def test_a_hold_after_an_in_run_grant_is_returned_not_resumed(tmp_path, hold, reload):
    m, _ = make_manager(tmp_path)
    req = request(m)
    first = {**_granted_run(**hold), "reload_scopes": reload}
    calls = []

    async def run(r, **kw):
        calls.append(kw)
        return first if len(calls) == 1 else {"ok": True, "tool_calls": ["x"], "session_id": "sess-2"}
    m.executor.run = run
    out = asyncio.run(m._run_executor(req, "context"))
    assert len(calls) == 1, "the session was resumed while a step waited on the owner"
    assert out is first


def test_a_grant_with_nothing_held_still_resumes_the_same_session(tmp_path):
    m, _ = make_manager(tmp_path)
    req = request(m)
    calls = []

    async def run(r, **kw):
        calls.append(kw)
        return _granted_run() if len(calls) == 1 else {"ok": True, "tool_calls": [HELD_TOOL]}
    m.executor.run = run
    out = asyncio.run(m._run_executor(req, "context"))
    assert len(calls) == 2 and out["ok"]
    assert calls[1]["resume_session"] == "sess-1"
    assert calls[1]["continuation"].startswith("Access granted")


def test_late_result_with_a_hold_asks_instead_of_resuming(tmp_path):
    m, _ = make_manager(tmp_path)
    req = request(m)
    calls, asked = [], []

    async def run(r, **kw):
        calls.append(kw)
        return {"ok": True}

    async def ask_confirmation(r, status):
        asked.append(status)
    m.executor.run = run
    m.ask_confirmation = ask_confirmation
    asyncio.run(m.deliver_late_result(req, {**_granted_run(**_DESTRUCTIVE), "reload_scopes": [GRANTED]}))
    assert not calls
    assert len(asked) == 1 and asked[0]["confirm"]["tool"] == HELD_TOOL


class _Script:
    """The CLI as the gate sees it: each call goes through the PreToolUse hook. The first process is
    refused a tool, is granted its scope in the run, then has a call held and ends with it pending.
    A resume re-fires the hook for the pending call, as the CLI does."""

    def __init__(self, manager):
        self.m = manager
        self.req = None             # the run's own request object, as the host tools are given it
        self.options = []
        self.decisions = []

    async def _hook(self, options, name, args, tool_id):
        hook = options.hooks["PreToolUse"][0].hooks[0]
        out = await hook({"tool_name": name, "tool_input": args}, tool_id, None)
        decision = out["hookSpecificOutput"]["permissionDecision"]
        self.decisions.append((name, decision))
        return decision

    async def __call__(self, *, prompt, options):
        self.options.append(options)
        if len(self.options) > 1:
            decision = await self._hook(options, HELD_TOOL, HELD_ARGS, "held-1")
            if decision == "allow":
                yield UserMessage(content=[ToolResultBlock(tool_use_id="held-1", content="edited")])
            yield AssistantMessage(content=[TextBlock(text="Edited the doc.\nSTATUS: OK")], model="test")
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id="sess-2")
            return
        yield AssistantMessage(content=[ToolUseBlock(id="t-1", name=REFUSED_FIRST, input={})], model="test")
        assert await self._hook(options, REFUSED_FIRST, {}, "t-1") == "deny"
        ask = {"access": [GRANTED], "why": "Edit the document the owner named."}
        yield AssistantMessage(content=[ToolUseBlock(id="t-2", name="mcp__host__request_access", input=ask)],
                               model="test")
        assert await self._hook(options, "mcp__host__request_access", ask, "t-2") == "allow"
        reply = hosttools.request_access(ask, self.m, self.req)
        assert reply.startswith("Access granted")
        yield UserMessage(content=[ToolResultBlock(tool_use_id="t-2", content=reply)])
        yield AssistantMessage(content=[ToolUseBlock(id="held-1", name=HELD_TOOL, input=HELD_ARGS)], model="test")
        assert await self._hook(options, HELD_TOOL, HELD_ARGS, "held-1") == "defer"
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="sess-1", stop_reason="tool_deferred",
                            deferred_tool_use=DeferredToolUse("held-1", HELD_TOOL, HELD_ARGS))


def test_held_call_after_grant_gets_its_card_and_his_yes_resumes_it(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    owner_session(m)
    req = request(m, "approved")
    m.executor = executor.Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    real_decide = permhook.decide

    def decide(r, name, args, *a, **kw):
        if name == HELD_TOOL:
            return "defer", "Held for the owner's yes.", "destructive"
        return real_decide(r, name, args, *a, **kw)
    monkeypatch.setattr(permhook, "decide", decide)
    script = _Script(m)
    monkeypatch.setattr(executor, "query", script)
    real_host = hosttools.sdk_server

    def host_server(*a, **kw):
        script.req = kw.get("request")
        return real_host(*a, **kw)
    monkeypatch.setattr(hosttools, "sdk_server", host_server)
    asked = []

    async def ask_confirmation(r, status):
        asked.append(status)
        m.store.set_state(r.id, "pending", status=status)
        yescheck._notes(m)[r.id] = True       # his card went out, as the real one notes (gate/yescheck.py)
    m.ask_confirmation = ask_confirmation

    asyncio.run(m.execute(req))
    assert len(script.options) == 1, "the session was resumed while the call waited on the owner"
    assert len(asked) == 1
    held = asked[0]
    assert held["deferred"]["id"] == "held-1" and held["confirm"]["tool"] == HELD_TOOL
    assert held["access_granted"] == [GRANTED]
    assert GRANTED in m.store.get_request(req.id).scopes

    # His yes: the existing decision path resumes the saved session and the held call goes through.
    status = dict(m.store.get_request(req.id).status or {})
    status["deferred_decision"] = {"id": "held-1", "allow": True}
    m.store.set_state(req.id, "approved", status=status)
    asyncio.run(m.execute(m.store.get_request(req.id), continuation="continue", resume_session="sess-1"))
    assert len(script.options) == 2
    assert script.options[1].resume == "sess-1"
    assert (HELD_TOOL, "allow") in script.decisions[-1:]
    assert HELD_TOOL in (script.options[1].allowed_tools or [])
