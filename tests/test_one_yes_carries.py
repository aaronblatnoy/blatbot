"""One yes covers the rest of a request's browser steps on the same site (gate/carry.py).

Fixture: the owner asks in a group to reset a password on a web product and then log in. The
first held click is carded as before; after his yes the same request's later browser steps on the
same site run with no card and are recorded as carried."""

from __future__ import annotations

import asyncio
import time

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import callclass, carry, permhook, taskpick

from test_gate import make_manager

PW = "mcp__playwright__"
SITE = "https://portal.example.test"
OTHER = "https://elsewhere.example.org"
OWNER = "owner@example.com"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


def _request(m, *, chat_id="group-7", sender="telegram:100", state="running"):
    t = m.store.create_task("reset the password and log in")
    return m.store.create_request(chat_id=chat_id, sender=sender, sender_name="Owner", mode="telegram",
                                  subject="", original_message="@bot reset it. then log in.",
                                  summary="reset the password and log in", scopes=["browser"],
                                  prompt="reset the password and log in", state=state, task_id=t["id"])


class FakePicker:
    """The gateway's judgment client, stubbed: `risk` is the higher of the two chances it returns (the
    step pays or deletes; the step goes beyond his task)."""

    def __init__(self, risk=0.05, fail=None, delay=0.0):
        self.risk, self.fail, self.delay, self.asked = risk, fail, delay, []

    async def judge_carried_step(self, *, instruction, approved, step, context=""):
        self.asked.append({"instruction": instruction, "context": context, "approved": approved, "step": step})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return {"yes": self.risk <= taskpick.CARRY_MAX_RISK, "p": self.risk, "p_spend": self.risk / 2, "p_leave": self.risk,
                "reason": "ok"}


def hook(m, req, tool, args, *, from_owner=True):
    """The permission hook as the executor runs it: a step the yes may carry runs only after the
    judgment (carry.confirm) says a clear yes; otherwise it is held like any other."""
    fresh = m.store.get_request(req.id)
    decision, _reason, kind = permhook.decide(fresh, tool, args, [tool], from_owner=from_owner, protected=[OWNER],
                                              manager=m, confirm_sends=True, owner_handle=owner_handle)
    if decision == "allow" and kind == "carry" and not asyncio.run(carry.confirm(m, fresh, tool, args)):
        return "defer"
    return decision


def hold(m, req, tool, args, call_id="call-1"):
    """What the gateway does with a deferred call: the run pauses and the request waits on its card."""
    fresh = m.store.get_request(req.id)
    out = {"ok": False, "held": True,
           "deferred": {"id": call_id, "name": tool, "input": args, "kind": "destructive",
                        "session_id": "s-1"},
           "confirm": {"tool": tool, "args": args, "about": ["reset"], "kind": "destructive"},
           "session_saved_at": time.time()}
    carry.keep(m, fresh, out)
    m.store.set_state(req.id, "pending", status=out)


def answer(m, req, decision, actor="robin", note=""):
    async def go():
        out = await m.decide_request(req.id, decision, actor=actor, note=note)
        await asyncio.sleep(0)
        return out
    return asyncio.run(go())


@pytest.fixture
def mgr(tmp_path):
    m, _ = make_manager(tmp_path)
    m.jev_agent = None
    resumed = []

    async def execute(_req, **kw):
        resumed.append(kw)
    m.execute = execute
    m.task_picker = FakePicker()
    return m


SEND_LINK = {"element": "Send Reset Link button", "ref": "e12"}
TYPE_ADDR = {"element": "Email Address field", "ref": "e5", "text": "pat@example.test", "submit": True}


def approved(m, req=None):
    """The fixture up to his yes: the run went to the site and its first held click was carded."""
    req = req or _request(m)
    assert hook(m, req, PW + "browser_navigate", {"url": SITE + "/forgot"}) == "allow"
    assert hook(m, req, PW + "browser_click", SEND_LINK) == "defer"
    hold(m, req, PW + "browser_click", SEND_LINK)
    assert answer(m, req, "yes")["ok"]
    return req


def carried(m, req):
    return (m.store.get_request(req.id).status.get(carry.KEY) or {}).get("steps") or []


# -- today's first card, then the yes carries ---------------------------------------------------

def test_the_first_browser_step_is_held_and_carded_as_today(mgr):
    req = _request(mgr)
    hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/forgot"})
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"
    assert carried(mgr, req) == []


