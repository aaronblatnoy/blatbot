"""What the owner says he will do in the mail he sends is a to-do until he does it (gate/promises.py). A throwaway store,
made-up people and example.com addresses only; no mailbox is read, no model is asked and nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import json
import time
from email.utils import formatdate

import pytest

from inkbox_claude import mailledger
from inkbox_claude.gate import feeds, feedspecs, graphmem, mailthread, outside, prepare, promises, todos
from inkbox_claude.gate.manager import GateSessionManager
from test_outside import DANA, ITEM, LEE, ME, SERVER, card, source, world  # noqa: F401 - world is a fixture

T0 = time.time() - 6 * 3600
NONE = {"new": [], "repeats": [], "delivered": []}


def at(minutes):
    return formatdate(T0 + 60 * minutes)


def new(title="Send Dana the price list", words="I'll price it and send you the cost", to="dana@example.com", **kw):
    return {"title": title, "to": to, "words": words, "due": "", "due_words": "", **kw}


class Judge:
    """The fast model: `answers` by the words of the message it reads, nothing for any other; `covers` for the rest."""

    def __init__(self, covers="all", left="", **answers):
        self.covers, self.left, self.answers, self.asked, self.settling, self.down = covers, left, answers, [], [], False

    def on(self, words, **answer):
        self.answers[words] = {**NONE, **answer}
        return self

    async def __call__(self, system, prompt):
        ask = json.loads(prompt)
        if system != promises.SYSTEM:
            self.settling.append(ask)
            return json.dumps({"covers": self.covers, "left": self.left})
        self.asked.append(ask)
        if self.down:
            raise RuntimeError("no model")
        said = ask.get("he wrote") or ask["what he did (it can only deliver a promise)"]["says"]
        return json.dumps(next((a for w, a in self.answers.items() if w in said), NONE))


@pytest.fixture
def m(world):  # noqa: F811
    """The world of test_outside with a conversation from Dana, its sent mail already looked at once."""
    world.box.mail.clear()
    world.box.add("m-dana", DANA, at(0), "Could you price the sample set for us, and tell us how long it takes?")
    world.feeds = feeds.Feeds(world)
    world.tick = 100
    look(world, Judge())
    return world


def look(m, model):
    """One poll of his sent mail and the inbox deciding what it brought."""
    m.tick += 100
    asyncio.run(m.feeds.poll(source(), m.tick))
    was, prepare.ask_model = prepare.ask_model, model
    try:
        while m.events:
            args, _ = m.events.pop(0)
            asyncio.run(GateSessionManager.handle_feed_event(m, {"meta_json": json.dumps(args[5])}))
    finally:
        prepare.ask_model = was
    # Quietly, every time: nothing goes to him, no card is edited for it, and no run or ask is made.
    m.send_to_approver.assert_not_called()


def on_list(m):
    return [e for e in todos.entries(m.store) if e["source"] == promises.SOURCE]


def requests(m):
    return m.store._db.execute("SELECT COUNT(*) AS n FROM requests").fetchone()["n"]


PROMISE = "Thanks Dana. I'll price it and send you the cost."


def promised(m, **kw):
    m.box.sent("s-1", at(10), PROMISE)
    look(m, Judge().on("price it", new=[new(**kw)]))
    (e,) = on_list(m)
    return e


# -- what makes an entry -----------------------------------------------------------------------------------------------

def test_a_promise_makes_one_entry_of_his_and_nothing_else(m):
    e = promised(m)
    assert (e["title"], e["path"], e["state"], e["due_at"]) == ("Send Dana the price list", "owner", "todo", None)
    assert (e["item"]["message_id"], e["item"]["thread_id"], e["item"]["to"], e["item"]["who"]) == (
        "s-1", "m-dana", "dana@example.com", "Dana Lee")
    assert requests(m) == 0 and e["card_request_id"] is None and e["forwarded"]
    assert m.store.pending_followups() == []
    # The regular sync leaves it alone, now and long after failed work would have lapsed.
    todos.sync(m.store)
    todos.sync(m.store, time.time() + 40 * 86400)
    assert [x["id"] for x in on_list(m)] == [e["id"]]


def test_a_pleasantry_makes_none_and_is_asked_about_once(m):
    m.box.sent("s-1", at(10), "Thanks Dana, let me know if you need anything.")
    model = Judge()
    look(m, model)
    look(m, model)
    assert on_list(m) == [] and len(model.asked) == 1


def test_the_question_carries_the_conversation(m):
    m.box.sent("s-1", at(10), "My pleasure!")
    model = Judge().on("My pleasure", new=[new("Price the sample set for Dana", "My pleasure!")])
    look(m, model)
    assert "price the sample set" in model.asked[0]["the messages before his, oldest first"][0]["says"]
    assert [e["title"] for e in on_list(m)] == ["Price the sample set for Dana"]


def test_an_ask_he_answers_by_taking_the_job_closes_and_the_job_stays(m):
    rid = card(m, item={**ITEM, "when": at(0)})
    m.box.sent("s-1", at(10), "My pleasure!")
    model = Judge().on("My pleasure", new=[new("Price the sample set for Dana", "My pleasure!")])
    look(m, model)
    assert m.store.get_request(rid).state == "done"
    assert [e["title"] for e in todos.entries(m.store)] == ["Price the sample set for Dana"]
    # The question about the ask is told the job is on the list by itself.
    assert model.settling[0]["what he said he will do, already on his list by itself"] == ["Price the sample set for Dana"]


def test_the_ask_stays_open_until_what_he_took_on_is_known(m):
    rid = card(m, item={**ITEM, "when": at(0)})
    m.box.sent("s-1", at(10), "My pleasure!")
    model = Judge().on("My pleasure", new=[new("Price the sample set for Dana", "My pleasure!")])
    model.down = True
    look(m, model)
    assert m.store.get_request(rid).state == "pending" and on_list(m) == [] and model.settling == []
    model.down = False
    later(m, 400)
    look(m, model)
    assert m.store.get_request(rid).state == "done" and len(on_list(m)) == 1


def later(m, seconds):
    m.store._db.execute("UPDATE feed_items SET first_seen=first_seen-? WHERE source=?", (seconds, promises.FAILED))
    m.store._db.commit()


def test_a_draft_or_a_note_to_himself_is_never_read(m):
    m.box.sent("d-1", at(10), PROMISE, labels="DRAFT").sent("s-2", at(11), PROMISE, to=ME, thread="s-2")
    model = Judge().on("price it", new=[new()])
    look(m, model)
    assert on_list(m) == [] and model.asked == []


def test_two_things_in_one_message_are_two_entries(m):
    m.box.sent("s-1", at(10), "I'll price it and send you the cost. I will also ask Lee about storage.")
    look(m, Judge().on("price it", new=[new(), new("Ask Lee about storage for Dana", "I will also ask Lee about storage"),
                                        new()]))
    assert sorted(e["title"] for e in on_list(m)) == ["Ask Lee about storage for Dana", "Send Dana the price list"]


def test_the_title_asked_for_is_one_the_lists_show_whole():
    from inkbox_claude.gate import cleantext
    assert cleantext.TITLE_WORDS == 8 and "at most eight words" in promises.SYSTEM


def test_a_due_date_needs_his_own_words(m):
    day = time.strftime("%Y-%m-%d", time.gmtime(T0 + 2 * 86400))
    m.box.sent("s-1", at(10), "I'll price it and send you the cost by Friday.")
    m.box.sent("s-2", at(11), "I will check the samples too.")
    look(m, Judge().on("price it", new=[new(due=day, due_words="by Friday")])
         .on("check the samples", new=[new("Check the samples for Dana", "I will check the samples", due=day,
                                           due_words="by Monday")]))
    due = {e["title"]: e["due_at"] for e in on_list(m)}
    assert due["Check the samples for Dana"] is None
    assert time.strftime("%Y-%m-%d %H:%M", time.gmtime(due["Send Dana the price list"])) == day + " 23:59"


def test_the_first_look_and_the_mail_before_it_make_nothing(world):  # noqa: F811
    world.box.sent("old", at(-60), PROMISE)
    world.feeds, world.tick = feeds.Feeds(world), 100
    model = Judge().on("price it", new=[new()])
    look(world, model)
    look(world, model)
    assert on_list(world) == [] and model.asked == []


# -- one entry per promise ------------------------------------------------------------------------------------------------

def test_the_same_message_never_makes_a_second_entry(m):
    e = promised(m)
    fact = {"act": "mail_sent", "id": f"{SERVER}:s-1", "server": SERVER, "account": ME, "message_id": "s-1",
            "thread_id": "m-dana", "from": ME, "to": ["dana@example.com"], "cc": [], "subject": "x",
            "at": T0 + 600, "says": PROMISE, "thread": []}
    again = Judge().on("price it", new=[new("Get Dana a price")])
    asyncio.run(promises.take(m, [fact], model=again))
    # Not even when the mark that it was judged is lost, or after he checked it off.
    m.store._db.execute("DELETE FROM feed_items WHERE source=?", (promises.READ,))
    todos.check_off(m.store, e["id"])
    asyncio.run(promises.take(m, [fact], model=again))
    assert on_list(m) == [] and len(todos.entries(m.store, None, closed=True)) == 1


def test_a_repeated_promise_updates_the_one_entry(m):
    e = promised(m)
    day = time.strftime("%Y-%m-%d", time.gmtime(T0 + 2 * 86400))
    m.box.sent("s-2", at(20), "Still on it, you will have it on Friday.")
    model = Judge().on("Still on it", repeats=[{"n": 1, "due": day, "due_words": "on Friday"}])
    look(m, model)
    assert model.asked[0]["open promises"] == [{"n": 1, "promise": e["title"], "owed to": "Dana Lee",
                                                "his words then": "I'll price it and send you the cost"}]
    (kept,) = on_list(m)
    assert kept["id"] == e["id"] and kept["due_at"] and len(kept["item"]["messages"]) == 2


# -- what closes one ---------------------------------------------------------------------------------------------------------

def test_the_message_that_delivers_it_closes_it(m):
    e = promised(m)
    m.box.add("m-dana-2", DANA, at(15), "Any news on the price?")
    m.box.sent("s-2", at(20), "The set comes to 40 a month, two weeks to make.")
    m.box.add("m-dana-3", DANA, at(21), "Great, thank you!")         # what she writes after it changes nothing
    look(m, Judge().on("40 a month", delivered=[1]))
    got = todos.get(m.store, e["id"])
    assert got["closed_by"] == "outside" and got["item"]["outside"][-1]["line"].startswith("Done in your Marlow email, ")
    m.card_outcome.assert_not_called()


def test_a_new_email_to_the_same_person_can_deliver_it_and_one_to_somebody_else_cannot(m):
    e = promised(m)
    m.box.sent("s-2", at(20), "Lee, the set comes to 40 a month.", to=LEE, thread="s-2", subject="Prices")
    model = Judge().on("40 a month", delivered=[1])
    look(m, model)
    assert model.asked[0]["open promises"] == [] and todos.get(m.store, e["id"])["closed_at"] is None
    m.box.sent("s-3", at(30), "Dana, the set comes to 40 a month.", thread="s-3", subject="Prices")
    look(m, model)
    assert todos.get(m.store, e["id"])["closed_at"]


def test_an_acknowledgement_or_her_answer_does_not_close_it(m):
    e = promised(m)
    m.box.add("m-dana-2", DANA, at(15), "Any news on the price?")
    look(m, Judge())
    m.box.sent("s-2", at(20), "Sorry for the wait, still working on it.")
    look(m, Judge().on("still working", repeats=[{"n": 1, "due": "", "due_words": ""}]))
    assert todos.get(m.store, e["id"])["closed_at"] is None


def test_checked_off_it_stays_off(m):
    e = promised(m)
    todos.check_off(m.store, e["id"])
    m.box.add("m-dana-2", DANA, at(15), "Any news on the price?")
    m.box.sent("s-2", at(20), "Yes, see above.")
    model = Judge()
    look(m, model)
    assert on_list(m) == [] and model.asked[0]["open promises"] == []


def test_a_message_sent_before_the_promise_never_delivers_it(m):
    e = promised(m)
    early = {"act": "mail_sent", "id": f"{SERVER}:s-0", "server": SERVER, "at": T0 + 60, "thread_id": "m-dana",
             "to": ["dana@example.com"], "cc": []}
    assert promises.about([promises._row(e)], early) == []


def test_something_done_on_another_connection_can_deliver_it(m):
    e = promised(m)
    fact = {"act": "chat_reply", "id": "telegram:1:2", "app": "telegram", "at": time.time(), "to": [], "cc": [], "files": [],
            "subject": "", "says": "It is 40 a month", "thread": [{"name": "Dana Lee", "from": "", "says": "price?",
                                                                 "at": T0 + 900, "draft": False}]}
    other = {**fact, "id": "telegram:9:9", "thread": [{**fact["thread"][0], "name": "Lee Park"}]}
    model = Judge().on("40 a month", delivered=[1], new=[new()])
    asyncio.run(promises.take(m, [other], model=model))
    assert model.asked == [] and todos.get(m.store, e["id"])["closed_at"] is None
    asyncio.run(promises.take(m, [fact], model=model))
    assert todos.get(m.store, e["id"])["closed_at"] and on_list(m) == []


def test_an_answer_about_open_work_sees_what_he_just_delivered(m):
    e = promised(m)
    m.box.sent("s-2", at(20), "The set comes to 40 a month.")
    model = Judge().on("40 a month", delivered=[1])
    asyncio.run(outside.check(m, model=model, dry=True))
    assert todos.get(m.store, e["id"])["closed_at"] is None and model.asked == []
    asyncio.run(outside.check(m, model=model))
    assert todos.get(m.store, e["id"])["closed_at"]
    look(m, model)
    assert len(model.asked) == 1                               # the poll does not ask about it again


# -- nothing is lost -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer", ["", "none", '{"covers": "all"}', '{"new": [{"title": "Send Dana the price list", '
                                    '"to": "dana@example.com", "words": "I swear I will"}], "repeats": [], "delivered": []}'])
def test_an_answer_that_does_not_hold_is_asked_again_later(m, answer):
    m.box.sent("s-1", at(10), PROMISE)

    async def odd(system, prompt):
        return answer
    look(m, odd)
    assert on_list(m) == []
    good = Judge().on("price it", new=[new()])
    look(m, good)
    assert good.asked == []                                    # not at once
    later(m, 400)
    look(m, good)
    assert len(on_list(m)) == 1


def test_it_keeps_being_tried_while_the_model_is_down(m):
    m.box.sent("s-1", at(10), PROMISE)
    model = Judge().on("price it", new=[new()])
    model.down = True
    for _ in range(9):
        look(m, model)
        later(m, 4000)
    assert len(model.asked) == 9
    model.down = False
    look(m, model)
    assert len(on_list(m)) == 1


def test_a_conversation_that_cannot_be_read_is_tried_again_and_blocks_nothing(m):
    m.box.sent("s-1", at(10), PROMISE)
    m.box.broken.add("get_gmail_thread_content")
    model = Judge().on("price it", new=[new()])
    look(m, model)
    assert model.asked == [] and m.feeds.state(feedspecs.SENT_MAIL)["failures"] == 0
    m.box.broken.clear()
    later(m, 400)
    look(m, model)
    assert len(on_list(m)) == 1


def test_a_conversation_that_never_can_be_is_judged_by_his_words_alone(m):
    m.box.sent("s-1", at(10), PROMISE)
    m.box.broken.add("get_gmail_thread_content")
    model = Judge().on("price it", new=[new()])
    for _ in range(promises.ALONE_AFTER + 1):
        look(m, model)
        later(m, 4000)
    assert len(model.asked) == 1 and len(on_list(m)) == 1


# -- memory ------------------------------------------------------------------------------------------------------------------

def test_memory_keeps_that_he_promised_and_that_it_was_done_under_the_mailboxs_label(m, monkeypatch):
    monkeypatch.setattr(mailledger, "team_for", lambda server, account: "club")
    e, kept = promised(m), []
    assert promises.remember(m.store, post=lambda ep: False) == 0          # refused: tried again
    post = lambda ep: kept.append(ep["messages"][0]) or True               # noqa: E731
    assert promises.remember(m.store, post=post) == 1 and promises.remember(m.store, post=post) == 0
    todos.check_off(m.store, e["id"])
    assert promises.remember(m.store, post=post) == 1 and promises.remember(m.store, post=post) == 0
    made, met = kept
    key = mailledger.account_key(SERVER, ME)
    assert made["name"] == f"gmail-{key}-s-1-promise-1-made" and met["name"] == f"gmail-{key}-s-1-promise-1-met"
    assert all("access team:club" in x["source_description"] for x in kept)
    assert "promised Dana Lee: Send Dana the price list" in made["content"] and "kept the promise" in met["content"]
    assert all(graphmem.check_payload({"messages": [x]}) for x in kept)


# -- the mail he had already sent ----------------------------------------------------------------------------------------------

def test_looking_back_writes_nothing_and_leaves_out_what_was_delivered(m, tmp_path):
    m.box.sent("s-1", at(10), PROMISE).sent("s-2", at(20), "I will ask Lee.").sent("s-3", at(30), "It is 40 a month.")
    model = Judge().on("price it", new=[new()]).on("ask Lee", new=[new("Ask Lee for Dana", "I will ask Lee")]).on(
        "40 a month", delivered=[1])
    before = m.store._db.execute("SELECT COUNT(*) AS n FROM feed_items").fetchone()["n"]
    got = asyncio.run(promises.look_back(14, call=m.box, model=model, boxes=[(SERVER, ME)]))
    assert [(r["new"]["title"], r["status"].split()[0]) for r in got["rows"]] == [
        ("Send Dana the price list", "delivered"), ("Ask Lee for Dana", "open")]
    assert (got["read"], got["failed"]) == (3, []) and on_list(m) == []
    assert m.store._db.execute("SELECT COUNT(*) AS n FROM feed_items").fetchone()["n"] == before
    json.dumps(got)


def test_applying_the_look_back_makes_only_what_is_named_once(m, tmp_path, monkeypatch, capsys):
    m.box.sent("s-1", at(10), PROMISE).sent("s-2", at(20), "I will ask Lee.")
    model = Judge().on("price it", new=[new()]).on("ask Lee", new=[new("Ask Lee for Dana", "I will ask Lee")])
    got = asyncio.run(promises.look_back(14, call=m.box, model=model, boxes=[(SERVER, ME)]))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(got))
    monkeypatch.setenv("GATE_DB_PATH", str(tmp_path / "gate.db"))
    for _ in range(2):
        assert promises._main(["apply", str(plan), "2"]) == 0
    assert [e["title"] for e in on_list(m)] == ["Ask Lee for Dana"]
    assert "already there" in capsys.readouterr().out
