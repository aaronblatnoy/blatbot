"""A proof is sent as DATA: the whole proof is one JSON object, never part of a command line.

2026-12-15: a session wrote an apostrophe as `\\x27` to get it through two command lines (the session's shell, then
the server's), and the owner got a card reading `don\\x27t`. The cause is that free text was part of a command line at
all. Now `localproof.py --json -` takes the proof as one JSON object on standard input, the gateway's /proof route
can validate a request without sending it ("dry_run"), and an MCP tool (inkbox_claude/proofmcp.py, `proof_send`)
carries the fields, attaches the sending session by itself and runs only fixed words over ssh.

Nothing here reaches Telegram or a server: the transport (ssh, scp) is a stand-in that records what it was given.
Every session, host, path and word is invented."""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from inkbox_claude import proofmcp
from inkbox_claude.gate import localproof, proofreview
from test_proof_deliverable import CAPTIONS, NAME, env, shot  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
FROM = {"session_id": SID, "host": "laptop", "session": "build session"}
# Every kind of character a command line eats or rewrites, in one caption.
AWKWARD = "don't \"quote\" back\\slash $HOME `tick` — line one\nline two \U0001f600 café \\x27 %s ; | &"
ABOUT = "the checkout page after the margin fix, the 18:29 screenshot's ask"


def dry(env, **extra):
    payload = {"files": [{"path": str(p), "caption": c} for p, c in zip(env.shots, CAPTIONS)], "name": NAME,
               "about": ABOUT, "on_approve": "merge PR #12 and deploy", "from": FROM, "dry_run": True, **extra}
    return payload, asyncio.run(localproof.accept(env.m, payload))


def untouched(env):
    """Nothing was sent, kept or stored."""
    assert env.sent == []
    assert proofreview.items(env.m.store) == []
    assert not (env.tmp / "generated").exists() or not any((env.tmp / "generated").rglob("*.*"))


# --- the JSON entry ----------------------------------------------------------------------------------------------

def test_the_json_entry_posts_the_object_exactly_as_it_was_given(monkeypatch, capsys):
    seen = {}
    proof = {"files": [{"path": "/inbox/01-a.png", "caption": AWKWARD}], "about": AWKWARD, "name": AWKWARD,
             "on_approve": AWKWARD, "fixes": "0a1b2c3d", "from": dict(FROM, session=AWKWARD)}
    monkeypatch.setattr(localproof, "_post", lambda route, payload, sock, timeout: seen.update(route=route, p=payload)
                        or {"ok": True, "review_id": "0a1b2c3d"})
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(proof, ensure_ascii=False).encode())))
    assert localproof.main(["--json", "-", "--socket", "/x.sock"]) == 0
    assert seen["route"] == "/proof" and seen["p"] == proof          # every character, byte for byte
    assert json.loads(capsys.readouterr().out)["review_id"] == "0a1b2c3d"


def test_the_json_entry_takes_no_words_on_the_command_line(monkeypatch):
    monkeypatch.setattr(localproof, "_post", lambda *a: pytest.fail("posted"))
    with pytest.raises(SystemExit):
        localproof.main(["--json", "-", "shot.png", "a caption"])


