"""Goals are lasting aims, not tasks; what it tells the owner about them goes to his updates chat in
plain sentences; and no code can reach his chats except through the one routing function.

Eight cases (2026-12-09), with made-up names: six requests, of which only three are goals, and two
goals that the run starting them must not call met. A real manager on a throwaway store; the channel is a recording stub, nothing is sent.
Every person and product here is fictional."""
from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import time

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import codework, goalbeat, goals, ownerroute, ownertext, settings
from inkbox_claude.gate.manager import OWNER_THREAD
import source_scan
from tests.test_owner_channel import IM, OWNER_TG, TG, build, where

GROUP = "tg:-100777"
GROUP_META = {"telegram_chat_id": "-100777", "telegram_user_id": OWNER_TG, "conversation_kind": "group",
              "group_title": "Builders Club", "sender": f"telegram:{OWNER_TG}"}
TAG = "[telegram group: Builders Club | from: Sam Owner | your reply goes to the whole group]\n"


@pytest.fixture(autouse=True)
def _goals_on(monkeypatch):
    for k, v in (("GATE_PREPARE", "1"), ("GATE_GOALS", "1"), ("GOAL_NOTICE_BATCH_S", "0")):
        monkeypatch.setenv(k, v)
    for k in ("UPDATES_CHANNEL", "ASKS_CHANNEL", "GOAL_IMPLIED"):
        monkeypatch.delenv(k, raising=False)
    settings.invalidate()
    yield
    settings.invalidate()


def owner_request(m, text, *, chat=GROUP, sender=f"telegram:{OWNER_TG}", state="running", status=None):
    tid = m.store.create_task("Ask", [])["id"]
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name="Sam Owner", mode="telegram",
                                 subject="", original_message=TAG + text, summary=text[:80], scopes=[],
                                 prompt=text, state=state, task_id=tid)
    if status is not None:
        m.store.set_state(req.id, state, status=status)
    return m.store.get_request(req.id)


def model(answer):
    async def ask(system, prompt):
        ask.calls.append((system, prompt))
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)
    ask.calls = []
    return ask


def read(outcome, kind="outcome", **flags):
    """The model's read of a message as it would come back."""
    out = {"goal": True, "kind": kind, "title": outcome[:30], "outcome": outcome, "many_runs": True,
           "over_time": True, "aim": True, "cadence_hours": 24}
    out.update(flags)
    return out


# --- the eight cases ---------------------------------------------------------------------------

# Case 1: a state kept true over time. A goal.
CASE1 = ("@helper tax rules keep changing. we need to be constantly updating our rules library",
         read("The rules library stays current with tax law changes", kind="standing"))
# Case 2: have a coding agent change the importer. A task, even when the model calls it a goal.
CASE2 = ("@helper and make it dynamic.",
         read("The importer is updated by a coding agent to re-fetch and re-ingest sources"))
# Case 4: reach a security certification, set as an aim. A goal.
CASE4 = ("@helper we need soc 2", read("The company has passed its SOC 2 audit"))
# Case 6: every feature reachable through MCP, set as an aim. A goal.
CASE6 = ("@helper urgent feature: every single thing needs to be usable over mcp, so a user can drive "
         "the whole app from their chatbot.",
         read("Every feature of the app is usable over MCP from a user's chatbot"))
# Case 7: a taste note on the work just asked for. A task.
CASE7 = ("@helper make sure that they're visually pleasing too.",
         read("The app's MCP tools and outputs are visually pleasing"))
# Case 8: a login for one person. A task.
CASE8 = ("@helper create a login for Dana Whitfield (dana@example.org)",
         read("A login exists for Dana Whitfield (dana@example.org)"))


@pytest.mark.parametrize("case,expect", [(CASE1, True), (CASE2, False), (CASE4, True), (CASE6, True),
                                         (CASE7, False), (CASE8, False)],
                         ids=["1-stays-updated", "2-coding-agent-change", "4-soc2-aim", "6-mcp-aim",
                              "7-taste-note", "8-login"])
def test_task_or_goal_in_code(case, expect):
    text, data = case
    is_goal, why = goals.judge(TAG + text, data)
    assert is_goal is expect, why


