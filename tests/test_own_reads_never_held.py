"""The assistant's own tools are classified by what they declare (hosttools.OWN_* lists), never by their names.

A role lookup named admin_show_access was held as a message to someone, in a group, because "dm" sits inside
"admin"; the owner was asked permission for a read. Reads never ask; real sends and changes keep every hold."""

from __future__ import annotations

import asyncio
import re
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, hosttools, permhook
from inkbox_claude.gate.jevagent import is_outbound_message

OWNER = "owner@example.com"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


class FakeStore:
    def __init__(self, group=False):
        self.group = group

    def settings(self):
        return {}

    def get_request(self, _rid):
        return None

    def thread_route(self, _chat):
        return {"meta": {"conversation_kind": "group", "group_title": "Team room"} if self.group else {}}


class FakeManager:
    def __init__(self, owner=True, group=False):
        self.store = FakeStore(group)
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


def req(status=None, schedule_id=None, chat_id="owner"):
    return SimpleNamespace(id=7, status=dict(status or {}), schedule_id=schedule_id, chat_id=chat_id, scopes=[],
                           mode="telegram", sender="telegram:1", prompt="", original_message="", summary="")


def decide(name, args, *, group=False, confirm_sends=True, from_owner=True, schedule_id=None):
    return permhook.decide(req(schedule_id=schedule_id, chat_id="tg:-100" if group else "owner"), name, args,
                           [name], from_owner=from_owner, protected=[OWNER],
                           manager=FakeManager(owner=from_owner, group=group), confirm_sends=confirm_sends,
                           owner_handle=owner_handle)


# ---- reads ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("args", [{"access": "a sales role"}, {"person": "A Teammate"}, {}])
@pytest.mark.parametrize("group", [False, True])
def test_a_role_lookup_is_never_held_in_any_chat(args, group):
    assert is_outbound_message("mcp__host__admin_show_access", args) is False
    assert decide("mcp__host__admin_show_access", args, group=group) == ("allow", "", "")


@pytest.mark.parametrize("name", sorted(hosttools.OWN_READ_ONLY_TOOLS))
def test_every_own_read_runs_under_the_send_settings_and_in_a_group(name):
    args = {"person": "A Teammate", "query": "roles", "chat": "Team room", "access": "a sales role"}
    assert is_outbound_message(name, args) is False
    assert decide(name, args, group=True, confirm_sends=True) == ("allow", "", "")


def test_the_lists_never_overlap():
    lists = [hosttools.OWN_READ_ONLY_TOOLS, hosttools.OWN_SEND_TOOLS, hosttools.OWN_NOT_SENDS,
             hosttools.OWN_CHANGES_ASKED_WITH_SENDS]
    assert not (hosttools.OWN_READ_ONLY_TOOLS & hosttools.OWN_SEND_TOOLS)
    assert not (hosttools.OWN_SEND_TOOLS & hosttools.OWN_NOT_SENDS)
    assert not (hosttools.OWN_CHANGES_ASKED_WITH_SENDS & (hosttools.OWN_READ_ONLY_TOOLS | hosttools.OWN_SEND_TOOLS))
    assert all(hosttools.own_tool(n) for group in lists for n in group)


def test_every_own_tool_that_speaks_of_sending_says_whether_it_sends():
    """A new own tool named for messages must be declared a send or not: its name alone never decides."""
    src = Path(hosttools.__file__).read_text()
    names = {"mcp__host__" + m for m in re.findall(r'@tool\("([a-z_]+)"', src)}
    worded = {n for n in names if re.search(r"send|message|reply|post|forward|publish|sms|email|whatsapp|imessage",
                                            n.split("__")[-1])}
    undeclared = worded - hosttools.OWN_SEND_TOOLS - hosttools.OWN_NOT_SENDS
    assert not undeclared, f"declare these in hosttools.OWN_SEND_TOOLS or OWN_NOT_SENDS: {sorted(undeclared)}"


