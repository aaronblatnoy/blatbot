"""A review of a proof is sent into its session by a tool, driven by the review's event (gate/reviewsend.py).

The owner (2026-12-19): "i would like for there to be a tool to send comments / approvals / disapprovals to an open
session. the way this works is that when the message reaches me on telegram it has the metadata of how to reach that
session encoded. then when i click approve/disapprove/comment, it basically comes in as an event saying pass the
message to so and so session (information attached) and then the runner sends the message." And: "and in the send
through blatbot tool the session need to attach its info".

Nothing here reaches a real session, chat or machine: the relay is a stand-in that records what it was given, every
Bot API call is replaced, and every session, machine, folder and proof is invented."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import proofmcp
from inkbox_claude.gate import ccsend, localproof, proofinbox, proofreview, reviewsend, sessionloop
from test_proof_review import CAPTION, env, press, say, the_item  # noqa: F401
from test_proof_review_inbox import queued, send  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
REACH = {"session_id": SID, "host": "laptop", "session": "laptop build", "agent": "worker-2",
         "cwd": "/work/example-app"}


class Relay:
    """Stands in for the checked cross-session send: records each send and answers what the test says."""

    def __init__(self, *answers):
        self.sends, self.answers = [], list(answers) or [{"ok": True, "reason": "in its inbox"}]
        self.online = True                       # whether the machine's link is connected right now

    def __call__(self, host, session_id, text):
        self.sends.append({"host": host, "session_id": session_id, "text": text})
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.fixture
def relay(monkeypatch):
    """The invented machine "laptop" is one the relay reaches over the machine's link."""
    monkeypatch.setenv("REVIEWSEND_LINK_HOSTS", "laptop")
    r = Relay()
    monkeypatch.setattr(reviewsend, "deliver", r)
    monkeypatch.setattr(reviewsend, "connected", lambda host: r.online)
    return r


def decided(env, event):
    """The inbox reaches a released review: the timer handler, then the sends it started in the background."""
    async def go():
        out = await env.m.handle_timer_event({"meta_json": json.dumps(event["meta"])})
        await reviewsend.settle()
        return out
    return asyncio.run(go())


def commented(env, queued, words="the heading is cut off"):
    send(env, **{"from": REACH})
    press(env, "Comment")
    say(env, words)
    env.m.execute = AsyncMock()
    return the_item(env)["id"]


def decided_only(env, queued, monkeypatch):
    """Decide queues the item; the runner's own send is held back, so the test chooses who carries it first."""
    with monkeypatch.context() as m:
        m.setattr(reviewsend, "after_decide", lambda *a, **k: {"started": False})
        asyncio.run(env.m.handle_timer_event({"meta_json": json.dumps(queued[-1]["meta"])}))


def session_rows(env):
    return env.m.store.session_outbox(statuses=("queued", "sent", "delivered", "failed"))


def told(env):
    return [m[1] for m in env.sent if str(m[1]).startswith("Not delivered")]


def sync(env, **extra):
    return asyncio.run(localproof.sync(env.m, {"host": "laptop", **extra}))


def run(coro):
    async def go():
        out = await coro
        await reviewsend.settle()
        return out
    return asyncio.run(go())


# --- the send attaches how to reach the session, and it is kept with the proof ------------------------------

def test_the_whole_reach_is_kept_on_the_proof_and_on_its_own_outbox_row(env):
    out = send(env, **{"from": REACH})
    item = the_item(env)
    assert item["from"] == REACH
    row = env.m.store.get_outbox(int(item["outbox_id"]))
    meta = json.loads(row["meta_json"])
    # On the message his buttons are under, readable as the row's own meta: never a socket (it changes on restart).
    assert meta["proof_review"]["reach"] == REACH
    assert not any("sock" in k for k in meta["proof_review"]["reach"])
    # The button itself still carries only the proof's id, within Telegram's 64 bytes.
    datas = [b["callback_data"] for r in meta["telegram_buttons"] for b in r]
    assert all(len(d.encode()) <= 64 and out["review_id"] in d for d in datas)


def test_a_send_from_a_session_that_cannot_say_who_it_is_is_refused(env):
    for sender, words in (({"session": "laptop build"}, "must carry its origin"),
                          ({"session_id": SID}, "not the machine it runs on")):
        with pytest.raises(localproof.Refused) as err:
            asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": CAPTION, "from": sender}))
        assert words in str(err.value)
    assert env.sent == []


