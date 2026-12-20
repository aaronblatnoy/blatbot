"""A suggestion about an arriving item is ONE structured record (gate/suggestionrecord.py): assembled by code from what
the run and the store already keep, kept on the request under one key, every write in it a call actually held for
that request and every held call in it, and the card about an email laid out from it alone. When the item asks for
work and no write for that work was requested, the run goes again once, told exactly what is missing; still none,
the record says why in one plain line and the card shows it under Will do.

Made-up people, mailboxes, sites and files. Nothing is read from a real connection and nothing is sent anywhere: the
channel and the tools are stubs."""
from __future__ import annotations

import asyncio
import copy

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api
from inkbox_claude.gate import cardspec, emailcard, outcomes, prepare, readycard, replydraft, sendpress
from inkbox_claude.gate import suggestionrecord as sr
from tests.test_card_spec import (ACCOUNT, DRAFT, HELD, LOOKING, READS, READY, RESPONSE, ROW, SEND, SITE, SITE_ARGS,
                                  card, finish, labels, mailbox, prepared)
from tests.test_askcard import cards  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_email_asks_act import (DOING, NAMES, SITE_ARGS as CLUB_ARGS, a, deliver_card,  # noqa: F401
                                       requested_send, site_card)
from tests.test_mail_work_scopes import SITE_READ, SITE_TOOL, SITE_WRITE, m, person  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401


def visible(text):
    return telegram.visible(text)


def held(m, req):
    fresh = m.store.get_request(req.id)
    return sr.held_calls(fresh, m)


def rendered(m, req):
    fresh = m.store.get_request(req.id)
    text, markup, _full, _follow = readycard.render(fresh, fresh.id, "telegram", m)
    return text, markup


# ---------------------------------------------------------------------------------------------
# the record, assembled by code, for the three kinds of suggestion about an email
# ---------------------------------------------------------------------------------------------

def test_an_email_asking_for_a_delivery_has_the_requested_send_mapped_to_its_held_call(a):
    person(a, "Dana Reyes", "dana@example.org", "club officer", [SITE_WRITE, SITE_READ])
    req = requested_send(a, "Dana Reyes <dana@example.org>")
    text, markup = deliver_card(a, req)
    fresh = a.store.get_request(req.id)
    rec = sr.stored(fresh)
    assert rec is not None and rec == sr.build(fresh, manager=a)          # kept on the request, as code made it
    assert sr.problems(rec, held(a, req)) == []
    assert [w["label"] for w in rec["writes"]] == ["Send on iMessage", "Send", "Draft"]
    send, reply, draft = rec["writes"]
    child = fresh.status["prepare"][readycard.CARRIES][0]
    # The requested delivery: the exact held call, as data, with whom, the channel and the files by name.
    assert send["tool"] == outcomes.SEND_TOOL and send["arguments"] == child["args"] and send["request"] == child["id"]
    assert send["to"] == "you" and send["channel"] == "iMessage" and send["items"] == NAMES.split(", ")
    assert send["fingerprint"] == sendpress.fingerprint(child["tool"], child["args"])
    assert send["does"][0].startswith("Send to you on iMessage") and send["press"] == f"ask:{child['id']}:yes"
    # The reply's Send and Draft are two writes on the one held reply call.
    c = fresh.status["confirm"]
    assert reply["fingerprint"] == draft["fingerprint"] == sendpress.fingerprint(c["tool"], c["args"])
    assert rec["response"]["subject"] and rec["work"] is True and rec["not_prepared"] == ""
    assert rec["source"]["confirmed"] is True and rec["source"]["from"]
    # The card is laid out from the record alone, and it is the card he got.
    assert cardspec.email_card(rec, "telegram", req=fresh) == rendered(a, req)
    assert text == rendered(a, req)[0] and markup == rendered(a, req)[1]
    assert cardspec.validate("email ready", text, markup, [], record=rec, held=held(a, req)) == []
    # No identifier in anything he reads; the held call's arguments are data only.
    assert "bm-" not in visible(text) and "fall-interviews/" not in visible(text)


