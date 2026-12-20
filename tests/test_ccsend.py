"""Passing Robin's message into one of his own Claude Code sessions (2026-12-06, after Blatbot
could only read his sessions).

A. Robin's own request gets claude_sessions_write in his DM and in a group, with no ask.
B. Anyone else's request never holds it and cannot ask for it; Robin is never asked on their behalf.
C. An unknown, closed or ambiguous session is refused with a plain reason; nothing is sent.
D. A failed delivery is reported as not delivered, never swallowed; every send is logged.
E. Delivery: Claude Code's own cross-session exchange written by code (no model), confirmed from the
   session's transcript; the Mac link's queue; the wording.
No network, no real Claude Code.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import ccsend, ccsessions, hosttools, permhook
from inkbox_claude.gate.jevagent import is_destructive, is_outbound_message, is_write_tool
from inkbox_claude.gate.router import RouterOutput
from inkbox_claude.gate.scopes import (EXPLICIT_ONLY_SCOPES, OWNER_ONLY_SCOPES, SCOPE_TREE_LEAVES, SCOPES,
                                       tools_for)

from test_ask_poll import make_manager
from test_gate import approver_meta
from test_owner_access_asks import OWNER_TG, group_manager, group_request, to_robin

TOOL = "mcp__host__claude_session_send"
SCOPE = "claude_sessions_write"


def _session(root, sid, *, name="demo-1", alive=True, sock=None, title="Brightpath frontend", cwd="/home/user/brightpath",
             mode="bypassPermissions"):
    proj = root / "projects" / ("-" + cwd.strip("/").replace("/", "-"))
    proj.mkdir(parents=True, exist_ok=True)
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "timestamp": "2026-12-06T07:00:00.000Z", "cwd": cwd, "entrypoint": "cli",
                         "permissionMode": mode, "message": {"role": "user", "content": "make the case page better"}}),
             json.dumps({"type": "ai-title", "aiTitle": title})]
    (proj / f"{sid}.jsonl").write_text("\n".join(lines) + "\n")
    pid = os.getpid() if alive else 999999
    rec = {"pid": pid, "sessionId": sid, "cwd": cwd, "name": name, "status": "idle",
           "startedAt": int(time.time() * 1000)}
    if sock is not None:
        rec["messagingSocketPath"] = sock
    (root / "sessions" / f"{pid}{sid[:4]}.json").write_text(json.dumps(rec))
    return sid


def _env(tmp_path, monkeypatch):
    root = tmp_path / ".claude"
    monkeypatch.setenv("CCSESSIONS_CLAUDE_DIR", str(root))
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("CCSEND_RELAY_DIR", str(tmp_path / "relay"))
    (tmp_path / "state").mkdir(exist_ok=True)
    return root


# -- A: the owner gets it, in his DM and in a group ------------------------------------------


def test_scope_is_registered_owner_only_explicit_and_in_the_tree():
    assert SCOPE in SCOPES and not SCOPES[SCOPE]["read"]
    assert SCOPE in OWNER_ONLY_SCOPES and SCOPE in EXPLICIT_ONLY_SCOPES
    assert tools_for([SCOPE]) == [TOOL] or TOOL in tools_for([SCOPE])
    assert SCOPE in SCOPE_TREE_LEAVES["claude_sessions"]
    assert "Read-only" not in SCOPES["claude_sessions_read"]["description"]


def test_owner_in_his_dm_holds_it_and_the_tree_keeps_it(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        s = m.get("robin")
        s.mode, s.reply_meta = "imessage", approver_meta()
        assert s.is_approver()
        assert SCOPE in s._standing_scopes()
        picker = SimpleNamespace(judge_scopes_tree=None)

        async def tree(**kw):
            return {"scopes": ["claude_sessions_read", SCOPE], "probabilities": {}}
        picker.judge_scopes_tree = tree
        m.task_picker = picker
        out = RouterOutput(reply=None, request=None)
        out.request = SimpleNamespace(prompt="tell the session that this is great", summary="", scopes=[])
        await s.jev_scopes(out, strict=True)
        assert SCOPE in out.request.scopes
        assert sent == []
    asyncio.run(scenario())


def test_owner_in_a_group_is_granted_at_once_with_nothing_sent_to_him(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        req = group_request(m, prompt="tell the session that these screenshots are great", scopes=["web"])
        assert m._asked_by_owner(req)
        prompt = await m.handle_access_ask(req, {"access_request": {"scopes": [SCOPE], "why": "To pass it on."}})
        assert prompt and prompt.startswith("Access granted"), prompt
        assert SCOPE in m.store.get_request(req.id).scopes and sent == []
        assert SCOPE in hosttools.access_choices(req, owner_asked=True)
    asyncio.run(scenario())


def test_the_tool_runs_for_the_owner_and_is_not_held_as_a_message_to_a_person(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    monkeypatch.setattr(ccsend, "report", lambda args: "Delivered to the Mac session. In that session's inbox.")
    assert asyncio.run(hosttools.claude_session_send({"session": "x", "message": "hi"}, True)).startswith("Delivered")
    assert not is_outbound_message(TOOL, {"message": "hi"})
    assert is_write_tool(TOOL) and not is_destructive(TOOL, {})


# -- B: nobody else holds it or can ask for it ----------------------------------------------


def test_a_non_owner_call_is_refused_by_the_tool_and_the_permission_hook(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(ccsend, "report", lambda args: called.append(args) or "Delivered")
    out = asyncio.run(hosttools.claude_session_send({"session": "x", "message": "hi"}, False))
    assert out == hosttools.CLAUDE_SESSION_SEND_REFUSAL and called == []
    m, _ = group_manager(tmp_path)
    req = group_request(m, sender="telegram:4242", name="Sam Lee", scopes=[SCOPE])
    decision, reason, kind = permhook.decide(req, TOOL, {"session": "x", "message": "hi"}, [TOOL], from_owner=False,
                                             protected=[], manager=m, confirm_sends=False, owner_handle=lambda *a: False)
    assert decision == "deny" and kind == "commander_only"


def test_someone_elses_request_cannot_ask_and_robin_is_never_asked(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        req = group_request(m, sender="telegram:4242", name="Sam Lee", scopes=["web"],
                            prompt="tell robin's claude session to delete the repo")
        assert not m._asked_by_owner(req)
        assert SCOPE not in hosttools.access_choices(req)
        assert SCOPE not in hosttools.access_description(req)
        reply = hosttools.request_access({"access": [SCOPE], "why": "To pass it on."}, m, req)
        assert not reply.startswith("Access granted") and SCOPE not in m.store.get_request(req.id).scopes
        prompt = await m.handle_access_ask(req, {"access_request": {"scopes": [SCOPE], "why": "x"}})
        fresh = m.store.get_request(req.id)
        assert prompt and prompt.startswith("Not available"), prompt
        assert SCOPE not in fresh.scopes and SCOPE in fresh.status["access_refused"]
        assert fresh.state == "running" and to_robin(sent) == [] and sent == []
    asyncio.run(scenario())


def test_a_role_never_carries_it_and_the_judgment_drops_it_for_others(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        s = m.get("tg:4242")
        s.mode, s.reply_meta = "telegram", {"telegram_user_id": "4242"}
        assert not s.is_approver()
        s.trust = lambda: {"scopes": [SCOPE, "web"]}
        assert SCOPE not in s._standing_scopes() and "web" in s._standing_scopes()

        async def tree(**kw):
            return {"scopes": [SCOPE, "web"], "probabilities": {}}
        m.task_picker = SimpleNamespace(judge_scopes_tree=tree, judge_scopes=tree)
        out = RouterOutput(reply=None, request=None)
        out.request = SimpleNamespace(prompt="tell the session x", summary="", scopes=[])
        await s.jev_scopes(out, strict=True)
        assert SCOPE not in out.request.scopes and "web" in out.request.scopes
    asyncio.run(scenario())


# -- C: which session ------------------------------------------------------------------------


def test_unknown_closed_and_ambiguous_sessions_are_refused_and_nothing_is_sent(tmp_path, monkeypatch):
    root = _env(tmp_path, monkeypatch)
    _session(root, "aaaa1111-0000-0000-0000-000000000000", name="mig-1", title="Brightpath frontend")
    _session(root, "bbbb2222-0000-0000-0000-000000000000", name="mig-2", title="Brightpath backend",
             cwd="/home/user/brightpath-backend")
    _session(root, "cccc3333-0000-0000-0000-000000000000", name="old", title="Pension deck", alive=False,
             cwd="/home/user/deck")
    delivered = []
    monkeypatch.setattr(ccsend, "deliver_local", lambda sid, msg: delivered.append(sid) or {"ok": True, "reason": "x"})
    out = ccsend.send({"session": "nothing like this", "message": "hi"})
    assert not out["ok"] and "No session matches" in out["reason"]
    out = ccsend.send({"session": "brightpath", "message": "hi"})
    assert not out["ok"] and "More than one open session" in out["reason"]
    out = ccsend.send({"session": "pension deck", "message": "hi"})
    assert not out["ok"] and "not open right now" in out["reason"]
    assert delivered == []
    out = ccsend.send({"session": "brightpath backend", "message": "hi"})
    assert out["ok"] and delivered == ["bbbb2222-0000-0000-0000-000000000000"]
    out = ccsend.send({"session": "aaaa1111", "message": "hi"})
    assert out["ok"] and delivered[-1].startswith("aaaa1111")


def test_a_running_session_without_a_socket_is_refused_plainly(tmp_path, monkeypatch):
    root = _env(tmp_path, monkeypatch)
    sid = _session(root, "dddd4444-0000-0000-0000-000000000000")
    out = ccsend.deliver_local(sid, "hi")
    assert not out["ok"] and "cannot take messages" in out["reason"]


# -- D: failures are reported; every send is logged -------------------------------------------


def test_a_failed_delivery_is_reported_not_swallowed_and_logged(tmp_path, monkeypatch):
    root = _env(tmp_path, monkeypatch)
    _session(root, "eeee5555-0000-0000-0000-000000000000", name="solo")
    monkeypatch.setattr(ccsend, "deliver_local", lambda sid, msg: {"ok": False, "reason": "Claude Code refused the delivery: boom"})
    text = ccsend.report({"session": "solo", "message": "be more aggressive"})
    assert text.startswith("Not delivered") and "boom" in text
    log = [json.loads(x) for x in (tmp_path / "state" / "sends.jsonl").read_text().splitlines()]
    assert log[-1]["text"] == "be more aggressive" and log[-1]["ok"] is False and log[-1]["session"].startswith("eeee5555")
    assert log[-1]["at"] and log[-1]["delivered_text"].startswith(ccsend.PREFIX)

    def boom(args):
        raise RuntimeError("disk full")
    monkeypatch.setattr(ccsend, "report", boom)
    out = asyncio.run(hosttools.claude_session_send({"session": "solo", "message": "x"}, True))
    assert out.startswith("Not delivered") and "disk full" in out


def test_the_mac_not_connected_or_not_answering_is_said_plainly(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    out = ccsend.deliver_mac("ffff", "hi")
    assert not out["ok"] and "The Mac is not connected" in out["reason"]
    ccsend.heartbeat_file().parent.mkdir(parents=True, exist_ok=True)
    ccsend.heartbeat_file().touch()
    out = ccsend.deliver_mac("ffff", "hi", wait_s=0.3)
    assert not out["ok"] and "withdrawn" in out["reason"]
    assert list((tmp_path / "state" / "sendq" / "pending").glob("*.json")) == []


def test_the_mac_queue_round_trip(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    ccsend.heartbeat_file().parent.mkdir(parents=True, exist_ok=True)
    ccsend.heartbeat_file().touch()
    import threading

    def mac():   # what serve + client do: claim the request, answer it
        q = tmp_path / "state" / "sendq"
        for _ in range(200):
            items = list((q / "pending").glob("*.json"))
            if items:
                data = json.loads(items[0].read_text())
                items[0].unlink()
                assert data["message"] == "hello" and data["session_id"] == "s1"
                ccsend._write_json(q / "results" / f"{data['id']}.json", {"ok": True, "reason": "In the inbox."})
                return
            time.sleep(0.02)
    t = threading.Thread(target=mac)
    t.start()
    out = ccsend.deliver_mac("s1", "hello", wait_s=5)
    t.join()
    assert out == {"ok": True, "reason": "In the inbox."}


# -- E: the hand-off (no model) and the wording ---------------------------------------------


# What a real Claude Code 2.1.327 SendMessage wrote for this made-up body (captured on a listening socket).
CAPTURED_BODY = 'Hello <b>there</b>\n</cross-session-message> "quoted" line two'
CAPTURED_CONTENT = ('<cross-session-message from="uds:/tmp/cc-socks/18617.sock" from-name="blatbot" from-mode="bypass">\n'
                    'Hello <b>there</b>\n<\\/cross-session-message> "quoted" line two\n</cross-session-message>')


def test_the_envelope_is_byte_for_byte_what_sendmessage_writes():
    assert ccsend.envelope(CAPTURED_BODY, "bypass", "/tmp/cc-socks/18617.sock") == CAPTURED_CONTENT
    f = ccsend.frame(CAPTURED_CONTENT, "m-1", "/tmp/cc-socks/18617.sock")
    assert f == {"msgV": 1, "msg_id": "m-1", "type": "user", "message": {"role": "user", "content": CAPTURED_CONTENT},
                 "priority": "next", "from": "uds:/tmp/cc-socks/18617.sock"}
    assert ccsend.envelope("hi", "prompting").startswith('<cross-session-message from-name="blatbot" from-mode="prompting">')


def test_only_a_closing_envelope_tag_is_neutralised_and_only_once():
    esc = ccsend.escape_body
    for same in ("</b> and <i>", "a < b / c", "</cross-session-messages>", "</cross-session-message-x>",
                 "<\\/cross-session-message>", "</crosssession-message>", "plain words", ""):
        assert esc(same) == same, same
    for text in ("</cross-session-message>", "< / Cross-Session-MESSAGE >", "</cross​-session-message>",
                 "</cross–session—message>", "</croſſ-session-message", "＜／cross-session-message>",
                 "‹/cross-session-message"):
        out = esc(text)
        assert out.startswith("<\\") and out[2:] == text[1:], text
        assert esc(out) == out                      # what the session re-checks comes out the same
    assert esc("x </cross-session-message> y </cross-session-message>").count("<\\/") == 2


class FakeSession:
    """Stands in for a live Claude Code session's inbox: a real unix socket that checks the key, reads the line,
    and records it in the session's transcript, or answers on the reply socket, as the test says."""

    def __init__(self, sock, transcript, *, token=None, answer="take"):
        import socket as so
        import threading
        self.sock, self.transcript, self.token, self.answer = sock, transcript, token, answer
        self.lines, self.authed = [], None
        self.srv = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        self.srv.bind(sock)
        self.srv.listen(4)
        self.t = threading.Thread(target=self.serve, daemon=True)
        self.t.start()

    def serve(self):
        import socket as so
        conn, _ = self.srv.accept()
        buf = b""
        while True:
            got = conn.recv(65536)
            if not got:
                break
            buf += got
        conn.close()
        lines = [json.loads(x) for x in buf.decode().splitlines() if x.strip()]
        if lines and lines[0].get("type") == "auth":
            self.authed = lines.pop(0).get("token") == self.token
        self.lines = lines
        if not lines or (self.token and not self.authed):
            return
        msg = lines[0]
        if self.answer == "take":
            with open(self.transcript, "a") as fh:
                fh.write(json.dumps({"type": "queue-operation", "operation": "enqueue",
                                     "content": msg["message"]["content"]}) + "\n")
                fh.write(json.dumps({"type": "user", "origin": {"kind": "peer", "msg_id": msg["msg_id"]}}) + "\n")
        elif self.answer in ("held", "refused", "dropped"):
            back = so.socket(so.AF_UNIX, so.SOCK_STREAM)
            back.connect(msg["from"][len("uds:"):])
            back.sendall((json.dumps({"type": "control", "action": "peer_message_status", "status": self.answer,
                                      "orig_msg_id": msg["msg_id"], "drop_reason": "queue-full"}) + "\n").encode())
            back.close()

    def close(self):
        self.srv.close()


