"""The Mac side of the sync (deploy/mac/blatbot-sync/blatbot_sync.py): which MCP servers it sends.
User-scope servers, then the enabled plugins' servers with their variables filled in; a patient-data
server never leaves the Mac. Invented folders and servers only."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "mac" / "blatbot-sync" / "blatbot_sync.py"


def load(home: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BLATBOT_SYNC_STATE", str(home / "state"))
    spec = importlib.util.spec_from_file_location("blatbot_sync_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "HOME", home)
    return mod


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_enabled_plugin_servers_are_sent_with_their_variables_filled_in(tmp_path, monkeypatch):
    plug = tmp_path / ".claude" / "plugins" / "cache" / "vectors"
    write(plug / ".mcp.json", {"vectors": {"command": "npx", "args": ["-y", "vectors-mcp", "${CLAUDE_PLUGIN_ROOT}/x"],
                                           "env": {"VECTORS_KEY": "${VECTORS_KEY}"}},
                               "docs": {"type": "http", "url": "${DOCS_URL:-https://docs.example.test}/mcp"}})
    write(tmp_path / ".claude" / "plugins" / "cache" / "off" / ".mcp.json", {"off": {"command": "off"}})
    write(tmp_path / ".claude" / "plugins" / "installed_plugins.json",
          {"plugins": {"vectors@market": [{"installPath": str(plug)}],
                       "off@market": [{"installPath": str(tmp_path / ".claude" / "plugins" / "cache" / "off")}]}})
    write(tmp_path / ".claude" / "settings.json", {"env": {"VECTORS_KEY": "vk-" + "7" * 24},
                                                   "enabledPlugins": {"vectors@market": True, "off@market": False}})
    write(tmp_path / ".claude.json", {"mcpServers": {"docs": {"type": "http", "url": "https://mine.example.test/mcp"}}})
    mod = load(tmp_path, monkeypatch)
    servers = mod.mac_servers()
    assert servers["vectors"]["env"]["VECTORS_KEY"] == "vk-" + "7" * 24
    assert servers["vectors"]["args"][-1] == f"{plug}/x"
    assert servers["docs"]["url"] == "https://mine.example.test/mcp"     # his own definition wins
    assert "off" not in servers                                          # a plugin that is not enabled


def test_a_patient_data_server_never_leaves_the_mac(tmp_path, monkeypatch):
    write(tmp_path / ".claude.json", {"mcpServers": {
        "availity": {"command": "/x/portal"}, "clinic-mail": {"command": "workspace-mcp", "args": ["--rvc"]},
        "notes": {"command": "notes-mcp"}}})
    mod = load(tmp_path, monkeypatch)
    assert sorted(mod.mac_servers()) == ["notes"]
