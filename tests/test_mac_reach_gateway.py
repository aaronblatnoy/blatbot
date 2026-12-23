"""A command on the owner's Mac asks by how far it can really reach (gate/macreach.py): one that only looks is a read,
one that builds in the folder its task made is a write in the assistant's own workspace, anything wider is a hard
write. No Mac and no model here: the link's answers are made up."""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import carry, ccsend, heldcall, hosttools, macctl, macfiles, macreach, permhook, toolclass, toolseed
from inkbox_claude.gate.store import Store

SHELL = hosttools.MAC_SHELL_TOOL
FILES = hosttools.MAC_FILES_WRITE_TOOL
OWNER = "owner"
MADE = {"path": "agent-files/letter", "dev": 1, "ino": 77}


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "gate.db"))


@pytest.fixture
def mac(monkeypatch):
    """A Mac on the link that knows the levels, and what was sent to it."""
    box = SimpleNamespace(says={"control": {"reaches": ["look", "folder", "home"], "home": "/Volumes/sam"}}, sent=[], answers={})
    monkeypatch.setattr(ccsend, "mac_says", lambda: box.says)

    def request(op, args, wait_s=0, *, kind="files", extra=None, offline=""):
        box.sent.append((op, args))
        got = box.answers.get(op)
        if callable(got):
            return got(args)
        return got or {"ok": True, "text": "Ran", "reach": args.get("reach")}
    monkeypatch.setattr(macfiles, "request", request)
    return box


def manager_of(store, *, owner=True):
    return SimpleNamespace(store=store, _asked_by_owner=lambda r: owner, task_picker=None)


def a_request(store, task_id=None, **status):
    a_request.n += 1
    task_id = task_id or store.create_task(f"Letter {a_request.n}")["id"]
    r = store.create_request(chat_id=OWNER, sender="+15550001111", sender_name="Robin", mode="telegram", subject="",
                             original_message=f"draft letter {a_request.n} as a Word file", summary="Draft the letter",
                             scopes=["mac_shell", "mac_files_write"], prompt="p", state="executing", task_id=task_id)
    for k, v in status.items():
        store.put_status(r.id, k, v)
    return store.get_request(r.id)


a_request.n = 0


def decide(store, req, args, *, tool=SHELL, owner=True):
    return permhook.decide(req, tool, args, {SHELL, FILES}, from_owner=owner, protected=[], manager=manager_of(store, owner=owner),
                           confirm_sends=False, owner_handle=lambda *a: False)


def run_args(command, cwd=None, **kw):
    return {"action": "run", "command": command, **({"cwd": cwd} if cwd else {}), **kw}


LOOKS = run_args("python3 -c \"import docx\"; which soffice pdftoppm; ls /Applications | grep -i word; ls ~/agent-files | head -50")
BUILDS = run_args("python3 build.py && soffice -env:UserInstallation=file://$PWD/lo --headless --convert-to pdf *DRAFT.docx; ls -la; "
                  "pdftotext -layout *DRAFT.pdf - | grep -n -E '\\[|Page'", "~/agent-files/letter", timeout=180)


# --- the two calls that used to bring a card each ---------------------------------------------------------------

def test_a_look_never_asks(store, mac):
    req = a_request(store)
    assert decide(store, req, LOOKS) == ("allow", "", "")
    asyncio.run(hosttools.mac_shell(LOOKS, True, manager_of(store), req)) if hosttools.mac_control_enabled() else \
        macreach.shell(LOOKS, manager_of(store), req)
    op, sent = mac.sent[-1]
    assert op == "run_in" and sent["reach"] == "look" and sent["command"] == LOOKS["command"]


def test_building_in_the_folder_the_task_made_never_asks(store, mac):
    req = a_request(store)
    m = manager_of(store)
    mac.answers["write"] = {"ok": True, "text": "Wrote it.", "made": MADE}
    assert decide(store, req, {"action": "write", "path": "~/agent-files/letter/build.py", "content": "x"}, tool=FILES)[0] == "allow"
    macreach.files({"action": "write", "path": "~/agent-files/letter/build.py", "content": "x"}, m, req)
    req = store.get_request(req.id)
    assert decide(store, req, BUILDS) == ("allow", "", "")
    macreach.shell(BUILDS, m, req)
    op, sent = mac.sent[-1]
    assert op == "run_in" and sent["reach"] == "folder" and sent["folder"] == MADE


