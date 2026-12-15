"""The owner's request starts inside one of his workstreams (gate/workscope.py).

The owner (2026-12-15): his work is siloed by workstream. A request about a work contact was given every
mailbox he has (the club's, the school's and the work one) and write scopes nobody asked for. Now:

* a message about a work contact gets the work workstream's read scope and no other workstream's;
* a message about a club person gets the club's;
* an unclear message starts with one workstream, and reads another mid-run without a card;
* "read his email" carries no write scope, and "draft a reply" only that mailbox's;
* his words naming a second system add it;
* a retry of his own request runs without a new card;
* a request from someone else is exactly as before: their role's scopes only.

The scope judgment is the real one (TaskPicker.judge_scopes_tree) over a stand-in TypeSafe that answers the way
the live one did on the day: every mailbox about equally likely. Invented people, mailboxes and lines of work."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import taskpick, workscope, workstreams
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.gate.scopes import BLATBOT_ADMIN_SCOPE, READ_SCOPES

from test_gate import approver_meta, make_manager, stranger_meta

RULES = """
fallback: Personal
streams:
  - name: Cobalt
    words: [cobalt, dugout]
    systems: [cobalt_google, cobalt_crm]
  - name: Lakeside
    words: [lakeside, club fest]
    systems: [lakeside_workspace, lakeside_calendar]
  - name: Marlow
    words: [marlow, homework]
    systems: [robin_marlow, hvc_brightspace]
  - name: Personal
    words: [gym]
