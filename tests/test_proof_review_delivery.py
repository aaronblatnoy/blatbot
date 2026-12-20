"""The owner's reviews of a proof go back to the Claude Code session that sent it (gate/proofreview.py "back to the
session", gate/proofinbox.py).

2026-12-15, the owner: "make sure that comments actually make it back to the session". A proof from a session
outside Blatbot carries that session (its id, its name, its machine), given at the send or claimed right after it
by the machine's own job; each decided review is offered to that machine (`pending`), taken into the session there
and reported back once (`mark_delivered`). Nothing here touches Telegram or a real session: every Bot API call is
replaced, the sessions are invented records in a throwaway folder, and no relay runs."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import localproof, proofinbox, proofreview, sentcontext, sessionloop
from test_proof_review import CAPTION, OWNER, env, press, say, the_item  # noqa: F401
from test_proof_review_inbox import queued, reach, send  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
OTHER = "aaaabbbb-1111-4222-8333-944455556666"
SESSION = {"session_id": SID, "session": "laptop build", "host": "laptop"}


def commented(env, queued, words="the heading is cut off", **sender):
    """A proof from a session, his Comment on it, decided by the inbox (open for that session)."""
    send(env, **({"from": sender} if sender else {}))
    press(env, "Comment")
    say(env, words)
    env.m.execute = AsyncMock()
    assert reach(env, queued[-1]) == "open"
    return the_item(env)["id"]


# --- who sent it --------------------------------------------------------------------------------------

def test_the_session_that_sent_a_proof_is_recorded_on_it(env):
    out = send(env, **{"from": dict(SESSION, agent="worker-3")})
    item = the_item(env)
    assert item["id"] == out["review_id"]
    assert item["from"] == {"session": "laptop build", "session_id": SID, "host": "laptop", "agent": "worker-3"}


def test_a_session_id_that_is_not_one_is_refused(env):
    for bad in ({"session_id": "x"}, {"session_id": "has spaces in it"}, {"session_id": SID, "host": "h" * 41}):
        with pytest.raises(localproof.Refused):
            asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "from": bad}))
    assert env.sent == []


def test_a_proof_sent_with_no_sender_is_claimed_by_its_session_after_the_send(env):
    out = send(env)
    assert the_item(env)["from"] == {}
    got = proofreview.claim(env.m.store, out["message_id"], SESSION)
    assert got == {"message_id": out["message_id"], "ok": True, "id": out["review_id"], "changed": True}
    assert the_item(env)["from"] == SESSION
    # The same claim again changes nothing; another session cannot take it.
    assert proofreview.claim(env.m.store, out["message_id"], SESSION)["changed"] is False
    other = proofreview.claim(env.m.store, out["message_id"], {"session_id": OTHER})
    assert not other["ok"] and the_item(env)["from"] == SESSION


def test_a_blatbot_runs_proof_is_never_claimed_by_a_session(env):
    from test_proof_review_inbox import blatbot_task
    _task, req = blatbot_task(env)
    out = send(env, **{"from": {"request_id": req.id}})
    got = proofreview.claim(env.m.store, out["message_id"], SESSION)
    assert not got["ok"] and the_item(env)["from"] == {"request_id": req.id}


def test_a_session_shell_names_its_session_and_machine(monkeypatch):
    for key in (localproof.REQUEST_ENV, localproof.TASK_ENV, localproof.SESSION_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(localproof.SESSION_ID_ENV, SID)
    monkeypatch.setenv(localproof.HOST_ENV, "laptop")
    assert localproof.sender_from_env() == {"session_id": SID, "host": "laptop"}
    # A Blatbot run names its request; the shell's session id does not replace it.
    monkeypatch.setenv(localproof.REQUEST_ENV, "42")
    assert localproof.sender_from_env() == {"request_id": "42"}


# --- listed for its sender, and offered to its machine as an Outbox item -------------------------------

def work(env, host="laptop"):
    return sessionloop.work_for(env.m.store, host)["items"]


def rep(env, rid, state, **extra):
    return asyncio.run(sessionloop.report(env.m, {"outbox_id": rid, "state": state, **extra}))


def test_a_review_is_listed_for_its_sender_and_offered_to_its_machine(env, queued):
    token = commented(env, queued, **SESSION)
    listed = proofreview.summary(env.m.store, session=SID)
    assert listed[0]["id"] == token and listed[0]["from"] == SESSION
    assert listed[0]["reviews"][0]["delivery"]["state"] == "pending" and listed[0]["reviews"][0]["for"] == "laptop build"
    assert proofreview.summary(env.m.store, session="laptop build")[0]["id"] == token
    assert proofreview.summary(env.m.store, session=OTHER) == []
    waiting = work(env)
    assert [(w["payload"]["ids"]["proof"], w["payload"]["ids"]["review"], w["payload"]["review"]["verdict"],
             w["session_id"]) for w in waiting] == [(token, 1, "comment", SID)]
    text = proofinbox.render(waiting[0]["payload"])
    assert "His words, exactly: \"the heading is cut off\"" in text and CAPTION in text
    assert f"--fixes {token}" in text and "Verdict: Comment" in text
    assert work(env, "another machine") == []


def test_a_review_still_being_decided_is_not_offered_yet(env, queued):
    send(env, **{"from": SESSION})
    press(env, "Comment")
    say(env, "bigger logo")
    assert the_item(env)["reviews"][0]["state"] == "queued"
    assert sessionloop.work_for(env.m.store, "")["items"] == []


def test_an_approve_reaches_the_session_and_tells_it_to_ship_with_no_second_ask(env, queued):
    """2026-12-15, the owner: "whenever i click approve and merge and whatever it needs to actually work"."""
    out = send(env, **{"from": SESSION})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    reach(env, queued[0])
    [item] = work(env)
    assert item["payload"]["review"]["verdict"] == "approve" and item["owed"] is True
    text = proofinbox.render(item["payload"])
    assert "Approved. Ship what this proof shows now (merge, push, deploy" in text and "no second ask" in text
    assert f"--fixes {out['review_id']}" in text and f"acted.sh {out['review_id']}" in text
    assert "cannot end its turn" in text
    assert proofreview.owed_list(env.m.store, "laptop") == [{"id": out["review_id"], "n": 1, "session_id": SID}]


def test_an_approve_on_a_proof_with_its_action_says_exactly_that_action(env, queued):
    send(env, on_approve="merge the pull request and deploy", **{"from": SESSION})
    assert "On Approve: merge the pull request and deploy" in env.sent[-1][1]
    press(env, "Approve")
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "open"
    env.m.execute.assert_not_awaited()
    [item] = work(env)
    text = proofinbox.render(item["payload"])
    assert "His Approve is the yes for exactly this, and nothing else: merge the pull request and deploy" in text
    assert item["owed"]


def test_an_approve_on_a_live_proof_leaves_nothing_to_ship(env, queued):
    send(env, live=True, **{"from": SESSION})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    reach(env, queued[0])
    [item] = work(env)
    assert not item["owed"] and "nothing more to ship" in proofinbox.render(item["payload"])
    assert proofreview.owed_list(env.m.store) == []
    with pytest.raises(localproof.Refused, match="not both"):
        asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "live": True,
                                            "on_approve": "merge it"}))


def test_an_approve_is_acted_on_once_by_a_mark_or_a_fixes_proof(env, queued):
    out = send(env, **{"from": SESSION})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    reach(env, queued[0])
    store = env.m.store
    got = proofreview.mark_acted(store, out["review_id"], note="merged and deployed, live")
    assert got["changed"] and got["acted"] == [1]
    assert not proofreview.mark_acted(store, out["review_id"])["changed"]
    assert proofreview.owed_list(store) == []
    listed = proofreview.summary(store, session=SID)[0]["reviews"][0]
    assert listed["acted"]["note"] == "merged and deployed, live" and listed["acted"]["how"] == "mark"
    meta = json.loads(store.get_outbox(int(the_item(env)["outbox_id"]))["meta_json"])
    assert "acted on: merged and deployed, live" in sentcontext.review_lines(meta, time.time())[0]
    # A later proof that fixes another approved one acts on it too.
    second = send(env, **{"from": SESSION})
    press(env, "Approve")
    reach(env, queued[-1])
    assert [o["id"] for o in proofreview.owed_list(store)] == [second["review_id"]]
    third = send(env, fixes=second["review_id"], live=True, **{"from": SESSION})
    assert third["fixes"] is True and proofreview.owed_list(store) == []
    acted = next(i for i in proofreview.items(store) if i["id"] == second["review_id"])["reviews"][0]["acted"]
    assert acted["how"] == "fixes" and acted["by"] == third["review_id"]
    # He is told it is live, once, as a line under the approved proof.
    told = [m for m in env.sent if m[1] == "Live."]
    assert len(told) == 1 and told[0][3]["telegram_reply_to"] == second["message_id"]


# --- delivered, once -----------------------------------------------------------------------------------

def test_delivery_is_recorded_once_and_a_second_report_changes_nothing(env, queued):
    token = commented(env, queued, **SESSION)
    store = env.m.store
    [item] = work(env)
    rid = item["outbox_id"]
    first = rep(env, rid, "delivered", to={"session_id": SID}, how="tool round", at=time.time() - 5)
    assert first["ok"] and first["changed"] and store.get_outbox(rid)["status"] == "delivered"
    again = rep(env, rid, "delivered", to={"session_id": SID}, how="wake")
    assert again["ok"] and not again["changed"]
    # A late failure never undoes a delivery.
    late = rep(env, rid, "failed", reason="the session has ended")
    assert late["ok"] and not late["changed"]
    review = the_item(env)["reviews"][0]
    assert review["delivery"]["state"] == "delivered" and review["state"] == "open"
    assert work(env) == []
    shown = proofreview.summary(store, session=SID)[0]["reviews"][0]["delivery"]
    assert shown["state"] == "delivered" and shown["how"] == "tool round" and len(shown["at"]) == 16
    # Another session cannot report it, and an unknown item is refused.
    assert not rep(env, rid, "delivered", to={"session_id": OTHER})["ok"]
    assert not rep(env, 9999, "delivered")["ok"]
    assert token


def test_an_ended_session_leaves_the_review_open_and_marked_undelivered(env, queued):
    commented(env, queued, **SESSION)
    store = env.m.store
    [item] = work(env)
    rid = item["outbox_id"]
    got = rep(env, rid, "failed", reason="the session has ended")
    assert got["changed"] and the_item(env)["reviews"][0]["state"] == "open"
    assert store.get_outbox(rid)["status"] == "failed"
    assert not rep(env, rid, "failed", reason="the session has ended")["changed"]
    shown = proofreview.summary(store)[0]["reviews"][0]
    assert shown["delivery"]["state"] == "undelivered" and shown["delivery"]["reason"] == "the session has ended"
    # Still listed, so the session gets it if it runs again; then delivered for good.
    assert [e["outbox_id"] for e in sessionloop.work_for(store, "laptop")["ended"]] == [rid]
    assert rep(env, rid, "requeue")["changed"] and store.get_outbox(rid)["status"] == "queued"
    assert rep(env, rid, "delivered", to={"session_id": SID})["changed"]
    assert work(env) == [] and sessionloop.work_for(store, "laptop")["ended"] == []


def test_blatbots_own_record_of_the_proof_says_whether_the_session_has_it(env, queued):
    commented(env, queued, **SESSION)
    store = env.m.store
    row = store.get_outbox(int(the_item(env)["outbox_id"]))
    meta = json.loads(row["meta_json"])
    assert meta["proof_review"]["reviews"][0]["delivery"]["state"] == "pending"
    assert "not delivered yet" in sentcontext.review_lines(meta, time.time())[0]
    [item] = work(env)
    rep(env, item["outbox_id"], "delivered", to={"session_id": SID}, how="wake")
    meta = json.loads(store.get_outbox(int(the_item(env)["outbox_id"]))["meta_json"])
    [line] = sentcontext.review_lines(meta, time.time())
    assert line.startswith("review: comment “the heading is cut off”") and "delivered to the session that sent “" in line
    assert "laptop" not in line                       # neither its name nor its machine


def test_one_sync_round_takes_claims_and_reports_and_returns_what_waits(env, queued):
    out = send(env, **{"from": SESSION})
    press(env, "Comment")
    say(env, "move the total up")
    env.m.execute = AsyncMock()
    reach(env, queued[-1])
    token = out["review_id"]
    first = asyncio.run(localproof.sync(env.m, {"host": "laptop", "claims": [
        {"message_id": out["message_id"], "from": SESSION}]}))
    assert first["ok"] and first["claimed"][0]["ok"]
    assert [i["payload"]["ids"]["proof"] for i in first["items"]] == [token]
    rid = first["items"][0]["outbox_id"]
    second = asyncio.run(localproof.sync(env.m, {"host": "laptop", "reports": [
        {"outbox_id": rid, "state": "delivered", "how": "before stopping", "to": {"session_id": SID}}]}))
    assert second["recorded"][0]["changed"] and second["items"] == []
    third = asyncio.run(localproof.sync(env.m, {"host": "laptop", "reports": [
        {"outbox_id": rid, "state": "delivered", "to": {"session_id": SID}}]}))
    assert not third["recorded"][0]["changed"]


# --- an old proof with no sender stays as it was --------------------------------------------------------

def test_an_old_proof_with_no_sender_is_unchanged(env, queued):
    token = commented(env, queued)
    item = the_item(env)
    assert item["from"] == {}
    listed = proofreview.summary(env.m.store)[0]
    assert listed["reviews"] == [{"verdict": "comment", "comment": "the heading is cut off", "state": "open",
                                  "for": "a local session"}]
    assert sessionloop.work_for(env.m.store, "")["items"] == []
    meta = json.loads(env.m.store.get_outbox(int(item["outbox_id"]))["meta_json"])
    assert "reviews" not in meta["proof_review"] and sentcontext.review_lines(meta, time.time()) == []
    # A proof too old is not claimed after the fact either.
    raw = proofreview._load(env.m.store, token)
    raw["at"] = time.time() - proofreview.DELIVERY_DAYS * 86400 - 60
    proofreview._save(env.m.store, token, raw)
    assert not proofreview.claim(env.m.store, item["message_id"], SESSION)["ok"]
    assert the_item(env)["from"] == {}


# --- the machine's half: hooks and one round with a test feed -------------------------------------------

@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A throwaway inbox and a throwaway Claude Code folder with invented live sessions (this test's own pid)."""
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    (tmp_path / "claude" / "sessions").mkdir(parents=True)

    def live(sid, status, name="laptop build", pid=None):
        rec = {"pid": pid or os.getpid(), "sessionId": sid, "name": name, "status": status, "updatedAt": time.time()}
        (tmp_path / "claude" / "sessions" / f"{sid[:8]}.json").write_text(json.dumps(rec))
    return type("Mac", (), {"live": staticmethod(live), "inbox": tmp_path / "inbox", "tmp": tmp_path})