def test_the_folder_counts_for_the_whole_task_and_no_other(store, mac):
    task = store.create_task("Draft the letter")["id"]
    first = a_request(store, task, **{macreach.KEY: [{**MADE, "at": time.time()}]})
    later, other = a_request(store, task), a_request(store, store.create_task("Something else")["id"])
    assert first.id != later.id
    for req, level in ((later, "folder"), (other, "look")):
        assert macreach.effective(req, SHELL, BUILDS, manager_of(store))["reach"] == level


# --- what still asks ----------------------------------------------------------------------------------------------

def test_the_widest_level_asks(store, mac):
    got = decide(store, a_request(store), run_args("mv ~/Desktop/a ~/Desktop/b", reach="home", what="Rename the folder"))
    assert got[0] == "defer" and got[2] == "destructive"


@pytest.mark.parametrize("says", [{}, {"control": {}}, {"control": {"reaches": ["home"]}}, {"control": None}])
@pytest.mark.parametrize("args", [LOOKS, BUILDS, {**LOOKS, "reach": "look"}, {**LOOKS, "reach": "folder"}])
def test_every_command_is_held_when_the_mac_does_not_know_the_levels(store, mac, says, args):
    mac.says = says
    req = a_request(store, **{macreach.KEY: [{**MADE, "at": 1.0}]})
    assert decide(store, req, args)[0] == "defer"
    said = macreach.shell(args, manager_of(store), req)
    assert "waits for" in said and mac.sent == []


def test_a_mac_that_changed_since_the_check_never_runs_it_wide(store, mac):
    """Allowed as a look, then the older copy is on the link when it is sent: nothing is sent."""
    req = a_request(store)
    assert decide(store, req, LOOKS)[0] == "allow"
    mac.says = {}
    macreach.shell(LOOKS, manager_of(store), req)
    assert mac.sent == []


def test_a_held_command_runs_as_before_on_an_older_mac_once_he_says_yes(store, mac):
    mac.says = {}
    req = a_request(store, deferred={"id": "t1", "name": SHELL, "input": LOOKS, "kind": "destructive"},
                    deferred_decision={"id": "t1", "allow": True})
    macreach.shell(LOOKS, manager_of(store), req)
    assert mac.sent[-1][0] == "run" and "reach" not in mac.sent[-1][1]
    mac.sent.clear()
    macreach.shell({**LOOKS, "command": "ls"}, manager_of(store), req)       # not the call he approved
    assert mac.sent == []


def test_an_answer_that_does_not_confirm_the_level_is_said(store, mac):
    mac.answers["run_in"] = {"ok": True, "text": "Ran"}
    assert "did not confirm" in macreach.shell(LOOKS, manager_of(store), a_request(store))


@pytest.mark.parametrize("status", [{"suggestion_id": 4}, {"followup_id": 3}])
def test_other_kinds_of_run_look_freely_and_ask_to_write(store, mac, status):
    req = a_request(store, **status, **{macreach.KEY: [{**MADE, "at": 1.0}]})
    assert decide(store, req, LOOKS)[0] == "allow"
    assert decide(store, req, BUILDS)[0] == "defer"
    assert decide(store, req, {"action": "open", "path": "~/a.pdf"})[0] == "defer"


def test_someone_elses_request_is_refused_as_before(store, mac):
    for args in (LOOKS, BUILDS, {"action": "open", "app": "Preview"}):
        assert decide(store, a_request(store), args, owner=False)[0] == "deny"


def test_opening_something_in_his_own_task_does_not_ask(store, mac):
    assert decide(store, a_request(store), {"action": "open", "path": "~/agent-files/letter/a.pdf"})[0] == "allow"


def test_the_run_cannot_name_a_narrower_level_than_it_gets(store, mac):
    """`reach` from the run counts only as "home"; anything else is worked out here."""
    req = a_request(store)
    for said in ("folder", "look", "all", "HOME "):
        got = macreach.effective(req, SHELL, {**LOOKS, "reach": said}, manager_of(store))["reach"]
        assert got == ("home" if said.strip().lower() == "home" else "look")


