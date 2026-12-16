"""Approve, Disapprove and Comment on a proof go through the follow-up queue into the event inbox (gate/proofreview.py).

2026-12-14, the owner: "there should be approve, disapprove, comment. comment sends an event to the 'followup
queue which goes back to the event inbox and then the event has the comment attached for the runner", and "for
some approves, an additional action needs to be done, so it needs to get sent to the follow up queue and then
back into the event inbox." Each review goes on the follow-up queue (kind "proof") due at once, is released
into the event inbox as a timer event carrying the review, and is decided there: a proof from Blatbot's own
request or task gets a new request of his on that task; a proof from outside stays open for its sender and
shows in `localproof.py --reviews`. Nothing here touches Telegram: every Bot API call is replaced, the tick
runner is a stub, and every person, task and checklist is invented."""
from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api
from inkbox_claude.gate import localproof, proofreview
from inkbox_claude.gate.inbox import Inbox
from inkbox_claude.gate.manager import GateSessionManager
from test_proof_review import (BOX, CAPTION, DELIVERABLE, OWNER, env, keyboard, press, say,  # noqa: F401
                               shown, the_item)


@pytest.fixture
def queued(monkeypatch):
    """The inbox is on: what the follow-up queue releases goes to a list, as the inbox would hold it."""
    held = []

    def queue_timer(self, chat, sid, meta, *, body=""):
        held.append({"chat": chat, "sid": sid, "meta": meta, "body": body})
        return True
    monkeypatch.setattr(GateSessionManager, "queue_timer", queue_timer)
    return held


class FeedbackJudge:
    """The reply judgment on a proof photo, answering a fixed chance that the reply is feedback on its work."""

    def __init__(self, p):
        self.p, self.calls = p, []

    async def judge_proof_feedback(self, *, message, caption, shows=""):
        self.calls.append({"message": message, "caption": caption, "shows": shows})
        return self.p


def reach(env, event):
    """The inbox reaches a released review: the timer handler, as the inbox worker calls it."""
    async def go():
        out = await env.m.handle_timer_event({"meta_json": json.dumps(event["meta"])})
        await asyncio.sleep(0)
        return out
    return asyncio.run(go())


def send(env, **extra):
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "about": "checkout page",
                                              **extra}))
    assert out["ok"], out
    # The proof's own message (a line under an earlier proof may follow it, e.g. "Live." when it fixes one).
    env.keys = next(m[3]["telegram_buttons"] for m in reversed(env.sent) if "telegram_buttons" in m[3])
    env.message_id = out["message_id"]
    return out


def blatbot_task(env):
    """A request of the owner's on a task, the way Blatbot's own build work is recorded."""
    store = env.m.store
    task = store.create_task("Checkout page", [])
    req = store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="Owner",
                               mode="telegram", subject="", original_message="build the checkout page",
                               summary="Build the checkout page", scopes=["web", "code"],
                               prompt="build the checkout page", state="done", task_id=int(task["id"]))
    return task, req


def proof_rows(env):
    return [r for r in env.m.store.console_followups(100) if r.get("kind") == "proof"]


def requests_on(env, task):
    store = env.m.store
    with store._lock:
        rows = store._db.execute("SELECT id FROM requests WHERE task_id=? ORDER BY id", (int(task["id"]),)).fetchall()
    return [store.get_request(int(r["id"])) for r in rows]


# --- three buttons, his taps only -----------------------------------------------------------------

def test_every_proof_carries_approve_disapprove_and_comment_within_64_bytes(env):
    out = send(env)
    assert [[b["text"] for b in r] for r in keyboard(env)] == [["Approve", "Disapprove", "Comment"]]
    assert out["buttons"] == ["Approve", "Disapprove", "Comment"] and out["review_id"] == the_item(env)["id"]
    for row in keyboard(env):
        for b in row:
            assert len(b["callback_data"].encode()) <= 64
    assert keyboard(env)[0][2]["callback_data"].endswith(":c")


def test_only_the_owners_comment_tap_counts(env, queued):
    send(env)
    for who in ({"from_id": "555"}, {"chat_type": "group", "chat_id": "-100200"}, {"is_bot": True}):
        assert press(env, "Comment", **who) == "refused"
    assert len(env.sent) == 1 and proof_rows(env) == [] and queued == []


# --- Approve ----------------------------------------------------------------------------------------

def test_approve_with_no_action_is_a_done_event_in_the_inbox_and_starts_no_run(env, queued):
    _task, req = blatbot_task(env)
    send(env, **{"from": {"request_id": req.id}})
    assert press(env, "Approve") == "approved" and shown(env) == [["Approved"]]
    assert len(queued) == 1 and queued[0]["sid"].startswith("followup:")
    proof = queued[0]["meta"]["proof"]
    assert proof["verdict"] == "approve" and proof["on_approve"] == {} and proof["caption"] == CAPTION
    assert proof["from"] == {"request_id": req.id}
    assert queued[0]["body"] == f"Approved: {CAPTION}."
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "done"
    env.m.execute.assert_not_awaited()
    review = the_item(env)["reviews"][0]
    assert review["verdict"] == "approve" and review["state"] == "done"
    row = proof_rows(env)[0]
    assert row["status"] == "fired" and row["kind"] == "proof"
    # A second tap is not a second event.
    assert press(env, "Approve") == "already" and len(queued) == 1 and len(proof_rows(env)) == 1