def hook(monkeypatch, mode, data, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data)))
    code = proofinbox.hook(mode)
    return code, capsys.readouterr()


def review(token="0a1b2c3d", n=1, sid=SID, **extra):
    """A review as the server answered before the loop (`pending`, with its words): still taken while the two halves
    change over."""
    return {"id": token, "n": n, "verdict": "comment", "words": "bigger", "state": "open", "session_id": sid,
            "session": "laptop build", "host": "laptop", "delivery": {"state": "pending"},
            "text": f"The owner reviewed a proof this session sent (review {token}, #{n}).", **extra}


def item(token="0a1b2c3d", n=1, sid=SID, rid=41, verdict="comment", owed=False, caption="Checkout page"):
    """An Outbox item on the session surface as the server hands it to the machine: its payload, whole."""
    payload = {"v": 1, "kind": "proof_review", "origin": {"surface": "session", "session_id": sid, "host": "laptop",
                                                         "session": "laptop build"},
               "proof": {"id": token, "caption": caption, "about": "the checkout page", "approve_ships": owed,
                         "on_approve": {}, "message_id": "6690", "sent_at": time.time() - 60},
               "review": {"n": n, "verdict": verdict, "words": "bigger" if verdict != "approve" else "",
                          "reply_to": "6690", "at": time.time() - 30, "by": "The owner"},
               "ids": {"proof": token, "review": n, "outbox": rid}, "record": {"server": "server"},
               "steps": [{"step": "reviewed", "at": time.time() - 30}]}
    return {"outbox_id": rid, "status": "queued", "session_id": sid, "host": "laptop", "payload": payload, "owed": owed}


