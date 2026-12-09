"""Each bot's own connection registry (gate/registry.py): every server listed, with no secret
value anywhere in what the console reads, and patient-data servers never listed."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.gate import connections, registry
from inkbox_claude.gate import scopes as sc

TOKEN = "tkn-" + "9f" * 16
CLAUDE_JSON = {
    "projects": {"/somewhere": {"allowedTools": []}},
    "mcpServers": {
        "notes-app": {"type": "stdio", "command": "node", "args": ["/opt/notes/server.js"],
                      "env": {"NOTES_API_TOKEN": TOKEN, "NOTES_BASE_URL": "https://notes.example.test"}},
        "crm-example": {"type": "http", "url": "https://crm.example.test/mcp",
                        "headers": {"Authorization": "Bearer " + TOKEN}},
        "public-docs": {"type": "http", "url": "https://docs.example.test/mcp"},
        # Refused by rule: never listed, never loaded.
        "advancedmd": {"type": "stdio", "command": "amd-mcp-wrapper.sh", "args": [], "env": {}},
    },
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude.json").write_text(json.dumps(CLAUDE_JSON))
    monkeypatch.setitem(sc.SCOPES, "notes_read", {"read": True, "tools": ["mcp__notes-app__get_note",
                                                                         "mcp__notes-app__list_notes"]})
    return tmp_path


def test_every_server_is_listed_without_secret_values(home):
    rows = {r["name"]: r for r in registry.entries()}
    assert set(rows) == {"notes-app", "crm-example", "public-docs"}
    notes = rows["notes-app"]
    assert notes["transport"] == "stdio" and notes["env_keys"] == ["NOTES_API_TOKEN", "NOTES_BASE_URL"]
    assert notes["status"] == "connected" and notes["tools"] == 2 and notes["scopes"] == ["notes_read"]
    assert rows["crm-example"]["header_keys"] == ["Authorization"]
    assert rows["public-docs"]["status"] == "unscoped"
    assert all(r["source"] == registry.SOURCE_CLAUDE_CODE for r in rows.values())
    assert TOKEN not in json.dumps(registry.listing())


def test_patient_data_servers_are_never_listed(home):
    assert "advancedmd" not in {r["name"] for r in registry.entries()}


def test_missing_or_damaged_config_lists_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert [r for r in registry.entries() if r["source"] == registry.SOURCE_CLAUDE_CODE] == []
    (tmp_path / ".claude.json").write_text("{not json")
    assert registry.claude_json_servers() == {}


def test_connections_api_carries_the_registry_and_keeps_its_old_keys(home):
    from inkbox_claude.console import routes

    async def go():
        app = web.Application()
        app.router.add_get("/console/api/connections", routes._endpoint(routes.get_connections))
        async with TestClient(TestServer(app)) as client:
            return await (await client.get("/console/api/connections")).json()
    data = asyncio.run(go())
    assert {"added", "builtin", "catalog", "registry"} <= set(data)
    names = [r["name"] for r in data["registry"]["servers"]]
    assert {"notes-app", "crm-example", "public-docs"} <= set(names)
    assert data["registry"]["counts"]["servers"] == len(names)
    assert TOKEN not in json.dumps(data)