@pytest.mark.parametrize("case", [CASE4, CASE6], ids=["4-soc2", "6-mcp"])
@pytest.mark.parametrize("flag", ["many_runs", "over_time", "aim"])
def test_a_large_outcome_worded_as_one_request_is_a_task(case, flag):
    text, data = case
    assert goals.judge(text, {**data, flag: False})[0] is False
    assert goals.judge(text, {k: v for k, v in data.items() if k != flag})[0] is False   # unsure: a task


def test_a_standing_goal_needs_words_for_a_state_kept_over_time():
    assert goals.judge("@helper we need soc 2", read("The company keeps its SOC 2", kind="standing"))[0] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expect", [(CASE1, True), (CASE2, False), (CASE4, True), (CASE6, True),
                                         (CASE7, False), (CASE8, False)],
                         ids=["1", "2", "4", "6", "7", "8"])
async def test_each_message_end_to_end(tmp_path, monkeypatch, case, expect):
    m, channel = build(tmp_path, monkeypatch)
    text, data = case
    req = owner_request(m, text)
    g = await goals.consider_stated(m, req, model=model(data))
    assert (g is not None) is expect
    assert len(goals.listing(m.store)) == (1 if expect else 0)
    if expect:
        (target, said, mode, meta), = channel.sent
        assert (target, mode) == (TG, "telegram")
        said = telegram.visible(said)
        assert said.startswith("A new goal was added for you\n\nGoal: ") and "Undo" not in said
        assert [b["text"] for r in meta["telegram_buttons"] for b in r] == ["Drop that goal"]
        assert "#" not in said and "STATUS" not in said
        assert g["done_when"] == {}                          # its own request is never its check
    else:
        assert channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [CASE2, CASE4], ids=["3-after-case-2", "5-after-case-4"])
async def test_cases_3_and_5_a_goal_is_never_met_by_the_run_that_started_it(tmp_path, monkeypatch, case):
    m, channel = build(tmp_path, monkeypatch)
    text, data = case
    req = owner_request(m, text)
    g = await goals.consider_stated(m, req, model=model({**read(data["outcome"])}))
    if g is None:                                         # case 2 is a task: nothing to be met
        assert goals.listing(m.store) == []
        await m.close_all()
        return
    channel.sent.clear()
    # The run it started ends with "STATUS: OK"; that alone never marks the goal met.
    m.store.set_state(req.id, "done", status={"ok": True, "summary": "Handed to a coding agent. STATUS: OK"})
    # Even a goal stored the old way, with its own request as the done check, is not met by it.
    goals._set(m.store, g["id"], done_when={"kind": "request", "request_id": req.id}, next_check_at=0)
    out = await goalbeat.beat(m, allow_run=False)
    assert out["goals"][0]["result"] != "met"
    assert goals.get(m.store, g["id"])["status"] in goals.OPEN
    assert channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
