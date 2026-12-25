"""A text the owner asked to keep word for word, shared with a role (gate/savedtexts.py, saved_text_share).

- Sharing (and taking it back) is always held for his yes on one card, in every chat; never from a schedule, a goal,
  a timer, prepared work or anyone else's request.
- The card: "Let the <role> role read "<title>"", one sentence naming who holds the role now, one ↩ line of what he
  said, Share / Skip. Never the text, never a tool name.
- Approved, the share and an audit row are written; a person holding the role is then given the text the way his
  own turns are; nobody else is. A retired text is shared with nobody. His own use is unchanged.
- Access is the permission: a key in a message to people who may all read the item it came from (a text shared
  with their role, a message their memory rule lets them read) goes out whole, unheld. Anyone else, a mixed
  audience, or a key from nowhere the gate can tie to such an item is still held and masked.

Invented people, roles and texts only; no model is called."""
from __future__ import annotations

import re
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api as console_api
from inkbox_claude.gate import alwaysrules, hosttools, jevagent, permhook, savedtexts, secretreaders, secretsend
from inkbox_claude.gate.scopes import BLATBOT_ADMIN_SCOPE, tools_for
from inkbox_claude.gate.store import Store
from tests import cardcases

TOOL = savedtexts.SHARE_TOOL
ROLE = "night shift"
TITLE = "Workshop door sign-in"
KEY = "secret_TESTONLYdoorpanel42"
TEXT = f"Workshop door\nUser: shift-lead\nPassword: Qx7-lantern-plum\nPanel key: {KEY}\n"
PASSWORD = "Qx7-lantern-plum"
OWNER = "owner@example.com"
MEMBER = "pat.member@example.org"
OTHER = "sam.other@example.org"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


def store_with_role(tmp_path) -> Store:
    s = Store(str(tmp_path / "gate.db"))
    s.set_role(ROLE, [], "")
    s.set_trust(MEMBER, person="Pat Member", role=ROLE)
    s.set_trust("lee.second@example.org", person="Lee Second", role=ROLE)
    s.set_trust(OTHER, person="Sam Other", role="")
    return s


# -- always held, never from anything but his own request ----------------------------------------------------------

class FakeStore:
    def __init__(self, group=False):
        self.group = group

    def settings(self):
        return {}

    def get_request(self, _rid):
        return None

    def thread_route(self, _chat):
        return {"meta": {"conversation_kind": "group", "group_title": "Team room"} if self.group else {}}

    def trust_for(self, _handles):
        return {"scopes": []}


class FakeManager:
    def __init__(self, owner=True, group=False):
        self.store = FakeStore(group)
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


def decide(args=None, *, status=None, schedule_id=None, from_owner=True, group=False, confirm_sends=False,
           name=TOOL):
    req = SimpleNamespace(id=9, status=dict(status or {}), schedule_id=schedule_id,
                          chat_id="tg:-100" if group else "owner", scopes=[BLATBOT_ADMIN_SCOPE], mode="telegram",
                          sender="telegram:1", prompt="", original_message="", summary="")
    return permhook.decide(req, name, args if args is not None else {"id": 1, "role": ROLE}, [name],
                           from_owner=from_owner, protected=[OWNER], manager=FakeManager(owner=from_owner, group=group),
                           confirm_sends=confirm_sends, owner_handle=owner_handle)


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("confirm_sends", [False, True])
@pytest.mark.parametrize("take_back", [False, True])
def test_sharing_is_always_held_for_his_yes_in_every_chat(group, confirm_sends, take_back):
    d = decide({"id": 1, "role": ROLE, "take_back": take_back}, group=group, confirm_sends=confirm_sends)
    assert d[0] == "defer" and d[2] == "destructive"


@pytest.mark.parametrize("status,schedule_id", [
    ({}, 5),                                         # a scheduled run
    ({"goal_id": 3}, None),                          # a goal's run
    ({"goal_event": {"goal": 3}}, None),
    ({"followup_id": 2}, None),                      # a timer
    ({"suggestion_id": 4}, None),                    # a suggestion taken
    ({"prepare": {"item": {}, "work": {}}}, None),   # prepared work
    ({"feed_source": "mail"}, None),                 # a feed
])
def test_no_background_or_proactive_run_can_share(status, schedule_id):
    d = decide(status=status, schedule_id=schedule_id)
    assert d[0] == "deny" and d[1] == savedtexts.SHARE_REFUSAL


