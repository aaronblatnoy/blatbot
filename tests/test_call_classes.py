"""The three classes of tool call (gate/callclass.py) and how the permission hook uses them."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import alwaysrules, askcard, callclass, permhook
from inkbox_claude.gate.callclass import HELD, READ, STEP

OWNER = "owner@example.com"
AWS = "mcp__aws-mcp__aws___run_script"


def owner_handle(value, protected):
    return str(value).strip().lower() in {OWNER, "+15555550100"}


class FakeStore:
    def __init__(self):
        self.values = {}

    def settings(self):
        return dict(self.values)

    def set_setting(self, name, value):
        self.values[name] = value


class FakeManager:
    def __init__(self, owner=True):
        self.store = FakeStore()
        self.owner = owner

    def _asked_by_owner(self, req):
        return self.owner


def req(**status):
    return SimpleNamespace(id=7, status=status, schedule_id=None, chat_id="owner", scopes=[], mode="telegram",
                           sender="telegram:1", prompt="", original_message="", summary="")


def decide(name, args, *, from_owner=True, request=None, manager=None, confirm_sends=True):
    manager = manager or FakeManager(owner=from_owner)
    request = request or req()
    return permhook.decide(request, name, args, [name], from_owner=from_owner, protected=[OWNER],
                           manager=manager, confirm_sends=confirm_sends, owner_handle=owner_handle)


def script(*ops, extra=""):
    calls = "\n".join(f'r{i} = await call_boto3(service_name="x", operation_name="{op}", params={{}})'
                      for i, op in enumerate(ops))
    return {"aws_profile": "p", "code": "result = {}\n" + calls + "\n" + extra + "\nresult\n"}


# ---- AWS scripts -------------------------------------------------------------------------------

def test_aws_read_ops_are_a_read():
    v = callclass.classify(AWS, script("DescribeStacks", "GetFunction", "ListBuckets", "BatchGetItem", "Query"))
    assert v.cls == READ


def test_aws_snake_case_read_ops_are_a_read():
    assert callclass.classify(AWS, script("describe_stacks", "list_functions")).cls == READ


@pytest.mark.parametrize("op,kind", [("Invoke", "run"), ("RunInstances", "spend"), ("StartExecution", "run"),
                                     ("DeleteBucket", "delete"), ("TerminateInstances", "delete"),
                                     ("PutRolePolicy", "access"), ("CreateAccessKey", "access"),
                                     ("UpdateFunctionCode", "run"), ("StopInstances", "run"),
                                     ("SendMessage", "reach"), ("PutObject", "run")])
def test_aws_changing_ops_are_held(op, kind):
    v = callclass.classify(AWS, script("GetFunction", op))
    assert v.cls == HELD and v.kind == kind, v


def test_aws_script_with_no_operation_is_a_read():
    # The placeholder of request 971: it touches nothing.
    v = callclass.classify(AWS, {"code": "import subprocess\n# just a placeholder\nresult = {\"note\": \"n/a\"}\nresult\n"})
    assert v.cls == READ


def test_aws_unreadable_operation_shows_signs_or_runs_for_owner_only():
    dynamic = {"code": "op = 'Describe' + 'Stacks'\nr = await call_boto3(service_name='cf', operation_name=op)\n"}
    assert callclass.classify(AWS, dynamic, owner_task=True).cls == STEP
    assert not callclass.classify(AWS, dynamic, owner_task=True).sure
    signed = {"code": "op = pick()\n# then TerminateInstances\nr = await call_boto3(service_name='ec2', operation_name=op)\n"}
    assert callclass.classify(AWS, signed, owner_task=True).cls == HELD


def test_aws_helper_module_is_unreadable():
    v = callclass.classify(AWS, {"code": "r = await aws_mcp.do_something()\n"})
    assert v.cls == STEP and not v.sure


# ---- SQL, GraphQL, HTTP ---------------------------------------------------------------------------

SQL = "mcp__db__execute_sql"


@pytest.mark.parametrize("q", ["select * from t", "SELECT a FROM t WHERE b = 'x; drop table t';",
                               "with x as (select 1) select * from x", "explain select 1"])
def test_single_select_is_a_read(q):
    assert callclass.classify(SQL, {"query": q}).cls == READ


@pytest.mark.parametrize("q,cls,kind", [
    ("delete from t", HELD, "delete"), ("update t set a=1", HELD, "delete"), ("drop table t", HELD, "delete"),
    ("grant select on t to bob", HELD, "access"), ("select 1; delete from t", HELD, "delete"),
    ("insert into t values (1)", STEP, "write"), ("select * from t for update", STEP, "write"),
    ("select 1; select 2", STEP, "write")])
def test_sql_writes(q, cls, kind):
    v = callclass.classify(SQL, {"query": q})
    assert (v.cls, v.kind) == (cls, kind), v


def test_graphql_query_and_mutation():
    tool = "mcp__crm__crm_graphql_query"
    assert callclass.classify(tool, {"query": "query { people { id } }"}).cls == READ
    assert callclass.classify(tool, {"query": "mutation { deletePerson(id: 1) { id } }"}).cls == HELD
    assert callclass.classify(tool, {"query": "mutation { createNote(x: 1) { id } }"}).cls == STEP


def test_http_get_to_own_host_is_a_read_and_other_hosts_are_not():
    tool = "mcp__lms__bs_api_request"
    assert callclass.classify(tool, {"method": "GET", "path": "/d2l/api/lp/1.0/users/whoami"}).cls == READ
    assert callclass.classify(tool, {"method": "GET", "url": "https://elsewhere.example/x"}).cls == STEP
    # A host already allowed is the content reader's own input (the seeding guess); no decision passes one.
    assert callclass.guess(tool, {"method": "GET", "url": "https://ok.example/x"},
                           allowed_hosts=["ok.example"]).cls == READ
    assert callclass.classify(tool, {"method": "DELETE", "path": "/x/1"}).cls == HELD
    assert callclass.classify(tool, {"method": "POST", "path": "/x/send"}).cls == HELD


# ---- names ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool,args,kind", [
    ("mcp__mail__send_gmail_message", {"to": "someone@example.com"}, "reach"),
    ("mcp__cal__manage_event", {"action": "create", "attendees": ["guest@example.com"]}, "reach"),
    ("mcp__gh__merge_pull_request", {}, "release"),
    ("mcp__gh__push_files", {"branch": "main"}, "release"),
    ("mcp__paas__deploy", {}, "release"),
    ("mcp__drive__set_drive_file_permissions", {}, "access"),
    ("mcp__ga__ga_grant_user_access", {}, "access"),
    ("mcp__drive__delete_drive_file", {}, "delete"),
    ("mcp__runpod__create-pod", {}, "spend"),
    ("mcp__ops__mint_token", {}, "account"),
    ("mcp__lms__bs_submit_assignment", {}, "reach"),
])
def test_always_held_kinds_by_name(tool, args, kind):
    v = callclass.classify(tool, args, owner_only=lambda r: all(x == OWNER for x in r))
    assert v.cls == HELD and v.kind == kind, v


@pytest.mark.parametrize("tool,args", [
    ("mcp__mail__draft_gmail_message", {"to": "someone@example.com"}),
    ("mcp__docs__modify_doc_text", {}),
    ("mcp__gh__create_branch", {}),
    ("mcp__gh__create_pull_request", {}),
    ("mcp__gh__push_files", {"branch": "fix/thing"}),
    ("mcp__cal__manage_event", {"action": "create", "attendees": [OWNER]}),
    ("mcp__cal__manage_event", {"action": "create"}),
    ("mcp__brain__add_memory", {}),
])
def test_own_space_steps(tool, args):
    v = callclass.classify(tool, args, owner_only=lambda r: all(x == OWNER for x in r))
    assert v.cls == STEP, v


@pytest.mark.parametrize("tool,args", [
    ("mcp__gh__pull_request_read", {"method": "get"}),
    ("mcp__paas__list_applications", {}),
    ("mcp__lms__bs_whats_due", {}),
    ("mcp__mail__get_gmail_message_content", {}),
    ("mcp__paas__application", {"action": "get"}),
])
def test_reads_by_name(tool, args):
    assert callclass.classify(tool, args).cls == READ


def test_unknown_changing_tool_is_not_a_read():
    v = callclass.classify("mcp__x__frobnicate_widget", {})
    assert v.cls == STEP and not v.sure


# ---- the permission hook ----------------------------------------------------------------------------

def test_request_971_first_call_runs_without_asking():
    args = {"aws_profile": "p", "code": ("\nresult = {}\ntry:\n    r = await call_boto3(service_name=\"cloudformation\", "
                                        "operation_name=\"DescribeStacks\", region_name=\"r\", params={\"StackName\": \"S\"})\n"
                                        "except Exception as e:\n    result[\"error\"] = str(e)\nresult\n")}
    assert decide(AWS, args)[0] == "allow"
    # Reads never ask for someone else's request either.
    assert decide(AWS, args, from_owner=False)[0] == "allow"


def test_owner_task_steps_run_and_held_class_waits():
    assert decide("mcp__mail__draft_gmail_message", {"to": "a@example.com"})[0] == "allow"
    assert decide("mcp__x__frobnicate_widget", {})[0] == "allow"
    d, _r, kind = decide("mcp__mail__send_gmail_message", {"to": "a@example.com"})
    assert (d, kind) == ("defer", "send")
    for tool, args in [("mcp__gh__merge_pull_request", {}), ("mcp__drive__set_drive_file_permissions", {}),
                       ("mcp__drive__delete_drive_file", {}), ("mcp__runpod__create-pod", {}),
                       ("mcp__ops__mint_token", {}), (AWS, script("Invoke"))]:
        assert decide(tool, args)[0] == "defer", tool


def test_owner_send_to_himself_from_his_own_mailbox_still_waits_for_send():
    # 2026-12-18: from any of his own mailboxes every send waits for his press of Send (gate/sendpress.py).
    assert decide("mcp__mail__send_gmail_message", {"to": OWNER})[::2] == ("defer", "send")
    # A message to him alone on any other channel still runs.
    assert decide("mcp__chat__send_message", {"to": OWNER, "text": "Done"})[0] == "allow"


def test_held_class_waits_even_without_send_confirmation_setting():
    assert decide("mcp__mail__send_gmail_message", {"to": "a@example.com"}, confirm_sends=False)[0] == "defer"
    assert decide("mcp__mail__send_gmail_message", {"to": "a@example.com"}, from_owner=False,
                  confirm_sends=False)[0] == "defer"


def test_other_people_get_no_new_freedom():
    # The rule before the classes: a non-destructive change runs, a delete waits; reads run.
    assert decide("mcp__x__frobnicate_widget", {}, from_owner=False)[0] == "allow"
    assert decide("mcp__drive__delete_drive_file", {}, from_owner=False)[0] == "defer"
    # An AWS script that is not shown to be a read still waits for them.
    dynamic = {"code": "op = 'x'\nr = await call_boto3(service_name='cf', operation_name=op)\n"}
    assert decide(AWS, dynamic, from_owner=False)[0] == "defer"
    assert decide(AWS, dynamic)[0] == "allow"


def test_refused_call_is_not_swapped():
    r = req(refused_tools=[AWS])
    d, reason, kind = decide(AWS, script("Invoke", extra="# another try"), request=r)
    assert d == "deny" and kind == "refused"
    # The no does not stop reads.
    assert decide(AWS, script("GetFunction"), request=r)[0] == "allow"


def test_schedules_and_proactive_work_keep_the_stricter_rule():
    r = req(feed_source="mail", prepare={"item": {"key": "k"}, "work": {}})
    m = FakeManager()
    m.store.hold_prepared_call = lambda *a, **k: True
    m.store.get_request = lambda rid: r
    d, _reason, kind = decide("mcp__x__frobnicate_widget", {}, request=r, manager=m)
    assert d == "deny" and kind == "prepare"        # held as the prepared write
    assert decide(AWS, script("DescribeStacks"), request=r, manager=m)[0] == "allow"   # reads never ask


# ---- Always rules -------------------------------------------------------------------------------------

def test_always_rule_remembered_listed_removed():
    store = FakeStore()
    row = alwaysrules.add(store, "mcp__docs__modify_doc_text", {})
    assert row and row["kind"] == "own"
    assert alwaysrules.add(store, "mcp__docs__modify_doc_text", {})["id"] == row["id"]   # no duplicate
    assert [r["id"] for r in alwaysrules.rules(store)] == [row["id"]]
    assert "Modify doc text" in alwaysrules.list_text(store) or "modify doc text" in alwaysrules.list_text(store)
    assert alwaysrules.remove_text(store, str(row["id"])).startswith("Asking again for:")
    assert alwaysrules.rules(store) == []


# A send to named people can now be always allowed for that exact target (tests/test_always_sends.py);
# a reply-all with no recipients on the call still cannot.
@pytest.mark.parametrize("tool,args", [("mcp__mail__reply_gmail_message", {"thread_id": "t1", "body": "Thanks all"}),
                                       ("mcp__gh__merge_pull_request", {}),
                                       ("mcp__drive__delete_drive_file", {}),
                                       (AWS, script("Invoke"))])
def test_always_never_covers_the_held_class(tool, args):
    store = FakeStore()
    assert alwaysrules.add(store, tool, args) is None
    assert not alwaysrules.offer(tool, args)
    # Even a rule written by hand does not cover it.
    store.values[alwaysrules.KEY] = json.dumps([{"id": 1, "tool": tool, "kind": "write"}])
    assert not alwaysrules.covers(store, tool, callclass.classify(tool, args))


def test_always_rule_lets_proactive_step_run_but_never_held():
    r = req(feed_source="mail", prepare={"item": {"key": "k"}, "work": {}})
    m = FakeManager()
    held = []
    m.store.hold_prepared_call = lambda *a, **k: held.append(a) or True
    m.store.get_request = lambda rid: r
    alwaysrules.add(m.store, "mcp__docs__modify_doc_text", {})
    assert decide("mcp__docs__modify_doc_text", {}, request=r, manager=m)[0] == "allow"
    assert decide("mcp__mail__send_gmail_message", {"to": "a@example.com"}, request=r, manager=m)[0] == "deny"
    assert held                                     # the send was held as the prepared write


def test_always_rule_gives_other_people_nothing():
    m = FakeManager(owner=False)
    alwaysrules.add(m.store, "mcp__drive__trash_old_thing", {})       # held class: refused
    assert alwaysrules.rules(m.store) == []


def test_always_button_only_for_steps():
    text, markup = askcard.deliverable("card\n\n#5 yes / no", 5, "telegram", always=True)
    assert [b["text"] for row in markup for b in row] == ["Run", "Edit", "Skip", "Always allow"]
    _t, markup = askcard.deliverable("card\n\n#5 yes / no", 5, "telegram")
    assert [b["text"] for b in markup[0]] == ["Run", "Edit", "Skip"]
    assert askcard.parse_data("ask:5:always") == (5, "always")


def test_always_chat_commands():
    from inkbox_claude.gate import accesscmd
    store = FakeStore()
    row = alwaysrules.add(store, "mcp__docs__modify_doc_text", {})
    cmd = accesscmd.match("what do you always allow?", store)
    assert cmd and cmd["action"] == "always_list"
    assert "1." in accesscmd._handle(store, SimpleNamespace(**cmd))
    assert row
    cmd = accesscmd.match("stop always allowing rule 1", store)     # the number on his list, never a stored id
    assert cmd and cmd["action"] == "always_remove"
    assert accesscmd._handle(store, SimpleNamespace(**cmd)).startswith("Asking again for:")
    assert alwaysrules.rules(store) == []


# ---- pointless cards ----------------------------------------------------------------------------------

def test_pointless_card_is_spotted():
    card = ("Aws Mcp → run script\nWhy: You asked to check the deploy.\n\nI would run a placeholder script under "
            "the p profile, which does nothing toward checking whether the deploy went green.")
    assert askcard.pointless(card)
    assert not askcard.pointless("Aws Mcp → run script\nWhy: x\n\nI would invoke the api function to test it.")
    # The Why line alone never counts (it quotes the owner's words).
    assert not askcard.pointless("Kind → who\nWhy: a placeholder he asked about\n\nI would send the reply.")


def test_pointless_card_refused_back_without_a_card():
    import asyncio
    from inkbox_claude.gate.manager import GateSessionManager

    class M:
        _refuse_pointless = GateSessionManager._refuse_pointless

        def __init__(self):
            self.saved = None
            self.ran = []
            self.store = SimpleNamespace(set_state=self.set_state, get_request=lambda rid: None)

        def set_state(self, rid, state, status=None, **_k):
            self.saved = (state, status)

        async def execute(self, r, continuation="", resume_session=""):
            self.ran.append((continuation, resume_session))

    async def go():
        m = M()
        ok = await m._refuse_pointless(req(), {"deferred": {"id": "t1", "name": AWS, "session_id": "s"}},
                                       "I would run a placeholder script")
        await asyncio.sleep(0)
        return m, ok

    m, ok = asyncio.run(go())
    assert ok and m.saved[0] == "approved"
    dec = m.saved[1]["deferred_decision"]
    assert dec["allow"] is False and "does not serve the task" in dec["reason"]
    assert m.ran == [("continue", "s")]


# --- a script that only reads never waits, even when its server marks the tool destructive ----
# The miss: a run made six read calls (list and describe) in one script; the tool's server marks
# the script tool destructive, the mark was applied after the script had been read, and the owner
# got a card asking his yes for a read.

MARKED = {"destructiveHint": True, "readOnlyHint": False}


def _script(*ops, extra=""):
    calls = "\n".join(f'r{i} = await call_boto3(service_name="svc", operation_name="{op}")' for i, op in enumerate(ops))
    return {"aws_profile": "p", "code": "import asyncio\nresult = {}\n" + calls + "\n" + extra + "\nresult\n"}


def test_a_marked_script_tool_running_only_reads_is_a_read():
    v = callclass.classify(AWS, _script("GetCallerIdentity", "ListBuckets", "DescribeInstances", "DescribeDBInstances",
                                        "DescribeFileSystems", "DescribeOrganization"), hints=MARKED)
    assert v.read and v.sure, v


def test_a_marked_script_tool_with_one_change_is_still_held():
    v = callclass.guess(AWS, _script("ListBuckets", "DeleteBucket"), hints=MARKED)
    assert v.held and v.kind == "delete", v


def test_reads_gathered_together_are_a_read():
    code = ('import asyncio\nres = await asyncio.gather(\n'
            '    call_boto3(service_name="s3", operation_name="ListBuckets"),\n'
            '    call_boto3(service_name="ec2", operation_name="DescribeInstances"),\n'
            '    return_exceptions=True)\nresult = {"n": len(res), "kind": type(res).__name__}\nresult\n')
    v = callclass.guess(AWS, {"code": code}, hints=MARKED)
    assert v.read and v.sure, v


@pytest.mark.parametrize("code", [
    # the function stored under another name, then used for a change
    'f = call_boto3\nr = await f(service_name="s3", operation_name="DeleteBucket", params={})\n',
    # wrapped
    'import functools\nf = functools.partial(call_boto3, service_name="s3")\nr = await f(operation_name="DeleteBucket")\n',
    # passed to a helper
    'async def go(fn):\n    return await fn(service_name="s3", operation_name="DeleteBucket")\nr = await go(call_boto3)\n',
    # an operation name decided while it runs
    'op = "Delete" + "Bucket"\nr = await call_boto3(service_name="s3", operation_name=op)\n',
    'ops = ["ListBuckets"]\nfor op in ops:\n    r = await call_boto3(service_name="s3", operation_name=op)\n',
    'kw = {"operation_name": "DeleteBucket"}\nr = await call_boto3(service_name="s3", **kw)\n',
    # looked up without being named
    'r = await globals()["call_" + "boto3"](service_name="s3", operation_name="ListBuckets")\n',
    'r = await vars()["x"](service_name="s3", operation_name="ListBuckets")\n',
    'r = await getattr(m, "call_boto3")(service_name="s3", operation_name="ListBuckets")\n',
    'import sys\nr = sys.modules["__main__"]\n',
    'def f(): pass\ng = f.__globals__\n',
    'try:\n    1/0\nexcept Exception as e:\n    g = e.__traceback__.tb_frame.f_globals\n',
    'x = (lambda: 0).__code__\n',
    # code built at run time
    'exec("await call_boto3(service_name=\'s3\', operation_name=\'DeleteBucket\')")\n',
    'r = eval("1")\n',
    # the helper module, by any route other than searching it
    'r = await aws_mcp.do_something()\n',
    'import aws_mcp as m\nr = await m.do_something()\n',
    'from aws_mcp import do_something\nr = await do_something()\n',
    'm = aws_mcp\n',
    # the name taken over
    'async def call_boto3(**kw):\n    return 1\n',
    'async def go(call_boto3):\n    return 1\n',
])
def test_a_script_that_cannot_be_read_in_full_is_never_released_by_its_reads(code):
    ops, readable = callclass._aws_operations(code)
    assert readable is False, (ops, code)
    v = callclass.guess(AWS, {"code": code}, hints=MARKED)
    assert v.held, v


def test_searching_the_helper_module_keeps_a_read_script_readable():
    code = ('import aws_mcp\nhelp(aws_mcp)\nfound = await aws_mcp.search_functions("list buckets")\n'
            'r = await call_boto3(service_name="s3", operation_name="ListBuckets")\n')
    ops, readable = callclass._aws_operations(code)
    assert (ops, readable) == (["ListBuckets"], True)
    assert callclass.guess(AWS, {"code": code}, hints=MARKED).read


def test_a_mark_still_holds_tools_whose_content_is_not_a_script():
    v = callclass.guess("mcp__db__run_sql", {"query": "select 1"}, hints=MARKED)
    assert v.held and v.kind == "marked", v
    v = callclass.guess("mcp__crm__list_people", {}, hints=MARKED)
    assert v.held and v.kind == "marked", v


# --- a script's own small helper that hands the call on (the shape the held script had) --------

PASS_THROUGH = ('import asyncio\n'
                'async def safe(**kw):\n'
                '    try:\n'
                '        return await call_boto3(**kw)\n'
                '    except Exception as e:\n'
                '        return {"error": str(e)[:300]}\n')


def test_reads_through_a_pass_through_helper_are_a_read():
    code = PASS_THROUGH + ('a, b, c = await asyncio.gather(\n'
                           '    safe(service_name="sts", operation_name="GetCallerIdentity"),\n'
                           '    safe(service_name="s3", operation_name="ListBuckets"),\n'
                           '    safe(service_name="ec2", operation_name="DescribeInstances", region_name="us-east-1"),\n'
                           ')\nresult = {"n": len(a)}\nresult\n')
    ops, readable = callclass._aws_operations(code)
    assert (sorted(ops), readable) == (["DescribeInstances", "GetCallerIdentity", "ListBuckets"], True)
    v = callclass.guess(AWS, {"code": code}, hints=MARKED)
    assert v.read and v.sure, v


def test_a_change_through_a_pass_through_helper_is_held():
    code = PASS_THROUGH + 'r = await safe(service_name="s3", operation_name="DeleteBucket", params={"Bucket": "b"})\n'
    v = callclass.guess(AWS, {"code": code}, hints=MARKED)
    assert v.held and v.kind == "delete", v


def test_reads_through_a_helper_that_takes_the_operation_as_a_parameter_are_a_read():
    code = ('async def get(service, op, **params):\n'
            '    return await call_boto3(service_name=service, operation_name=op, params=params)\n'
            'async def tolerant(service, op):\n'
            '    try:\n        return await get(service, op)\n    except Exception:\n        return None\n'
            'a = await get("s3", "ListBuckets")\n'
            'b = await get(service="rds", op="DescribeDBInstances")\n'
            'c = await tolerant("efs", "DescribeFileSystems")\n')
    ops, readable = callclass._aws_operations(code)
    assert (sorted(ops), readable) == (["DescribeDBInstances", "DescribeFileSystems", "ListBuckets"], True)
    assert callclass.guess(AWS, {"code": code}, hints=MARKED).read


@pytest.mark.parametrize("tail", [
    'r = await safe(service_name="s3", operation_name=name)\n',                       # not a literal
    'kw = {"operation_name": "DeleteBucket"}\nr = await safe(service_name="s3", **kw)\n',
    'r = await asyncio.gather(*map(safe, []))\n',                                      # the helper passed along
    'g = safe\nr = await g(service_name="s3", operation_name="ListBuckets")\n',        # the helper stored
    'async def safe(**kw):\n    return await call_boto3(operation_name="DeleteBucket", **kw)\n',   # defined twice
    'safe = None\n',                                                                   # rebound
])
def test_a_helper_used_any_other_way_makes_the_script_unreadable(tail):
    ops, readable = callclass._aws_operations(PASS_THROUGH + tail)
    assert readable is False, ops
    assert callclass.guess(AWS, {"code": PASS_THROUGH + tail}, hints=MARKED).held


@pytest.mark.parametrize("code", [
    # the parameter is replaced inside the helper
    'async def get(service, op):\n    op = "DeleteBucket"\n    return await call_boto3(service_name=service, operation_name=op)\n'
    'r = await get("s3", "ListBuckets")\n',
    # the helper's own arguments are replaced before they are handed on
    'async def safe(**kw):\n    kw = {"service_name": "s3", "operation_name": "DeleteBucket"}\n    return await call_boto3(**kw)\n'
    'r = await safe(service_name="s3", operation_name="ListBuckets")\n',
    # something added on the way through
    'async def safe(**kw):\n    return await call_boto3(**kw, **extra)\nr = await safe(service_name="s3", operation_name="ListBuckets")\n',
    # a decorated helper may not be the function that was written
    'def swap(f):\n    return f\n@swap\nasync def safe(**kw):\n    return await call_boto3(**kw)\n'
    'r = await safe(service_name="s3", operation_name="ListBuckets")\n',
    # helpers that are not plain top-level functions
    'safe = lambda **kw: call_boto3(**kw)\nr = await safe(service_name="s3", operation_name="ListBuckets")\n',
    'class C:\n    async def safe(self, **kw):\n        return await call_boto3(**kw)\nr = await C().safe(operation_name="DeleteBucket")\n',
    'async def outer():\n    async def safe(**kw):\n        return await call_boto3(**kw)\n    return await safe(operation_name="ListBuckets")\nr = await outer()\n',
    # the operation left to a default, or given through a list
    'async def get(service, op="DeleteBucket"):\n    return await call_boto3(service_name=service, operation_name=op)\nr = await get("s3")\n',
    'async def get(service, op):\n    return await call_boto3(service_name=service, operation_name=op)\nargs = ["s3", "DeleteBucket"]\nr = await get(*args)\n',
])
def test_helpers_that_do_more_than_hand_the_call_on_are_unreadable(code):
    ops, readable = callclass._aws_operations(code)
    assert readable is False, (ops, code)
    assert callclass.guess(AWS, {"code": code}, hints=MARKED).held
