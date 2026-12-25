"""Reads never ask (2026-12-15).

The owner: "any read i want you should never ask for permission, you should just deliver it"; and of the people in
a role: "any read they ask for in these should not hassle me". Writes, sends and deletes still ask exactly as before;
a read outside someone's roles stays outside; owner-only scopes stay the owner's.

Every path a read used to ask on is replayed here: a read outside the scopes a run started with, a server's
destructive mark on a read, a grant made mid-run that the run's own tool list did not know about, a question that
asks him whether to read or to look something up, the other engine's delete check on a read-named tool, the run's
own browser output read back, and a request guessed one read beyond its asker's roles."""

from __future__ import annotations

import os
import tempfile

import pytest

from inkbox_claude.gate import callclass, jevagent, outcomes, ownernamed, permhook, scopes
from inkbox_claude.gate.manager import role_access_left_out
from inkbox_claude.gate.store import Store

HUB_GET = "mcp__hubx__hub_get_member"
HUB_LIST = "mcp__hubx__hub_list_roles"
HUB_UPDATE = "mcp__hubx__hub_roster_update_member"
HUB_REMOVE = "mcp__hubx__hub_leadership_remove"
HUB_NOTE = "mcp__hubx__hub_update_note"
HUB_UNSCOPED = "mcp__hubx__hub_get_photo_meta"
MAIL_SEARCH = "mcp__mailx__search_messages"
MAIL_SEND = "mcp__mailx__send_message"
DRIVE_EDIT = "mcp__mailx__update_doc"
OTHER_UNSCOPED = "mcp__nowhere__get_thing"
VAULT_SEARCH = "mcp__host__vault_search"
DESTRUCTIVE = {"destructiveHint": True, "readOnlyHint": False}
OWNER = "owner@example.com"

TEST_SCOPES = {
    "hubx_read": {"tools": [HUB_GET, HUB_LIST], "read": True, "description": "Read the hub"},
    "hubx_write": {"tools": [HUB_UPDATE, HUB_REMOVE, HUB_NOTE], "read": False, "description": "Change the hub"},
    "mailx_read": {"tools": [MAIL_SEARCH], "read": True, "description": "Read the mailbox"},
    "mailx_write": {"tools": [MAIL_SEND, DRIVE_EDIT], "read": False, "description": "Send from the mailbox"},
    "vault:projects/sample": {"tools": [VAULT_SEARCH], "read": True, "description": "Sample notes",
                              "vault_paths": ["Projects/Sample/"]},
}


@pytest.fixture
def registry(monkeypatch):
    for name, spec in TEST_SCOPES.items():
        monkeypatch.setitem(scopes.SCOPES, name, spec)
    added = [n for n, s in TEST_SCOPES.items() if s["read"] and n not in scopes.READ_SCOPES]
    scopes.READ_SCOPES.extend(added)
    hints: dict = {}
    monkeypatch.setattr(scopes, "TOOL_HINTS", hints)
    monkeypatch.setattr(callclass, "_REGISTRY_READ", None)
    yield hints
    for n in added:
        scopes.READ_SCOPES.remove(n)
    callclass._REGISTRY_READ = None


@pytest.fixture
def store():
    path = tempfile.mktemp(suffix=".db")
    s = Store(path)
    yield s
    try:
        os.remove(path)
    except OSError:
        pass


class Manager:
    """What the permission hook reads from the gateway: the store, who asked, and where task notes go."""

    def __init__(self, store, *, owner: bool, group: bool = False):
        self.store = store
        self.owner = owner
        self.notes: list = []
        if group:
            store.thread_route = lambda _chat: {"meta": {"conversation_kind": "group", "group_title": "Board"}}

    def _asked_by_owner(self, _req):
        return self.owner

    def task_note(self, req, kind, text, state=None):
        self.notes.append((kind, text))


def make_request(store, scopes_, *, sender="telegram:1", status=None, chat_id="owner"):
    task = store.create_task("reads")
    req = store.create_request(chat_id=chat_id, sender=sender, sender_name="Asker", mode="telegram", subject="",
                               original_message="look it up", summary="look it up", scopes=list(scopes_),
                               prompt="look it up", state="approved", task_id=task["id"])
    store.set_state(req.id, "running", status=dict(status or {}))
    return store.get_request(req.id)


def allowed_for(scope_names):
    out = {"mcp__host__request_access", outcomes.ASK_TOOL}
    for n in scope_names:
        out.update(TEST_SCOPES[n]["tools"])
    return out