def test_a_site_change_carries_what_it_changes_from_and_to(m):
    req = site_card(m, DOING)
    req = finish(m, req)
    rec = readycard.suggestion(req, manager=m)
    assert sr.problems(rec, held(m, req)) == []
    change, send, draft = rec["writes"]
    assert (change["label"], send["label"], draft["label"]) == ("Update member", "Send", "Draft")
    assert change["tool"] == SITE_TOOL and change["arguments"] == CLUB_ARGS
    assert change["changes"] == [{"what": "Dana Reyes's position on the club site", "from": "Co-President",
                                  "to": "Grand Admiral"}]
    assert "Dana Reyes's position on the club site: Co-President → Grand Admiral" in change["does"]
    assert change["why"] == "The change Dana asked for."
    assert send["does"] == [] and draft["does"] == []
    text, markup = card(m, req)
    will = next(lines for _h, lines, reply in cardspec.blocks_of(text) if not reply)
    assert will == cardspec.write_lines(change["does"])       # each line labelled (What:, then its own)
    assert cardspec.validate("email ready", text, markup, [], record=rec, held=held(m, req)) == []


def plain_reply(m, monkeypatch):
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    return finish(m, req)


def test_a_plain_reply_is_its_response_and_its_send_and_draft(held_reply, monkeypatch):
    req = plain_reply(held_reply, monkeypatch)
    rec = readycard.suggestion(req, manager=held_reply)
    assert sr.problems(rec, held(held_reply, req)) == []
    assert rec["work"] is False and rec["not_prepared"] == ""
    assert [(w["label"], w["kind"]) for w in rec["writes"]] == [("Send", "send"), ("Draft", "draft")]
    assert rec["response"]["subject"] == "Re: Club" and rec["response"]["from"] == [["", ACCOUNT]]
    assert rec["original"]["email"]["subject"] == ROW["subject"] and rec["did"] == READY["plan"]
    assert sr.card_data(rec)["will_do"] == []
    text, markup = card(held_reply, req)
    assert cardspec.WILL_DO not in visible(text) and labels(markup) == ["Send", "Draft", "Edit", "Skip"]


# ---------------------------------------------------------------------------------------------
# one to one: every write the record names is held, every held call is named
# ---------------------------------------------------------------------------------------------

def test_the_record_names_no_write_that_is_not_held_and_leaves_out_no_held_call(held_reply, monkeypatch):
    req = plain_reply(held_reply, monkeypatch)
    rec = readycard.suggestion(req, manager=held_reply)
    calls = held(held_reply, req)
    extra = {**copy.deepcopy(rec["writes"][0]), "label": "Post", "kind": "post", "tool": "mcp__example-site__post_note",
             "arguments": {"text": "Hello"}, "does": ["Post a note on the club site"]}
    extra["fingerprint"] = sr.fingerprint(extra["tool"], extra["arguments"])
    named = sr.problems({**rec, "writes": rec["writes"] + [extra]}, calls)
    assert any(sr.rule("not held", n=3, label="Post") == p for p in named), named
    left = sr.problems({**rec, "writes": []}, calls)
    assert any(p.startswith("a held call with no write in the record") for p in left), left
    # A changed call is not the held one: its fingerprint no longer matches what is held.
    changed = copy.deepcopy(rec)
    changed["writes"][0]["arguments"]["body"] = "Something else entirely, sent instead."
    changed["writes"][0]["fingerprint"] = sr.fingerprint(changed["writes"][0]["tool"], changed["writes"][0]["arguments"])
    assert any("no call held for it" in p for p in sr.problems(changed, calls))


# ---------------------------------------------------------------------------------------------
# an asked action must come with its requested write: once more, then the line saying why
# ---------------------------------------------------------------------------------------------

RETRY = ("The item asks for change Riley Park's title on the club website from Captain to Commodore; no write for it "
         "was requested.")


def reply_only_run(m, req, status):
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, m.store.get_request(req.id), SEND, dict(HELD, body=LOOKING))[0] == "deny"
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), status))
    return m.store.get_request(req.id)


@pytest.fixture
def asked(held_reply, monkeypatch):
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    return held_reply, prepared(held_reply, response=dict(RESPONSE, body=LOOKING))


