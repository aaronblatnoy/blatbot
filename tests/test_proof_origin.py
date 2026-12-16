"""A proof carries the session it comes from at the moment it is sent (gate/proofinbox.py, gate/localproof.py).

2026-12-15: five proofs of six went out with no origin. Each was sent the way sessions send proofs (over ssh,
`cd` first, `./send.sh`, flags before the file, output piped through `tail`, a second command after `;`, often from a
subagent), and the shell ran each one in the background, so the tool's output said "running in background" and the
hook that read the `True <message id>` line from it afterwards found nothing. The owner: the origin of an event must
be tracked so the runner can send its message back to the session it came from. Now the send hook refuses a proof
that does not name its session, with the exact words to add; the after-the-fact claim follows a background send to
its output file; and a proof that went out with no origin is an error in the job's log and shows as missing in the
review record. Every session, path and message here is invented; nothing is sent."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time

import pytest

from inkbox_claude.gate import localproof, proofinbox, proofreview
from test_proof_review import CAPTION, env, the_item  # noqa: F401
from test_proof_review_inbox import send  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
OTHER = "aaaabbbb-1111-4222-8333-944455556666"

# The shapes sessions really use (2026-12-15), with invented files and words.
SHAPES = {
    "subagent, cd, flags first, piped, a second command": (
        "ssh server 'cd ~/proof-shots && ./send.sh --on-approve \"merge PR #934 and deploy\" "
        "~/proof-shots/panel-after.png \"Deal panel: margin fixed\" \"Answers the 18:29 screenshot: the margin\"' "
        "2>&1 | tail -5; cd ~/work/frontend && git worktree list | grep panel"),
    "a semicolon inside the quoted action": (
        "ssh server 'cd ~/proof-shots && ./send.sh --on-approve \"merge PR #935 (columns) and deploy; backend #1098\" "
        "pipeline.png \"Pipeline visibility\" \"the pipeline page for the team, frontend and backend\"' 2>&1 | tail -3"),
    "a clip, live": (
        "ssh server 'cd ~/proof-shots && ./send-video.sh --live ~/proof-shots/filter-anim.mp4 \"Filter menu\" "
        "\"Answers the 16:50 comment on the filter menu motion\"'"),
    "copy then send": (
        "scp -q a.png server:~/proof-shots/x.png && ssh server \"~/proof-shots/send.sh --live ~/proof-shots/x.png "
        "'Checkout' 'the checkout page after the fix, desktop'\""),
    "localproof directly": "python3 -I inkbox_claude/gate/localproof.py shot.png 'Checkout' --live",
}
NOT_SENDS = ["echo 'hook check: localproof.py shot.png'", "cat ~/proof-shots/send.sh x.png",
             "scp send.sh server:proof-shots/", "ssh server '~/proof-shots/reviews.sh'",
             "ssh server '~/proof-shots/acted.sh 0a1b2c3d \"merged, live\"'", "grep -n send.sh notes.png"]


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    rec = {"pid": os.getpid(), "sessionId": SID, "name": "build session", "status": "busy", "updatedAt": time.time()}
    (tmp_path / "claude" / "sessions" / "1.json").write_text(json.dumps(rec))
    return tmp_path


def hook(monkeypatch, capsys, mode, data):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data)))
    proofinbox.hook(mode)
    return capsys.readouterr().out


def pre(monkeypatch, capsys, cmd, **extra):
    out = hook(monkeypatch, capsys, "pre", {"session_id": SID, "tool_name": "Bash", "tool_input": {"command": cmd},
                                           **extra})
    return json.loads(out)["hookSpecificOutput"] if out else None


def with_origin(cmd, sid=SID, host="laptop"):
    for script in ("./send.sh ", "./send-video.sh ", "~/proof-shots/send.sh ", "localproof.py "):
        if script in cmd:
            return cmd.replace(script, f'{script}--session-id {sid} --session-host {host} --session "build session" ', 1)
    raise AssertionError(cmd)


# --- the send names its session, or it does not go out ---------------------------------------------

@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_every_send_shape_is_read_as_one_proof_send(shape):
    assert len(proofinbox.proof_sends(SHAPES[shape])) == 1


@pytest.mark.parametrize("cmd", NOT_SENDS)
def test_reading_copying_or_mentioning_the_scripts_is_not_a_send(cmd):
    assert proofinbox.proof_sends(cmd) == []


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_send_without_its_origin_is_refused_with_the_exact_words(mac, monkeypatch, capsys, shape):
    got = pre(monkeypatch, capsys, SHAPES[shape], agent_id="worker-1")     # a subagent: its parent's session
    assert got["permissionDecision"] == "deny"
    assert f'--session-id {SID} --session-host laptop --session "build session"' in got["permissionDecisionReason"]
    assert pre(monkeypatch, capsys, with_origin(SHAPES[shape]), agent_id="worker-1") is None


def test_another_sessions_id_or_machine_is_refused(mac, monkeypatch, capsys):
    cmd = SHAPES["subagent, cd, flags first, piped, a second command"]
    assert pre(monkeypatch, capsys, with_origin(cmd, sid=OTHER))["permissionDecision"] == "deny"
    assert pre(monkeypatch, capsys, with_origin(cmd, host="elsewhere"))["permissionDecision"] == "deny"


def test_both_requirements_are_named_in_one_reason(mac, monkeypatch, capsys):
    cmd = "ssh server 'cd ~/proof-shots && ./send.sh a.png \"Checkout\" \"the checkout page after the fix\"'"
    reason = pre(monkeypatch, capsys, cmd)["permissionDecisionReason"]
    assert "--session-id" in reason and "--on-approve" in reason


@pytest.mark.parametrize("cmd", NOT_SENDS)
def test_other_commands_pass(mac, monkeypatch, capsys, cmd):
    assert pre(monkeypatch, capsys, cmd) is None


# --- the second net: what the send printed, even when the shell ran it in the background -------------

def test_a_send_run_in_the_background_is_followed_to_its_output_file(mac, monkeypatch, capsys):
    """The cause, reproduced: the tool's output is the background notice, not the send's own line."""
    output = mac / "task.output"
    hook(monkeypatch, capsys, "post", {
        "session_id": SID, "agent_id": "worker-1", "tool_name": "Bash",
        "tool_input": {"command": with_origin(SHAPES["subagent, cd, flags first, piped, a second command"])},
        "tool_response": {"stdout": f"Command running in background with ID: b5x. Output is being written to: "
                                    f"{output}. You will be notified when it completes."}})
    assert not (mac / "inbox" / "claims.jsonl").exists()
    proofinbox._resolve_sends()
    assert not (mac / "inbox" / "claims.jsonl").exists()        # not finished yet: kept
    output.write_text("True 7460 \nworktree-a  1a2b3c [feat/panel]\n\n[exited with code 0]\n")
    proofinbox._resolve_sends()
    [claim] = [json.loads(x) for x in (mac / "inbox" / "claims.jsonl").read_text().splitlines()]
    assert claim["message_id"] == "7460"
    assert claim["from"] == {"session_id": SID, "host": "laptop", "session": "build session", "agent": "worker-1"}
    assert (mac / "inbox" / "sends.work").read_text() == ""


def test_a_foreground_send_piped_through_tail_is_claimed(mac, monkeypatch, capsys):
    hook(monkeypatch, capsys, "post", {
        "session_id": SID, "tool_name": "Bash", "tool_input": {"command": SHAPES["a semicolon inside the quoted action"]},
        "tool_response": {"stdout": "True 7465 \n"}})
    [claim] = [json.loads(x) for x in (mac / "inbox" / "claims.jsonl").read_text().splitlines()]
    assert claim["message_id"] == "7465" and claim["from"]["session_id"] == SID


def test_a_proof_that_went_out_without_its_origin_is_an_error_in_the_log(mac):
    errors = proofinbox._check_origins([
        {"message_id": "7440", "ok": True, "id": "674f9638", "changed": True},     # named only after the send
        {"message_id": "7470", "ok": True, "id": "11112222", "changed": False},    # named at the send: fine
        {"message_id": "7999", "ok": False, "error": "no recent proof has that message id"}])
    assert len(errors) == 2 and "7440" in errors[0] and "no origin" in errors[0] and "7999" in errors[1]
    log = (mac / "inbox" / "job.log").read_text()
    assert "error: proof message 7440 (review 674f9638) went out with no origin" in log


# --- the gateway side ----------------------------------------------------------------------------

def test_the_flags_carry_the_origin_into_the_send(monkeypatch, capsys):
    seen = {}

    def fake(path, caption, **kw):
        seen.update(kw)
        return {"ok": True, "message_id": "7470"}
    monkeypatch.setattr(localproof, "send_local", fake)
    localproof.main(["/tmp/a.png", "Checkout", "--live", "--session-id", SID, "--session-host", "laptop",
                     "--session", "build session"])
    assert seen["sender"] == {"session": "build session", "session_id": SID, "host": "laptop"}
    assert capsys.readouterr().out.startswith("True 7470")


def test_the_wrappers_environment_carries_the_origin(monkeypatch):
    """send.sh / send-video.sh hand the origin over as the environment the gateway's client already reads."""
    for key in (localproof.REQUEST_ENV, localproof.TASK_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(localproof.SESSION_ID_ENV, SID)
    monkeypatch.setenv(localproof.HOST_ENV, "laptop")
    monkeypatch.setenv(localproof.SESSION_ENV, "build session")
    assert localproof.sender_from_env() == {"session": "build session", "session_id": SID, "host": "laptop"}


def test_the_record_shows_where_each_proof_came_from(env):
    send(env, **{"from": {"session_id": SID, "host": "laptop", "session": "build session"}})
    send(env)
    late = send(env)
    proofreview.claim(env.m.store, late["message_id"], {"session_id": SID, "host": "laptop"})
    listed = {r["id"]: r["origin"] for r in proofreview.summary(env.m.store)}
    assert sorted(listed.values()) == ["at the send", "claimed after the send", "missing"]
    assert listed[late["review_id"]] == "claimed after the send"