def test_after_his_yes_the_next_click_and_type_on_the_same_site_run_and_are_recorded(mgr):
    req = approved(mgr)
    yes = mgr.store.get_request(req.id).status[carry.KEY]["yes"]
    assert yes["host"] == "portal.example.test" and yes["tool"] == PW + "browser_click"
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "allow"
    steps = carried(mgr, req)
    assert [s["tool"] for s in steps] == [PW + "browser_type", PW + "browser_click"]
    assert all(s["under"]["tool"] == PW + "browser_click" and s["under"]["host"] == "portal.example.test"
               for s in steps)
    assert steps[0]["host"] == "portal.example.test"


def test_a_key_press_is_carried(mgr):
    req = approved(mgr)
    assert callclass.classify(PW + "browser_press_key", {"key": "Enter"}).held
    assert hook(mgr, req, PW + "browser_press_key", {"key": "Enter"}) == "allow"


def test_same_site_navigation_is_carried_and_another_host_is_held(mgr):
    req = approved(mgr)
    # A navigation that is itself held (its address names a sign) is carried on the same site.
    assert hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/login?then=confirm"}) == "allow"
    assert hook(mgr, req, PW + "browser_navigate", {"url": OTHER + "/login?then=confirm"}) == "defer"
    # The run goes to another host by an ordinary navigation: its held steps there are held.
    assert hook(mgr, req, PW + "browser_navigate", {"url": OTHER + "/"}) == "allow"
    assert hook(mgr, req, PW + "browser_click", {"element": "Submit", "ref": "e2"}) == "defer"
    # Back on the approved site, the yes covers again.
    assert hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/login"}) == "allow"
    assert hook(mgr, req, PW + "browser_click", {"element": "Submit", "ref": "e2"}) == "allow"


def test_with_no_known_site_the_yes_covers_only_until_the_next_navigation(mgr):
    req = _request(mgr)
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"
    hold(mgr, req, PW + "browser_click", SEND_LINK)
    assert answer(mgr, req, "yes")["ok"]
    assert mgr.store.get_request(req.id).status[carry.KEY]["yes"]["host"] == ""
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    assert hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/login?then=confirm"}) == "defer"
    assert hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/login"}) == "allow"
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "defer"


# -- what the yes never covers ------------------------------------------------------------------

def test_an_upload_is_held(mgr):
    req = approved(mgr)
    args = {"paths": ["/files/send this.pdf"]}
    assert callclass.classify(PW + "browser_file_upload", args).held
    assert hook(mgr, req, PW + "browser_file_upload", args) == "defer"
    assert carried(mgr, req) == []


def test_a_message_and_an_email_in_the_same_request_are_each_held(mgr):
    req = approved(mgr)
    assert hook(mgr, req, "mcp__google__send_gmail_message",
                {"to": "dana@example.test", "subject": "Reset", "body": "Done"}) == "defer"
    assert hook(mgr, req, "mcp__whatsapp__send_message", {"to": "+15550109999", "text": "Done"}) == "defer"
    assert carried(mgr, req) == []


@pytest.mark.parametrize("element", ["Delete account", "Pay now", "Place order", "Revoke access"])
def test_an_always_asked_kind_is_held(mgr, element):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_click", {"element": element, "ref": "e9"}) == "defer"
    assert carried(mgr, req) == []


def test_a_merge_on_another_connection_is_held(mgr):
    req = approved(mgr)
    assert hook(mgr, req, "mcp__github__merge_pull_request", {"owner": "acme", "repo": "tracker",
                                                             "pullNumber": 4}) == "defer"


def test_the_bound_holds_the_step_after_the_limit(mgr):
    req = approved(mgr)
    for _ in range(carry.LIMIT):
        assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "allow"
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"
    assert len(carried(mgr, req)) == carry.LIMIT


# -- what makes and ends the yes ----------------------------------------------------------------

def test_skip_on_any_card_of_the_request_ends_the_yes(mgr):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    # The run's email is held on its own card, and he skips that card.
    email = {"to": "dana@example.test", "subject": "Reset", "body": "Done"}
    hold(mgr, req, "mcp__google__send_gmail_message", email, call_id="call-2")
    assert answer(mgr, req, "no")["ok"]
    mgr.store.set_state(req.id, "running")
    rec = mgr.store.get_request(req.id).status[carry.KEY]
    assert "yes" not in rec and rec["ended"]["why"] == "skip"
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"


def test_another_request_has_no_yes(mgr):
    approved(mgr)
    other = _request(mgr, chat_id="group-8")
    hook(mgr, other, PW + "browser_navigate", {"url": SITE + "/forgot"})
    assert hook(mgr, other, PW + "browser_click", SEND_LINK) == "defer"