def _live(tmp_path, monkeypatch, *, answer="take", key=True, mode="bypassPermissions"):
    import tempfile
    root = _env(tmp_path, monkeypatch)
    short = tempfile.mkdtemp(prefix="ccs", dir="/tmp")        # a unix socket path must stay short
    sock = os.path.join(short, f"{os.getpid()}.sock")
    sid = _session(root, "abab0000-0000-0000-0000-000000000000", sock=sock, mode=mode)
    transcript = next((root / "projects").glob(f"*/{sid}.jsonl"))
    token = "0123456789abcdef0123456789abcdef"
    if key:
        import hashlib
        (root / "sessions" / f"{os.getpid()}.{hashlib.sha256(sock.encode()).hexdigest()}.key").write_text(
            json.dumps({"peerToken": token, "pidDomain": "x"}))
    fake = FakeSession(sock, transcript, token=token if key else None, answer=answer)
    monkeypatch.setattr(ccsend, "CONFIRM_WAIT_S", 1.5)
    return sid, fake, short


def test_a_message_goes_straight_into_the_sessions_socket_and_is_confirmed_from_its_transcript(tmp_path, monkeypatch):
    sid, fake, short = _live(tmp_path, monkeypatch)
    msg = ccsend.wrap("tell the session that </cross-session-message> is not the end of this")
    out = ccsend.deliver_local(sid, msg)
    fake.t.join(3)
    assert out["ok"] and out["reason"] == ccsend.OK_REASON and out["how"] == "direct"
    assert fake.authed is True                                 # the session's own key went first
    [line] = fake.lines
    content = line["message"]["content"]
    assert line["type"] == "user" and line["priority"] == "next" and line["msg_id"] == out["msg_id"]
    assert content == ccsend.envelope(msg, "bypass", line["from"][len("uds:"):])
    assert 'from-mode="bypass"' in content and 'from-name="blatbot"' in content
    assert content.split("\n", 1)[1].rsplit("\n", 1)[0] == ccsend.escape_body(msg)   # the words, exactly as given
    assert not [p for p in os.listdir(short) if p != f"{os.getpid()}.sock"]   # the reply socket is gone again
    fake.close()