def test_approve_with_a_box_ticks_it_when_the_inbox_reaches_it(env, queued, monkeypatch):
    monkeypatch.setattr(proofreview, "TAP_WAIT_S", 0.05)
    send(env, tick={"deliverable": DELIVERABLE, "box": BOX})
    assert press(env, "Approve") == "ticking"
    assert env.runner.calls == [] and the_item(env)["status"] == "ticking"
    assert queued[0]["meta"]["proof"]["on_approve"]["kind"] == "tick"
    assert queued[0]["body"] == f"Approved: {CAPTION}. Tick: {BOX}."
    assert press(env, "Approve") == "busy"                      # never started twice
    assert reach(env, queued[0]) == "done"
    assert env.runner.calls == [{"bot": "shoplist_bot", "deliverable": DELIVERABLE, "box": BOX, "mode": "tap"}]
    assert the_item(env)["status"] == "ticked" and shown(env) == [[f"Ticked: {BOX}"]]
    # The inbox replaying the same event never ticks again.
    assert reach(env, queued[0]) == "done" and len(env.runner.calls) == 1


def test_an_approved_action_runs_on_the_task_that_sent_the_proof(env, queued):
    task, req = blatbot_task(env)
    action = "send the drafted follow-up to the vendor"
    send(env, on_approve=action, **{"from": {"request_id": req.id}})
    assert env.sent[-1][1] == f"{CAPTION}\n\nOn Approve: {action}"
    assert press(env, "Approve") == "approved"
    assert queued[0]["meta"]["proof"]["on_approve"] == {"kind": "run", "action": action}
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "done"
    new = requests_on(env, task)[-1]
    assert new.id != req.id and new.state == "approved" and new.chat_id == f"tg:{OWNER}"
    assert new.sender == f"telegram:{OWNER}" and new.scopes == ["web", "code"]
    assert action in new.prompt and "nothing else" in new.prompt
    assert new.status["proof_review"]["verdict"] == "approve"
    env.m.execute.assert_awaited_once()
    assert the_item(env)["reviews"][0]["state"] == "started"
    # Approve again: nothing more runs.
    assert press(env, "Approve") == "already"
    assert len(requests_on(env, task)) == 2 and len(queued) == 1


def test_an_approved_action_from_outside_stays_open_for_its_session(env, queued):
    send(env, on_approve="merge the pull request", **{"from": {"session": "laptop build"}})
    press(env, "Approve")
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "open"
    env.m.execute.assert_not_awaited()
    listed = proofreview.summary(env.m.store, session="laptop build")
    assert listed[0]["open"] and listed[0]["reviews"][0] == {"verdict": "approve", "comment": "", "state": "open",
                                                             "for": "laptop build"}


# --- Comment and Disapprove -------------------------------------------------------------------------

def test_comment_asks_on_the_photo_and_his_words_reach_the_runner_on_its_task(env, queued):
    task, req = blatbot_task(env)
    send(env, **{"from": {"request_id": req.id}})
    assert press(env, "Comment") == "comment"
    target, question, _mode, meta = env.sent[-1]
    assert question == "What is your comment on this?" and meta["telegram_reply_to"] == env.message_id
    assert the_item(env)["status"] == "open" and queued == []        # a comment neither ticks nor disapproves
    out = say(env, "make the pay button full width on the phone")
    assert [t for _c, t, _m, _meta in out] == ["Kept with the proof; it goes to its task."]
    assert len(queued) == 1
    proof = queued[0]["meta"]["proof"]
    assert proof["verdict"] == "comment" and proof["comment"] == "make the pay button full width on the phone"
    assert queued[0]["body"] == f"Comment: {CAPTION}. make the pay button full width on the phone"
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "done"
    new = requests_on(env, task)[-1]
    assert "make the pay button full width on the phone" in new.prompt and new.status["proof_review"]["verdict"] == "comment"
    assert new.original_message == "make the pay button full width on the phone"
    env.m.execute.assert_awaited_once()
    assert the_item(env)["status"] == "open"
    # A reply on the photo itself that is feedback on its work is a comment too, and each comment is its own event.
    env.m.answer_judge = FeedbackJudge(0.93)
    say(env, "and the total in bold", reply_to_message_id=f"tg:{OWNER}:{env.message_id}")
    assert len(queued) == 2 and queued[1]["meta"]["proof"]["comment"] == "and the total in bold"