def test_the_yes_is_gone_when_the_request_finishes(mgr):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    out = {"ok": True, "summary": "reset and logged in"}
    carry.keep(mgr, mgr.store.get_request(req.id), out)
    mgr.store.set_state(req.id, "done", status=out)
    rec = mgr.store.get_request(req.id).status[carry.KEY]
    assert "yes" not in rec and rec["ended"]["why"] == "finished"
    assert len(rec["steps"]) == 1, "what it did stays recorded"
    mgr.store.set_state(req.id, "running")
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"


def test_a_run_that_pauses_on_another_card_keeps_the_yes(mgr):
    req = approved(mgr)
    # Another card of the run (a chat message; an email's card is answered only by his press of Send).
    hold(mgr, req, "mcp__chat__send_message", {"to": "dana@example.test", "text": "x"}, call_id="c2")
    assert answer(mgr, req, "yes")["ok"]
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "allow"


def test_the_yes_survives_a_restart_mid_request(mgr, tmp_path):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    again, _ = make_manager(tmp_path)          # a new gateway process on the same database
    again.task_picker = FakePicker()
    assert hook(again, req, PW + "browser_click", SEND_LINK) == "allow"
    assert len(carried(again, req)) == 2


def test_someone_other_than_the_owner_cannot_create_the_yes(mgr):
    req = _request(mgr)
    hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/forgot"})
    hold(mgr, req, PW + "browser_click", SEND_LINK)
    assert answer(mgr, req, "yes", actor="Dana Lee")["ok"]
    assert "yes" not in (mgr.store.get_request(req.id).status.get(carry.KEY) or {})
    mgr.store.set_state(req.id, "running")
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "defer"


def test_edit_then_his_go_ahead_counts_as_a_yes(mgr):
    req = _request(mgr)
    hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/forgot"})
    hold(mgr, req, PW + "browser_click", SEND_LINK)
    sent = []

    async def card(new_req, **kw):
        sent.append(new_req.id)
    mgr.send_approval_text = card
    assert answer(mgr, req, "edit", note="use the work address")["ok"]
    assert "yes" not in (mgr.store.get_request(req.id).status.get(carry.KEY) or {})
    assert answer(mgr, req, "yes")["ok"]
    assert mgr.store.get_request(req.id).status[carry.KEY]["yes"]["host"] == "portal.example.test"
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"


def test_the_setting_off_makes_every_step_ask(mgr, monkeypatch):
    monkeypatch.setenv(carry.SETTING, "0")
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "defer"
    assert hook(mgr, req, PW + "browser_click", SEND_LINK) == "defer"


def test_the_console_data_lists_carried_steps(mgr):
    req = approved(mgr)
    hook(mgr, req, PW + "browser_type", TYPE_ADDR)
    hook(mgr, req, PW + "browser_type", {"element": "Password field", "ref": "e7", "text": "hunter-2-x",
                                          "submit": True})
    listed = api.run_outcome(mgr.store.get_request(req.id))["carried"]
    assert [s["step"] for s in listed] == ["browser_type", "browser_type"]
    assert listed[0]["host"] == "portal.example.test"
    assert listed[0]["under"]["tool"] == PW + "browser_click"
    assert listed[0]["input"]["text"] == "pat@example.test"
    assert listed[1]["input"]["text"] == "(not recorded)", "a password typed is not kept"


def test_a_plain_step_that_was_never_held_is_not_recorded_as_carried(mgr):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_click", {"element": "Sign in", "ref": "e3"}) == "allow"
    assert carried(mgr, req) == []


# -- the one judgment before a step is carried --------------------------------------------------

def test_the_judgment_is_asked_once_with_his_instruction_the_approved_step_and_this_step(mgr):
    req = approved(mgr)
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    assert len(mgr.task_picker.asked) == 1
    asked = mgr.task_picker.asked[0]
    assert asked["instruction"] == "@bot reset it. then log in."
    assert asked["context"] == "Request: reset the password and log in"
    assert asked["approved"]["action"] == "click" and asked["approved"]["element"] == SEND_LINK["element"]
    assert asked["approved"]["site"] == "portal.example.test" and "ref" not in asked["approved"]
    assert asked["step"]["action"] == "type" and asked["step"]["site"] == "portal.example.test"
    assert carried(mgr, req)[0]["judgment"] == {"yes": True, "p": 0.05, "p_spend": 0.025, "p_leave": 0.05,
                                                "reason": "ok"}


