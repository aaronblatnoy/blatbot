"""Each bot's own connection registry (gate/registry.py): every server listed, with no secret
value anywhere in what the console reads, and patient-data servers never listed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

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


# -- the registry as the source of truth ------------------------------------------------------

import os  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

FULL = {
    "notes-app": {"type": "stdio", "command": "node", "args": ["/opt/notes/server.js", "--token", TOKEN],
                  "env": {"NOTES_API_TOKEN": TOKEN, "NOTES_BASE_URL": "https://notes.example.test",
                          "NOTES_CLIENT_SECRET_PATH": "/opt/notes/client.json"}},
    "crm-example": {"type": "http", "url": "https://crm.example.test/mcp",
                    "headers": {"Authorization": "Bearer " + TOKEN}},
    "public-docs": {"type": "http", "url": "https://docs.example.test/mcp"},
    "keyed-url": {"type": "http", "url": "https://keyed.example.test/mcp?key=" + TOKEN},
    "bare": {"command": "uvx", "args": ["some-server"]},
    "odd-field": {"type": "stdio", "command": "python", "args": [], "env": {}, "timeout": 30},
    "advancedmd": {"type": "stdio", "command": "amd-mcp-wrapper.sh", "args": [], "env": {}},
}


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """A bot with Claude Code's config under its HOME and its own (empty) connections folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CONNECTIONS_HOME", str(tmp_path / "bot" / "connections"))
    monkeypatch.delenv(registry.MODE_ENV, raising=False)
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": FULL, "projects": {}}))
    return tmp_path


def test_without_a_registry_the_harness_gets_claude_codes_config_unchanged(bot):
    assert registry.source() == registry.SOURCE_CLAUDE_CODE
    assert registry.harness_config() == FULL


def test_import_keeps_every_secret_out_of_the_definitions(bot):
    summary = registry.import_claude_json()
    assert summary["refused"] == ["advancedmd"] and "advancedmd" not in summary["imported"]
    text = registry.servers_path().read_text()
    assert TOKEN not in text
    defs = registry.definitions()
    notes = defs["notes-app"]
    assert notes["env"]["NOTES_API_TOKEN"] == {"secret": "notes-app.env.NOTES_API_TOKEN"}
    assert notes["env"]["NOTES_BASE_URL"] == "https://notes.example.test"
    assert notes["env"]["NOTES_CLIENT_SECRET_PATH"] == "/opt/notes/client.json"
    assert notes["args"][:2] == ["/opt/notes/server.js", "--token"] and notes["args"][2] == {"secret": "notes-app.args.2"}
    assert defs["crm-example"]["headers"]["Authorization"] == {"secret": "crm-example.headers.Authorization"}
    assert defs["keyed-url"]["url"] == {"secret": "keyed-url.url"}
    assert defs["public-docs"]["url"] == "https://docs.example.test/mcp"
    for path in (registry.servers_path(), registry.secrets_path()):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert TOKEN in registry.secrets_path().read_text()


def test_the_claude_code_adapter_gives_back_exactly_the_old_config(bot):
    registry.import_claude_json()
    assert registry.source() == registry.SOURCE_REGISTRY
    expected = {k: v for k, v in FULL.items() if k != "advancedmd"}
    assert registry.harness_config("claude_code") == expected
    report = registry.check()
    assert report["ok"] and report["identical"] == report["exact"] == len(expected)
    assert report["refused_excluded"] == 1 and not report["missing"] and not report["extra"]


def test_the_registry_is_used_once_it_exists_and_the_switch_restores_the_old_path(bot, monkeypatch):
    registry.import_claude_json()
    # Claude Code's config changes after the import: the bot no longer follows it...
    changed = dict(FULL, **{"public-docs": {"type": "http", "url": "https://elsewhere.example.test/mcp"}})
    (bot / ".claude.json").write_text(json.dumps({"mcpServers": changed}))
    assert registry.harness_config()["public-docs"]["url"] == "https://docs.example.test/mcp"
    # ...unless the one-line fallback sends it back to the old path.
    monkeypatch.setenv(registry.MODE_ENV, "claude_json")
    assert registry.source() == registry.SOURCE_CLAUDE_CODE
    assert registry.harness_config() == changed