def test_the_old_send_script_path_takes_the_agent_and_the_folder_too(tmp_path, monkeypatch):
    seen = {}

    def fake(path, caption, **kw):
        seen.update(kw.get("sender") or {})
        return {"ok": True, "message_id": "55"}
    monkeypatch.setattr(localproof, "send_local", fake)
    shot = tmp_path / "a.png"
    shot.write_bytes(b"x")
    code = localproof.main([str(shot), "Panel", "--live", "--session-id", SID, "--session-host", "laptop",
                            "--session", "laptop build", "--session-agent", "worker-2",
                            "--session-cwd", "/work/example-app"])
    assert code == 0 and seen == REACH


def test_proof_send_attaches_the_folder_from_the_sessions_record_and_the_calling_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    (tmp_path / "claude" / "sessions" / "4242.json").write_text(json.dumps(
        {"pid": 4242, "sessionId": SID, "name": "laptop build", "cwd": "/work/example-app", "status": "busy"}))
    assert proofmcp.identify_session(4242) == {"session_id": SID, "host": "laptop", "session": "laptop build",
                                               "cwd": "/work/example-app"}
    assert proofmcp.calling_agent({"claudecode/agentId": "worker-2"}) == "worker-2"
    assert proofmcp.calling_agent({"something/else": "x"}) == ""
    got = {}

    def deliver(fields, sender):
        got.update(sender)
        return {"ok": True, "review_id": "0a1b2c3d", "message_id": "55"}
    monkeypatch.setattr(proofmcp, "identify_session", lambda *a: {"session_id": SID, "host": "laptop",
                                                                    "session": "laptop build",
                                                                    "cwd": "/work/example-app"})
    monkeypatch.setattr(proofmcp, "deliver", deliver)
    pic = tmp_path / "a.png"
    pic.write_bytes(b"x")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "proof_send", "_meta": {"claudecode/agentId": "worker-2"},
                      "arguments": {"pictures": [{"path": str(pic), "caption": "Panel"}],
                                    "shows": "the deal panel margin on phones, fixed", "live": True}}}
    proofmcp.handle(msg)
    assert got == REACH
    # A session that cannot say who it is sends nothing.
    got.clear()
    monkeypatch.setattr(proofmcp, "identify_session", lambda *a: {})
    text, is_error = proofmcp.proof_send(msg["params"]["arguments"])
    assert is_error and "could not be identified" in text and got == {}


def test_a_claim_after_the_send_completes_the_reach_without_calling_its_origin_missing(env):
    out = send(env, **{"from": {"session_id": SID, "host": "laptop", "session": "laptop build"}})
    got = proofreview.claim(env.m.store, out["message_id"], REACH)
    assert got["ok"] and got["changed"] is False and got["completed"] == ["agent", "cwd"]
    assert the_item(env)["from"] == REACH
    assert proofinbox._check_origins([got]) == []          # nothing is logged as a proof sent with no origin


# --- his tap arrives as an event that says what it is for --------------------------------------------------

def test_his_tap_enters_as_pass_this_review_to_this_session_with_the_reach_and_the_call(env, queued):
    token = commented(env, queued)
    meta = queued[-1]["meta"]
    plan = meta["pass_to_session"]
    assert plan["do"] == "pass this review to this session" and plan["to"] == REACH
    assert plan["review"]["proof"] == token and plan["review"]["verdict"] == "comment"
    assert plan["review"]["words"] == "the heading is cut off"
    assert plan["call"] == {"tool": reviewsend.TOOL, "args": {"proof": token, "review": 1, "verdict": "comment",
                                                              "words": "the heading is cut off"}}


def test_an_approve_event_names_what_approve_ships(env, queued):
    send(env, **{"from": REACH, "on_approve": "merge PR #12 and deploy"})
    press(env, "Approve")
    plan = queued[-1]["meta"]["pass_to_session"]
    assert plan["review"]["on_approve"] == "merge PR #12 and deploy" and plan["review"]["ships"] is True
    assert plan["call"]["args"]["on_approve"] == "merge PR #12 and deploy"


def test_the_runner_makes_the_events_call_and_the_session_gets_the_review_as_the_hooks_would_give_it(
        env, queued, relay):
    token = commented(env, queued)
    assert decided(env, queued[-1]) == "open"
    [send_] = relay.sends
    [row] = session_rows(env)
    payload = sessionloop.item_of(row)["payload"]
    assert send_["session_id"] == SID and send_["host"] == "laptop"
    assert send_["text"] == proofinbox.render(payload)          # the same words, the whole payload under them
    assert "His words, exactly: \"the heading is cut off\"" in send_["text"] and "```json" in send_["text"]
    assert row["status"] == "delivered"
    assert sessionloop.item_of(row)["delivered"]["how"] == "message"
    assert the_item(env)["reviews"][0]["delivery"]["state"] == "delivered"
    # Given once: the machine's job is handed nothing for it now.
    assert sync(env)["items"] == []
    assert token


