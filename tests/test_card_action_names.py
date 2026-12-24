"""A card names the action and its object; a read is never held as a send; a deploy's restart reaches
the user service manager, and a failed deploy is told in one plain sentence.

The rules (2026-12-14):
- Reading a browser's console (browser_console_messages) is a read: it is never held as a message to
  another person, and one yes is never asked twice for the same read.
- A prepared launch of a coding agent is recognized under either name for its brief; its card names the
  work, and the yes starts it.
- A deploy's restart reaches the user service manager; a failed deploy is told in one plain sentence,
  never as raw tool output.
"""
import asyncio
from types import SimpleNamespace

from inkbox_claude.gate import askcard, codework, devwork, permhook, workactions
from inkbox_claude.gate.jevagent import is_outbound_message
from inkbox_claude.gate.scopes import tools_for
from test_prepare import make_request, manager  # noqa: F401

CONSOLE = "mcp__playwright__browser_console_messages"


def test_reading_messages_is_not_sending_one():
    for tool in (CONSOLE, "mcp__example__chat_messages", "mcp__example-crm__company_messages"):
        assert not is_outbound_message(tool, {"level": "error"}), tool
    for tool in ("mcp__host__telegram_send", "mcp__host__send_message", "mcp__example__send_messages",
                 "mcp__example__post_message", "mcp__example__sms"):
        assert is_outbound_message(tool, {"to": "Sam"}), tool


def test_a_console_read_runs_under_the_second_yes_for_messages_to_others():
    req = SimpleNamespace(status={}, schedule_id=None, id=1, sender="owner", chat_id="owner",
                          original_message="why do the logos not move?")
    allowed = set(tools_for(["web", "browser_read", "browser_act"]))
    assert CONSOLE in allowed
    decision, _, kind = permhook.decide(req, CONSOLE, {"level": "error"}, allowed, from_owner=True,
                                        protected=[], manager=None, confirm_sends=True,
                                        owner_handle=lambda *a: False)
    assert decision == "allow", (decision, kind)


def _held(tool, args, text):
    return SimpleNamespace(id=7, summary="why do the logos not move on the club site", sender_name="",
                           status={"confirm": {"tool": tool, "args": args, "kind": "send",
                                               "about": ["(no recipient in the call)"]}}), text


def test_a_held_step_that_names_nobody_is_never_headed_by_a_bare_verb():
    req, text = _held(CONSOLE, {"level": "error"},
                      "Run\nI would check the browser console error messages to see why the logos do not move.")
    assert askcard.action_verb(req) != "Send"
    head = askcard.headline(req, text)
    assert head not in ("Send", "Run") and "console" in head.lower(), head
    req, text = _held("mcp__example__send_note", {"body": "x"}, "Send\nI would send the club note.")
    head = askcard.headline(req, text)
    assert head != "Send" and len(head.split()) > 1, head


def test_an_agent_launch_without_its_brief_is_not_held(manager):
    req, _ = make_request(manager)
    manager.store.set_state(req.id, "running", status={})
    req.status = {}
    said = workactions.hold_agent(manager, req, {"task": "Make the example repo private, then scrub it."})
    assert "Held" not in said and "brief" in said and "task" in said
    assert not manager.store.get_request(req.id).status.get("confirm")
    said = workactions.hold_agent(manager, req, {
        "brief": "Make the example repo private, then scrub it.",
        "outline": ["Make the example repo private", "Remove secrets from its history", "Open a pull request"]})
    assert "Held" in said


def test_an_agent_card_never_says_a_task():
    req = SimpleNamespace(id=8, summary="Lock down the example repo", status={})
    d = askcard.describe(req, workactions.START_AGENT, {})
    assert d["who"] != "a task" and "a task" not in askcard.headline(
        SimpleNamespace(**{**vars(req), "status": {"confirm": {"tool": workactions.START_AGENT, "args": {}}}}), "")