# --- which folder -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cwd,command,own", [
    ("~/agent-files/letter", "ls", True), ("~/agent-files/letter/sub", "ls", True), ("/Volumes/sam/agent-files/letter", "ls", True),
    (None, "cd ~/agent-files/letter && python3 build.py", True), ("~/agent-files", "cd letter; make", True),
    (None, "cd \"~/agent-files/letter\" && ls", True), ("agent-files/letter", "ls", True),
    ("~/agent-files/letter2", "ls", False), ("~/agent-files/letter/../other", "ls", False), ("~", "ls ~/agent-files/letter", False),
    ("/Volumes/other/agent-files/letter", "ls", False), ("~/agent-files", "ls", False), (None, "ls; cd ~/agent-files/letter", False),
])
def test_the_folder_a_command_works_in(mac, cwd, command, own):
    assert bool(macreach.folder_for(run_args(command, cwd), [MADE])) is own


def test_a_folder_something_else_was_moved_into_is_no_longer_the_tasks_own(store, mac):
    req = a_request(store)
    m = manager_of(store)
    mac.answers.update(mkdir={"ok": True, "text": "Made", "made": MADE},
                       move=lambda a: {"ok": True, "text": "Moved", "moved": {"from": a["path"], "to": a["to"]}})
    macreach.files({"action": "mkdir", "path": "~/agent-files/letter"}, m, req)
    macreach.files({"action": "move", "path": "agent-files/letter/a", "to": "agent-files/letter/b"}, m, req)
    assert [f["path"] for f in macreach.folders(m, req)] == ["agent-files/letter"]
    macreach.files({"action": "move", "path": "Desktop/Photos", "to": "agent-files/letter/Photos"}, m, req)
    assert macreach.folders(m, req) == []
    assert macreach.effective(req, SHELL, BUILDS, m)["reach"] == "look"


def test_the_folders_outlive_the_runs_final_status(store, mac):
    req = a_request(store, **{macreach.KEY: [{**MADE, "at": 1.0}]})
    out = {"ok": True}
    macreach.keep(manager_of(store), req, out)
    assert out[macreach.KEY][0]["path"] == MADE["path"]


# --- one yes covers the request's later commands at the widest level ------------------------------------------------

def test_his_yes_on_a_wide_command_covers_the_next_ones(store, mac):
    first = run_args("mv ~/proj/a ~/proj/b", reach="home", what="Rename the folder")
    req = a_request(store, deferred={"id": "t1", "name": SHELL, "input": first, "kind": "destructive"})
    m = manager_of(store)
    following = run_args("mv ~/proj/c ~/proj/d", reach="home")
    assert decide(store, req, following)[0] == "defer"
    from inkbox_claude.instance import OWNER_FIRST
    carry.on_decision(m, req, "yes", OWNER_FIRST)
    req = store.get_request(req.id)
    assert decide(store, req, following) == ("allow", "", "carry")          # after carry.confirm's one judgment
    assert decide(store, req, run_args("wrangler deploy", reach="home"))[2] != "carry"     # its words always ask
    assert decide(store, a_request(store), following)[0] == "defer"          # another request asks for itself
    carry.on_decision(m, req, "no", OWNER_FIRST)
    assert decide(store, store.get_request(req.id), following)[0] == "defer"


def test_a_yes_on_something_narrower_covers_nothing_wider(store, mac):
    mac_folder = {macreach.KEY: [{**MADE, "at": 1.0}]}
    req = a_request(store, suggestion_id=4, deferred={"id": "t1", "name": SHELL, "input": BUILDS, "kind": "destructive"}, **mac_folder)
    from inkbox_claude.instance import OWNER_FIRST
    carry.on_decision(manager_of(store), req, "yes", OWNER_FIRST)
    assert decide(store, store.get_request(req.id), run_args("mv ~/a ~/b", reach="home"))[2] == "destructive"


# --- the table row -------------------------------------------------------------------------------------------------

def test_the_row_is_a_hard_write_unless_the_level_is_on_the_call():
    row = toolseed.propose(SHELL)
    assert row["cls"] == "hard_write" and toolclass.rule_problems(row["rules"]) == []
    for args, cls in (({}, "hard_write"), (LOOKS, "hard_write"), ({**LOOKS, "reach": "home"}, "hard_write"),
                      ({**LOOKS, "reach": "look"}, "read"), ({**LOOKS, "reach": "folder"}, "write"),
                      ({"action": "open", "path": "~/x"}, "write")):
        assert toolclass.class_of(SHELL, args).cls == cls, args


# --- the heartbeat ------------------------------------------------------------------------------------------------