def test_an_item_that_asks_for_work_goes_again_once_told_what_is_missing(asked):
    m, req = asked
    again = reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}], "denied": []})
    assert again.state == "approved" and RETRY in again.prompt
    p = again.status["prepare"]
    assert p[sr.RETRIED] is True and "held" not in p and "confirm" not in again.status
    assert p["item"][replydraft.ITEM_KEY]["body"] == LOOKING           # it starts from the reply it made
    assert m.send_to_approver.await_count == 0                          # no card yet
    assert sr.retry_line(p) == ""                                       # once


def test_still_no_write_the_card_says_why_under_will_do(asked):
    m, req = asked
    reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}], "denied": []})
    m.store.set_state(req.id, "running")
    req = reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}], "denied": []})
    assert req.state == "pending"
    rec = sr.stored(req)
    assert rec["work"] is True and [w["kind"] for w in rec["writes"]] == ["send", "draft"]
    assert rec["not_prepared"] == "The work it asks for was not prepared: the run requested only the reply"
    assert sr.problems(rec, held(m, req)) == []
    text, markup = card(m, req)
    shown = visible(text)
    # The reply is the main write here (the header names it): its block first, then the line under "I would also".
    assert f"{cardspec.WILL_DO}\n{rec['not_prepared']}" in shown
    assert shown.index(cardspec.REPLY_HEADING) < shown.index(cardspec.WILL_DO)
    assert shown.count(rec["not_prepared"]) == 1                        # never also a note
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert cardspec.validate("email ready", text, markup, [], record=rec, held=held(m, req)) == []


def test_the_reason_is_the_runs_own_refusal(asked):
    m, req = asked
    reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}], "denied": []})
    m.store.set_state(req.id, "running")
    req = reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}],
                                  "denied": [{"tool": SITE, "reason": "scope"}]})
    line = sr.stored(req)["not_prepared"]
    assert line.startswith(sr.NOT_PREPARED_START) and " needs access to " in line
    assert sr.stored(req)["did"] and sr.problems(sr.stored(req), held(m, req)) == []


def test_work_the_checks_found_cannot_be_done_here_says_so_without_running_again(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="", response=dict(RESPONSE, body=LOOKING), work_not_done="no agent here can do it")
    req = reply_only_run(m, req, {"ok": True})
    assert req.state == "pending" and not req.status["prepare"].get(sr.RETRIED)
    rec = sr.stored(req)
    assert rec["not_prepared"] == "The work it asks for was not prepared: no agent here can do it"
    assert not any(n.startswith(sr.NOT_PREPARED_START) for n in rec["notes"])


def test_a_reply_only_card_for_an_item_that_asks_for_work_is_refused(asked):
    m, req = asked
    reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}]})
    m.store.set_state(req.id, "running")
    req = reply_only_run(m, req, {"ok": True, "requested": [{"tool": SEND}]})
    rec = sr.stored(req)
    text, markup = card(m, req)
    b0, b1 = telegram.BOLD
    bare = text.replace(f"{b0}{cardspec.WILL_DO}{b1}\n{rec['not_prepared']}\n\n", "")
    assert cardspec.WILL_DO not in visible(bare)
    problems = cardspec.validate("email ready", bare, markup, [], record=rec, held=held(m, req))
    assert cardspec.RECORD_RULES["reply only"] in problems
    assert cardspec.RECORD_RULES["not prepared not shown"] in problems
    # And a record that leaves the line out is refused by its own rules.
    assert sr.rule("not prepared missing") in sr.problems({**rec, "not_prepared": ""}, held(m, req))


# ---------------------------------------------------------------------------------------------
# the console's request view returns the record
# ---------------------------------------------------------------------------------------------

def test_the_console_request_view_returns_the_record(held_reply, monkeypatch):
    req = plain_reply(held_reply, monkeypatch)
    rows = asyncio.run(api.requests_view(held_reply, "pending"))
    row = next(r for r in rows if r["id"] == req.id)
    assert sr.is_record(row["suggestion"]) and row["suggestion"] == sr.stored(held_reply.store.get_request(req.id))
    assert [w["label"] for w in row["suggestion"]["writes"]] == ["Send", "Draft"]
    listed = next(r for r in api.requests(held_reply.store, "pending") if r["id"] == req.id)
    assert listed["suggestion"] == row["suggestion"]


# ---------------------------------------------------------------------------------------------
# the check: a row per rule, the record's and the card's against it
# ---------------------------------------------------------------------------------------------

