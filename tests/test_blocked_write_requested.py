"""A hard write a suggested run cannot make is never refused in silence: it is requested with its exact call
(gate/blockedwrites.py).

The owner, 2026-12-18: when the run fails to make a hard write, "it needs to telegram me for permission for the hard
write". His press only ever approves an EXACT call, the tool and its arguments shown on the card: nothing he did not
see rides on it. So, in work done first for an arriving item:

* a write tool the run can see but was not given is held with its exact call; his press carries out exactly that
  call once, and the run's access does not change;
* a connection the run cannot see is asked for with request_access and decided by code, with the one rule that
  decides which connections an email's run may be given (mailwork.may_add). Allowed: added for that request alone, no
  web, one more run, in which every hard write still waits for his press with its exact call; taken off however that
  run ends. Not allowed: one plain line on the card;
* what could not be prepared (an unconfirmed sender, the hold limit, a host tool) is said on the card in one line.

Everything is made up: people, addresses, the club site, mailboxes and their tools (the test registry's). Nothing is
sent anywhere: the channel and the tools are stubs."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (blockedwrites, cardspec, mailwork, permhook, prepare, readycard, replydraft, runguard,
                                suggestionrecord)
from inkbox_claude.gate import manager as manager_mod
from inkbox_claude.gate import scopes as scopes_mod
from tests.test_askcard import cards  # noqa: F401
from tests.test_card_spec import DRAFT, HELD, SEND, card, finish, labels
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_email_asks_act import DOING, SITE_READY, a, deliver_card, press  # noqa: F401
from tests.test_mail_work_scopes import (NO_WEB, OWNER_ADDR, SITE_READ_TOOL, SITE_TOOL, SITE_WRITE, TODAY,  # noqa
                                         held_by_run, m, person, run_tools, start)
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

SITE_ARGS = {"id": "bm-7", "position": "Grand Admiral"}
SITE_DELETE = "mcp__lakeside-admin__lakeside_delete_board_member"
SITE_CREATE = "mcp__lakeside-admin__lakeside_create_member"
ACTION = "Change Dana Reyes's position on the club site from Co-President to Grand Admiral"
ASK = {"access": [SITE_WRITE], "why": "Change Dana Reyes's position on the club site to Grand Admiral."}
MAILBOX_WRITE = "brightpath_google_write"
OUT_OF_OFFICE = "mcp__brightpath-google__manage_out_of_office"
FILTER = "mcp__brightpath-google__manage_gmail_filter"
DRIVE_ACCESS = "mcp__brightpath-google__manage_drive_access"
SMS = "mcp__inkbox__inkbox_send_sms"
LI_DELETE = "mcp__lakeside-linkedin__li_delete_post"
OWNER_ONLY_TOOL = "mcp__dropbox__create_file"


def visible(text):
    return telegram.visible(text)


def site_request(m, sender="Dana Reyes <dana@example.org>", *, action=ACTION, role_scopes=("calendar",)):
    """Dana's email asking for a title change. She is on record (role "scheduler"); her role does not carry the site,
    so the run is not given its tools."""
    person(m, "Dana Reyes", "dana@example.org", "scheduler", list(role_scopes))
    if SITE_WRITE in role_scopes:
        m.task_picker.scopes = []                # the work's decision named nothing more when it was prepared
    req = start(m, sender, action=action, task="Reply to Dana Reyes about the title change.")
    assert SITE_TOOL not in run_tools(req)
    p = dict(m.store.get_request(req.id).status["prepare"])
    p["item"] = {**p["item"], replydraft.ITEM_KEY: {"to": ["Dana Reyes <dana@example.org>"], "cc": [],
                                                   "subject": "Re: Club", "body": DOING}}
    p[suggestionrecord.RETRIED] = True            # its one go again for a missing write is already spent
    m.store.put_status(req.id, "prepare", p)
    assert m.store.note_prepared_why(req.id, "The change Dana asked for.", ready=SITE_READY)
    return m.store.get_request(req.id)


def prepared_of(m, rid):
    return (m.store.get_request(rid).status or {}).get("prepare") or {}


def will_do(text):
    """The lines of the card's writes that are not the reply (the main one first: the header names it)."""
    return "\n".join(ln for _h, lines, reply in cardspec.blocks_of(text) if not reply for ln in lines)


