"""Someone he has dealt with is on record: their later email on the same matter replaces the card waiting on him.

2026-12-23: a colleague he writes to, and had met that afternoon, sent two emails about one matter. The second named the
card waiting on the first and could not replace it ("the sender is not on record"), because only a person who holds a
role with the assistant counted; he got two cards. On record now: a kept contact, someone he has written to, or someone
he shares a calendar event with that he made or accepted, and only once the receiving mail system's own check passed.
Someone he has never dealt with still replaces nothing. Invented people and addresses."""
import asyncio
import json

import pytest

from inkbox_claude.gate import feeds, mailwork, originals, readycard, tgdelete
from tests.test_askcard import OWNER_TG, cards  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_email_asks_act import RILEY, second_email, still_pending
from tests.test_mail_work_scopes import SITE_WRITE, m, no_fetch, raw, start  # noqa: F401
from tests.test_prepare import manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

RILEY_ADDR = "riley@example.net"
BOX = "rowing@example.net"
NOTHING = json.dumps({"messages": []})


def sent(to=RILEY_ADDR, labels=("SENT",)):
    return json.dumps({"messages": [{"id": "s1", "thread_id": "t1", "labels": list(labels), "subject": "Boats", "to": to,
                                     "from": BOX, "date": "Mon, 14 Dec 2026 09:00:00 -0500"}]})


def event(mine="accepted", who=RILEY_ADDR, organizer=RILEY_ADDR, status="confirmed"):
    return ('Successfully retrieved 1 events\n- "Boat house plans" (Starts: 2026-12-18T14:00:00-05:00, Ends: '
            f"2026-12-18T14:30:00-05:00)\n  Status: {status}\n  Organizer: <{organizer}>\n  Attendee Details: {who}: accepted\n"
            f"    {BOX}: {mine}\n  ID: ev1 | Link: x")


def reads(monkeypatch, *, mail=NOTHING, calendar="No events found", check="pass", frm=RILEY):
    """What his mailbox and calendar answer, and the sender check on the message."""
    asked = []

    async def read(tool, args):
        asked.append((tool.rsplit("__", 1)[-1], args))
        if tool.endswith("search_gmail_messages"):
            return mail
        if tool.endswith("get_events"):
            return calendar
        if check != "pass":
            return raw(frm, top="mx.google.com; dkim=fail header.i=@example.net; dmarc=fail header.from=example.net")
        return raw(frm)
    monkeypatch.setattr(mailwork, "_read_raw", read)
    monkeypatch.setattr(feeds, "accounts", lambda calendar=False: [("example-google", BOX)])
    return asked


@pytest.mark.parametrize("how,answers", [
    ("he has written to them", {"mail": sent()}),
    ("they share a calendar event", {"calendar": event()}),
    ("they share a calendar event", {"calendar": event(mine="needsAction", organizer=BOX)}),
])
def test_a_second_email_from_someone_he_has_dealt_with_replaces_the_card(tmp_path, monkeypatch, how, answers):
    now, channel, old, mail, out = second_email(tmp_path, monkeypatch, on_record=False,
                                                answers=lambda: reads(monkeypatch, **answers))
    new_id = out["cards"][0]
    gone = now.store.get_request(old.id)
    assert gone.state == "done" and gone.status["prepare"][readycard.REPLACED_BY] == new_id
    rec = now.store.get_request(new_id).status["prepare"][mailwork.KEY]
    assert rec["proven"] and rec["person"] == "Riley Park" and rec["known"] == how
    assert rec["no_web"] and rec["added"] == []                    # named, and nothing opened for them


@pytest.mark.parametrize("answers", [
    {}, {"mail": sent(labels=("DRAFT",))}, {"mail": sent(to="someone.else@example.net")},
    {"mail": sent(to="Sal <gariley@example.net>")},
    {"calendar": event(mine="needsAction")}, {"calendar": event(status="cancelled")},
    {"mail": sent(), "check": "fail"},
], ids=["never dealt with", "only a draft to them", "mail to another address",
        "mail to an address that only ends the same", "an invitation he never answered",
        "a cancelled event", "someone using their address"])
def test_a_second_email_from_anyone_else_leaves_the_card_as_it_is(tmp_path, monkeypatch, answers):
    now, channel, old, mail, out = second_email(tmp_path, monkeypatch, on_record=False,
                                                answers=lambda: reads(monkeypatch, **answers))
    still_pending(now, old)


def test_a_kept_contact_is_someone_he_has_dealt_with_and_no_mailbox_is_read(m, monkeypatch):  # noqa: F811
    asked = reads(monkeypatch)
    p = m.store.create_person(display="Riley Park", note="")
    m.store.add_contact(p["id"], "email", RILEY_ADDR)
    got = asyncio.run(mailwork.dealt_with(m, {"key": "example-google:x"}, RILEY_ADDR.upper()))
    assert got == "a contact" and asked == []


def test_a_search_never_carries_more_than_one_plain_address(m, monkeypatch):  # noqa: F811
    asked = reads(monkeypatch, mail=sent())
    for odd in ('x" OR in:sent "@example.net', "a b@example.net", "nobody", ""):
        assert asyncio.run(mailwork.dealt_with(m, {"key": "example-google:x"}, odd)) == ""
    assert asked == []
    assert asyncio.run(mailwork.dealt_with(m, {"key": "example-google:x"}, RILEY_ADDR))
    assert asked[0][1]["query"] == f"in:sent to:{RILEY_ADDR}"


def test_a_mailbox_that_cannot_be_read_finds_nothing(m, monkeypatch):  # noqa: F811
    reads(monkeypatch)

    async def broken(tool, args):
        raise RuntimeError("signed out")
    monkeypatch.setattr(mailwork, "_read_raw", broken)
    assert asyncio.run(mailwork.dealt_with(m, {"key": "example-google:x"}, RILEY_ADDR)) == ""


def test_the_replaced_card_is_taken_out_of_his_chat(tmp_path, monkeypatch):
    gone = []

    async def delete(chat, mid):
        gone.append((chat, mid))
        return {}
    monkeypatch.setattr(tgdelete, "_delete_call", delete)

    def before(now, old):
        # A card over two messages (75, then 77 with its buttons), and what stood between them about something else.
        for mid, said, meta in ((75, "its first part", {"ask_request_id": old.id, "card_piece": True}),
                                (76, "another card", {"ask_request_id": old.id + 900, "card_piece": True}),
                                (77, "the card", {"ask_request_id": old.id, "card_for": f"#{old.id}"})):
            row = now.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", said, meta, "approval")
            now.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:{mid}")
    now, channel, old, mail, out = second_email(tmp_path, monkeypatch, on_record=False, before=before,
                                                answers=lambda: reads(monkeypatch, mail=sent()))
    assert gone == [(OWNER_TG, 77), (OWNER_TG, 75)] and now.store.get_request(old.id).state == "done"
    assert originals and out["cards"]
