"""An email a person he knows wrote to him (suggestions.written_to_him): no kind-level mute drops it and the one
decision reads the whole of it. Everything else is screened as before. Fictional names only."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import arrive, notwanted, originals, prepare, replydraft
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision, prompt_body
from tests.test_arrive import KEY, MAIL, WORK, _cards, _manager, _mute_work, _recorded, _world  # noqa: F401

MINE = "robin@example.com"
ASK = "I would value your feedback on the wording in the attached document before Friday."


def _raw(to=f"Robin <{MINE}>", cc="Kim Lee <kim@example.org>", body=None, files="1. plan.docx (application/msword, 9.0 KB)\n   Attachment"):
    words = body or ("Good morning, Robin.\n" + "I have been thinking about how we write to new partners. " * 12 + "\n\n" + ASK +
                     "\n\n> an older message\nThanks,\nDana")
    return (f"Retrieved 1 messages:\n\nMessage ID: m-41\nSubject: Next prospect batches\nFrom: Dana Reyes <dana@example.org>\n"
            f"Date: Wed, 16 Dec 2026 16:55:00 -0500\nTo: {to}\nCc: {cc}\nWeb Link: https://mail.example.com/x\n\n--- BODY ---\n{words}\n"
            + (f"\n--- ATTACHMENTS ---\n{files}\n" if files else ""))


@pytest.fixture(autouse=True)
def _his(monkeypatch):
    monkeypatch.setattr(originals, "owner_addresses", lambda store=None: {MINE})


def _run(m, raw, model, item=MAIL):
    async def content(source, it):
        return sg.mail_text(raw)
    return asyncio.run(arrive.handle(m, "mail", [dict(item)], model=model, content=content, origin={"kind": "timer"}))


def _facts(m, raw, item=MAIL, **kw):
    return sg.item_facts(m.store, "mail", dict(item), ref="r", content=sg.mail_text(raw), **kw)


def test_the_read_gives_the_whole_body_its_to_line_and_its_files():
    got = sg.mail_text(_raw(to=f"Robin <{MINE}>,\n Lee <lee@example.org>"))
    assert got == sg.body_opening(_raw()) and ASK not in got, "the opening is what it was"
    assert ASK in got.whole and "older message" not in got.whole and "ATTACHMENTS" not in got.whole
    assert got.to == [MINE, "lee@example.org"] and got.files == ["plan.docx"]
    plain = sg.mail_text(json.dumps({"body": "Hello there"}))
    assert plain == "Hello there" and plain.to is None and plain.whole == ""


def test_the_decision_and_the_draft_read_an_ask_past_the_opening(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, "nothing")]))
    _run(m, _raw(), model)
    facts = prompt_body(model.calls[0][1])["items"][0]["facts"]
    assert ASK in facts["body"] and ASK not in facts["says"] and facts["attachments"] == ["plan.docx"]
    assert "read all of it" in model.calls[0][0]
    assert ASK in replydraft.email_of_facts(facts, facts["says"])["words"]
    assert "body" not in arrive.jev_state(facts, [])["item"], "Jev is given no more than before"


@pytest.mark.parametrize("why,raw,item", [
    ("only copied", _raw(to="Kim Lee <kim@example.org>", cc=f"Robin <{MINE}>"), MAIL),
    ("a list", _raw(body="Our monthly note.\n" + "News. " * 90 + "\nUnsubscribe here."), MAIL),
    ("a notice", _raw(body="Payment received. This was automatically generated."), MAIL),
    ("an automatic sender", _raw(), {**MAIL, "detail": "Dana Reyes <no-reply@example.org>"}),
    ("a stranger", _raw(), {**MAIL, "detail": "Lou Park <lou@example.net>"})])
def test_any_other_mail_carries_no_body_and_keeps_its_mutes(tmp_path, monkeypatch, why, raw, item):
    m, channel = _manager(tmp_path, monkeypatch)
    f = _facts(m, raw, item)
    assert "written_to_him" not in f and "body" not in f, why
    _mute_work(m)
    _run(m, raw, Model(answer([decision(KEY, "card", offer=WORK)])), item)
    assert not _cards(channel) and _recorded(m)[f"mail:{KEY}"]["outcome"] == "screened"


def test_a_sender_the_memory_knows_well_counts_as_known(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    item = {**MAIL, "detail": "Lou Park <lou@example.net>"}
    assert _facts(m, _raw(), item, memory_facts=arrive._known_facts()).get("written_to_him") is True


@pytest.mark.parametrize("addr", ["costs@acme.example.net", "costs@aws.example.net"])
def test_a_company_the_memory_knows_well_is_not_a_person_writing(tmp_path, monkeypatch, addr):
    m, _ = _manager(tmp_path, monkeypatch)
    item = {**MAIL, "title": "Your project is projected to exceed its limit", "detail": f"Acme Web Services <{addr}>"}
    assert "written_to_him" not in _facts(m, _raw(), item, memory_facts=500)


@pytest.mark.parametrize("title,notice", [
    ("Updated invitation: Team sync @ Thu Dec 17", True), ("Canceled event: Team sync", True),
    ("Invitation: Team sync @ Mon", True), ("Accepted: Team sync", True),
    ("Dana/Robin - Discuss options", False), ("Re: the invitation list", False)])
def test_a_calendar_notice_is_not_a_letter(tmp_path, monkeypatch, title, notice):
    m, _ = _manager(tmp_path, monkeypatch)
    assert ("written_to_him" not in _facts(m, _raw(), {**MAIL, "title": title})) is notice


def test_a_muted_suggestion_kind_does_not_drop_it(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_work(m)
    _run(m, _raw(), Model(answer([decision(KEY, "card", offer=WORK)])))
    assert len(_cards(channel)) == 1 and _recorded(m)[f"mail:{KEY}"]["outcome"] == "card"


@pytest.mark.parametrize("to_him", [True, False])
def test_the_mailboxs_waved_off_kind_does_not_drop_it(tmp_path, monkeypatch, to_him):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(prepare, "avoided", lambda store: {("mail", "reply")})
    raw = _raw() if to_him else _raw(to="Kim Lee <kim@example.org>")
    _run(m, raw, Model(answer([decision(KEY, "card", prepare=True, kind="reply", task="Reply to Dana", offer=WORK)])))
    assert (_recorded(m)[f"mail:{KEY}"]["outcome"] == "screened") is not to_him


def test_a_conversation_he_marked_not_wanted_still_stays_quiet(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    notwanted.mark(m.store, source="mail", item={**MAIL, "key": "work-mail-server:m-1"}, origin="suggestion dismissed")
    _run(m, _raw(), Model(answer([decision(KEY, "card", offer=WORK)])))
    assert not _cards(channel) and _recorded(m)[f"mail:{KEY}"]["outcome"] == "screened"


@pytest.mark.parametrize("outcomes,muted", [
    (["declined"] * 3, True), (["declined"] * 2 + ["lapsed"] * 4, False), (["lapsed"] * 5, False),
    (["declined"] * 5 + ["outside"], False), (["declined"] * 5 + ["drafted"], False),
    (["declined"] * 5 + ["taken"], False), (["declined"] * 5 + ["done"] * 9, True)])
def test_what_counts_toward_the_kind_level_mute(tmp_path, monkeypatch, outcomes, muted):
    from inkbox_claude.console import prepared
    m, _ = _manager(tmp_path, monkeypatch)
    sg._ensure(m.store)
    for n, outcome in enumerate(outcomes):
        sg._write(m.store, "INSERT INTO prepared_actions(source,item_key,request_id,kind,created_at,outcome,decided_at) "
                           "VALUES('mail',?,?,'reply',?,?,?)", (f"m:{n}", 5000 + n, time.time(), outcome, time.time()))
    assert (("mail", "reply") in prepare.avoided(m.store)) is muted
    assert bool(prepared.downgrades(m.store)) is muted, "the console lists the same mutes"