def run_call(m, req, tool, args):
    fresh = m.store.get_request(req.id)
    return check(m, fresh, tool, dict(args), allowed=run_tools(fresh))


def held_exactly(m, req, tool, args):
    """The call was held for his press with exactly these arguments (never carried out)."""
    holds = prepare.holds_of(prepared_of(m, req.id))
    return any(h.get("tool") == tool and h.get("args") == args for h in holds)


# ---------------------------------------------------------------------------------------------
# a write tool the run can see but was not given: held with its exact call
# ---------------------------------------------------------------------------------------------

def test_a_site_write_outside_the_runs_access_is_held_and_one_press_does_exactly_that_call(a):
    req = site_request(a)
    got = held_by_run(a, req, SITE_TOOL, SITE_ARGS)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX) and got[2] == "prepare_outside"
    held = prepared_of(a, req.id)["held"]
    assert held["tool"] == SITE_TOOL and held[blockedwrites.RUN_ACCESS] == blockedwrites.OUTSIDE
    assert a.store.get_request(req.id).scopes == TODAY                 # the run's access is not widened
    req = finish(a, req)
    text, markup = deliver_card(a, req)
    assert labels(markup) == ["Update member", "Send", "Draft", "Edit", "Skip"]
    assert "Dana Reyes's position on the club site: Co-President → Grand Admiral" in will_do(text)
    assert cardspec.validate("email ready", text, markup, []) == []
    a.caller.perform.assert_not_awaited()                             # nothing carried out before his press
    child = req.status["prepare"][readycard.CARRIES][0]["id"]
    assert press(a, child, "yes", text)["result"] == "approved"
    a.caller.perform.assert_awaited_once_with(SITE_TOOL, SITE_ARGS)   # exactly that call, once
    assert press(a, child, "yes", text)["result"] != "approved"
    a.caller.perform.assert_awaited_once()                            # never twice
    for rid in (req.id, child):
        assert SITE_WRITE not in (a.store.get_request(rid).scopes or [])


@pytest.mark.parametrize("tool,args", [
    (SITE_TOOL, {"id": "bm-1", "position": "Treasurer"}),               # another target
    (SITE_DELETE, {"id": "bm-7"}),                                       # another kind on the same connection
    (SITE_CREATE, {"name": "Someone Else"}),                             # another tool of the same kind
    (OUT_OF_OFFICE, {"action": "enable", "body": "Away"}),               # another connection
])
def test_after_his_press_of_one_exact_call_nothing_else_is_carried_out(a, tool, args):
    req = site_request(a)
    assert held_by_run(a, req, SITE_TOOL, SITE_ARGS)[2] == "prepare_outside"
    req = finish(a, req)
    text, _markup = deliver_card(a, req)
    child = req.status["prepare"][readycard.CARRIES][0]["id"]
    assert press(a, child, "yes", text)["result"] == "approved"
    a.store.set_state(req.id, "running")
    got = run_call(a, req, tool, args)
    assert got[0] != "allow"
    a.caller.perform.assert_awaited_once_with(SITE_TOOL, SITE_ARGS)


def test_a_changed_call_is_not_the_one_he_pressed(a):
    req = site_request(a)
    assert held_by_run(a, req, SITE_TOOL, SITE_ARGS)[2] == "prepare_outside"
    req = finish(a, req)
    text, _markup = deliver_card(a, req)
    child = req.status["prepare"][readycard.CARRIES][0]["id"]
    status = dict(a.store.get_request(child).status)
    status["confirm"] = {**status["confirm"], "args": {"id": "bm-1", "position": "Treasurer"}}
    a.store.set_state(child, "pending", status=status)
    press(a, child, "yes", text)
    a.caller.perform.assert_not_awaited()                           # the card showed another call
    assert a.store.get_request(child).state == "failed"


def test_an_email_send_outside_the_runs_access_is_held_with_its_exact_call_for_send(m):
    req = site_request(m)
    got = check(m, (lambda r: (m.store.set_state(r.id, "running"), m.store.get_request(r.id))[1])(req), SEND,
                dict(HELD), allowed=run_tools(req) - {SEND, DRAFT})
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX) and got[2] == "prepare_outside"
    assert held_exactly(m, req, SEND, HELD)
    m.caller.perform.assert_not_awaited()