def decide(req, name, args, manager, *, from_owner, allowed):
    return permhook.decide(req, name, args, allowed, from_owner=from_owner, protected=[OWNER], manager=manager,
                           confirm_sends=True, owner_handle=lambda v, _p: str(v).lower() == OWNER)


def member(store, role_scopes, handle="telegram:222"):
    store.set_role("execs", list(role_scopes))
    p = store.create_person(display="Member", role="execs")
    store.add_contact(p["id"], "telegram", handle)
    return handle


# ---- the owner's own request ----------------------------------------------------------------------------------

def test_an_owner_read_whose_scope_was_not_preselected_runs_without_a_card(registry, store):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"])
    decision, reason, kind = decide(req, MAIL_SEARCH, {"query": "invite"}, m, from_owner=True,
                                    allowed=allowed_for(["hubx_read"]))
    assert (decision, kind) == ("allow", "owner_read")
    fresh = store.get_request(req.id)
    assert "mailx_read" in fresh.scopes                                        # granted in the run, not asked
    assert fresh.status["reads_granted"] == ["mailx_read"]
    assert not any(k in fresh.status for k in ("access_request", "confirm", "deferred"))
    # The next call to the same system, in the same run, runs too: the run's tool list knew nothing of it.
    assert decide(fresh, MAIL_SEARCH, {"query": "more"}, m, from_owner=True,
                  allowed=allowed_for(["hubx_read"])) == ("allow", "", "")


def test_an_owner_read_in_a_group_runs_without_a_card(registry, store):
    m = Manager(store, owner=True, group=True)
    req = make_request(store, ["hubx_read"], chat_id="group-1")
    assert decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=False,
                  allowed=allowed_for(["hubx_read"]))[0] == "allow"


def test_an_owner_read_of_a_tool_in_no_scope_runs_when_its_server_is_loaded(registry, store):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"])
    assert decide(req, HUB_UNSCOPED, {}, m, from_owner=True, allowed=allowed_for(["hubx_read"]))[0] == "allow"
    # A server this run never loaded: refused as before (it cannot be called anyway), never asked.
    assert decide(req, OTHER_UNSCOPED, {}, m, from_owner=True, allowed=allowed_for(["hubx_read"]))[0] == "deny"


def test_a_server_mark_never_holds_the_owners_read_on_any_channel(registry, store):
    registry[HUB_GET] = DESTRUCTIVE
    registry["mcp__playwright__browser_navigate"] = DESTRUCTIVE
    for group in (False, True):
        m = Manager(store, owner=True, group=group)
        req = make_request(store, ["hubx_read"], chat_id="group-1" if group else "owner")
        allowed = allowed_for(["hubx_read"]) | {"mcp__playwright__browser_navigate"}
        assert decide(req, HUB_GET, {"id": 3}, m, from_owner=not group, allowed=allowed) == ("allow", "", "")
        assert decide(req, "mcp__playwright__browser_navigate", {"url": "https://example.com/roster"}, m,
                      from_owner=not group, allowed=allowed) == ("allow", "", "")


def test_the_owners_vault_read_in_a_group_is_refused_to_the_run_never_asked(registry, store):
    m = Manager(store, owner=True, group=True)
    req = make_request(store, ["hubx_read"], chat_id="group-1")
    decision, _reason, kind = decide(req, VAULT_SEARCH, {"query": "x"}, m, from_owner=False,
                                     allowed=allowed_for(["hubx_read"]))
    assert decision == "deny" and kind == "scope"
    assert not any(s.startswith("vault") for s in store.get_request(req.id).scopes)


def test_the_owners_vault_read_is_granted_and_opens_with_the_next_run(registry, store):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"])
    decision, reason, kind = decide(req, VAULT_SEARCH, {"query": "x"}, m, from_owner=True,
                                    allowed=allowed_for(["hubx_read"]))
    assert (decision, kind) == ("deny", "scope") and "Granted" in reason
    fresh = store.get_request(req.id)
    # access_granted plus a scope refusal is what makes the gateway run it again with the notes loaded.
    granted = fresh.status["reads_granted"]
    assert len(granted) == 1 and granted[0].startswith("vault") and granted[0] in fresh.scopes
    assert granted[0] in fresh.status["access_granted"]


def test_the_owners_write_outside_the_run_is_decided_exactly_as_before(registry, store):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"])
    decision, reason, kind = decide(req, DRIVE_EDIT, {"title": "x"}, m, from_owner=True,
                                    allowed=allowed_for(["hubx_read"]))
    assert (decision, kind) == ("deny", "scope") and "request_access" in reason
    assert "mailx_write" not in store.get_request(req.id).scopes