@pytest.mark.parametrize("raw", [b"", b"not json", b"[1, 2]", b"\xff\xfe"])
def test_the_json_entry_refuses_anything_but_one_object(monkeypatch, capsys, raw):
    monkeypatch.setattr(localproof, "_post", lambda *a: pytest.fail("posted"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert localproof.main(["--json", "-"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_the_json_answer_is_ascii_so_no_locale_touches_it(monkeypatch, capsys):
    monkeypatch.setattr(localproof, "_post", lambda *a: {"ok": True, "echo": AWKWARD})
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))
    localproof.main(["--json", "-"])
    out = capsys.readouterr().out
    assert out.isascii() and json.loads(out)["echo"] == AWKWARD


def test_the_old_command_line_still_posts_what_it_always_did(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(localproof, "_post", lambda route, payload, sock, timeout: seen.append((route, payload))
                        or {"ok": True, "message_id": "7"})
    assert localproof.main([str(tmp_path / "a.png"), "cap", "--about", "what", "--live", "--session-id", SID,
                            "--session-host", "laptop"]) == 0
    [(route, payload)] = seen
    assert route == "/proof" and payload["live"] is True and "dry_run" not in payload
    assert payload["from"] == {"session_id": SID, "host": "laptop"}


# --- a gateway that cannot validate is never sent a validate-only request ------------------------------------

def test_a_dry_run_is_never_posted_to_a_gateway_that_does_not_know_it(monkeypatch):
    routes = []

    def post(route, payload, sock, timeout):
        routes.append(route)
        return {"ok": False, "error": "the gateway answered 404"}      # a gateway from before /capabilities

    monkeypatch.setattr(localproof, "_post", post)
    out = localproof.post_proof({"files": [], "dry_run": True})
    assert routes == ["/capabilities"] and out["ok"] is False and out["sent"] is False
    assert "validate-only" in out["error"]


def test_a_dry_run_goes_to_a_gateway_that_answers_for_it(monkeypatch):
    routes = []

    def post(route, payload, sock, timeout):
        routes.append(route)
        return {"ok": True, "dry_run": True, "json_entry": True} if route == "/capabilities" else {"ok": True}

    monkeypatch.setattr(localproof, "_post", post)
    assert localproof.post_proof({"dry_run": True})["ok"] and routes == ["/capabilities", "/proof"]
    routes.clear()
    localproof.post_proof({"about": "no flag"})
    assert routes == ["/proof"]                      # a real send asks nothing first


def test_the_dry_run_flag_on_the_command_line_reaches_the_request(monkeypatch, tmp_path, capsys):
    seen = {}
    monkeypatch.setattr(localproof, "post_proof", lambda payload, sock=None, timeout=0: seen.update(p=payload)
                        or {"ok": True, "dry_run": True})
    assert localproof.main([str(tmp_path / "a.png"), "cap", "--dry-run", "--session", "s"]) == 0
    assert seen["p"]["dry_run"] is True
    seen.clear()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"about": "x"}')))
    localproof.main(["--json", "-", "--dry-run"])
    assert seen["p"] == {"about": "x", "dry_run": True}


# --- the gateway's validate-only mode ------------------------------------------------------------------------------

def test_a_dry_run_of_several_pictures_sends_and_stores_nothing_and_says_what_would_go(env):
    payload, out = dry(env)
    untouched(env)
    assert out["ok"] and out["dry_run"] is True and out["sent"] is False and out["received"] == payload
    would = out["would_send"]
    assert [p["caption"] for p in would["pictures"]] == CAPTIONS
    assert would["kind"] == "deliverable" and would["buttons"] == ["Approve", "Disapprove", "Comment"]
    assert would["text"] == f"{NAME}\n\nOn Approve: merge PR #12 and deploy"
    assert would["about"] == ABOUT and would["on_approve"] == "merge PR #12 and deploy" and would["from"] == FROM


def test_a_dry_run_of_one_picture_says_the_exact_text_of_the_message(env):
    payload = {"files": [{"path": str(env.shots[0]), "caption": AWKWARD}], "about": ABOUT, "live": True,
               "from": FROM, "dry_run": True}
    out = asyncio.run(localproof.accept(env.m, payload))
    untouched(env)
    assert out["received"] == payload and out["received"]["files"][0]["caption"] == AWKWARD
    would = out["would_send"]
    assert would["kind"] == "photo" and would["text"] == AWKWARD.strip() and would["live"] is True
    assert would["buttons"] == ["Approve", "Disapprove", "Comment"] and would["on_approve"] is None


def test_a_caption_of_several_pictures_keeps_its_characters_and_line_breaks(env):
    files = [{"path": str(env.shots[0]), "caption": AWKWARD}, {"path": str(env.shots[1]), "caption": "second\nline"}]
    payload = {"files": files, "name": NAME, "about": ABOUT, "live": True, "from": FROM}
    would = asyncio.run(localproof.accept(env.m, {**payload, "dry_run": True}))["would_send"]
    assert [p["caption"] for p in would["pictures"]] == [AWKWARD, "second\nline"]
    asyncio.run(localproof.accept(env.m, payload))
    assert [i["caption"] for i in env.sent[0][3]["proof_album"]] == [AWKWARD, "second\nline"]


def test_the_same_request_without_the_flag_does_send(env):
    payload = {"files": [{"path": str(env.shots[0]), "caption": "real one"}], "about": ABOUT, "live": True, "from": FROM}
    out = asyncio.run(localproof.accept(env.m, payload))
    assert out["ok"] and "dry_run" not in out and env.sent and len(proofreview.items(env.m.store)) == 1


@pytest.mark.parametrize("bad", ["yes", "false", 1, 0, "", [], {}])
def test_a_dry_run_flag_that_is_not_true_or_false_is_refused_not_sent(env, bad):
    payload = {"files": [{"path": str(env.shots[0]), "caption": "x"}], "about": ABOUT, "live": True, "from": FROM,
               "dry_run": bad}
    with pytest.raises(localproof.Refused, match="dry_run"):
        asyncio.run(localproof.accept(env.m, payload))
    untouched(env)


def test_a_dry_run_makes_every_check_the_real_send_makes(env, tmp_path):
    base = {"about": ABOUT, "from": FROM, "dry_run": True}
    one = {"files": [{"path": str(env.shots[0]), "caption": "x"}], **base}
    many = {"files": [{"path": str(p), "caption": "x"} for p in env.shots], **base}
    refused = [
        ({**one, "from": None}, "origin"),                                      # no origin
        ({**one, "on_approve": "merge", "live": True}, "already live"),         # both
        ({**one, "to": "someone else"}, "owner"),                               # another destination
        ({**one, "files": [{"path": str(tmp_path / "gone.png"), "caption": "x"}]}, "does not exist"),
        ({**one, "files": [{"path": "relative.png", "caption": "x"}]}, "absolute"),
        ({**one, "tick": {"deliverable": "only"}}, "both"),
        ({**many, "to": "someone else"}, "owner"),
        ({**many, "on_approve": "merge", "live": True}, "already live"),
    ]
    for payload, words in refused:
        payload = {k: v for k, v in payload.items() if v is not None}
        with pytest.raises(localproof.Refused, match=words):
            asyncio.run(localproof.accept(env.m, payload))
    bad = tmp_path / "not-a-picture.png"
    bad.write_bytes(b"this is not an image")
    with pytest.raises(localproof.Refused, match="could not be used"):      # a single bad picture, as the real send
        asyncio.run(localproof.accept(env.m, {**one, "files": [{"path": str(bad), "caption": "x"}]}))
    untouched(env)


def test_a_dry_run_of_several_names_the_picture_that_could_not_be_used(env, tmp_path):
    bad = tmp_path / "not-a-picture.png"
    bad.write_bytes(b"this is not an image")
    files = [{"path": str(env.shots[0]), "caption": "first"}, {"path": str(bad), "caption": "second"}]
    out = asyncio.run(localproof.accept(env.m, {"files": files, "about": ABOUT, "live": True, "from": FROM,
                                                "dry_run": True}))
    untouched(env)
    pictures = out["would_send"]["pictures"]
    assert out["ok"] and pictures[0].get("failed") is None and pictures[1]["failed"]
    only_bad = asyncio.run(localproof.accept(env.m, {"files": files[1:] * 2, "about": ABOUT, "live": True,
                                                     "from": FROM, "dry_run": True}))
    assert only_bad["ok"] is False and only_bad["dry_run"] is True and only_bad["sent"] is False


def test_a_dry_run_says_whether_the_proof_it_answers_is_known(env):
    _, out = dry(env, fixes="0a1b2c3d")
    assert out["would_send"]["fixes"] == {"id": "0a1b2c3d", "known": False}
    real = asyncio.run(localproof.accept(env.m, {"files": [{"path": str(env.shots[0]), "caption": "x"}],
                                                 "about": ABOUT, "live": True, "from": FROM}))
    _, out = dry(env, fixes=real["review_id"])
    assert out["would_send"]["fixes"] == {"id": real["review_id"], "known": True}
    assert len(proofreview.items(env.m.store)) == 1                    # the dry run added none


# --- the tool server: the fields ------------------------------------------------------------------------------------

@pytest.fixture
def pics(tmp_path):
    out = []
    for n in range(2):
        p = tmp_path / f"shot {n}.png"
        p.write_bytes(b"png")
        out.append(p)
    return out


def fields_of(pics, **extra):
    base = {"pictures": [{"path": str(p), "caption": AWKWARD} for p in pics], "shows": ABOUT,
            "on_approve": "merge PR #12 and deploy"}
    base.update(extra)
    return base


def test_the_fields_keep_every_word_as_it_came(pics):
    got = proofmcp.read_fields(fields_of(pics, name=AWKWARD, fixes="0a1b2c3d"))
    assert [p["caption"] for p in got["pictures"]] == [AWKWARD, AWKWARD]
    assert got["shows"] == ABOUT and got["name"] == AWKWARD and got["on_approve"] == "merge PR #12 and deploy"


@pytest.mark.parametrize("change,words", [
    ({"on_approve": None}, "exactly one"),                              # neither
    ({"live": True}, "exactly one"),                                    # both
    ({"on_approve": None, "live": False}, "exactly one"),
    ({"shows": "too short"}, "shows"),
    ({"pictures": []}, "pictures"),
    ({"pictures": [{"path": "/nowhere/x.png", "caption": "c"}]}, "no file"),
    ({"pictures": [{"path": "x"}]}, "picture 1"),
    ({"extra": 1}, "unknown field"),
    ({"dry_run": "yes"}, "dry_run"),
])
def test_the_fields_refuse_what_the_server_would_refuse(pics, change, words):
    args = {k: v for k, v in fields_of(pics, **change).items() if v is not None}
    with pytest.raises(proofmcp.ToolError, match=words):
        proofmcp.read_fields(args)


def test_the_proof_object_carries_the_fields_and_the_sender_and_nothing_else(pics):
    sender = {"session_id": SID, "session": "build session", "host": "laptop"}
    fields = proofmcp.read_fields(fields_of(pics, name="The name", fixes="0a1b2c3d", dry_run=True))
    proof = proofmcp.build_proof(fields, ["/in/01-a.png", "/in/02-b.png"], sender)
    assert proof == {"files": [{"path": "/in/01-a.png", "caption": AWKWARD}, {"path": "/in/02-b.png", "caption": AWKWARD}],
                     "about": ABOUT, "from": sender, "on_approve": "merge PR #12 and deploy", "name": "The name",
                     "fixes": "0a1b2c3d", "dry_run": True}
    live = proofmcp.build_proof(proofmcp.read_fields(fields_of(pics, on_approve=None, live=True)), ["/in/x.png"] * 2, sender)
    assert live["live"] is True and "on_approve" not in live and "dry_run" not in live


def test_a_file_name_becomes_plain_characters_in_its_place():
    assert proofmcp.remote_name(3, "/a/b/shot (final) $(x); `y` é.PNG") == "03-shot_final_x_y.png"
    assert proofmcp.remote_name(12, "/a/.hidden") == "12-hidden"
    assert proofmcp.remote_name(1, "/a/noext") == "01-noext"


# --- the tool server: who is sending ---------------------------------------------------------------------------------

@pytest.fixture
def claude(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    return tmp_path / "claude" / "sessions"


def session_file(folder, pid, sid, name):
    (folder / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "name": name, "status": "busy"}))


def test_the_session_is_found_by_the_process_that_started_the_tool_server(claude, monkeypatch):
    session_file(claude, 4242, SID, "build  session")
    session_file(claude, 4243, "ffffeeee-1111-4222-8333-944455556666", "another one")
    assert proofmcp.identify_session(4242) == {"session_id": SID, "host": "laptop", "session": "build session"}


def test_a_wrapper_between_the_session_and_the_tool_server_is_stepped_over(claude, monkeypatch):
    session_file(claude, 4242, SID, "build session")
    parents = {5000: 4999, 4999: 4242}
    monkeypatch.setattr(proofmcp, "parent_of", lambda pid: parents.get(pid, 0))
    assert proofmcp.identify_session(5000)["session_id"] == SID


def test_the_session_id_the_environment_gives_is_the_fallback_and_finds_the_name(claude, monkeypatch):
    session_file(claude, 4242, SID, "build session")
    monkeypatch.setattr(proofmcp, "parent_of", lambda pid: 0)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert proofmcp.identify_session(7777) == {"session_id": SID, "host": "laptop", "session": "build session"}
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "")
    assert proofmcp.identify_session(7777) == {}


