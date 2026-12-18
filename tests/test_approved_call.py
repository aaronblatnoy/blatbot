"""His Approve on a proof is the yes for exactly the call its card names, once (gate/approvedcall.py).

2026-12-14, the owner, asked whether his Approve on a proof whose card names the on-approve action should count
as his yes for that send: "Yes, one tap is enough". The call is bound to the request his Approve starts (the
tool and every argument that matters), the permission hook lets exactly that call through once on that request,
any other call or other arguments still ask, and the yes never outlives the request. Every address, task and
message here is invented; nothing touches Telegram or any mail server."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import approvedcall, permhook, proofreview, settings
from test_proof_review import OWNER, env, press, the_item  # noqa: F401
from test_proof_review_inbox import blatbot_task, queued, reach, requests_on, send  # noqa: F401

# A message on a chat connection: an email is never released by an Approve on a proof (only by his press of Send on
# its own card, gate/sendpress.py; test_an_approve_never_releases_an_email below).
TOOL = "mcp__testchat__send_message"
EMAIL_TOOL = "mcp__testmail__send_email"
ARGS = {"to": ["buyer@example.test"], "subject": "Checkout follow-up", "body": "Hello,\n\nthe page is live.",
        "send_at": "2026-12-15T08:00:00-05:00"}
ACTION = "send the drafted follow-up"


def decide(env, req, name=TOOL, args=None):
    return permhook.decide(env.m.store.get_request(req.id), name, dict(ARGS if args is None else args), [name],
                           from_owner=True, protected=[], manager=env.m, confirm_sends=True,
                           owner_handle=lambda r, p=None: False)


def approved_request(env, queued):           # noqa: F811
    task, req = blatbot_task(env)
    send(env, on_approve={"action": ACTION, "call": {"tool": TOOL, "args": ARGS}}, **{"from": {"request_id": req.id}})
    assert press(env, "Approve") == "approved"
    from unittest.mock import AsyncMock
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "done"
    new = requests_on(env, task)[-1]
    env.m.store.set_state(new.id, "running", status=env.m.store.get_request(new.id).status)
    return env.m.store.get_request(new.id)


def test_the_card_names_the_action_and_who_and_when(env, queued):
    _task, req = blatbot_task(env)
    send(env, on_approve={"action": ACTION, "call": {"tool": TOOL, "args": ARGS}}, **{"from": {"request_id": req.id}})
    assert env.sent[-1][1].endswith(f"On Approve: {ACTION} · to buyer@example.test · 2026-12-15T08:00:00-05:00")
    assert the_item(env)["on_approve_call"] == {"tool": TOOL, "args": ARGS}


def test_approve_lets_the_declared_send_through_with_no_second_card(env, queued):
    req = approved_request(env, queued)
    bound = req.status["approved_call"]
    assert bound["tool"] == TOOL and bound["used_at"] is None and bound["proof"] == the_item(env)["id"]
    assert TOOL in req.prompt and "Checkout follow-up" in req.prompt
    # The same call on a request with no bound yes is asked (a held send) as always.
    _t, plain = blatbot_task(env)
    env.m.store.set_state(plain.id, "running", status={})
    assert decide(env, plain)[0] == "defer"
    # On the request his Approve started it runs, once, as already approved, and it is logged.
    assert decide(env, req) == ("allow", "", "approved_call")
    used = env.m.store.get_request(req.id).status["approved_call"]
    assert used["used_at"] and used["send_pass"] is True
    shown = api._request_model(env.m.store.get_request(req.id))["approved_by"]
    assert shown["proof"] == the_item(env)["id"] and shown["tool"] == "send_message" and shown["used_at"]
    assert shown["to"] == ["buyer@example.test"]


def test_the_gateway_hold_on_messages_to_others_does_not_ask_again(env, queued, monkeypatch):
    req = approved_request(env, queued)
    assert decide(env, req)[0] == "allow"
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "1")
    settings.invalidate()
    held = []

    async def hold_message(origin, target, text, mode, meta, **kw):
        held.append(target)
    env.m.hold_message = hold_message
    from inkbox_claude.gate import runguard

    async def on_the_run(text):
        token = runguard.bind(req.id)          # the send is made for this run, as execute() binds it
        try:
            await env.m.send("tg:-100777", text, "telegram", {"telegram_chat_id": "-100777"})
        finally:
            runguard.unbind(token)
    try:
        asyncio.run(on_the_run("the page is live"))
        assert held == []
        # The pass is used once: a second message to someone else on the same run is held as always.
        asyncio.run(on_the_run("one more thing"))
        assert held == ["tg:-100777"]
    finally:
        monkeypatch.delenv("GATE_HOLD_SENDS_TO_OTHERS")
        settings.invalidate()


@pytest.mark.parametrize("change", [
    {"to": ["someone.else@example.test"]},
    {"to": ["buyer@example.test", "extra@example.test"]},
    {"body": "Hello, the page is live and here is a discount."},
    {"subject": "Something else"},
    {"send_at": "2026-12-15T09:00:00-05:00"},
])
def test_a_different_recipient_body_subject_or_time_still_asks(env, queued, change):
    req = approved_request(env, queued)
    assert decide(env, req, args={**ARGS, **change})[0] == "defer"
    assert env.m.store.get_request(req.id).status["approved_call"]["used_at"] is None     # the yes is still unused
    # Whitespace and recipient order are not a different call.
    same = {**ARGS, "body": "Hello,  the page   is live.", "to": ["BUYER@example.test"]}
    assert decide(env, req, args=same) == ("allow", "", "approved_call")


def test_another_tool_on_the_same_request_still_asks(env, queued):
    req = approved_request(env, queued)
    assert decide(env, req, name="mcp__testmail__send_reply")[0] == "defer"
    assert env.m.store.get_request(req.id).status["approved_call"]["used_at"] is None


def test_the_yes_is_used_once_and_never_by_a_second_run(env, queued):
    req = approved_request(env, queued)
    assert decide(env, req)[0] == "allow"
    assert decide(env, req)[0] == "defer"                                    # the same call again asks
    task_id = env.m.store.task_id_for_request(req.id)
    second = env.m.store.create_request(chat_id=req.chat_id, sender=req.sender, sender_name=req.sender_name,
                                        mode=req.mode, subject="", original_message=req.original_message,
                                        summary=req.summary, scopes=req.scopes, prompt=req.prompt + " (again)",
                                        state="approved", task_id=task_id)
    env.m.store.set_state(second.id, "running", status={})
    assert decide(env, second)[0] == "defer"               # a second run never has it


def test_an_approve_never_releases_an_email(env, queued):
    task, req = blatbot_task(env)
    send(env, on_approve={"action": ACTION, "call": {"tool": EMAIL_TOOL, "args": ARGS}},
         **{"from": {"request_id": req.id}})
    assert press(env, "Approve") == "approved"
    from unittest.mock import AsyncMock
    env.m.execute = AsyncMock()
    assert reach(env, queued[0]) == "done"
    new = requests_on(env, task)[-1]
    env.m.store.set_state(new.id, "running", status=env.m.store.get_request(new.id).status)
    decision, _reason, kind = decide(env, env.m.store.get_request(new.id), name=EMAIL_TOOL)
    assert (decision, kind) == ("defer", "send")


def test_the_yes_ends_with_its_request(env, queued):
    req = approved_request(env, queued)
    env.m.store.set_state(req.id, "done", status=env.m.store.get_request(req.id).status)
    assert not approvedcall.take(env.m.store.get_request(req.id), TOOL, ARGS, env.m)


def test_a_retry_of_the_request_does_not_carry_the_yes(env, queued):
    req = approved_request(env, queued)
    env.m.store.set_state(req.id, "failed", status=env.m.store.get_request(req.id).status)
    retry = env.m.retry_request(env.m.store.get_request(req.id), approved=True)
    assert "approved_call" not in (retry.status or {})
    env.m.store.set_state(retry.id, "running", status=retry.status or {})
    assert decide(env, retry)[0] == "defer"


def test_a_message_carrying_a_secret_is_still_held(env, queued):
    from inkbox_claude.gate import secretsend
    req = approved_request(env, queued)
    secret_args = {**ARGS, "body": "the key is " + "ghp_" + "Fict1onalKeyValue0000000000000000000"}   # made up
    assert secretsend.found(secret_args)
    assert decide(env, req, args=secret_args)[0] != "allow"


def test_a_tap_by_anyone_else_never_creates_it(env, queued):
    task, req = blatbot_task(env)
    send(env, on_approve={"action": ACTION, "call": {"tool": TOOL, "args": ARGS}}, **{"from": {"request_id": req.id}})
    for who in ({"from_id": "555"}, {"chat_type": "group", "chat_id": "-100200"}, {"is_bot": True}):
        assert press(env, "Approve", **who) == "refused"
    assert queued == [] and len(requests_on(env, task)) == 1
    assert not any("approved_call" in (r.status or {}) for r in requests_on(env, task))


def test_a_declared_call_is_checked(env):
    from inkbox_claude.gate import localproof
    for bad in ({"action": ACTION, "call": {"args": ARGS}}, {"action": ACTION, "call": {"tool": TOOL, "args": "x"}},
                {"call": {"tool": TOOL, "args": ARGS}}, {"action": ACTION, "call": "send it"}):
        with pytest.raises(localproof.Refused):
            asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": "x", "on_approve": bad}))
    assert env.sent == []