"""

CLUB = {"lakeside_drive_read", "lakeside_drive_write", "calendar"}
SCHOOL = {"marlow_email_read", "marlow_drive_read", "marlow_drive_write", "marlow_calendar",
          "brightspace_read", "brightspace_act"}
WORK = {"cobalt_google_read", "cobalt_google_write", "cobalt_read", "cobalt_people_read", "cobalt_write"}
OWNER_TG = "4242"

# How the live judgment read "read his most recent email" on the day: every system with mail in it about as
# likely as the next, its own read leaf likely, the write leaves less so.
DAY = {
    "sys::lakeside_workspace": 0.45, "sys::robin_marlow": 0.5, "sys::blatbot_inkbox": 0.4,
    "sys::cobalt_google": 0.45, "sys::public_web": 0.1,
    "leaf::robin_marlow::marlow_email": 0.7, "leaf::robin_marlow::marlow_drive": 0.35,
    "leaf::lakeside_workspace::lakeside_write": 0.2, "leaf::blatbot_inkbox::inkbox_read": 0.6,
    "leaf::cobalt_google::cobalt_google_read_leaf": 0.7, "leaf::cobalt_google::cobalt_google_write_leaf": 0.35,
    "wants_change": 0.7,
}


class TypeSafe:
    """Stands in for the TypeSafe service: each question gets the reading given for it, else 0."""

    def __init__(self, readings):
        self.readings = dict(readings)
        self.bodies = []

    def client(self):
        outer = self

        class Resp:
            def __init__(self, body):
                self.body = body

            def raise_for_status(self):
                return None

            def json(self):
                return self.body

        class Client:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, headers=None, json=None):
                outer.bodies.append(json)
                return Resp({"answers": {k: {"noul": float(outer.readings.get(k, 0.0))} for k in json["questions"]}})

        return Client


@pytest.fixture
def rules(tmp_path, monkeypatch):
    path = tmp_path / "workstreams.yaml"
    path.write_text(RULES)
    monkeypatch.setenv("WORKSTREAM_RULES", str(path))
    workstreams._RULES_CACHE.clear()
    yield path
    workstreams._RULES_CACHE.clear()


def _picker(monkeypatch, readings):
    ts = TypeSafe(readings)
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", ts.client())
    return taskpick.TaskPicker(api_key="example-key", model="jev-test"), ts


def _owner(m, chat="robin"):
    s = m.get(chat)
    s.mode, s.reply_meta = "imessage", dict(approver_meta())
    return s


def _out(prompt="read his most recent email."):
    return RouterOutput(reply="", request=RouterRequest(prompt=prompt, scopes=["web"], summary="Email"))


def _person(m, name, role="", email=""):
    p = m.store.create_person(display=name, role=role)
    if email:
        m.store.upsert_contact("email", email, person_id=p["id"], source="test")
    return p


def _scopes(m, s, said, readings, monkeypatch, prior=()):
    m.task_picker, ts = _picker(monkeypatch, readings)
    s._scope_prior, s._scope_for, s._scope_facts = list(prior), said, None
    out = _out(said)
    asyncio.run(s.jev_scopes(out, strict=True, said=said))
    return set(out.request.scopes), ts


def _writes(scopes):
    return {sc for sc in scopes if sc not in READ_SCOPES and sc not in ("web", "browser_read", "stored_files")}


# --- one workstream ---------------------------------------------------------------------------------------


def test_the_day_before_this_change_every_mailbox_came(rules, monkeypatch, tmp_path):
    """What it was: with the workstream step off, the same judgment hands his read every mailbox and writes."""
    monkeypatch.setenv("WORKSTREAM_SCOPES", "0")
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    got, _ = _scopes(m, _owner(m), "read Dana's most recent email.", {**DAY, "asks_change": 0.1}, monkeypatch)
    assert {"lakeside_drive_read", "marlow_email_read", "cobalt_google_read"} <= got


def test_a_work_contact_gets_the_work_mailbox_read_and_nothing_of_the_others(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    got, ts = _scopes(m, _owner(m), "read Dana's most recent email.", {**DAY, "asks_change": 0.1}, monkeypatch)
    assert "cobalt_google_read" in got
    assert not got & (CLUB | SCHOOL)
    assert not _writes(got) and BLATBOT_ADMIN_SCOPE not in got
    # The judgment was told which line of work this is, and asked about his own words.
    state = ts.bodies[-1]["state"]
    assert "Cobalt" in state["line_of_work"] and state["newest_message"] == "read Dana's most recent email."
    assert not any(k.startswith("ws::") for k in ts.bodies[-1]["questions"])


def test_the_person_from_earlier_in_the_conversation_decides_it(rules, monkeypatch, tmp_path):
    """'read his most recent email' names nobody; the message before it does."""
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    import time
    prior = [{"kind": "inbound", "text": "draft a response for dana. happy to help!", "created_at": time.time() - 60},
             {"kind": "outbound", "text": "Happy to. Which email?", "created_at": time.time() - 50}]
    got, _ = _scopes(m, _owner(m), "read his most recent email.", {**DAY, "asks_change": 0.1}, monkeypatch, prior)
    assert "cobalt_google_read" in got and not got & (CLUB | SCHOOL) and not _writes(got)


def test_a_work_contact_by_the_mailbox_their_address_shares(rules, monkeypatch, tmp_path):
    from inkbox_claude import mailledger
    monkeypatch.setattr(mailledger, "mailboxes", lambda: [
        {"server": "cobalt-google", "account": "robin@cobalt.example", "team": "cobalt", "ledger": True}])
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", email="dana@cobalt.example")
    got, _ = _scopes(m, _owner(m), "what did dana okafor send me?", {**DAY, "asks_change": 0.05}, monkeypatch)
    assert "cobalt_google_read" in got and not got & (CLUB | SCHOOL)


def test_what_memory_knows_of_them_decides_it(rules, monkeypatch, tmp_path):
    """Nobody on record: the facts memory recalls for the conversation (a mail fact from the work mailbox, a
    fact in the work words) place it."""
    from inkbox_claude import mailledger
    from inkbox_claude.gate import graphmem
    monkeypatch.setattr(mailledger, "mailboxes", lambda: [
        {"server": "cobalt-google", "account": "robin@cobalt.example", "team": "cobalt", "ledger": True}])
    monkeypatch.setattr(graphmem, "fact_label", lambda f: {"mark": "owner", "teams": [], "chats": []})
    key = mailledger.account_key("cobalt-google", "robin@cobalt.example")
    facts = [{"fact": "Dana Okafor asked about the new list", "episodes": [f"gmail-{key}-abc"]},
             {"fact": "Dana Okafor works on the dugout rollout", "episodes": ["msg-12"]}]
    m, _ = make_manager(tmp_path)
    s = _owner(m)
    m.task_picker, _ts = _picker(monkeypatch, {**DAY, "asks_change": 0.1})
    said = "read her latest email"

    async def go():
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(facts)
        s._scope_prior, s._scope_for, s._scope_facts = [], said, fut
        out = _out(said)
        await s.jev_scopes(out, strict=True, said=said)
        return set(out.request.scopes)
    got = asyncio.run(go())
    assert "cobalt_google_read" in got and not got & (CLUB | SCHOOL)


def test_a_club_person_gets_the_clubs(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    _person(m, "Priya Lin", role="lakeside exec")
    readings = {**DAY, "asks_change": 0.1, "leaf::lakeside_workspace::lakeside_write": 0.1}
    got, _ = _scopes(m, _owner(m), "what did priya put in the sheet?", readings, monkeypatch)
    assert "lakeside_drive_read" in got
    assert not got & (WORK | SCHOOL) and not _writes(got)


# --- unclear --------------------------------------------------------------------------------------------


def test_an_unclear_message_starts_with_one_workstream(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    readings = {**DAY, "asks_change": 0.1, "ws::Cobalt": 0.4, "ws::Lakeside": 0.2, "ws::Marlow": 0.3}
    got, ts = _scopes(m, _owner(m), "what did she say about the deadline?", readings, monkeypatch)
    asked = ts.bodies[-1]["questions"]
    assert {"ws::Cobalt", "ws::Lakeside", "ws::Marlow"} <= set(asked) and "ws::Personal" not in asked
    held = [name for name, scs in (("Cobalt", WORK), ("Lakeside", CLUB), ("Marlow", SCHOOL)) if got & scs]
    assert held == ["Cobalt"]                 # the likeliest, and only that one
    assert not _writes(got)


def test_an_unclear_message_reads_another_workstream_mid_run_without_a_card(rules, monkeypatch, tmp_path):
    m, sent = make_manager(tmp_path)
    task = m.store.create_task("deadline")
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="+15550100001", sender_name="Robin", mode="imessage",
                                 subject="", original_message="what did she say about the deadline?",
                                 summary="deadline", scopes=["cobalt_google_read"], prompt="what did she say",
                                 state="approved", task_id=task["id"])
    m.store.set_state(req.id, "running", status={})
    req = m.store.get_request(req.id)
    before = len(sent)
    status = {"deferred": {"kind": "access", "id": "d1"},
              "access_request": {"scopes": ["marlow_email_read"], "why": "the deadline was in the school mail"}}
    reply = asyncio.run(m.handle_access_ask(req, status))
    assert reply and reply.startswith("Access granted")
    assert "marlow_email_read" in m.store.get_request(req.id).scopes
    assert len(sent) == before                # no card, no message to him


# --- reads and writes ------------------------------------------------------------------------------------


def test_read_his_email_carries_no_write(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    got, _ = _scopes(m, _owner(m), "read dana's email", {**DAY, "asks_change": 0.1}, monkeypatch)
    assert not _writes(got)


def test_draft_a_reply_carries_only_that_mailboxs_drafting_scope(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    readings = {**DAY, "asks_change": 0.9, "sys::cobalt_google": 0.8,
                "leaf::cobalt_google::cobalt_google_write_leaf": 0.8, "leaf::robin_marlow::marlow_drive": 0.6}
    got, _ = _scopes(m, _owner(m), "draft a reply to dana's email", readings, monkeypatch)
    assert _writes(got) == {"cobalt_google_write"}
    assert "cobalt_google_read" in got and not got & (CLUB | SCHOOL)


def test_his_role_ask_still_carries_the_assistants_settings(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    got, _ = _scopes(m, _owner(m), "give her the lakeside exec role", {**DAY, "asks_change": 0.9}, monkeypatch)
    assert BLATBOT_ADMIN_SCOPE in got


# --- what his words name ---------------------------------------------------------------------------------


def test_his_words_naming_a_second_system_add_it(rules, monkeypatch, tmp_path):
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    got, _ = _scopes(m, _owner(m), "read dana's latest email and check my marlow email too",
                     {**DAY, "asks_change": 0.05}, monkeypatch)
    assert {"cobalt_google_read", "marlow_email_read"} <= got
    assert not got & CLUB and not _writes(got)


def test_a_followup_keeps_to_the_workstream_it_inherits_into(rules, monkeypatch, tmp_path):
    """A task's earlier request had other mailboxes and a write; a read follow-up does not inherit them."""
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")
    s = _owner(m)
    _scopes(m, s, "read dana's email", {**DAY, "asks_change": 0.1}, monkeypatch)
    kept = s.inheritable(["lakeside_drive_read", "marlow_email_read", "cobalt_google_write", "cobalt_google_read"])
    assert kept == ["cobalt_google_read"]