def test_anyone_elses_request_cannot_share():
    d = decide(from_owner=False)
    assert d[0] == "deny" and d[1] == savedtexts.SHARE_REFUSAL


def test_the_tool_is_his_admin_access_tool_and_a_change():
    assert TOOL in tools_for([BLATBOT_ADMIN_SCOPE]) and TOOL not in tools_for(["calendar"])
    assert TOOL in hosttools.OWN_CHANGES_ALWAYS_HELD
    assert not (hosttools.OWN_CHANGES_ALWAYS_HELD & (hosttools.OWN_READ_ONLY_TOOLS | hosttools.OWN_SEND_TOOLS
                                                     | hosttools.OWN_NOT_SENDS))
    assert jevagent.is_outbound_message(TOOL, {"id": 1, "role": ROLE}) is False
    assert alwaysrules.offer(TOOL, {"id": 1, "role": ROLE}) is False
    # Never pre-approved in a run (every call reaches the hook), never planned by the Jev agent.
    src = Path(permhook.__file__).with_name("executor.py").read_text()
    assert "t not in hosttools.OWN_CHANGES_ALWAYS_HELD" in src
    with pytest.raises(RuntimeError):
        box = jevagent.ToolBox.__new__(jevagent.ToolBox)
        box._request, box._manager = None, None
        asyncio.run(box._call_impl(TOOL, {"id": 1, "role": ROLE}))


# -- the card ------------------------------------------------------------------------------------------------------

def _card(tmp_path, monkeypatch, take_back=False):
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    m.store.set_role(ROLE, [], "")
    m.store.set_trust(MEMBER, person="Pat Member", role=ROLE)
    m.store.set_trust("lee.second@example.org", person="Lee Second", role=ROLE)
    row = m.store.save_text(TITLE, TEXT)
    said = f"this should be accessible by {ROLE} role"
    req = cardcases.held(m, said, TOOL, {"id": row["id"], "role": ROLE.title(), "take_back": take_back})
    return cardcases.read_back(m, sent, req), said


@pytest.mark.parametrize("take_back,head", [
    (False, f'Let the {ROLE} role read "{TITLE}"'),
    (True, f'Stop the {ROLE} role reading "{TITLE}"'),
])
def test_the_card_names_the_role_the_title_and_who_holds_it_never_the_text(tmp_path, monkeypatch, take_back, head):
    got, said = _card(tmp_path, monkeypatch, take_back)
    card = got["telegram"]
    lines = [ln for ln in card.split("\n") if ln.strip()]
    assert lines[0] == "Approval needed: " + head
    assert "What: Lee Second and Pat Member hold that role now." in lines
    assert any(ln.startswith("↩ You") for ln in lines) and \
        any(re.fullmatch(rf"You, [^:]*\d:\d\d [AP]M: {re.escape(said)}", ln) for ln in lines)
    assert got["buttons"] == (["Stop sharing", "Skip"] if take_back else ["Share", "Skip"])
    for shown in (card, got["opened"], telegram.visible(got["imessage"])):
        assert PASSWORD not in shown and "shift-lead" not in shown
        assert "saved_text_share" not in shown and "on the server" not in shown.lower()
        assert "saved text" not in shown.lower()                       # named by its title in quotes
    assert got["console"]["headline"] == "Approval needed: " + head and "saved text" not in str(got["console"]).lower()


# -- approved: written and audited; given to the role, nobody else --------------------------------------------------

def test_approved_share_is_recorded_and_audited_then_taken_back(tmp_path):
    s = store_with_role(tmp_path)
    row = s.save_text(TITLE, TEXT)
    out = savedtexts.tool_share({"id": row["id"], "role": ROLE}, s, True, by="request 12")
    assert f'The {ROLE} role can now read "{TITLE}"' in out and PASSWORD not in out
    assert s.text_shares() == {row["id"]: [ROLE]}
    audit = s.text_share_history(row["id"])
    assert [(a["action"], a["role"], a["by"]) for a in audit] == [("share", ROLE, "request 12")]
    assert audit[0]["at"] > 0
    # The same share again changes nothing and writes no row.
    assert "already shared" in savedtexts.tool_share({"id": row["id"], "role": ROLE}, s, True)
    assert len(s.text_share_history(row["id"])) == 1
    # Taken back.
    out = savedtexts.tool_share({"id": row["id"], "role": ROLE, "take_back": True}, s, True, by="request 13")
    assert "no longer reads" in out and s.text_shares() == {}
    assert [a["action"] for a in s.text_share_history(row["id"])] == ["take back", "share"]
    # Undone: the take-back is put back, and the undo is its own row.
    last = s.text_share_history(row["id"])[0]
    s.undo_text_share(last["id"], by="console")
    assert s.text_shares() == {row["id"]: [ROLE]}
    with pytest.raises(ValueError):
        s.undo_text_share(last["id"])