def test_the_deploy_reaches_the_user_bus(monkeypatch, tmp_path):
    runtime = tmp_path / "run-user"
    runtime.mkdir()
    (runtime / "bus").write_text("")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    env = devwork.user_bus_env()
    assert env == {"XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}
    assert "XDG_RUNTIME_DIR" not in devwork._env()      # only the deploy step gets it


def _fake_deploy_run(monkeypatch, tmp_path, code, out="", err=""):
    seen = {}

    async def fake_run(cmd, cwd=None, timeout=300.0, extra_env=None):
        if cmd[:2] == ["bash", "-lc"]:
            seen["env"] = dict(extra_env or {})
            return code, out, err
        if cmd[:3] == ["git", "worktree", "add"]:
            (tmp_path / "wt").mkdir(parents=True, exist_ok=True)
        return 0, "", ""

    async def no_cleanup(*a, **k):
        return None

    (tmp_path / "repos" / "example-org__example-app" / ".git").mkdir(parents=True)
    monkeypatch.setattr(devwork, "base_dir", lambda: tmp_path)
    monkeypatch.setattr(devwork, "_run", fake_run)
    monkeypatch.setattr(devwork, "_cleanup", no_cleanup)
    monkeypatch.setattr(devwork, "user_bus_env", lambda: {"XDG_RUNTIME_DIR": "/run/user/1000"})
    return seen


def test_a_failed_deploy_is_one_plain_sentence(monkeypatch, tmp_path):
    raw = ("AD e86f8cd..ddc2d30 main -> origin/main Failed to connect to user scope bus via local transport: "
           "$DBUS_SESSION_BUS_ADDRESS and $XDG_RUNTIME_DIR not defined")
    seen = _fake_deploy_run(monkeypatch, tmp_path, 1, err=raw)
    ask = devwork.DevAsk(owner="example-org", name="example-app", task="", text="")
    ok, said = asyncio.run(devwork.deploy(ask, "git pull --ff-only && systemctl --user restart example"))
    assert not ok and seen["env"]["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert "systemctl" not in said and "bus" not in said and "->" not in said
    assert said.count(".") <= 1 and "\n" not in said
    assert raw in next((tmp_path / "logs").glob("*.log")).read_text()     # the output is kept, in the log


def test_the_merge_line_after_a_failed_deploy_has_no_command_output(monkeypatch):
    pr = "https://github.com/example-org/example-app/pull/9"

    async def gh(args, timeout=60):
        return (0, "") if args[:2] == ["pr", "merge"] else (0, '{"state": "MERGED"}')

    async def deploy(ask, command, **kw):
        return False, "its command stopped with an error (the output is in the deploy log)"

    monkeypatch.setattr(codework, "_gh", gh)
    monkeypatch.setattr(codework.devwork, "deploy", deploy)
    out = asyncio.run(codework.perform_merge(None, SimpleNamespace(id=1), {
        "pr": pr, "repo": "example-org/example-app", "deploy": "systemctl --user restart example"}))
    assert out["error"] == (f"Merged {pr}, but the deploy failed: its command stopped with an error "
                            "(the output is in the deploy log)")


SENDS_BY_NAME = ["post_messages", "create_messages", "broadcast_messages", "notify_messages", "write_messages",
                 "submit_messages", "share_messages", "text_messages", "email_messages", "whatsapp_messages",
                 "queue_messages", "schedule_messages", "direct_messages", "messages"]


def test_every_tool_that_could_post_messages_is_still_held():
    for name in SENDS_BY_NAME:
        tool = f"mcp__example__{name}"
        assert is_outbound_message(tool, {}), name                                   # nothing to look at
        assert is_outbound_message(tool, {"to": "sam@example.com"}), name             # a recipient
        assert is_outbound_message(tool, {"channel": "club", "text": "See you at 6"}), name
        assert is_outbound_message(tool, {"body": "See you at 6"}), name              # words
        assert is_outbound_message(tool, {"chat_id": "12345", "caption": "photo"}), name
    assert not is_outbound_message(CONSOLE, {})
    assert not is_outbound_message(CONSOLE, {"level": "error"})
    assert is_outbound_message("mcp__example__chat_messages", {})                     # no arguments: cautious
    assert not is_outbound_message("mcp__example__chat_messages", {"limit": 20})       # a read of a chat


def test_a_self_restart_is_split_off_and_anything_else_is_kept():
    from inkbox_claude.gate import selfrestart
    cmd = "cd ~/app && git pull --ff-only origin main && systemctl --user restart example"
    assert selfrestart.split(cmd, "example") == ("cd ~/app && git pull --ff-only origin main", True, False)
    assert selfrestart.split("systemctl --user restart example.service", "example") == ("", True, False)
    assert selfrestart.split(cmd, "other") == (cmd, False, False)                    # another unit: as is
    rest, ends, elsewhere = selfrestart.split("systemctl --user restart example && make migrate", "example")
    assert not ends and elsewhere


def _merge(monkeypatch, tmp_path, command, scheduled):
    from inkbox_claude.gate import selfrestart
    pr = "https://github.com/example-org/example-app/pull/9"
    ran = []

    async def gh(args, timeout=60):
        return (0, "") if args[:2] == ["pr", "merge"] else (0, '{"state": "MERGED"}')

    async def deploy(ask, command, **kw):
        ran.append(command)
        return True, "pulled"

    monkeypatch.setenv("INKBOX_SERVICE_UNIT", "example")
    monkeypatch.setattr(codework, "_gh", gh)
    monkeypatch.setattr(codework.devwork, "deploy", deploy)
    monkeypatch.setattr(codework.devwork, "base_dir", lambda: tmp_path)
    monkeypatch.setattr(selfrestart, "schedule", lambda unit, mark, port, env: scheduled.append((unit, mark)) or (True, ""))
    out = asyncio.run(codework.perform_merge(None, SimpleNamespace(id=1), {
        "pr": pr, "repo": "example-org/example-app", "deploy": command}))
    return out, ran, pr


def test_a_deploy_never_restarts_its_own_service_from_inside(monkeypatch, tmp_path):
    scheduled = []
    out, ran, pr = _merge(monkeypatch, tmp_path, "git pull --ff-only && systemctl --user restart example", scheduled)
    assert ran == ["git pull --ff-only"]                          # the restart is not run in the process
    assert out["ok"] and out["summary"] == f"Merged and deployed {pr}{codework.RESTART_LINE}"
    assert scheduled and scheduled[0][0] == "example" and out["restart_mark"] == str(scheduled[0][1])
    scheduled.clear()
    out, ran, _ = _merge(monkeypatch, tmp_path, "systemctl --user restart example && make migrate", scheduled)
    assert not out["ok"] and ran == [] and scheduled == []
    assert "was not run" in out["error"] and "systemctl" not in out["error"]


def test_the_restart_waits_for_the_result_and_two_idle_reads(tmp_path):
    from inkbox_claude.gate import selfrestart
    mark = tmp_path / "restart" / "example-1.release"
    busy = {"inbox": {"pending": 0, "running": 1}, "outbox": {"queued": 0, "sending": 0}}
    quiet = {"inbox": {"pending": 0, "running": 0}, "outbox": {"queued": 0, "sending": 0}}
    reads = iter([quiet, busy, busy, quiet, quiet])
    restarted, slept = [], []

    def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            selfrestart.release(str(mark))      # the result line reaches the owner while it waits

    assert selfrestart.wait_and_restart(mark, 8767, "example", read=lambda port: next(reads),
                                        restart=restarted.append, sleep=sleep)
    assert restarted == ["example"] and slept[:3] == [1.0, 1.0, 1.0]
    assert not mark.exists()
    assert not selfrestart.wait_and_restart(tmp_path / "never.release", 8767, "example", read=lambda p: quiet,
                                            restart=restarted.append, sleep=lambda s: None, mark_wait_s=3)
    assert restarted == ["example"]                               # no result handed over: no restart
    assert not selfrestart.idle({"inbox": {"pending": 0, "running": 0}})   # no outbox report: busy


def test_proof_to_the_owner_is_never_held_as_a_message_to_someone_else():
    """Build proof is delivered only to the owner, in the chat his request came from. It is not a
    message to another person, so it is not held: he is not asked again after approving the step."""
    from inkbox_claude.gate import jevagent, proof
    assert jevagent._PROOF_TOOL == proof.TOOL
    assert not jevagent.is_outbound_message(proof.TOOL, {"url": "https://example.com/page", "caption": "the updated entry"})
    assert not jevagent.is_outbound_message(proof.TOOL, {})
    # A real send is still a send, with or without the word "proof" near it.
    assert jevagent.is_outbound_message("mcp__host__send_message", {"to": "sam@example.com", "text": "proof attached"})
    assert jevagent.is_outbound_message("mcp__x__send_proof_to_client", {"to": "sam@example.com", "text": "here"})