# --- retry -----------------------------------------------------------------------------------------------


def _failed_telegram_request(m):
    task = m.store.create_task("Draft a response")
    req = m.store.create_request(chat_id=f"tg:{OWNER_TG}", sender=f"telegram:{OWNER_TG}", sender_name="Robin Vale",
                                 mode="telegram", subject="", original_message="read his most recent email.",
                                 summary="Draft a response", scopes=["cobalt_google_read"], prompt="read it",
                                 state="approved", task_id=task["id"])
    m.store.set_state(req.id, "failed", status={"ok": False, "error": "boom"})
    return m.store.get_request(req.id)


def test_a_console_retry_of_his_own_request_runs_without_a_card(tmp_path):
    from inkbox_claude.console import api as console_api
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_TG
    req = _failed_telegram_request(m)
    ran = []

    async def execute(r, **kw):
        ran.append(r.id)
    m.execute = execute
    before = len(sent)

    async def go():
        res = await console_api.retry_request_endpoint(m, {"id": req.id})
        await asyncio.sleep(0)
        return res
    res = asyncio.run(go())
    assert res["needs_approval"] is False and res["message"] == "Retrying now."
    new = m.store.get_request(res["id"])
    assert new.state == "approved" and new.scopes == ["cobalt_google_read"]
    assert not any((x[3] or {}).get("ask_request_id") for x in sent[before:])