def test_the_call_runs_with_the_events_arguments_exactly_and_a_changed_one_sends_nothing(env, queued, relay):
    commented(env, queued)
    event = json.loads(json.dumps(queued[-1]))
    event["meta"]["pass_to_session"]["call"]["args"]["words"] = "something he never said"
    decided(env, event)
    assert relay.sends == []
    [row] = session_rows(env)
    assert row["status"] == "queued"                            # left to the machine's job, untouched


@pytest.mark.parametrize("status", ["idle", "waiting", "shell", "busy", "a-name-not-known-today"])
def test_delivery_does_not_depend_on_what_the_session_is_doing(tmp_path, monkeypatch, status):
    """The relay's own check of a live session: whatever Claude Code says it is doing, the same one send."""
    sock = tmp_path / "s.sock"
    sock.write_text("")
    monkeypatch.setattr(ccsend, "_live_record", lambda sid: {"sessionId": sid, "status": status,
                                                             "messagingSocketPath": str(sock)})
    monkeypatch.setattr(ccsend, "mode_class", lambda sid, pid: "prompting")
    calls = []
    monkeypatch.setattr(ccsend, "hand_off", lambda rec, sid, m, mode: calls.append((rec["messagingSocketPath"], m, mode))
                        or {"ok": True, "reason": "x"})
    assert ccsend.deliver_local(SID, "hello")["ok"] and calls == [(str(sock), "hello", "prompting")]


def test_a_session_here_is_sent_to_directly_and_one_on_the_machine_over_its_link(monkeypatch):
    monkeypatch.setenv("REVIEWSEND_LOCAL_HOSTS", "box-1")
    monkeypatch.setenv("REVIEWSEND_LINK_HOSTS", "laptop")
    assert reviewsend.machine_of("box-1") == "here" and reviewsend.machine_of("Laptop") == "machine"
    assert reviewsend.machine_of("somewhere else") == "" and reviewsend.machine_of("") == ""


def test_the_real_send_goes_by_machine_and_marks_an_ended_session(monkeypatch):
    monkeypatch.setenv("REVIEWSEND_LOCAL_HOSTS", "box-1")
    monkeypatch.setenv("REVIEWSEND_LINK_HOSTS", "laptop")
    gone = "That session is not open right now (no running Claude Code process), so nothing was sent."
    here, there = [], []
    monkeypatch.setattr(ccsend, "deliver_local", lambda sid, t: here.append(sid) or {"ok": False, "reason": gone})
    monkeypatch.setattr(ccsend, "deliver_mac", lambda sid, t: there.append(sid) or {"ok": True, "reason": "x"})
    assert reviewsend.send_once("box-1", SID, "t") == {"ok": False, "ended": True, "reason": gone}
    assert reviewsend.send_once("laptop", SID, "t")["ok"] and here == [SID] and there == [SID]
    assert reviewsend.send_once("elsewhere", SID, "t")["skip"] is True


# --- given once ------------------------------------------------------------------------------------------