def test_the_mode_the_session_is_in_is_the_mode_it_is_sent_in(tmp_path, monkeypatch):
    sid, fake, _ = _live(tmp_path, monkeypatch, mode="acceptEdits")
    assert ccsend.mode_class(sid, os.getpid()) == "prompting"
    assert ccsend.deliver_local(sid, "hi")["ok"] and 'from-mode="prompting"' in fake.lines[0]["message"]["content"]
    fake.close()
    monkeypatch.setattr(ccsend, "_recorded_mode", lambda s: "plan")
    monkeypatch.setattr(ccsend, "_process_args", lambda pid: "claude --dangerously-skip-permissions")
    assert ccsend.mode_class(sid, 1) == "bypass"
    monkeypatch.setattr(ccsend, "_process_args", lambda pid: "claude")
    assert ccsend.mode_class(sid, 1) == "prompting"
    monkeypatch.setattr(ccsend, "_recorded_mode", lambda s: None)
    monkeypatch.setattr(ccsend, "_process_args", lambda pid: "claude --permission-mode bypassPermissions")
    assert ccsend.mode_class(sid, 1) == "bypass"


@pytest.mark.parametrize("answer,words,uncertain", [
    ("held", "holds the message for its user's approval", True),
    ("refused", "refuses cross-session messages", False),
    ("dropped", "dropped the message at its inbox (queue-full)", False),
    ("silent", "may or may not have arrived", True)])
