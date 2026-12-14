"""Robin's skills and MCP servers mirrored from his Mac (gate/macsync.py, hosttools skill_*): a server
that starts becomes a connection with owner-only default scopes, one that cannot start or is only
for the Mac is skipped with the reason, a server removed on the Mac disappears, and nothing of it is
visible to or usable by anyone but Robin. Throwaway servers and folders only (tests/fixtures)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import connections, hosttools, jevagent, macsync, registry
from inkbox_claude.gate import scopes as sc

FIXTURE = str(Path(__file__).parent / "fixtures" / "throwaway_mcp.py")
SECRET = "thrw-" + "k3y" * 6 + "-zz"
MAC_HOME = "/Users/user"


def cfg(**extra):
    base = {"type": "stdio", "command": sys.executable, "args": [FIXTURE],
            "env": {"THROWAWAY_KEY": SECRET, "THROWAWAY_EXPECT": SECRET}}
    base.update(extra)
    return base


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("CONNECTIONS_HOME", str(tmp_path / "connections"))
    monkeypatch.setenv("CONNECTIONS_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.setenv("BLATBOT_SKILLS_DIR", str(tmp_path / "skills"))
    (tmp_path / ".env").write_text("")
    macsync._cache.update({"mtime": None, "data": None})
    connections.apply(force=True)
    yield
    asyncio.run(jevagent.pool().close_all())
    macsync._cache.update({"mtime": None, "data": None})
    connections.apply(force=True)


def ingest(servers):
    return macsync.ingest(servers, mac_home=MAC_HOME)


# --- mapping ------------------------------------------------------------------------------------


def test_mac_only_servers_are_skipped_with_the_reason():
    ok, why = macsync._map_cfg("x", {"command": "/Applications/Some.app/Contents/MacOS/Some"}, MAC_HOME)
    assert ok is None and "Mac application" in why
    ok, why = macsync._map_cfg("x", {"command": "ssh", "args": ["night-owl", "run"]}, MAC_HOME)
    assert ok is None and "night-owl" in why
    ok, why = macsync._map_cfg("x", {"command": "definitely-not-installed-xyz"}, MAC_HOME)
    assert ok is None and "not installed" in why
    ok, why = macsync._map_cfg("x", {"command": f"{MAC_HOME}/mcp/venv/bin/python"}, MAC_HOME)
    assert ok is None and "not on this machine" in why
    ok, why = macsync._map_cfg("x", {"command": sys.executable, "env": {"CRED": f"{MAC_HOME}/creds.json"}}, MAC_HOME)
    assert ok is None and "file it needs" in why


def test_mac_home_is_mapped_to_this_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / "data").mkdir()
    ok, why = macsync._map_cfg("x", {"command": sys.executable, "args": [f"{MAC_HOME}/data"],
                                     "env": {"ROOT": f"{MAC_HOME}/data"}}, MAC_HOME)
    assert why == "" and ok["args"] == [str(tmp_path / "data")] and ok["env"]["ROOT"] == str(tmp_path / "data")


# --- taking a server in -------------------------------------------------------------------------


def test_a_server_that_starts_becomes_a_connection_with_owner_only_scopes():
    summary = ingest({"throwaway-mac": cfg()})
    assert summary["connected"] == ["throwaway-mac"], summary
    entry = macsync.load()["throwaway-mac"]
    assert entry["status"] == "connected" and set(entry["tools"]) == {
        "mcp__throwaway-mac__lookup_note", "mcp__throwaway-mac__delete_note"}
    read, write = connections.scope_names("throwaway-mac")
    assert sc.SCOPES[read]["tools"] == ["mcp__throwaway-mac__lookup_note"] and sc.SCOPES[read]["read"]
    assert sc.SCOPES[write]["tools"] == ["mcp__throwaway-mac__delete_note"] and not sc.SCOPES[write]["read"]
    for scope in (read, write):
        assert scope in sc.OWNER_ONLY_SCOPES and scope in sc.EXPLICIT_ONLY_SCOPES
        assert sc.SCOPES[scope]["owner_only"] is True
    assert "conn_throwaway_mac" in sc.SCOPE_TREE_SYSTEMS
    assert "mcp__throwaway-mac__lookup_note" in sc.tools_for([read])
    # The server starts as a run would start it, with the secret that was sent.
    launch = connections.mcp_servers()["throwaway-mac"]
    assert launch["env"]["THROWAWAY_KEY"] == SECRET


def test_no_secret_value_is_stored_beside_the_definition(tmp_path):
    ingest({"throwaway-mac": cfg()})
    store = tmp_path / "connections" / "mac"
    assert SECRET not in (store / "servers.json").read_text()
    assert SECRET in (store / "secrets.json").read_text()
    assert stat.S_IMODE(os.stat(store / "secrets.json").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(store).st_mode) == 0o700


def test_an_unchanged_server_is_not_started_again():
    ingest({"throwaway-mac": cfg()})
    again = ingest({"throwaway-mac": cfg()})
    assert again["unchanged"] == ["throwaway-mac"] and not again["connected"]


def test_removed_on_the_mac_removed_here():
    ingest({"throwaway-mac": cfg()})
    read, write = connections.scope_names("throwaway-mac")
    assert read in sc.SCOPES
    gone = ingest({})
    assert gone["removed"] == ["throwaway-mac"]
    assert "throwaway-mac" not in macsync.load() and "throwaway-mac" not in connections.mcp_servers()
    assert read not in sc.SCOPES and write not in sc.SCOPES
    assert read not in sc.OWNER_ONLY_SCOPES and "conn_throwaway_mac" not in sc.SCOPE_TREE_SYSTEMS


def test_a_server_that_will_not_start_is_not_scoped_and_says_why():
    bad = {"type": "stdio", "command": sys.executable, "args": ["-c", "import sys; sys.exit(3)"]}
    summary = ingest({"throwaway-bad": bad})
    assert "throwaway-bad" in summary["failed"] and "did not start" in summary["failed"]["throwaway-bad"]
    assert "throwaway-bad" not in connections.mcp_servers()
    assert connections.scope_names("throwaway-bad")[0] not in sc.SCOPES
    # Not retried at once, retried when its definition changes.
    assert ingest({"throwaway-bad": bad})["failed"]["throwaway-bad"]
    fixed = ingest({"throwaway-bad": cfg()})
    assert fixed["connected"] == ["throwaway-bad"]


def test_changed_secret_is_picked_up_and_the_old_value_dropped(tmp_path):
    ingest({"throwaway-mac": cfg()})
    new = "thrw-" + "n3w" * 6 + "-zz"
    summary = ingest({"throwaway-mac": cfg(env={"THROWAWAY_KEY": new, "THROWAWAY_EXPECT": new})})
    assert summary["connected"] == ["throwaway-mac"]
    text = (tmp_path / "connections" / "mac" / "secrets.json").read_text()
    assert new in text and SECRET not in text


def test_patient_data_and_hand_set_servers_are_never_replaced(monkeypatch):
    monkeypatch.setattr(registry, "definitions", lambda: {"already-here": {"transport": "stdio", "command": "x"}})
    summary = ingest({"advancedmd": cfg(), "availity-portal": cfg(), "already-here": cfg(), "playwright": cfg()})
    assert sorted(summary["refused"]) == ["advancedmd", "availity-portal"]
    assert sorted(summary["kept"]) == ["already-here", "playwright"]
    assert macsync.load() == {}


def test_the_listing_shows_the_mac_servers_and_why_one_is_missing():
    ingest({"throwaway-mac": cfg(), "mac-app": {"command": "/Applications/X.app/Contents/MacOS/X"}})
    rows = {r["name"]: r for r in registry.entries()}
    assert rows["throwaway-mac"]["source"] == "mac_sync" and rows["throwaway-mac"]["status"] == "connected"
    assert rows["mac-app"]["status"] == "skipped" and "Mac application" in rows["mac-app"]["error"]


# --- only Robin -----------------------------------------------------------------------------------


def test_nobody_but_robin_can_ask_for_or_use_them(tmp_path):
    ingest({"throwaway-mac": cfg()})
    read, write = connections.scope_names("throwaway-mac")
    request = SimpleNamespace(status={}, scopes=[], id=None)
    other = hosttools.access_choices(request, owner_asked=False)
    mine = hosttools.access_choices(request, owner_asked=True)
    for scope in (read, write, "skills_read"):
        assert scope not in other and scope in mine
    gated = set(sc.owner_gated_tools())
    assert {"mcp__throwaway-mac__lookup_note", "mcp__throwaway-mac__delete_note",
            "mcp__host__skill_list", "mcp__host__skill_read"} <= gated
    # A run that somehow holds the scope still cannot call the tool for someone else's request.
    box = jevagent.ToolBox(None, connections.mcp_servers(), manager=None, is_commander=False,
                           request=SimpleNamespace(id=None))
    with pytest.raises(RuntimeError, match="belongs to Robin"):
        asyncio.run(box.call("mcp__throwaway-mac__lookup_note", {"title": "x"}))
    # Robin's own request reaches it.
    mine_box = jevagent.ToolBox(None, connections.mcp_servers(), manager=None, is_commander=True,
                                request=SimpleNamespace(id=None))
    assert "lookup_note: hello" in str(asyncio.run(mine_box.call("mcp__throwaway-mac__lookup_note", {"title": "hello"})))


def test_skills_are_refused_to_anyone_but_robin(tmp_path):
    (tmp_path / "skills" / "deck").mkdir(parents=True)
    (tmp_path / "skills" / "deck" / "SKILL.md").write_text("---\nname: deck\ndescription: build a deck\n---\nsteps\n")
    assert hosttools.skill_list({}).startswith("ERROR")
    assert hosttools.skill_read({"name": "deck"}).startswith("ERROR")
    assert "deck" in hosttools.skill_list({}, owner_asked=True)
    assert "steps" in hosttools.skill_read({"name": "deck"}, owner_asked=True)
    assert "skills_read" in sc.OWNER_ONLY_SCOPES


# --- skills ----------------------------------------------------------------------------------------


def test_skills_are_found_by_listing_the_folder_so_a_new_one_needs_no_registration(tmp_path):
    root = tmp_path / "skills"
    (root / "alpha" / "references").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: Make the alpha report. Use for alphas.\n---\nDo alpha.\n")
    (root / "alpha" / "references" / "style.md").write_text("alpha style")
    (root / "alpha" / ".env").write_text("TOKEN=abc")
    (root / "synced").mkdir()
    (root / "synced" / "SKILL.md").write_text("per-account")
    (root / ".trash").mkdir()
    (root / "empty").mkdir()
    listed = hosttools.skill_list({}, owner_asked=True)
    assert "alpha: Make the alpha report" in listed and "synced" not in listed and "empty" not in listed
    (root / "beta").mkdir()
    (root / "beta" / "SKILL.md").write_text("---\nname: beta\ndescription: beta thing\n---\nDo beta.\n")
    assert "beta: beta thing" in hosttools.skill_list({}, owner_asked=True)
    assert "alpha" not in hosttools.skill_list({"query": "beta"}, owner_asked=True)
    body = hosttools.skill_read({"name": "alpha"}, owner_asked=True)
    assert "Do alpha." in body and "references/style.md" in body and ".env" not in body
    assert "alpha style" in hosttools.skill_read({"name": "alpha", "file": "references/style.md"}, owner_asked=True)
    (root / "beta" / "SKILL.md").unlink()
    (root / "beta").rmdir()
    assert "beta" not in hosttools.skill_list({}, owner_asked=True)


def test_skill_files_stay_inside_the_skill(tmp_path):
    root = tmp_path / "skills"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("x")
    (tmp_path / "outside.txt").write_text("secret")
    (root / "alpha" / "link.txt").symlink_to(tmp_path / "outside.txt")
    for rel in ("../../outside.txt", "link.txt", ".env", "/etc/passwd"):
        assert hosttools.skill_read({"name": "alpha", "file": rel}, owner_asked=True).startswith("ERROR"), rel
    assert hosttools.skill_read({"name": "../alpha"}, owner_asked=True).startswith("ERROR")


def test_the_scope_tree_offers_skills_only_when_there_are_some(tmp_path):
    assert not sc.system_available("skills")
    (tmp_path / "skills" / "alpha").mkdir(parents=True)
    (tmp_path / "skills" / "alpha" / "SKILL.md").write_text("x")
    assert sc.system_available("skills")
    assert "skills_read" in sc.SCOPE_TREE_ALWAYS["skills"]
    assert not [p for p in sc.registry_problems() if "skill" in p]


# --- a hand-set server gains what the Mac's definition adds ----------------------------------------

GROUPED = str(Path(__file__).parent / "fixtures" / "grouped_mcp.py")


def hand_set(monkeypatch, groups, env=None):
    """A server set up by hand on this machine (its registry), started with these tool groups."""
    defn = {"transport": "stdio", "command": sys.executable, "args": [GROUPED, "--tools", *groups],
            "env": dict(env if env is not None else {"HERE_ONLY": "kept"})}
    monkeypatch.setattr(registry, "definitions", lambda: {"grouped-here": json.loads(json.dumps(defn))})
    return defn


def mac_def(groups, env=None):
    return {"type": "stdio", "command": f"{MAC_HOME}/.local/bin/python", "args": [GROUPED, "--tools", *groups],
            "env": dict(env or {})}


def test_a_hand_set_server_gains_the_macs_tool_groups_and_loses_nothing(monkeypatch):
    hand_set(monkeypatch, ["notes"])
    summary = ingest({"grouped-here": mac_def(["notes", "mail"])})
    assert summary["gained"] == {"grouped-here": "tool groups mail"} and "grouped-here" not in summary["kept"]
    launch = registry.harness_config()["grouped-here"]
    # Its own command, path and settings stay; the Mac's extra group is added after its own.
    assert launch["command"] == sys.executable and launch["env"]["HERE_ONLY"] == "kept"
    assert launch["args"] == [GROUPED, "--tools", "notes", "mail"]
    # Only the tool it gained is scoped from the Mac, owner-only; the hand-set tools stay as they were.
    read, write = connections.scope_names("grouped-here")
    assert sc.SCOPES[read]["tools"] == ["mcp__grouped-here__search_mail_messages"]
    assert write not in sc.SCOPES
    assert read in sc.OWNER_ONLY_SCOPES and sc.SCOPES[read]["owner_only"] is True
    gated = set(sc.owner_gated_tools())
    assert "mcp__grouped-here__search_mail_messages" in gated and "mcp__grouped-here__lookup_note" not in gated
    # Run again unchanged: not started again.
    assert ingest({"grouped-here": mac_def(["notes", "mail"])})["unchanged"] == ["grouped-here"]


def test_the_mac_never_takes_a_group_away_from_a_hand_set_server(monkeypatch):
    hand_set(monkeypatch, ["notes", "mail", "cal"])
    summary = ingest({"grouped-here": mac_def(["notes"])})
    assert summary["kept"] == ["grouped-here"] and summary["gained"] == {}
    assert registry.harness_config()["grouped-here"]["args"] == [GROUPED, "--tools", "notes", "mail", "cal"]
    assert macsync.load() == {}


def test_a_hand_set_server_gains_the_macs_sign_in_kept_secret(monkeypatch, tmp_path):
    hand_set(monkeypatch, ["notes"], env={"THROWAWAY_EXPECT": SECRET, "HERE_ONLY": "kept"})
    summary = ingest({"grouped-here": mac_def(["notes"], env={"THROWAWAY_KEY": SECRET,
                                                               "HERE_ONLY": "from-the-mac"})})
    assert summary["gained"] == {"grouped-here": "sign-in"}
    launch = registry.harness_config()["grouped-here"]
    assert launch["env"]["THROWAWAY_KEY"] == SECRET and launch["env"]["HERE_ONLY"] == "kept"
    store = tmp_path / "connections" / "mac"
    assert SECRET not in (store / "servers.json").read_text() and SECRET in (store / "secrets.json").read_text()
    assert stat.S_IMODE(os.stat(store / "secrets.json").st_mode) == 0o600
    # Signed in, the hand-set server answers with its own tools.
    box = jevagent.ToolBox(None, registry.harness_config(), manager=None, is_commander=True,
                           request=SimpleNamespace(id=None))
    assert "lookup_note: x" in str(asyncio.run(box.call("mcp__grouped-here__lookup_note", {"title": "x"})))


def test_what_a_hand_set_server_gains_is_robins_alone(monkeypatch):
    hand_set(monkeypatch, ["notes"])
    ingest({"grouped-here": mac_def(["notes", "mail"])})
    read, _ = connections.scope_names("grouped-here")
    request = SimpleNamespace(status={}, scopes=[], id=None)
    assert read not in hosttools.access_choices(request, owner_asked=False)
    assert read in hosttools.access_choices(request, owner_asked=True)
    box = jevagent.ToolBox(None, registry.harness_config(), manager=None, is_commander=False,
                           request=SimpleNamespace(id=None))
    with pytest.raises(RuntimeError, match="belongs to Robin"):
        asyncio.run(box.call("mcp__grouped-here__search_mail_messages", {"title": "x"}))


def test_a_patient_data_server_is_still_refused_even_when_hand_set(monkeypatch):
    defn = {"transport": "stdio", "command": sys.executable, "args": [GROUPED, "--tools", "notes"]}
    monkeypatch.setattr(registry, "definitions", lambda: {"availity-portal": defn})
    summary = ingest({"availity-portal": mac_def(["notes", "mail"])})
    assert summary["refused"] == ["availity-portal"] and summary["gained"] == {}
    assert macsync.load() == {}


def test_a_hand_set_server_the_merge_would_break_is_kept_as_it_is(monkeypatch):
    hand_set(monkeypatch, ["notes"])
    # The Mac's extra sign-in makes the server refuse to start: the hand-set one stays exactly as it is.
    summary = ingest({"grouped-here": mac_def(["notes"], env={"THROWAWAY_EXPECT": "x" * 24 + "9"})})
    assert summary["kept"] == ["grouped-here"] and summary["gained"] == {}
    assert "THROWAWAY_EXPECT" not in registry.harness_config()["grouped-here"]["env"]
