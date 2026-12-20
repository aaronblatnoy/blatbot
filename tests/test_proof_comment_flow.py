"""After Comment or Disapprove his next message is the comment; one question per intent; a stuck tap says why;
no session name in anything he reads; a proof's words are never cut. Invented text, throwaway databases."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest
from unittest.mock import AsyncMock

from inkbox_claude import telegram
from inkbox_claude.gate import localproof, proofreview, sentcontext
from test_proof_review import (BOX, OWNER, env, press, say, send_plain, send_proof, the_item,  # noqa: F401
                               _quick)

SENTENCE = "the second chart needs a legend"
SESSION = {"session": "zeta-build-ledger", "session_id": "abcd1234ef56", "host": "hostzulu"}


class Judge:
    def __init__(self, p=0.03):
        self.p, self.calls = p, 0

    async def judge_answers(self, *, message, questions):
        self.calls += 1
        return {"Q1": self.p}


def comment_tapped(env):
    send_plain(env)
    assert press(env, "Comment") == "comment"
    env.m.answer_judge = Judge()


def age_the_question(env, seconds):
    item = the_item(env)
    token = item["id"]
    item["asking"]["at"] -= seconds
    proofreview._save(env.m.store, token, item)


def test_his_next_message_after_a_comment_tap_is_the_comment_with_no_judgment(env):
    comment_tapped(env)
    out = say(env, SENTENCE)
    assert env.m.answer_judge.calls == 0
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == [SENTENCE]
    assert len(out) == 1 and out[0][1].startswith("Saved")


def test_the_tap_that_opened_the_question_is_stored_with_the_comment(env):
    comment_tapped(env)
    token, tapped_at = the_item(env)["id"], the_item(env)["asking"]["at"]
    say(env, SENTENCE)
    item = the_item(env)
    tap = item["comments"][0]["tap"]
    assert tap["proof"] == token and tap["button"] == "comment" and tap["at"] == tapped_at
    assert item["reviews"][0]["tap"] == tap
    assert item["reviews"][0]["payload"]["review"]["tap"] == tap


def test_a_disapprove_tap_takes_his_next_message_the_same_way(env):
    send_plain(env)
    assert press(env, "Disapprove") == "disapproved"
    env.m.answer_judge = Judge()
    say(env, SENTENCE)
    assert env.m.answer_judge.calls == 0
    assert the_item(env)["comments"][0]["tap"]["button"] == "disapprove"


def test_after_ten_minutes_the_judgment_decides_as_before(env):
    comment_tapped(env)
    age_the_question(env, proofreview.TAKES_NEXT_S + 5)
    say(env, SENTENCE)
    assert env.m.answer_judge.calls == 1 and the_item(env)["comments"] == []


def test_a_reply_to_a_different_message_is_not_the_comment(env):
    comment_tapped(env)
    say(env, SENTENCE, reply_to_message_id=f"tg:{OWNER}:12")
    assert the_item(env)["comments"] == []


def test_another_button_on_that_proof_ends_the_rule(env):
    comment_tapped(env)
    assert press(env, "Approve") == "approved"
    say(env, SENTENCE)
    assert env.m.answer_judge.calls == 1 and the_item(env)["comments"] == []


def questions(env):
    return [s for s in env.sent if s[1] == "What is your comment on this?"]


def test_a_second_tap_on_comment_while_it_is_asking_sends_no_second_question(env):
    send_plain(env)
    assert press(env, "Comment") == "comment"
    assert press(env, "Comment") == "asking"
    assert len(questions(env)) == 1
    assert telegram.answer_tap.call_count == 2          # both taps are answered


def test_a_tap_that_cannot_be_answered_logs_telegrams_reason_and_still_does_the_work(env, caplog):
    send_plain(env)
    telegram.answer_tap.side_effect = RuntimeError("telegram answerCallbackQuery failed (400): query is too old")
    with caplog.at_level(logging.WARNING):
        assert press(env, "Comment") == "comment"
    assert "query is too old" in caplog.text and "RuntimeError" in caplog.text
    assert len(questions(env)) == 1


def test_the_tap_is_answered_before_the_work_is_done(env):
    send_plain(env)
    order = []
    telegram.answer_tap.side_effect = lambda *a, **k: order.append("answered")
    telegram.edit_buttons.side_effect = lambda *a, **k: order.append("work")
    assert press(env, "Approve") == "approved"
    assert order[0] == "answered" and "work" in order


# --- no internal names ---------------------------------------------------------------------------------

def quotable(env):
    """Everything he reads or the model is handed about the proof: the kept line and the context lines."""
    item = the_item(env)
    token = item["id"]
    store = env.m.store
    lines = proofreview.context_lines(store, token, full=True) + proofreview.context_lines(store, token, full=False)
    row = store.get_outbox(item["outbox_id"])
    meta = json.loads(row["meta_json"])
    lines += sentcontext.review_lines(meta, time.time())
    return lines


def test_nothing_he_reads_names_the_session_its_id_or_its_machine(env):
    send_plain(env, **{"from": SESSION})
    out = say(env, "the tab order is wrong", reply_to_message_id=f"tg:{OWNER}:{env.message_id}")
    asyncio.run(proofreview.keep_comment(env.m, the_item(env)["id"], "second thought, the colours too"))
    text = " ".join([s[1] for s in out] + quotable(env))
    # The one place the id appears is the context line's tool handle (never in what he is told).
    told = " ".join(s[1] for s in out)
    for secret in (SESSION["session"], SESSION["session_id"], SESSION["session_id"][:8], SESSION["host"]):
        assert secret not in told
    for secret in (SESSION["session"], SESSION["session_id"][:8] + "x", SESSION["host"]):
        assert secret not in text
    assert text.count(SESSION["session_id"]) == 1
    assert "Checkout page" in text                     # it says what the work is instead


def test_the_kept_line_names_the_work_not_the_session(env):
    send_plain(env, **{"from": SESSION})
    token = the_item(env)["id"]
    assert proofreview.kept_line(env.m.store, token) == ""       # on its way: its one line follows on its own
    from inkbox_claude.gate import reviewsend
    rec = proofreview.record_of(env.m.store, token) or {}
    assert reviewsend.waiting_line() not in proofreview._sender_of(rec)
    assert proofreview._sender_of(rec).startswith("the session that sent “Checkout page")
    assert SESSION["session"] not in proofreview._sender_of(rec)


# --- words are whole -----------------------------------------------------------------------------------

LONG = ("Checkout page with the new settlement dates and the expected closing figures shown for every region, "
        "including the revised totals after the late adjustments were applied to each of the ledgers and checked twice")


def test_a_long_caption_or_name_is_never_cut_in_the_middle_of_a_word(env):
    assert len(LONG) > 205
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": LONG, "about": LONG,
                                              "tick": {"deliverable": "SHOP 2. Checkout", "box": BOX}}))
    assert out["ok"]
    assert the_item(env)["caption"] == LONG
    two = [{"path": str(env.shot), "caption": "first"}, {"path": str(env.shot), "caption": "second"}]
    asyncio.run(localproof.send(env.m, {"files": two, "name": LONG, "about": "two shots"}))
    assert the_item(env) is not None
    named = [i for i in proofreview.items(env.m.store) if i.get("kind") == "deliverable"]
    assert named and named[0]["caption"] == LONG


def test_the_inbox_row_for_a_session_proof_carries_the_whole_caption_and_no_session_name(env):
    from inkbox_claude.gate import goals
    asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": LONG, "about": "x",
                                          "from": {**SESSION, "session_id": "0f0e0d0c-1111-4222-8333-944455556666"}}))
    rows = goals._rows(env.m.store, "SELECT body FROM inbox_events WHERE source='session' ORDER BY id")
    assert rows and rows[0]["body"] == f"A proof from a session: {LONG}"
