"""What Jev may never drop (gate/arrive.py route_item): mail addressed to him by name from someone he knows or from his
own organization, a person asking him for something (the request forms read in code, suggestions.asks_owner), and
meeting notes, which go on by rule without a Jev call. The default bar is 0.3. Jev is a stub; fictional people, firms
and wording only."""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude.gate import arrive, meetingnotes, settings
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer
from tests.test_arrive import _body, _manager, _recorded, _world  # noqa: F401
from tests.test_arrive_route import Jev

OWNER = "Sam"

# The miss, rebuilt with made-up data: a colleague's two-word subject, a short body asking him to do the thing, a
# sender the memory graph knows well, and Jev answering 0.42.
MISS_ITEM = {"key": "box-server:m-501", "title": "Vendor shortlist", "when": "Thu, 17 Dec 2026 09:12:00 -0500",
             "detail": "Morgan Tate <morgan@tidewater-labs.example>"}
MISS_BODY = "Hi Sam, rate the three vendors 1 to 5 for me. Thanks!"


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    monkeypatch.setattr(arrive, "_OWNER_FIRST", OWNER)
    monkeypatch.setattr(sg, "_OWNER_FIRST", OWNER)
    for k in ("ARRIVE_JEV", "ARRIVE_SUGGEST_BAR", "ARRIVE_KNOWN_FACTS"):
        monkeypatch.delenv(k, raising=False)
    settings.invalidate()
    yield
    settings.invalidate()


def _route(facts, jev, source=""):
    return asyncio.run(arrive.route_item(facts, jev=jev, source=source))


def _mail(subject, says, **more):
    return {"key": "mail:box-server:m-1", "source": "mail", "from": "Morgan Tate", "who_they_are": "", "when": "",
            "subject": subject, "says": says, "asks_owner_directly": False, "deadline": "", "reading": "",
            "same_organization": False, **more}


# -- the default bar -----------------------------------------------------------------------------------------------

def test_the_default_bar_is_point_three():
    spec = next(s for s in settings.KNOBS if s["name"] == "ARRIVE_SUGGEST_BAR")
    assert spec["default"] == 0.3
    assert arrive._bar() == 0.3


# -- the miss itself -----------------------------------------------------------------------------------------------