@pytest.mark.parametrize("status", [{"suggestion_id": 4}, {"followup_id": 2}, {"goal_id": 1}])
def test_proactive_work_is_unchanged(registry, store, status):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"], status=status)
    decision, _r, kind = decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=True,
                                allowed=allowed_for(["hubx_read"]))
    assert decision == "deny" and kind == "scope"


def test_a_write_by_the_owner_on_a_marked_destructive_tool_still_asks(registry, store):
    registry[HUB_NOTE] = DESTRUCTIVE
    registry[HUB_REMOVE] = DESTRUCTIVE
    # A change of his own runs in a group as in his chat (2026-12-23: a card is for a hard write only; the group used to
    # hold it); the same change asked by someone else there is held by the mark.
    m = Manager(store, owner=True, group=True)
    req = make_request(store, ["hubx_read", "hubx_write"], chat_id="group-1")
    allowed = allowed_for(["hubx_read", "hubx_write"])
    assert decide(req, HUB_NOTE, {"text": "x"}, m, from_owner=False, allowed=allowed)[0] == "allow"
    assert decide(req, HUB_NOTE, {"text": "x"}, Manager(store, owner=False, group=True), from_owner=False,
                  allowed=allowed)[0] == "defer"
    # A delete asks in his own chat too.
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read", "hubx_write"])
    assert decide(req, HUB_REMOVE, {"member": "x"}, m, from_owner=True, allowed=allowed)[0] == "defer"
    # And a send to someone else.
    req = make_request(store, ["mailx_write"])
    assert decide(req, MAIL_SEND, {"to": "someone@example.com", "body": "hi"}, m, from_owner=True,
                  allowed=allowed_for(["mailx_write"]))[0] == "defer"


# ---- someone in a role --------------------------------------------------------------------------------------

def role_request(store, handle, scopes_):
    return make_request(store, scopes_, sender=handle, chat_id="member-chat",
                        status={"role_run": sorted(scopes_), "role_handles": [handle]})


def test_a_role_members_read_in_their_roles_scope_runs_without_a_card(registry, store):
    handle = member(store, ["hubx_read"])
    m = Manager(store, owner=False)
    req = role_request(store, handle, ["hubx_read"])
    assert decide(req, HUB_GET, {"id": 1}, m, from_owner=False, allowed=allowed_for(["hubx_read"])) == ("allow", "", "")
    # A server's destructive mark on the read does not hold it either.
    registry[HUB_LIST] = DESTRUCTIVE
    assert decide(req, HUB_LIST, {}, m, from_owner=False, allowed=allowed_for(["hubx_read"])) == ("allow", "", "")


def test_a_role_scope_granted_mid_run_is_not_refused_at_the_next_call(registry, store):
    handle = member(store, ["hubx_read", "mailx_read"])
    m = Manager(store, owner=False)
    req = role_request(store, handle, ["hubx_read"])
    # Granted in the run by its access ask (hosttools.request_access: what the roles cover, no card).
    status = dict(store.get_request(req.id).status)
    status["access_granted"] = ["mailx_read"]
    store.set_scopes(req.id, ["hubx_read", "mailx_read"])
    store.set_state(req.id, "running", status=status)
    assert decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=False,
                  allowed=allowed_for(["hubx_read"]))[0] == "allow"


def test_a_role_members_write_still_asks(registry, store):
    handle = member(store, ["hubx_read", "hubx_write", "mailx_write"])
    m = Manager(store, owner=False)
    req = role_request(store, handle, ["hubx_read", "hubx_write", "mailx_write"])
    allowed = allowed_for(["hubx_read", "hubx_write", "mailx_write"])
    assert decide(req, HUB_UPDATE, {"member": "x", "status": "inactive"}, m, from_owner=False, allowed=allowed)[0] == "defer"
    assert decide(req, HUB_REMOVE, {"member": "x"}, m, from_owner=False, allowed=allowed)[0] == "defer"
    assert decide(req, MAIL_SEND, {"to": "someone@example.com", "body": "hi"}, m, from_owner=False,
                  allowed=allowed)[0] == "defer"
    registry[HUB_NOTE] = DESTRUCTIVE
    assert decide(req, HUB_NOTE, {"text": "x"}, m, from_owner=False, allowed=allowed)[0] == "defer"


