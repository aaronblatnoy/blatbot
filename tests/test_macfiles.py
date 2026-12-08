"""Blatbot reading Aaron's Mac files (Aaron, 2026-12-07: "pls fix" after "No. I can't browse your Mac's file
system"). Read-only; secrets and anything that may hold patient data are refused on the Mac side. No network."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from inkbox_claude.gate import ccsend, hosttools, macfiles


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / "Desktop").mkdir(parents=True)
    (h / "Desktop" / "notes.md").write_text("Pick up the deck from Cole.\nCall Doug about RBC.")
    (h / "Downloads").mkdir()
    (h / "Downloads" / "fax_patient_intake.pdf").write_text("x")
    (h / "Downloads" / "Q3 plan.txt").write_text("plan")
    (h / "orlando-derm").mkdir()
    (h / "orlando-derm" / "README.md").write_text("phi")
    (h / ".ssh").mkdir()
    (h / ".ssh" / "id_ed25519").write_text("key")
    (h / "proj").mkdir()
    (h / "proj" / ".env").write_text("SECRET=1")
    (h / "proj" / "app.py").write_text("print('hi')")
    (h / "Library").mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def test_read_list_and_find_work_inside_home(home):
    out = macfiles.handle({"op": "read", "args": {"path": "~/Desktop/notes.md"}})
    assert out["ok"] and "Call Doug about RBC." in out["text"] and out["text"].startswith("~/Desktop/notes.md")
    listed = macfiles.handle({"op": "list", "args": {"path": "~/Downloads"}})
    assert listed["ok"] and "Q3 plan.txt" in listed["text"]
    assert "fax_patient_intake" not in listed["text"] and "1 item(s) not listed" in listed["text"]
    top = macfiles.handle({"op": "list", "args": {}})["text"]
    assert "Desktop/" in top and "orlando-derm" not in top and "Library" not in top and ".ssh" not in top


@pytest.mark.parametrize("path,why", [
    ("~/orlando-derm/README.md", "patient data"),
    ("~/Downloads/fax_patient_intake.pdf", "patient data"),
    ("~/.ssh/id_ed25519", "hidden settings folder"),
    ("~/proj/.env", "secret"),
    ("~/Library", "Library"),
    ("/etc/hosts", "outside your home folder"),
])
def test_secrets_patient_data_and_outside_home_are_refused(home, path, why):
    out = macfiles.handle({"op": "read", "args": {"path": path}})
    assert not out["ok"] and why in out["reason"] and "Not opened" in out["reason"]


def test_find_by_name_never_shows_refused_matches(home, monkeypatch):
    monkeypatch.setattr(macfiles.shutil, "which", lambda name: None)   # no Spotlight: the bounded walk
    out = macfiles.handle({"op": "find", "args": {"query": "plan"}})
    assert out["ok"] and "~/Downloads/Q3 plan.txt" in out["text"]
    out = macfiles.handle({"op": "find", "args": {"query": "intake"}})
    assert "fax_patient_intake" not in out["text"]


def test_the_deny_file_adds_more(home):
    d = home / ".local" / "share" / "blatbot-ccsend"
    d.mkdir(parents=True)
    (d / "deny.txt").write_text("proj\n")
    assert "do-not-share" in macfiles.handle({"op": "read", "args": {"path": "~/proj/app.py"}})["reason"]


def test_a_request_rides_the_mac_link_and_comes_back_whole(tmp_path, monkeypatch, home):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    ccsend.heartbeat_file().parent.mkdir(parents=True, exist_ok=True)
    ccsend.heartbeat_file().touch()

    def fake_mac():
        # what serve + the Mac's client do: claim the pending request, answer it with macfiles.handle
        for _ in range(200):
            for p in ccsend._qdir("pending").glob("*.json"):
                req = json.loads(p.read_text())
                p.unlink()
                res = macfiles.handle(req)
                ccsend._write_json(ccsend._qdir("results") / f"{req['id']}.json", res)
                return
            threading.Event().wait(0.02)

    t = threading.Thread(target=fake_mac)
    t.start()
    text = macfiles.report({"action": "read", "path": "Desktop/notes.md"})
    t.join()
    assert "Pick up the deck from Cole." in text


def test_mac_not_connected_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state2"))
    assert "not connected" in macfiles.report({"action": "list"})


def test_only_the_commander_and_only_where_switched_on(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    assert asyncio.run(hosttools.mac_files({"action": "list"}, False)) == hosttools.MAC_FILES_REFUSAL
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "0")
    assert "not switched on" in asyncio.run(hosttools.mac_files({"action": "list"}, True))
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_FILES_ENABLED", "0")
    assert not hosttools.mac_files_enabled()


def test_the_scope_is_owner_only_explicit_and_read():
    from inkbox_claude.gate import scopes
    assert "mac_files_read" in scopes.OWNER_ONLY_SCOPES and "mac_files_read" in scopes.EXPLICIT_ONLY_SCOPES
    assert scopes.SCOPES["mac_files_read"]["tools"] == ["mcp__host__mac_files"]