def test_relay_first_then_the_job_the_job_is_handed_nothing_and_withdraws_a_copy(env, queued, relay, tmp_path,
                                                                                  monkeypatch):
    commented(env, queued)
    decided_only(env, queued, monkeypatch)
    [row] = session_rows(env)
    rid = int(row["id"])
    # The relay holds it (a send in flight): sync hands it to no machine meanwhile.
    assert reviewsend.take(env.m.store, rid, by="event")
    assert sync(env)["items"] == []
    out = run(reviewsend._relay(env.m, rid, "event"))
    assert out["delivered"] and env.m.store.get_outbox(rid)["status"] == "delivered"
    answer = sync(env)
    assert answer["items"] == []
    # A copy the machine had written earlier for it is withdrawn unread on its next round.
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    (tmp_path / "claude" / "sessions" / "s.json").write_text(json.dumps(
        {"pid": os.getpid(), "sessionId": SID, "status": "busy", "updatedAt": time.time()}))
    (tmp_path / "inbox" / SID).mkdir(parents=True)
    (tmp_path / "inbox" / SID / f"ob{rid}.json").write_text(json.dumps({"outbox_id": rid, "payload": {}}))
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps(answer))
    proofinbox.cycle(feed=feed, out=tmp_path / "out.jsonl")
    assert sorted(os.listdir(tmp_path / "inbox" / SID)) == [f"ob{rid}.withdrawn"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": SID, "tool_name": "Read"})))
    assert proofinbox.take(SID, "tool round") == ""          # nothing is given a second time
    assert len(relay.sends) == 1


def test_job_first_then_relay_the_relay_leaves_it_to_the_job(env, queued, relay, monkeypatch):
    commented(env, queued)
    decided_only(env, queued, monkeypatch)
    [handed] = sync(env)["items"]                               # the machine's job was handed it first
    out = run(reviewsend.perform(env.m, queued[-1]["meta"]["pass_to_session"]["call"]["args"]))
    assert not out["delivered"] and out["reason"] == "the machine's own job already carries it"
    assert relay.sends == []
    rep = {"outbox_id": handed["outbox_id"], "state": "sent", "to": {"session_id": SID}}
    sync(env, reports=[rep])
    assert run(reviewsend.retry_due(env.m, now=time.time() + 10 ** 6)) == 0
    sync(env, reports=[dict(rep, state="delivered", how="tool round")])
    assert env.m.store.get_outbox(handed["outbox_id"])["status"] == "delivered" and relay.sends == []


def test_relay_fails_then_the_job_carries_it_once(env, queued, relay):
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    rid = int(row["id"])
    assert row["status"] == "queued" and row["last_error"] == "Claude Code refused it"
    relay_rec = sessionloop.item_of(row)["relay"]
    assert relay_rec["tries"] == 1 and relay_rec["next"] > time.time() and not relay_rec.get("until")
    assert [s["state"] for s in sessionloop.item_of(row)["states"]] == ["queued", "retried"]
    [handed] = sync(env)["items"]                               # the machine's job may carry it meanwhile
    assert handed["outbox_id"] == rid
    sync(env, reports=[{"outbox_id": rid, "state": "sent", "to": {"session_id": SID}}])
    assert run(reviewsend.retry_due(env.m, now=time.time() + 10 ** 6)) == 0   # the job carries it: no second send
    sync(env, reports=[{"outbox_id": rid, "state": "delivered", "how": "wake", "to": {"session_id": SID}}])
    assert env.m.store.get_outbox(rid)["status"] == "delivered" and len(relay.sends) == 1 and told(env) == []


def test_every_failed_try_logs_its_reason(env, queued, relay, caplog):
    relay.answers = [{"ok": False, "reason": "That session's message socket did not answer (Connection refused), so "
                                             "nothing was sent."}]
    commented(env, queued)
    with caplog.at_level("INFO", logger="inkbox_claude.gate.reviewsend"):
        decided(env, queued[-1])
    [line] = [r.getMessage() for r in caplog.records if "not delivered yet" in r.getMessage()]
    assert line.startswith("[reviewsend] a review was not delivered yet (try 1 of 6): ")
    assert "did not answer (Connection refused)" in line


def test_relay_fails_for_good_and_he_is_told_once_under_the_proof(env, queued, relay):
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    rid = int(row["id"])
    later = time.time()
    for _ in range(reviewsend.RELAY_TRIES + 2):
        later += 10 ** 5
        run(reviewsend.retry_due(env.m, now=later))
    assert len(relay.sends) == reviewsend.RELAY_TRIES
    final = env.m.store.get_outbox(rid)
    assert final["status"] == "failed" and final["last_error"] == "Claude Code refused it"
    [line] = told(env)
    assert line.startswith("Not delivered to the session that sent") and "Claude Code refused it" in line
    assert SID not in line and "laptop build" not in line         # no ids, no session names in what he reads
    reply_to = next(m[3] for m in env.sent if m[1] == line).get("telegram_reply_to")
    assert reply_to == the_item(env)["message_id"]                  # a reply under the proof
    assert sync(env)["items"] == []


def test_a_session_that_has_ended_is_failed_at_once_and_he_is_told_once(env, queued, relay):
    relay.answers = [{"ok": False, "ended": True, "reason": "That session is not open right now (no running Claude "
                                                            "Code process), so nothing was sent."}]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    assert row["status"] == "failed" and "the session has ended" in row["last_error"]
    assert sessionloop.item_of(row)["ended"] is True
    assert len(told(env)) == 1
    # It runs again: the machine reports it, and the item is queued to be carried again (as before).
    sync(env, reports=[{"outbox_id": int(row["id"]), "state": "requeue", "to": {"session_id": SID}}])
    assert env.m.store.get_outbox(int(row["id"]))["status"] == "queued"


def test_a_machine_the_relay_does_not_reach_is_left_to_its_job_at_once(env, queued, monkeypatch):
    sends = []
    monkeypatch.setattr(reviewsend, "deliver", lambda *a: sends.append(a) or {"ok": True})
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    assert sends == [] and row["status"] == "queued" and sessionloop.item_of(row)["relay"]["skip"] is True
    assert [i["outbox_id"] for i in sync(env)["items"]] == [row["id"]]


# --- an Approve the relay gave is still held at Stop until acted on ------------------------------------

def test_an_approve_given_by_the_relay_holds_the_session_at_stop_until_acted_on(env, queued, relay, tmp_path,
                                                                                 monkeypatch, capsys):
    send(env, **{"from": REACH, "on_approve": "merge PR #12 and deploy"})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    decided(env, queued[-1])
    token = the_item(env)["id"]
    answer = sync(env)
    assert [(g["id"], g["n"], g["session_id"]) for g in answer["given"]] == [(token, 1, SID)]
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    (tmp_path / "claude" / "sessions" / "s.json").write_text(json.dumps(
        {"pid": os.getpid(), "sessionId": SID, "status": "idle", "updatedAt": time.time()}))
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps(answer))
    proofinbox.cycle(feed=feed, out=tmp_path / "out.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": SID})))
    proofinbox.hook("stop")
    held = json.loads(capsys.readouterr().out)
    assert held["decision"] == "block" and f"review {token}" in held["reason"]
    # Acted on (acted.sh): the hold lets go, and the next round does not raise it again.
    proofinbox._settle_owed(SID, token)
    proofinbox.cycle(feed=feed, out=tmp_path / "out.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": SID})))
    proofinbox.hook("stop")
    assert capsys.readouterr().out == ""