def test_from_an_unconfirmed_sender_nothing_outside_is_held_and_the_card_says_why(m):
    req = site_request(m, "Dana Reyes <dana.reyes@example.com>")           # her name, not her address on record
    assert req.scopes == NO_WEB
    got = held_by_run(m, req, SITE_TOOL, SITE_ARGS)
    assert got[0] == "deny" and got[2] == "not_prepared" and blockedwrites.WHY_SENDER in got[1]
    assert not prepared_of(m, req.id).get("held")
    [row] = blockedwrites.not_prepared(m.store.get_request(req.id))
    assert row["why"] == blockedwrites.WHY_SENDER and row["tool"] == SITE_TOOL
    assert m.store.note_prepared_why(req.id, "Dana asked today.", ready=SITE_READY)
    assert held_by_run(m, req, SEND, HELD)[0] == "deny"                   # the reply, inside the run's access
    req = finish(m, req)
    text, markup = card(m, req)
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]          # no button reaches the site
    shown = visible(text)
    assert ("One more change was not prepared (the sender could not be confirmed): Update a member on the Lakeside "
            "website admin") in shown
    assert "Note: " + mailwork.SENDER_UNKNOWN in shown.split("\n")
    assert cardspec.validate("email ready", text, markup, [], unconfirmed=True) == []
    m.caller.perform.assert_not_awaited()


def test_a_read_outside_the_runs_access_is_refused_as_today(m):
    req = site_request(m)
    got = held_by_run(m, req, SITE_READ_TOOL, {})
    assert got == ("deny", "That tool is outside this prepared task's scope. End with nothing_to_send.", "scope")
    assert not prepared_of(m, req.id).get("held") and not blockedwrites.not_prepared(m.store.get_request(req.id))


def test_a_refused_or_owner_only_connection_is_not_held(m):
    req = site_request(m)
    status = dict(m.store.get_request(req.id).status)
    status["access_refused"] = [SITE_WRITE]
    m.store.set_state(req.id, "running", status=status)
    got = held_by_run(m, req, SITE_TOOL, SITE_ARGS)
    assert got[2] == "not_prepared" and blockedwrites.WHY_REFUSED in got[1]
    other = held_by_run(m, req, OWNER_ONLY_TOOL, {"path": "/notes.txt", "content": "x"})
    assert other[2] == "not_prepared" and blockedwrites.WHY_NO_ACCESS in other[1]
    assert not prepared_of(m, req.id).get("held")


def test_the_hold_limit_is_said_on_the_card_and_not_raised(m, monkeypatch):
    monkeypatch.setattr(prepare, "max_holds", lambda p: 1)          # an item that may hold one write
    req = site_request(m, action="")
    assert held_by_run(m, req, SEND, HELD)[0] == "deny"
    got = held_by_run(m, req, SITE_TOOL, SITE_ARGS)
    assert got[0] == "deny" and got[2] == "not_prepared"
    assert [r["why"] for r in blockedwrites.not_prepared(m.store.get_request(req.id))] == [blockedwrites.WHY_LIMIT]
    req = finish(m, req)
    text, markup = card(m, req)
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert ("One more change was not prepared (this item already holds the most changes it may): Update a member "
            "on the Lakeside website admin") in will_do(text)
    assert cardspec.validate("email ready", text, markup, []) == []


def test_a_host_tool_is_never_held_but_never_silent(m):
    req = site_request(m)
    got = held_by_run(m, req, "mcp__host__change_code", {"repo": "club/site", "brief": "Add a page"})
    assert got[0] == "deny" and got[1].startswith("Prepared work cannot")
    assert [r["why"] for r in blockedwrites.not_prepared(m.store.get_request(req.id))] == [
        blockedwrites.WHY_NOT_CARDED]
    assert not prepared_of(m, req.id).get("held")


def test_an_unconfirmed_senders_card_that_requests_a_write_must_say_so(m):
    req = site_request(m, "Pat Doe <pat@example.com>")
    assert held_by_run(m, req, SEND, HELD)[0] == "deny"
    req = finish(m, req)
    text, markup = card(m, req)
    assert cardspec.validate("email ready", text, markup, [], unconfirmed=True) == []
    cut = text.replace("Note: " + mailwork.SENDER_UNKNOWN, "")
    assert any("unconfirmed" in p for p in cardspec.validate("email ready", cut, markup, [], unconfirmed=True))
    sent, _buttons, _files = cardspec.checked(m, m.store.get_request(req.id), cut, markup, [])
    assert "Note: " + mailwork.SENDER_UNKNOWN in visible(sent).split("\n")


