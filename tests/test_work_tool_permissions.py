"""Work tools use fake SDK calls, invented content and isolated request state."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from inkbox_claude.gate import executor as executor_module
from inkbox_claude.gate import hosttools, outcomes, permhook, settings, workactions
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.store import Request, sha256

READ = "mcp__example__get_outline"
WRITE = "mcp__example__submit_outline"
ARGS = {"repo": "example-project", "brief": "Improve the example outline."}


def request(status=None, **over):
    values = dict(id=901, chat_id="example-chat", sender="example-person", sender_name="Example",
                  mode="imessage", subject="", original_message="Review the example outline.",
                  summary="Review the example outline.", scopes=["web"], prompt="Example task.",
                  state="running", revision=0, status=status or {}, raw_output=None,
                  created_at=0, updated_at=0)
    values.update(over)
    return Request(prompt_sha256=sha256(values["prompt"]), **values)


def decide(req, name, args=None, allowed=None, manager=None, **over):
    opts = dict(from_owner=True, protected=[], manager=manager, confirm_sends=False,
                owner_handle=lambda *a: False)
    opts.update(over)
    return permhook.decide(req, name, args or {}, allowed if allowed is not None else {name}, **opts)


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    settings.bind(None)
    settings.invalidate()
    monkeypatch.setenv("GATE_NATIVE_DEFER", "0")
    monkeypatch.setenv("GATE_AUTO_MODE", "0")
    yield
    settings.bind(None)
    settings.invalidate()


@pytest.mark.parametrize("owner,schedule,feed", [(True, None, False), (False, None, False),
                                                   (True, 7, False), (True, None, True)])
def test_agent_is_held_before_owner_schedule_or_feed_exceptions(monkeypatch, owner, schedule, feed):
    hold = Mock(return_value="Held for the owner's exact yes.")
    monkeypatch.setattr(workactions, "hold_agent", hold)
    req = request({"feed_source": "example"} if feed else {}, schedule_id=schedule)
    result = decide(req, workactions.START_AGENT, ARGS, from_owner=owner)
    assert result == ("deny", "Held for the owner's exact yes.", "agent")
    hold.assert_called_once_with(None, req, ARGS)


def test_out_of_scope_agent_never_creates_confirmation(monkeypatch):
    hold = Mock()
    monkeypatch.setattr(workactions, "hold_agent", hold)
    assert decide(request(), workactions.START_AGENT, ARGS, allowed=set())[0] == "deny"
    hold.assert_not_called()


def test_prepared_agent_uses_exact_prepared_hold(monkeypatch):
    hold = Mock(return_value=True)
    manager = SimpleNamespace(store=SimpleNamespace(get_request=lambda rid: None,
                                                    hold_prepared_call=hold))
    ordinary = Mock()
    monkeypatch.setattr(workactions, "hold_agent", ordinary)
    result = decide(request({"prepare": {}}), workactions.START_AGENT, ARGS, manager=manager)
    assert result[0] == "deny" and result[2] == "prepare"
    hold.assert_called_once()
    assert hold.call_args.args == (901, workactions.START_AGENT, ARGS)
    ordinary.assert_not_called()


def test_internal_work_requires_prepared_nonpreview_offer(monkeypatch):
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [workactions.START_WORK]
                        if req.status.get("prepare") == {"source": "example"} else [])
    assert decide(request(), workactions.START_WORK)[0] == "deny"
    assert decide(request({"prepare": {"preview": True}}), workactions.START_WORK)[0] == "deny"
    assert decide(request({"prepare": {"source": "example"}}), workactions.START_WORK)[0] == "allow"


@pytest.mark.parametrize("state", ["pending", "running", "done"])
def test_queued_work_blocks_more_writes_from_stale_request(monkeypatch, state):
    req = request({"prepare": {}})
    fresh = request({"prepare": {"work": {"state": state}}})
    hold = Mock(return_value=True)
    manager = SimpleNamespace(store=SimpleNamespace(get_request=lambda rid: fresh,
                                                    hold_prepared_call=hold))
    monkeypatch.setattr(outcomes, "resolve", lambda *a: {"owner": True, "mode": "imessage"})
    for name in (WRITE, workactions.START_WORK, workactions.START_AGENT, outcomes.SEND_TOOL):
        assert decide(req, name, manager=manager)[0] == "deny"
    assert decide(req, READ, manager=manager)[0] == "allow"
    assert decide(req, outcomes.QUIET_TOOL, manager=manager)[0] == "allow"
    hold.assert_not_called()
    fresh.status["prepare"]["work"]["continued"] = True
    assert decide(req, WRITE, manager=manager)[0] == "deny"
    hold.assert_called_once()
    assert hold.call_args.args == (req.id, WRITE, {})


def test_completed_output_paths_allow_only_delivered_files(tmp_path):
    delivered = tmp_path / "report.txt"
    delivered.write_text("Invented example report.")
    private = tmp_path / "private.txt"
    private.write_text("Unrelated example file.")
    req = request({"prepare": {"work": {"state": "done", "continued": True,
                                           "files": [str(delivered)]}}})
    paths = workactions.read_dirs(req)
    assert decide(req, "Read", {"file_path": str(delivered)}, allowed=set(), read_dirs=paths)[0] == "allow"
    assert decide(req, "Read", {"file_path": str(private)}, allowed=set(), read_dirs=paths)[0] == "deny"
    link = tmp_path / "link.txt"
    link.symlink_to(private)
    assert decide(req, "Read", {"file_path": str(link)}, allowed=set(), read_dirs=paths)[0] == "deny"


def registered_tools(monkeypatch, req, roots=None):
    import claude_agent_sdk

    def fake_tool(name, description, schema):
        def decorate(fn):
            return SimpleNamespace(name=name, handler=fn)
        return decorate

    monkeypatch.setattr(claude_agent_sdk, "tool", fake_tool)
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server", lambda **kw: kw)
    server = hosttools.sdk_server(request=req, read_dirs=roots)
    return {tool.name: tool.handler for tool in server["tools"]}


def test_host_registration_tracks_only_offered_work_tools(monkeypatch):
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [])
    tools = registered_tools(monkeypatch, request())
    assert "start_agent" not in tools and "start_work" not in tools
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [workactions.START_WORK, workactions.START_AGENT])
    roots = []
    tools = registered_tools(monkeypatch, request(), roots)
    start = AsyncMock(return_value="Queued example work.")
    monkeypatch.setattr(workactions, "start_work", start)
    roots.append("/tmp/example-output")
    asyncio.run(tools["start_work"]({"task": "Write the example report."}))
    assert start.call_args.kwargs["read_dirs"] == roots
    # Even a direct SDK invocation, without a hook or after a native resume, refuses.
    result = asyncio.run(tools["start_agent"](ARGS))
    assert "content" in result
    assert "Nothing started" in result["content"][0]["text"]


class ScriptedQuery:
    def __init__(self, calls, callback=None):
        self.calls, self.callback, self.decisions = calls, callback, []

    async def __call__(self, prompt, options):
        self.options = options
        if self.callback:
            await self.callback(options)
        for index, (name, args) in enumerate(self.calls):
            hook = options.hooks["PreToolUse"][0].hooks[0]
            output = await hook({"tool_name": name, "tool_input": args}, f"example-{index}", None)
            self.decisions.append(output["hookSpecificOutput"]["permissionDecision"])
        yield AssistantMessage(content=[TextBlock(text="Example work is held.")], model="example-model")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1,
                            is_error=False, num_turns=1, session_id="example-session")


def run_script(monkeypatch, tmp_path, req, script, offered):
    monkeypatch.setattr(workactions, "offered_tools", lambda req: offered)
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [])
    monkeypatch.setattr(executor_module, "query", script)
    return asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(req, from_owner=True))


def test_agent_offer_forces_native_hook_with_global_native_setting_off(monkeypatch, tmp_path):
    hold = Mock(return_value="Held for confirmation.")
    monkeypatch.setattr(workactions, "hold_agent", hold)
    script = ScriptedQuery([(workactions.START_AGENT, ARGS)])
    run_script(monkeypatch, tmp_path, request(), script, [workactions.START_AGENT])
    assert workactions.START_AGENT in script.options.allowed_tools
    assert script.decisions == ["deny"]
    assert hold.call_count == 1


def test_native_replay_cannot_allow_agent_launch(monkeypatch, tmp_path):
    status = {"deferred_decision": {"id": "example-0", "allow": True},
              "deferred": {"id": "example-0", "name": workactions.START_AGENT, "input": deepcopy(ARGS)}}
    hold = Mock(return_value="Held for exact confirmation.")
    monkeypatch.setattr(workactions, "hold_agent", hold)
    script = ScriptedQuery([(workactions.START_AGENT, ARGS)])
    run_script(monkeypatch, tmp_path, request(status), script, [workactions.START_AGENT])
    assert script.decisions == ["deny"] and hold.call_count == 1


def test_agent_hook_failure_and_sdk_fallback_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(workactions, "hold_agent", Mock(side_effect=RuntimeError("Example store unavailable")))
    results = []

    async def callback(options):
        results.append(await options.can_use_tool(workactions.START_AGENT, ARGS, None))

    script = ScriptedQuery([(workactions.START_AGENT, ARGS)], callback)
    run_script(monkeypatch, tmp_path, request(), script, [workactions.START_AGENT])
    assert script.decisions == ["deny"]
    assert results[0].behavior == "deny"


def test_nonnative_agent_fallback_also_uses_persisted_hold(monkeypatch, tmp_path):
    hold = Mock(return_value="Held for exact confirmation.")
    monkeypatch.setattr(workactions, "hold_agent", hold)
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [])
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [workactions.START_AGENT])
    results = []

    async def callback(options):
        assert not options.hooks
        results.append(await options.can_use_tool(workactions.START_AGENT, ARGS, None))

    script = ScriptedQuery([], callback)
    monkeypatch.setattr(executor_module, "query", script)
    asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(request()))
    assert results[0].behavior == "deny"
    assert hold.call_count == 1


def test_hook_roots_are_shared_with_registered_host_tools(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(hosttools, "sdk_server", lambda **kw: captured.update(kw))
    result_dir = tmp_path / "session-example" / "tool-results"

    async def callback(options):
        hook = options.hooks["PreToolUse"][0].hooks[0]
        result = await hook({"tool_name": "Read", "tool_input": {"file_path": str(result_dir / "output.txt")},
                             "session_id": "session-example",
                             "transcript_path": str(tmp_path / "session-example.jsonl")}, "example-read", None)
        assert result["hookSpecificOutput"]["permissionDecision"] == "allow"

    script = ScriptedQuery([], callback)
    run_script(monkeypatch, tmp_path, request({"prepare": {"source": "example"}}), script,
               [workactions.START_WORK])
    assert captured["read_dirs"] == [str(result_dir)]


def configured_downloads(monkeypatch, config):
    from inkbox_claude.gate import jevagent
    monkeypatch.delenv("BRIGHTSPACE_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("BRIGHTSPACE_DOWNLOAD_DIR", raising=False)
    monkeypatch.setattr(executor_module, "_USER_MCP_SERVERS", {"brightspace": config})
    monkeypatch.setattr(jevagent, "mcp_config_from_claude_json", lambda: {})


def example_server(tmp_path):
    repo = tmp_path / "example-brightspace"
    source = repo / "src" / "brightspace_mcp" / "config.py"
    source.parent.mkdir(parents=True)
    source.write_text("# Invented source marker; never executed.\n")
    return repo, {"command": str(repo / ".venv" / "bin" / "python"),
                  "args": ["-m", "brightspace_mcp.server"]}


def test_download_root_uses_server_repository_default(monkeypatch, tmp_path):
    repo, config = example_server(tmp_path)
    configured_downloads(monkeypatch, config)
    assert workactions.download_roots() == [str(repo / "runtime" / "downloads")]


def test_download_root_matches_dotenv_and_environment_precedence(monkeypatch, tmp_path):
    repo, config = example_server(tmp_path)
    (repo / ".env").write_text("export BRIGHTSPACE_DOWNLOAD_DIR='example-downloads'\nIGNORED=example\n")
    configured_downloads(monkeypatch, config)
    assert workactions.download_roots() == [str(repo / "example-downloads")]
    monkeypatch.setenv("BRIGHTSPACE_DOWNLOAD_DIR", "process-downloads")
    assert workactions.download_roots() == [str(repo / "process-downloads")]
    config["env"] = {"BRIGHTSPACE_DOWNLOAD_DIR": "mcp-downloads"}
    assert workactions.download_roots() == [str(repo / "mcp-downloads")]


def test_download_root_resolves_relative_runtime_and_uv_directory(monkeypatch, tmp_path):
    repo, _ = example_server(tmp_path)
    configured_downloads(monkeypatch, {"command": "uv", "args": ["--directory", str(repo), "run", "example"],
                                      "env": {"BRIGHTSPACE_RUNTIME_DIR": "example-runtime"}})
    assert workactions.download_roots() == [str(repo / "example-runtime" / "downloads")]


@pytest.mark.parametrize("config", [
    {"command": "example-python", "args": ["-m", "brightspace_mcp.server"]},
    {"url": "https://example.invalid/mcp", "env": {"BRIGHTSPACE_DOWNLOAD_DIR": "/tmp/example"}},
    {"command": "example-python", "env": {"BRIGHTSPACE_DOWNLOAD_DIR": "relative-without-source"}},
    {"command": "example-python", "env": {"BRIGHTSPACE_DOWNLOAD_DIR": ""}},
    {"command": "example-python", "args": "invalid"},
])
def test_unknown_or_invalid_download_configuration_grants_no_paths(monkeypatch, config):
    configured_downloads(monkeypatch, config)
    assert workactions.download_roots() == []


def test_absolute_configured_download_directory_needs_no_source_repo(monkeypatch, tmp_path):
    target = tmp_path / "example-downloads"
    configured_downloads(monkeypatch, {"command": "example-python",
                                      "env": {"BRIGHTSPACE_DOWNLOAD_DIR": str(target)}})
    assert workactions.download_roots() == [str(target)]


@pytest.mark.parametrize("raises", [False, True])
def test_executor_recovers_durable_agent_hold_even_from_stale_request(monkeypatch, tmp_path, raises):
    stale = request()
    confirm = {"tool": workactions.START_AGENT, "args": deepcopy(ARGS), "kind": "agent", "about": []}
    fresh = request({"confirm": confirm})
    store = SimpleNamespace(get_request=lambda rid: fresh, get_session=lambda *a: None,
                            running_requests_for_thread=lambda *a: [], set_session=lambda *a: None,
                            set_state=lambda *a, **kw: None, thread_route=lambda *a: {})
    manager = SimpleNamespace(store=store)
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [])
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [])

    async def failed_query(**kwargs):
        raise RuntimeError("Invented SDK failure after hold.")
        yield

    monkeypatch.setattr(executor_module, "query", failed_query if raises else ScriptedQuery([]))
    result = asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path), manager=manager).run(stale, from_owner=True))
    assert stale.status == {}
    assert result["confirm"] == confirm
    assert result["held"] is True and result["ok"] is False and result["outcome"] == "held"