async def test_a_group_request_by_someone_else_never_creates_a_goal(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = owner_request(m, "we need soc 2", sender="telegram:4242")
    ask = model(read("The company has passed its SOC 2 audit"))
    assert await goals.consider_stated(m, req, model=ask) is None
    assert ask.calls == [] and goals.listing(m.store) == [] and channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
async def test_when_the_read_fails_it_is_a_task(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = owner_request(m, "we need soc 2")
    assert await goals.consider_stated(m, req, model=model(RuntimeError("down"))) is None
    assert goals.listing(m.store) == [] and channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
async def test_an_unfinished_request_opens_no_goal(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    req = owner_request(m, "let Dana sign in", chat=OWNER_THREAD, state="pending",
                        status={"confirm": {"tool": "mcp__host__merge_pr", "args": {}}})
    assert await goals.consider_implied(m, req, model=model({"outcome": "Dana can sign in"})) is None
    assert goals.listing(m.store) == []
    await m.close_all()


# --- every goal message goes to the updates chat -------------------------------------------------

@pytest.mark.asyncio
async def test_goal_messages_go_to_updates_even_inside_his_imessage_turn(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)              # updates: Telegram
    token = ownerroute.begin_turn("imessage")              # a turn of his that is still open
    try:
        g = await goals.consider_stated(m, owner_request(m, CASE1[0], chat=OWNER_THREAD), model=model(CASE1[1]))
        await goalbeat.met(m, g, "#1 done: STATUS: OK")
        g2 = goals.create(m.store, title="Club inbox", outcome="No club email waits a day", kind="standing",
                          metric={"name": "waiting emails", "unit": "emails", "target": 0, "direction": "at_most",
                                  "current": 3})
        goals._set(m.store, g2["id"], next_check_at=time.time() + 3600)

        async def fake_check(manager, check):
            return {"ok": None, "value": 3.0, "evidence": "counted"}
        monkeypatch.setattr(goals, "run_check", fake_check)
        goals._set(m.store, g2["id"], metric={**goals.get(m.store, g2["id"])["metric"],
                                              "read": {"kind": "env", "name": "EXAMPLE"}})
        await goalbeat.check_goal(m, goals.get(m.store, g2["id"]), time.time(), allow_run=False)
    finally:
        ownerroute.end_turn(token)
    assert where(channel) == [(TG, "telegram")] * 3
    met_line = telegram.visible(channel.sent[1][1])
    assert met_line.startswith("Your goals have changed\n\nGoals: The rules library stays current") and "STATUS" not in met_line and "#1" not in met_line
    await m.close_all()


@pytest.mark.asyncio
async def test_several_goal_changes_within_minutes_are_one_message(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_NOTICE_BATCH_S", "0.05")
    settings.invalidate()
    m, channel = build(tmp_path, monkeypatch)
    for case in (CASE1, CASE4, CASE6):
        await goals.consider_stated(m, owner_request(m, case[0]), model=model(case[1]))
    assert channel.sent == []
    await asyncio.sleep(0.2)
    (target, said, mode, _), = channel.sent
    said = telegram.visible(said)
    assert mode == "telegram" and said.startswith("3 new goals were added for you\n\nGoals:\n\u2022 ")
    assert said.count("\n\u2022 ") == 3 and "Undo" not in said
    await m.close_all()


@pytest.mark.asyncio
async def test_his_group_message_is_not_a_reply_turn(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    turns = []
    real = ownerroute.begin_turn
    monkeypatch.setattr(ownerroute, "begin_turn", lambda mode: (turns.append(mode), real(mode))[1])
    await m.get(GROUP).handle_inbound("@helper what's up", "telegram", dict(GROUP_META))
    assert [t for t in turns if t] == []
    await m.get(TG).handle_inbound("prepared", "telegram", {"telegram_chat_id": OWNER_TG,
                                                            "telegram_user_id": OWNER_TG})
    assert "telegram" in turns                             # his own chat still is
    await m.close_all()


@pytest.mark.asyncio
async def test_a_code_change_outcome_for_a_group_request_is_an_update_in_whole_sentences(tmp_path, monkeypatch):
    monkeypatch.setenv("UPDATES_CHANNEL", "telegram")
    m, channel = build(tmp_path, monkeypatch)
    req = owner_request(m, "create a login for Dana", state="done", status={"ok": True})
    error = ("Sign-in is gated by the members table, not by the code. The repo has no seed file for it, so a "
             "PR alone changes nothing. Granting access needs a database row added outside the repo by "
             "someone with write access to the members table. " + "Background detail. " * 20)
    monkeypatch.setattr(codework.devwork, "base_dir", lambda: tmp_path)
    monkeypatch.setattr(codework.devwork, "run", lambda *a, **kw: _done(codework.devwork.DevResult(ok=False, error=error, pr_url=PR3)))
    from inkbox_claude.gate import agentmux
    monkeypatch.setattr(agentmux, "reserve", lambda *a: "blatbot-code-test")
    token = ownerroute.begin_turn("imessage")              # even inside a turn of his
    try:
        await codework.run_change(m, req.id, "example-org/example-app", "add Dana")
    finally:
        ownerroute.end_turn(token)
    (target, said, mode, _), = channel.sent
    assert (target, mode) == (TG, "telegram")
    reason = telegram.visible(said)[:-len("Link: " + PR3)].rstrip()
    assert telegram.visible(said).endswith("\n\nLink: " + PR3) and reason.endswith(".")      # whole sentences, then the PR
    assert "Granting access needs a database row added outside the repo" in reason
    await m.close_all()


PR3 = "https://github.com/example-org/example-app/pull/3"


async def _done(value):
    return value


# --- messages end on whole sentences ------------------------------------------------------------

def test_fit_sentences_drops_whole_sentences_and_keeps_the_one_that_says_what_is_needed():
    text = ("The sign-in is gated by a members table. The repo has no seed file. It was checked twice. "
            "Granting access needs a database row added outside the repo.")
    out = ownertext.fit_sentences(text, 90)
    assert out.endswith("outside the repo.") and out.startswith("The sign-in is gated")
    assert "checked twice" not in out
    assert ownertext.fit_sentences("Short and whole.", 200) == "Short and whole."
    # A tail already cut mid-sentence is dropped, never sent as if whole.
    assert ownertext.fit_sentences("It failed. The log says the build ran out", 200) == "It failed."
    assert ownertext.fit_sentences("Merged it. Access needs a database row added out", 200).endswith("added out.")


# --- the guard: one routing function for everything sent to him ----------------------------------

ROOT = pathlib.Path(__file__).resolve().parents[1] / "inkbox_claude"
OWNER_WORDS = ("approver_conv", "approver_telegram_id", "approver_imessage_conversation_id", "ownerroute.targets(")
# The only functions allowed to address his chats and send in the same body. Each one routes
# through ownerroute.pick or is the delivery itself:
ALLOWED = {
    "gate/manager.py:send_to_approver",          # the one routing function (ownerroute.pick)
    "gate/manager.py:send_schedule_notice",      # picks with ownerroute.pick; iMessage only as fallback
    "gate/outcomes.py:send_message",             # a run's own send to "robin", routed by _to_owner/pick
    "sessions.py:_handoff_to_approver",          # the pre-gate session manager (not used by the gate)
    "sessions.py:_escalate",                     # the pre-gate session manager (not used by the gate)
}


def _functions():
    for path in sorted(ROOT.rglob("*.py")):
        src, tree = source_scan.parsed(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield path.relative_to(ROOT).as_posix(), node, source_scan.segment(src, node)


def _sends(node) -> bool:
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            f = call.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in ("send", "send_fn", "_send"):
                return True
    return False


@pytest.mark.slow
def test_nothing_reaches_his_chats_except_through_the_routing_function():
    found = set()
    for rel, node, src in _functions():
        if any(w in src for w in OWNER_WORDS) and _sends(node):
            found.add(f"{rel}:{node.name}")
    assert found <= ALLOWED, (
        "New code sends to the owner's own chats without manager.send_to_approver (ownerroute.pick): "
        f"{sorted(found - ALLOWED)}. Send through send_to_approver, with unprompted=True for anything "
        "it says on its own.")


GOAL_SENDERS = {
    # function: what each send_to_approver call in it must carry
    "flush_notices": "unprompted",                       # every goal notice
    "proposal_slot": "ask",                              # a proposal is an ask (asks channel)
    "ask_once": "ask",                                   # a goal's one question is an ask
    "handle_owner_text": "",                             # his own words answered where he wrote them
}


@pytest.mark.parametrize("module", ["gate/goals.py", "gate/goalbeat.py"])
def test_every_goal_message_is_an_update_or_an_ask(module):
    src = (ROOT / module).read_text()
    tree = ast.parse(src)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in ast.walk(fn):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "send_to_approver"):
                continue
            assert fn.name in GOAL_SENDERS, f"{module}:{fn.name} sends to him directly; use goals.tell"
            need = GOAL_SENDERS[fn.name]
            kws = {k.arg: k.value for k in call.keywords}
            if need == "unprompted":
                assert isinstance(kws.get("unprompted"), ast.Constant) and kws["unprompted"].value is True
            elif need == "ask":
                assert "ask" in kws


def test_the_code_change_outcome_is_marked_by_where_the_request_came_from():
    src = (ROOT / "gate/codework.py").read_text()
    seg = src[src.index("didn't reach a PR{wording.another_time(round_)} — {reason}"):][:300]
    assert "unprompted=ownerroute.unprompted(manager, fresh)" in seg and "[:220]" not in src