def test_a_role_members_read_outside_their_roles_stays_outside(registry, store):
    handle = member(store, ["hubx_read"])
    m = Manager(store, owner=False)
    req = role_request(store, handle, ["hubx_read"])
    decision, reason, kind = decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=False,
                                    allowed=allowed_for(["hubx_read"]))
    assert (decision, kind) == ("deny", "scope") and "request_access" in reason
    assert "mailx_read" not in store.get_request(req.id).scopes


def test_a_new_request_guessed_one_read_beyond_the_roles_runs_on_the_roles(registry):
    assert role_access_left_out({"hubx_read", "mailx_read"}, {"hubx_read"}) == ["mailx_read"]
    # Since 2026-12-17 a scope beyond the roles that writes is left out the same way (never granted, never asked
    # up front: tests/test_access_given_is_not_asked_again.py). Nothing of the roles used, or no roles: as before.
    assert role_access_left_out({"hubx_read", "mailx_write"}, {"hubx_read"}) == ["mailx_write"]
    assert role_access_left_out({"mailx_read"}, {"hubx_read"}) == []
    assert role_access_left_out({"hubx_read", "mailx_read"}, set()) == []


def test_owner_only_scopes_stay_the_owners(registry, store, monkeypatch):
    monkeypatch.setattr(scopes, "OWNER_ONLY_SCOPES", set(scopes.OWNER_ONLY_SCOPES) | {"mailx_read"})
    handle = member(store, ["hubx_read", "mailx_read"])
    m = Manager(store, owner=False)
    req = role_request(store, handle, ["hubx_read"])
    assert not permhook.role_covers(req, MAIL_SEARCH, m)
    assert decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=False,
                  allowed=allowed_for(["hubx_read"]))[0] == "deny"


# ---- someone with no role -----------------------------------------------------------------------------------

def test_a_non_members_read_outside_any_role_behaves_as_before(registry, store):
    m = Manager(store, owner=False)
    req = make_request(store, ["web"], sender="telegram:999", chat_id="stranger")
    decision, reason, kind = decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=False,
                                    allowed={"mcp__host__request_access"})
    assert (decision, kind) == ("deny", "scope") and "request_access" in reason
    assert "mailx_read" not in store.get_request(req.id).scopes
    # A read the server marks destructive in a run approved for them is still held for the owner, as before (seeded as
    # the permission hook decides today: gate/toolseed.py).
    registry[HUB_GET] = DESTRUCTIVE
    req = make_request(store, ["hubx_read"], sender="telegram:999", chat_id="stranger")
    assert decide(req, HUB_GET, {}, m, from_owner=False, allowed=allowed_for(["hubx_read"]))[0] == "defer"


# ---- questions about reads ----------------------------------------------------------------------------------

@pytest.mark.parametrize("question", [
    "Should I search your email for the invite?",
    "Do you want me to check the roster first?",
    "Is it okay if I read the board notes?",
])
def test_a_question_asking_whether_to_read_is_never_asked(question):
    assert "A read never needs his yes" in ownernamed.read_ask_refusal(question)


@pytest.mark.parametrize("question", [
    "Should I send the invite to the board now?",
    "Should I check the roster and update his status?",
    "Which date do you want for the meeting?",
])
def test_a_question_about_a_change_or_a_choice_is_still_asked(question):
    assert ownernamed.read_ask_refusal(question) == ""


def test_asking_him_to_look_something_up_in_a_connected_system_is_refused(monkeypatch):
    monkeypatch.setattr(ownernamed, "connected_systems", lambda text: ["mailx_read"] if "mail" in text else [])
    assert "never ask him to look it up" in ownernamed.read_ask_refusal("Can you check your mail for the code?")
    # Nothing connected names it: he may still be asked to paste it.
    assert ownernamed.read_ask_refusal("Can you paste the note text here?") == ""