SEND_ARGS = dict(HELD)
WORK = {"label": "Change member title", "kind": "run", "tool": SITE, "arguments": dict(SITE_ARGS), "to": "",
        "channel": "Example Site", "items": [], "why": "Riley asked today.",
        "changes": [{"what": "Riley Park's title on the club site", "from": "Captain", "to": "Commodore"}],
        "does": ["Change member title on Example Site", "Riley Park's title on the club site: Captain → Commodore"],
        "request": 8, "press": "ask:8:yes", "open": True, "fingerprint": ""}
REPLY = {"label": "Send", "kind": "send", "tool": SEND, "arguments": SEND_ARGS, "to": "Riley Park", "channel": "email",
         "items": [], "changes": [], "why": "", "does": [], "request": 7, "press": "ask:7:yes", "open": True,
         "fingerprint": ""}
NOT_PREPARED = "The work it asks for was not prepared: Change member title needs access to Example Site"


def record():
    work = {**copy.deepcopy(WORK), "fingerprint": sr.fingerprint(SITE, SITE_ARGS)}
    send = {**copy.deepcopy(REPLY), "fingerprint": sr.fingerprint(SEND, SEND_ARGS)}
    draft = {**copy.deepcopy(send), "label": "Draft", "kind": "draft", "press": "ask:7:draft"}
    return {"about": READY["header"], "card": "email ready", "request": 7, "open": True,
            "source": {"surface": "email", "from": "Riley Park", "confirmed": True, "when": "5:21 PM",
                       "line": READY["source"], "open": ""},
            "original": {"email": emailcard.message(frm=ROW["from"], to=ROW["to"], date=ROW["date"],
                                                    subject=ROW["subject"], body=ROW["body"]),
                         "missing": "", "earlier": []},
            "asked": "Change Riley Park's title on the club website from Captain to Commodore", "work": True,
            "did": list(READY["plan"]), "writes": [work, send, draft],
            "response": replydraft.as_message(RESPONSE, frm=ACCOUNT), "not_prepared": "", "done": [], "notes": []}


HELD_CALLS = [{"tool": SEND, "args": SEND_ARGS, "request": 7}, {"tool": SITE, "args": dict(SITE_ARGS), "request": 8}]
SEND_ONLY = HELD_CALLS[:1]


def _set(**kw):
    def go(r, h):
        r.update(kw)
        return r, h
    return go


def _write(n, **kw):
    def go(r, h):
        r["writes"][n].update(kw)
        return r, h
    return go


def _no_work(r, h):
    r["writes"] = r["writes"][1:]
    return r, SEND_ONLY


RECORD_BROKEN = {
    "not a record": lambda r, h: ("a card", h),
    "missing field": lambda r, h: ({k: v for k, v in r.items() if k != "about"}, h),
    "unknown field": _set(extra="anything"),
    "wrong type": _set(work="yes"),
    "about one line": _set(about="Riley Park's title\nchange"),
    "source line": lambda r, h: ({**r, "source": {**r["source"], "line": ""}}, h),
    "original": _set(original={"email": None, "missing": "", "earlier": []}),
    "no step": _set(did=[]),
    "notes max": _set(notes=["This mailbox allows no draft from here", "Left blank: the date",
                             "The records were not checked: drafted from the email alone"]),
    "note one line": _set(notes=["two\nlines"]),
    "identifier": _set(about="Ref 3f2b9c1e-7a44-4c1b-9d2e-55aa0c1b2d3e is ready"),
    "write field": lambda r, h: ({**r, "writes": [{k: v for k, v in r["writes"][0].items() if k != "to"}] +
                                  r["writes"][1:]}, h),
    "banned label": _write(0, label="Approve"),
    "fingerprint": _write(0, fingerprint="not its call"),
    "no does": _write(0, does=[]),
    "not held": lambda r, h: (r, SEND_ONLY),
    "held left out": lambda r, h: ({**r, "writes": r["writes"][1:], "not_prepared": NOT_PREPARED}, h),
    "twice": lambda r, h: ({**r, "writes": [r["writes"][0], copy.deepcopy(r["writes"][0])] + r["writes"][1:]}, h),
    "no response": _set(response=None),
    "bad response": lambda r, h: ({**r, "response": {**r["response"], "body": ""}}, h),
    "reply writes": lambda r, h: ({**r, "writes": r["writes"][:1]}, [HELD_CALLS[1]]),
    "not prepared missing": _no_work,
    "not prepared form": lambda r, h: (_no_work(r, h)[0] | {"not_prepared": "No reason given."}, SEND_ONLY),
    "not prepared extra": _set(not_prepared=NOT_PREPARED),
}


