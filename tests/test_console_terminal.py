"""The runner terminal (console/terminal.py): tickets, origin/host refusals, one session per bot,
the read-back of a model change, a new server, a refused patient-data server and a new sign-in,
and that nothing typed or shown reaches a log line. Fictional bots and people only."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude import instances
from inkbox_claude.console import access, terminal

ORIGIN = "http://wrenbot"
HOST = "wrenbot"


@pytest.fixture()
def bot(tmp_path, monkeypatch):
    acct = tmp_path / "acct"
    folder = acct / "wren"
    (folder / "exec").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("BLATBOT_INSTANCES_ROOT", str(acct))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(folder))
    monkeypatch.setenv("GATE_EXEC_DIR", str(folder / "exec"))
    monkeypatch.setenv("CONNECTIONS_HOME", str(folder / "connections"))
    monkeypatch.setenv("CONSOLE_ALLOWED_ORIGINS", f"{ORIGIN},http://203.0.113.70:8793")
    monkeypatch.setenv("CONSOLE_TERMINAL", "1")
    monkeypatch.setenv("CONSOLE_TERMINAL_TMUX", "0")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    inst = {"slug": "wren", "title": "Wren", "builtin": False, "folder": str(folder), "port": 0,
            "agent": "claude_code", "model": "sonnet", "unit": "blatbot-wren"}
    monkeypatch.setattr(terminal, "self_instance", lambda: inst)
    monkeypatch.setattr(terminal, "claude_binary", lambda: "/bin/echo")
    real = access.is_tailnet_peer
    # The test client connects from loopback; treat loopback as the tailnet, nothing else.
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: r in ("127.0.0.1", "::1") or real(r))
    terminal._TICKETS.clear()
    terminal._ACTIVE.clear()
    return inst


def _app():
    app = web.Application()
    app.middlewares.append(access.tailnet_gate)
    app.middlewares.append(access.cors_gate)
    terminal.register(app)
    return app


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# -- tickets -------------------------------------------------------------------------------------

def test_ticket_is_single_use_expires_and_is_bound_to_one_bot():
    terminal._TICKETS.clear()
    t = terminal.issue("wren", now=1000.0)
    assert terminal.redeem(t, "wren", now=1001.0)
    assert not terminal.redeem(t, "wren", now=1001.0)          # used
    t2 = terminal.issue("wren", now=1000.0)
    assert not terminal.redeem(t2, "wren", now=1000.0 + terminal.TICKET_TTL_S + 1)   # expired
    t3 = terminal.issue("wren", now=1000.0)
    assert not terminal.redeem(t3, "finch", now=1001.0)        # another bot's terminal
    assert not terminal.redeem(t3, "wren", now=1001.0)         # and gone after that try
    assert not terminal.redeem("", "wren") and not terminal.redeem(None, "wren")


# -- HTTP and WebSocket refusals ------------------------------------------------------------------

def _hdr(origin=ORIGIN, host=HOST, **extra):
    h = {"Origin": origin, "Host": host}
    h.update(extra)
    return h


def test_ticket_endpoint_checks_origin_host_bot_and_setting(bot, monkeypatch):
    async def go():
        async with TestClient(TestServer(_app())) as c:
            ok = await c.post("/console/api/terminal/ticket", json={"slug": "wren"}, headers=_hdr())
            assert ok.status == 200 and (await ok.json())["ticket"]
            assert ok.headers.get("Access-Control-Allow-Origin") == ORIGIN
            for headers, body in ((_hdr(origin="http://evil.example"), {"slug": "wren"}),
                                  (_hdr(origin=""), {"slug": "wren"}),
                                  (_hdr(host="evil.example"), {"slug": "wren"}),
                                  (_hdr(host="evil.example:8771"), {"slug": "wren"}),
                                  (_hdr(**{"X-Forwarded-For": "198.51.100.40"}), {"slug": "wren"}),
                                  (_hdr(), {"slug": "finch"})):
                r = await c.post("/console/api/terminal/ticket", json=body, headers=headers)
                assert r.status == 403, (headers, body)
                assert "Access-Control-Allow-Origin" not in r.headers or headers["Origin"] == ORIGIN
            monkeypatch.setenv("CONSOLE_TERMINAL", "0")
            r = await c.post("/console/api/terminal/ticket", json={"slug": "wren"}, headers=_hdr())
            assert r.status == 404
    run(go())


async def _ticket(c):
    r = await c.post("/console/api/terminal/ticket", json={"slug": "wren"}, headers=_hdr())
    return (await r.json())["ticket"]


async def _ready(ws):
    while True:
        msg = await ws.receive(timeout=10)
        if msg.type == WSMsgType.TEXT and json.loads(msg.data).get("type") == "ready":
            return True
        if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED):
            return False


async def _closed_with(ws):
    msg = await ws.receive(timeout=5)
    while msg.type not in (WSMsgType.CLOSE, WSMsgType.CLOSED):
        msg = await ws.receive(timeout=5)
    return ws.close_code


def test_websocket_refuses_no_used_expired_or_foreign_ticket_and_bad_origin_or_host(bot):
    async def go():
        async with TestClient(TestServer(_app())) as c:
            # wrong Origin, wrong Host: refused before the upgrade
            for headers in (_hdr(origin="http://evil.example"), _hdr(host="evil.example")):
                with pytest.raises(Exception):
                    await c.ws_connect("/console/api/terminal/ws", headers=headers)
            # no ticket at all
            ws = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws.send_str(json.dumps({"cols": 80, "rows": 24}))
            assert await _closed_with(ws) == 4401
            # used ticket
            t = await _ticket(c)
            assert terminal.redeem(t, "wren")
            ws = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws.send_str(json.dumps({"ticket": t}))
            assert await _closed_with(ws) == 4401
            # expired ticket
            t = await _ticket(c)
            terminal._TICKETS[t] = ("wren", time.time() - 1)
            ws = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws.send_str(json.dumps({"ticket": t}))
            assert await _closed_with(ws) == 4401
            # a ticket made for another bot
            other = terminal.issue("finch")
            ws = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws.send_str(json.dumps({"ticket": other}))
            assert await _closed_with(ws) == 4401
    run(go())


def test_one_session_per_bot_and_no_terminal_text_in_logs(bot, caplog):
    if not shutil.which("bash"):
        pytest.skip("no bash")
    marker = "wren-marker-7731"

    async def go():
        async with TestClient(TestServer(_app())) as c:
            t = await _ticket(c)
            ws = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws.send_str(json.dumps({"ticket": t, "cols": 100, "rows": 30}))
            assert await _ready(ws)
            # a second page for the same bot is refused while the first is open
            t2 = await _ticket(c)
            ws2 = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws2.send_str(json.dumps({"ticket": t2}))
            assert await _closed_with(ws2) == 4409
            await ws.send_str(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
            await ws.send_bytes(f"echo {marker.upper()}-$((40+2))\n".encode())
            seen = b""
            deadline = time.time() + 10
            while time.time() < deadline and f"{marker.upper()}-42".encode() not in seen:
                msg = await ws.receive(timeout=10)
                if msg.type == WSMsgType.BINARY:
                    seen += msg.data
            assert f"{marker.upper()}-42".encode() in seen
            await ws.close()
            for _ in range(50):
                if "wren" not in terminal._ACTIVE:
                    break
                await asyncio.sleep(0.05)
            assert "wren" not in terminal._ACTIVE
            # reopening works once the first is closed
            t3 = await _ticket(c)
            ws3 = await c.ws_connect("/console/api/terminal/ws", headers=_hdr())
            await ws3.send_str(json.dumps({"ticket": t3}))
            assert await _ready(ws3)
            await ws3.send_bytes(b"echo AGAIN-$((5+5))\n")
            seen3 = b""
            deadline = time.time() + 10
            while time.time() < deadline and b"AGAIN-10" not in seen3:
                msg = await ws3.receive(timeout=10)
                if msg.type == WSMsgType.BINARY:
                    seen3 += msg.data
            assert b"AGAIN-10" in seen3
            await ws3.close()
            await asyncio.sleep(0.3)

    with caplog.at_level(logging.DEBUG):
        run(go())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert marker.upper() not in text and marker not in text and "$((40+2))" not in text
    assert "[terminal] opened wren" in text and "[terminal] closed wren" in text
    for r in caplog.records:
        assert t_not_in(r.getMessage())


def t_not_in(message: str) -> bool:
    return not any(t in message for t in terminal._TICKETS)


def test_shell_env_carries_no_bot_secret(bot, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-should-not-leak")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "key-should-not-leak")
    files = terminal._prepare_files(bot)
    env = terminal.shell_env(bot, files)
    assert set(env) <= {"HOME", "PATH", "TERM", "COLORTERM", "LANG", "SHELL", "PWD", "USER", "LOGNAME",
                        "CLAUDE_CONFIG_DIR"}
    assert "leak" not in json.dumps(env)
    assert env["PATH"].startswith(files["bin"])
    assert (Path(files["bin"]) / "claude").is_symlink()


# -- read-back -----------------------------------------------------------------------------------

class FakeAuth:
    def __init__(self, logged_in=True, email="pat@example.org"):
        self.logged_in, self.email = logged_in, email

    def __call__(self, args, **kw):
        data = {"loggedIn": self.logged_in, "authMethod": "claude.ai" if self.logged_in else "none"}
        if self.logged_in:
            data.update(email=self.email, orgId="org-1")
        return subprocess.CompletedProcess(args, 0, json.dumps(data), "")


def _settings(home: Path, model: str) -> None:
    (home / ".claude" / "settings.json").write_text(json.dumps({"model": model, "theme": "dark"}))


def _builtin(tmp_path, monkeypatch, bot):
    """The same fictional bot as a built-in (its changes go to its overrides file)."""
    acct = Path(str(bot["folder"])).parent
    gfolder = acct / "sidekick"
    gfolder.mkdir(exist_ok=True)
    inst = {**bot, "slug": "sidekick", "builtin": True, "folder": str(gfolder), "unit": "sidekick"}
    restarts = []
    monkeypatch.setattr(instances, "_restart_soon", lambda i, r, delay=3: restarts.append(i["slug"]))
    return inst, restarts


def test_readback_applies_a_model_change_and_restarts_once(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    home = Path(str(Path.home()))
    _settings(home, "sonnet")
    auth = FakeAuth()
    terminal.load_or_take_baseline(inst, run=auth)
    _settings(home, "claude-opus-5-5[1m]")
    changes = terminal.readback(inst, restart=True, final=True, run=auth)
    assert changes == [{"kind": "model", "value": "opus", "restart": True}]
    over = instances.builtin_env_path("sidekick").read_text()
    assert "CLAUDE_MODEL=opus" in over and "GATE_FAST_MODEL=opus" in over
    assert restarts == ["sidekick"]
    assert not terminal.baseline_path(inst).exists()


def test_readback_with_nothing_changed_does_not_restart(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    _settings(Path.home(), "sonnet")
    auth = FakeAuth()
    terminal.load_or_take_baseline(inst, run=auth)
    assert terminal.readback(inst, restart=True, final=True, run=auth) == []
    assert restarts == []


def test_model_the_runner_does_not_offer_is_reported_not_applied(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    _settings(Path.home(), "sonnet")
    terminal.load_or_take_baseline(inst, run=FakeAuth())
    _settings(Path.home(), "some-other-model")
    changes = terminal.readback(inst, restart=True, final=True, run=FakeAuth())
    assert changes == [{"kind": "model", "value": "some-other-model", "applied": False}]
    assert restarts == []


def test_agent_exit_applies_now_and_restarts_at_close(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    _settings(Path.home(), "sonnet")
    terminal.load_or_take_baseline(inst, run=FakeAuth())
    _settings(Path.home(), "haiku")
    assert terminal.readback(inst, restart=False, final=False, run=FakeAuth())[0]["value"] == "haiku"
    assert restarts == []
    assert terminal.readback(inst, restart=True, final=True, run=FakeAuth()) == []
    assert restarts == ["sidekick"]


def test_readback_imports_a_new_server_and_refuses_a_patient_data_one(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    home = Path.home()
    cj = home / ".claude.json"
    cj.write_text(json.dumps({"mcpServers": {"notes": {"command": "notes-mcp"}}}))
    terminal.load_or_take_baseline(inst, run=FakeAuth())
    work = str(terminal.work_dir())
    cj.write_text(json.dumps({
        "mcpServers": {"notes": {"command": "notes-mcp"},
                       "weather": {"type": "http", "url": "https://weather.example/mcp"}},
        "projects": {work: {"mcpServers": {"advancedmd-billing": {"command": "amd-mcp-wrapper"},
                                           "tides": {"command": "tides-mcp", "args": ["--port", "1"]}}}}}))
    changes = terminal.readback(inst, restart=True, final=True, run=FakeAuth())
    kinds = {(c["kind"], c["value"], c.get("applied", True)) for c in changes}
    assert ("connection", "weather", True) in kinds and ("connection", "tides", True) in kinds
    assert ("connection", "advancedmd-billing", False) in kinds
    servers = json.loads((Path(str(bot["folder"])) / "connections" / "servers.json").read_text())["servers"]
    assert set(servers) == {"weather", "tides"}
    assert restarts == ["sidekick"]


def test_new_signin_sets_the_env_token_aside(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    env_file = Path(inst["folder"]) / ".env"
    env_file.write_text("OWNER_NAME=Pat Doe\nCLAUDE_CODE_OAUTH_TOKEN=tok-old\n")
    terminal.load_or_take_baseline(inst, run=FakeAuth(logged_in=False))
    changes = terminal.readback(inst, restart=True, final=True, run=FakeAuth(logged_in=True))
    assert changes == [{"kind": "signin", "value": "claude.ai", "restart": True}]
    text = env_file.read_text()
    assert "\nCLAUDE_CODE_OAUTH_TOKEN=" not in "\n" + text
    assert "CLAUDE_CODE_OAUTH_TOKEN_BEFORE_TERMINAL=tok-old" in text
    assert restarts == ["sidekick"]


def test_same_account_signin_and_token_refresh_change_nothing(bot, tmp_path, monkeypatch):
    inst, restarts = _builtin(tmp_path, monkeypatch, bot)
    env_file = Path(inst["folder"]) / ".env"
    env_file.write_text("CLAUDE_CODE_OAUTH_TOKEN=tok-old\n")
    terminal.load_or_take_baseline(inst, run=FakeAuth())
    assert terminal.readback(inst, restart=True, final=True, run=FakeAuth()) == []
    assert "CLAUDE_CODE_OAUTH_TOKEN=tok-old" in env_file.read_text()


def test_runner_model_mapping_and_only_hold_capable_agents_run_a_bot():
    from inkbox_claude import agents
    assert terminal.runner_model("opus", "claude_code") == "opus"
    assert terminal.runner_model("fable[1m]", "claude_code") == "fable"
    assert terminal.runner_model("claude-sonnet-5", "claude_code") == "sonnet"
    assert terminal.runner_model("", "claude_code") == ""
    assert all(d.get("holds_writes") for d in agents.DRIVERS.values())
    agents.DRIVERS["plaincli"] = {"title": "Plain CLI", "logo": "", "executor": "plain", "model_var": "X",
                                  "models": ["m"], "default_model": "m", "keys": [], "signin": "keys"}
    try:
        assert agents.get("plaincli") is None
        assert "plaincli" not in {o["key"] for o in agents.options()}
        with pytest.raises(ValueError):
            agents.env("plaincli", "m")
    finally:
        agents.DRIVERS.pop("plaincli", None)