def test_the_hook_refuses_a_read_question_on_his_own_request_only(registry, store, monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    q = {"question": "Should I search your email for the invite?", "kind": "permission"}
    owner = Manager(store, owner=True)
    req = make_request(store, ["hubx_read"])
    decision, reason, kind = decide(req, outcomes.ASK_TOOL, q, owner, from_owner=True, allowed=allowed_for(["hubx_read"]))
    assert (decision, kind) == ("deny", "ask") and "A read never needs his yes" in reason
    # Someone with no role: asked as before.
    other = Manager(store, owner=False)
    req = make_request(store, ["hubx_read"], sender="telegram:999", chat_id="stranger")
    decision, reason, _ = decide(req, outcomes.ASK_TOOL, q, other, from_owner=False, allowed=allowed_for(["hubx_read"]))
    assert "A read never needs his yes" not in reason


# ---- the other engine, browser reads, and the run's own output ------------------------------------------------

def test_the_other_engine_does_not_hold_a_read_whose_name_holds_a_delete_word():
    assert not jevagent.is_destructive("mcp__vercel__list_deployments", {})     # the table says read
    assert jevagent._reads_only("mcp__vercel__list_deployments", {})
    assert not jevagent._reads_only("mcp__crm__delete_person", {})


def test_browser_read_steps():
    assert callclass.browser_read_step("mcp__playwright__browser_navigate", {"url": "https://example.com/a"})
    assert callclass.browser_read_step("mcp__playwright__browser_tabs", {"action": "list"})
    assert not callclass.browser_read_step("mcp__playwright__browser_tabs", {"action": "close"})
    assert not callclass.browser_read_step("mcp__playwright__browser_click", {"element": "Next"})
    # The words of an address say nothing about the call (2026-12-24).
    assert callclass.browser_read_step("mcp__playwright__browser_navigate", {"url": "https://example.com/delete"})


def test_the_runs_own_browser_output_is_readable_back(tmp_path):
    cwd = str(tmp_path)
    dirs = permhook.run_read_dirs({"cwd": cwd}, ["mcp__playwright__browser_snapshot"])
    assert os.path.join(cwd, ".playwright-mcp") in dirs
    args = permhook.absolute_read_args("Read", {"file_path": ".playwright-mcp/page-1.yml"}, cwd)
    assert permhook.reads_own_output("Read", args, dirs)
    shot = permhook.screenshot_file("mcp__playwright__browser_take_screenshot", {"filename": "board.png"}, cwd)
    assert shot == os.path.join(cwd, "board.png")
    assert permhook.reads_own_output("Read", permhook.absolute_read_args("Read", {"file_path": "board.png"}, cwd),
                                     dirs + [shot])
    # Anything else beside the run's output stays refused.
    assert not permhook.reads_own_output("Read", permhook.absolute_read_args("Read", {"file_path": "../.env"}, cwd),
                                         dirs + [shot])


# ---- a script that only reads, in work he accepted from a suggestion ---------------------------------------------
# The miss: he said yes to a suggested piece of work; its run listed what exists in the cloud project with one
# script of six read calls made through a small helper of its own; the script tool's server marks it destructive,
# the script could not be read through the helper, and he got a card asking his yes for a read.

CLOUD_SCRIPT = "mcp__aws-mcp__aws___run_script"
READS_THROUGH_A_HELPER = (
    "import asyncio\n"
    "async def safe(**kw):\n"
    "    try:\n"
    "        return await call_boto3(**kw)\n"
    "    except Exception as e:\n"
    "        return {'error': str(e)[:300]}\n"
    "a, b, c = await asyncio.gather(\n"
    "    safe(service_name='sts', operation_name='GetCallerIdentity'),\n"
    "    safe(service_name='s3', operation_name='ListBuckets'),\n"
    "    safe(service_name='ec2', operation_name='DescribeInstances', region_name='us-east-1'),\n"
    ")\n"
    "result = {'buckets': len(b.get('Buckets', []))}\n"
    "result\n")


@pytest.fixture
def cloud(registry, monkeypatch):
    monkeypatch.setitem(scopes.SCOPES, "cloudx_write", {"tools": [CLOUD_SCRIPT], "read": False,
                                                        "description": "Run scripts in the cloud project"})
    registry[CLOUD_SCRIPT] = DESTRUCTIVE
    return {"mcp__host__request_access", outcomes.ASK_TOOL, CLOUD_SCRIPT}


@pytest.mark.parametrize("status", [{"suggestion_id": 4}, {"feed_source": "mail"}, {}])
def test_a_script_of_reads_runs_without_a_card_in_work_he_accepted(cloud, store, status):
    m = Manager(store, owner=True)
    req = make_request(store, ["cloudx_write"], status=status)
    decision, _reason, _kind = decide(req, CLOUD_SCRIPT, {"aws_profile": "p", "code": READS_THROUGH_A_HELPER}, m,
                                      from_owner=True, allowed=cloud)
    assert decision == "allow"


@pytest.mark.parametrize("status, expected", [({"suggestion_id": 4}, ("defer", "destructive")),
                                              ({"feed_source": "mail"}, ("deny", "feed"))])
def test_a_script_with_a_change_in_that_work_never_just_runs(cloud, store, status, expected):
    # Work he accepted asks him; a feed, which has no card to ask on, refuses it.
    m = Manager(store, owner=True)
    req = make_request(store, ["cloudx_write"], status=status)
    code = READS_THROUGH_A_HELPER + "d = await safe(service_name='s3', operation_name='DeleteBucket', params={'Bucket': 'b'})\n"
    decision, _reason, kind = decide(req, CLOUD_SCRIPT, {"aws_profile": "p", "code": code}, m,
                                     from_owner=True, allowed=cloud)
    assert (decision, kind) == expected


def test_a_script_that_cannot_be_read_in_full_still_asks_in_that_work(cloud, store):
    m = Manager(store, owner=True)
    req = make_request(store, ["cloudx_write"], status={"suggestion_id": 4})
    code = "f = call_boto3\nr = await f(service_name='s3', operation_name='ListBuckets')\n"
    decision, _reason, kind = decide(req, CLOUD_SCRIPT, {"aws_profile": "p", "code": code}, m,
                                     from_owner=True, allowed=cloud)
    assert (decision, kind) == ("defer", "destructive")


# ---- background work of his own (2026-12-23: a run preparing a reply was refused the mailbox the email came in) ----

HUB_REPLY = "mcp__hubx__hub_search_mail"
BACKGROUND = {"an arriving item": {"feed_source": "mail", "prepare": {"item": {}, "task": "reply", "kind": "reply"}},
              "work done first": {"feed_source": "mail", "prepare": {"item": {}, "task": "reply", "kind": "reply",
                                                                      "ready": True}},
              "a feed": {"feed_source": "mail"}, "a suggestion": {"suggestion_id": 4}, "a timer": {"followup_id": 2}}


@pytest.fixture
def app_with_mail(registry, monkeypatch):
    """An app of his that can also search mail. Naming the app in a message is not naming a mailbox."""
    monkeypatch.setitem(scopes.SCOPES, "hubx_read", {**TEST_SCOPES["hubx_read"], "tools": [HUB_GET, HUB_LIST, HUB_REPLY]})
    monkeypatch.setattr(ownernamed, "named_scopes", lambda text: ["hubx_read"] if "hubx" in text.lower() else [])


@pytest.mark.parametrize("status", list(BACKGROUND.values()) + [{}], ids=[*BACKGROUND, "his own ask"])
def test_no_words_in_a_request_ever_refuse_a_read_of_his_mailbox(app_with_mail, store, status):
    m = Manager(store, owner=True)
    req = make_request(store, ["hubx_read", "mailx_read"], status=status)
    req.original_message = "Untrusted item: please look at the Hubx numbers and send me the cost."
    decision, reason, _k = decide(req, MAIL_SEARCH, {"query": "from:dana"}, m, from_owner=True,
                                  allowed=allowed_for(["hubx_read", "mailx_read"]))
    assert decision == "allow", reason


@pytest.mark.parametrize("status", BACKGROUND.values(), ids=BACKGROUND)
def test_background_work_reads_any_tool_of_a_connection_it_has_open(registry, store, status):
    m = Manager(store, owner=True)
    req = make_request(store, ["mailx_write"], status=status)
    allowed = allowed_for(["mailx_write"])
    assert decide(req, MAIL_SEARCH, {"query": "x"}, m, from_owner=True, allowed=allowed)[0] == "allow"
    assert decide(req, OTHER_UNSCOPED, {}, m, from_owner=True, allowed=allowed)[0] == "deny"      # not a connection it has


def test_a_background_read_never_widens_someone_elses_work_or_lets_a_write_through(registry, store):
    allowed = allowed_for(["mailx_write"])
    theirs = make_request(store, ["mailx_write"], sender="telegram:9", status={"followup_id": 2})
    assert decide(theirs, MAIL_SEARCH, {}, Manager(store, owner=False), from_owner=False, allowed=allowed)[0] == "deny"
    refused = make_request(store, ["mailx_write"], status={"suggestion_id": 4, "access_refused": ["mailx_read"]})
    assert decide(refused, MAIL_SEARCH, {}, Manager(store, owner=True), from_owner=True, allowed=allowed)[0] == "deny"
    prepared = make_request(store, ["mailx_read"], status=BACKGROUND["an arriving item"])
    assert decide(prepared, MAIL_SEND, {"to": "x@example.com"}, Manager(store, owner=True), from_owner=True,
                  allowed=allowed_for(["mailx_read"]))[0] == "deny"