def test_the_hook_claims_a_proof_its_session_sent_and_a_subagents_for_the_parent(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    data = {"session_id": SID, "tool_name": "Bash", "agent_id": "a1",
            "tool_input": {"command": "ssh server \"~/proof-shots/send.sh /tmp/a.png 'Checkout'\""},
            "tool_response": {"stdout": "True 6690 \n"}}
    code, out = hook(monkeypatch, "post", data, capsys)
    assert code == 0 and out.out == ""
    [claim] = [json.loads(line) for line in (mac.inbox / "claims.jsonl").read_text().splitlines()]
    assert claim["message_id"] == "6690"
    assert claim["from"] == {"session_id": SID, "host": "laptop", "session": "laptop build", "agent": "a1"}
    # Any other command claims nothing.
    hook(monkeypatch, "post", dict(data, tool_input={"command": "echo True 1"}), capsys)
    assert len((mac.inbox / "claims.jsonl").read_text().splitlines()) == 1


def test_a_busy_session_gets_it_at_its_next_tool_round_once_and_never_in_a_subagent(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    assert (mac.inbox / SID / "ob41.json").exists()
    code, out = hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Read", "agent_id": "a1"}, capsys)
    assert out.out == "" and (mac.inbox / SID / "ob41.json").exists()
    code, out = hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Read"}, capsys)
    given = json.loads(out.out)["hookSpecificOutput"]
    assert given["hookEventName"] == "PostToolUse" and "review 0a1b2c3d" in given["additionalContext"]
    assert hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Read"}, capsys)[1].out == ""
    rounds = [json.loads(x) for x in (mac.tmp / "out.jsonl").read_text().splitlines()]
    assert [(r["outbox_id"], r["state"]) for r in rounds[-1]["reports"]] == [(41, "sent")]
    [ack] = [json.loads(x) for x in (mac.inbox / "acks.jsonl").read_text().splitlines()]
    assert ack["outbox_id"] == 41 and ack["state"] == "delivered" and ack["how"] == "tool round"
    assert ack["to"] == {"session_id": SID}


def test_a_session_about_to_stop_is_kept_going_with_the_review(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    code, out = hook(monkeypatch, "stop", {"session_id": SID}, capsys)
    got = json.loads(out.out)
    assert got["decision"] == "block" and "review 0a1b2c3d" in got["reason"]


def test_an_idle_sessions_watcher_wakes_it_with_the_review(mac, monkeypatch, capsys):
    mac.live(SID, "idle")
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    code, out = hook(monkeypatch, "watch", {"session_id": SID}, capsys)
    assert code == 2 and "review 0a1b2c3d" in out.err


@pytest.mark.parametrize("status", ["waiting", "shell", "a-name-added-later"])
def test_a_session_resting_on_background_work_is_woken_whatever_its_rest_is_called(mac, monkeypatch, capsys, status):
    """The miss (2026-12-19), on made-up data: a session ended its turn with a background command still running and
    was listed "shell"; only "idle" and "waiting" were woken, so the review sat in its inbox until it next moved."""
    mac.live(SID, status)
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    code, out = hook(monkeypatch, "watch", {"session_id": SID}, capsys)
    assert code == 2 and "review 0a1b2c3d" in out.err
    [ack] = [json.loads(x) for x in (mac.inbox / "acks.jsonl").read_text().splitlines()]
    assert ack["state"] == "delivered" and ack["how"] == "wake"


def test_the_job_itself_wakes_a_session_resting_on_a_background_command_that_has_no_watcher(mac, monkeypatch):
    mac.live(SID, "shell")
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    path = mac.inbox / SID / "ob41.json"
    entry = json.loads(path.read_text())
    entry["written_at"] = time.time() - proofinbox.WAKE_AFTER_S - 5      # nobody took it in time
    path.write_text(json.dumps(entry))
    sent = []
    monkeypatch.setattr(proofinbox, "_relay", lambda sid, text: sent.append((sid, text)) or {"ok": True})
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    assert [sid for sid, _ in sent] == [SID] and "review 0a1b2c3d" in sent[0][1]
    assert (mac.inbox / SID / "ob41.taken").exists() and not path.exists()
    rounds = [json.loads(x) for x in (mac.tmp / "out.jsonl").read_text().splitlines()]
    assert (41, "delivered", "message") in [(r["outbox_id"], r["state"], r.get("how")) for r in rounds[-1]["reports"]]


def test_a_session_with_a_turn_running_is_never_woken_and_one_with_no_status_is_left_to_the_hooks(mac, monkeypatch):
    for status in ("busy", ""):
        mac.live(SID, status)
        assert not proofinbox.at_rest(proofinbox.registry()[SID])
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    path = mac.inbox / SID / "ob41.json"
    entry = json.loads(path.read_text())
    entry["written_at"] = time.time() - 3600
    path.write_text(json.dumps(entry))
    monkeypatch.setattr(proofinbox, "_relay", lambda sid, text: pytest.fail("a session with no rest was woken"))
    proofinbox.cycle(feed=_feed(mac, [item()]), out=mac.tmp / "out.jsonl")
    assert path.exists()


def test_an_ended_session_is_reported_failed_once(mac, monkeypatch):
    proofinbox.cycle(feed=_feed(mac, [item(sid=OTHER)]), out=mac.tmp / "out.jsonl")
    rounds = [json.loads(x) for x in (mac.tmp / "out.jsonl").read_text().splitlines()]
    [report] = rounds[-1]["reports"]
    assert report["state"] == "failed" and "ended" in report["reason"] and report["to"] == {"session_id": OTHER}
    assert report["outbox_id"] == 41 and not (mac.inbox / OTHER).exists()
    proofinbox.cycle(feed=_feed(mac, [item(sid=OTHER)]), out=mac.tmp / "out.jsonl")
    rounds = [json.loads(x) for x in (mac.tmp / "out.jsonl").read_text().splitlines()]
    assert rounds[-1]["reports"] == []
    # The session runs again: the transport asks for the item back.
    mac.live(OTHER, "busy")
    path = mac.tmp / "feed3.json"
    path.write_text(json.dumps({"ok": True, "items": [], "ended": [{"outbox_id": 41, "session_id": OTHER}], "owed": []}))
    proofinbox.cycle(feed=path, out=mac.tmp / "out.jsonl")
    rounds = [json.loads(x) for x in (mac.tmp / "out.jsonl").read_text().splitlines()]
    assert [(r["outbox_id"], r["state"]) for r in rounds[-1]["reports"]] == [(41, "requeue")]


def test_the_hooks_fail_open(mac, monkeypatch, capsys):
    for raw in ("not json", "[]", json.dumps({"session_id": "../../etc"})):
        monkeypatch.setattr("sys.stdin", io.StringIO(raw))
        assert proofinbox.hook("post") == 0
    assert capsys.readouterr().out == ""


def _feed(mac, entries, **extra):
    path = mac.tmp / "feed.json"
    if entries and "outbox_id" in entries[0]:
        path.write_text(json.dumps({"ok": True, "items": entries, "ended": [], "owed": [], **extra}))
    else:
        path.write_text(json.dumps({"ok": True, "pending": entries, **extra}))
    return path


def test_the_older_answer_is_still_taken_while_the_halves_change_over(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    proofinbox.cycle(feed=_feed(mac, [review()]), out=mac.tmp / "out.jsonl")
    assert (mac.inbox / SID / "0a1b2c3d.1.json").exists()
    given = json.loads(hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Read"}, capsys)[1].out)
    assert "review 0a1b2c3d" in given["hookSpecificOutput"]["additionalContext"]
    [ack] = [json.loads(x) for x in (mac.inbox / "acks.jsonl").read_text().splitlines()]
    assert ack["id"] == "0a1b2c3d" and ack["state"] == "delivered"


def test_a_proof_send_must_say_what_approve_will_do(mac, monkeypatch, capsys):
    base = {"session_id": SID, "tool_name": "Bash"}
    send_cmd = "ssh server \"~/proof-shots/send.sh /tmp/a.png 'Checkout page'\""
    code, out = hook(monkeypatch, "pre", dict(base, tool_input={"command": send_cmd}), capsys)
    got = json.loads(out.out)["hookSpecificOutput"]
    assert got["permissionDecision"] == "deny" and "--on-approve" in got["permissionDecisionReason"]
    origin = f"--session-id {SID} --session-host laptop "        # every proof also names its session (test_proof_origin.py)
    assert "--on-approve" in json.loads(hook(monkeypatch, "pre", dict(base, tool_input={
        "command": send_cmd.replace("send.sh ", "send.sh " + origin)}), capsys)[1].out)["hookSpecificOutput"][
        "permissionDecisionReason"]
    for ok in (send_cmd.replace("send.sh ", "send.sh " + origin + "--on-approve 'merge the pull request and deploy' "),
               send_cmd.replace("send.sh ", "send.sh " + origin + "--live "), "cat ~/proof-shots/send.sh",
               "scp send.sh server:proof-shots/", "python localproof.py --reviews"):
        assert hook(monkeypatch, "pre", dict(base, tool_input={"command": ok}), capsys)[1].out == "", ok


def test_a_session_cannot_stop_with_an_approve_it_has_not_acted_on(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    proofinbox.cycle(feed=_feed(mac, [item(verdict="approve", owed=True, caption="Checkout page")]),
                     out=mac.tmp / "out.jsonl")
    assert "review 0a1b2c3d" in json.loads(hook(monkeypatch, "stop", {"session_id": SID}, capsys)[1].out)["reason"]
    # Given, but not acted on: the next Stop is held with what it owes.
    held = json.loads(hook(monkeypatch, "stop", {"session_id": SID}, capsys)[1].out)
    assert held["decision"] == "block" and "--fixes 0a1b2c3d" in held["reason"] and "Checkout page" in held["reason"]
    # Reported done with acted.sh: it lets go at once.
    hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Bash",
                               "tool_input": {"command": "ssh server '~/proof-shots/acted.sh 0a1b2c3d \"merged, live\"'"},
                               "tool_response": {"stdout": '{"id": "0a1b2c3d", "ok": true, "changed": true}'}}, capsys)
    assert hook(monkeypatch, "stop", {"session_id": SID}, capsys)[1].out == ""


def test_the_stop_hold_gives_way_after_a_few_tries_and_when_the_server_says_it_is_done(mac, monkeypatch, capsys):
    mac.live(SID, "busy")
    feed = _feed(mac, [item(verdict="approve", owed=True)])
    proofinbox.cycle(feed=feed, out=mac.tmp / "out.jsonl")
    hook(monkeypatch, "post", {"session_id": SID, "tool_name": "Read"}, capsys)
    for _ in range(proofinbox.OWED_BLOCKS):
        assert json.loads(hook(monkeypatch, "stop", {"session_id": SID}, capsys)[1].out)["decision"] == "block"
    assert hook(monkeypatch, "stop", {"session_id": SID}, capsys)[1].out == ""
    assert list((mac.inbox / SID).glob("*.owed"))
    path = mac.tmp / "feed2.json"
    path.write_text(json.dumps({"ok": True, "items": [], "ended": [], "owed": []}))
    proofinbox.cycle(feed=path, out=mac.tmp / "out.jsonl")
    assert not list((mac.inbox / SID).glob("*.owed"))