# ---- sends and changes keep their holds ----------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(hosttools.OWN_SEND_TOOLS))
def test_real_sends_are_still_sends(name):
    assert is_outbound_message(name, {"to": "someone@example.org", "text": "hello"}) is True


@pytest.mark.parametrize("name", ["mcp__host__telegram_send", "mcp__inkbox__inkbox_send_email",
                                  "mcp__inkbox__inkbox_send_sms", "mcp__inkbox__inkbox_send_whatsapp"])
def test_a_send_to_someone_else_is_still_held(name):
    d = decide(name, {"to": "someone@example.org", "text": "hello"}, group=True)
    assert d[0] == "defer" and d[2] == "send"


@pytest.mark.parametrize("name", sorted(hosttools.OWN_CHANGES_ASKED_WITH_SENDS))
def test_an_admin_change_is_still_asked_under_the_send_settings_as_a_change(name):
    assert is_outbound_message(name, {"role": "a sales role"}) is False
    d = decide(name, {"role": "a sales role", "scopes": []}, group=True, confirm_sends=True)
    assert d[0] == "defer" and d[2] == "destructive"
    assert decide(name, {"role": "a sales role"}, schedule_id=4, confirm_sends=False)[0] == "defer"


@pytest.mark.parametrize("name", sorted(hosttools.OWN_CHANGES_ASKED_WITH_SENDS))
def test_an_admin_change_runs_as_before_where_sends_are_not_asked(name):
    assert decide(name, {"role": "a sales role"}, confirm_sends=False) == ("allow", "", "")


def test_own_deletes_are_still_held():
    d = decide("mcp__inkbox__inkbox_delete_contact", {"id": "c-1"})
    assert d[0] == "defer" and d[2] == "destructive"


def test_the_send_settings_still_take_send_tools_off_the_preapproved_list():
    """executor: with sends asked, sends and the admin changes go through the hook; reads stay pre-approved."""
    src = Path(permhook.__file__).with_name("executor.py").read_text()
    assert "t not in hosttools.OWN_CHANGES_ASKED_WITH_SENDS" in src


# ---- other servers' names ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["mcp__crm__add_firm_admin", "mcp__crm__admin_update_role", "mcp__x__badminton_scores"])
def test_admin_inside_a_name_is_not_a_direct_message(name):
    assert is_outbound_message(name, {"role": "a sales role"}) is False


@pytest.mark.parametrize("name", ["mcp__chat__send_dm", "mcp__chat__dm_user", "mcp__x__twilio_sms",
                                  "mcp__x__send_gmail_message", "mcp__x__reply_to_email", "mcp__x__post_message"])
def test_real_message_tools_of_other_servers_are_still_sends(name):
    assert is_outbound_message(name, {"to": "someone@example.org", "text": "hi"}) is True


# ---- one ask, one card ---------------------------------------------------------------------------------------

def test_a_card_his_tap_answered_is_not_rewritten_by_the_next_card(monkeypatch):
    said, edits, decided = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    async def decide_request(rid, choice, **kw):
        decided.append((rid, choice))
        return {"ok": True, "state": "approved"}

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    req_ = types.SimpleNamespace(id=9, state="pending", status={"confirm": {"tool": "mcp__host__send_message"}})
    row = {"id": 3, "meta_json": '{"ask_request_id": 9}', "text": "Send to a teammate", "sent_at": 1.0}
    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, get_request=lambda rid: req_,
                                  newest_card=lambda rid: row)
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store, decide_request=decide_request)
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "ask:9:yes", "text": "Send to a teammate"}
    out = asyncio.run(askcard.tap(mgr, tap))
    assert out["result"] == "approved" and decided == [(9, "yes")]
    assert edits and edits[-1].endswith("Started.")
    # manager.send_to_approver replaces the older card only when it was never settled after it went out.
    assert float(mgr._cards_settled[9]) >= float(row["sent_at"])
