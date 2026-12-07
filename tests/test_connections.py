"""Connections Aaron adds himself (gate/connections.py): one shared operation behind the console
and the chat tools. Every test uses throwaway servers in tests/fixtures and a throwaway registry
and env file (tests/conftest.py); nothing reaches a real service."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude import logredact
from inkbox_claude.gate import connections, connpages
from inkbox_claude.gate import scopes as sc

FIXTURE = str(Path(__file__).parent / "fixtures" / "throwaway_mcp.py")
SECRET = "thrw-" + "k3y" * 6 + "-zz"


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("CONNECTIONS_HOME", str(tmp_path / "connections"))
    monkeypatch.setenv("CONNECTIONS_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.setenv("CONNECTIONS_LINK_BASE", "https://bot.example.test")
    (tmp_path / ".env").write_text("OTHER_KEY=keep-me\n")
    os.chmod(tmp_path / ".env", 0o600)
    monkeypatch.delenv(connections.secret_var("throwaway"), raising=False)
    connections.apply(force=True)
    yield
    for name in list(connections.load()):
        asyncio.run(connections.remove(name, by_owner=True))
    connections.apply(force=True)


def run(coro):
    return asyncio.run(coro)


def add_plain(name="throwaway"):
    return run(connections.add({"name": name, "command": sys.executable, "args": [FIXTURE], "title": "Throwaway"},
                               by_owner=True))


# -- adding makes it usable at once ----------------------------------------------------------

def test_add_custom_command_registers_scopes_system_and_tools():
    res = add_plain()
    assert res["status"] == "connected", res
    rd, wr = connections.scope_names("throwaway")
    assert sc.SCOPES[rd]["tools"] == ["mcp__throwaway__lookup_note"]
    assert sc.SCOPES[wr]["tools"] == ["mcp__throwaway__delete_note"]
    assert sc.SCOPES[rd]["read"] and not sc.SCOPES[wr]["read"]
    assert rd in sc.READ_SCOPES and wr not in sc.READ_SCOPES
    assert "conn_throwaway" in sc.available_systems()
    assert sc.SCOPE_TREE_ALWAYS["conn_throwaway"] == [rd]
    assert sc.SCOPE_SYSTEM[wr] == "conn_throwaway"
    assert "mcp__throwaway__lookup_note" in sc.tools_for([rd])
    assert "throwaway" in connections.mcp_servers()
    assert any("Throwaway" in line for line in connections.capability_lines())


def test_a_run_can_use_the_new_tools():
    from inkbox_claude.gate.jevagent import ToolBox, mcp_config_from_claude_json, pool
    assert add_plain()["status"] == "connected"

    async def go():
        box = ToolBox(None, mcp_config_from_claude_json())
        out = await box.call("mcp__throwaway__lookup_note", {"title": "hello"})
        await pool().drop("throwaway")
        return out
    assert "lookup_note: hello" in str(run(go()))


def test_executor_launch_config_carries_no_secret():
    cfg = connections.launch_config("throwaway")
    assert cfg["args"][-1] == "throwaway" and "mcplaunch" in " ".join(cfg["args"])
    assert set(cfg["env"]) == {"CONNECTIONS_HOME", "CONNECTIONS_ENV_FILE"}


def test_write_tools_keep_the_pause_for_yes_rules():
    from inkbox_claude.gate.jevagent import is_destructive
    add_plain()
    assert is_destructive("mcp__throwaway__delete_note", {})
    assert not is_destructive("mcp__throwaway__lookup_note", {})
    _, wr = connections.scope_names("throwaway")
    assert wr in sc.EXPLICIT_ONLY_SCOPES


# -- secrets ------------------------------------------------------------------------------------

def _secret_request():
    return {"name": "throwaway", "command": sys.executable, "args": [FIXTURE], "secret_env": "THROWAWAY_KEY"}


def test_secret_goes_through_a_one_time_link_and_reaches_the_server(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("THROWAWAY_EXPECT", SECRET)   # the fixture exits unless the key arrived
    caplog.set_level(logging.DEBUG)
    res = run(connections.add(_secret_request(), by_owner=True, origin={"request_id": 7}))
    assert res["status"] == "needs_secret"
    assert res["link"].startswith("https://bot.example.test/c/")
    token = res["token"]

    async def go():
        app = web.Application()
        connpages.register(app)
        told = []

        async def notify(rec, r):
            told.append((rec.get("request_id"), r["status"]))
        app["connections.notify"] = notify
        async with TestClient(TestServer(app)) as client:
            page = await client.get(f"/c/{token}")
            assert page.status == 200 and "type=password" in await page.text()
            done = await client.post(f"/c/{token}", data={"secret": SECRET})
            body = await done.text()
            again = await client.post(f"/c/{token}", data={"secret": SECRET})
            return done.status, body, again.status, told
    status, body, again, told = run(go())
    assert status == 200 and SECRET not in body
    assert again == 404                                  # single use
    assert told == [(7, "connected")]
    assert connections.load()["throwaway"]["status"] == "connected"
    env = (tmp_path / ".env").read_text()
    assert f"{connections.secret_var('throwaway')}={SECRET}" in env and "OTHER_KEY=keep-me" in env
    assert stat.S_IMODE(os.stat(tmp_path / ".env").st_mode) == 0o600
    assert SECRET not in connections.registry_path().read_text()
    assert SECRET not in caplog.text


def test_secret_never_lands_in_logs_or_history(tmp_path):
    from inkbox_claude.gate.store import Store
    logredact.add_secret(SECRET)
    store = Store(str(tmp_path / "gate.db"))
    mid = store.add_message("imessage:x", "inbound", f"here it is {SECRET} and ntn_{'a1' * 12}", "imessage")
    kept = [m for m in store.history("imessage:x", 5) if m.get("id") == mid or True][-1]["text"]
    assert SECRET not in kept and "ntn_" not in kept and logredact.CREDENTIAL_REDACTED in kept
    rec = logging.LogRecord("x", logging.INFO, "f", 1, "got %s", (SECRET,), None)
    logredact.TokenRedactFilter().filter(rec)
    assert SECRET not in rec.getMessage()




def test_console_add_with_secret_and_remove(tmp_path, monkeypatch):
    from inkbox_claude.console import routes
    monkeypatch.setenv("THROWAWAY_EXPECT", SECRET)

    async def go():
        app = web.Application()
        app.router.add_get("/console/api/connections", routes._endpoint(routes.get_connections))
        app.router.add_post("/console/api/connections/add", routes._endpoint(routes.post_connections_add, mutation=True))
        app.router.add_post("/console/api/connections/remove", routes._endpoint(routes.post_connections_remove, mutation=True))
        async with TestClient(TestServer(app)) as client:
            origin = {"Origin": f"http://{client.host}:{client.port}"}
            added = await client.post("/console/api/connections/add", json={**_secret_request(), "secret": SECRET},
                                      headers=origin)
            a = await added.json()
            listing = await (await client.get("/console/api/connections")).json()
            removed = await (await client.post("/console/api/connections/remove", json={"name": "throwaway"},
                                               headers=origin)).json()
            cross = await client.post("/console/api/connections/add", json={"service": "context7"},
                                      headers={"Origin": "https://evil.example"})
            return a, listing, removed, cross.status
    a, listing, removed, cross = run(go())
    assert a["status"] == "connected" and SECRET not in json.dumps(a)
    assert [c["name"] for c in listing["added"]] == ["throwaway"]
    assert removed["status"] == "removed"
    assert cross == 403
    assert connections.secret_var("throwaway") not in (tmp_path / ".env").read_text()


# -- owner only ------------------------------------------------------------------------------

def test_only_the_owner_can_add_change_or_remove():
    assert run(connections.add({"service": "context7"}, by_owner=False))["status"] == "refused"
    add_plain()
    assert run(connections.remove("throwaway", by_owner=False))["status"] == "refused"
    assert run(connections.test("throwaway", by_owner=False))["status"] == "refused"
    assert "throwaway" in connections.load()




def test_adding_never_widens_what_others_can_use():
    add_plain()
    rd, wr = connections.scope_names("throwaway")
    assert {rd, wr} <= sc.EXPLICIT_ONLY_SCOPES
    assert rd not in sc.DEFAULT_SCOPES and wr not in sc.DEFAULT_SCOPES


# -- blocked services ------------------------------------------------------------------------

@pytest.mark.parametrize("ask", [
    {"service": "advancedmd"}, {"service": "AdvancedMD"}, {"service": "availity"},
    {"name": "google-workspace", "command": "uvx", "args": ["workspace-mcp"]},
    {"name": "clinic", "url": "http://100.112.46.2:8795/mcp"},
    {"name": "amd", "command": "/home/aaron/.claude/secrets/amd-mcp-wrapper.sh"},
    {"name": "x", "url": "https://mcp.availity.com/mcp"},
])
def test_patient_data_systems_are_refused(ask):
    res = run(connections.add(ask, by_owner=True))
    assert res["status"] == "blocked"
    assert not connections.load()


def test_existing_hand_set_connections_are_left_alone(monkeypatch):
    monkeypatch.setattr(connections, "existing_servers", lambda: {"coolify": {"command": "npx"}})
    res = run(connections.add({"name": "coolify", "command": sys.executable, "args": [FIXTURE]}, by_owner=True))
    assert res["status"] == "exists"
    assert run(connections.remove("coolify", by_owner=True))["status"] == "refused"


# -- removal ---------------------------------------------------------------------------------

def test_remove_takes_everything_away():
    add_plain()
    rd, wr = connections.scope_names("throwaway")
    res = run(connections.remove("throwaway", by_owner=True))
    assert res["status"] == "removed"
    assert rd not in sc.SCOPES and wr not in sc.SCOPES and rd not in sc.READ_SCOPES
    assert "conn_throwaway" not in sc.SCOPE_TREE_SYSTEMS
    assert "mcp__throwaway__lookup_note" not in sc.TOOL_SYSTEM
    assert "throwaway" not in connections.mcp_servers()
    assert not connections.capability_lines()


# -- catalogue and chat wording ------------------------------------------------------------------

def test_catalogue_matches_his_words():
    assert connections.find_catalog("connect notion") == "notion"
    assert connections.find_catalog("add the linear mcp") == "linear"
    assert connections.find_catalog("hook up hugging face") == "huggingface"
    assert connections.find_catalog("connect my fridge") is None




def test_url_connection_through_the_relay_with_a_bearer_key():
    """A throwaway streamable-HTTP MCP server on localhost that wants a bearer key and a session id."""
    seen = {}

    async def mcp(request):
        body = await request.json()
        if request.headers.get("Authorization") != f"Bearer {SECRET}":
            return web.Response(status=401)
        if body.get("method") == "initialize":
            return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "t", "version": "1"}}}, headers={"Mcp-Session-Id": "s-1"})
        seen.setdefault("sessions", set()).add(request.headers.get("Mcp-Session-Id"))
        if "id" not in body:
            return web.Response(status=202)
        if body.get("method") == "tools/list":
            data = {"jsonrpc": "2.0", "id": body["id"], "result": {"tools": [
                {"name": "search_items", "inputSchema": {"type": "object"}},
                {"name": "create_item", "inputSchema": {"type": "object"}}]}}
            return web.Response(text="event: message\ndata: " + json.dumps(data) + "\n\n",
                                content_type="text/event-stream")
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": {}})

    async def go():
        app = web.Application()
        app.router.add_post("/mcp", mcp)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        try:
            url = f"http://127.0.0.1:{server.port}/mcp"
            res = await connections.add({"name": "throwaway", "url": url, "needs_secret": True}, by_owner=True)
            assert res["status"] == "needs_secret"
            return await connections.set_secret("throwaway", SECRET, by_owner=True)
        finally:
            await server.close()
    res = run(go())
    assert res["status"] == "connected", res
    tools = connections.load()["throwaway"]["tools"]
    assert tools["mcp__throwaway__search_items"]["read"] and not tools["mcp__throwaway__create_item"]["read"]
    assert seen["sessions"] == {"s-1"}


def test_read_and_write_split_by_verb():
    assert connections.is_read_name("notion-search", "notion")
    assert connections.is_read_name("list_issues")
    assert not connections.is_read_name("create_issue")
    assert not connections.is_read_name("notion-update-page", "notion")