# --- the tool, for a run of his own ---------------------------------------------------------------------

class Request:
    original_message = "tell the session that sent the checkout proof to make the heading bigger"


def test_the_tool_passes_his_words_and_says_whether_it_arrived(env, relay, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    send(env, **{"from": REACH})
    token = the_item(env)["id"]
    line = run(reviewsend.run_tool({"proof": token, "words": "make the heading bigger"}, env.m, Request(), True))
    assert line.startswith("Delivered to the session that sent") and SID not in line
    review = the_item(env)["reviews"][0]
    assert (review["verdict"], review["words"]) == ("comment", "make the heading bigger")
    assert "His words, exactly: \"make the heading bigger\"" in relay.sends[0]["text"]
    assert [r["status"] for r in session_rows(env)] == ["delivered"]


def test_the_tool_is_the_owners_only_and_an_approve_is_only_his_button(env, relay, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    send(env, **{"from": REACH})
    token = the_item(env)["id"]
    assert run(reviewsend.run_tool({"proof": token, "words": "ship it"}, env.m, Request(), False)) == reviewsend.REFUSAL
    line = run(reviewsend.run_tool({"proof": token, "words": "ship it", "verdict": "approve"}, env.m, Request(), True))
    assert "only with the button under the proof" in line
    assert relay.sends == [] and the_item(env)["reviews"] == []
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "0")
    assert "not switched on" in run(reviewsend.run_tool({"proof": token, "words": "x"}, env.m, Request(), True))


def test_the_tool_says_plainly_when_it_could_not_arrive(env, relay, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    send(env, **{"from": REACH})
    token = the_item(env)["id"]
    line = run(reviewsend.run_tool({"proof": token, "words": "bigger heading"}, env.m, Request(), True))
    assert line.endswith("Claude Code refused it. It stays queued and is tried again.")
    relay.online = False
    relay.answers = [OFFLINE]
    line = run(reviewsend.run_tool({"proof": token, "words": "and the logo"}, env.m, Request(), True))
    assert line == reviewsend.waiting_line()


def test_the_tool_is_registered_where_the_session_tools_are():
    from inkbox_claude.gate import hosttools, scopes
    assert reviewsend.TOOL in scopes.TOOL_PURPOSE and reviewsend.TOOL in hosttools.OWN_NOT_SENDS
    text = open(os.path.join(os.path.dirname(__file__), "fixtures", "instance", "scopes.yaml")).read()
    block = text[text.index("  claude_sessions_write:"):text.index("  mac_work_change:")]
    assert "owner_only: true" in block and reviewsend.TOOL in block


def test_a_send_cut_off_by_a_restart_is_tried_again_once_its_hold_runs_out(env, queued, relay, monkeypatch):
    commented(env, queued)
    decided_only(env, queued, monkeypatch)
    [row] = session_rows(env)
    rid = int(row["id"])
    long_ago = time.time() - reviewsend.HOLD_S - 5
    assert reviewsend.take(env.m.store, rid, by="event", now=long_ago)        # taken, then the gateway restarted
    assert run(reviewsend.retry_due(env.m)) == 1
    assert env.m.store.get_outbox(rid)["status"] == "delivered" and len(relay.sends) == 1


# --- what he reads carries none of it; the backend record carries all of it ---------------------------------

def _his_texts(env):
    """Every text he reads: each message and caption sent to him, each tap answer, each button label shown."""
    from inkbox_claude import telegram
    texts = [str(m[1] or "") for m in env.sent]
    texts += [str((m[3] or {}).get("caption") or "") for m in env.sent]
    texts += [str(c.args[1]) for c in telegram.answer_tap.call_args_list if len(c.args) > 1]
    for c in telegram.edit_buttons.call_args_list:
        texts += [b["text"] for row in c.args[2] for b in row]
    for m in env.sent:
        texts += [b["text"] for row in (m[3] or {}).get("telegram_buttons") or [] for b in row]
    return texts


@pytest.mark.parametrize("outcome", ["ended", "fails for good", "delivered"])
def test_he_never_sees_the_reach_or_any_id_while_the_backend_record_keeps_all_of_it(env, queued, relay, outcome):
    if outcome == "ended":
        relay.answers = [{"ok": False, "ended": True, "reason": "That session is not open right now (no running "
                                                                "Claude Code process), so nothing was sent."}]
    elif outcome == "fails for good":
        relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    token = commented(env, queued)
    decided(env, queued[-1])
    if outcome == "fails for good":
        later = time.time()
        for _ in range(reviewsend.RELAY_TRIES):
            later += 10 ** 5
            run(reviewsend.retry_due(env.m, now=later))
    [row] = session_rows(env)
    texts = _his_texts(env)
    assert texts and (outcome == "delivered" or told(env))
    secret = [SID, SID[:8], token, "laptop", "worker-2", "/work/example-app", "example-app", "laptop build",
              f"ob{row['id']}", f"#{row['id']}", "outbox", "session id", "session_id"]
    for text in texts:
        for s in secret:
            assert s not in text, (s, text)
    # The backend keeps every field: on the proof's record, on its own Outbox row, and on the review's item.
    item = the_item(env)
    assert item["from"] == REACH
    assert json.loads(env.m.store.get_outbox(int(item["outbox_id"]))["meta_json"])["proof_review"]["reach"] == REACH
    origin = sessionloop.item_of(env.m.store.get_outbox(int(row["id"])))["payload"]["origin"]
    assert {k: origin[k] for k in REACH} == REACH
    # The session itself still reads the whole payload.
    if relay.sends:
        assert SID in relay.sends[0]["text"] and "/work/example-app" in relay.sends[0]["text"]


# --- what he is told after his words is what happened --------------------------------------------------------

WHO = f"the session that sent “{CAPTION}”"


def _lines(env, start):
    return [str(m[1]) for m in env.sent if str(m[1]).startswith(start)]


def test_delivered_at_once_he_is_told_it_reached_the_session_and_nothing_more(env, relay, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    send(env, **{"from": REACH})
    token = the_item(env)["id"]
    line = run(reviewsend.run_tool({"proof": token, "words": "bigger heading"}, env.m, Request(), True))
    assert line == f"Delivered to {WHO}: it takes his words as its next message."
    assert proofreview.kept_line(env.m.store, token) == f"Saved, and it reached {WHO}."
    assert _lines(env, "It reached") == []


def _after_wait(env, seconds=reviewsend.KEPT_WAIT_S + 1):
    """The wait after his words runs out (the retry round is the backstop for its timer)."""
    return run(reviewsend.retry_due(env.m, now=time.time() + seconds))


def test_delivered_within_the_wait_he_gets_exactly_one_line(env, queued, relay):
    commented(env, queued)
    assert _his_lines(env) == []                                # nothing at once: the outcome is awaited
    decided(env, queued[-1])                                    # delivered two seconds later
    _after_wait(env)
    assert _his_lines(env) == [f"Saved, and it reached {WHO}."]
    line = _his_lines(env)[0]
    assert next(m[3] for m in env.sent if m[1] == line).get("telegram_reply_to") == the_item(env)["message_id"]


def test_delivered_after_the_wait_he_gets_not_yet_then_once_that_it_arrived(env, queued, relay):
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    assert row["status"] == "queued" and _his_lines(env) == []  # within the wait: nothing yet
    _after_wait(env)
    assert _his_lines(env) == [f"Saved. Not delivered to {WHO} yet: Claude Code refused it."]
    assert not any("being passed" in str(m[1]) for m in env.sent)
    # The machine's own job carries it in the end: he is told once, short, under the proof.
    rid = int(row["id"])
    sync(env, reports=[{"outbox_id": rid, "state": "sent", "to": {"session_id": SID}}])
    sync(env, reports=[{"outbox_id": rid, "state": "delivered", "how": "wake", "to": {"session_id": SID}}])
    sync(env, reports=[{"outbox_id": rid, "state": "delivered", "how": "again", "to": {"session_id": SID}}])
    assert _his_lines(env) == [f"Saved. Not delivered to {WHO} yet: Claude Code refused it.", f"It reached {WHO}."]
    assert proofreview.kept_line(env.m.store, the_item(env)["id"]) == f"Saved, and it reached {WHO}."


def test_a_session_that_has_ended_gets_the_one_failure_line_and_no_not_yet(env, queued, relay):
    relay.answers = [{"ok": False, "reason": "That session is not open right now (no running Claude Code process), "
                                             "so nothing was sent."}]
    commented(env, queued)
    decided(env, queued[-1])
    _after_wait(env)
    assert _his_lines(env) == [f"Not delivered to {WHO}: the session has ended."]


def test_the_mac_not_connected_gets_the_waiting_line_once_after_the_wait_then_the_arrival(env, queued, relay):
    relay.online, relay.answers = False, [OFFLINE]
    commented(env, queued)
    decided(env, queued[-1])
    assert _his_lines(env) == []                                # not at once
    _after_wait(env)
    _after_wait(env, 3600)
    assert _his_lines(env) == [WAITING]                         # once
    relay.online, relay.answers = True, [{"ok": True, "reason": "in its inbox"}]
    assert run(reviewsend.retry_due(env.m)) == 1
    assert _his_lines(env) == [WAITING, f"It reached {WHO}."]


def test_failed_for_good_he_is_told_not_yet_then_once_that_it_could_not_be_delivered(env, queued, relay):
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    commented(env, queued)
    decided(env, queued[-1])
    _after_wait(env)
    assert _his_lines(env) == [f"Saved. Not delivered to {WHO} yet: Claude Code refused it."]
    later = time.time()
    for _ in range(reviewsend.RELAY_TRIES):
        later += 10 ** 5
        run(reviewsend.retry_due(env.m, now=later))
    assert told(env) == [f"Not delivered to {WHO}: Claude Code refused it."]
    assert _lines(env, "It reached") == []
    assert proofreview.kept_line(env.m.store, the_item(env)["id"]) == (
        f"Saved, but not delivered to {WHO}: Claude Code refused it.")


@pytest.mark.parametrize("why", ["The hand-off changed the wording on the way; the session got an altered message.",
                                 "The hand-off timed out, so it is not known whether the message arrived.",
                                 "That session holds the message for its user's approval (it was sent in a different "
                                 "permission mode than the session is in now), so it has not reached Claude there; it "
                                 "arrives if he approves it there.",
                                 "The message was written to that session's socket, but the session had not recorded "
                                 "it after 10 seconds; it may or may not have arrived.",
                                 "The Mac took the message but did not confirm delivery in time; it may or may not "
                                 "have arrived."])
def test_a_send_that_may_have_arrived_is_never_sent_again_and_he_is_told_once(env, queued, relay, why):
    relay.answers = [{"ok": False, "reason": why}]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    assert row["status"] == "failed" and sessionloop.item_of(row).get("ended") is False
    assert run(reviewsend.retry_due(env.m, now=time.time() + 10 ** 6)) == 0
    assert sync(env)["items"] == [] and len(relay.sends) == 1
    assert told(env) == [f"Not delivered to {WHO}: it may have arrived, but the hand-off could not confirm it."]


def test_his_ask_to_send_a_failed_review_again_queues_it_once_more(env, queued, relay, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    relay.answers = [{"ok": False, "reason": "Claude Code refused the delivery: the session is busy elsewhere"}]
    commented(env, queued)
    decided(env, queued[-1])
    later = time.time()
    for _ in range(reviewsend.RELAY_TRIES):
        later += 10 ** 5
        run(reviewsend.retry_due(env.m, now=later))
    [row] = session_rows(env)
    assert row["status"] == "failed"
    relay.answers = [{"ok": True, "reason": "in its inbox"}]
    token = the_item(env)["id"]
    line = run(reviewsend.run_tool({"proof": token, "review": 1}, env.m, Request(), True))
    assert line.startswith(f"Delivered to {WHO}") and env.m.store.get_outbox(int(row["id"]))["status"] == "delivered"


def test_an_item_a_machine_was_handed_stays_with_that_machine(env, queued, relay, monkeypatch):
    commented(env, queued)
    decided_only(env, queued, monkeypatch)
    [handed] = sync(env)["items"]
    later = time.time() + 10 ** 6                                   # however long after
    out = run(reviewsend.perform(env.m, queued[-1]["meta"]["pass_to_session"]["call"]["args"]))
    assert out["reason"] == "the machine's own job already carries it"
    assert reviewsend.why_not(env.m.store, handed["outbox_id"], later) == "the machine's own job already carries it"
    assert relay.sends == []


# --- a machine that is not connected: waiting, never failing ---------------------------------------------------

OFFLINE = {"ok": False, "reason": "The Mac is not connected right now (asleep, offline or its link is not running), "
                                  "so nothing was sent."}
WAITING = "Saved. Not delivered yet: your Mac is not connected. It will be passed on when it is."


def _his_lines(env):
    return [str(m[1]) for m in env.sent if str(m[1]).startswith(("Saved", "It reached", "Not delivered"))]


def _offline_comment(env, queued, relay):
    relay.online, relay.answers = False, [OFFLINE]
    commented(env, queued)
    decided(env, queued[-1])
    [row] = session_rows(env)
    relay_rec = sessionloop.item_of(row)["relay"]
    assert row["status"] == "queued" and relay_rec["waiting"] and not relay_rec.get("tries")
    # Hours pass with the machine asleep: nothing is tried, nothing fails, nothing more is said.
    later = time.time()
    for _ in range(12):
        later += 3600
        assert run(reviewsend.retry_due(env.m, now=later)) == 0
    assert env.m.store.get_outbox(int(row["id"]))["status"] == "queued" and len(relay.sends) == 1
    assert _his_lines(env) == [WAITING]
    return int(row["id"])


def test_offline_for_hours_then_back_it_is_delivered_once_with_two_lines_to_him(env, queued, relay):
    rid = _offline_comment(env, queued, relay)
    relay.online, relay.answers = True, [{"ok": True, "reason": "in its inbox"}]
    assert run(reviewsend.retry_due(env.m)) == 1
    assert env.m.store.get_outbox(rid)["status"] == "delivered" and len(relay.sends) == 2
    assert run(reviewsend.retry_due(env.m)) == 0
    assert _his_lines(env) == [WAITING, f"It reached {WHO}."]


def test_offline_then_the_session_has_ended_when_it_is_back_fails_once_with_that_reason(env, queued, relay):
    rid = _offline_comment(env, queued, relay)
    relay.online = True
    relay.answers = [{"ok": False, "reason": "That session is not open right now (no running Claude Code process), "
                                             "so nothing was sent."}]
    run(reviewsend.retry_due(env.m))
    assert env.m.store.get_outbox(rid)["status"] == "failed"
    assert _his_lines(env) == [WAITING, f"Not delivered to {WHO}: the session has ended."]


def test_offline_and_the_machines_job_reaches_it_first_after_reconnecting_it_is_given_once(env, queued, relay):
    rid = _offline_comment(env, queued, relay)
    relay.online = True
    [handed] = sync(env)["items"]                    # the machine's job syncs the moment it is back
    assert handed["outbox_id"] == rid
    assert run(reviewsend.retry_due(env.m)) == 0     # the relay leaves it to that job
    sync(env, reports=[{"outbox_id": rid, "state": "sent", "to": {"session_id": SID}}])
    sync(env, reports=[{"outbox_id": rid, "state": "delivered", "how": "wake", "to": {"session_id": SID}}])
    assert env.m.store.get_outbox(rid)["status"] == "delivered" and len(relay.sends) == 1
    assert _his_lines(env) == [WAITING, f"It reached {WHO}."]


def test_a_tap_with_no_words_is_told_once_that_it_waits_for_the_machine(env, queued, relay):
    relay.online, relay.answers = False, [OFFLINE]
    send(env, **{"from": REACH, "on_approve": "merge PR #12 and deploy"})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    decided(env, queued[-1])
    run(reviewsend.retry_due(env.m, now=time.time() + 10 ** 5))
    assert _his_lines(env) == [WAITING]


# --- its class in the one table of tools ------------------------------------------------------------------

def test_the_tool_is_seeded_as_a_write_and_the_owners_own_request_runs_it_without_asking(tmp_path, real_tool_table,
                                                                                          monkeypatch):
    from inkbox_claude.gate import permhook, settings, toolclass, toolseed
    from inkbox_claude.gate.store import Store
    from test_toolclass import _Manager, _kw, _req
    row = toolseed.propose(reviewsend.TOOL)
    assert row["cls"] == toolclass.WRITE and row["sure"]
    store = Store(str(tmp_path / "gate.db"))
    toolclass.bind(store)
    monkeypatch.setattr(settings, "_store", store)
    settings.invalidate()
    toolseed.seed(store, tools=[reviewsend.TOOL])
    assert toolclass.class_of(reviewsend.TOOL).cls == toolclass.WRITE
    tool = reviewsend.TOOL
    assert permhook.decide(_req(), tool, {"proof": "0a1b2c3d", "words": "x"}, [tool],
                           **_kw(_Manager(store)))[0] == "allow"
    settings.invalidate()


def test_the_event_paths_call_is_made_by_code_and_never_held_or_refused_by_the_permission_hook(
        env, queued, relay, real_tool_table, monkeypatch):
    from inkbox_claude.gate import permhook

    def no_hook(*a, **k):
        raise AssertionError("the event path asked the permission hook")
    monkeypatch.setattr(permhook, "decide", no_hook)
    commented(env, queued)
    decided(env, queued[-1])                            # an empty table: every tool unclassified, and still it goes
    [row] = session_rows(env)
    assert row["status"] == "delivered" and len(relay.sends) == 1