def test_the_tool_body_refuses_anyone_but_him_and_an_unknown_role(tmp_path):
    s = store_with_role(tmp_path)
    row = s.save_text(TITLE, TEXT)
    assert savedtexts.tool_share({"id": row["id"], "role": ROLE}, s, False).startswith("ERROR")
    assert "no role named" in savedtexts.tool_share({"id": row["id"], "role": "nobody here"}, s, True)
    assert s.text_shares() == {} and s.text_share_history() == []


def test_this_resolves_by_title_without_the_text(tmp_path):
    s = store_with_role(tmp_path)
    old = s.save_text("Workshop alarm code", "older words", now=100.0)
    row = s.save_text(TITLE, TEXT, now=200.0)
    assert savedtexts.resolve(s, {"title": "workshop door"})["id"] == row["id"]
    assert savedtexts.resolve(s, {"title": "workshop alarm"})["id"] == old["id"]
    card = savedtexts.share_card(s, {"title": "workshop door", "role": ROLE})
    assert card["title"] == f'"{TITLE}"' and PASSWORD not in str(card)
    assert savedtexts.resolve(s, {"id": f"t-{row['id']}"})["id"] == row["id"]


def test_a_retired_text_is_shared_with_nobody(tmp_path):
    s = store_with_role(tmp_path)
    row = s.save_text(TITLE, TEXT)
    s.share_text(row["id"], ROLE, by="t")
    s.save_text(TITLE, TEXT + "new line\n")          # same title, new words: the old row is retired
    assert s.text_shares() == {} and s.texts_shared_with([ROLE]) == []
    assert "replaced" in savedtexts.tool_share({"id": row["id"], "role": ROLE}, s, True)
    s.retire_text(s.list_texts()[0]["id"])
    assert s.texts_shared_with([ROLE]) == []


def _session(m, meta, mode="email"):
    from tests.test_gate import stranger_meta  # noqa: F401  (the same session setup the gate tests use)
    sess = m.get(meta["sender"])
    sess.mode, sess.reply_meta = mode, meta
    return sess


def _meta(sender):
    return {"sender": sender, "to": sender, "subject": "Re: door"}


def test_a_role_member_is_given_the_shared_text_and_nobody_else(tmp_path):
    from tests.test_gate import approver_meta, make_manager
    m, _ = make_manager(tmp_path)
    for k, v in (("role", ROLE),):
        m.store.set_role(v, [], "")
    m.store.set_trust(MEMBER, person="Pat Member", role=ROLE)
    m.store.set_trust(OTHER, person="Sam Other", role="")
    row = m.store.save_text(TITLE, TEXT)
    ask = "what is the workshop door sign-in"
    member, other = _session(m, _meta(MEMBER)), _session(m, _meta(OTHER))
    assert member.saved_texts_block(ask) == "" and other.saved_texts_block(ask) == ""     # nothing shared yet
    m.store.share_text(row["id"], ROLE, by="test")
    block = member.saved_texts_block(ask)
    assert savedtexts.SHARED_HEADER in block and TEXT in block
    assert other.saved_texts_block(ask) == ""
    # The owner's own use is unchanged: his private turn gets it under his own header, as before.
    owner = m.get("robin")
    owner.mode, owner.reply_meta = "imessage", approver_meta()
    mine = owner.saved_texts_block(ask)
    assert mine.startswith(savedtexts.HEADER) and TEXT in mine
    # A group the role is not bound to gets nothing, even with a member speaking.
    grouped = _session(m, dict(_meta(MEMBER), group_title="Lobby", conversation_kind="group"))
    assert grouped.saved_texts_block(ask) == ""
    # Taken back: the member gets nothing again.
    m.store.share_text(row["id"], ROLE, share=False, by="test")
    assert member.saved_texts_block(ask) == ""


