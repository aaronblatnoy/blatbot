"""A Claude Code session is a surface of the loop (gate/sessionloop.py).

2026-12-15, the owner: "everything needs to go through that lra loop that we've been building", and "an event hits
the inbox, in the event it asks the runner to send a message to the session where it got sent frm (we need to track
origin of where the event got sent from) and then it sends the message to the session and then does the thig." And:
"all the meta data and shit have to come along with it exactly."

A proof from a session enters the inbox with its origin; his review is an inbox event; Decide's outcome for it is one
Outbox item on the session surface (queued, sent, delivered, failed with its reason, retried); the machine's transport
only carries it; what the session does next comes back as an event; an Approve not acted on raises a follow-up. One
payload travels the whole way and arrives exactly as it entered, only added to. Every session, machine, file and word
here is invented; nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import goals, localproof, proofinbox, proofreview, sessionloop
from inkbox_claude.gate.inbox import Inbox
from test_proof_review import CAPTION, OWNER, env, press, say, the_item  # noqa: F401
from test_proof_review_inbox import queued, reach, send  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
SESSION = {"session_id": SID, "session": "laptop build", "host": "laptop", "agent": "worker-2"}
CHANGE = {"repo": "example/web", "pr": "934", "branch": "feat/panel", "commit": "1a2b3c4d", "ships": ["merge", "deploy"]}
ASK = {"words": "the panel margin is off on phones", "where": "his chat with the bot", "at": "2026-12-15 18:29"}


def events(env, what=None):
    rows = goals._rows(env.m.store, "SELECT * FROM inbox_events WHERE source='session' ORDER BY id")
    out = [dict(r, meta=json.loads(r["meta_json"])["session_event"]) for r in rows]
    return [e for e in out if what is None or e["meta"]["what"] == what]


def session_rows(env):
    return [r for r in goals._rows(env.m.store, "SELECT * FROM outbox WHERE mode='session' ORDER BY id")]


def approved(env, queued, **extra):
    out = send(env, **{"from": SESSION}, **extra)
    press(env, "Approve")
    env.m.execute = AsyncMock()
    reach(env, queued[-1])
    return out


# --- in: a proof enters with its origin, or not at all ------------------------------------------------

def test_a_proof_with_an_origin_enters_as_an_inbound_with_it(env):
    out = asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": CAPTION, "about": "checkout page",
                                                "from": SESSION, "change": CHANGE, "ask": ASK}))
    assert out["ok"]
    [ev] = events(env, "proof")
    assert ev["kind"] == "session" and ev["chat_id"] == f"session:{SID}" and ev["status"] == "done"
    assert ev["meta"]["origin"] == {"surface": "session", "session_id": SID, "host": "laptop",
                                    "session": "laptop build", "agent": "worker-2"}
    assert ev["meta"]["payload"]["ids"] == {"proof": out["review_id"], "proof_outbox": out["outbox_id"]}
    assert the_item(env)["action"] == dict(CHANGE, kind="code") and the_item(env)["ask"] == ASK


def test_a_proof_with_no_origin_is_refused(env):
    for sender in (None, {"session": "laptop build"}, {"session_id": SID}):
        with pytest.raises(localproof.Refused, match="origin|machine"):
            asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": CAPTION,
                                                  **({"from": sender} if sender else {})}))
    assert env.sent == [] and events(env) == []


# --- decide: his Approve is an event; its outcome is one Outbox item on the session surface --------------

def test_his_approve_becomes_an_inbox_event_and_decide_makes_one_outbox_item(env, queued):
    send(env, **{"from": SESSION})
    press(env, "Approve")
    [event] = queued
    assert event["meta"]["payload"]["origin"]["session_id"] == SID
    assert event["meta"]["payload"]["review"]["verdict"] == "approve"
    env.m.execute = AsyncMock()
    reach(env, event)
    reach(env, event)                                  # a replay decides nothing twice
    [row] = session_rows(env)
    assert row["status"] == "queued" and row["target"] == f"session:laptop:{SID}" and row["kind"] == "review"
    env.m.execute.assert_not_awaited()
    assert the_item(env)["reviews"][0]["outbox_id"] == row["id"]


def test_the_item_goes_queued_sent_delivered(env, queued):
    approved(env, queued)
    [row] = session_rows(env)
    rid = row["id"]
    for state, how in (("sent", ""), ("delivered", "tool round")):
        got = asyncio.run(sessionloop.report(env.m, {"outbox_id": rid, "state": state, "how": how,
                                                     "to": {"session_id": SID}}))
        assert got["changed"] and env.m.store.get_outbox(rid)["status"] == state
    item = sessionloop.item_of(env.m.store.get_outbox(rid))
    assert [s["state"] for s in item["states"]] == ["queued", "sent", "delivered"]
    assert env.m.store.get_outbox(rid)["sent_at"]
    [where] = sessionloop.where(env.m.store, the_item(env)["id"])
    assert where["items"][0]["sent"] and where["items"][0]["delivered"] and where["origin"]["host"] == "laptop"


def test_an_ended_session_makes_it_failed_with_the_reason_and_he_is_told_once(env, queued):
    out = approved(env, queued)
    [row] = session_rows(env)
    before = len(env.sent)
    for _ in range(2):
        asyncio.run(sessionloop.report(env.m, {"outbox_id": row["id"], "state": "failed",
                                               "reason": "the session has ended (no running process for it)"}))
    stored = env.m.store.get_outbox(row["id"])
    assert stored["status"] == "failed" and "ended" in stored["last_error"]
    told = env.sent[before:]
    assert len(told) == 1 and told[0][1].startswith("Not delivered to the session that sent “") and "laptop" not in told[0][1]
    assert "the session has ended" in told[0][1]
    assert told[0][3]["telegram_reply_to"] == out["message_id"]
    assert len(events(env, "failed")) == 1
    # A retry, reported by the transport, keeps the item and counts the attempt.
    asyncio.run(sessionloop.report(env.m, {"outbox_id": row["id"], "state": "requeue"}))
    again = env.m.store.get_outbox(row["id"])
    assert again["status"] == "queued" and again["attempts"] == 1
    assert sessionloop.item_of(again)["states"][-1]["state"] == "retried"


# --- back: "acted" is an event that closes the review ----------------------------------------------------

def test_acted_comes_back_as_an_event_and_closes_the_review(env, queued):
    out = approved(env, queued)
    [row] = session_rows(env)
    facts = {"merge_commit": "9f8e7d6c", "deploy": "deploy-123", "deploy_ok": True, "checked_live": "the panel at 390"}
    got = asyncio.run(sessionloop.report_acted(env.m, out["review_id"], "merged and deployed", facts))
    assert got["changed"] and got["acted"] == [1]
    [ev] = events(env, "acted")
    assert ev["status"] == "done"
    assert ev["meta"]["answers"]["outbox"] == row["id"] and ev["meta"]["answers"]["review"] == 1
    review = the_item(env)["reviews"][0]
    assert review["acted"]["note"] == "merged and deployed" and review["acted"]["facts"] == facts
    assert proofreview.owed_list(env.m.store) == []
    assert sessionloop.item_of(env.m.store.get_outbox(row["id"]))["acted"]["facts"] == facts
    assert [m[1] for m in env.sent].count("Live: merged and deployed") == 1
    again = asyncio.run(sessionloop.report_acted(env.m, out["review_id"], "again"))
    assert not again["changed"] and len(events(env, "acted")) == 1


# --- the follow-up when an Approve is not acted on ----------------------------------------------------

def _due(env):
    store = env.m.store
    goals._write(store, "UPDATE followups SET due_at=? WHERE status='pending'", (time.time() - 1,))
    return [r for r in store.due_followups() if r.get("kind") == "proof"]


def test_no_acted_in_time_raises_one_follow_up(env, queued):
    approved(env, queued)
    [row] = _due(env)
    assert env.m.store.mark_followup_fired(row["id"]) and env.m.release_followup(row)
    event = queued[-1]
    assert event["meta"]["proof_owed"]["n"] == 1 and event["meta"]["payload"]["ids"]["review"] == 1
    reach(env, event)
    rows = session_rows(env)
    assert len(rows) == 2 and sessionloop.item_of(rows[1])["why"] == "reminder"
    assert sessionloop.item_of(rows[1])["payload"]["steps"][-1]["step"] == "reminder"
    # Still nothing reported: the next time he is told it is stuck, once.
    [row] = _due(env)
    env.m.store.mark_followup_fired(row["id"])
    env.m.release_followup(row)
    before = len(env.sent)
    reach(env, queued[-1])
    assert [m[1] for m in env.sent[before:]] == ["Approved, not live yet: the session has not reported it done."]
    assert _due(env) == [] and len(session_rows(env)) == 2


# --- the change-over ---------------------------------------------------------------------------------

def test_the_change_over_carries_each_open_review_once(env):
    store = env.m.store
    tokens = []
    for _ in range(4):
        tokens.append(send(env, **{"from": SESSION})["review_id"])
    no_origin = send(env)["review_id"]
    olds = [{"n": 1, "verdict": "comment", "words": "bigger", "state": "open", "at": time.time() - 99},
            {"n": 1, "verdict": "approve", "words": "", "state": "done", "at": time.time() - 99,
             "delivery": {"state": "delivered", "at": time.time() - 50, "how": "wake"}},
            {"n": 1, "verdict": "comment", "words": "move it", "state": "open", "at": time.time() - 99,
             "delivery": {"state": "undelivered", "reason": "the session has ended", "at": time.time() - 40}},
            {"n": 1, "verdict": "comment", "words": "not decided yet", "state": "queued", "at": time.time()}]
    for token, review in zip(tokens, olds):
        raw = proofreview._load(store, token)
        raw["reviews"] = [review]
        proofreview._save(store, token, raw)
    raw = proofreview._load(store, no_origin)
    raw["reviews"] = [dict(olds[0])]
    proofreview._save(store, no_origin, raw)
    assert sessionloop.carry_over(store) == 3
    assert sessionloop.carry_over(store) == 0
    rows = {sessionloop.item_of(r)["payload"]["ids"]["proof"]: r for r in session_rows(env)}
    assert set(rows) == set(tokens[:3])
    assert [rows[t]["status"] for t in tokens[:3]] == ["queued", "delivered", "failed"]
    assert sessionloop.item_of(rows[tokens[2]])["ended"] is True
    assert proofreview.owed_list(store) == [{"id": tokens[1], "n": 1, "session_id": SID}]
    assert len([r for r in _due(env)]) == 1           # the owed Approve has its follow-up


# --- the machine's transport ----------------------------------------------------------------------------

@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setenv("PROOF_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("PROOF_INBOX_HOST", "laptop")
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    rec = {"pid": os.getpid(), "sessionId": SID, "name": "laptop build", "status": "busy", "updatedAt": time.time()}
    (tmp_path / "claude" / "sessions" / "1.json").write_text(json.dumps(rec))
    return tmp_path


def _round(mac, answer):
    feed = mac / "feed.json"
    feed.write_text(json.dumps(answer))
    proofinbox.cycle(feed=feed, out=mac / "out.jsonl")
    return [json.loads(x) for x in (mac / "out.jsonl").read_text().splitlines()][-1]


def _take(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": SID, "tool_name": "Read"})))
    proofinbox.hook("post")
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def test_the_mac_transport_delivers_an_item_it_is_handed_and_reads_nothing_else(mac, monkeypatch, capsys):
    payload = {"v": 1, "kind": "proof_review", "origin": {"session_id": SID, "host": "laptop"},
               "proof": {"id": "0a1b2c3d", "caption": "Checkout"}, "review": {"n": 1, "verdict": "comment",
                                                                           "words": "bigger"},
               "ids": {"proof": "0a1b2c3d", "review": 1, "outbox": 7}, "steps": []}
    stray = {"id": "11112222", "n": 1, "session_id": SID, "host": "laptop", "text": "a review it was never handed"}
    last = _round(mac, {"ok": True, "items": [{"outbox_id": 7, "status": "queued", "session_id": SID,
                                              "host": "laptop", "payload": payload}],
                        "ended": [], "owed": [], "pending": [stray]})
    assert [(r["outbox_id"], r["state"]) for r in last["reports"]] == [(7, "sent")]
    assert sorted(os.listdir(mac / "inbox" / SID)) == ["ob7.json"]
    assert json.loads((mac / "inbox" / SID / "ob7.json").read_text())["payload"] == payload
    text = _take(monkeypatch, capsys)
    assert "review 0a1b2c3d" in text and "a review it was never handed" not in text


# --- one payload, field for field, there and back ---------------------------------------------------------

def _json_block(text):
    return json.loads(re.search(r"```json\n(.*)\n```", text, re.S).group(1))


def test_one_review_arrives_in_the_session_exactly_as_it_entered_and_comes_back_the_same_way(
        env, queued, mac, monkeypatch, capsys):
    store = env.m.store
    files = [{"path": str(env.shot), "caption": "Panel, desktop"}, {"path": str(env.shot), "caption": "Panel, phone"}]
    out = asyncio.run(localproof.accept(env.m, {"files": files, "name": "Deal panel", "about": "the deal panel margin",
                                                "on_approve": "merge PR #934 and deploy", "from": SESSION,
                                                "change": CHANGE, "ask": ASK}))
    env.message_id = out["message_id"]
    env.keys = next(m[3]["telegram_buttons"] for m in reversed(env.sent) if "telegram_buttons" in m[3])
    press(env, "Approve")
    entered = queued[-1]["meta"]["payload"]
    # What entered the inbox: the origin, the whole record, his verdict, the message he answered, ids and steps.
    assert entered["origin"] == {"surface": "session", "session_id": SID, "host": "laptop", "session": "laptop build",
                                 "agent": "worker-2"}
    proof = entered["proof"]
    assert proof["id"] == out["review_id"] and proof["caption"] == "Deal panel" and proof["name"] == "Deal panel"
    assert proof["about"] == "the deal panel margin" and proof["action"] == dict(CHANGE, kind="code")
    assert proof["on_approve"] == {"kind": "run", "action": "merge PR #934 and deploy"}
    assert [(p["n"], p["caption"], "message_id" in p, "outbox_id" in p) for p in proof["pictures"]] == [
        (1, "Panel, desktop", True, True), (2, "Panel, phone", True, True)]
    assert entered["ask"] == ASK and entered["stored"]["action"] == dict(CHANGE, kind="code") and entered["stored"]["from"] == SESSION
    assert entered["review"]["verdict"] == "approve" and entered["review"]["reply_to"] == out["message_id"]
    assert entered["ids"]["proof"] == out["review_id"] and entered["ids"]["review"] == 1 and entered["ids"]["followup"]
    assert [s["step"] for s in entered["steps"]] == ["reviewed", "inbox"]
    # Decide: the Outbox item carries it on, only adding.
    env.m.execute = AsyncMock()
    reach(env, queued[-1])
    [row] = session_rows(env)
    in_outbox = sessionloop.item_of(row)["payload"]
    assert sessionloop.extends(entered, in_outbox) and in_outbox["ids"]["outbox"] == row["id"]
    assert [s["step"] for s in in_outbox["steps"]] == ["reviewed", "inbox", "decided"]
    # The transport is handed exactly that, and the session receives exactly that.
    answer = asyncio.run(localproof.sync(env.m, {"host": "laptop"}))
    [handed] = answer["items"]
    assert handed["payload"] == in_outbox
    _round(mac, json.loads(json.dumps(answer)))
    on_disk = json.loads((mac / "inbox" / SID / f"ob{row['id']}.json").read_text())["payload"]
    text = _take(monkeypatch, capsys)
    arrived = _json_block(text)
    assert on_disk == in_outbox and arrived == in_outbox and sessionloop.extends(entered, arrived)
    assert "Deal panel" in text and "merge PR #934 and deploy" in text
    # Its reports go back up: sent, then delivered.
    reports = [json.loads(x) for x in (mac / "inbox" / "acks.jsonl").read_text().splitlines()]
    asyncio.run(localproof.sync(env.m, {"host": "laptop", "reports": reports}))
    assert store.get_outbox(row["id"])["status"] == "delivered"
    # The way back: "acted" carries that item's payload and the ids of the exact Approve it completes.
    facts = {"merge_commit": "9f8e7d6c", "deploy": "https://example.test/deploys/55", "deploy_ok": True,
             "checked_live": "the panel at 390 and 1400"}
    asyncio.run(sessionloop.report_acted(env.m, out["review_id"], "merged #934, deployed", facts))
    [ev] = events(env, "acted")
    assert ev["meta"]["payload"] == in_outbox
    assert ev["meta"]["answers"] == {"proof": out["review_id"], "review": 1, "followup": entered["ids"]["followup"],
                                     "proof_outbox": in_outbox["ids"]["proof_outbox"], "outbox": row["id"]}
    assert ev["meta"]["origin"] == entered["origin"]
    assert ev["meta"]["return"]["facts"] == facts and ev["meta"]["return"]["note"] == "merged #934, deployed"
    assert the_item(env)["reviews"][0]["acted"]["facts"] == facts
    assert the_item(env)["reviews"][0]["state"] == "answered"     # the review closes with the Approve it completes


# --- the inbox runs a session's event with the session surface's own Decide step ------------------------

def test_the_inbox_hands_a_session_event_to_its_own_handler(env):
    store = env.m.store
    seen = []

    async def handler(event):
        seen.append(json.loads(event["meta_json"])["session_event"]["what"])
        return None

    async def go():
        inbox = Inbox(store, lambda *a, **k: None, session_handler=handler)
        assert inbox.submit(f"session:{SID}", "session", "acted:x:1", "session", "Acted on",
                            {"session_event": {"what": "acted"}}, kind="session") == "queued"
        await asyncio.wait_for(inbox.tasks[f"session:{SID}"], 5)
    asyncio.run(go())
    assert seen == ["acted"]
    row = store.inbox_event_by_source("session", "acted:x:1")
    assert row["status"] == "done" and row["kind"] == "session"


def test_a_review_given_under_the_older_answer_is_not_given_again_after_the_change_over(mac, monkeypatch, capsys):
    payload = {"v": 1, "kind": "proof_review", "origin": {"session_id": SID, "host": "laptop"},
               "proof": {"id": "0a1b2c3d"}, "review": {"n": 1, "verdict": "comment", "words": "bigger"},
               "ids": {"proof": "0a1b2c3d", "review": 1, "outbox": 8}, "steps": []}
    folder = mac / "inbox" / SID
    folder.mkdir(parents=True)
    (folder / "0a1b2c3d.1.taken").write_text("{}")
    last = _round(mac, {"ok": True, "items": [{"outbox_id": 8, "status": "queued", "session_id": SID,
                                              "host": "laptop", "payload": payload}], "ended": [], "owed": []})
    assert [(r["outbox_id"], r["state"]) for r in last["reports"]] == [(8, "delivered")]
    assert not (folder / "ob8.json").exists() and _take(monkeypatch, capsys) == ""



# --- an email takes the same path as a code change ------------------------------------------------------

EMAIL = {"kind": "email", "mailbox": "work", "thread": "thr-77", "in_reply_to": "msg-76", "draft_id": "dr-5",
         "to": ["dana@example.com"], "cc": ["lee@example.com"], "subject": "Re: the panel",
         "attachments": ["panel.pdf"], "body": "Hi Dana,\n\n  The panel is fixed; see the attached.  \n\nBest,\n",
         "does": "send"}


def test_an_email_proof_enters_with_its_fields_and_shows_him_the_exact_email(env):
    out = asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": "Draft to Dana", "from": SESSION,
                                                "action": EMAIL}))
    proof_msg = next(m for m in env.sent if "telegram_buttons" in m[3])
    assert "On Approve: send the email to dana@example.com (cc lee@example.com)" in proof_msg[1]
    shown = env.sent[-1]
    assert shown[3]["telegram_reply_to"] == out["message_id"]
    # The exact body, inner spaces and line breaks included (a chat message cannot end in a line break, so the one
    # at its very end is the only thing a chat leaves off; the stored action, what goes out, keeps it).
    assert shown[1] == ("To: dana@example.com\nCc: lee@example.com\nSubject: Re: the panel\nAttachments: panel.pdf"
                        "\n\n" + EMAIL["body"]).rstrip("\n")
    assert the_item(env)["action"] == EMAIL
    [ev] = events(env, "proof")
    assert ev["meta"]["origin"]["session_id"] == SID


def test_an_email_action_is_refused_without_what_goes_out(env):
    for bad in (dict(EMAIL, body=""), dict(EMAIL, to=[]), dict(EMAIL, does="maybe"), dict(EMAIL, colour="red")):
        with pytest.raises(localproof.Refused):
            asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": "Draft", "from": SESSION,
                                                  "action": bad}))
    assert env.sent == []


def test_an_approved_email_arrives_exactly_and_comes_back_with_the_sent_ids(env, queued, mac, monkeypatch, capsys):
    out = asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": "Draft to Dana", "from": SESSION,
                                                "action": EMAIL, "ask": ASK}))
    env.message_id = out["message_id"]
    env.keys = next(m[3]["telegram_buttons"] for m in reversed(env.sent) if "telegram_buttons" in m[3])
    press(env, "Approve")
    entered = queued[-1]["meta"]["payload"]
    assert entered["proof"]["action"] == EMAIL and entered["stored"]["action"] == EMAIL
    env.m.execute = AsyncMock()
    reach(env, queued[-1])
    env.m.execute.assert_not_awaited()                 # Blatbot sends nothing itself: the session does, on his yes
    [row] = session_rows(env)
    answer = asyncio.run(localproof.sync(env.m, {"host": "laptop"}))
    _round(mac, json.loads(json.dumps(answer)))
    text = _take(monkeypatch, capsys)
    arrived = _json_block(text)
    assert arrived == sessionloop.item_of(row)["payload"] and sessionloop.extends(entered, arrived)
    assert arrived["proof"]["action"]["body"] == EMAIL["body"]
    assert "His Approve is his yes for exactly this email" in text and "--sent-message-id" in text
    facts = {"sent_message_id": "msg-90", "sent_thread_id": "thr-77", "sent_at": "2026-12-15T19:40:00Z",
             "sent_to": ["dana@example.com", "lee@example.com"]}
    asyncio.run(sessionloop.report_acted(env.m, out["review_id"], "sent the reply", facts))
    [ev] = events(env, "acted")
    assert ev["meta"]["payload"] == arrived and ev["meta"]["return"]["facts"] == facts
    assert ev["meta"]["answers"]["outbox"] == row["id"]
    assert [m[1] for m in env.sent].count("Sent: sent the reply") == 1


def _pre(monkeypatch, capsys, cmd):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": SID, "tool_name": "Bash",
                                                             "tool_input": {"command": cmd}})))
    proofinbox.hook("pre")
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else None


def test_with_the_switch_on_a_send_of_an_unsent_email_or_unshipped_code_needs_its_fields(mac, monkeypatch, capsys):
    origin = f"--session-id {SID} --session-host laptop"
    draft = f"ssh server \"~/proof-shots/send.sh {origin} --live /tmp/d.png 'Draft to Dana' 'the reply to Dana'\""
    code = (f"ssh server \"~/proof-shots/send.sh {origin} --on-approve 'merge PR #12 and deploy' /tmp/a.png "
            f"'Panel fixed' 'the panel margin'\"")
    assert _pre(monkeypatch, capsys, draft) is None and _pre(monkeypatch, capsys, code) is None    # switch off
    (mac / "inbox").mkdir(exist_ok=True)
    (mac / "inbox" / "require-fields").write_text("")
    assert "--email-body-file" in _pre(monkeypatch, capsys, draft)
    assert "--repo" in _pre(monkeypatch, capsys, code)
    full_email = draft.replace("--live ", "--email-to dana@example.com --email-subject 'Re: the panel' "
                                         "--email-body-file /tmp/body.txt --email-does send ")
    full_code = code.replace("--on-approve", "--repo example/web --pr 12 --ships merge,deploy --on-approve")
    assert _pre(monkeypatch, capsys, full_email) is None and _pre(monkeypatch, capsys, full_code) is None
    # Mentioning email in what a code proof shows does not make it an email.
    other = code.replace("'the panel margin'", "'the email settings page'")
    assert "--email" not in (_pre(monkeypatch, capsys, other) or "")
