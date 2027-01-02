"""The owner names a system he has, and his run reaches it (gate/ownernamed.py): in his first message,
in his answer to the run's question and in a follow-up while it runs. Nobody else's words and no group
widen anything, a write is never added this way, a run never asks him to sign in to something the bot
already has a connection for, and a run told to search one mailbox never searches another in its place.
Invented people and messages only."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import ownernamed, outcomes, permhook
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.gate.scopes import READ_SCOPES

from test_gate import approver_meta, make_manager, stranger_meta
from tests.quiet import until_quiet

MAILBOX_ASK = "find Avery Example's address in my marlow email"


class TreePicker:
    """A scope tree that picks only the calendar, as it did on the day this was written."""

    async def judge_scopes_tree(self, **kw):
        return {"scopes": ["calendar"], "probabilities": {}}

    async def judge_scopes(self, **kw):
        return {"scopes": ["calendar"], "probabilities": {}}


def _session(m, chat, meta, mode="imessage"):
    s = m.get(chat)
    s.mode, s.reply_meta = mode, dict(meta)
    return s


def _out():
    return RouterOutput(reply="", request=RouterRequest(prompt="send the invite", scopes=["web"], summary="Invite"))


# --- what his words name ---------------------------------------------------------------------------


def test_his_words_name_read_scopes_and_never_a_write():
    assert ownernamed.named_reads(MAILBOX_ASK) == ["marlow_email_read"]
    assert "marlow_calendar" in ownernamed.named_reads("is Tuesday free on my school calendar")
    sent = ownernamed.named_reads("send it from my brightpath email")
    assert "brightpath_google_write" not in sent and all(s in READ_SCOPES for s in sent)
    assert ownernamed.addable(["marlow_email_read", "email_send"]) == ["marlow_email_read"]


# --- first message ---------------------------------------------------------------------------------


def test_the_owner_naming_a_mailbox_in_his_first_message_gets_its_read_scope(tmp_path):
    m, _ = make_manager(tmp_path)
    m.task_picker = TreePicker()
    s = _session(m, "robin", approver_meta())
    out = _out()
    asyncio.run(s.jev_scopes(out, strict=True, said=MAILBOX_ASK))
    assert "calendar" in out.request.scopes and "marlow_email_read" in out.request.scopes


def test_someone_else_naming_it_gets_nothing(tmp_path):
    m, _ = make_manager(tmp_path)
    m.task_picker = TreePicker()
    s = _session(m, "c1", stranger_meta(), mode="email")
    out = _out()
    asyncio.run(s.jev_scopes(out, strict=True, said=MAILBOX_ASK))
    assert "marlow_email_read" not in out.request.scopes


def test_a_group_gets_nothing_even_from_the_owner(tmp_path):
    m, _ = make_manager(tmp_path)
    m.task_picker = TreePicker()
    s = _session(m, "robin", {**approver_meta(), "conversation_kind": "group", "group_title": "Study group"})
    out = _out()
    asyncio.run(s.jev_scopes(out, strict=True, said=MAILBOX_ASK))
    assert "marlow_email_read" not in out.request.scopes


def test_a_write_is_never_added_from_his_words(tmp_path):
    m, _ = make_manager(tmp_path)
    m.task_picker = TreePicker()
    s = _session(m, "robin", approver_meta())
    out = _out()
    asyncio.run(s.jev_scopes(out, strict=True, said="send an email to Avery from my brightpath email"))
    assert "email_send" not in out.request.scopes and "brightpath_google_write" not in out.request.scopes


# --- his answer to the run's question --------------------------------------------------------------


def _asking(m, chat_id=OWNER_THREAD, sender="+15550100001"):
    task = m.store.create_task("Invite")
    req = m.store.create_request(chat_id=chat_id, sender=sender, sender_name="Asker", mode="imessage",
                                 subject="", original_message="send Avery an invite for the 19th",
                                 summary="Invite", scopes=["calendar"], prompt="send the invite",
                                 state="pending", task_id=task["id"])
    m.store.set_state(req.id, "pending", status={"ok": False, "ask": {"question": "Avery's address?",
                                                                       "kind": "input"},
                                                  "deferred": {"kind": "ask", "id": "call-1", "session_id": ""}})
    return m.store.get_request(req.id)


def _answer(m, req, words):
    async def go():
        out = await m.decide_request(req.id, "answer", actor="Robin", note=words)
        await until_quiet()
        return out
    return asyncio.run(go())


def test_his_answer_naming_the_mailbox_adds_its_read_scope_to_that_run(tmp_path):
    m, _ = make_manager(tmp_path)
    seen = []
    plain_run = m.executor.run

    async def run(r, *a, **kw):
        seen.append((list(r.scopes), dict(r.status or {})))
        return await plain_run(r, *a, **kw)
    m.executor.run = run
    req = _asking(m)
    assert _answer(m, req, "search through my marlow email to find it")["ok"]
    assert "marlow_email_read" in m.store.get_request(req.id).scopes
    # Continued at once, holding the scope, and knowing which mailbox he meant.
    assert seen and "marlow_email_read" in seen[0][0]
    assert seen[0][1].get("owner_named_scopes") == ["marlow_email_read"]


def test_an_answer_on_someone_elses_request_adds_nothing(tmp_path):
    m, _ = make_manager(tmp_path)
    m.store.set_thread("imessage:person", "idle", mode="imessage", meta={"conversation_id": "person"})
    req = _asking(m, chat_id="imessage:person", sender="person")
    _answer(m, req, "search through my marlow email to find it")
    assert "marlow_email_read" not in m.store.get_request(req.id).scopes


def test_an_answer_in_a_group_adds_nothing(tmp_path):
    m, _ = make_manager(tmp_path)
    m.store.set_thread("imessage:grp", "idle", mode="imessage",
                       meta={"conversation_id": "grp", "conversation_kind": "group", "group_title": "Club"})
    req = _asking(m, chat_id="imessage:grp")
    m._asked_by_owner = lambda r: True          # his own words, but in a group
    _answer(m, req, "search through my marlow email to find it")
    assert "marlow_email_read" not in m.store.get_request(req.id).scopes


def test_an_answer_naming_a_write_adds_no_write(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _asking(m)
    _answer(m, req, "just send it from my brightpath email")
    assert "brightpath_google_write" not in m.store.get_request(req.id).scopes


# --- his follow-up while it runs -------------------------------------------------------------------


def _running(m, sender):
    task = m.store.create_task("Invite")
    req = m.store.create_request(chat_id="robin", sender=sender, sender_name="Asker", mode="imessage",
                                 subject="", original_message="send Avery an invite", summary="Invite",
                                 scopes=["calendar"], prompt="send the invite", state="running",
                                 task_id=task["id"])
    return req


class Steerable:
    def __init__(self):
        self.steers = []

    def steer(self, rid, text):
        self.steers.append((rid, text))
        return True


def test_his_follow_up_naming_the_mailbox_adds_it_to_the_running_request(tmp_path):
    m, _ = make_manager(tmp_path)
    m.executor = Steerable()
    s = _session(m, "robin", approver_meta())
    req = _running(m, s._sender())
    assert asyncio.run(s._steer_into_run(req, "look in my marlow email for it", "look in my marlow email for it",
                                         acknowledge=False))
    fresh = m.store.get_request(req.id)
    assert "marlow_email_read" in fresh.scopes and m.executor.steers
    assert ownernamed.added_during(req, fresh) == ["marlow_email_read"]


def test_a_follow_up_asking_for_a_write_is_not_added_and_queues(tmp_path):
    m, _ = make_manager(tmp_path)
    m.executor = Steerable()
    s = _session(m, "robin", approver_meta())
    req = _running(m, s._sender())
    assert not asyncio.run(s._steer_into_run(req, "send an email to Avery", "send an email to Avery",
                                             acknowledge=False))
    assert m.store.get_request(req.id).scopes == ["calendar"] and not m.executor.steers


def test_a_group_follow_up_adds_nothing(tmp_path):
    m, _ = make_manager(tmp_path)
    m.executor = Steerable()
    s = _session(m, "robin", {**approver_meta(), "conversation_kind": "group", "group_title": "Club"})
    req = _running(m, s._sender())
    asyncio.run(s._steer_into_run(req, "look in my marlow email", "look in my marlow email", acknowledge=False))
    assert "marlow_email_read" not in m.store.get_request(req.id).scopes


# --- never asking him to sign in to something the bot has ------------------------------------------


def _ask(question, monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    req = SimpleNamespace(id=7, status={}, scopes=["calendar"], original_message="", schedule_id=None)
    return permhook.decide(req, outcomes.ASK_TOOL, {"question": question, "kind": "input"}, [outcomes.ASK_TOOL],
                           from_owner=True, protected=[], manager=None, confirm_sends=False, owner_handle=None)


def test_a_question_asking_him_to_sign_in_to_a_connected_system_is_refused(monkeypatch):
    verdict, why, kind = _ask("Sign into Marlow email in a browser to let me search it, then tell me the time?",
                              monkeypatch)
    assert verdict == "deny" and kind == "ask"
    assert "already has a connection" in why and "request_access" in why and "marlow_email_read" in why


def test_a_system_with_no_connection_is_still_asked_about(monkeypatch):
    verdict, _, _ = _ask("Connect your Plinkboard account so I can read the board?", monkeypatch)
    assert verdict == "defer"
    verdict, _, _ = _ask("Which day works for Avery?", monkeypatch)
    assert verdict == "defer"
    verdict, _, _ = _ask("Which calendar should I connect this event to?", monkeypatch)
    assert verdict == "defer"


# --- never another mailbox in place of the one he named --------------------------------------------


def _call(tool, status=None, original="send Avery an invite", owner=True):
    req = SimpleNamespace(id=9, status=dict(status or {}), scopes=["calendar", "marlow_email_read",
                                                                      "brightpath_google_read"],
                          original_message=original, schedule_id=None, sender="x", chat_id="c")
    return permhook.decide(req, tool, {"query": "from:avery"}, [tool], from_owner=owner, protected=[],
                           manager=None, confirm_sends=False, owner_handle=None)


def _named(status=None, original="send Avery an invite"):
    return SimpleNamespace(id=9, status=dict(status or {}), original_message=original)


def test_the_mailbox_he_named_is_told_to_his_run_and_no_mailbox_is_ever_refused():
    # Until 2026-12-23 any other mailbox was refused: a read of his connections never is.
    named = {"owner_named_scopes": ["marlow_email_read"]}
    for tool in ("mcp__brightpath-google__search_gmail_messages", "mcp__marlow-drive__search_gmail_messages"):
        assert _call(tool, named)[0] == "allow"
        assert _call(tool, original=MAILBOX_ASK)[0] == "allow"
    assert "Look there first" in ownernamed.mailbox_line(_named(named))
    assert ownernamed.mailbox_line(_named(original=MAILBOX_ASK)) and ownernamed.mailbox_line(_named()) == ""


def test_with_no_mailbox_named_any_mailbox_may_be_searched():
    assert _call("mcp__brightpath-google__search_gmail_messages")[2] != "mailbox"