# --- the tool server: the transport ------------------------------------------------------------------------------------

class Transport:
    """Stands in for ssh and scp: records every command line and every byte of standard input."""

    def __init__(self, monkeypatch, *, prepare="READY /srv/inbox/0123456789abcdef", answer=None, scp_code=0):
        self.calls, self.copies, self.prepare = [], [], prepare
        self.answer = answer if answer is not None else {"ok": True, "review_id": "0a1b2c3d", "message_id": "55"}
        self.scp_code = scp_code
        monkeypatch.setattr(proofmcp, "run_remote", self.remote)
        monkeypatch.setattr(proofmcp, "run_scp", self.scp)
        monkeypatch.setattr(proofmcp, "identify_session", lambda *a: {"session_id": SID, "session": "build session",
                                                                        "host": "laptop"})

    def remote(self, host, command, stdin, timeout):
        self.calls.append((host, command, stdin))
        if "localproof.py\" --json" in command or "--json -" in command:
            return 0, json.dumps(self.answer).encode() + b"\n", b""
        if command.startswith("rm "):
            return 0, b"", b""
        return 0, self.prepare.encode() + b"\n", b""

    def scp(self, host, local, remote, timeout):
        self.copies.append((host, local, remote))
        return self.scp_code, b"permission denied" if self.scp_code else b""


