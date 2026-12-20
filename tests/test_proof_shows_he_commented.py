"""Once his comment on an open proof is saved, its buttons become one button, "Commented" (gate/proofreview.py).

2026-12-20, the owner, looking at a proof he had commented on that still showed its three buttons: "something here
should indicate that i had actually already clicked the comment button", then "like the other buttons shld prob
disappear." The Commented button still asks for another comment; the proof can no longer be settled by a button, and
a stale tap on an old copy says so and changes nothing. Every address, person, repository and chat is invented.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from inkbox_claude import telegram
from inkbox_claude.gate import proofreview
from test_proof_review import CAPTION, OWNER, answered, env, press, say, shown, the_item  # noqa: F401
from test_proof_review_inbox import queued, send  # noqa: F401
from test_proof_several_chats import REVIEWER, TEAM, TEAM_NAME, chats, edits, item_of, tap  # noqa: F401

EMAIL = {"kind": "email", "to": ["pat@example.test"], "subject": "Thursday", "body": "Thursday at ten works.",
         "does": "send"}
CODE = {"kind": "code", "repo": "example/shop", "pr": "41", "ships": ["merge"]}


def labels_of(keys):
    return [[b["text"] for b in row] for row in keys]


def comment(env, words):
    keys = keyboard_now(env)
    label = next(b["text"] for row in keys for b in row if b["callback_data"].endswith(":c"))
    assert press(env, label, keys=keys) == "comment"
    say(env, words)


def keyboard_now(env):
    item = the_item(env)
    return proofreview.buttons(item["id"], item)


def test_an_email_proof_becomes_one_commented_button(env, queued):
    send(env, action=dict(EMAIL))
    assert labels_of(env.keys) == [["Send", "Don't send", "Comment"]]
    comment(env, "make it Friday instead")
    item = the_item(env)
    assert item["status"] == "open" and item["commented_at"]
    assert shown(env) == [["Commented"]]
    assert keyboard_now(env)[0][0]["callback_data"] == f"tick:{item['id']}:c"
    # The comment is kept and sent on exactly as before.
    assert [c["text"] for c in item["comments"]] == ["make it Friday instead"]
    assert [r["verdict"] for r in item["reviews"]] == ["comment"]
    assert proofreview.status_line(item) == "Commented. A new proof answers it."


def test_a_code_proof_becomes_one_commented_button(env, queued):
    send(env, action=dict(CODE))
    assert labels_of(env.keys) == [["Merge", "Don't merge", "Comment"]]
    comment(env, "rename the flag first")
    assert shown(env) == [["Commented"]]


def test_a_late_tap_on_an_old_copy_is_refused_plainly_and_changes_nothing(env, queued):
    send(env, action=dict(EMAIL))
    old = env.keys
    comment(env, "make it Friday instead")
    before = the_item(env)
    for label in ("Send", "Don't send"):
        assert press(env, label, keys=old) == "commented"
        assert answered(env) == proofreview.COMMENTED_TAP
    after = the_item(env)
    assert after["status"] == "open" and after["reviews"] == before["reviews"]
    assert len(queued) == 1 and shown(env) == [["Commented"]]


def test_a_second_comment_through_the_button_keeps_one_button(env, queued):
    send(env, on_approve="post the menu on the club page")
    comment(env, "the price is wrong")
    comment(env, "and the date")
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["the price is wrong", "and the date"]
    assert shown(env) == [["Commented"]] and labels_of(keyboard_now(env)) == [["Commented"]]


def test_a_comment_on_a_settled_proof_leaves_its_settled_button(env, queued):
    send(env, action=dict(EMAIL))
    assert press(env, "Send") == "approved"
    assert asyncio.run(proofreview.keep_comment(env.m, the_item(env)["id"], "thanks"))
    assert labels_of(keyboard_now(env)) == [["Chosen: Send"]]


def test_a_failed_edit_changes_nothing_else(env, queued, monkeypatch):
    send(env, action=dict(EMAIL))
    monkeypatch.setattr(telegram, "edit_buttons", AsyncMock(side_effect=RuntimeError("telegram is down")))
    comment(env, "make it Friday instead")
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["make it Friday instead"]
    assert [r["verdict"] for r in item["reviews"]] == ["comment"] and len(queued) == 1
    assert item["commented_at"] and item["status"] == "open"


def test_nothing_shown_carries_an_id(env, queued):
    send(env, action=dict(EMAIL))
    comment(env, "make it Friday instead")
    token = the_item(env)["id"]
    assert all(token not in t for _c, t, _m, _meta in env.sent)
    assert token not in proofreview.COMMENTED_TAP and token not in proofreview.status_line(the_item(env))


def test_a_group_posting_shows_one_commented_button_on_every_posting_and_who(chats, queued):
    out = asyncio.run(__import__("inkbox_claude.gate.localproof", fromlist=["x"]).send(chats.m, {
        "path": str(chats.shot), "caption": CAPTION, "about": "checkout", "to": ["me", TEAM_NAME],
        "action": dict(CODE), "owner_said": "post the checkout review in Harbor Crew too"}))
    assert out["ok"], out
    assert tap(chats, "Comment", chat=TEAM, user=REVIEWER) == "comment"
    assert asyncio.run(proofreview.posting_comment(chats.m, TEAM, REVIEWER, "the total is cut off on phones"))
    cards = edits(chats)
    by_chat = {}
    for chat, text, keys in cards:
        by_chat[chat] = (text.splitlines()[-1], labels_of(keys))
    assert by_chat[OWNER] == (f"Comment from Robin Vale in {TEAM_NAME}", [["Commented"]])
    assert by_chat[TEAM] == ("Comment from Robin Vale", [["Commented"]])
    # A late Merge tap in either chat is refused plainly and changes nothing.
    assert tap(chats, "Approve", chat=TEAM, user=OWNER) == "commented"
    assert item_of(chats)["status"] == "open"