def test_a_chat_bound_to_the_role_is_given_it(tmp_path):
    from tests.test_gate import make_manager
    m, _ = make_manager(tmp_path)
    m.store.set_role(ROLE, [], "")
    row = m.store.save_text(TITLE, TEXT)
    m.store.share_text(row["id"], ROLE, by="test")
    m.store.bind_role_chat(ROLE, "-1005550001", "Night room")
    sess = m.get("tg:-1005550001")
    sess.mode, sess.reply_meta = "telegram", {"conversation_kind": "group", "group_title": "Night room",
                                              "telegram_user_id": "4242"}
    assert sess.in_group() and TEXT in sess.saved_texts_block("workshop door sign-in")
    other = m.get("tg:-1005550002")
    other.mode, other.reply_meta = "telegram", {"conversation_kind": "group", "group_title": "Lobby",
                                                "telegram_user_id": "4242"}
    assert other.saved_texts_block("workshop door sign-in") == ""


# -- access is the permission: what a reader may read reaches them whole ---------------------------------------------

def _shared(m):
    m.store.set_role(ROLE, [], "")
    m.store.set_trust(MEMBER, person="Pat Member", role=ROLE)
    m.store.set_trust(OTHER, person="Sam Other", role="")
    row = m.store.save_text(TITLE, TEXT)
    m.store.share_text(row["id"], ROLE, by="test")
    return row


def _deliver(m, sent, target, text, meta):
    before = len(sent)
    asyncio.run(m._send(target, text, "email", meta))
    return sent[before:]


def test_a_role_member_gets_the_shared_text_whole_with_no_card_and_no_mask(tmp_path):
    from tests.test_gate import make_manager
    m, sent = make_manager(tmp_path)
    _shared(m)
    member = _session(m, _meta(MEMBER))
    block = member.saved_texts_block("workshop door sign-in")
    assert TEXT in block                                     # given as it was saved, password line and key
    out = _deliver(m, sent, MEMBER, f"Here it is:\n{TEXT}", _meta(MEMBER))
    assert [s[0] for s in out] == [MEMBER]                   # to them, and nothing to the owner
    assert TEXT in out[0][1] and secretsend.MASK not in out[0][1]
    assert not [r for r in m.store.pending() if (r.status or {}).get("held_message")]


def test_a_group_bound_to_the_role_gets_it_whole(tmp_path):
    from tests.test_gate import make_manager
    m, sent = make_manager(tmp_path)
    _shared(m)
    m.store.bind_role_chat(ROLE, "-1005550001", "Night room")
    out = _deliver(m, sent, "tg:-1005550001", f"Door: {KEY}", {"conversation_kind": "group"})
    assert [s[0] for s in out] == ["tg:-1005550001"] and KEY in out[0][1]
    # A group not bound to the role is held as before: nothing reaches it.
    out = _deliver(m, sent, "tg:-1005550002", f"Door: {KEY}", {"conversation_kind": "group"})
    assert all(s[0] != "tg:-1005550002" for s in out) and all(KEY not in s[1] for s in out)


def test_someone_outside_the_role_gets_nothing_and_a_key_to_them_is_held_masked(tmp_path):
    from tests.test_gate import make_manager
    m, sent = make_manager(tmp_path)
    _shared(m)
    assert _session(m, _meta(OTHER)).saved_texts_block("workshop door sign-in") == ""
    out = _deliver(m, sent, OTHER, f"Door: {KEY}", _meta(OTHER))
    assert all(s[0] != OTHER for s in out)                   # not sent to them
    assert out and all(KEY not in s[1] for s in out) and secretsend.MASK in out[-1][1]   # the owner sees it masked


def _decide_send(m, to, body):
    req = SimpleNamespace(id=9, status={}, schedule_id=None, chat_id="owner", scopes=["email_send"], mode="telegram",
                          sender="telegram:1", prompt="", original_message="", summary="")
    # A text, not an email: every email waits for his press of Send whatever it carries (gate/sendpress.py), and this
    # checks only what a key in a message changes.
    name = "mcp__inkbox__inkbox_send_sms"
    return permhook.decide(req, name, {"to": to, "subject": "Door", "body": body}, [name], from_owner=True,
                           protected=[OWNER], manager=m, confirm_sends=False, owner_handle=owner_handle)