def test_the_proof_goes_as_one_json_object_on_standard_input_and_no_word_of_it_is_on_a_command_line(pics, monkeypatch):
    t = Transport(monkeypatch)
    text, is_error = proofmcp.proof_send(fields_of(pics, name=AWKWARD, fixes="0a1b2c3d"))
    assert not is_error and "Review id: 0a1b2c3d" in text and "build session" in text
    # prepare, send, clean up: three ssh calls, then the whole proof is the standard input of the second.
    assert [c[0] for c in t.calls] == ["server"] * 3
    commands = [c[1] for c in t.calls]
    for command in commands:
        for secret in (AWKWARD, ABOUT, "merge PR", "0a1b2c3d", "build session", SID):
            assert secret not in command
    assert [c[1] for c in t.copies] == [str(p) for p in pics]
    assert [c[2] for c in t.copies] == ["/srv/inbox/0123456789abcdef/01-shot_0.png",
                                         "/srv/inbox/0123456789abcdef/02-shot_1.png"]
    sent = json.loads(t.calls[1][2].decode("utf-8"))
    assert sent == {"files": [{"path": "/srv/inbox/0123456789abcdef/01-shot_0.png", "caption": AWKWARD},
                              {"path": "/srv/inbox/0123456789abcdef/02-shot_1.png", "caption": AWKWARD}],
                    "about": ABOUT, "on_approve": "merge PR #12 and deploy", "name": AWKWARD, "fixes": "0a1b2c3d",
                    "from": {"session_id": SID, "session": "build session", "host": "laptop"}}
    assert commands[1].endswith('--json - --socket "$HOME/blatbot/local.sock"')
    assert commands[2] == 'rm -rf -- "/srv/inbox/0123456789abcdef"'


