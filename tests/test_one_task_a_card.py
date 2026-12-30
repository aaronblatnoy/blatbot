"""One task per card (the owner, 2026-12-23): "why does each message have two tasks? wouldn't it make more sense to have
one suggested task per message?", "why does the suggested task for the actually doing the request have an email
response, and why does the email response suggested task have the actual work to be done."

An email that needs a reply and work gets two cards: the reply's and the work's, each named by its one task and each with
its own buttons. No card says that preparing something failed. Invented people and addresses."""
import asyncio

import pytest

from inkbox_claude.gate import cardrules, cardspec, prepare, readycard, suggestions, writekinds
from tests.test_a_card_he_can_read import Phone, phone  # noqa: F401
from tests.test_askcard import cards  # noqa: F401
from tests.test_card_spec import RESPONSE, prepared
from tests.test_prepare import manager  # noqa: F401

SEND = "mcp__example-google__send_gmail_message"
START = "mcp__host__start_agent"
BRIEF = ("Create an empty private repository, club-org/harbour-map (it does not exist yet), for the harbour map code, with "
         "no access beyond the club's owners. Invite Riley Park by the email address Riley wrote from.\n\n"
         "Add a README that says what the repository is for, protect the main branch, and add no code. "
         "Done means the repository is there, empty but for the README, and Riley has the invitation.")
READY = {"header": "Set up the harbour map repository and reply to Riley Park",
         "source": "Riley Park · email · 5:43 PM", "plan": ["Read Riley Park's email", "Wrote the brief and the reply"]}
MAIL = {"tool": SEND, "args": {"user_google_email": "robin@example.com", "to": "riley@example.org",
                               "subject": RESPONSE["subject"], "body": RESPONSE["body"], "thread_id": "t-1"},
        "kind": "send", readycard.READY: dict(READY)}
WORK = {"tool": START, "args": {"repo": "club-org/harbour-map", "brief": BRIEF}, "kind": "start",
        readycard.READY: dict(READY)}


def arrives(m, holds, **kw):
    """An email whose work was prepared first and whose run held these calls, through the end of that run."""
    req = prepared(m, **kw)
    status = dict(m.store.get_request(req.id).status)
    status["prepare"] = {**status["prepare"], "held": holds[0], "more": list(holds[1:])}
    m.store.set_state(req.id, "running", status=status)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    return m.store.get_request(req.id)


@pytest.mark.parametrize("holds", [[MAIL, WORK], [WORK, MAIL]])
def test_an_email_that_needs_a_reply_and_work_gets_a_card_for_each(phone, holds):  # noqa: F811
    arrives(phone.m, holds, action="Set up an empty repository for the harbour map")
    (reply, r_rows), (work, w_rows) = phone.shown.values()
    assert reply.startswith("Suggested task: Reply to Riley Park about ")
    assert "\nI would reply\n" in reply and RESPONSE["body"] in reply
    assert "repository" not in reply.split("I would reply")[1] and r_rows == [["Send", "Draft"], ["Edit", "Skip"]]
    assert work.startswith("Suggested task: Set up ") and "reply" not in work.splitlines()[0].lower()
    assert "Original email\nFrom: Riley Park" in work and "I would start\nRepository: club-org/harbour-map" in work.replace("\n\n", "\n")
    assert "Will do:\n• Create an empty private repository, club-org/harbour-map\n" in work and BRIEF not in work and RESPONSE["body"] not in work and "…" not in work
    assert [b for row in w_rows for b in row][0] == "Start" and "Send" not in sum(w_rows, [])
    for text in (reply, work):
        assert "I would also" not in text and "What: Start agent" not in text


def test_each_card_is_decided_on_its_own(phone):  # noqa: F811
    req = arrives(phone.m, [MAIL, WORK], action="Set up an empty repository for the harbour map")
    child = [i for i in req.status["prepare"]["family"] if i != req.id]
    assert len(child) == 1
    phone.tap(child[0], "no")
    assert phone.m.store.get_request(child[0]).state != "pending"
    assert phone.m.store.get_request(req.id).state == "pending"          # the reply is still his to send


