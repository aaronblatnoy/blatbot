"""Coding sessions load only the connections their task needs; a held browser profile is waited for
and its holder named (gate/profilehold.py)."""

from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

from inkbox_claude.gate import agentmux, profilehold

DEFS = {
    "github": {"type": "http", "url": "https://example.invalid/mcp"},
    "github-work": {"command": "gh-mcp", "args": ["serve"]},
    "lms": {"command": "/opt/lms/.venv/bin/python", "args": ["-m", "lms_mcp.server"],
            "env": {"LMS_PROFILE_DIR": "/tmp/p"}},
    "brightspace": {"command": "/opt/bs/.venv/bin/python", "args": ["-m", "brightspace_mcp.server"]},
    "quickbooks": {"command": "node", "args": ["qb.js"]},
    "coolify": {"command": "npx", "args": ["coolify-mcp"]},
    "advancedmd": {"command": "amd"},
    "linear": {"type": "http", "url": "https://example.invalid/linear"},
}


def test_plain_coding_task_gets_source_control_only():
    got = profilehold.connections_for("fix the lock path in the deploy script", DEFS)
    assert sorted(got) == ["github", "github-work"]


def test_named_connection_is_added_and_browser_profile_only_when_named():
    assert "coolify" in profilehold.connections_for("check the coolify deploy settings in code", DEFS)
    assert "brightspace" not in profilehold.connections_for("refactor the feed poller", DEFS)
    assert "brightspace" in profilehold.connections_for("make the brightspace sync read due dates", DEFS)


def test_patient_data_connections_never_load():
    assert "advancedmd" not in profilehold.connections_for("advancedmd gateway fix", DEFS)


def test_profile_servers_include_env_named_profiles():
    names = profilehold.profile_servers(DEFS)
    assert {"brightspace", "quickbooks", "lms"} <= names
    assert "coolify" not in names


def test_holder_is_the_tmux_session_above_the_server_process():
    procs = {
        100: {"cmd": "sh run.sh", "ppid": 1},
        101: {"cmd": "claude --session-id x", "ppid": 100},
        102: {"cmd": "/opt/bs/.venv/bin/python -m brightspace_mcp.server", "ppid": 101},
        200: {"cmd": "/opt/bs/.venv/bin/python -m brightspace_mcp.server", "ppid": 1},
    }
    panes = {100: "code-77"}
    assert profilehold.holders("brightspace", DEFS["brightspace"], procs=procs, panes=panes) == ["code-77"]
    assert profilehold.holder_text({"brightspace": ["code-77"]}).endswith("tmux session code-77")


def test_wait_free_returns_when_released(monkeypatch):
    states = [{"brightspace": ["code-77"]}, {}]
    monkeypatch.setattr(profilehold, "held_by", lambda servers, defs=None: states.pop(0))
    assert asyncio.run(profilehold.wait_free(["brightspace"], timeout=5, every=0.01, defs=DEFS)) == {}


def test_wait_free_gives_up_and_says_who(monkeypatch):
    monkeypatch.setattr(profilehold, "held_by", lambda servers, defs=None: {"brightspace": ["code-77"]})
    assert asyncio.run(profilehold.wait_free(["brightspace"], timeout=0.05, every=0.01, defs=DEFS)) == \
        {"brightspace": ["code-77"]}


def test_session_starts_with_only_its_connections(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: None)
    monkeypatch.setattr(agentmux, "_save", lambda meta: None)
    meta = {"name": "code-1", "dir": str(tmp_path / "s"), "cwd": str(tmp_path / "wt"), "mode": "pr",
            "default": "main", "session_id": "sid", "_connections": {"github": DEFS["github"]}}
    (tmp_path / "wt").mkdir()
    with pytest.raises(agentmux.AgentMuxError):
        agentmux._start_sync(meta, "do it", {"HOME": str(tmp_path)}, "")
    written = json.loads((tmp_path / "s" / "mcp.json").read_text())
    assert written == {"mcpServers": {"github": DEFS["github"]}}
    assert stat.S_IMODE(os.stat(tmp_path / "s" / "mcp.json").st_mode) == 0o600
    run = (tmp_path / "s" / "run.sh").read_text()
    assert "--strict-mcp-config" in run and "mcp.json" in run
    # --mcp-config is variadic: a flag must follow its path, or the prompt is read as another config.
    assert run.index("mcp.json") < run.index("--strict-mcp-config")
    assert "_connections" not in meta


def _shared_feed(monkeypatch):
    """The feed reads the LMS through the gateway's one shared copy (profilehold.shared_call); a fake
    pool stands in for it, so no real server is ever started here."""
    from inkbox_claude.gate import executor, feeds, jevagent

    class Session:
        calls = 0

        async def call_tool(self, name, arguments=None):
            Session.calls += 1
            return profilehold.tool_result([profilehold._types().TextContent(type="text", text='{"items": []}')],
                                           False)

    class Worker:
        schemas: dict = {}

        async def request(self, fn):
            return await fn(Session())

    class Pool:
        async def get(self, server, cfg):
            return Worker()

    monkeypatch.setattr(jevagent, "pool", lambda: Pool())
    monkeypatch.setattr(executor, "_USER_MCP_SERVERS", {"brightspace": DEFS["brightspace"]})
    monkeypatch.setattr(profilehold, "holders", lambda server, spec=None, **kw: [])
    monkeypatch.setenv("GATE_PROFILE_POLL_S", "0.02")
    profilehold._LENT.clear()
    return feeds, Session


def test_feed_read_waits_out_a_held_profile_and_retries(monkeypatch):
    feeds, session = _shared_feed(monkeypatch)
    profilehold.lend("brightspace", "code-77", seconds=0.2)
    assert asyncio.run(feeds.call("mcp__brightspace__bs_whats_due", {})) == '{"items": []}'
    assert session.calls == 1
    profilehold._LENT.clear()


def test_feed_read_gives_up_naming_the_holder(monkeypatch):
    feeds, session = _shared_feed(monkeypatch)
    monkeypatch.setenv("GATE_PROFILE_WAIT_S", "0.1")
    profilehold.lend("brightspace", "code-77", seconds=30)
    with pytest.raises(ValueError, match="code-77"):
        asyncio.run(feeds.call("mcp__brightspace__bs_whats_due", {}))
    assert session.calls == 0
    profilehold._LENT.clear()