def test_host_and_paths_come_from_the_environment(pics, monkeypatch):
    monkeypatch.setenv("PROOF_SSH_HOST", "other-box")
    monkeypatch.setenv("PROOF_REMOTE_APP", "~/code/app")
    monkeypatch.setenv("PROOF_REMOTE_SOCKET", "/run/gate/local.sock")
    monkeypatch.setenv("PROOF_REMOTE_INBOX", "/var/proofs")
    t = Transport(monkeypatch)
    proofmcp.proof_send(fields_of(pics))
    assert {c[0] for c in t.calls} == {"other-box"} and {c[0] for c in t.copies} == {"other-box"}
    assert 'APP="$HOME/code/app"' in t.calls[1][1] and '--socket "/run/gate/local.sock"' in t.calls[1][1]
    assert 'D="/var/proofs/' in t.calls[0][1]


@pytest.mark.parametrize("env_name,value", [("PROOF_SSH_HOST", "-oProxyCommand=x"), ("PROOF_SSH_HOST", "a b"),
                                            ("PROOF_REMOTE_APP", "/x; rm -rf /"), ("PROOF_REMOTE_INBOX", "/a/../b")])
def test_a_setting_that_could_carry_a_command_is_refused(pics, monkeypatch, env_name, value):
    t = Transport(monkeypatch)
    monkeypatch.setenv(env_name, value)
    text, is_error = proofmcp.proof_send(fields_of(pics))
    assert is_error and t.calls == [] and ("plain path" in text or "host name" in text)


def test_before_the_gateways_deploy_the_tool_says_so_and_that_the_old_way_works_and_sends_nothing(pics, monkeypatch):
    t = Transport(monkeypatch, prepare="NO_JSON_ENTRY")
    text, is_error = proofmcp.proof_send(fields_of(pics))
    assert is_error and "does not take a proof as data yet" in text and "send.sh" in text and "nothing was sent" in text
    assert t.copies == [] and len(t.calls) == 1


def test_a_gateway_that_cannot_validate_yet_is_told_in_the_gateways_words_and_nothing_is_sent(pics, monkeypatch):
    t = Transport(monkeypatch, answer={"ok": False, "dry_run": True, "sent": False,
                                       "error": "the running gateway does not know the validate-only mode yet"})
    text, is_error = proofmcp.proof_send(fields_of(pics, dry_run=True))
    assert is_error and "validate-only mode" in text and text.startswith("Not sent.")
    assert json.loads(t.calls[1][2])["dry_run"] is True