def test_no_card_says_that_something_was_not_prepared(phone):  # noqa: F811
    from inkbox_claude.gate import suggestionrecord
    req = prepared(phone.m, action="Send Riley the harbour map")
    status = dict(phone.m.store.get_request(req.id).status)
    status["prepare"] = {**status["prepare"], "held": MAIL, suggestionrecord.RETRIED: True,
                         suggestionrecord.RUN: {"denied": [{"tool": "mcp__example-google__get_gmail_thread_content",
                                                            "reason": ""}], "requested": [], "ok": True}}
    phone.m.store.set_state(req.id, "running", status=status)
    asyncio.run(prepare.finish(phone.m, phone.m.store.get_request(req.id), {"ok": True}))
    (text, rows), = phone.shown.values()
    assert "I would reply" in text and rows == [["Send", "Draft"], ["Edit", "Skip"]]
    for bad in ("not prepared", "refused", "I would also", "on record"):
        assert bad not in text
    # Why is kept where it can be read: on the request's record.
    assert "was refused" in phone.m.store.get_request(req.id).status[suggestionrecord.KEY]["not_prepared"]


def test_offers_that_come_up_together_each_have_their_own_card(phone):  # noqa: F811
    items = [suggestions.structured({
        "kind": "work", "writes": ["post"], "title": title, "text": f"I will {title.lower()}.", "task": f"{title}.", "why": "Saturday", "refs": [],
        "plan": ["Read Saturday's plan in your calendar", "Post the prepared notice on the team board"]})
        for title in ("Post the hall notice for Saturday", "Post the harbour map notes")]
    suggestions._ensure(phone.m.store)
    asyncio.run(suggestions._deliver(phone.m, "s-1", items))
    assert len(phone.shown) == 2
    assert [t.splitlines()[0] for t in phone.texts()] == ["Suggested task: Post the hall notice for Saturday",
                                                          "Suggested task: Post the harbour map notes"]


@pytest.mark.parametrize("header,work", [
    ("Set up the harbour map repository and reply to Riley Park", "Set up the harbour map repository"),
    ("Reply to Riley Park and book the hall for Saturday", "Book the hall for Saturday"),
    ("Suggested task: Reply to Riley Park about the maps and the hall", ""),
    ("Print the harbour map", "Print the harbour map")])
def test_a_header_that_names_two_tasks_is_cut_to_the_work_it_names(header, work):
    assert cardrules.without_reply(header) == work
    assert cardrules.names_two(header) == (header in (
        "Set up the harbour map repository and reply to Riley Park", "Reply to Riley Park and book the hall for Saturday"))


def test_the_answers_to_one_question_are_one_thing_to_decide():
    rows = [[{"text": "The red one", "callback_data": "ask:1:o0"}, {"text": "The blue one", "callback_data": "ask:1:o1"}],
            [{"text": "Edit", "callback_data": "ask:1:edit"}, {"text": "Skip", "callback_data": "ask:1:no"}]]
    assert cardspec.tasks_on(rows, "card") == cardspec.tasks_on(rows) == 1
    assert cardspec.TASK_RULES["one task"] not in cardspec.validate("card", "Which boat should I book for Saturday?", rows)
    assert cardspec.tasks_on(rows, cardspec.OFFERS) == 2           # two offers on one card are two tasks


def test_the_check_refuses_a_second_task_and_a_line_about_what_was_not_prepared():
    b = cardspec._bold
    head = b("Suggested task: Print the harbour map", "telegram") + "\n\n↩ Riley Park · email · 5:43 PM\n\n"
    card = head + b("I would change", "telegram") + "\nWhat: Print it"
    two = [[{"text": "Print", "callback_data": "ask:1:yes"}, {"text": "Send", "callback_data": "ask:2:yes"}],
           [{"text": "Edit", "callback_data": "ask:1:edit"}, {"text": "Skip", "callback_data": "ask:1:no"}]]
    assert cardspec.TASK_RULES["one task"] in cardspec.validate("ready", card, two)
    assert cardspec.TASK_RULES["one task"] in cardspec.validate("ready", card + "\n\nI would also\nWhat: Fold it", None)
    assert cardspec.TASK_RULES["not prepared"] in cardspec.validate(
        "ready", card + "\n\nThe work it asks for was not prepared: a read was refused", None)
    assert "also" not in writekinds.WOULD
