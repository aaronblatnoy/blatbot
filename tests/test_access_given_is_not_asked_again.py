"""Access given is access given (2026-12-17).

The owner, of two cards his assistant sent him about questions someone he had given roles asked it in a small
group: "should always allow. if i gave him access that's it, i gave access." / "or at least give me the option to
hit always allow if it's not saved as such." / of the second: "this should have just frictionlessly gone through."

The two misses, with made-up people, roles and scope names:
  1. A member whose roles hold a hub read and a memory read asked how many people are in the group. The scope
     judgment named a drive read (outside their roles), the hub read and the memory read; the router said it needed
     the owner, so it waited for him, and the member was told "I'll confirm that with him". It is answered from the
     hub alone.
  2. Two minutes later a comparison question: the judgment also named the public web and browser reads and a
     browser "operate pages" scope (not a read). Again a card.

Now access decides, not the router's guess:
  * a request something of which is inside what the sender may use (their roles' scopes and what is free for
    anyone) runs on that, with no card and no "I'll confirm" line; every other scope it named, read or not, is left
    out of it (never granted, never asked about up front);
  * a permissions question, a plain reply he must make (no request) and a request nothing of which is inside their
    access still wait for him, as before;
  * a card that asks him about someone else's access (a request nothing of which is inside it, or a running
    request's access ask) carries Always allow between its action and Skip: the action once, and the access saved
    as that person's own (a role that stands for them alone), recorded in the grants audit, listed and removable
    where his other grants are; never an owner-only scope; a saved write scope holds every held call as before.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from inkbox_claude.gate import (accesscmd, askcard, brainoverrides, callclass, outcomes, ownaccess,
                                ownerroute, permhook, schedprop, scopes)
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate.router import Router, RouterOutput, RouterRequest
from inkbox_claude.gate.store import role_names
from test_gate import FakeExecutor
from test_group_plain_talk import _manager
from test_public_lookups import ANSWER, LookupRouter, cards, in_group, requests, room

OWNER = gm._OWNER_FIRST
MEMBER, MEMBER_TG = "Dana Ruiz", "4242"
HANDLE = f"telegram:{MEMBER_TG}"

HUB, MEM, DRIVE, PAGES, MAILW, OWN = "hubx_read", "memx_read", "drivex_read", "pagesx_act", "mailx_write", "notesx_own"
HUB_GET = "mcp__hubx__hub_get_roster"
MEM_SEARCH = "mcp__memx__memory_search"
DRIVE_LIST = "mcp__drivex__list_files"
PAGES_CLICK = "mcp__pagesx__browser_click"
MAIL_SEND = "mcp__mailx__send_message"
MAIL_DELETE = "mcp__mailx__delete_message"
OWN_READ = "mcp__notesx__read_note"

REGISTRY = {
    HUB: {"tools": [HUB_GET], "read": True, "description": "Read the club hub", "label": "read the club hub"},
    MEM: {"tools": [MEM_SEARCH], "read": True, "description": "Read memory", "label": "look back through memory"},
    DRIVE: {"tools": [DRIVE_LIST], "read": True, "description": "Read the club drive",
            "label": "read the club drive and mailbox"},
    PAGES: {"tools": [PAGES_CLICK], "read": False, "description": "Operate pages", "label": "operate web pages"},
    MAILW: {"tools": [MAIL_SEND, MAIL_DELETE], "read": False, "description": "Send mail",
            "label": "send and delete mail"},
    OWN: {"tools": [OWN_READ], "read": True, "description": "The owner's own notes", "label": "read your own notes"},
}


@pytest.fixture
def registry(monkeypatch):
    for name, spec in REGISTRY.items():
        monkeypatch.setitem(scopes.SCOPES, name, {k: v for k, v in spec.items() if k != "label"})
        monkeypatch.setitem(scopes.LABELS, name, spec["label"])
    added = [n for n, s in REGISTRY.items() if s["read"] and n not in scopes.READ_SCOPES]
    scopes.READ_SCOPES.extend(added)
    scopes.OWNER_ONLY_SCOPES.add(OWN)            # the same set object every module reads
    monkeypatch.setattr(scopes, "TOOL_HINTS", {})
    monkeypatch.setattr(callclass, "_REGISTRY_READ", None)
    yield
    for n in added:
        scopes.READ_SCOPES.remove(n)
    scopes.OWNER_ONLY_SCOPES.discard(OWN)
    callclass._REGISTRY_READ = None


class RecordingExecutor(FakeExecutor):
    """The usual stand-in run, keeping what each request held when it ran (its status is the run's result after)."""

    def __init__(self):
        super().__init__()
        self.seen = {}

    async def run(self, req, *a, **kw):
        self.seen[req.id] = {"scopes": list(req.scopes or []), "status": dict(req.status or {})}
        return await super().run(req, *a, **kw)


@pytest.fixture
def team(tmp_path, monkeypatch, registry):
    """A group chat, a member who holds two roles (a hub read, a memory read), cards to the owner on Telegram."""
    monkeypatch.delenv("GATE_GROUP_PLAIN_TALK", raising=False)
    monkeypatch.delenv("GATE_PUBLIC_SCOPES", raising=False)
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setenv("BRAIN_ACCESS_DB", str(tmp_path / "brain-access.db"))
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    real = ownerroute.pick
    monkeypatch.setattr(ownerroute, "pick", lambda manager, **kw: "telegram" if kw.get("ask") else real(manager, **kw))
    m, sent = _manager(tmp_path, Router.PLAIN_TALK_SENTINEL)
    m.router = LookupRouter(Router.PLAIN_TALK_SENTINEL)
    m.executor = RecordingExecutor()
    m.executor.result = {"ok": True, "summary": ANSWER, "tool_calls": [HUB_GET], "raw": ANSWER}
    m.store.set_role("hub team", [HUB])
    m.store.set_role("memory readers", [MEM])
    person = m.store.create_person(display=MEMBER, role="hub team, memory readers")
    m.store.add_contact(person["id"], "telegram", HANDLE)
    t = type("Team", (), {})()
    t.m, t.sent, t.person = m, sent, person
    return t


def ask(t, words, *, scopes_=(), needs_owner=False, reply="Looking into it.", request=True):
    t.m.router.next = RouterOutput(
        reply=reply, needs_owner=needs_owner, owner_action="Answer them." if needs_owner else None,
        task_title="Club question",
        request=RouterRequest(prompt=words, scopes=list(scopes_), summary="Answer the club question")
        if request else None)
    before = {r.id for r in requests(t.m)}
    asyncio.run(in_group(t.m, words, user_id=MEMBER_TG, name=MEMBER))
    return [r for r in requests(t.m) if r.id not in before]


def buttons(meta):
    """A card's buttons, without More (offered whenever part of the card is folded)."""
    return [b["text"] for row in (meta or {}).get("telegram_buttons") or [] for b in row if b["text"] != "More"]


def free():
    return set(scopes.free_for_anyone())


def held_scopes(t):
    return set(t.m.store.trust_for([HANDLE]).get("scopes") or [])


def deferral_words(t):
    return [x for x in room(t) if "confirm that with" in x or "get back to you" in x]


# ---- the two misses ----------------------------------------------------------------------------------------------

def test_incident_one_runs_on_their_roles_with_no_card(team):
    t = team
    deferring = f"I’ll confirm that with {OWNER} and get back to you."
    req, = ask(t, "how many people are in the club", scopes_=[DRIVE, HUB, MEM], needs_owner=True, reply=deferring)
    assert req.state == "done" and not (req.status or {}).get("owner_deferral")
    assert {HUB, MEM} <= set(req.scopes) and DRIVE not in req.scopes
    assert set(scopes.public_scopes()) - set(scopes.DEFAULT_SCOPES) <= set(req.scopes)
    ran = t.m.executor.seen[req.id]["status"]
    assert set(ran["role_run"]) == set(req.scopes) and DRIVE not in ran["role_run"]
    assert ran["role_handles"] == [HANDLE]
    assert cards(t) == [] and t.m.store.pending() == []
    assert deferral_words(t) == [] and deferring not in room(t)


def test_incident_two_runs_and_leaves_out_what_is_not_theirs_read_or_not(team):
    t = team
    req, = ask(t, "how does our club compare with the one across town",
               scopes_=["web", "browser_read", PAGES, MEM, DRIVE, HUB], needs_owner=True)
    assert req.state == "done" and cards(t) == [] and t.m.store.pending() == []
    assert PAGES not in req.scopes and DRIVE not in req.scopes
    assert {HUB, MEM} <= set(req.scopes)
    assert deferral_words(t) == []


def test_the_role_holders_own_scopes_are_never_widened_by_running(team):
    t = team
    ask(t, "how many people are in the club", scopes_=[DRIVE, HUB, MEM], needs_owner=True)
    assert held_scopes(t) == {HUB, MEM}
    assert {r["name"]: r["scopes"] for r in t.m.store.roles()}["hub team"] == [HUB]


# ---- nothing of it inside their access: one card, with Always allow ------------------------------------------------

def hub_only(t):
    t.m.store.update_person(t.person["id"], role="hub team")
    assert held_scopes(t) == {HUB}


def deliver(t, req):
    """The card as the gateway keeps it once Telegram took it: an outbox row with its buttons and its id there."""
    fresh = t.m.store.get_request(req.id)
    owner = str(t.m.approver_telegram_id)
    body, markup = askcard.deliverable(t.m.format_request(fresh), req.id, "telegram", req=fresh)
    meta = {"ask_request_id": req.id, "telegram_buttons": markup, "card_for": f"#{req.id}",
            "card_hash": askcard.card_hash(fresh)}
    row = t.m.store.add_outbox(f"tg:{owner}", f"tg:{owner}", "telegram", body, meta, "approval")
    t.m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{owner}:91")
    return markup


def tap(t, monkeypatch, rid, choice):
    from inkbox_claude import telegram
    calls = {"edits": [], "answers": []}

    async def edit_message(chat_id, message_id, text, buttons=None):
        calls["edits"].append(text)

    async def answer_tap(cid, text=""):
        calls["answers"].append(text)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    owner = str(t.m.approver_telegram_id)
    data = {"id": f"cb-{rid}", "from_id": owner, "is_bot": False, "chat_id": owner, "chat_type": "private",
            "message_id": "91", "text": "", "data": f"ask:{rid}:{choice}"}

    async def go():
        out = await askcard.tap(t.m, data)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if all(r.state not in ("approved", "running") for r in requests(t.m)):
                break
        return out
    return asyncio.run(go()), calls


def test_nothing_inside_their_access_is_one_card_with_always_allow(team, monkeypatch):
    t = team
    hub_only(t)
    req, = ask(t, "what is in the club's shared drive", scopes_=[DRIVE])
    assert req.state == "pending" and req.status["outside_roles"] == [DRIVE]
    (target, text, mode, meta), = cards(t)
    assert mode == "telegram"
    assert buttons(meta) == ["Run", "Always allow", "Skip"]
    words = re.sub(r"[-]", "", text)
    assert f"Needs: {schedprop.short_labels([DRIVE])}, which {MEMBER} may not use" in words
    assert "I would" not in words and schedprop.short_labels([HUB]) not in words   # only what is outside
    # Always allow: the action once, and the drive read saved as the member's own access.
    assert [b["text"] for row in deliver(t, req) for b in row if b["text"] != "More"] == ["Run", "Always allow", "Skip"]
    out, calls = tap(t, monkeypatch, req.id, "always")
    line = f"Approved. {MEMBER} may now always {schedprop.short_labels([DRIVE])}."
    # The card is edited in place: as it was, its outcome under it, and no buttons (edit_message is given none).
    assert out["result"] == "approved" and len(calls["edits"]) == 1 and calls["edits"][0].endswith("\n\n" + line)
    assert t.m.store.get_request(req.id).state == "done"
    assert held_scopes(t) == {HUB, DRIVE}
    roles = {r["name"]: r for r in t.m.store.roles()}
    own = ownaccess.own_role(t.m.store, t.m.store.get_person(t.person["id"]))
    assert own and roles[own]["scopes"] == [DRIVE] and f"own:{t.person['id']}" in roles[own]["note"]
    assert roles["hub team"]["scopes"] == [HUB]                    # a shared role is never changed
    # Recorded in the grants audit: what, for whom, from which request.
    rows = brainoverrides.history()
    assert any(r["target"] == f"role:{own}" and r["after"] == {"scopes": [DRIVE]} and f"#{req.id}" in r["by"]
               for r in rows)
    assert any(r["target"] == f"person:{t.person['id']}" and own in r["after"]["roles"] for r in rows)
    # The same ask again runs with no card.
    again, = ask(t, "what is in the club's shared drive", scopes_=[DRIVE])
    assert again.state == "done" and DRIVE in again.scopes and len(cards(t)) == 1
    # Listed where his other grants are: the person's roles and the roles list.
    assert own in role_names(t.m.store.get_person(t.person["id"])["role"])
    assert DRIVE in accesscmd._effective(t.m.store, t.m.store.get_person(t.person["id"]))[1]
    # Removable the way his other grants are; then the ask comes back to him.
    accesscmd.change_abilities(t.m.store, MEMBER, "", False, scopes=[DRIVE])
    assert held_scopes(t) == {HUB}
    third, = ask(t, "what is in the club's shared drive", scopes_=[DRIVE])
    assert third.state == "pending" and third.status["outside_roles"] == [DRIVE] and len(cards(t)) == 2


def test_always_allow_from_the_console_is_the_same(team):
    t = team
    hub_only(t)
    req, = ask(t, "what is in the club's shared drive", scopes_=[DRIVE])
    out = asyncio.run(askcard.console_decide(t.m, req.id, "always"))
    assert out["ok"] and out["line"] == f"Approved. {MEMBER} may now always {schedprop.short_labels([DRIVE])}."
    assert held_scopes(t) == {HUB, DRIVE}
    # The console's card for it showed the same three buttons.
    again, = ask(t, "what is on the club calendar", scopes_=[PAGES])
    view = asyncio.run(askcard.card_view(t.m, t.m.store.get_request(again.id)))
    assert [b["label"] for b in view["buttons"] if b["label"] != "More"] == ["Run", "Always allow", "Skip"]
    assert view["always_allow"]


@pytest.mark.parametrize("word", ["always", "Always allow."])
def test_his_typed_always_on_the_card_does_the_same(tmp_path, monkeypatch, registry, word):
    from test_ask_poll import make_manager, pending_ask, provider_id_of, robin
    monkeypatch.setenv("BRAIN_ACCESS_DB", str(tmp_path / "brain-access.db"))
    m, sent = make_manager(tmp_path)
    m.store.set_role("hub team", [HUB])
    person = m.store.create_person(display=MEMBER, role="hub team")
    m.store.add_contact(person["id"], "telegram", HANDLE)
    req = pending_ask(m, name=MEMBER, sender=HANDLE, chat="tg:-100", original="what is in the shared drive",
                      scopes=(DRIVE,))
    m.store.put_status(req.id, "outside_roles", [DRIVE])
    m.store.put_status(req.id, ownaccess.STATUS_KEY, ownaccess.for_card([HANDLE], MEMBER))
    asyncio.run(m.send_approval_text(m.store.get_request(req.id)))
    asyncio.run(robin(m, word, reply_to_message_id=provider_id_of(m, req.id)))
    assert m.store.get_request(req.id).state in ("approved", "running", "done")
    assert DRIVE in m.store.trust_for([HANDLE])["scopes"]
    assert any(f"Approved. {MEMBER} may now always" in x[1] for x in sent)


# ---- what still waits for him -----------------------------------------------------------------------------------

def test_no_roles_a_public_lookup_runs_and_anything_else_waits(team):
    t = team
    t.m.store.update_person(t.person["id"], role="general")
    assert held_scopes(t) == set()
    looked, = ask(t, "what does the club across town do? look at their site", scopes_=["web"])
    assert looked.state == "done" and cards(t) == []
    held, = ask(t, "what is in the shared drive and on their site", scopes_=["web", DRIVE])
    assert held.state == "pending" and held.status["outside_roles"] == [DRIVE]
    deferred, = ask(t, "and what does the drive say about them", scopes_=["web", DRIVE], needs_owner=True)
    assert deferred.status.get("owner_deferral")
    # With no roles, the router's needs_owner is held exactly as before, even on a public lookup.
    public, = ask(t, "what is their founder's background", scopes_=["web"], needs_owner=True)
    assert public.state == "pending" and public.status.get("owner_deferral")


def test_a_permissions_question_and_a_reply_he_must_make_still_wait(team):
    t = team
    asked, = ask(t, f"what permissions has {OWNER} given me and the team?", scopes_=[HUB])
    assert asked.status["owner_deferral"]["permissions"]
    opinion, = ask(t, f"what does {OWNER} think of the merger", needs_owner=True, request=False)
    assert opinion.state == "pending" and opinion.status.get("owner_deferral")


def test_a_request_inside_their_roles_with_a_router_deferral_but_nothing_usable_waits(team):
    t = team
    hub_only(t)
    req, = ask(t, "what is in the shared drive", scopes_=[DRIVE], needs_owner=True)
    assert req.state == "pending" and req.status.get("owner_deferral")


# ---- owner-only scopes ----------------------------------------------------------------------------------------------

def test_an_owner_only_scope_is_never_saved_or_granted_to_someone_else(team, monkeypatch):
    t = team
    hub_only(t)
    # Inside their roles, with an owner-only scope also named: it runs, and that scope is left out.
    ran, = ask(t, "check the hub and the notes", scopes_=[HUB, OWN])
    assert ran.state == "done" and OWN not in ran.scopes
    # Only an owner-only scope outside: the card has no Always allow, and the console refuses it.
    only, = ask(t, "read the owner's notes", scopes_=[OWN])
    assert only.status["outside_roles"] == [OWN]
    assert buttons(cards(t)[-1][3]) == ["Run", "Skip"]
    out = asyncio.run(askcard.console_decide(t.m, only.id, "always"))
    assert not out["ok"] and out["error"] == ownaccess.REFUSED
    assert t.m.store.get_request(only.id).state == "pending" and held_scopes(t) == {HUB}
    asyncio.run(t.m.decide_request(only.id, "no"))
    # Some owner-only: the button saves only the others and says which were not saved.
    mixed, = ask(t, "read the owner's notes and the drive", scopes_=[OWN, DRIVE])
    assert buttons(cards(t)[-1][3]) == ["Run", "Always allow", "Skip"]
    out = asyncio.run(askcard.console_decide(t.m, mixed.id, "always"))
    assert out["ok"] and out["line"] == (f"Approved. {MEMBER} may now always {schedprop.short_labels([DRIVE])}. "
                                         f"Not saved: {schedprop.short_labels([OWN])}, which only you may use.")
    assert held_scopes(t) == {HUB, DRIVE}
    assert all(OWN not in r["scopes"] for r in t.m.store.roles())
    assert ownaccess.save(t.m.store, [HANDLE], MEMBER, [OWN]) is None


# ---- a running request's access ask ---------------------------------------------------------------------------------

def role_run(t, scopes_):
    task = t.m.store.create_task("club question")
    req = t.m.store.create_request(chat_id="tg:-100", sender=HANDLE, sender_name=MEMBER, mode="telegram", subject="",
                                   original_message="who signed up this week", summary="Who signed up",
                                   scopes=list(scopes_), prompt="who signed up", state="approved", task_id=task["id"])
    t.m.store.set_state(req.id, "running", status={"role_run": sorted(scopes_), "role_handles": [HANDLE]})
    return t.m.store.get_request(req.id)


def allowed_for(names):
    out = {"mcp__host__request_access", outcomes.ASK_TOOL}
    for n in names:
        out.update(REGISTRY[n]["tools"])
    return out


def hook(t, req, tool, args, allowed):
    return permhook.decide(req, tool, args, allowed, from_owner=False, protected=["owner@example.com"],
                           manager=t.m, confirm_sends=True,
                           owner_handle=lambda v, _p: str(v).lower() == "owner@example.com")


def test_a_role_runs_access_ask_reaches_him_with_always_allow_and_is_honoured(team, monkeypatch):
    t = team
    hub_only(t)
    resumed = []

    async def execute(req, **kw):
        resumed.append((req.id, kw.get("continuation")))
    monkeypatch.setattr(t.m, "execute", execute)
    req = role_run(t, [HUB])
    allowed = allowed_for([HUB])
    decision, reason, _ = hook(t, req, DRIVE_LIST, {}, allowed)
    assert decision == "deny" and "request_access" in reason
    args = {"access": [DRIVE], "why": "The sign-up sheet is in the club drive."}
    assert hook(t, req, "mcp__host__request_access", args, allowed)[0] == "defer"
    status = {"deferred": {"kind": "access", "id": "d-1", "session_id": "s-1", "input": args},
              "access_request": {"scopes": [DRIVE], "why": args["why"]}, "session_id": "s-1"}
    assert asyncio.run(t.m.handle_access_ask(req, status)) is None
    waiting = t.m.store.get_request(req.id)
    assert waiting.state == "pending" and waiting.status["access_request"]["uncovered"] == [DRIVE]
    (_, text, mode, meta), = [x for x in t.sent if (x[3] or {}).get("ask_request_id") == req.id]
    assert mode == "telegram" and buttons(meta) == ["Allow", "Always allow", "Skip"]
    out = asyncio.run(askcard.console_decide(t.m, req.id, "always"))
    assert out["ok"] and out["line"] == f"Approved. {MEMBER} may now always {schedprop.short_labels([DRIVE])}."
    assert resumed and resumed[-1][0] == req.id
    # Honoured at the run's next call, whatever tool list it started with, and by their roles from now on.
    fresh = t.m.store.get_request(req.id)
    assert DRIVE in fresh.scopes and DRIVE in fresh.status["access_granted"]
    assert hook(t, fresh, DRIVE_LIST, {}, allowed)[0] == "allow"
    assert held_scopes(t) == {HUB, DRIVE}
    later = role_run(t, [HUB, DRIVE])
    assert hook(t, later, DRIVE_LIST, {}, allowed_for([HUB, DRIVE]))[0] == "allow"
    assert permhook.role_covers(later, DRIVE_LIST, t.m)


def test_a_plain_allow_on_a_role_runs_access_ask_is_honoured_at_the_next_call(team, monkeypatch):
    t = team
    hub_only(t)

    async def execute(req, **kw):
        return None
    monkeypatch.setattr(t.m, "execute", execute)
    req = role_run(t, [HUB])
    args = {"access": [DRIVE], "why": "The sign-up sheet is in the club drive."}
    status = {"deferred": {"kind": "access", "id": "d-2", "session_id": "s-2", "input": args},
              "access_request": {"scopes": [DRIVE], "why": args["why"]}, "session_id": "s-2"}
    asyncio.run(t.m.handle_access_ask(req, status))
    assert asyncio.run(t.m.decide_request(req.id, "yes"))["ok"]
    fresh = t.m.store.get_request(req.id)
    assert hook(t, fresh, DRIVE_LIST, {}, allowed_for([HUB]))[0] == "allow"
    assert held_scopes(t) == {HUB}                    # once only: nothing saved for later


# ---- a saved write scope holds every held call as before -------------------------------------------------------------

def test_a_saved_write_scope_does_not_release_a_held_send_or_delete(team):
    t = team
    hub_only(t)
    saved = ownaccess.save(t.m.store, [HANDLE], MEMBER, [MAILW], request_id=7)
    assert saved["saved"] == [MAILW] and MAILW in held_scopes(t)
    req = role_run(t, [HUB, MAILW])
    allowed = allowed_for([HUB, MAILW])
    assert hook(t, req, MAIL_SEND, {"to": "someone@example.com", "body": "hi"}, allowed)[0] == "defer"
    assert hook(t, req, MAIL_DELETE, {"id": "m-1"}, allowed)[0] == "defer"
    assert hook(t, req, HUB_GET, {}, allowed) == ("allow", "", "")


# ---- the rule itself ----------------------------------------------------------------------------------------------

def test_the_rule_that_decides_whether_someone_elses_request_waits(registry):
    pub = {"web"}
    # Something inside their roles: the rest is left out, read or not.
    assert gm.role_access_left_out({HUB, DRIVE, PAGES}, {HUB}, pub) == [DRIVE, PAGES]
    assert gm.runs_on_own_access({HUB, DRIVE, PAGES}, {HUB}, pub)
    # Only the public set inside, for someone with roles: it runs on that.
    assert gm.runs_on_own_access({"web", DRIVE}, {HUB}, pub)
    # No roles: only what is wholly free runs; anything else waits.
    assert gm.runs_on_own_access({"web"}, set(), pub)
    assert not gm.runs_on_own_access({"web", DRIVE}, set(), pub)
    # Nothing inside: waits.
    assert not gm.runs_on_own_access({DRIVE}, {HUB}, pub)
    # An owner-only scope a role row names is never usable by anyone else.
    assert not gm.runs_on_own_access({OWN}, {OWN}, pub)
    # A role's own scopes join every request of theirs: they alone do not make it inside (what the judgment named).
    assert not gm.runs_on_own_access({DRIVE, HUB}, {HUB}, pub, named={DRIVE})
    assert gm.runs_on_own_access({DRIVE, HUB}, {HUB}, pub, named={DRIVE, HUB})