def test_a_picture_that_cannot_be_copied_stops_the_send_and_clears_the_folder(pics, monkeypatch):
    t = Transport(monkeypatch, scp_code=1)
    text, is_error = proofmcp.proof_send(fields_of(pics))
    assert is_error and "picture 1 could not be copied" in text and "nothing was sent" in text
    assert len(t.calls) == 2 and t.calls[0][1].startswith("APP=") and t.calls[1][1].startswith("rm -rf")   # no send


def test_the_gateways_refusal_comes_back_in_its_own_words(pics, monkeypatch):
    Transport(monkeypatch, answer={"ok": False, "error": "a proof carries one on-approve action: a box to tick or "
                                                         "an action in words, not both"})
    text, is_error = proofmcp.proof_send(fields_of(pics))
    assert is_error and text == "Not sent. The gateway said: a proof carries one on-approve action: a box to tick or " \
                                "an action in words, not both"


def test_a_dry_run_answer_shows_the_exact_texts(pics, monkeypatch):
    Transport(monkeypatch, answer={"ok": True, "dry_run": True, "sent": False, "would_send": {
        "channel": "telegram", "kind": "deliverable", "text": "Name\n\nOn Approve: x", "about": ABOUT,
        "from": {"session": "build session"}, "on_approve": "x", "live": False, "fixes": None,
        "pictures": [{"n": 1, "file": "01-a.png", "caption": AWKWARD}]}})
    text, is_error = proofmcp.proof_send(fields_of(pics, dry_run=True))
    assert not is_error and "nothing was sent or stored" in text
    assert json.dumps(AWKWARD, ensure_ascii=False) in text and json.dumps(ABOUT) in text


def test_an_unidentified_session_sends_nothing(pics, monkeypatch):
    t = Transport(monkeypatch)
    monkeypatch.setattr(proofmcp, "identify_session", lambda *a: {})
    text, is_error = proofmcp.proof_send(fields_of(pics))
    assert is_error and "could not be identified" in text and t.calls == []


# --- the tool server: MCP over stdio -----------------------------------------------------------------------------------

def rpc(*messages, call=None):
    return [proofmcp.handle(m, call=call) for m in messages]


def test_the_tool_server_lists_exactly_one_tool_named_proof_send():
    init, nothing, listing = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "1"}}},
                                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"]
    assert nothing is None
    [tool] = listing["result"]["tools"]
    assert tool["name"] == "proof_send"
    props = tool["inputSchema"]["properties"]
    assert set(props) == {"pictures", "shows", "on_approve", "live", "name", "fixes", "dry_run",
                          "to", "owner_said", "approvers", "workstream", "code", "write_name"}
    assert tool["inputSchema"]["required"] == ["pictures", "shows"]
    assert props["pictures"]["items"]["required"] == ["path", "caption"]


def test_a_call_runs_the_tool_and_an_unknown_one_or_method_is_an_error():
    seen = []
    ok, bad_tool, bad_method, ping = rpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "proof_send", "arguments": {"a": 1}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "other", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "ping"},
        call=lambda args: seen.append(args) or ("done", False))
    assert seen == [{"a": 1}] and ok["result"] == {"content": [{"type": "text", "text": "done"}], "isError": False}
    assert bad_tool["error"]["code"] == -32602 and bad_method["error"]["code"] == -32601 and ping["result"] == {}


def test_a_failed_tool_call_is_an_error_result_the_session_reads(pics, monkeypatch):
    Transport(monkeypatch)
    [reply] = rpc({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                   "params": {"name": "proof_send", "arguments": {"pictures": [], "shows": "x"}}})
    assert reply["result"]["isError"] is True and "pictures" in reply["result"]["content"][0]["text"]


def test_the_server_answers_over_a_real_pipe_with_one_json_line_each(tmp_path):
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    stdin = "".join(json.dumps(m) + "\n" for m in lines) + "not json\n"
    done = subprocess.run([sys.executable, str(Path(proofmcp.__file__))], input=stdin.encode(), capture_output=True,
                          timeout=30, env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)})
    replies = [json.loads(line) for line in done.stdout.decode().splitlines()]
    assert [r.get("id") for r in replies] == [1, 2, None]
    assert replies[0]["result"]["protocolVersion"] == "2024-11-05"
    assert replies[1]["result"]["tools"][0]["name"] == "proof_send" and replies[2]["error"]["code"] == -32700