def test_a_confirmed_senders_card_has_no_such_line(m):
    req = site_request(m)
    assert held_by_run(m, req, SITE_TOOL, SITE_ARGS)[0] == "deny"
    req = finish(m, req)
    text, _markup = card(m, req)
    assert mailwork.SENDER_UNKNOWN not in visible(text)


# ---------------------------------------------------------------------------------------------
# a chat item: no channel identity in code, so it is unconfirmed
# ---------------------------------------------------------------------------------------------

def chat_request(m, source="telegram", key="4471:900"):
    """A message in his own chat account's feed from someone not on record: its sender is only a name in its words.
    `source`: any other feed source, the item otherwise the same."""
    task_id = m.store.create_task("Prepared actions", [])["id"]
    item = {"key": key, "title": "Dana Reyes: can you change my title on the club site to Grand Admiral?",
            "when": "2026-12-18T22:21:00+00:00"}
    req, why = m.store.create_prepared_request(
        source=source, item=item, task="Change Dana's title on the club site.", kind="other", prompt="Do it.",
        scopes=list(TODAY), task_id=task_id, limit=10 ** 6,
        prepare_extra={"arrive": {"ref": f"{source}:{key}", "offer": {}, "direct": True}})
    assert req is not None, why
    m.store.set_state(req.id, "running")
    return m.store.get_request(req.id)


def test_a_chat_item_from_someone_not_on_record_gets_nothing_outside_and_the_line(m):
    req = chat_request(m)
    assert not blockedwrites.sender_confirmed(req) and blockedwrites.unconfirmed(req)
    got = check(m, req, SITE_TOOL, dict(SITE_ARGS), allowed=run_tools(req))
    assert got[2] == "not_prepared" and blockedwrites.WHY_SENDER in got[1]
    asked = check(m, m.store.get_request(req.id), blockedwrites.ACCESS_TOOL, dict(ASK), allowed=run_tools(req))
    assert asked[2] == "not_prepared"
    fresh = m.store.get_request(req.id)
    assert SITE_WRITE not in fresh.scopes and not prepared_of(m, req.id).get(blockedwrites.ACCESS)
    lines = blockedwrites.card_lines(fresh, True)
    assert lines[0] == mailwork.SENDER_UNKNOWN and len(lines) == 3      # the sender line, then both not prepared
    assert mailwork.SENDER_UNKNOWN in readycard.card_notes(fresh, {"tool": "mcp__host__telegram_send",
                                                                   "args": {"chat": "4471", "text": "Done."}})


@pytest.mark.parametrize("source", ["coursework", "coolify_issues", "meetings", "crm_tasks", prepare.GOAL_SOURCE])
def test_an_item_made_by_his_own_systems_has_no_sender_line_holds_outside_writes_and_adds_no_connection(m, source):
    req = chat_request(m, source=source, key=f"{source}-item-1")
    assert not blockedwrites.authored_by_person(req) and not blockedwrites.unconfirmed(req)
    got = check(m, req, SITE_TOOL, dict(SITE_ARGS), allowed=run_tools(req))
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX) and got[2] == "prepare_outside"
    assert held_exactly(m, req, SITE_TOOL, SITE_ARGS)
    asked = check(m, m.store.get_request(req.id), blockedwrites.ACCESS_TOOL, dict(ASK), allowed=run_tools(req))
    assert asked[2] == "not_prepared" and blockedwrites.WHY_NO_ACCESS in asked[1]
    fresh = m.store.get_request(req.id)
    assert SITE_WRITE not in fresh.scopes and not prepared_of(m, req.id).get(blockedwrites.ACCESS)
    lines = blockedwrites.card_lines(fresh, True)
    assert mailwork.SENDER_UNKNOWN not in lines and len(lines) == 1          # only the access that was not added
    m.caller.perform.assert_not_awaited()


def test_a_source_in_neither_set_counts_as_a_person_and_is_unconfirmed(m):
    req = chat_request(m, source="some_new_feed", key="new-1")
    assert blockedwrites.authored_by_person(req) and blockedwrites.unconfirmed(req)
    got = check(m, req, SITE_TOOL, dict(SITE_ARGS), allowed=run_tools(req))
    assert got[2] == "not_prepared" and blockedwrites.WHY_SENDER in got[1]
    assert blockedwrites.card_lines(m.store.get_request(req.id), True)[0] == mailwork.SENDER_UNKNOWN