def test_check_names_the_differing_field_and_never_the_value(bot):
    registry.import_claude_json()
    rotated = dict(FULL, **{"crm-example": {"type": "http", "url": "https://crm.example.test/mcp",
                                            "headers": {"Authorization": "Bearer other-" + TOKEN}}})
    (bot / ".claude.json").write_text(json.dumps({"mcpServers": rotated}))
    report = registry.check()
    assert not report["ok"] and report["differ"] == {"crm-example": ["headers_values"]}
    assert TOKEN not in json.dumps(report)


def test_a_missing_secret_leaves_the_server_out_and_fails_the_check(bot):
    registry.import_claude_json()
    data = json.loads(registry.secrets_path().read_text())
    del data["values"]["crm-example.headers.Authorization"]
    registry.secrets_path().write_text(json.dumps(data))
    assert "crm-example" not in registry.harness_config()
    report = registry.check()
    assert not report["ok"] and report["missing"] == ["crm-example"]


def test_a_damaged_registry_falls_back_to_the_old_path(bot):
    registry.import_claude_json()
    registry.servers_path().write_text("{broken")
    assert registry.source() == registry.SOURCE_CLAUDE_CODE
    assert registry.harness_config() == FULL


def test_a_patient_data_server_written_into_the_registry_by_hand_never_loads(bot):
    registry.import_claude_json()
    defs = registry.definitions()
    defs["availity"] = {"transport": "http", "url": "https://availity.example.test/mcp"}
    registry.save(defs, json.loads(registry.secrets_path().read_text())["values"])
    assert "availity" not in registry.harness_config()


def test_import_keeps_existing_definitions_unless_replaced(bot):
    registry.import_claude_json(["public-docs"])
    assert set(registry.definitions()) == {"public-docs"}
    summary = registry.import_claude_json(["public-docs", "crm-example", "nope"])
    assert summary["kept"] == ["public-docs"] and summary["imported"] == ["crm-example"]
    assert summary["unknown"] == ["nope"]
    assert registry.import_claude_json(["public-docs"], replace=True)["imported"] == ["public-docs"]


def test_scopes_resolve_the_same_servers_both_ways(bot, monkeypatch):
    monkeypatch.setitem(sc.SCOPES, "notes_read", {"read": True, "tools": ["mcp__notes-app__get_note"]})
    monkeypatch.setitem(sc.SCOPES, "crm_write", {"read": False, "tools": ["mcp__crm-example__update"]})
    registry.import_claude_json()
    report = registry.check()
    assert report["ok"] and report["scope_mismatch"] == [] and report["scoped_servers"] >= 2


def test_harness_and_jev_agent_read_the_registry(bot):
    registry.import_claude_json()
    from inkbox_claude.gate import executor, jevagent
    servers = executor._load_user_mcp_servers()
    assert "advancedmd" not in servers and servers["notes-app"] == FULL["notes-app"]
    assert jevagent.mcp_config_from_claude_json()["crm-example"] == FULL["crm-example"]
    assert connections.existing_servers() == servers


def test_cli_check_and_list_print_no_secret(bot, capsys, caplog):
    from inkbox_claude import cli
    caplog.set_level("DEBUG")

    def run(*a):
        code = cli.main(["connections", *a])
        said = capsys.readouterr()
        return SimpleNamespace(returncode=code, stdout=said.out, stderr=said.err + caplog.text)
    imported = run("import")
    assert imported.returncode == 0, imported.stderr
    checked = run("check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "EQUIVALENT" in checked.stdout
    listed = run("list")
    for out in (imported, checked, listed):
        assert TOKEN not in out.stdout + out.stderr