def test_what_an_older_copy_leaves_unsaid_is_not_remembered(tmp_path, monkeypatch):
    hb = tmp_path / "mac.alive"
    monkeypatch.setattr(ccsend, "heartbeat_file", lambda: hb)
    assert ccsend.mac_says() == {}
    hb.write_text(json.dumps({"control": {"reaches": ["look", "folder", "home"]}}))
    assert ccsend.mac_says()["control"]["reaches"]
    os.utime(hb, (time.time() - 3600,) * 2)
    assert ccsend.mac_says() == {}                          # not connected
    hb.write_text("")
    assert ccsend.mac_says() == {}


def test_the_mac_claims_the_levels_only_when_it_can_hold_them(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(macctl, "_sandbox_bin", lambda: "/usr/bin/sandbox-exec")
    assert macctl.knows() == {}                             # changes are not switched on on this Mac
    d = tmp_path / ".local/share/blatbot-ccsend"
    d.mkdir(parents=True)
    (d / "control.on").touch()
    assert macctl.knows()["reaches"] == ["look", "folder", "home"]
    monkeypatch.setattr(macctl, "_sandbox_bin", lambda: "")
    assert macctl.knows() == {}


# --- the card of a command that does ask -----------------------------------------------------------------------------

def test_the_card_says_what_it_does_and_the_command_once():
    command = "cd ~/proj && " + " && ".join(f"mv 'photo {i}.jpg' '2026-12-{i:02d}.jpg'" for i in range(1, 15))
    req = SimpleNamespace(id=5, summary="Sort the photos", status={})
    args = run_args(command, "~/proj", reach="home", what="Rename the photos by date")
    assert heldcall.header(req, SHELL, args) == "Sort the photos: rename the photos by date"
    body = heldcall.body(req, SHELL, args)
    assert body.count("photo 14.jpg") == 1 and "…" not in body and "..." not in body
    assert "server" not in body and "Folder: ~/proj" in body and "reach" not in body.lower()
    assert heldcall.whole_text(SHELL, args, req) == ""
    for bad in ("", "mac_shell", "Use mac_shell", "x" * 5):
        assert "mac shell" not in heldcall.header(req, SHELL, {**args, "what": bad}).lower()
        assert "run a command on your mac" in heldcall.header(req, SHELL, {**args, "what": bad}).lower()


# --- a document, from the ask to the send ----------------------------------------------------------------------------

def test_a_document_is_built_with_no_card_until_it_would_leave_his_machines(store, mac):
    """He asks for a letter as a Word file, in a group: every step of the work runs; only sending it to someone asks."""
    m = manager_of(store)
    req = a_request(store)
    mac.answers["mkdir"] = {"ok": True, "text": "Made it.", "made": MADE}
    steps = [
        (SHELL, LOOKS), ("mcp__host__mac_files", {"action": "find", "query": "letter"}),
        (FILES, {"action": "mkdir", "path": "~/agent-files/letter"}),
        (FILES, {"action": "write", "path": "~/agent-files/letter/build.py", "content": "..."}),
        (SHELL, run_args("python3 build.py", "~/agent-files/letter")), (SHELL, BUILDS),
        (FILES, {"action": "copy", "path": "~/agent-files/letter/Letter.pdf", "to": "~/Desktop/Letter.pdf"}),
        (SHELL, {"action": "open", "path": "~/agent-files/letter/Letter.docx"}),
    ]
    for tool, args in steps:
        allowed = {t for t, _ in steps}
        got = permhook.decide(req, tool, args, allowed, from_owner=False, protected=[], manager=m, confirm_sends=True,
                              owner_handle=lambda *a: False)
        assert got == ("allow", "", ""), (tool, args, got)
        if tool == FILES:
            macreach.files(args, m, req)
        elif tool == SHELL:
            macreach.shell(args, m, req)
        req = store.get_request(req.id)
    assert [a["reach"] for op, a in mac.sent if op == "run_in"] == ["look", "folder", "folder"]
    send = "mcp__inkbox__inkbox_send_email"
    got = permhook.decide(req, send, {"to": ["agent@example.com"], "subject": "Letter", "body": "Attached."}, {send},
                          from_owner=False, protected=[], manager=m, confirm_sends=True, owner_handle=lambda *a: False)
    assert got[0] == "defer" and got[2] == "send"