def test_every_known_source_is_in_exactly_one_set():
    from inkbox_claude.gate import feedspecs
    known = {row[0] for row in feedspecs.catalog()} | set(prepare.MAIL_SOURCES) | set(prepare.CHAT_SOURCES) | {
        prepare.GOAL_SOURCE, prepare.HANDOFF_SOURCE, prepare.DEAL_TASKS_SOURCE}
    person, own = set(prepare.PERSON_SOURCES), set(prepare.OWN_SYSTEM_SOURCES)
    assert not person & own, person & own
    assert known - person - own == set(), f"a source in neither set: {sorted(known - person - own)}"


def test_a_ready_card_requesting_a_write_for_an_unconfirmed_item_must_say_so():
    text = "*Title change is ready*\n\nSend to Dana: done."
    buttons = [[{"text": "Send", "callback_data": "ask:1:yes"}, {"text": "Skip", "callback_data": "ask:1:no"}]]
    assert any("unconfirmed" in p for p in cardspec.validate("ready", text, buttons, [], unconfirmed=True))
    assert not any("unconfirmed" in p for p in cardspec.validate("ready", text + "\n\n" + mailwork.SENDER_UNKNOWN,
                                                                 buttons, [], unconfirmed=True))


# ---------------------------------------------------------------------------------------------
# a connection the run cannot see: decided by code with the one rule, never a button
# ---------------------------------------------------------------------------------------------

def ask_and_continue(m, req, scope, why="Do the work the email asks for."):
    """The run asks for one connection; code grants it; the run ends and the work runs once more with it. Returns
    the request as that continued run sees it."""
    got = held_by_run(m, req, blockedwrites.ACCESS_TOOL, {"access": [scope], "why": why})
    assert got[0] == "deny" and got[2] == "access_granted", got
    assert not prepared_of(m, req.id).get("held")                    # nothing on the card for it
    m.execute.reset_mock()
    req = finish(m, req)
    assert req.state == "approved" and scope in req.scopes
    assert "Code added" in req.prompt and "No web in this run" in req.prompt
    blockedwrites.run_started(m, req)                                 # the continued run begins
    m.store.set_state(req.id, "running")
    return m.store.get_request(req.id)


def test_a_person_outside_their_role_gets_no_connection_and_the_plain_line(m):
    req = site_request(m)                                             # her role: calendar only
    got = held_by_run(m, req, blockedwrites.ACCESS_TOOL, dict(ASK))
    assert got[0] == "deny" and got[2] == "not_prepared" and blockedwrites.WHY_NO_ACCESS in got[1]
    fresh = m.store.get_request(req.id)
    assert SITE_WRITE not in fresh.scopes and not prepared_of(m, req.id).get(blockedwrites.ACCESS)
    assert held_by_run(m, req, SEND, HELD)[0] == "deny"
    req = finish(m, req)
    text, markup = card(m, req)
    assert ("One more change was not prepared (the sender has no access to that connection): access to edit the "
            "Lakeside website to change Dana Reyes's position on the club site to Grand Admiral") in will_do(text)
    assert cardspec.validate("email ready", text, markup, []) == []


def test_a_person_within_their_role_gets_the_connection_and_every_write_still_waits(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    assert SITE_WRITE not in req.scopes                               # not named for the work when it was prepared
    run = ask_and_continue(m, req, SITE_WRITE)
    got = run_call(m, run, SITE_TOOL, SITE_ARGS)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX) and held_exactly(m, run, SITE_TOOL, SITE_ARGS)
    m.caller.perform.assert_not_awaited()