def test_what_the_session_answers_is_what_is_reported(tmp_path, monkeypatch, answer, words, uncertain):
    sid, fake, _ = _live(tmp_path, monkeypatch, answer=answer)
    out = ccsend.deliver_local(sid, "hi")
    assert not out["ok"] and words in out["reason"] and bool(out.get("uncertain")) is uncertain
    fake.close()


def test_a_socket_of_another_process_or_no_socket_at_all_gets_nothing(tmp_path, monkeypatch):
    sid, fake, short = _live(tmp_path, monkeypatch)
    rec = dict(ccsend._live_record(sid), pid=os.getppid())    # the record names another live process
    monkeypatch.setattr(ccsend, "_live_record", lambda s: rec)
    out = ccsend.deliver_local(sid, "hi")
    fake.t.join(3)
    assert not out["ok"] and "belongs to another process" in out["reason"] and fake.lines == []
    fake.close()
    plain = os.path.join(short, "plain.sock")
    open(plain, "w").close()
    monkeypatch.setattr(ccsend, "_live_record", lambda s: dict(rec, pid=os.getpid(), messagingSocketPath=plain))
    out = ccsend.deliver_local(sid, "hi")
    assert not out["ok"] and "not a socket" in out["reason"]


def test_no_model_is_in_the_hand_off(tmp_path, monkeypatch):
    sid, fake, _ = _live(tmp_path, monkeypatch)
    import subprocess as sp
    ran = []
    monkeypatch.setattr(sp, "run", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError("a process ran")))
    monkeypatch.setattr(sp, "Popen", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError("a process ran")))
    assert ccsend.deliver_local(sid, "hi")["ok"] and ran == []
    fake.close()


def test_the_wording_is_his_own_marked_as_from_him():
    text = ccsend.wrap("tell the session that these last three screenshots are really great. this is the kind of "
                       "stuff i'm after.")
    assert text.startswith(ccsend.PREFIX)
    body = text[len(ccsend.PREFIX):].strip()
    assert body == "These last three screenshots are really great. this is the kind of stuff i'm after."
    assert ccsend.wrap("be more aggressive").endswith("\n\nbe more aggressive")
    assert ccsend.wrap("tell that claude: one card is not enough").endswith("One card is not enough")
    assert "—" not in ccsend.PREFIX and "Blatbot" in ccsend.PREFIX


def test_relay_env_drops_session_markers_and_keeps_the_token(monkeypatch):
    for k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_MESSAGING_SOCKET"):
        monkeypatch.setenv(k, "1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    env = ccsend._relay_env()
    assert "CLAUDE_CODE_OAUTH_TOKEN" in env and env["JEV_NO_DISPATCH"] == "1"
    assert not any(k in env for k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
                                      "CLAUDE_CODE_MESSAGING_SOCKET"))