def test_the_judgment_gets_his_words_without_routing_notes_and_the_cards_context(mgr):
    req = approved(mgr)
    header = ("[telegram group: Team Chat | from: Sam Ortiz | your reply goes to the whole group; "
              "answer only what was asked of you] ")
    with mgr.store._lock:
        mgr.store._db.execute("UPDATE requests SET original_message=? WHERE id=?",
                              (header + "@bot reset it.", req.id))
        mgr.store._db.commit()
    from inkbox_claude.gate import askcard
    mgr.store.put_status(req.id, askcard.SUMMARIES_KEY,
                         {"context:0a1b": "Sam asked you to reset the dev account password on the tracker."})
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    asked = mgr.task_picker.asked[-1]
    assert asked["instruction"] == "@bot reset it."
    assert asked["context"].startswith("Sam asked you to reset the dev account password on the tracker.")


def test_a_plain_step_asks_no_judgment(mgr):
    req = approved(mgr)
    hook(mgr, req, PW + "browser_click", {"element": "Sign in", "ref": "e3"})
    assert mgr.task_picker.asked == []


@pytest.mark.parametrize("picker", [FakePicker(risk=0.95), FakePicker(risk=0.6), FakePicker(fail=RuntimeError("down")),
                                    FakePicker(delay=1.0), None],
                         ids=["no", "not-clear", "error", "timeout", "no-model"])
def test_anything_but_a_clear_yes_holds_the_step(mgr, monkeypatch, picker):
    monkeypatch.setattr(carry, "JUDGE_TIMEOUT_S", 0.05)
    req = approved(mgr)
    mgr.task_picker = picker
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "defer"
    assert carried(mgr, req) == []
    assert mgr.store.get_request(req.id).status[carry.KEY]["yes"], "the yes stays for the next step"


def test_a_held_navigation_the_judgment_refuses_does_not_move_the_page(mgr):
    req = approved(mgr)
    mgr.task_picker = FakePicker(risk=0.9)
    assert hook(mgr, req, PW + "browser_navigate", {"url": SITE + "/account?confirm=1"}) == "defer"
    page = mgr.store.get_request(req.id).status[carry.KEY]["page"]["playwright"]
    assert page["host"] == "portal.example.test" and page["seq"] == 1


# -- a "carry" decision is allowed only where the judgment and the record run ----------------------

def _yes_status():
    """A request holding a yes on portal.example.test, with the browser on that site."""
    return {carry.KEY: {"yes": {"tool": PW + "browser_click", "input": dict(SEND_LINK),
                                "host": "portal.example.test", "seq": 1, "at": 1.0, "by": "robin"},
                        "page": {"playwright": {"host": "portal.example.test", "seq": 1}}, "count": 0}}


def _carrying_decide(monkeypatch):
    """permhook.decide as if this caller's request reached the class check: the real carry check
    on the covered browser step, which comes back as a "carry" decision."""
    from inkbox_claude.gate import permhook as ph
    seen = []

    def fake(req, name, args, allowed, **kw):
        out = ph.decide_step(req, PW + "browser_type", dict(TYPE_ADDR), from_owner=True, protected=[],
                             manager=kw.get("manager"), confirm_sends=False, owner_handle=owner_handle)
        seen.append(out)
        return out
    monkeypatch.setattr(ph, "decide", fake)
    return seen


def _can_use(monkeypatch, tmp_path, req, tool, offered=()):
    from test_work_tool_permissions import ScriptedQuery
    from inkbox_claude.gate import executor as executor_module, workactions
    from inkbox_claude.gate.executor import Executor
    monkeypatch.setenv("GATE_NATIVE_DEFER", "0")
    monkeypatch.setenv("GATE_AUTO_MODE", "0")
    monkeypatch.setattr(workactions, "offered_tools", lambda r: list(offered))
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [tool])
    results = []

    async def callback(options):
        results.append(await options.can_use_tool(tool, dict(TYPE_ADDR), None))
    monkeypatch.setattr(executor_module, "query", ScriptedQuery([], callback))
    asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(req, from_owner=True))
    return results[0]


