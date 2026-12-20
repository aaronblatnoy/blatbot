"""A proof's two buttons are named by the write its Approve does (gate/proofreview.py labels, gate/localproof.py).

2026-12-19, the owner, looking at a proof of an email draft with Approve / Disapprove / Comment under it: "i'd prefer
for approve/disapprove to be changed to the specific writes." The first button is the write's own label from the one
table of writes (gate/writekinds.py), the second is that write refused; Comment stays. Only the words change: the
callback data, the verdict recorded and what a tap does are as before. Every address, person, repository and chat
is invented; nothing touches Telegram.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from inkbox_claude.gate import localproof, proofreview, writekinds
from test_proof_review import CAPTION, OWNER, answered, env, press, shown, the_item  # noqa: F401
from test_proof_review_inbox import queued, send  # noqa: F401
from test_proof_several_chats import TEAM, TEAM_NAME, chats, edits, item_of, tap  # noqa: F401

EMAIL = {"kind": "email", "mailbox": "desk@example.test", "to": ["pat@example.test"], "subject": "Thursday",
         "body": "Hi Pat,\n\nThursday at ten works.\n\nBest,\nSam", "does": "send"}
CODE = {"kind": "code", "repo": "example/shop", "pr": "41", "ships": ["merge", "deploy"]}
_WORDS = re.compile(r"\b(?:approve|approved|disapprove|disapproved)\b", re.I)


def labels_of(keys):
    return [[b["text"] for b in row] for row in keys]


def to_him(env):
    """Every text sent to his own chat, and every button label on it."""
    out = []
    for target, text, _mode, meta in env.sent:
        if target != f"tg:{OWNER}":
            continue
        out.append(str(text or ""))
        for row in meta.get("telegram_buttons") or []:
            out += [b["text"] for b in row]
    return out


# --- the buttons and the caption line ----------------------------------------------------------------------------

def test_an_email_proof_shows_send_and_its_caption_names_send(env):
    out = send(env, action=dict(EMAIL))
    assert labels_of(env.keys) == [["Send", "Don't send", "Comment"]]
    assert out["buttons"] == ["Send", "Don't send", "Comment"]
    caption = env.sent[0][1]
    assert caption.endswith("\n\nOn Send: send the email to pat@example.test")
    assert "On Approve" not in caption
    # The callback data is exactly as before: a, d, c on the proof's own id.
    token = the_item(env)["id"]
    assert [b["callback_data"] for b in env.keys[0]] == [f"tick:{token}:a", f"tick:{token}:d", f"tick:{token}:c"]
    # The label comes from the one table of writes.
    assert env.keys[0][0]["text"] == writekinds.label("send")


def test_an_email_saved_as_a_draft_is_named_draft(env):
    send(env, action=dict(EMAIL, does="draft"))
    assert labels_of(env.keys) == [["Draft", "Don't draft", "Comment"]]
    assert env.sent[0][1].endswith("On Draft: save the email to pat@example.test as a draft")


def test_a_code_proof_shows_merge(env):
    send(env, action=dict(CODE))
    assert labels_of(env.keys) == [["Merge", "Don't merge", "Comment"]]
    assert env.sent[-1][1].endswith("On Merge: merge PR #41 and deploy (example/shop)")


def test_a_code_proof_with_words_and_fields_keeps_his_words_and_names_merge(env):
    send(env, action={"kind": "code", "repo": "example/shop", "pr": "41"}, on_approve="merge PR #41 now")
    assert labels_of(env.keys) == [["Merge", "Don't merge", "Comment"]]
    assert env.sent[-1][1].endswith("On Merge: merge PR #41 now")


def test_a_box_to_tick_is_named_tick(env):
    send(env, tick={"deliverable": "SHOP 2. Checkout", "box": "Payment form"})
    assert labels_of(env.keys) == [["Tick", "Don't tick", "Comment"]]


def test_a_stated_write_name_is_shown(env):
    out = send(env, on_approve="publish the note to the club page", write_name="publish  note")
    assert labels_of(env.keys) == [["Publish note", "Don't publish note", "Comment"]]
    assert out["buttons"] == ["Publish note", "Don't publish note", "Comment"]
    assert env.sent[-1][1].endswith("\n\nOn Publish note: publish the note to the club page")
    assert the_item(env)["write_name"] == "Publish note"


def test_structured_fields_win_over_a_stated_name(env):
    send(env, action=dict(EMAIL), write_name="Publish")
    assert labels_of(env.keys) == [["Send", "Don't send", "Comment"]]


@pytest.mark.parametrize("bad,why", [
    ("send it!", "letters only"), ("Send the reply now please", "letters only"), ("the reply", "verb first"),
    ("Approve", "verb first"), ("Yes", "verb first"), ("Dont send", "verb first"), ("Send 2", "letters only"),
    (12, "as text"),
])
def test_a_bad_stated_name_is_refused_with_a_plain_reason(env, bad, why):
    with pytest.raises(localproof.Refused, match=why):
        asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "on_approve": "send it",
                                            "write_name": bad}))
    assert env.sent == [] and proofreview.items(env.m.store) == []


def test_a_stated_name_needs_an_action_and_never_goes_with_live(env):
    with pytest.raises(localproof.Refused, match="give on_approve too"):
        asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "write_name": "Send"}))
    with pytest.raises(localproof.Refused, match="live"):
        asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "live": True,
                                            "write_name": "Send"}))
    assert env.sent == []


def test_an_action_in_words_with_no_name_keeps_approve_and_disapprove(env):
    send(env, on_approve="post the menu on the club page")
    assert labels_of(env.keys) == [["Approve", "Disapprove", "Comment"]]
    assert env.sent[-1][1].endswith("\n\nOn Approve: post the menu on the club page")


def test_a_live_proof_keeps_approve_and_disapprove(env):
    send(env, live=True, action={"kind": "code", "repo": "example/shop", "pr": "41"})
    assert labels_of(env.keys) == [["Approve", "Disapprove", "Comment"]]


def test_a_dry_run_says_the_buttons_it_would_show(env):
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "action": dict(EMAIL),
                                              "dry_run": True}))
    assert out["would_send"]["buttons"] == ["Send", "Don't send", "Comment"]
    assert "On Send:" in out["would_send"]["text"] and env.sent == []


def test_several_pictures_carry_the_named_row_once(env):
    second = env.tmp / "second.png"
    second.write_bytes(env.shot.read_bytes())
    out = asyncio.run(localproof.send(env.m, {"files": [{"path": str(env.shot), "caption": "one"},
                                                        {"path": str(second), "caption": "two"}],
                                              "name": "Reply to Pat", "action": dict(EMAIL)}))
    assert out["ok"] and out["buttons"] == ["Send", "Don't send", "Comment"]
    row = next(m for _t, _x, _mo, m in env.sent if m.get("proof_part") == "buttons")
    assert labels_of(row["telegram_buttons"]) == [["Send", "Don't send", "Comment"]]
    text = next(x for _t, x, _mo, m in env.sent if m.get("proof_part") == "buttons")
    assert text == "Reply to Pat\n\nOn Send: send the email to pat@example.test"


# --- the taps --------------------------------------------------------------------------------------------------

def test_send_records_approve_and_does_what_approve_did(env, queued):
    send(env, action=dict(EMAIL))
    assert press(env, "Send") == "approved"
    item = the_item(env)
    assert item["status"] == "approved" and [r["verdict"] for r in item["reviews"]] == ["approve"]
    assert answered(env) == "Chosen: Send."
    assert shown(env) == [["Chosen: Send"]]
    assert proofreview.status_line(item) == "Chosen: Send."
    # The event keeps the verdict words the sessions' own rules are written in, with the buttons beside them.
    assert len(queued) == 1
    proof = queued[0]["meta"]["proof"]
    assert proof["verdict"] == "approve" and proof["buttons"] == ["Send", "Don't send", "Comment"]
    assert proof["on_approve"] == {"kind": "run", "action": "send the email to pat@example.test"}
    assert queued[0]["body"] == f"Approved: {CAPTION}. On Send: send the email to pat@example.test."
    # A second tap says where it stands, in the button's words.
    assert press(env, "Send", keys=[[proofreview._b("Send", item["id"], "a")]]) == "already"
    assert answered(env) == "Already chosen: Send. Nothing changed."


def test_dont_send_records_disapprove_and_asks_what_to_change(env):
    send(env, action=dict(EMAIL))
    assert press(env, "Don't send") == "disapproved"
    item = the_item(env)
    assert item["status"] == "disapproved"
    assert answered(env) == "Chosen: Don't send."
    assert shown(env) == [["Chosen: Don't send"]]
    assert env.sent[-1][1] == "What should change in this?"


def test_a_renamed_proof_and_a_plain_one_record_the_same_verdicts(env):
    send(env, action=dict(EMAIL))
    named = the_item(env)["id"]
    assert press(env, "Send") == "approved"
    env.sent.clear()
    send(env)
    plain = next(i for i in proofreview.items(env.m.store) if i["id"] != named)
    assert labels_of(env.keys) == [["Approve", "Disapprove", "Comment"]]
    assert press(env, "Approve") == "approved"
    both = {i["id"]: i for i in proofreview.items(env.m.store)}
    assert [r["verdict"] for r in both[named]["reviews"]] == [r["verdict"] for r in both[plain["id"]]["reviews"]]
    assert answered(env) == "Approved."


def test_the_record_he_may_read_names_the_buttons(env):
    send(env, action=dict(EMAIL))
    item = the_item(env)
    assert proofreview.summary(env.m.store)[0]["outcome"] == "Waiting for Send or Don't send."
    lines = proofreview.context_lines(env.m.store, item["id"])
    assert "review: waiting for his Send, Don't send or Comment" in lines
    assert "on Send: send the email to pat@example.test" in lines
    press(env, "Send")
    assert proofreview.summary(env.m.store)[0]["outcome"] == "Chosen: Send"


def test_nothing_sent_to_him_for_a_renamed_proof_says_approve_or_disapprove(env):
    send(env, action=dict(EMAIL))
    press(env, "Comment")
    press(env, "Don't send")
    sent = to_him(env)
    assert sent and not [t for t in sent if _WORDS.search(t)]
    taps = [c.args[1] for c in __import__("inkbox_claude.telegram", fromlist=["x"]).answer_tap.call_args_list]
    assert not [t for t in taps if _WORDS.search(t)]
    edited = [b["text"] for c in __import__("inkbox_claude.telegram", fromlist=["x"]).edit_buttons.call_args_list
              for row in c.args[2] for b in row]
    assert edited and not [t for t in edited if _WORDS.search(t)]


def test_the_stuck_notice_names_the_button(env, queued):
    from inkbox_claude.gate import goals
    from test_proof_review_inbox import reach
    from unittest.mock import AsyncMock
    session = {"session_id": "0f0e0d0c-1111-4222-8333-944455556666", "session": "laptop build", "host": "laptop"}
    send(env, **{"from": session, "action": dict(EMAIL)})
    assert press(env, "Send") == "approved"
    env.m.execute = AsyncMock()
    reach(env, queued[-1])
    for _ in range(2):                  # once a reminder to the session, the next time the line to him
        goals._write(env.m.store, "UPDATE followups SET due_at=? WHERE status='pending'", (0,))
        [row] = [r for r in env.m.store.due_followups() if r.get("kind") == "proof"]
        env.m.store.mark_followup_fired(row["id"])
        env.m.release_followup(row)
        before = len(env.sent)
        reach(env, queued[-1])
    assert [m[1] for m in env.sent[before:]] == ["Chosen: Send. Not sent yet: the session has not reported it done."]


def test_the_on_line_of_a_renamed_proof_is_kept_whole_by_the_id_guard():
    from inkbox_claude.gate import ownertext
    for label in ("Send", "Merge", "Draft", "Tick", "Open PR"):
        line = f"On {label}: merge PR #41 and deploy (example/shop)"
        assert ownertext.strip_ids(f"Checkout page\n\n{line}").endswith(line)


# --- a group posting ---------------------------------------------------------------------------------------------

def test_a_group_posting_carries_the_same_labels_and_lines(chats):
    out = asyncio.run(localproof.send(chats.m, {"path": str(chats.shot), "caption": CAPTION, "about": "checkout",
                                                "to": ["me", TEAM_NAME], "action": dict(CODE),
                                                "owner_said": "post the checkout review in Harbor Crew too"}))
    assert out["ok"], out
    rows = [m["telegram_buttons"] for t, _x, _mo, m in chats.sent if "telegram_buttons" in m]
    assert [labels_of(r) for r in rows] == [[["Merge", "Don't merge", "Comment"]]] * 2
    assert tap(chats, "Approve", chat=OWNER, user=OWNER, chat_type="private") == "approved"
    assert answered(chats) == "Chosen: Merge."
    assert [r["verdict"] for r in item_of(chats)["reviews"]] == ["approve"]
    group = [text for chat, text, _b in edits(chats) if chat == TEAM]
    assert group and group[-1].endswith("Merge, chosen by " + __import__("inkbox_claude.instance",
                                                                          fromlist=["x"]).OWNER_FIRST
                                        + " in a private chat")
    assert not [t for _c, t, _b in edits(chats) if _WORDS.search(t)]
