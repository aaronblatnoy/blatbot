"""A reply on a proof photo is judged before it is taken as a comment (gate/proofreview.py), and what was sent is
in the context of his next message at once (gate/sentcontext.py).

2026-12-15: a session sent a proof through the local route; the owner replied to the photo with a question about
where it came from. Every reply on a proof photo was taken as a comment: his question was stored (with the block
quoting the photo, its file path on the server included), "Noted." went back, and no run answered him. The rules
pinned here: feedback on the work is a comment holding only his words; anything else (a question about the proof,
where it came from, a new request), and an undecided judgment, is his normal message, answered by a run that has
the proof's record in context; after a Comment or Disapprove tap his next reply is his answer, whatever its form;
the line after a kept comment says what happened to his words. Nothing here touches Telegram or a model: every
Bot API call is replaced, the judgment is a stub, and every person, task and proof is invented."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import localproof, manager as gm, proofreview, sentcontext
from inkbox_claude.gate.router import RouterOutput
from test_parallel_runs import Picker
from test_proof_review import CAPTION, OWNER, env, keyboard, press, say, the_item  # noqa: F401

ABOUT = "checkout page, the demo shop"
WORK = proofreview._sender_of({"caption": CAPTION})      # a session is named by its work, never its name
QUESTION = "where did this task come form?"
FEEDBACK = "make the pay button full width on the phone"
SERVER_PATH = "/srv/media/telegram/777000111/AbCdEf.jpg"


class FeedbackJudge:
    """The reply judgment: a fixed chance that a reply on a proof is feedback on its work (None: undecided)."""

    def __init__(self, p):
        self.p, self.calls = p, []

    async def judge_proof_feedback(self, *, message, caption, shows="", threaded=True):
        self.calls.append({"message": message, "caption": caption, "shows": shows,
                           **({} if threaded else {"threaded": False})})
        return self.p


@pytest.fixture
def run_env(env, monkeypatch):
    """The proof env with a real turn behind it: his normal message becomes a request (a run) whose prompt carries
    what was sent."""
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    env.m.task_picker = Picker()
    env.m.router_defines_requests = False
    env.routed = []

    async def route(**kw):
        env.routed.append({"message": kw.get("message"), "context": sentcontext.current(),
                           "reply": sentcontext.reply_view()})
        return RouterOutput(reply="Looking into it.", task_title="Where the slide proof came from")
    env.m.router.route = route
    return env


def send(env, **extra):
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "about": ABOUT, **extra}))
    assert out["ok"], out
    env.keys = env.sent[-1][3]["telegram_buttons"]
    env.message_id = out["message_id"]
    return out


def as_telegram_reply(words, message_id):
    """His message as the bridge hands it on: the block quoting the photo he replied to, then his words."""
    return (f"--- THE MESSAGE THIS REPLIES TO: Blatbot (@demo_bot, a bot), Tue 16:32 ---\n(a photo)\n{CAPTION}\n"
            f"[photo, image file: {SERVER_PATH} automatic description: (unavailable) ]\n"
            "--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\n" + words)


def reply_on_photo(env, words):
    return say(env, as_telegram_reply(words, env.message_id), reply_to_message_id=f"tg:{OWNER}:{env.message_id}")


def requests(env):
    store = env.m.store
    with store._lock:
        rows = store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()
    return [store.get_request(int(r["id"])) for r in rows]


def blatbot_request(env):
    store = env.m.store
    task = store.create_task("Checkout page", [])
    return store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="Owner",
                                mode="telegram", subject="", original_message="build the checkout page",
                                summary="Build the checkout page", scopes=["web"], prompt="build the checkout page",
                                state="done", task_id=int(task["id"]))


# --- a question on the photo is his normal message ---------------------------------------------------

def test_a_question_on_a_proof_photo_is_not_a_comment_and_starts_a_run_with_the_proofs_record(run_env):
    env = run_env
    send(env)
    env.m.answer_judge = FeedbackJudge(0.02)
    out = reply_on_photo(env, QUESTION)
    item = the_item(env)
    assert item["comments"] == [] and item["reviews"] == [] and item["status"] == "open"
    said = [t for _c, t, _m, _meta in out]
    assert not any(t.startswith(("Noted", "Kept with the proof")) for t in said)
    # The judgment saw his words alone, with the proof it is about.
    assert env.m.answer_judge.calls == [{"message": QUESTION, "caption": CAPTION, "shows": ABOUT}]
    # A normal turn answered it, and its run has the proof's whole record first.
    assert env.routed and env.routed[-1]["reply"]
    reply = env.routed[-1]["reply"]
    assert f"caption: {CAPTION}" in reply and f"shows: {ABOUT}" in reply
    assert "sent by: nobody on record" in reply and "never guess a sender" in reply
    assert "review: waiting for his Approve, Disapprove or Comment" in reply
    assert "on Approve: nothing more" in reply and f"proof id (internal" in reply and item["id"] in reply
    req = requests(env)[-1]
    assert "sent by: nobody on record" in req.prompt and f"caption: {CAPTION}" in req.prompt


def test_a_question_on_a_proof_a_session_sent_names_that_session_and_how_to_read_it(run_env):
    env = run_env
    send(env, **{"from": {"session": "deck build", "session_id": "sess-4f2a-opaque", "host": "laptop"}})
    env.m.answer_judge = FeedbackJudge(0.05)
    reply_on_photo(env, QUESTION)
    reply = env.routed[-1]["reply"]
    assert "sent by: a Claude Code session working on" in reply
    assert "deck build" not in reply and "laptop" not in reply        # the name and the machine stay out
    assert "claude_session_read (session: sess-4f2a-opaque)" in reply
    assert the_item(env)["comments"] == []


# --- feedback on the photo is a comment, his words only ----------------------------------------------

def test_feedback_on_a_proof_photo_is_kept_as_his_words_only(env):
    send(env, **{"from": {"session": "deck build"}})
    env.m.answer_judge = FeedbackJudge(0.97)
    out = reply_on_photo(env, FEEDBACK)
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == [FEEDBACK]
    assert [r["words"] for r in item["reviews"]] == [FEEDBACK] and item["reviews"][0]["verdict"] == "comment"
    stored = json.dumps(item)
    assert SERVER_PATH not in stored and "THE MESSAGE THIS REPLIES TO" not in stored
    outbox = json.loads(env.m.store.get_outbox(item["outbox_id"])["meta_json"])
    assert outbox["proof_review"]["comments"] == [FEEDBACK]
    assert [t for _c, t, _m, _meta in out] == [f"Kept with the proof for {WORK}; not delivered to it yet."]


# --- after a Comment tap, his next reply is the comment ----------------------------------------------

def test_after_a_comment_tap_his_next_reply_is_the_comment_even_as_a_question(env):
    send(env)
    env.m.answer_judge = FeedbackJudge(0.01)
    assert press(env, "Comment") == "comment"
    words = "why is the dash still there?"
    reply_on_photo(env, words)
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == [words] and item["reviews"][0]["words"] == words
    assert env.m.answer_judge.calls == []            # the question he answered, never judged again


def test_after_a_disapprove_tap_a_reply_on_the_question_is_the_answer(env):
    send(env)
    env.m.answer_judge = FeedbackJudge(0.01)
    assert press(env, "Disapprove") == "disapproved"
    q = the_item(env)["question_message_id"]
    say(env, as_telegram_reply("is this the old logo?", q), reply_to_message_id=f"tg:{OWNER}:{q}")
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["is this the old logo?"]
    assert item["reviews"][0]["verdict"] == "disapprove" and env.m.answer_judge.calls == []


# --- an undecided judgment is his normal message -----------------------------------------------------

@pytest.mark.parametrize("judge", [FeedbackJudge(None), FeedbackJudge(0.5), SimpleNamespace()],
                         ids=["no score", "unclear", "no judgment"])
def test_an_undecided_judgment_goes_to_the_normal_run(run_env, judge):
    env = run_env
    send(env)
    env.m.answer_judge = judge
    before = len(requests(env))
    reply_on_photo(env, "the second one")
    assert the_item(env)["comments"] == [] and the_item(env)["reviews"] == []
    assert env.routed and "proof id (internal" in env.routed[-1]["reply"]
    assert len(requests(env)) == before + 1


def test_the_run_can_keep_his_message_as_the_comment_itself(env):
    send(env, **{"from": {"session": "deck build"}})
    token = the_item(env)["id"]
    req = env.m.store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="Owner",
                                     mode="telegram", subject="", original_message=as_telegram_reply(FEEDBACK, 1),
                                     summary="Feedback on the checkout proof", scopes=["web"], prompt="x",
                                     state="approved", task_id=int(env.m.store.create_task("Checkout", [])["id"]))
    env.m._asked_by_owner = lambda r: True
    line = asyncio.run(proofreview.run_comment({"proof": token}, env.m, req))
    assert line == f"Kept with the proof for {WORK}; not delivered to it yet."
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == [FEEDBACK] and item["reviews"][0]["words"] == FEEDBACK
    # Kept once; never someone else's run, never an unknown proof.
    assert asyncio.run(proofreview.run_comment({"proof": token}, env.m, req)).startswith("Already kept")
    assert asyncio.run(proofreview.run_comment({"proof": "00000000"}, env.m, req)).startswith("ERROR")
    env.m._asked_by_owner = lambda r: False
    assert asyncio.run(proofreview.run_comment({"proof": token}, env.m, req)).startswith("ERROR")
    from inkbox_claude.gate import executor  # noqa: F401  -- the tool is offered by the executor
    from inkbox_claude.gate.jevagent import VIRTUAL_TOOLS
    assert proofreview.COMMENT_TOOL in VIRTUAL_TOOLS


# --- what was sent is in context at once -------------------------------------------------------------

def test_a_just_sent_local_route_proof_is_in_the_next_runs_context_with_its_sender_and_what_it_fixes(run_env):
    env = run_env
    send(env, **{"from": {"session": "deck build"}})
    env.m.answer_judge = FeedbackJudge(0.97)
    reply_on_photo(env, "the heading is cut off")
    old = the_item(env)["id"]
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": "Checkout page, heading fixed",
                                              "about": ABOUT, "from": {"session": "deck build"}, "fixes": old}))
    assert out["ok"] and out["fixes"] is True
    env.m.answer_judge = FeedbackJudge(0.05)              # a question, not feedback: his normal message
    say(env, "anything else from the deck build?")
    context = env.routed[-1]["context"]
    entry = context[context.index("Checkout page, heading fixed"):]
    assert f"shows: {ABOUT}" in entry
    assert "sent by: a Claude Code session working on" in entry and "deck build" not in entry
    assert f"answers: the earlier proof “{CAPTION}”, his review of it: comment “the heading is cut off”" in entry
    req = requests(env)[-1]
    assert "answers: the earlier proof" in req.prompt and "Checkout page, heading fixed" in req.prompt


def test_a_proof_from_a_blatbot_request_names_that_request_and_its_task(env):
    req = blatbot_request(env)
    send(env, **{"from": {"request_id": req.id}})
    lines = proofreview.context_lines(env.m.store, the_item(env)["id"])
    assert lines[0] == "sent by: a Blatbot run: the request “Build the checkout page” (done), on the task “Checkout page”"


# --- the acknowledgment says what happened -----------------------------------------------------------

def test_the_acknowledgment_says_what_happened_to_his_words(env):
    env.m.answer_judge = FeedbackJudge(0.97)
    send(env)
    out = reply_on_photo(env, FEEDBACK)
    assert [t for _c, t, _m, _meta in out] == [
        "Kept with the proof; no sender is on record, so it is not delivered anywhere yet."]
    req = blatbot_request(env)
    send(env, **{"from": {"request_id": req.id}})
    env.m.execute = AsyncMock()
    out = reply_on_photo(env, FEEDBACK)
    assert [t for _c, t, _m, _meta in out] == ["Kept with the proof and passed to its task."]
    # A proof a Claude Code session sent (its id and machine named) goes back to that session by itself.
    send(env, **{"from": {"session": "deck build", "session_id": "a1b2c3d4e5", "host": "laptop"}})
    out = reply_on_photo(env, FEEDBACK)
    assert [t for _c, t, _m, _meta in out] == [f"Kept with the proof and on its way to {WORK}; not delivered yet."]
    assert not any(t == "Noted." for _c, t, _m, _meta in env.sent)


# --- his next message right after a proof, with no reply-to --------------------------------------------

ANIMATION = "there should be an animation."


def old_animation_task(env):
    """An older task whose words share one with his new message (days ago, another piece of work)."""
    store = env.m.store
    task = store.create_task("This animation is not quite there yet", [])
    store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="Owner", mode="telegram",
                         subject="", original_message="This animation is not quite there yet. please fix it",
                         summary="This animation is not quite there yet", scopes=["web"], prompt="x", state="done",
                         task_id=int(task["id"]))
    return task


def test_feedback_typed_right_after_a_proof_is_a_comment_on_that_proof(run_env):
    env = run_env
    old_animation_task(env)
    before = len(requests(env))
    send(env, on_approve="merge the pull request and deploy",
         **{"from": {"session": "buyers build", "session_id": "a1b2c3d4e5", "host": "laptop"}})
    assert press(env, "Approve") == "approved"
    env.m.answer_judge = FeedbackJudge(0.9)
    out = say(env, ANIMATION)
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == [ANIMATION]
    assert item["reviews"][-1]["verdict"] == "comment" and item["reviews"][-1]["words"] == ANIMATION
    assert env.m.answer_judge.calls == [{"message": ANIMATION, "caption": CAPTION, "shows": ABOUT, "threaded": False}]
    assert [t for _c, t, _m, _meta in out] == [f"Kept with the proof and on its way to {WORK}; not delivered yet."]
    # Not linked to the older task that shares a word: no turn, no new request.
    assert env.routed == [] and len(requests(env)) == before


def test_the_same_words_with_nothing_sent_lately_are_a_normal_message(run_env):
    env = run_env
    env.m.answer_judge = FeedbackJudge(0.9)
    say(env, ANIMATION)
    assert env.m.answer_judge.calls == [] and env.routed and env.routed[-1]["message"] == ANIMATION
    # A proof sent long ago is not "just sent" either.
    send(env)
    row = the_item(env)["outbox_id"]
    env.m.store._db.execute("UPDATE outbox SET sent_at=? WHERE id=?", (time.time() - proofreview.JUST_SENT_S - 60, row))
    env.m.store._db.commit()
    say(env, ANIMATION)
    assert the_item(env)["comments"] == [] and env.m.answer_judge.calls == []


def test_an_older_task_with_a_matching_word_does_not_win_over_the_proof_just_sent(run_env):
    env = run_env
    old_animation_task(env)
    send(env, **{"from": {"session": "buyers build"}})
    env.m.answer_judge = FeedbackJudge(0.5)               # unclear: his normal message, the proof read first
    say(env, ANIMATION)
    assert the_item(env)["comments"] == []
    context = env.routed[-1]["context"]
    assert sentcontext.LAST_FIRST in context and "THE LAST THING YOU SENT THEM" in context
    first = context.index("[THE LAST THING YOU SENT THEM")
    assert context.index(f"caption: {CAPTION}") > first and "sent by: a Claude Code session working on" in context and "buyers build" not in context
    assert "proof id (internal" in context and "ask_owner" in context
    req = requests(env)[-1]
    assert "THE LAST THING YOU SENT THEM" in req.prompt