def test_the_feed_run_path_never_lets_a_carry_decision_run(monkeypatch, tmp_path):
    """A feed run reaches can_use's feed branch when its native hook check fails and the old check
    covers the call. A carry decision there is refused, and nothing is recorded."""
    from test_work_tool_permissions import ScriptedQuery, request as work_request
    from inkbox_claude.gate import executor as executor_module, feeds, permhook as ph, workactions
    from inkbox_claude.gate.executor import Executor
    req = work_request({"feed_source": "example", **_yes_status()})
    seen = _carrying_decide(monkeypatch)
    carrying = ph.decide
    calls = []

    def first_fails(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("example hook failure")
        return carrying(*a, **kw)
    monkeypatch.setattr(ph, "decide", first_fails)
    monkeypatch.setattr(feeds, "allowed_tools", lambda tools: list(tools))
    monkeypatch.setattr(workactions, "offered_tools", lambda r: [])
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [PW + "browser_type"])
    script = ScriptedQuery([(PW + "browser_type", dict(TYPE_ADDR))])
    monkeypatch.setattr(executor_module, "query", script)
    asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(req, from_owner=True))
    assert len(calls) == 2 and seen and seen[0][2] == "carry", "the old check saw a step the yes covers"
    assert script.decisions == ["deny"]
    assert "steps" not in req.status[carry.KEY] and req.status[carry.KEY]["count"] == 0


def test_the_start_work_path_never_lets_a_carry_decision_run(monkeypatch, tmp_path):
    from test_work_tool_permissions import request as work_request
    from inkbox_claude.gate import workactions
    req = work_request(_yes_status())
    seen = _carrying_decide(monkeypatch)
    result = _can_use(monkeypatch, tmp_path, req, workactions.START_WORK, offered=[workactions.START_WORK])
    assert seen and seen[0][2] == "carry"
    assert result.behavior == "deny"
    assert "steps" not in req.status[carry.KEY] and req.status[carry.KEY]["count"] == 0


def test_every_call_of_permhook_decide_handles_carry():
    """A new caller of permhook.decide must run carry.confirm on a "carry" decision, or call
    permhook.decide_unjudged, which refuses it. This fails when one appears that does neither."""
    import ast
    import pathlib
    import inkbox_claude
    root = pathlib.Path(inkbox_claude.__file__).parent
    found, bad = [], []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("permhook") and \
                    any(a.name == "decide" for a in node.names):
                bad.append(f"{path.name}: imports decide by name")
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [c for c in ast.walk(node) if isinstance(c, ast.Call) and (
                (isinstance(c.func, ast.Attribute) and c.func.attr == "decide"
                 and isinstance(c.func.value, ast.Name) and c.func.value.id == "permhook")
                or (path.name == "permhook.py" and isinstance(c.func, ast.Name) and c.func.id == "decide"))]
            # Only the innermost function that holds the call is judged.
            calls = [c for c in calls if not any(
                isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f is not node and c in ast.walk(f)
                for f in ast.walk(node))]
            if not calls:
                continue
            body = ast.get_source_segment(source, node) or ""
            for c in calls:
                found.append(f"{path.name}:{c.lineno}")
                handled = ('kind == "carry"' in body and "carry.confirm(" in body) or \
                    (path.name == "permhook.py" and node.name == "decide_unjudged")
                if not handled:
                    bad.append(f"{path.name}:{c.lineno} in {node.name}")
    assert found, "the walk found no caller at all"
    assert not bad, "permhook.decide called without handling a carry decision: " + ", ".join(bad)


# -- a judgment reply without a usable score holds the step ------------------------------------------

@pytest.mark.parametrize("answers", [
    {"leave": {"noul": 0.02}},                                  # no "spend"
    {"spend": {"noul": 0.02}},                                  # no "leave"
    {"spend": {"noul": None}, "leave": {"noul": 0.02}},        # a null score
    {"spend": {"noul": 0.02}, "leave": {"noul": "0.02"}},      # a string
    {"spend": {"noul": 1.7}, "leave": {"noul": 0.02}},         # outside 0..1
], ids=["missing-spend", "missing-leave", "null", "string", "out-of-range"])
def test_a_reply_without_a_usable_score_holds_the_step(mgr, monkeypatch, answers):
    import httpx

    class Reply:
        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": answers}

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            return Reply()
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    judged = asyncio.run(taskpick.TaskPicker(api_key="example-key").judge_carried_step(
        instruction="reset it", approved={}, step={}))
    assert judged["yes"] is None and judged["reason"].startswith("no usable")
    req = approved(mgr)
    mgr.task_picker = taskpick.TaskPicker(api_key="example-key")
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "defer"
    assert carried(mgr, req) == []


def test_a_reply_with_both_scores_still_carries(mgr, monkeypatch):
    import httpx

    class Reply:
        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": {"spend": {"noul": 0.03}, "leave": {"noul": 0.1}}}

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            return Reply()
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    req = approved(mgr)
    mgr.task_picker = taskpick.TaskPicker(api_key="example-key")
    assert hook(mgr, req, PW + "browser_type", TYPE_ADDR) == "allow"
    assert carried(mgr, req)[0]["judgment"]["p"] == 0.1
