"""MCP tool annotations (destructiveHint / readOnlyHint) in the call classes (gate/callclass.py).

A destructive hint always holds the call; a read-only hint makes a call a read only when its name says
neither read nor change; no hint ever releases a call the name or arguments hold or name as a change."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from inkbox_claude import scopes_cli
from inkbox_claude.gate import callclass, carry, connections, permhook, scopes
from inkbox_claude.gate.callclass import HELD, READ, STEP

OWNER = "owner@example.com"
DESTRUCTIVE = {"destructiveHint": True, "readOnlyHint": False}
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False}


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


def req(status=None, schedule_id=None):
    return SimpleNamespace(id=7, status=dict(status or {}), schedule_id=schedule_id, chat_id="owner", scopes=[],
                           mode="telegram", sender="telegram:1", prompt="", original_message="", summary="")


@pytest.fixture
def hints(monkeypatch):
    table: dict = {}
    monkeypatch.setattr(scopes, "TOOL_HINTS", table)
    return table


def decide(name, args, *, from_owner=True, group=False, status=None, schedule_id=None):
    return permhook.decide(req(status, schedule_id), name, args, [name], from_owner=from_owner, protected=[OWNER],
                           manager=FakeManager(owner=from_owner, group=group), confirm_sends=True,
                           owner_handle=owner_handle)


# ---- reading the hints ---------------------------------------------------------------------------

class _Model:
    """The SDK's annotations model: python attribute names, the spec's names as aliases."""

    def __init__(self, **kw):
        self.kw = kw

    def model_dump(self, by_alias=False, exclude_none=False):
        names = {"destructive_hint": "destructiveHint", "read_only_hint": "readOnlyHint", "title": "title"}
        return {(names[k] if by_alias else k): v for k, v in self.kw.items() if not (exclude_none and v is None)}


def test_hints_are_read_in_every_shape():
    assert scopes.hints_of(_Model(destructive_hint=True, read_only_hint=False, title="Click")) == DESTRUCTIVE
    assert scopes.hints_of({"readOnlyHint": True}) == {"readOnlyHint": True}
    assert scopes.hints_of({"read_only_hint": True, "destructive_hint": None}) == {"readOnlyHint": True}
    assert scopes.hints_of(SimpleNamespace(destructive_hint=True)) == {"destructiveHint": True}
    assert scopes.hints_of(None) == {} and scopes.hints_of({"title": "x"}) == {}


def test_hints_load_from_the_file_next_to_the_registry(tmp_path, monkeypatch):
    path = tmp_path / "scopes.annotations.json"
    path.write_text(json.dumps({"crm": {"mcp__crm__list_people": {"destructiveHint": True},
                                        "mcp__crm__snapshot": {"title": "only a title"}}}))
    monkeypatch.setattr(scopes, "ANNOTATIONS_PATH", path)
    assert scopes.load_hints() == {"mcp__crm__list_people": {"destructiveHint": True}}
    path.write_text("not json")
    assert scopes.load_hints() == {}


def test_a_sync_keeps_what_an_unreached_server_had(tmp_path, monkeypatch):
    path = tmp_path / "scopes.annotations.json"
    path.write_text(json.dumps({"old": {"mcp__old__wipe": {"destructiveHint": True}}}))
    monkeypatch.setattr(scopes, "ANNOTATIONS_PATH", path)
    scopes_cli._write_hints({"crm": {"mcp__crm__delete_person": {"destructiveHint": True}}})
    kept = json.loads(path.read_text())
    assert set(kept) == {"old", "crm"}


# ---- a destructive hint always holds -------------------------------------------------------------

def test_a_destructive_hint_holds_a_call_whose_name_reads_in_others_and_background_work(hints):
    # Seeded as the permission hook decides today (gate/toolseed.py): a write only because of its server's mark,
    # held in other people's and background work, run in his own request (in a group too) as before.
    hints["mcp__crm__list_people"] = DESTRUCTIVE
    v = callclass.classify("mcp__crm__list_people", {})
    assert v.cls == STEP and v.kind == "write" and not v.sure
    from inkbox_claude.gate import toolclass
    assert toolclass.class_of("mcp__crm__list_people").kind == "marked"
    assert decide("mcp__crm__list_people", {}, from_owner=False)[0] == "defer"
    assert decide("mcp__crm__list_people", {}, schedule_id=3)[0] == "defer"
    # The owner's own request in a group: never held for a read
    # (2026-12-15: "any read i want you should never ask for permission"; tests/test_reads_never_ask.py).
    assert decide("mcp__crm__list_people", {}, group=True) == ("allow", "", "")
    # The owner's own request runs as it did before marks were read (2026-12-14: "Only others' and background").
    assert decide("mcp__crm__list_people", {}) == ("allow", "", "")


def test_a_destructive_hint_never_holds_a_step_in_the_owners_own_task(hints):
    hints["mcp__crm__update_note"] = DESTRUCTIVE
    assert callclass.classify("mcp__crm__update_note", {}, hints={}).cls == STEP
    assert decide("mcp__crm__update_note", {}) == ("allow", "", "")
    # Asked in a group it is still his own work: a card is for a hard write only (2026-12-23). Until then it was held.
    assert decide("mcp__crm__update_note", {}, group=True) == ("allow", "", "")
    assert decide("mcp__crm__update_note", {}, group=True, from_owner=False)[0] == "defer"      # someone else's there


@pytest.mark.parametrize("status", [{"suggestion_id": 4}, {"followup_id": 2}, {"goal_id": 1}, {"goal_proposal": 1}])
def test_a_destructive_hint_holds_proactive_work_the_owner_started(hints, status):
    hints["mcp__crm__update_note"] = DESTRUCTIVE
    assert decide("mcp__crm__update_note", {}, status=status)[0] == "defer"


def test_marks_apply_when_who_it_is_for_cannot_be_told(hints):
    hints["mcp__crm__update_note"] = DESTRUCTIVE

    class Broken(FakeStore):
        def thread_route(self, _chat):
            raise RuntimeError("store down")
    manager = FakeManager()
    manager.store = Broken()
    assert permhook.marks_apply(req(), manager, True) and permhook.marks_apply(req(), None, True)
    assert not permhook.marks_apply(req(), FakeManager(), True)
    assert permhook.decide(req(), "mcp__crm__update_note", {}, ["mcp__crm__update_note"], from_owner=True,
                           protected=[OWNER], manager=manager, confirm_sends=True, owner_handle=owner_handle)[0] == "defer"


def test_a_feed_never_runs_a_tool_marked_destructive(hints):
    hints["mcp__crm__update_note"] = DESTRUCTIVE
    hints["mcp__crm__list_people"] = DESTRUCTIVE
    assert decide("mcp__crm__update_note", {}, status={"feed_source": "mail"})[0] == "deny"
    assert decide("mcp__crm__list_people", {}, status={"feed_source": "mail"})[0] == "deny"
    assert decide("mcp__crm__list_more", {}, status={"feed_source": "mail"}) == ("allow", "", "")


def test_a_destructive_hint_keeps_the_names_own_held_kind(hints):
    hints["mcp__crm__delete_person"] = DESTRUCTIVE
    v = callclass.classify("mcp__crm__delete_person", {})
    assert v.cls == HELD and v.kind == "delete"


def test_a_destructive_hint_is_never_released_by_a_read_only_hint(hints):
    hints["mcp__crm__people"] = {"destructiveHint": True, "readOnlyHint": True}
    from inkbox_claude.gate import toolseed
    assert toolseed.propose("mcp__crm__people")["cls"] != "read"           # never seeded as a read
    assert callclass.classify("mcp__crm__people", {}).cls != READ
    assert decide("mcp__crm__people", {}, from_owner=False)[0] == "defer"   # the mark holds it for others


def test_without_hints_nothing_changes(hints):
    assert callclass.classify("mcp__crm__list_people", {}).cls == READ
    assert callclass.classify("mcp__crm__frobnicate", {}).cls == STEP


# ---- a read-only hint only where the name is unsure ----------------------------------------------

def test_a_read_only_hint_makes_a_verbless_name_a_read(hints):
    hints["mcp__crm__people_overlap"] = READ_ONLY
    v = callclass.classify("mcp__crm__people_overlap", {})
    assert v.cls == READ
    assert decide("mcp__crm__people_overlap", {}, from_owner=False)[0] == "allow"


@pytest.mark.parametrize("tool,args,cls", [
    ("mcp__crm__create_person", {}, STEP),                     # the name says it writes
    ("mcp__crm__update_record", {}, STEP),
    ("mcp__crm__delete_person", {}, HELD),                     # the name holds it
    ("mcp__crm__merge_records", {}, HELD),
    ("mcp__mail__send_gmail_message", {"to": "a@example.com", "body": "hi"}, HELD),
    ("mcp__crm__people", {"action": "delete"}, HELD),          # an action argument that deletes
    ("mcp__crm__records", {"action": "create"}, STEP),         # an action argument that writes
    ("mcp__crm__grant_role", {}, HELD),
])
def test_a_read_only_hint_never_releases_a_named_change(hints, tool, args, cls):
    hints[tool] = READ_ONLY
    assert callclass.classify(tool, args).cls == cls


def test_a_read_only_hint_on_a_named_write_still_asks_for_someone_else(hints):
    hints["mcp__mail__send_gmail_message"] = READ_ONLY
    assert decide("mcp__mail__send_gmail_message", {"to": "a@example.com", "body": "hi"})[0] == "defer"
    assert decide("mcp__mail__send_gmail_message", {"to": "a@example.com", "body": "hi"}, from_owner=False)[0] == "defer"


# ---- browser steps a server marks destructive are carried like the rest --------------------------

def test_a_marked_browser_step_can_be_carried_and_other_marked_calls_cannot():
    marked = callclass.Verdict(HELD, "marked", "x")
    assert carry._never("mcp__playwright__browser_click", {"element": "Next"}, marked) == ""
    assert carry._never("mcp__playwright__browser_close", {}, marked) == ""
    assert carry._never("mcp__playwright__browser_click", {"element": "Delete account"}, marked) != ""
    assert carry._never("mcp__crm__list_people", {}, marked) != ""


# ---- added connections ----------------------------------------------------------------------------

def test_an_added_connection_puts_a_hinted_tool_in_the_read_scope_only_when_its_name_is_unsure():
    assert connections._hinted_read("people_overlap", "crm", READ_ONLY)
    assert not connections._hinted_read("create_person", "crm", READ_ONLY)
    assert not connections._hinted_read("delete_person", "crm", READ_ONLY)
    assert not connections._hinted_read("people_overlap", "crm", {"readOnlyHint": True, "destructiveHint": True})
    assert not connections._hinted_read("people_overlap", "crm", {})