def test_the_dropped_email_is_now_suggested_by_the_floor_and_keeps_jevs_score(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(sg, "_mail_account", lambda server: "")
    monkeypatch.setattr(sg, "_own_domains", lambda: set())
    facts = sg.item_facts(m.store, "mail", MISS_ITEM, ref=sg.item_key("mail", MISS_ITEM), content=MISS_BODY,
                          memory_facts=140)
    # The request is read in code now: the fact and the hint are both set.
    assert facts["asks_owner_directly"] is True
    names, _ = arrive.hints_for(facts)
    assert {"addressed_to_owner", "known_sender", "asks_specific"} <= set(names)

    # And the same email as the event carried it yesterday (the fact unset): the hint is read again, and the
    # floor holds.
    old = {**facts, "asks_owner_directly": False}
    assert "asks_specific" in arrive.hints_for(old)[0]

    model = Model(answer([]))
    jev = Jev(0.42)
    monkeypatch.setenv("ARRIVE_SUGGEST_BAR", "0.5")      # the bar in force when it was dropped
    settings.invalidate()
    asyncio.run(arrive.handle(m, "mail", [dict(MISS_ITEM)], model=model, content=_body,
                              origin={"kind": "timer", "source": "mail"}, facts={MISS_ITEM["key"]: old}, jev=jev))
    assert len(jev.calls) == 1                          # Jev is still asked
    assert len(model.calls) >= 1                        # and the item reached the decision
    stored = _recorded(m)[sg.item_key("mail", MISS_ITEM)]["decision"]["route"]
    assert stored["route"] == "suggested" and stored["by"] == "floor" and stored["floor"] == "known_sender_to_owner"
    assert stored["p"] == 0.42 and stored["bar"] == 0.5
    assert {"addressed_to_owner", "known_sender", "asks_specific"} <= set(stored["hints"])


def test_addressed_to_him_from_his_own_organization_with_a_low_score_is_suggested():
    facts = _mail("Lunch order", "Hi Sam, the caterer menu is attached.", same_organization=True)
    names, _ = arrive.hints_for(facts)
    assert {"addressed_to_owner", "same_organization"} <= set(names) and "asks_specific" not in names
    r = _route(facts, Jev(0.08))
    assert (r["route"], r["by"], r["floor"], r["p"]) == ("suggested", "floor", "same_organization_to_owner", 0.08)


def test_addressed_to_him_by_a_known_sender_floors_even_without_an_ask():
    facts = _mail("Lunch order", "Hi Sam, the caterer menu is attached.", memory_facts=60)
    r = _route(facts, Jev(0.1))
    assert (r["route"], r["by"], r["floor"]) == ("suggested", "floor", "known_sender_to_owner")


def test_a_known_sender_not_addressing_him_is_still_ignored():
    # A thread he is copied on: the sender is well known, it is not addressed to him and asks him nothing.
    facts = _mail("Q1 venue", "Hi Riley, the venue holds 40 people and the deposit is paid.", memory_facts=80,
                  same_organization=True)
    names, _ = arrive.hints_for(facts)
    assert "known_sender" in names and "addressed_to_owner" not in names and "asks_specific" not in names
    r = _route(facts, Jev(0.12))
    assert (r["route"], r["by"], r["p"]) == ("ignore", "jev", 0.12) and "floor" not in r


def test_over_the_bar_jev_decides_and_no_floor_is_named():
    r = _route(_mail("Lunch order", "Hi Sam, the menu is attached.", memory_facts=60), Jev(0.8))
    assert (r["route"], r["by"]) == ("suggested", "jev") and "floor" not in r


# -- the request forms ---------------------------------------------------------------------------------------------

ASKING = [
    ("Budget", "Hi Sam, do the totals look right to you?"),          # a question to him in the opening
    ("Budget", "Morning. Sam, is Thursday still good?"),              # a question naming him
    ("Budget", "Please find the totals and flag anything odd."),
    ("Budget", "Kindly return the signed copy."),
    ("Budget", "Hi Sam, take a look at the second tab."),
    ("Budget", "Have a look at the totals when you are back."),
    ("Budget", "Hey Sam - send me the final numbers."),
    ("Budget", "Send over the deck from Tuesday."),
    ("Budget", "Share the folder with the new analyst."),
    ("Budget", "Review the attached before the board call."),
    ("Budget", "Rate the three logos for me."),
    ("Budget", "Confirm the room for the offsite."),
    ("Budget", "Approve the travel line and I will book."),
    ("Budget", "Sign the second page and return it."),
    ("Budget", "Fill in the intake sheet."),
    ("Budget", "Fill out the expense form."),
    ("Budget", "Update the tracker with your numbers."),
    ("Budget", "Check the totals on row 12."),
    ("Budget", "Weigh in on the two options."),
    ("Budget", "Attached is the draft. Thoughts?"),
    ("Budget", "Need you to call the landlord."),
    ("Budget", "Need your initials on the lease."),
    ("Budget", "Can I get the login for the portal."),
    ("Budget", "Could I get a copy of the plan."),
    ("Budget", "Are you able to join at 3."),
    ("Budget", "When can you meet with the auditors."),
    ("Budget", "Do you have the vendor's number."),
    ("Budget", "Lmk which one works."),
    ("Budget", "Also, approve the invoice."),
    # A short subject that is itself a request or names a thing to act on, with an opening addressed to him.
    ("Review needed", "Hi Sam, attached."),
    ("Logo ratings", "Sam, three options below."),
]


@pytest.mark.parametrize("subject,says", ASKING)
def test_each_request_form_sets_the_ask(subject, says):
    assert sg.asks_owner(subject, says, OWNER), (subject, says)
    facts = _mail(subject, says)
    assert "asks_specific" in arrive.hints_for(facts)[0], (subject, says)


NOT_ASKING = [
    ("Budget", "Update on the move: we are in the new office."),
    ("Budget", "Review of the quarter: revenue grew."),
    ("Budget", "Sign up opens next week for everyone."),
    ("Budget", "Check out the photos from Friday."),
    ("Budget", "Summary: the totals are final."),
    ("Budget", "The deck went out yesterday."),
    ("Thursday", "Hi Sam, see you Thursday."),
    ("Review needed", "The reviewers met on Monday."),            # a short subject, but not addressed to him
    ("A long subject line that runs on well past four words", "Hi Sam, attached."),
]


@pytest.mark.parametrize("subject,says", NOT_ASKING)
def test_lines_that_ask_nothing_do_not_set_it(subject, says):
    assert not sg.asks_owner(subject, says, OWNER), (subject, says)


def test_a_newsletter_saying_let_us_know_never_asks():
    facts = _mail("This week in widgets", "Five new widgets this week. Let us know what you think! Unsubscribe here.",
                  **{"from": "Widget Weekly"})
    names, _ = arrive.hints_for(facts)
    assert "broadcast" in names and "asks_specific" not in names
    # Even a request form inside mass mail is not an ask.
    promo = _mail("Flash sale", "Hi Sam, review our picks: 40% off today. Do you have a minute? Unsubscribe.")
    names, _ = arrive.hints_for(promo)
    assert "broadcast" in names and "asks_specific" not in names
    assert _route(promo, Jev(0.05))["route"] == "ignore"


def test_mass_mail_never_gets_the_fact_either(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    item = {"key": "box-server:m-602", "title": "Weekly digest", "when": "", "detail": "Widget Weekly <hello@widgets.example>"}
    facts = sg.item_facts(m.store, "mail", item, ref=sg.item_key("mail", item),
                          content="Do you have a minute? Our weekly digest is here. Manage preferences.")
    assert facts["asks_owner_directly"] is False
    pitch = {**item, "key": "box-server:m-603", "title": "Intro"}
    facts = sg.item_facts(m.store, "mail", pitch, ref=sg.item_key("mail", pitch),
                          content="Would you be open to a quick call to see our platform?")
    assert facts["asks_owner_directly"] is False


# -- meeting notes -------------------------------------------------------------------------------------------------

NOTE = {"note_id": "not_q7Lm2", "title": "Supplier sync", "held_at": 1797516000.0, "ends_at": 1797517800.0,
        "attendees": ["Sam Owner", "Priya Nand", "Theo Brandt"],
        "summary": "### Action items\n\n- Sam sends the revised quote to Theo by Monday\n- Priya books the site visit",
        "private_notes": "", "context": "", "transcript": None, "url": "https://notes.example/d/q7Lm2",
        "remote_updated": "2026-12-17T10:00:00Z"}


def _stored(m, note=NOTE):
    assert meetingnotes.ensure(m.store)
    meetingnotes.upsert(m.store, dict(note), 1797518000.0)


def _meeting_item(note=NOTE, **more):
    return {"key": f"meetings:{note['note_id']}", "title": note["title"], "when": "", "detail": "",
            "episode": f"n-{note['note_id']}", **more}


def test_a_meeting_note_is_suggested_by_rule_without_asking_jev(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    _stored(m)
    item = _meeting_item()
    facts = sg.item_facts(m.store, "meetings", item, ref=sg.item_key("meetings", item))
    jev = Jev(0.01)
    r = _route(facts, jev)
    assert (r["route"], r["by"], r["why"], r["p"]) == ("suggested", "rule", "a meeting note", None)
    assert jev.calls == []
    # What the decision needs to find his action items: title, when it was held, who attended, the summary's opening.
    assert facts["subject"] == "Supplier sync"
    assert facts["when"] and facts["when"] == meetingnotes._when(NOTE["held_at"])
    assert facts["attendees"] == ["Sam Owner", "Priya Nand", "Theo Brandt"]
    assert "Sam sends the revised quote" in facts["says"]
    assert len(facts["says"]) <= sg.FACT_SAYS_MAX


def test_a_note_shared_as_a_link_is_suggested_by_rule_and_reaches_the_decision(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    shared = {**NOTE, "note_id": "not_Zr44x", "title": "Pricing review"}
    _stored(m, shared)
    item = _meeting_item(shared, detail="shared in a chat by Priya Nand",
                         shared={"chat": "c-1", "via": "telegram", "sender": "Priya Nand", "at": 1.0, "chat_title": ""})
    facts = sg.item_facts(m.store, "meetings", item, ref=sg.item_key("meetings", item))
    assert facts["subject"] == "Pricing review" and facts["attendees"] and "revised quote" in facts["says"]
    model = Model(answer([]))
    jev = Jev(0.0)
    asyncio.run(arrive.handle(m, "meetings", [dict(item)], model=model, content=_body,
                              origin={"kind": "timer", "source": "meetings"}, facts={item["key"]: facts}, jev=jev))
    assert jev.calls == [] and len(model.calls) >= 1
    stored = _recorded(m)[sg.item_key("meetings", item)]["decision"]["route"]
    assert (stored["route"], stored["by"]) == ("suggested", "rule")
    # The decision is given the note's facts.
    assert "Pricing review" in model.calls[0][1] and "Theo Brandt" in model.calls[0][1]


def test_a_meeting_item_without_facts_still_goes_on_by_rule():
    r = _route({}, Jev(0.0), source="meetings")
    assert (r["route"], r["by"]) == ("suggested", "rule")


def test_a_note_that_was_never_stored_adds_nothing(tmp_path, monkeypatch):
    # A note matching the patient-data rule is never stored (meetingnotes.sync), so nothing of it reaches the facts.
    m, _ = _manager(tmp_path, monkeypatch)
    item = _meeting_item({**NOTE, "note_id": "not_absent1"})
    facts = sg.item_facts(m.store, "meetings", item, ref=sg.item_key("meetings", item))
    assert "attendees" not in facts and "revised quote" not in json.dumps(facts)
