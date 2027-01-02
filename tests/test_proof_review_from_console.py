"""A proof reviewed from the console's Approvals page (gate/proofreview.py console_review, console/proofs.py).

2026-12-20, the owner: "i should be able to approve from blatbot console", "if i approve on telegram the console
should be updated. if i approve on console, telegram buttons should be updated", "or disapprove or comment or
whatever", "it all needs to be logged here." Nothing here touches Telegram: every Bot API call is replaced, sends go
to a list, and every caption, person, repository and chat is invented.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude.console import approvalsledger, events, proofs
from inkbox_claude.gate import localproof, proofreview
from test_proof_review import BOX, CAPTION, env, press, send_proof, shown, the_item  # noqa: F401
from test_proof_review_inbox import queued, send as send_one  # noqa: F401
from test_proof_several_chats import TEAM, TEAM_NAME, chats, edits, send as send_group  # noqa: F401

EMAIL = {"kind": "email", "to": ["pat@example.test"], "subject": "Thursday", "body": "Thursday at ten works.",
         "does": "send"}


def console(env, verdict, words=""):
    return asyncio.run(proofreview.console_review(env.m, the_item(env)["id"], verdict, words))


def reviews(env):
    return [(r["verdict"], r.get("words") or "", r.get("via") or "") for r in the_item(env)["reviews"]]


def questions(env):
    return [t for _c, t, _m, _meta in env.sent if t.startswith("What ")]


# --- the same press as a tap --------------------------------------------------------------------------------------

def test_approve_in_the_console_is_recorded_once_and_edits_the_telegram_buttons(env, queued):
    send_one(env)
    out = console(env, "approve")
    assert out == {"ok": True, "result": "approved", "line": "Approved.", "status": "approved"}
    assert shown(env) == [["Approved"]]                       # the Telegram message shows it
    assert reviews(env) == [("approve", "", "console")]
    assert len(queued) == 1                                    # into the event inbox, as a tap's review goes
    assert the_item(env)["reviews"][0]["tap"]["via"] == "console"
    # Pressed again here or tapped on Telegram: where it stands, and nothing new is recorded.
    again = console(env, "approve")
    assert (again["ok"], again["result"], again["line"]) == (False, "already", "Already approved. Nothing changed.")
    assert press(env, "Approve") == "already"
    assert len(reviews(env)) == 1 and len(queued) == 1


def test_a_telegram_tap_first_leaves_the_console_press_with_the_taps_own_words(env, queued):
    send_one(env)
    assert press(env, "Approve") == "approved"
    assert console(env, "approve")["line"] == "Already approved. Nothing changed."
    no = console(env, "disapprove", "the header is too big")
    assert (no["ok"], no["line"]) == (False, "Already approved; it stays approved.")
    assert reviews(env) == [("approve", "", "")] and len(queued) == 1


def test_disapprove_in_the_console_carries_his_words_and_asks_nothing(env, queued):
    send_one(env)
    out = console(env, "disapprove", "the header is too big")
    assert out["ok"] and out["result"] == "disapproved" and out["status"] == "disapproved"
    assert out["line"]                                         # what happened to his words, never empty
    assert shown(env) == [["Disapproved"]]
    assert questions(env) == []                                # his words came with the press
    assert reviews(env) == [("disapprove", "the header is too big", "console")]
    assert [c["text"] for c in the_item(env)["comments"]] == ["the header is too big"]
    assert len(queued) == 1
    assert press(env, "Approve") == "already"


def test_comment_in_the_console_keeps_his_words_and_shows_commented_on_telegram(env, queued):
    send_one(env, action=dict(EMAIL))
    out = console(env, "comment", "make it Friday")
    assert out["ok"] and out["result"] == "comment"
    assert shown(env) == [["Commented"]]
    assert reviews(env) == [("comment", "make it Friday", "console")]
    assert proofs.open_view(env.m.store)["proofs"] == []         # it waits for a new proof, not on him
    blocked = console(env, "approve")
    assert (blocked["ok"], blocked["line"]) == (False, proofreview.COMMENTED_TAP)


def test_a_console_comment_answers_the_question_a_telegram_disapprove_asked(env, queued):
    send_one(env)
    assert press(env, "Disapprove") == "disapproved"
    out = console(env, "comment", "smaller header")
    assert out["result"] == "disapproved"
    assert reviews(env) == [("disapprove", "smaller header", "console")]


def test_approve_on_a_box_proof_ticks_it_and_says_how_it_went(env, queued, monkeypatch):
    monkeypatch.setattr(proofreview, "TAP_WAIT_S", 0.05)       # the tick never ends here: it waits its turn
    send_proof(env)
    item = the_item(env)
    env.message_id = item["message_id"]
    out = console(env, "approve")
    # The inbox holds the review (queued); the tick is the Decide step's, so here it waits its turn as a tap does.
    assert out["result"] in ("ticked", "ticking", "failed") and out["status"] in ("ticking", "ticked", "failed")
    assert reviews(env) == [("approve", "", "console")]
    assert console(env, "disapprove", "wrong box")["ok"] is False


def test_his_words_are_needed_for_disapprove_and_comment_and_approve_takes_none(env):
    send_one(env)
    key = the_item(env)["id"]
    for payload, match in (({"key": key, "verdict": "disapprove"}, "needs your words"),
                           ({"key": key, "verdict": "comment", "words": "   "}, "needs your words"),
                           ({"key": key, "verdict": "approve", "words": "ok"}, "takes no words"),
                           ({"key": key, "verdict": "merge"}, "verdict"),
                           ({"key": "../../x", "verdict": "approve"}, "key")):
        with pytest.raises(proofs.Invalid, match=match):
            asyncio.run(proofs.review(env.m, payload))
    assert the_item(env)["reviews"] == [] and the_item(env)["status"] == "open"


def test_an_unknown_proof_is_no_longer_available(env):
    out = asyncio.run(proofreview.console_review(env.m, "0badc0de", "approve"))
    assert out == {"ok": False, "result": "unknown", "line": "This is no longer available.", "status": ""}


# --- what the console lists ---------------------------------------------------------------------------------------

def test_the_open_list_has_each_waiting_proof_with_its_own_button_names_and_no_id_shown(env):
    send_one(env, action=dict(EMAIL))
    rows = proofs.open_view(env.m.store)["proofs"]
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == CAPTION and row["buttons"] == ["Send", "Don't send", "Comment"]
    assert row["labels"] == {"approve": "Send", "disapprove": "Don't send", "comment": "Comment"}
    assert row["pictures"] == [{"n": 0, "kind": "photo", "caption": ""}] and row["commented"] is False
    assert all(row["key"] not in str(v) for k, v in row.items() if k != "key")


def test_a_settled_or_answered_proof_is_not_waiting(env, queued):
    first = send_one(env)
    old = the_item(env)["id"]
    send_one(env, fixes=old)
    rows = proofs.open_view(env.m.store)["proofs"]
    assert [r["key"] for r in rows] == [the_item(env)["id"]]  # the newer proof answers the older one
    console(env, "approve")
    assert proofs.open_view(env.m.store)["proofs"] == []
    assert first["message_id"]


def test_the_picture_route_serves_only_the_kept_file_of_that_proof(env):
    send_one(env)
    key = the_item(env)["id"]
    found = proofs.picture(env.m.store, key, 0)
    assert found["mime"] == "image/png" and "/generated/proof/" in found["path"]
    assert proofs.picture(env.m.store, key, 1) == {} and proofs.picture(env.m.store, "zzzzzzzz", 0) == {}
    assert proofs.picture(env.m.store, key, "x") == {}


def test_a_deliverables_pictures_are_listed_in_order_with_their_captions(env):
    shots = []
    for n in range(2):
        p = env.tmp / f"shot{n}.png"
        p.write_bytes(env.shot.read_bytes())
        shots.append({"path": str(p), "caption": f"Step {n + 1}"})

    async def send_fn(chat_id, text, mode, meta):
        env.sent.append((chat_id, text, mode, meta))
        tg = (meta or {}).get("telegram_chat_id")
        album = (meta or {}).get("proof_album")
        if album:
            return {"id": f"tg:{tg}:9{len(env.sent)}0", "ids": [f"tg:{tg}:9{len(env.sent)}{n}" for n in range(len(album))]}
        return {"id": f"tg:{tg}:8{len(env.sent)}"}
    env.m.send_fn = send_fn
    out = asyncio.run(localproof.send(env.m, {"files": shots, "name": "Checkout", "about": "checkout redesign"}))
    assert out["ok"], out
    row = proofs.open_view(env.m.store)["proofs"][0]
    assert [(p["n"], p["caption"]) for p in row["pictures"]] == [(0, "Step 1"), (1, "Step 2")]
    assert proofs.picture(env.m.store, row["key"], 1)["mime"] == "image/png"


# --- logged, and the page told ------------------------------------------------------------------------------------

def test_a_console_review_is_in_the_ledger_as_from_the_console(env, queued):
    send_one(env)
    console(env, "disapprove", "the header is too big")
    rows = approvalsledger.ledger(env.m.store)["rows"]
    proof_rows = [r for r in rows if r["what"] == "Proof"]
    assert [(r["verdict"], r["said"], r["surface"]) for r in proof_rows] == [
        ("Disapproved", "the header is too big", "Console")]


def test_every_change_to_a_proof_is_told_to_the_page(env, queued):
    proofs.listen()
    heard: asyncio.Queue = asyncio.Queue(maxsize=200)
    events._subscribers.add(heard)
    try:
        send_one(env)
        key = the_item(env)["id"]
        sent_kinds = []
        while not heard.empty():
            sent_kinds.append(heard.get_nowait())
        assert {"kind": "proof.changed", "payload": {"key": key}} in sent_kinds
        console(env, "approve")
        after = []
        while not heard.empty():
            after.append(heard.get_nowait())
        assert {"kind": "proof.changed", "payload": {"key": key}} in after
        assert all(json.dumps(e["payload"]) == json.dumps({"key": key}) for e in after if e["kind"] == "proof.changed")
    finally:
        events._subscribers.discard(heard)


def test_a_proof_in_several_chats_reviewed_from_the_console_shows_on_every_posting(chats, queued):
    send_group(chats, to=["me", TEAM_NAME])
    out = console(chats, "approve")
    assert out["ok"] and out["result"] == "approved"
    lines = {chat: text.splitlines()[-1] for chat, text, _k in edits(chats)}
    assert lines[TEAM].startswith("Merge, chosen by")
    assert reviews(chats) == [("approve", "", "console")]
    assert console(chats, "approve")["result"] == "already"


def test_a_comment_from_the_console_on_a_proof_in_several_chats_is_his(chats, queued):
    send_group(chats, to=["me", TEAM_NAME])
    out = console(chats, "comment", "rename the flag first")
    assert out["ok"] and out["result"] == "comment"
    assert reviews(chats) == [("comment", "rename the flag first", "console")]
    assert the_item(chats)["reviews"][0]["reviewer"]["owner"] is True
