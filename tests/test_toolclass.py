"""One table of tool classes (gate/toolclass.py): every decision reads it, nothing guesses from a tool's name.

Made-up tools and servers only. Each tool's name says the opposite of its class on purpose: a decider that still
reads names gets them wrong and fails here."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import (blockedwrites, callclass, heldcall, jevagent, permhook, prepare, readycard,
                                replydraft, settings, toolchat, toolclass, toolseed)
from inkbox_claude.gate.replay import worker
from inkbox_claude.gate.store import Store
from inkbox_claude.gate.toolclass import ALLOW, ALWAYS, ASK, HARD, NEVER, READ, WRITE

OWNER = "owner@example.com"
SOMEONE = "pat.quill@example.org"

# Names that lie about what the tools do.
READ_TOOL = "mcp__acme__delete_every_record"          # the table says: a read
HARD_TOOL = "mcp__acme__list_widgets"                 # the table says: a hard write that reaches people
WRITE_TOOL = "mcp__acme__send_blast"                  # the table says: a write
MANAGE_TOOL = "mcp__acme__manage_widget"              # argument rules decide
MAIL_SEND = "mcp__acme-mail__send_gmail_message"      # laid out as an email send only when the table says hard
PAGE_VISIT = "mcp__playwright__browser_navigate"      # its server marks it destructive; the table says read
REPLY = "mcp__acme-mail__reply_thread"
UNLISTED = "mcp__acme__brand_new_tool"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


@pytest.fixture
def table(tmp_path, real_tool_table, monkeypatch):
    store = Store(str(tmp_path / "gate.db"))
    toolclass.bind(store)
    monkeypatch.setattr(settings, "_store", store)
    settings.invalidate()
    put = lambda tool, cls, **kw: toolclass.set_class(tool, cls, by="test", store=store, **kw)  # noqa: E731
    put(READ_TOOL, READ)
    put(HARD_TOOL, HARD, kind="reach")
    put(WRITE_TOOL, WRITE)
    put(MAIL_SEND, HARD, kind="reach")
    put(PAGE_VISIT, READ)
    put(REPLY, HARD, kind="reach", rules=[{"id": "to_owner", "when": {"recipients": "owner_only"}, "class": WRITE}])
    put(MANAGE_TOOL, WRITE, rules=[
        {"id": "looks", "when": {"arg": "action", "in": ["get", "list"]}, "class": READ},
        {"id": "removes", "when": {"arg": "action", "in": ["delete"]}, "class": HARD, "kind": "delete"},
    ])
    yield store
    settings.invalidate()


# ---------------------------------------------------------------------------------------------
# the class comes from the table alone
# ---------------------------------------------------------------------------------------------

def test_the_class_of_a_call_is_the_tables_whatever_its_name_says(table):
    assert toolclass.class_of(READ_TOOL).cls == READ
    assert toolclass.class_of(HARD_TOOL).cls == HARD
    assert toolclass.class_of(WRITE_TOOL).cls == WRITE


def test_argument_rules_decide_in_order_with_the_tools_own_class_last(table):
    assert toolclass.class_of(MANAGE_TOOL, {"action": "get"}).cls == READ
    assert toolclass.class_of(MANAGE_TOOL, {"action": "delete"}).cls == HARD
    assert toolclass.class_of(MANAGE_TOOL, {"action": "rename"}).cls == WRITE
    assert toolclass.class_of(MANAGE_TOOL, {}).cls == WRITE
    owner_only = lambda r: all(owner_handle(x, []) for x in r)  # noqa: E731
    assert toolclass.class_of(REPLY, {"to": OWNER}, owner_only=owner_only).cls == WRITE
    assert toolclass.class_of(REPLY, {"to": SOMEONE}, owner_only=owner_only).cls == HARD


def test_a_tool_with_no_row_is_an_unclassified_hard_write_and_shown_as_one(table):
    c = toolclass.class_of(UNLISTED, {"anything": 1})
    assert c.cls == HARD and c.unclassified
    row = next(r for r in toolclass.listing([UNLISTED, READ_TOOL], store=table) if r["tool"] == UNLISTED)
    assert row["unclassified"] and row["class"] == HARD and row["permission"] == ASK
    assert permhook.decide(_req(), UNLISTED, {}, [UNLISTED], **_kw())[0] == "defer"


# ---------------------------------------------------------------------------------------------
# every decision point gives the table's answer
# ---------------------------------------------------------------------------------------------

def _cc(view):
    return {callclass.READ: READ, callclass.STEP: WRITE, callclass.HELD: HARD}[view.cls]


DECIDERS = {
    "callclass.classify": (lambda t, a: _cc(callclass.classify(t, a)), lambda c: c.cls),
    "permhook.classify": (lambda t, a: _cc(permhook.classify(t, a, owner_handle=owner_handle, protected=[OWNER])),
                          lambda c: c.cls),
    "permhook.unmarked_read": (lambda t, a: permhook.unmarked_read(t, a), lambda c: c.read),
    "prepare.is_read": (lambda t, a: prepare.is_read(t, a), lambda c: c.read),
    "blockedwrites.hard_write": (lambda t, a: blockedwrites.hard_write(t, a), lambda c: not c.read),
    "jevagent.is_write_tool": (lambda t, a: jevagent.is_write_tool(t),
                               lambda c: toolclass.can_change(c.tool)),
    "jevagent._reads_only": (lambda t, a: jevagent._reads_only(t, a), lambda c: c.read),
    "jevagent.is_destructive": (lambda t, a: jevagent.is_destructive(t, a), lambda c: c.hard and not c.send),
    "jevagent.is_outbound_message": (lambda t, a: jevagent.is_outbound_message(t, a), lambda c: c.send),
    "replay.is_read_call": (lambda t, a: worker.is_read_call(t, a), lambda c: c.read),
}
CALLS = [(READ_TOOL, {}), (HARD_TOOL, {}), (WRITE_TOOL, {}), (MANAGE_TOOL, {"action": "get"}),
         (MANAGE_TOOL, {"action": "delete"}), (MANAGE_TOOL, {"action": "rename"}), (UNLISTED, {}), (PAGE_VISIT, {})]


@pytest.mark.parametrize("decider", sorted(DECIDERS))
@pytest.mark.parametrize("call", CALLS, ids=[f"{t.split('__')[-1]}-{a.get('action', '')}" for t, a in CALLS])
def test_every_decision_point_gives_the_tables_answer(table, decider, call):
    tool, args = call
    fn, view = DECIDERS[decider]
    assert fn(tool, args) == view(toolclass.class_of(tool, args)), decider


def test_the_browser_read_test_and_the_send_layout_follow_the_table(table):
    assert callclass.browser_read_step(PAGE_VISIT, {"url": "https://example.org/"})
    toolclass.set_class(PAGE_VISIT, WRITE, by="test", store=table)
    # No row can make going to an address anything else (2026-12-24); any other use of the tool follows its row.
    assert callclass.browser_read_step(PAGE_VISIT, {"url": "https://example.org/"})
    assert not callclass.browser_read_step(PAGE_VISIT, {"url": "javascript:submit()"})
    assert replydraft.is_send_tool(MAIL_SEND)
    toolclass.set_class(MAIL_SEND, WRITE, by="test", store=table)
    assert not replydraft.is_send_tool(MAIL_SEND)


def test_a_cloud_scripts_operations_are_read_by_the_same_reader_as_its_rule():
    for op in ("ListBuckets", "DescribeInstances", "DownloadDBLogFilePortion", "DeleteBucket", "GetAndDeleteThing"):
        assert heldcall.is_read(op) == callclass.is_aws_read_op(op)


# Today's name-guessing classifiers, and the patterns they match with. Only the seeding command may call them
# (gate/toolseed.py); callclass and jevagent define them, and the connection split puts a new tool in a scope.
GUESSERS = re.compile(r"\b(callclass\.guess\(|guess_destructive|guess_outbound_message|guess_write_tool|"
                      r"guess_browser_read_step|guess_prepare_read\(|_WRITE_RE|_DESTRUCTIVE_RE|jevagent\._SEND_RE|"
                      r"_GLUED_READ_RE|prepare\._READ|prepare\._CHANGE)")
ALLOWED_TO_GUESS = {"toolseed.py", "callclass.py", "jevagent.py", "connections.py"}


def test_no_decision_point_calls_a_name_guesser_outside_the_seeding_command():
    root = Path(__file__).resolve().parents[1] / "inkbox_claude"
    found = []
    for path in root.rglob("*.py"):
        if path.name in ALLOWED_TO_GUESS:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if GUESSERS.search(line):
                found.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
    assert not found, "\n".join(found)


def test_the_connection_split_uses_its_guess_only_for_the_scope_a_new_tool_joins():
    text = (Path(__file__).resolve().parents[1] / "inkbox_claude" / "gate" / "connections.py").read_text()
    assert text.count("callclass.guess(") == 1 and "callclass.classify(" not in text


# ---------------------------------------------------------------------------------------------
# a read is never held: work-first, ordinary, group and scheduled runs
# ---------------------------------------------------------------------------------------------

class _Manager:
    def __init__(self, store, owner=True, group=False):
        self.store = store
        self.owner = owner
        self.group = group

    def _asked_by_owner(self, _req):
        return self.owner


def _req(status=None, *, schedule_id=None, chat_id="owner", rid=7):
    return SimpleNamespace(id=rid, status=dict(status or {}), schedule_id=schedule_id, chat_id=chat_id, scopes=[],
                           mode="telegram", sender="telegram:1", prompt="", original_message="", summary="", state="running")


def _kw(manager=None, *, from_owner=True, confirm_sends=True):
    return dict(from_owner=from_owner, protected=[OWNER], manager=manager, confirm_sends=confirm_sends,
                owner_handle=owner_handle)


@pytest.mark.parametrize("kind", ["ordinary", "someone else", "group", "scheduled"])
def test_a_read_is_never_held_in_any_kind_of_run(table, kind, monkeypatch):
    group = kind == "group"
    m = _Manager(table, owner=kind == "ordinary", group=group)
    monkeypatch.setattr(permhook, "_asked_in_group", lambda r, mgr: group)
    r = _req(schedule_id=5 if kind == "scheduled" else None, chat_id="tg:-100" if group else "owner")
    for tool, args in ((READ_TOOL, {"id": "x"}), (PAGE_VISIT, {"url": "https://example.org/"}),
                       (MANAGE_TOOL, {"action": "list"})):
        assert permhook.decide(r, tool, args, [tool], **_kw(m, from_owner=kind in ("ordinary", "scheduled"))) \
            == ("allow", "", ""), (kind, tool)


def _work_first(store):
    tid = store.create_task("Reply to a question", [])["id"]
    r = store.create_request(chat_id="owner", sender="feed", sender_name="Mail", mode="telegram", subject="",
                             original_message="", summary="Reply", scopes=[], prompt="", state="running", task_id=tid)
    status = {"feed_source": "mail", "prepare": {"kind": "reply", "item": {"key": "mail:m-1"},
                                                 readycard.MARK: {"ref": "mail:m-1"}}}
    store.set_state(r.id, "running", status=status)
    return store.get_request(r.id)


def test_tonight_a_page_visit_then_a_reply_leaves_the_reply_as_the_only_held_write(table, monkeypatch):
    # The page visit's server marks it destructive; the table says it is a read. It runs, unheld, unasked.
    from inkbox_claude.gate import scopes
    monkeypatch.setitem(scopes.TOOL_HINTS, PAGE_VISIT, {"destructiveHint": True})
    r = _work_first(table)
    m = _Manager(table, owner=False)
    allowed = [PAGE_VISIT, REPLY]
    visit = permhook.decide(r, PAGE_VISIT, {"url": "https://example.org/fact"}, allowed, **_kw(m, from_owner=False))
    assert visit == ("allow", "", "")
    reply_args = {"to": SOMEONE, "text": "Here is the answer."}
    held = permhook.decide(r, REPLY, reply_args, allowed, **_kw(m, from_owner=False))
    assert held[0] == "deny" and held[1].startswith(permhook.HELD_PREFIX)
    holds = prepare.holds_of((table.get_request(r.id).status or {}).get("prepare") or {})
    assert [(h["tool"], h["args"]) for h in holds] == [(REPLY, reply_args)]


def test_a_write_runs_in_a_work_first_run_and_a_hard_write_is_requested_on_the_card(table):
    r = _work_first(table)
    m = _Manager(table, owner=False)
    allowed = [WRITE_TOOL, HARD_TOOL]
    assert permhook.decide(r, WRITE_TOOL, {"text": "draft"}, allowed, **_kw(m, from_owner=False)) == ("allow", "", "")
    held = permhook.decide(r, HARD_TOOL, {"to": SOMEONE}, allowed, **_kw(m, from_owner=False))
    assert held[0] == "deny" and held[1].startswith(permhook.HELD_PREFIX)
    holds = prepare.holds_of(table.get_request(r.id).status["prepare"])
    assert [h["tool"] for h in holds] == [HARD_TOOL]


# ---------------------------------------------------------------------------------------------
# permissions per class, and per tool
# ---------------------------------------------------------------------------------------------

def _owner_decide(store, tool, args=None):
    return permhook.decide(_req(), tool, args or {}, [tool], **_kw(_Manager(store)))


def test_a_hard_write_asks_by_default_and_can_be_always_allowed_or_never(table):
    assert _owner_decide(table, HARD_TOOL)[0] == "defer"
    toolclass.set_class_permission(HARD, ALWAYS, by="test", store=table)
    assert _owner_decide(table, HARD_TOOL) == ("allow", "", "")
    toolclass.set_class_permission(HARD, NEVER, by="test", store=table)
    assert _owner_decide(table, HARD_TOOL)[0] == "deny"


def test_always_allow_never_reaches_someone_elses_request(table):
    toolclass.set_class_permission(HARD, ALWAYS, by="test", store=table)
    other = permhook.decide(_req(), HARD_TOOL, {}, [HARD_TOOL], **_kw(_Manager(table, owner=False), from_owner=False))
    assert other[0] == "defer"


def test_a_write_is_allowed_by_default_and_can_ask_or_never(table):
    assert _owner_decide(table, WRITE_TOOL) == ("allow", "", "")
    toolclass.set_class_permission(WRITE, ASK, by="test", store=table)
    assert _owner_decide(table, WRITE_TOOL)[0] == "defer"
    toolclass.set_class_permission(WRITE, NEVER, by="test", store=table)
    assert _owner_decide(table, WRITE_TOOL)[0] == "deny"


def test_a_read_has_no_permission_that_makes_it_ask(table):
    with pytest.raises(ValueError):
        toolclass.set_class_permission(READ, ASK, by="test", store=table)
    with pytest.raises(ValueError):
        toolclass.set_override(READ_TOOL, ASK, by="test", store=table)
    assert toolclass.permission_of(READ_TOOL).value == ALLOW


def test_a_tools_override_beats_its_class_and_a_rules_override_beats_the_tools(table):
    toolclass.set_override(HARD_TOOL, ALWAYS, by="test", store=table)
    assert _owner_decide(table, HARD_TOOL) == ("allow", "", "")
    toolclass.set_override(WRITE_TOOL, ASK, by="test", store=table)
    assert _owner_decide(table, WRITE_TOOL)[0] == "defer"
    toolclass.set_override(MANAGE_TOOL, NEVER, rule="removes", by="test", store=table)
    assert _owner_decide(table, MANAGE_TOOL, {"action": "delete"})[0] == "deny"
    assert _owner_decide(table, MANAGE_TOOL, {"action": "rename"}) == ("allow", "", "")
    toolclass.set_override(HARD_TOOL, None, by="test", store=table)
    assert _owner_decide(table, HARD_TOOL)[0] == "defer"


def test_a_merge_or_a_deploy_is_never_always_allowed(table):
    deploy = "mcp__acme__ship_it"
    toolclass.set_class(deploy, HARD, kind="release", by="test", store=table)
    with pytest.raises(ValueError):
        toolclass.set_override(deploy, ALWAYS, by="test", store=table)
    toolclass.set_class_permission(HARD, ALWAYS, by="test", store=table)
    assert toolclass.permission_of(deploy).value == ASK


def test_a_tool_always_rule_is_the_tables_override(table):
    from inkbox_claude.gate import alwaysrules
    v = callclass.classify(WRITE_TOOL, {})
    assert not alwaysrules.covers(table, WRITE_TOOL, v, {})
    row = alwaysrules.add(table, WRITE_TOOL, {})
    assert row and row["id"] == alwaysrules.OVERRIDE_ID + WRITE_TOOL
    assert toolclass.permission_of(WRITE_TOOL).source == "override"
    assert alwaysrules.covers(table, WRITE_TOOL, v, {})
    assert [r["tool"] for r in alwaysrules.rules(table)] == [WRITE_TOOL]
    assert alwaysrules.remove(table, row["id"]) is not None
    assert toolclass.permission_of(WRITE_TOOL).source == "class"


# ---------------------------------------------------------------------------------------------
# the console: changes take effect at once and are recorded
# ---------------------------------------------------------------------------------------------

def test_a_tool_the_table_does_not_hold_offers_always_allow_and_his_tap_ends_the_asking(table):
    # 2026-12-29: two cards for tools with no row carried no way to stop them asking ("all these things should
    # generally have always allow").
    from inkbox_claude.gate import alwaysrules
    own = "mcp__host__brand_new_note"
    for tool in (UNLISTED, own):
        assert toolclass.class_of(tool).unclassified and alwaysrules.offer(tool, {})
        assert permhook.decide(_req(), tool, {}, [tool], **_kw(_Manager(table)))[0] == "defer"
        row = alwaysrules.add(table, tool, {})
        assert row and row["id"] == alwaysrules.OVERRIDE_ID + tool
        assert toolclass.permission_of(tool, {}).value == ALWAYS
        assert permhook.decide(_req(), tool, {}, [tool], **_kw(_Manager(table)))[0] == "allow"
    # Someone else's request gets nothing from it.
    others = permhook.decide(_req(), UNLISTED, {}, [UNLISTED], **_kw(_Manager(table, owner=False), from_owner=False))
    assert others[0] != "allow"
    assert alwaysrules.remove(table, alwaysrules.OVERRIDE_ID + UNLISTED) is not None
    assert permhook.decide(_req(), UNLISTED, {}, [UNLISTED], **_kw(_Manager(table)))[0] == "defer"


def test_an_always_allow_tapped_on_one_call_never_covers_a_later_call_that_deletes_or_sends(table):
    # The tap is on a create; the tool also takes an action that deletes. The stored permission is the tool's, so the
    # test is made again on each call, with that call's own arguments.
    from inkbox_claude.gate import alwaysrules
    tool = "mcp__acme__manage_thing"
    decide = lambda args: permhook.decide(_req(), tool, args, [tool], **_kw(_Manager(table)))[0]  # noqa: E731
    assert decide({"action": "create"}) == "defer" and alwaysrules.offer(tool, {"action": "create"})
    assert alwaysrules.add(table, tool, {"action": "create"}) is not None
    assert decide({"action": "create"}) == "allow"
    assert decide({"action": "delete"}) == "defer"
    assert decide({"operation": "send"}) == "defer"
    assert decide({"action": "trash"}) == "defer" and decide({"action": "replace"}) == "defer"
    assert decide({"method": "DELETE"}) == "defer" and decide({"method": "GET"}) == "allow"
    assert toolclass.permission_of(tool, {"action": "delete"}).value == ASK
    assert toolclass.permission_of(tool, {"action": "create"}).value == ALWAYS
    # And one stored by hand for a tool whose name says it removes things lets nothing through.
    with pytest.raises(ValueError):
        toolclass.set_override("mcp__acme__delete_record", ALWAYS, by="test", store=table)
    table.set_setting(toolclass.OVERRIDES_SETTING, '[{"tool": "mcp__acme__delete_record", "rule": "", '
                                                   '"permission": "always_allow", "set_by": "hand", "set_at": 1}]')
    settings.invalidate()
    toolclass.invalidate()
    assert toolclass.permission_of("mcp__acme__delete_record", {}).value == ASK
    assert permhook.decide(_req(), "mcp__acme__delete_record", {}, ["mcp__acme__delete_record"],
                           **_kw(_Manager(table)))[0] == "defer"


@pytest.mark.parametrize("tool,args", [
    ("mcp__acme__merge_branch", {}), ("mcp__acme__deploy_site", {}), ("mcp__acme__send_blast_now", {}),
    ("mcp__acme__delete_record", {}), ("mcp__acme__grant_access", {}), ("mcp__acme__pay_invoice", {}),
    ("mcp__acme__manage_thing", {"action": "delete"}), ("mcp__acme__share_file", {}),
    ("mcp__host__merge_pr", {}), ("mcp__host__start_agent", {}), ("mcp__host__saved_text_share", {}),
    ("mcp__host__admin_set_setting", {}), ("mcp__host__send_message", {"to": SOMEONE, "text": "hi"}),
])
def test_an_unclassified_tool_that_may_reach_release_or_remove_is_asked_every_time(table, tool, args):
    from inkbox_claude.gate import alwaysrules
    toolclass.remove_class(tool, by="test", store=table) if toolclass.entry_for(tool, table) else None
    assert toolclass.class_of(tool, args).unclassified
    assert not alwaysrules.offer(tool, args)
    assert alwaysrules.add(table, tool, args) is None
    assert toolclass.permission_of(tool, args).value == ASK


def test_console_changes_take_effect_at_once_and_are_recorded(table):
    from inkbox_claude.console import tools as tooltable
    assert _owner_decide(table, WRITE_TOOL) == ("allow", "", "")
    out = tooltable.set_class(table, {"tool": WRITE_TOOL, "class": "hard_write", "kind": "delete"})
    assert out["tool"]["class"] == HARD and out["tool"]["set_by"] == "console"
    assert _owner_decide(table, WRITE_TOOL)[0] == "defer"
    tooltable.set_permission(table, {"class": "hard_write", "permission": "never"})
    assert _owner_decide(table, WRITE_TOOL)[0] == "deny"
    tooltable.set_override(table, {"tool": WRITE_TOOL, "permission": "always_allow"})
    assert _owner_decide(table, WRITE_TOOL) == ("allow", "", "")
    log = tooltable.changes(table)["changes"]
    assert [(c["what"], c["by"]) for c in log[:3]] == [("override", "console"), ("permission", "console"),
                                                      ("class", "console")]
    assert log[2]["before"]["class"] == WRITE and log[2]["after"]["class"] == HARD
    listed = tooltable.table(table, tool=WRITE_TOOL)["tools"][0]
    assert listed["permission"] == ALWAYS and listed["permission_source"] == "override"
    with pytest.raises(tooltable.ToolTableError):
        tooltable.set_permission(table, {"class": "read", "permission": "ask"})


def test_a_change_in_another_process_shows_up_on_the_next_read(table, tmp_path):
    other = Store(str(tmp_path / "gate.db"))
    toolclass.set_class(READ_TOOL, HARD, by="another process", store=other)
    toolclass.invalidate()
    assert toolclass.class_of(READ_TOOL).cls == HARD


# ---------------------------------------------------------------------------------------------
# chat: the owner, in his direct chat; tightening at once, loosening only by his press
# ---------------------------------------------------------------------------------------------

CHANGE = toolchat.CHANGE_TOOL


def _chat(store, args, *, chat_id="owner", owner=True, status=None):
    m = _Manager(store, owner=owner)
    r = _req(status, chat_id=chat_id)
    return permhook.decide(r, CHANGE, args, [CHANGE], **_kw(m, from_owner=owner)), r, m


def test_tightening_from_his_direct_chat_is_made_at_once(table):
    args = {"what": "class", "tool": "send blast", "to": "hard_write"}
    decision, r, m = _chat(table, args)
    assert decision == ("allow", "", "")
    text = toolchat.apply(args, allowed=toolchat.owner_direct(r, m, True), approved=False)
    assert text.startswith("Changed:") and "\n" not in text
    assert toolclass.class_of(WRITE_TOOL).cls == HARD
    assert toolclass.changes(store=table)[0]["by"] == toolchat.BY


def test_loosening_goes_to_him_as_a_card_and_only_his_press_applies_it(table):
    args = {"what": "class", "tool": HARD_TOOL, "to": "read"}
    decision, r, m = _chat(table, args)
    assert decision[0] == "defer" and decision[2] == "destructive"
    assert toolchat.apply(args, allowed=True, approved=False).startswith("Not changed")
    assert toolclass.class_of(HARD_TOOL).cls == HARD
    shown = heldcall.describe(CHANGE, args)
    assert shown["button"] == "Make it a read" and "from hard write to read" in shown["lines"][0]
    r.status.update({"deferred": {"id": "call-1", "name": CHANGE, "input": dict(args), "kind": "destructive"},
                     "deferred_decision": {"id": "call-1", "allow": True}})
    assert toolchat.approved_call(r, args)
    assert toolchat.apply(args, allowed=True, approved=True).startswith("Changed:")
    assert toolclass.class_of(HARD_TOOL).cls == READ


@pytest.mark.parametrize("args", [
    {"what": "permission", "of_class": "hard_write", "to": "always_allow"},
    {"what": "override", "tool": HARD_TOOL, "to": "always_allow"},
    {"what": "class", "tool": WRITE_TOOL, "to": "read"},
])
def test_every_loosening_is_held(table, args):
    assert _chat(table, args)[0][0] == "defer"


def test_a_permission_a_tool_cannot_take_is_refused_in_plain_words(table):
    decision = _chat(table, {"what": "override", "tool": WRITE_TOOL, "to": "always_allow"})[0]
    assert decision[0] == "deny" and "may be: allow, ask, never" in decision[1]


def test_lifting_a_never_is_a_loosening(table):
    toolclass.set_class_permission(WRITE, NEVER, by="test", store=table)
    assert _chat(table, {"what": "permission", "of_class": "write", "to": "ask"})[0][0] == "defer"
    assert _chat(table, {"what": "permission", "of_class": "write", "to": "never"})[0] == ("allow", "", "")


@pytest.mark.parametrize("chat_id", ["owner", "tg:700100", "imessage:conv-1", "conv-1", "console:owner"])
def test_his_own_direct_chat_is_his_own_however_the_request_records_it(table, chat_id):
    """A request he types on Telegram is kept under his Telegram chat's own id, not "owner": it is still his direct chat
    (2026-12-20: "always allow this action", typed in his own chat, was refused as not his direct chat)."""
    m = _Manager(table)
    m.approver_telegram_id, m.approver_conv = "700100", "conv-1"
    args = {"what": "class", "tool": WRITE_TOOL, "to": "hard_write"}        # a tightening: made at once
    r = _req(chat_id=chat_id)
    assert toolchat.owner_direct(r, m, True)
    assert permhook.decide(r, CHANGE, args, [CHANGE], **_kw(m))[0] != "deny"


@pytest.mark.parametrize("chat_id", ["tg:-100777", "tg:999", "imessage:someone-else", "sms:15550001111", ""])
def test_no_other_chat_is_his_direct_chat(table, chat_id):
    m = _Manager(table)
    m.approver_telegram_id, m.approver_conv = "700100", "conv-1"
    r = _req(chat_id=chat_id)
    assert not toolchat.owner_direct(r, m, True)
    assert permhook.decide(r, CHANGE, {"what": "class", "tool": WRITE_TOOL, "to": "hard_write"}, [CHANGE], **_kw(m)) \
        == ("deny", toolchat.REFUSAL, "commander_only")


@pytest.mark.parametrize("where", ["group", "someone else", "a feed item", "a schedule"])
def test_a_group_someone_else_or_background_work_cannot_change_anything(table, where):
    args = {"what": "class", "tool": WRITE_TOOL, "to": "hard_write"}
    status = {"feed_source": "mail", "prepare": {"item": {"key": "k"}}} if where == "a feed item" else None
    m = _Manager(table, owner=where != "someone else")
    r = _req(status, chat_id="tg:-100" if where == "group" else "owner",
             schedule_id=3 if where == "a schedule" else None)
    decision = permhook.decide(r, CHANGE, args, [CHANGE], **_kw(m, from_owner=where != "someone else"))
    assert decision[0] == "deny"
    assert toolchat.apply(args, allowed=toolchat.owner_direct(r, m, where != "someone else"), approved=True) \
        == toolchat.REFUSAL
    assert toolclass.class_of(WRITE_TOOL).cls == WRITE


def test_the_lookup_answers_in_card_words(table):
    text = toolchat.lookup({"tool": "list widgets"}, allowed=True)
    lines = text.splitlines()
    assert lines[0] == "Tool classes: what list widgets is"
    assert "hard write" in lines[1] and "asks first" in lines[1] and "mcp__" not in text
    assert toolchat.lookup({}, allowed=False) == toolchat.REFUSAL
    summary = toolchat.lookup({}, allowed=True)
    assert "Hard writes: asks first" in summary and "Reads: allowed" in summary
    assert " - " not in summary.replace("\n- ", "\n")


# ---------------------------------------------------------------------------------------------
# seeding: today's verdicts on a made-up registry, and where today's deciders disagree
# ---------------------------------------------------------------------------------------------

MADE_UP = ["mcp__acme__list_widgets", "mcp__acme__get_widget", "mcp__acme__create_widget",
           "mcp__acme__delete_widget", "mcp__acme__send_email", "mcp__acme__manage_event",
           "mcp__aws-acme__aws___run_script", "mcp__github__push_files", "mcp__playwright__browser_navigate",
           "mcp__playwright__browser_click", "mcp__acme__list_deployments", "mcp__host__set_followup",
           "mcp__host__vault_read", "mcp__host__send_message", "Read", "WebFetch"]
PROBES = [{}, {"to": SOMEONE}, {"to": OWNER}, {"action": "delete"}, {"action": "get"}, {"branch": "main"},
          {"branch": "feature-x"}, {"attendees": [SOMEONE]}, {"element": "Submit order"},
          {"code": 'r = await call_boto3(service_name="s3", operation_name="ListBuckets", params={})'},
          {"code": 'r = await call_boto3(service_name="s3", operation_name="DeleteBucket", params={})'}]


def test_seeding_reproduces_todays_verdicts_on_a_made_up_registry(table):
    rep = toolseed.seed(table, tools=MADE_UP)
    assert rep["written"] + len(rep["kept"]) == len(MADE_UP)
    assert sorted(rep["kept"]) == sorted({HARD_TOOL, PAGE_VISIT} & set(MADE_UP))     # set by the test, kept
    for tool in rep["kept"]:
        table.upsert_tool_class(toolseed.propose(tool))
    toolclass.invalidate()
    owner_only = lambda r: all(owner_handle(x, []) for x in r)  # noqa: E731
    for tool in MADE_UP:
        for args in PROBES:
            if "action" in args and not toolseed._dispatches(tool):
                continue        # an action argument is read only for a tool that dispatches on one (manage_...)
            if "attendees" in args and not ({"event", "calendar"} & set(tool.split("_")) or toolseed._dispatches(tool)):
                continue        # guests are read only on a tool that can carry them
            want = toolseed.today(tool, args, owner_only=owner_only)[0]
            assert toolclass.class_of(tool, args, owner_only=owner_only).cls == want, (tool, args)


def test_seeding_corrects_a_page_visit_held_for_its_servers_mark_and_reports_it(table, monkeypatch):
    from inkbox_claude.gate import scopes
    monkeypatch.setitem(scopes.TOOL_HINTS, PAGE_VISIT, {"destructiveHint": True})
    rep = toolseed.seed(table, tools=[PAGE_VISIT, "mcp__acme__sync_ledger"])
    assert toolclass.class_of(PAGE_VISIT).cls == READ
    lines = {d["tool"]: d["lines"] for d in rep["disagreements"]}
    assert any("marks it destructive" in line for line in lines[PAGE_VISIT])
    assert any(u["tool"] == "mcp__acme__sync_ledger" for u in rep["unsure"]) or \
        "mcp__acme__sync_ledger" in lines
    text = toolseed.text_report(rep)
    assert "deciders disagree" in text and "not sure" in text


def test_a_later_seed_never_overwrites_what_the_owner_set(table):
    toolseed.seed(table, tools=[READ_TOOL])
    assert toolclass.entry_for(READ_TOOL, table)["set_by"] == "test"
    rep = toolseed.seed(table, tools=[READ_TOOL])
    assert rep["kept"] == [READ_TOOL]
    assert toolclass.class_of(READ_TOOL).cls == READ


def test_every_tool_the_instance_has_is_listed_for_seeding():
    tools = toolseed.instance_tools()
    assert toolchat.CHANGE_TOOL in tools and toolchat.LOOKUP_TOOL in tools
    assert "mcp__host__send_message" in tools and "Read" in tools
    assert toolseed.propose(toolchat.CHANGE_TOOL)["cls"] == HARD
    assert toolseed.propose(toolchat.LOOKUP_TOOL)["cls"] == READ


# ---------------------------------------------------------------------------------------------
# a first start seeds an empty table by itself (a new instance, the replay's restored copy)
# ---------------------------------------------------------------------------------------------

SEARCH = "mcp__acme-mail__search_messages"
MADE_UP_REGISTRY = [SEARCH, "mcp__acme-mail__send_email", "mcp__acme__create_widget", "Read"]


@pytest.fixture
def empty(tmp_path, real_tool_table, monkeypatch):
    store = Store(str(tmp_path / "fresh.db"))
    toolclass.bind(store)
    monkeypatch.setattr(settings, "_store", store)
    monkeypatch.setattr(toolseed, "_registry_tools", lambda: list(MADE_UP_REGISTRY))
    settings.invalidate()
    yield store


def test_a_start_with_an_empty_table_seeds_it_and_a_read_is_a_read(empty, caplog):
    assert toolclass.class_of(SEARCH).unclassified
    with caplog.at_level("INFO"):
        rep = toolseed.seed_if_empty(empty, where="gate start")
    assert rep and rep["written"] == len(MADE_UP_REGISTRY)
    assert toolclass.class_of(SEARCH).cls == READ
    assert toolclass.class_of("mcp__acme-mail__send_email", {"to": SOMEONE}).cls == HARD
    line = next(r.getMessage() for r in caplog.records if "tool table was empty" in r.getMessage())
    assert "seeded 4 tools" in line and "read" in line and "hard write" in line
    assert empty.settings().get(toolseed.SEEDING_CLAIM) is None        # the claim is handed back


def test_a_start_with_any_row_changes_nothing(empty):
    toolclass.set_class(SEARCH, HARD, by="the owner", store=empty)
    assert toolseed.seed_if_empty(empty) is None
    assert [r["tool"] for r in empty.tool_classes()] == [SEARCH]
    assert toolclass.class_of(SEARCH).cls == HARD
    assert toolclass.class_of("mcp__acme__create_widget").unclassified


def test_only_one_start_seeds_one_database(empty):
    assert empty.claim_setting(toolseed.SEEDING_CLAIM, "another start")
    assert toolseed.seed_if_empty(empty) is None and empty.tool_classes() == []
    # A claim left by a start that died goes stale; the next start seeds.
    empty._db.execute("UPDATE settings SET updated_at=0 WHERE name=?", (toolseed.SEEDING_CLAIM,))
    empty._db.commit()
    assert toolseed.seed_if_empty(empty)["written"] == len(MADE_UP_REGISTRY)


def test_the_replay_set_up_seeds_its_copy_so_a_search_is_a_read(empty):
    assert not worker.is_read_call(SEARCH, {"query": "invoice"})
    worker.seed_copy(empty)
    assert worker.is_read_call(SEARCH, {"query": "invoice"})
    assert not worker.is_read_call("mcp__acme-mail__send_email", {"to": SOMEONE, "text": "hi"})


def test_with_no_registry_nothing_is_seeded_and_nothing_raises(tmp_path, real_tool_table, monkeypatch, caplog):
    from inkbox_claude.gate import scopes
    store = Store(str(tmp_path / "no-registry.db"))
    monkeypatch.setattr(scopes, "SCOPES", {})
    with caplog.at_level("WARNING"):
        assert toolseed.seed_if_empty(store) is None
    assert store.tool_classes() == []
    assert any("registry could not be read" in r.getMessage() for r in caplog.records)

    class Broken:
        def tool_classes(self):
            raise RuntimeError("no database")
    assert toolseed.seed_if_empty(Broken()) is None
    assert toolseed.seed_if_empty(None) is None


TASK_READ, TASK_UPDATE = "mcp__host__task_read", "mcp__host__task_update"


def test_a_start_gives_its_own_new_tools_the_class_declared_with_them(empty, caplog):
    # 2026-12-29: both shipped with their class declared in hosttools; the live table had no row for either, so
    # reading a task and noting what a run had done each asked for his yes.
    toolclass.set_class(SEARCH, READ, by="the owner", store=empty)
    assert toolclass.class_of(TASK_READ).unclassified and toolclass.class_of(TASK_UPDATE).unclassified
    with caplog.at_level("INFO"):
        toolseed.seed_at_start(empty, where="gate start")
    assert toolclass.class_of(TASK_READ).cls == READ and not toolclass.class_of(TASK_READ).unclassified
    update = toolclass.class_of(TASK_UPDATE, {"done": "checked the build"})
    assert update.cls == WRITE and toolclass.permission_of(TASK_UPDATE, {}, update).value == ALLOW
    assert {r["set_by"] for r in empty.tool_classes() if r["tool"] in (TASK_READ, TASK_UPDATE)} == {toolclass.SEEDED}
    line = next(r.getMessage() for r in caplog.records if "had no row" in r.getMessage())
    assert "task_read (read)" in line and "task_update (write)" in line
    for name in (TASK_READ, TASK_UPDATE):
        assert permhook.decide(_req(), name, {}, [name], **_kw(_Manager(empty)))[0] == "allow"


def test_a_start_touches_no_row_that_exists_and_no_tool_that_is_not_its_own(empty):
    toolclass.set_class(TASK_UPDATE, HARD, by="the owner", store=empty)
    assert TASK_UPDATE not in toolseed.seed_own_missing(empty)
    assert toolclass.class_of(TASK_UPDATE).cls == HARD                 # his own setting stays
    assert toolclass.class_of("mcp__acme__create_widget").unclassified  # someone else's tool stays unclassified
    assert all(r["tool"].startswith(("mcp__host__", "mcp__inkbox__")) for r in empty.tool_classes())
    assert toolseed.seed_own_missing(empty) == []                      # a second start has nothing left to write


def test_an_own_tool_with_no_declared_class_stays_a_hard_write_and_is_named(empty, monkeypatch, caplog):
    toolclass.set_class(SEARCH, READ, by="the owner", store=empty)
    monkeypatch.setattr(toolseed, "own_tools", lambda: ["mcp__host__made_up_thing"])
    monkeypatch.setattr(toolseed, "propose", lambda t: {"tool": t, "cls": READ, "kind": "", "rules": [], "sure": False})
    with caplog.at_level("WARNING"):
        assert toolseed.seed_own_missing(empty) == []
    assert toolclass.class_of("mcp__host__made_up_thing").unclassified
    assert any("made_up_thing" in r.getMessage() for r in caplog.records)


def test_an_empty_table_is_left_to_the_whole_seed_and_nothing_raises(empty):
    assert toolseed.seed_own_missing(empty) == [] and empty.tool_classes() == []
    assert toolseed.seed_own_missing(None) == []

    class Broken:
        def tool_classes(self):
            raise RuntimeError("no database")
    assert toolseed.seed_own_missing(Broken()) == []


def test_the_suite_never_seeds_by_itself():
    # Under the suite's stand-in (tests/conftest.py) every gate start would otherwise seed thousands of rows.
    assert toolclass._seeded_stand_in is not None
    assert toolseed.seed_if_empty(object()) is None
    assert toolseed.seed_own_missing(object()) == []


# ---------------------------------------------------------------------------------------------
# seeding never changes what stops for his yes: where today's deciders disagree, the permission hook decides
# ---------------------------------------------------------------------------------------------

def test_a_list_deployments_read_stays_a_read_and_is_flagged_not_sure():
    tool = "mcp__acme-deploy__list_deployments"
    said = toolseed.todays_answers(tool)
    assert said["permission hook"] == "read" and said["confirm-first test"] == "hard write"
    row = toolseed.propose(tool)
    assert row["cls"] == READ and not row["sure"] and "disagree" in row["why"]
    assert toolclass.class_of(tool, {}).read


def test_a_tool_the_hook_holds_stays_held_though_most_deciders_call_it_a_read(monkeypatch):
    from inkbox_claude.gate import scopes
    tool = "mcp__acme-leads__agent_find_prospects"
    monkeypatch.setitem(scopes.TOOL_HINTS, tool, {"destructiveHint": True})
    said = toolseed.todays_answers(tool)
    assert said["permission hook"] != "read" and said["Jev engine write test"] == "read"
    row = toolseed.propose(tool)
    assert row["cls"] != READ and not row["sure"] and "disagree" in row["why"]
    toolseed._cached.cache_clear()
    others = permhook.decide(_req(), tool, {}, [tool], **_kw(_Manager(None, owner=False), from_owner=False))
    assert others[0] == "defer"                                  # held for other people's work, as today
    assert permhook.decide(_req(), tool, {}, [tool], **_kw(_Manager(None)))[0] == "allow"   # his own: runs, as today


@pytest.mark.slow
def test_over_the_whole_registry_no_read_of_the_hook_is_seeded_otherwise_and_nothing_it_holds_is_a_read():
    wrong = []
    for tool in toolseed.instance_tools():
        if tool in toolseed.BUILTINS or tool.startswith(("mcp__host__", "mcp__inkbox__")) or toolseed._content_kind(tool):
            continue
        hook_read = toolseed.hook_today(tool)[0] == READ
        seeded_read = toolseed.propose(tool)["cls"] == READ
        if hook_read != seeded_read:
            wrong.append(f"{tool}: hook {'read' if hook_read else 'not a read'}, seeded {toolseed.propose(tool)['cls']}")
    assert not wrong, "\n".join(wrong[:20])


def test_a_label_change_on_the_items_email_waits_for_his_press_in_a_work_first_run(table):
    label = "mcp__acme-mail__modify_gmail_message_labels"
    toolclass.set_class(label, WRITE, by="test", store=table)          # a sure write in the table
    r = _work_first(table)
    m = _Manager(table, owner=False)
    args = {"message_id": "m-1", "add_label_ids": ["Done"]}
    held = permhook.decide(r, label, args, [label], **_kw(m, from_owner=False))
    assert held[0] == "deny" and held[1].startswith(permhook.HELD_PREFIX)
    assert [h["tool"] for h in prepare.holds_of(table.get_request(r.id).status["prepare"])] == [label]



# -- a write outside the run's access is asked of him, never given up on ----------------------------------

OUTSIDE = "mcp__docs__copy_file"        # a connection's write tool that no access carries


def test_his_own_request_asks_for_a_write_it_was_not_given(table):
    """2026-12-21: a run with write access to a drive tried to copy a file; the copy tool was in no access, so it was
    refused, the access ask had nothing to name, and the run ended "Blocked". It is held for his yes instead."""
    toolclass.set_class(OUTSIDE, WRITE, by="test", store=table)
    m = _Manager(table)
    decision = permhook.decide(_req(chat_id="tg:-100777"), OUTSIDE, {"file_id": "f1"}, [WRITE_TOOL], **_kw(m))
    assert decision == ("defer", permhook.OUTSIDE_WRITE_REASON, "destructive")


def test_a_hard_write_it_was_not_given_is_asked_too(table):
    toolclass.set_class(OUTSIDE, HARD, by="test", store=table)
    assert permhook.decide(_req(), OUTSIDE, {}, [WRITE_TOOL], **_kw(_Manager(table)))[0] == "defer"


@pytest.mark.parametrize("who", ["someone else", "a schedule", "a feed item"])
def test_nobody_elses_work_gets_a_write_outside_its_access_asked(table, who):
    toolclass.set_class(OUTSIDE, WRITE, by="test", store=table)
    m = _Manager(table, owner=who != "someone else")
    status = {"feed_source": "mail"} if who == "a feed item" else None
    r = _req(status, schedule_id=3 if who == "a schedule" else None)
    assert permhook.decide(r, OUTSIDE, {}, [WRITE_TOOL], **_kw(m, from_owner=who != "someone else"))[0] == "deny"


def test_a_read_or_a_never_or_his_own_host_tool_outside_access_is_not_held(table):
    m = _Manager(table)
    toolclass.set_class("mcp__docs__list_files", READ, by="test", store=table)
    assert permhook.decide(_req(), "mcp__docs__list_files", {}, [WRITE_TOOL], **_kw(m))[0] != "defer"
    toolclass.set_class(OUTSIDE, WRITE, by="test", store=table)
    toolclass.set_override(OUTSIDE, NEVER, by="test", store=table)
    assert permhook.decide(_req(), OUTSIDE, {}, [WRITE_TOOL], **_kw(m))[0] == "deny"
    assert permhook.decide(_req(), "mcp__host__admin_set", {}, [WRITE_TOOL], **_kw(m))[0] == "deny"