def test_a_whole_record_keeps_every_rule():
    assert sr.problems(record(), HELD_CALLS) == []
    assert set(RECORD_BROKEN) == set(sr.RULES)                       # a row per rule


@pytest.mark.parametrize("name", list(RECORD_BROKEN))
def test_the_record_check_names_each_rule(name):
    r, h = RECORD_BROKEN[name](record(), list(HELD_CALLS))
    template = sr.RULES[name].split("{", 1)[0]
    got = sr.problems(r, h)
    assert any(p.startswith(template) or template in p for p in got), (name, got)


def whole_card(rec=None, calls=HELD_CALLS):
    rec = rec or record()
    text, markup = cardspec.email_card(rec, "telegram")
    assert cardspec.validate("email ready", text, markup, [], record=rec, held=calls) == []
    return rec, text, markup


def no_work_card():
    rec = record()
    rec["writes"] = rec["writes"][1:]
    rec["not_prepared"] = NOT_PREPARED
    return whole_card(rec, SEND_ONLY)


def _buttons(markup, drop=(), add=()):
    return [[b for row in markup for b in row if b["text"] not in drop][:-2] + list(add) +
            [b for row in markup for b in row][-2:]]


CARD_BROKEN = {
    "no button": lambda: (lambda rec, t, mk: (rec, t, _buttons(mk, drop=("Change member title",)), HELD_CALLS))(
        *whole_card()),
    "extra button": lambda: (lambda rec, t, mk: (rec, t, _buttons(mk, add=[{"text": "Post",
                                                                            "callback_data": "ask:9:yes"}]),
                                                 HELD_CALLS))(*whole_card()),
    "no will do": lambda: (lambda rec, t, mk: (rec, t.replace(WORK["does"][0], "Change something else"), mk,
                                               HELD_CALLS))(*whole_card()),
    "not prepared not shown": lambda: (lambda rec, t, mk: (rec, t.replace(NOT_PREPARED, "Nothing to add here"), mk,
                                                           SEND_ONLY))(*no_work_card()),
    "reply only": lambda: (lambda rec, t, mk: (rec, t.replace(NOT_PREPARED, "Nothing to add here"), mk,
                                               SEND_ONLY))(*no_work_card()),
    "response not record": lambda: (lambda rec, t, mk: (rec, t.replace("Thanks for the note.", "Some other words."),
                                                        mk, HELD_CALLS))(*whole_card()),
    "record": lambda: (lambda rec, t, mk: ({**rec, "about": ""}, t, mk, HELD_CALLS))(*whole_card()),
}


def test_the_card_check_has_a_row_per_rule():
    assert set(CARD_BROKEN) == set(cardspec.RECORD_RULES)


@pytest.mark.parametrize("name", list(CARD_BROKEN))
def test_the_card_check_names_each_rule_against_its_record(name):
    rec, text, markup, calls = CARD_BROKEN[name]()
    template = cardspec.RECORD_RULES[name].split("{", 1)[0]
    got = cardspec.validate("email ready", text, markup, [], record=rec, held=calls)
    assert any(p.startswith(template) for p in got), (name, got)


def test_the_record_is_data_in_one_module_and_says_its_rules():
    assert set(sr.FIELDS) == {"about", "source", "original", "asked", "work", "did", "writes", "response",
                              "not_prepared", "blocked", "sender_line", "done", "notes", "open", "card", "request"}
    assert set(sr.WRITE_FIELDS) >= {"label", "tool", "arguments", "to", "channel", "items", "changes", "why"}
    assert sr.NOT_PREPARED.split("{", 1)[0] == replydraft.WORK_NOT_DONE.split("{", 1)[0]
    assert cardspec.NOT_PREPARED_START == sr.NOT_PREPARED_START.rstrip()