def test_disapprove_with_his_words_from_outside_stays_open_and_shows_in_reviews(env, queued):
    send(env, **{"from": {"session": "laptop build"}})
    assert press(env, "Disapprove") == "disapproved" and shown(env) == [["Disapproved"]]
    assert env.sent[-1][1] == "What should change in this?"
    say(env, "the heading is cut off")
    proof = queued[0]["meta"]["proof"]
    assert proof["verdict"] == "disapprove" and proof["comment"] == "the heading is cut off"
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "open"
    env.m.execute.assert_not_awaited()
    out = asyncio.run(localproof.reviews(env.m, {"session": "laptop build"}))
    assert out["ok"] and out["reviews"][0]["reviews"] == [{"verdict": "disapprove", "comment": "the heading is cut off",
                                                          "state": "open", "for": "laptop build"}]
    assert asyncio.run(localproof.reviews(env.m, {"session": "another session"}))["reviews"] == []
    # Disapprove again is not a second event.
    assert press(env, "Disapprove") == "already" and len(queued) == 1


def test_disapprove_with_no_answer_enters_as_no_detail_after_the_window(env, queued):
    _task, req = blatbot_task(env)
    send(env, **{"from": {"request_id": req.id}})
    press(env, "Disapprove")
    assert asyncio.run(proofreview.lapse(env.m)) == 0 and queued == []
    item = the_item(env)
    token = item.pop("id")
    item["asking"]["at"] = time.time() - proofreview.ANSWER_WINDOW_S - 5
    proofreview._save(env.m.store, token, item)
    assert asyncio.run(proofreview.lapse(env.m)) == 1
    proof = queued[0]["meta"]["proof"]
    assert proof["verdict"] == "disapprove" and proof["comment"] == ""
    assert queued[0]["body"] == f"Disapproved: {CAPTION}. No detail."
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "open"                     # nothing to change without his words
    env.m.execute.assert_not_awaited()
    assert asyncio.run(proofreview.lapse(env.m)) == 0 and len(queued) == 1


# --- through a real event inbox ---------------------------------------------------------------------

def test_the_inbox_keeps_an_outside_review_open_until_a_later_proof_fixes_it(env):
    m = env.m
    inbox = Inbox(m.store, session_factory=lambda *a, **k: None, timer_handler=m.handle_timer_event)

    class Gateway:
        def _ensure_inbox(self):
            return inbox
    m.gateway = Gateway()
    send(env, **{"from": {"session": "laptop build"}})
    old = the_item(env)["id"]
    press(env, "Disapprove")

    async def answer_and_drain():
        await m.get(f"tg:{OWNER}").handle_inbound("the heading is cut off", "telegram", {
            "sender": f"telegram:{OWNER}", "to": OWNER, "telegram_chat_id": OWNER, "telegram_user_id": OWNER,
            "conversation_kind": "direct"})
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not any(not t.done() for t in inbox.tasks.values()):
                break
    asyncio.run(answer_and_drain())
    rows = [r for r in m.store.console_inbox(50) if r["source"] == "timer"]
    assert len(rows) == 1 and rows[0]["status"] == "open" and "the heading is cut off" in rows[0]["preview"]
    view = api.inbox_view(m.store)
    events = [e for lane in view["lanes"] for e in lane["events"] if e["kind"] == "proof"]
    assert events and events[0]["kind_label"] == "Proof" and events[0]["status"] == "open"
    # The sender makes the change and sends a new proof that fixes the old one.
    out = send(env, fixes=old, **{"from": {"session": "laptop build"}})
    assert out["fixes"] is True
    assert [r for r in m.store.console_inbox(50) if r["source"] == "timer"][0]["status"] == "done"
    old_item = next(i for i in proofreview.items(m.store) if i["id"] == old)
    assert old_item["reviews"][0]["state"] == "answered" and old_item["reviews"][0]["by"] == out["review_id"]


# --- who sent it --------------------------------------------------------------------------------------

def test_a_sender_that_does_not_exist_is_refused(env):
    for bad in ({"request_id": 999999}, {"task_id": 999999}, {"request_id": "twelve"}, {"session": "x" * 81}):
        with pytest.raises(localproof.Refused):
            asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "from": bad}))
    with pytest.raises(localproof.Refused, match="not both"):
        asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "on_approve": "merge it",
                                            "tick": {"deliverable": DELIVERABLE, "box": BOX}}))
    assert env.sent == []


def test_a_blatbot_code_run_names_its_request_for_its_proofs(monkeypatch, tmp_path):
    from inkbox_claude.gate import devwork
    monkeypatch.setenv(localproof.SOCKET_ENV, str(tmp_path / "local.sock"))
    assert devwork.proof_env(42) == {localproof.SOCKET_ENV: str(tmp_path / "local.sock"), localproof.REQUEST_ENV: "42"}
    monkeypatch.setenv(localproof.REQUEST_ENV, "42")
    monkeypatch.delenv(localproof.SESSION_ENV, raising=False)
    monkeypatch.delenv(localproof.TASK_ENV, raising=False)
    assert localproof.sender_from_env() == {"request_id": "42"}