def test_a_call_to_people_who_may_all_read_it_runs_whole_and_a_mixed_audience_is_held(tmp_path):
    from tests.test_gate import make_manager
    m, _ = make_manager(tmp_path)
    _shared(m)
    m.store.set_trust("lee.second@example.org", person="Lee Second", role=ROLE)
    assert _decide_send(m, [MEMBER, "lee.second@example.org"], f"Key: {KEY}")[0] == "allow"
    # The owner among them reads everything: the key changes nothing about how the call is decided.
    assert _decide_send(m, [MEMBER, OWNER], f"Key: {KEY}") == _decide_send(m, [MEMBER, OWNER], "Key: none")
    held = _decide_send(m, [MEMBER, OTHER], f"Key: {KEY}")
    assert held[0] == "defer" and held[2] == "send"
    shown = secretsend.mask({"body": f"Key: {KEY}"})
    assert KEY not in str(shown)


def test_a_key_from_nowhere_they_may_read_is_held_as_before(tmp_path):
    from tests.test_gate import make_manager
    m, _ = make_manager(tmp_path)
    _shared(m)
    elsewhere = "secret_TESTONLYfoundelsewhere7"
    d = _decide_send(m, [MEMBER], f"Key: {elsewhere}")
    assert d[0] == "defer" and d[2] == "send"
    # A key in the owner's own private chat is not theirs to read either.
    m.store.add_message("owner-chat", "inbound", f"my own key {elsewhere}")
    assert _decide_send(m, [MEMBER], f"Key: {elsewhere}")[0] == "defer"
    # A stored secret (a connection's key) is never released, wherever it sits.
    from inkbox_claude import logredact
    stored = "TESTONLYstoredconnectionvalue99"
    logredact.add_secret(stored)
    m.store.save_text("Stored", f"value {stored}")
    m.store.share_text(m.store.list_texts()[0]["id"], ROLE, by="test")
    assert secretreaders.values({"body": stored}) is None
    assert _decide_send(m, [MEMBER], f"Key: {stored}")[0] == "defer"


def test_an_episode_a_person_may_read_reaches_them_whole_even_with_a_key(tmp_path):
    from tests.test_gate import make_manager
    m, sent = make_manager(tmp_path)
    key = "secret_TESTONLYtheirownchat31"
    # A message in their own conversation that holds the key as written (add_message masks pasted keys today; a
    # message kept before that, or kept another way, still holds it).
    m.store._db.execute("INSERT INTO messages(chat_id, kind, mode, text, created_at) VALUES(?,?,?,?,?)",
                        (MEMBER, "inbound", "email", f"my locker key is {key}", 1.0))
    m.store._db.commit()
    out = _deliver(m, sent, MEMBER, f"You said: {key}", _meta(MEMBER))
    assert [s[0] for s in out] == [MEMBER] and key in out[0][1]
    # Someone else may not read that conversation: held, masked.
    out = _deliver(m, sent, OTHER, f"They said: {key}", _meta(OTHER))
    assert all(s[0] != OTHER for s in out) and all(key not in s[1] for s in out)


def test_the_owners_own_messages_are_unchanged(tmp_path):
    from tests.test_gate import approver_meta, make_manager
    m, sent = make_manager(tmp_path)
    _shared(m)
    out = _deliver(m, sent, "robin", f"Key: {KEY}", approver_meta())
    assert out and KEY in out[-1][1]                          # to him, whole, as before
    assert not hasattr(savedtexts, "guard_secrets")           # a shared text adds no secret of its own


# -- the console ------------------------------------------------------------------------------------------------------

def test_the_console_names_a_roles_shared_texts_without_their_words(tmp_path):
    s = store_with_role(tmp_path)
    row = s.save_text(TITLE, TEXT)
    s.save_text("Second note", "other words")
    s.share_text(row["id"], ROLE, by="request 3")
    role = next(r for r in console_api.roles(s) if r["name"] == ROLE)
    assert PASSWORD not in str(role) and "other words" not in str(role)
    assert role["saved_texts"] == [{"id": row["id"], "title": TITLE}]
    summary = next(r for r in console_api.roles_summary(s)["roles"] if r["name"] == ROLE)
    assert summary["saved_texts"] == [{"id": row["id"], "title": TITLE}]


def test_both_databases_declare_the_share_tables():
    from inkbox_claude.gate import pgdb, store as st
    for schema in (st.SAVED_TEXTS_SCHEMA, st.SAVED_TEXTS_SCHEMA_PG):
        assert "saved_text_shares" in schema and "saved_text_share_audit" in schema
    assert "saved_text_share_audit" in pgdb.SERIAL_ID_TABLES