def test_a_second_ask_in_the_same_item_is_not_granted(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    run = ask_and_continue(m, req, SITE_WRITE)
    again = run_call(m, run, blockedwrites.ACCESS_TOOL, {"access": ["calendar"], "why": "Add the meeting."})
    assert again[2] == "not_prepared" and blockedwrites.WHY_ONCE in again[1]


def test_the_owners_own_email_may_get_a_connection_but_nothing_passes_without_his_press(m):
    for scope in (MAILBOX_WRITE, "sms_send", "lakeside_linkedin_post"):
        req = start(m, f"Alex Gray <{OWNER_ADDR}>", action="Handle the club's messages", task="Handle it.")
        run = ask_and_continue(m, req, scope)
        writes = [t for t in scopes_mod.SCOPES[scope]["tools"] if blockedwrites.hard_write(t, {})]
        assert writes
        from inkbox_claude.gate import toolclass
        args = {"to": "+15550100999", "body": "anything", "action": "enable"}
        for tool in writes:
            got = run_call(m, run, tool, args)
            c = toolclass.class_of(tool, args)
            if c.write and c.sure:
                # A write the table is sure stays in his own workspace (a draft, a table's rows): a suggested
                # work-first run makes it (gate/toolclass.py). Nothing else passes without his press.
                assert got[0] == "allow", (scope, tool, got)
            else:
                assert got[0] != "allow", (scope, tool, got)
        m.caller.perform.assert_not_awaited()


@pytest.mark.parametrize("scope,tool,args", [
    (MAILBOX_WRITE, OUT_OF_OFFICE, {"action": "enable", "body": "Away; see https://example.com/x"}),
    (MAILBOX_WRITE, FILTER, {"action": "create", "criteria": {"from": "*"}, "forward": "someone@example.com"}),
    (MAILBOX_WRITE, DRIVE_ACCESS, {"file_id": "f-1", "share_with": "someone@example.com", "role": "writer"}),
    ("sms_send", SMS, {"to": "+15550100999", "body": "Room 4"}),
    ("lakeside_linkedin_post", LI_DELETE, {"post_id": "urn:li:share:1"}),
])
def test_a_message_or_share_with_no_press_waits_with_its_exact_call(m, scope, tool, args):
    req = start(m, f"Alex Gray <{OWNER_ADDR}>", action="Handle the club's messages", task="Handle it.")
    run = ask_and_continue(m, req, scope)
    got = run_call(m, run, tool, args)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX)
    assert held_exactly(m, run, tool, args)
    m.caller.perform.assert_not_awaited()