def test_try_again_in_his_chat_runs_without_a_card(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_TG
    req = _failed_telegram_request(m)
    s = m.get(f"tg:{OWNER_TG}")
    s.mode = "telegram"
    s.reply_meta = {"sender": f"telegram:{OWNER_TG}", "telegram_user_id": OWNER_TG,
                    "telegram_chat_id": OWNER_TG, "conversation_kind": "direct"}
    assert s.is_approver()
    ran = []

    async def execute(r, **kw):
        ran.append(r.id)
    m.execute = execute
    before = len(sent)

    async def go():
        handled = await m._handle_try_again(s, "try again", request=req)
        await asyncio.sleep(0)
        return handled
    assert asyncio.run(go())
    newest = max(r.id for r in [m.store.get_request(i) for i in range(1, req.id + 2)] if r is not None)
    assert m.store.get_request(newest).state == "approved" and ran == [newest]
    assert not any((x[3] or {}).get("ask_request_id") for x in sent[before:])


def test_someone_elses_telegram_request_still_needs_his_yes_on_retry(tmp_path):
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_TG
    task = m.store.create_task("x")
    req = m.store.create_request(chat_id="tg:777", sender="telegram:777", sender_name="Someone", mode="telegram",
                                 subject="", original_message="x", summary="x", scopes=["cobalt_google_read"],
                                 prompt="x", state="approved", task_id=task["id"])
    assert m.retry_approval_for_request(m.store.get_request(req.id)) is False


# --- someone else ----------------------------------------------------------------------------------------


def test_nothing_changes_for_someone_elses_request(rules, monkeypatch, tmp_path):
    """A member with a role: their role's scopes and the judgment, exactly as with the workstream step off."""
    results = []
    for flag in ("1", "0"):
        monkeypatch.setenv("WORKSTREAM_SCOPES", flag)
        m, _ = make_manager(tmp_path / f"run{flag}")
        m.store.set_role("helpers", ["lakeside_drive_read", "calendar"])
        m.store.set_trust("cand@hvc.example.edu", person="Cand Idate", role="helpers")
        s = m.get("c1")
        s.mode, s.reply_meta = "email", dict(stranger_meta())
        m.task_picker, _ts = _picker(monkeypatch, {**DAY, "asks_change": 0.1})
        out = _out("read the club sheet and my marlow email")
        asyncio.run(s.jev_scopes(out, strict=True, said="read the club sheet and my marlow email"))
        results.append(sorted(out.request.scopes))
        assert s._scope_plan is None
    assert results[0] == results[1]
    assert {"lakeside_drive_read", "calendar"} <= set(results[0])


def test_with_no_workstream_holding_anything_nothing_is_narrowed(tmp_path, monkeypatch):
    path = tmp_path / "plain.yaml"
    path.write_text("fallback: Personal\nstreams:\n  - name: Cobalt\n    words: [cobalt]\n")
    monkeypatch.setenv("WORKSTREAM_RULES", str(path))
    workstreams._RULES_CACHE.clear()
    try:
        assert not workscope.active()
        m, _ = make_manager(tmp_path)
        got, _ = _scopes(m, _owner(m), "read dana's email", {**DAY, "asks_change": 0.1}, monkeypatch)
        assert {"lakeside_drive_read", "marlow_email_read", "cobalt_google_read"} <= got
        assert not _writes(got)               # a read ask is reads only, workstreams or not
    finally:
        workstreams._RULES_CACHE.clear()


def test_only_memory_about_the_person_named_counts(rules, monkeypatch, tmp_path):
    """The facts recalled for "draft a response for dana ... read his most recent email" include one from
    another line of work that only shares "draft" and "email"; the ones about Dana decide it."""
    from inkbox_claude import mailledger
    from inkbox_claude.gate import graphmem
    monkeypatch.setattr(mailledger, "mailboxes", lambda: [
        {"server": "cobalt-google", "account": "robin@cobalt.example", "team": "cobalt", "ledger": True}])
    monkeypatch.setattr(graphmem, "fact_label", lambda f: {"mark": "owner", "teams": [], "chats": []})
    key = mailledger.account_key("cobalt-google", "robin@cobalt.example")
    facts = [{"fact": "Robin asks the lakeside board to draft an email for getting help", "episodes": ["msg-3"]},
             {"fact": "Robin is drafting an email to Dana.", "episodes": ["msg-4"]},
             {"fact": "Sam sent a follow-up email to Dana Okafor with the numbers.", "episodes": [f"gmail-{key}-x"]}]
    silo = workscope.silos(workstreams.load_rules())
    votes = workscope.fact_votes(facts, workstreams.load_rules(), silo, workscope._mailbox_streams(silo),
                                 conversation="draft a response for dana. happy to help! read his most recent email.")
    assert set(votes) == {"Cobalt"}


def test_the_to_do_workstreams_are_the_silos_when_they_list_what_they_hold(rules, monkeypatch, tmp_path):
    """The same definitions the to-do log uses (gate/todos.py): a to-do workstream gathers task workstreams
    (`from`), and what it lists under `systems:` is what a request about it starts with."""
    import inkbox_claude.instance as instance
    from inkbox_claude.gate import todos
    todo_streams = [
        {"name": "Work", "from": ["Cobalt"], "systems": ["cobalt_google", "cobalt_crm"]},
        {"name": "Club", "from": ["Lakeside"], "systems": ["lakeside_workspace", "lakeside_calendar"]},
        {"name": "School", "from": ["Marlow"], "words": ["problem set"], "systems": ["robin_marlow"]},
    ]
    real = instance.private

    def fake(name, key, default=None):
        if name == "todos" and key == "workstreams":
            return todo_streams
        if name == "todos":
            return default
        return real(name, key, default)
    monkeypatch.setattr(instance, "private", fake)
    monkeypatch.setattr(todos, "_private", fake)
    assert set(workscope.silos()) == {"Work", "Club", "School"}
    m, _ = make_manager(tmp_path)
    _person(m, "Dana Okafor", role="cobalt md")         # the gathered task workstream's words still place her
    got, _ = _scopes(m, _owner(m), "read Dana's most recent email.", {**DAY, "asks_change": 0.1}, monkeypatch)
    assert "cobalt_google_read" in got and not got & (CLUB | SCHOOL)
    got, _ = _scopes(m, _owner(m), "is the problem set in my email?", {**DAY, "asks_change": 0.1}, monkeypatch)
    assert "marlow_email_read" in got and not got & (CLUB | WORK)
