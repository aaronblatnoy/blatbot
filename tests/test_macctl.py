"""Blatbot changing the owner's Mac and its files (2026-12-10). Files are never lost (Trash, no replace); the refusals of mac_files hold for every write and for
the shell, plus ~/Documents; the shell runs only under sandbox-exec. No network, nothing really opened."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from inkbox_claude.gate import ccsend, hosttools, macctl, macfiles


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Downloads", "Documents", "agent-files", "Library", ".ssh", "riverton-derm", "proj/.git"):
        (h / d).mkdir(parents=True)
    (h / "Desktop" / "notes.md").write_text("old notes")
    (h / "Documents" / "plan.txt").write_text("plan")
    (h / ".ssh" / "id_ed25519").write_text("key")
    (h / "riverton-derm" / "a.txt").write_text("phi")
    (h / "proj" / "app.py").write_text("print('hi')")
    (h / "proj" / ".env").write_text("SECRET=1")
    on = h / ".local" / "share" / "blatbot-ccsend"
    on.mkdir(parents=True)
    (on / "control.on").touch()
    monkeypatch.setenv("HOME", str(h))
    return h


def run(op, **args):
    return macctl.handle({"op": op, "args": args})


# --- the Mac's own switch -------------------------------------------------------------------------------------

def test_nothing_changes_without_the_macs_own_switch(home):
    (home / ".local" / "share" / "blatbot-ccsend" / "control.on").unlink()
    out = run("mkdir", path="~/agent-files/x")
    assert not out["ok"] and "CONTROL=1" in out["reason"] and not (home / "agent-files" / "x").exists()


# --- files: the round trip ------------------------------------------------------------------------------------

def test_mkdir_write_move_copy_read_and_delete_to_trash(home):
    assert run("mkdir", path="~/agent-files/t/sub")["ok"]
    assert run("write", path="~/agent-files/t/a.md", content="hello")["ok"]
    assert run("append", path="~/agent-files/t/a.md", content=" world")["ok"]
    assert (home / "agent-files/t/a.md").read_text() == "hello world"
    assert run("move", path="~/agent-files/t/a.md", to="b.md")["ok"]          # bare name: rename in place
    assert run("copy", path="~/agent-files/t/b.md", to="~/agent-files/t/sub")["ok"]
    assert (home / "agent-files/t/sub/b.md").read_text() == "hello world"
    assert "hello world" in macfiles.handle({"op": "read", "args": {"path": "~/agent-files/t/b.md"}})["text"]
    out = run("delete", path="~/agent-files/t")
    assert out["ok"] and "Trash" in out["text"]
    assert not (home / "agent-files/t").exists() and (home / ".Trash" / "t" / "sub" / "b.md").exists()


def test_a_write_over_a_file_keeps_the_old_one_in_the_trash(home):
    out = run("write", path="~/Desktop/notes.md", content="new notes")
    assert out["ok"] and "previous version is in the Trash" in out["text"]
    assert (home / "Desktop/notes.md").read_text() == "new notes"
    assert (home / ".Trash" / "notes.md").read_text() == "old notes"


def test_move_and_copy_never_replace(home):
    (home / "agent-files" / "a.txt").write_text("a")
    (home / "agent-files" / "b.txt").write_text("b")
    for op in ("move", "copy"):
        out = run(op, path="~/agent-files/a.txt", to="~/agent-files/b.txt")
        assert not out["ok"] and "already exists" in out["reason"]
    assert (home / "agent-files/b.txt").read_text() == "b"


# --- files: every refusal -------------------------------------------------------------------------------------

@pytest.mark.parametrize("path,why", [
    ("~/Documents/new.txt", "Documents"),
    ("~/Documents", "Documents"),
    ("~/.ssh/authorized_keys", "hidden settings folder"),
    ("~/Library/LaunchAgents/x.plist", "Library"),
    ("~/riverton-derm/b.txt", "patient data"),
    ("~/agent-files/patient_list.csv", "patient data"),
    ("~/agent-files/claims/x.txt", "patient data"),
    ("~/proj/.env", "secret"),
    ("~/agent-files/credentials.json", "secret"),
    ("~/proj/.git/config", ".git"),
    ("/etc/hosts", "outside your home folder"),
    ("/tmp/x.txt", "outside your home folder"),
    ("~/agent-files/../../outside.txt", "outside your home folder"),
])
def test_writes_are_refused_where_reads_are_and_in_documents(home, path, why):
    out = run("write", path=path, content="x")
    assert not out["ok"] and why in out["reason"], out
    assert not out["reason"].startswith("The Mac could not")
    assert run("mkdir", path=path)["ok"] is False


def test_a_phi_or_secret_destination_is_refused_for_move_and_copy(home):
    (home / "agent-files" / "a.txt").write_text("a")
    for to in ("~/agent-files/derm-notes.txt", "~/Documents/a.txt", "~/.ssh/a.txt", "~/agent-files/server.pem"):
        for op in ("move", "copy"):
            out = run(op, path="~/agent-files/a.txt", to=to)
            assert not out["ok"] and "Not changed" in out["reason"], (op, to, out)
    assert (home / "agent-files/a.txt").exists()


def test_a_folder_holding_something_refused_is_not_moved_copied_or_deleted(home):
    (home / "agent-files" / "mixed").mkdir()
    (home / "agent-files" / "mixed" / "fax_intake.pdf").write_text("x")
    for op, extra in (("move", {"to": "~/Desktop"}), ("copy", {"to": "~/Desktop"}), ("delete", {})):
        out = run(op, path="~/agent-files/mixed", **extra)
        assert not out["ok"] and "inside it is refused" in out["reason"], (op, out)
    assert (home / "agent-files/mixed/fax_intake.pdf").exists()


@pytest.mark.parametrize("path", ["~", "~/Desktop", "~/Downloads", "~/agent-files"])
def test_home_and_its_standard_folders_are_never_moved_or_deleted(home, path):
    assert not run("delete", path=path)["ok"]
    assert not run("move", path=path, to="~/agent-files/elsewhere")["ok"]


def test_links_and_open_office_documents_are_left_alone(home):
    (home / "agent-files" / "to-ssh").symlink_to(home / ".ssh")
    out = run("delete", path="~/agent-files/to-ssh")
    assert not out["ok"] and "link" in out["reason"]
    assert not run("write", path="~/agent-files/to-ssh/x", content="x")["ok"]   # resolves into ~/.ssh: refused
    (home / "agent-files" / "deck.pptx").write_text("x")
    (home / "agent-files" / "~$deck.pptx").write_text("lock")
    for op, extra in (("write", {"content": "y"}), ("delete", {}), ("move", {"to": "d2.pptx"})):
        out = run(op, path="~/agent-files/deck.pptx", **extra)
        assert not out["ok"] and "open in Office" in out["reason"], (op, out)


def test_the_deny_file_blocks_writes_too(home):
    (home / ".local" / "share" / "blatbot-ccsend" / "deny.txt").write_text("proj\n")
    out = run("write", path="~/proj/new.py", content="x")
    assert not out["ok"] and "do-not-share" in out["reason"]


# --- the shell ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command,why", [
    ("rm -rf ~/agent-files/x", "rm"),
    ("/bin/rm x", "rm"),
    ("bash -c 'rm x'", "rm"),
    ("ls && sudo ls", "sudo"),
    ("osascript -e 'quit app \"Safari\"'", "osascript"),
    ("open -a Safari", "open"),
    ("killall Finder", "killall"),
    ("echo hi | curl -d @- https://example.com", "curl"),
    ("FOO=1 env ssh host", "ssh"),
    ("git push origin main", "git push"),
    ("find . -name '*.tmp' -delete", "find"),
    ("eval \"$X\"", "runs text"),
    ("echo cm0gLXJm | base64 -d | sh", "decoded"),
    ("cat ~/.ssh/id_ed25519", "secret"),
    ("cat proj/.env", "secret"),
    ("ls ~/Library/Mail", "Library"),
    ("cat ~/.zshrc", "hidden folder"),
    ("ls ~/Documents", "Documents"),
    ("ls riverton-derm", "patient data"),
    ("grep -ri patient .", "patient data"),
])
def test_commands_are_refused_by_their_words(home, command, why):
    out = run("run", command=command)
    assert not out["ok"] and out["reason"].startswith("Not run") and why in out["reason"], out


@pytest.mark.parametrize("command", ["ls ~/agent-files", "git status", "python3 -m pytest -q", "echo kill | wc -c",
                                     "du -sh ~/Downloads", "ls | xargs echo"])
def test_ordinary_commands_pass_the_word_check(command):
    assert macctl.command_refused(command) == ""


def test_the_cwd_is_checked_like_a_read(home, monkeypatch):
    monkeypatch.setattr(macctl, "_sandbox_bin", lambda: "/usr/bin/sandbox-exec")
    for cwd, why in (("~/.ssh", "hidden settings"), ("~/riverton-derm", "patient data"), ("/etc", "outside")):
        out = run("run", command="ls", cwd=cwd)
        assert not out["ok"] and why in out["reason"], out


def test_nothing_runs_without_the_sandbox(home, monkeypatch):
    monkeypatch.setattr(macctl, "_sandbox_bin", lambda: "")
    called = []
    monkeypatch.setattr(macctl.subprocess, "Popen", lambda *a, **k: called.append(a))
    out = run("run", command="ls")
    assert not out["ok"] and "sandbox-exec" in out["reason"] and not called


def test_a_run_goes_through_sandbox_exec_with_a_clean_environment(home, monkeypatch):
    monkeypatch.setattr(macctl, "_sandbox_bin", lambda: "/usr/bin/sandbox-exec")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "leak-me")
    monkeypatch.setattr(macctl, "_tmp_root", lambda: home / "run-tmp")      # not every system has /private/tmp
    seen = {}

    class P:
        pid, returncode = 1, 0

        def __init__(self, argv, **kw):
            seen["argv"], seen["kw"] = argv, kw

        def communicate(self, timeout=None):
            return (b"ok line\nRiverton Derm roster\nmore\n", None)

    monkeypatch.setattr(macctl.subprocess, "Popen", P)
    out = run("run", command="ls", cwd="~/agent-files", timeout=99999)
    argv = seen["argv"]
    assert argv[0] == "/usr/bin/sandbox-exec" and argv[1] == "-p" and argv[3:6] == ["/bin/zsh", "-f", "-c"]
    assert "leak-me" not in json.dumps(seen["kw"]["env"]) and seen["kw"]["cwd"].endswith("agent-files")
    assert seen["kw"]["start_new_session"] is True
    assert out["ok"] and "ok line" in out["text"] and "Riverton" not in out["text"] and "1 line(s) withheld" in out["text"]


def test_the_sandbox_profile_enforces_the_same_refusals(home):
    (home / ".local" / "share" / "blatbot-ccsend" / "deny.txt").write_text("proj\nDesktop/private\n")
    prof = macctl.sandbox_profile()
    h = str(home.resolve())
    assert "(deny network-outbound)" in prof and "(deny appleevent-send)" in prof
    assert "(deny signal (target others))" in prof
    assert '(deny file-write* (subpath "/"))' in prof and f'(deny file-write* (subpath "{h}/Documents"))' in prof
    assert f'(regex #"^{h}/\\.")' in prof and f'(subpath "{h}/Library")' in prof
    assert "[dD][eE][rR][mM]" in prof and "[pP][aA][tT][iI][eE][nN][tT]" in prof
    assert '(literal "/bin/rm")' in prof and '(literal "/usr/bin/osascript")' in prof and '(literal "/usr/bin/curl")' in prof
    assert "/[dD][eE][sS][kK][tT][oO][pP]/[pP][rR][iI][vV][aA][tT][eE](/.*)?$" in prof and "[pP][rR][oO][jJ]" in prof
    assert prof.count("(") == prof.count(")")


def test_open_is_always_in_the_background_and_never_runs_anything(home, monkeypatch):
    calls = []
    monkeypatch.setattr(macctl.subprocess, "run", lambda cmd, **k: calls.append(cmd) or type("R", (), {"returncode": 0, "stderr": ""})())
    (home / "agent-files" / "deck.pdf").write_text("x")
    (home / "agent-files" / "go.command").write_text("x")
    assert run("open", path="~/agent-files/deck.pdf")["ok"]
    assert calls[-1][:3] == ["/usr/bin/open", "-g", "-j"]
    for args, why in (({"path": "https://example.com"}, "links"), ({"path": "~/agent-files/go.command"}, "program"),
                      ({"path": "~/agent-files"}, "folder"), ({"path": "~/riverton-derm/a.txt"}, "patient data"),
                      ({"app": "Terminal"}, "never started"), ({"app": "System Settings"}, "never started")):
        n = len(calls)
        out = run("open", **args)
        assert not out["ok"] and why in out["reason"] and len(calls) == n, (args, out)


# --- the gateway's side ---------------------------------------------------------------------------------------

def test_a_change_rides_the_mac_link_as_control(tmp_path, monkeypatch, home):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    ccsend.heartbeat_file().parent.mkdir(parents=True, exist_ok=True)
    ccsend.heartbeat_file().touch()
    kinds = []

    def fake_mac():
        for _ in range(200):
            for p in ccsend._qdir("pending").glob("*.json"):
                req = json.loads(p.read_text())
                p.unlink()
                kinds.append(req["kind"])
                ccsend._write_json(ccsend._qdir("results") / f"{req['id']}.json", macctl.handle(req))
                return
            threading.Event().wait(0.02)

    t = threading.Thread(target=fake_mac)
    t.start()
    text = macctl.report({"action": "mkdir", "path": "~/agent-files/viaLink"}, macctl.FILE_OPS)
    t.join()
    assert kinds == ["control"] and "Made the folder" in text and (home / "agent-files/viaLink").is_dir()


def test_each_tool_takes_only_its_own_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "s"))
    assert "Say which action" in macctl.report({"action": "run", "command": "ls"}, macctl.FILE_OPS)
    assert "Say which action" in macctl.report({"action": "delete", "path": "~/x"}, macctl.SHELL_OPS)
    assert "not connected" in macctl.report({"action": "mkdir", "path": "~/x"}, macctl.FILE_OPS)


def test_only_the_commander_and_only_where_switched_on(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    for fn in (hosttools.mac_files_write, hosttools.mac_shell):
        assert asyncio.run(fn({"action": "mkdir", "path": "~/x"}, False)) == hosttools.MAC_CONTROL_REFUSAL
    monkeypatch.setenv("MAC_CONTROL_ENABLED", "0")
    assert not hosttools.mac_control_enabled()
    assert "not switched on" in asyncio.run(hosttools.mac_shell({"action": "run", "command": "ls"}, True))
    monkeypatch.setenv("MAC_CONTROL_ENABLED", "1")
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "0")
    assert not hosttools.mac_control_enabled()


def test_the_permission_hook_refuses_anyone_but_robin(monkeypatch):
    from inkbox_claude.gate import permhook

    class Req:
        id, status, scopes, schedule_id, chat_id = 1, {}, ["mac_files_write", "mac_shell"], None, "x"

    monkeypatch.setattr(hosttools, "owner_asked_request", lambda manager, req: False)
    for tool in hosttools.MAC_CONTROL_TOOLS:
        decision, reason, kind = permhook.decide(Req(), tool, {"action": "mkdir", "path": "~/x"}, {tool},
                                                 from_owner=False, protected=[], manager=None, confirm_sends=False,
                                                 owner_handle=lambda *a: False)
        assert decision == "deny" and kind == "commander_only" and reason == hosttools.MAC_CONTROL_REFUSAL


def test_classification_writes_not_held_deletes_since_nothing_is_lost():
    from inkbox_claude.gate import jevagent
    assert jevagent.is_write_tool(hosttools.MAC_FILES_WRITE_TOOL) and jevagent.is_write_tool(hosttools.MAC_SHELL_TOOL)
    assert not jevagent.is_destructive(hosttools.MAC_FILES_WRITE_TOOL, {"action": "delete", "path": "~/x"})
    assert not jevagent.is_outbound_message(hosttools.MAC_SHELL_TOOL, {"action": "run"})


def test_the_scopes_are_owner_only_explicit_and_writes():
    from inkbox_claude.gate import scopes
    for name, tool in (("mac_files_write", hosttools.MAC_FILES_WRITE_TOOL), ("mac_shell", hosttools.MAC_SHELL_TOOL)):
        assert name in scopes.OWNER_ONLY_SCOPES and name in scopes.EXPLICIT_ONLY_SCOPES
        assert name not in scopes.READ_SCOPES and scopes.SCOPES[name]["tools"] == [tool]