def test_the_continued_run_has_no_web(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    assert "web" in req.scopes
    run = ask_and_continue(m, req, SITE_WRITE)
    assert mailwork.no_web(run) and "web" not in run.scopes
    tools = run_tools(run)
    assert SITE_TOOL in tools and not any(t in ("WebSearch", "WebFetch") or "playwright" in t for t in tools)


def test_the_web_is_never_granted(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    status = dict(m.store.get_request(req.id).status)
    m.store.set_scopes(req.id, [s for s in req.scopes if s != "web"])
    m.store.set_state(req.id, "running", status=status)
    got = held_by_run(m, req, blockedwrites.ACCESS_TOOL, {"access": ["web"], "why": "Look it up."})
    assert got[2] in ("not_prepared", "access") and "web" not in m.store.get_request(req.id).scopes


def _execute(m, req, body):
    """manager.execute with its run replaced by `body`, the rest as it is."""
    m._run_tasks = {}
    m._last_steer_at = {}
    m._prepare_run_session = lambda *a, **k: None
    m._is_owner_request = lambda r: False
    m._asked_by_owner = lambda r: False
    m.close_waiting_it_answered = AsyncMock()
    m._execute = body
    return asyncio.run(manager_mod.GateSessionManager.execute(m, req, notify=False))


def test_the_connection_comes_off_when_the_continued_run_ends_normally(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    run = ask_and_continue(m, req, SITE_WRITE)
    blockedwrites.run_ended(m, run)
    assert SITE_WRITE not in m.store.get_request(run.id).scopes


def test_the_connection_comes_off_after_an_error_in_the_continued_run(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    held_by_run(m, req, blockedwrites.ACCESS_TOOL, dict(ASK))
    req = finish(m, req)
    assert SITE_WRITE in req.scopes

    async def boom(*a, **k):
        assert SITE_WRITE in m.store.get_request(req.id).scopes      # loaded while it runs
        raise RuntimeError("the run broke")
    with pytest.raises(RuntimeError):
        _execute(m, req, boom)
    assert SITE_WRITE not in m.store.get_request(req.id).scopes


def test_the_connection_comes_off_when_he_stops_it(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    held_by_run(m, req, blockedwrites.ACCESS_TOOL, dict(ASK))
    req = finish(m, req)

    async def stopped(*a, **k):
        runguard.cancel(req.id)                                       # his Stop while it runs
        return ""
    try:
        _execute(m, req, stopped)
        assert SITE_WRITE not in m.store.get_request(req.id).scopes
    finally:
        runguard.reset()


def test_the_connection_comes_off_when_he_stops_it_before_it_starts(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    held_by_run(m, req, blockedwrites.ACCESS_TOOL, dict(ASK))
    req = finish(m, req)
    runguard.cancel(req.id)
    try:
        _execute(m, req, AsyncMock(side_effect=AssertionError("never runs")))
        assert SITE_WRITE not in m.store.get_request(req.id).scopes
    finally:
        runguard.reset()


def test_a_newer_message_queued_during_the_continued_run_is_still_prepared(m):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    run = ask_and_continue(m, req, SITE_WRITE)
    item = {**prepared_of(m, run.id)["item"], "gist": "Also make it Commodore instead."}
    assert m.store.queue_prepared_fold(run.id, item, "Change her title to Commodore.")
    again = finish(m, run)
    assert "New messages arrived in this conversation" in again.prompt
    assert prepared_of(m, again.id)["task"] == "Change her title to Commodore."


def test_a_replayed_card_takes_no_added_connection_or_not_prepared_rows(m, monkeypatch):
    req = site_request(m, role_scopes=("calendar", SITE_WRITE))
    blockedwrites.note_not_prepared(m, req, "mcp__host__change_code", {"brief": "x"}, blockedwrites.WHY_NOT_CARDED)
    run = ask_and_continue(m, req, SITE_WRITE)
    assert held_by_run(m, run, SEND, HELD)[0] == "deny"
    old = finish(m, run)                         # its card, made while the added connection is still on it
    assert old.state == "pending" and SITE_WRITE in old.scopes
    m.card_outcome = AsyncMock()
    item = {**prepared_of(m, old.id)["item"], "key": prepared_of(m, old.id)["item"]["key"] + "-later"}
    new_id = asyncio.run(readycard.replay_card(m, m.store.get_request(old.id), "mail", item, ref="mail:again"))
    assert new_id
    new = m.store.get_request(int(new_id))
    p = (new.status or {}).get("prepare") or {}
    assert SITE_WRITE not in new.scopes
    assert not p.get(blockedwrites.NOT_PREPARED_KEY) and not p.get(blockedwrites.ACCESS)


# ---------------------------------------------------------------------------------------------
# every other kind of run is as it was
# ---------------------------------------------------------------------------------------------

def _plain_prepared(feed_source, *, planning=False):
    item = {"key": "goal:1", "title": "Weekly check", "planning": planning}
    return SimpleNamespace(id=9001, chat_id="x", scopes=[], status={"feed_source": feed_source,
                                                                     "prepare": {"item": item, "kind": "other"}},
                           schedule_id=None, sender="", original_message="")


@pytest.mark.parametrize("planning", [False, True])
def test_goal_checks_and_planning_runs_are_unchanged(planning):
    req = _plain_prepared(prepare.GOAL_SOURCE, planning=planning)
    out = permhook.decide(req, SITE_TOOL, dict(SITE_ARGS), set(), from_owner=True, protected=[], manager=None,
                          confirm_sends=True, owner_handle=lambda *a: False)
    assert out == ("deny", "That tool is outside this prepared task's scope. End with nothing_to_send.", "scope")
    asked = permhook.decide(req, blockedwrites.ACCESS_TOOL, dict(ASK), {blockedwrites.ACCESS_TOOL},
                            from_owner=True, protected=[], manager=None, confirm_sends=True,
                            owner_handle=lambda *a: False)
    assert asked[0] == "deny" and asked[1].startswith("Prepared work cannot ask questions, request access")


def test_the_runs_record_lists_requested_writes_with_their_access_not_as_refusals():
    src = Path(permhook.__file__).with_name("executor.py").read_text(encoding="utf-8")
    assert "blockedwrites.REQUESTED_KINDS" in src and '"access": d["access"]' in src
    assert set(blockedwrites.REQUESTED_KINDS.values()) == {"inside", "outside"}


def test_no_described_approval_exists_anywhere():
    # His press approves only the exact call on the card: nothing in the gate lets a write through on a description.
    src = Path(blockedwrites.__file__).read_text(encoding="utf-8") + Path(permhook.__file__).read_text(encoding="utf-8")
    assert "carried_approval" not in src and '"allow", "", "carried' not in src
    assert Mock is not None
