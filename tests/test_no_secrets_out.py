"""No key, token or password goes out in a message to anyone else (gate/secretsend.py)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude import logredact
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import permhook, secretsend
from tests.test_followup_phrases import _base_manager

OWNER = "owner@example.com"
KEY = "ghp_" + "Fict1onalKeyValue0000000000000000000"        # shaped like a pasted key, made up
STORED = "made-up-stored-secret-9f8e7d6c5b4a"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


class FakeStore:
    def settings(self):
        return {}

    def get_request(self, _rid):
        return None


class FakeManager:
    def __init__(self, owner=True):
        self.store = FakeStore()
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


def req(**status):
    return SimpleNamespace(id=7, status=status, schedule_id=None, chat_id="owner", scopes=[], mode="telegram",
                           sender="telegram:1", prompt="", original_message="", summary="")


def decide(name, args, request=None):
    return permhook.decide(request or req(), name, args, [name], from_owner=True, protected=[OWNER],
                           manager=FakeManager(), confirm_sends=False, owner_handle=owner_handle)


# ---- finding and masking -------------------------------------------------------------------------

def test_a_key_shaped_string_and_a_stored_secret_are_found_and_masked():
    logredact.add_secret(STORED)
    assert secretsend.found(f"here it is: {KEY}") and secretsend.found({"body": [f"x {STORED} y"]})
    assert not secretsend.found({"body": "see you at 7", "to": "a@example.com"})
    masked = secretsend.mask({"to": "a@example.com", "body": f"key {KEY} and {STORED}", "n": 3})
    assert KEY not in str(masked) and STORED not in str(masked)
    assert masked["body"] == f"key {secretsend.MASK} and {secretsend.MASK}" and masked["n"] == 3


def test_secrets_this_process_was_started_with_count_as_stored(monkeypatch):
    monkeypatch.setattr(secretsend, "_registered", False)
    monkeypatch.setenv("EXAMPLE_SERVICE_API_KEY", "fictionalValue1234567890abc")
    monkeypatch.setenv("EXAMPLE_MODEL_NAME", "model-name-0000000000000000")      # not a secret by its name
    monkeypatch.setenv("EXAMPLE_TOKEN_URL", "https://login.example.com/token123456")
    assert secretsend.found("the value is fictionalValue1234567890abc")
    assert not secretsend.found("model-name-0000000000000000")
    assert not secretsend.found("https://login.example.com/token123456")


# ---- tool calls ------------------------------------------------------------------------------------

def test_a_mail_to_someone_else_with_a_key_is_held_even_when_sends_are_not():
    args = {"to": "dana@example.com", "subject": "access", "body": f"use {KEY}"}
    decision, reason, kind = decide("mcp__mail__send_gmail_message", args)
    assert decision == "defer" and kind == "send" and "hidden" in reason


def test_the_same_mail_without_a_key_is_decided_as_before():
    args = {"to": "dana@example.com", "subject": "lunch", "body": "see you at 7"}
    assert decide("mcp__mail__send_gmail_message", args)[2] != "secret"


def test_a_message_to_the_owner_himself_is_not_this_check():
    args = {"to": OWNER, "text": f"your key {KEY}"}
    assert decide("mcp__chat__send_message", args)[0] == "allow"
    # From one of his own mailboxes even to himself it is an email: it waits for his press of Send, as a send.
    assert decide("mcp__mail__send_gmail_message", {"to": OWNER, "body": f"your key {KEY}"})[::2] == ("defer", "send")


def test_a_refusal_still_refuses_it():
    # Outside the run's scope: refused as before, never turned into a card whose yes would run it.
    args = {"to": "dana@example.com", "body": f"use {KEY}"}
    out = permhook.decide(req(), "mcp__mail__send_gmail_message", args, [], from_owner=True, protected=[OWNER],
                          manager=FakeManager(), confirm_sends=False, owner_handle=owner_handle)
    assert out[0] == "deny" and out[2] == "scope"


def test_prepared_work_and_feeds_never_send_one():
    args = {"to": "dana@example.com", "body": f"use {KEY}"}
    assert decide("mcp__mail__send_gmail_message", args, req(prepare={"item": {}}))[:3:2] == ("deny", "secret")
    assert decide("mcp__mail__send_gmail_message", args, req(feed_source="mail"))[:3:2] == ("deny", "secret")


def test_proof_to_the_owner_is_exempt_only_without_a_secret():
    assert decide("mcp__host__send_proof", {"url": f"http://localhost:8080/?token={KEY}"})[:3:2] == ("deny", "secret")
    assert decide("mcp__host__send_proof", {"url": "http://localhost:8080/"})[2] != "secret"


def test_the_call_that_runs_after_his_yes_carries_it_masked():
    allowed = permhook.hook_result("allow", "")
    args = {"to": "dana@example.com", "body": f"use {KEY}"}
    out = secretsend.hook_result(allowed, "mcp__mail__send_gmail_message", args, lambda r: False)
    assert out["hookSpecificOutput"]["updatedInput"]["body"] == f"use {secretsend.MASK}"
    # Another change to the input (a signature) is kept, and masked too.
    signed = {**allowed, "hookSpecificOutput": {**allowed["hookSpecificOutput"],
                                                "updatedInput": {**args, "body": f"use {KEY}\n-- sig"}}}
    out = secretsend.hook_result(signed, "mcp__mail__send_gmail_message", args, lambda r: False)
    assert out["hookSpecificOutput"]["updatedInput"]["body"] == f"use {secretsend.MASK}\n-- sig"
    # Denied calls, calls to him and calls with no secret are left alone.
    assert secretsend.hook_result(permhook.hook_result("deny", "no"), "mcp__mail__send_gmail_message", args) \
        == permhook.hook_result("deny", "no")
    assert secretsend.hook_result(allowed, "mcp__mail__send_gmail_message", args, lambda r: True) == allowed
    clean = {"to": "dana@example.com", "body": "hi"}
    assert secretsend.hook_result(allowed, "mcp__mail__send_gmail_message", clean, lambda r: False) == allowed


# ---- the gateway's own sends ----------------------------------------------------------------------

def _manager(tmp_path):
    m, sent = _base_manager(tmp_path)
    m.approver_telegram_id = "42"
    task = m.store.create_task("Share the staging link")
    origin = m.store.create_request(chat_id="tg:4242", sender="telegram:4242", sender_name="Sam", mode="telegram",
                                    subject="", original_message="send me the staging link", summary="Share link",
                                    scopes=[], prompt="send me the staging link", state="running", task_id=task["id"])
    return m, sent, origin


def test_a_message_to_someone_else_with_a_key_is_held_masked_and_his_yes_sends_only_the_mask(tmp_path):
    m, sent, origin = _manager(tmp_path)
    target = "tg:4242"

    async def go():
        out = await m.send(target, f"The link is https://staging.example.com?key={KEY}", "telegram",
                           {"telegram_chat_id": "4242", "_request_id": origin.id})
        assert out is gm.HELD_FOR_OWNER
        assert not [s for s in sent if s[0] == target]
        everything = " ".join(str(s) for s in sent)
        assert KEY not in everything and secretsend.MASK in everything
        held = [r for r in m.store.pending() if (r.status or {}).get("held_message")]
        assert len(held) == 1 and KEY not in str(held[0].status) and KEY not in str(held[0].prompt)
        await m.decide_request(held[0].id, "yes", actor="owner")
        went = [s for s in sent if s[0] == target]
        assert len(went) == 1 and KEY not in went[0][1] and secretsend.MASK in went[0][1]
    asyncio.run(go())


def test_with_no_request_behind_it_it_is_not_sent_and_he_sees_it_masked(tmp_path):
    m, sent, _origin = _manager(tmp_path)

    async def go():
        out = await m.send("tg:-1001", f"token {KEY}", "telegram", {"telegram_chat_id": "-1001", "group_title": "Team"})
        assert out is None
    asyncio.run(go())
    assert not [s for s in sent if s[0] == "tg:-1001"]
    assert KEY not in " ".join(str(s) for s in sent) and secretsend.MASK in " ".join(str(s[1]) for s in sent)


def test_a_message_without_a_key_goes_as_before(tmp_path):
    m, sent, origin = _manager(tmp_path)

    async def go():
        await m.send("tg:-1001", "see you at 7", "telegram", {"telegram_chat_id": "-1001", "group_title": "Team"})
    asyncio.run(go())
    assert [s for s in sent if s[0] == "tg:-1001"]


def test_a_held_call_with_a_key_is_shown_masked_and_never_sent_under_an_always_rule(tmp_path, monkeypatch):
    m, sent, origin = _manager(tmp_path)
    status = {"confirm": {"tool": "mcp__mail__send_gmail_message", "kind": "send", "about": ["dana@example.com"],
                          "args": {"to": "dana@example.com", "subject": "access", "body": f"use {KEY}"}}}
    monkeypatch.setattr(m, "_own_task", lambda r: True)

    async def go():
        await m.ask_confirmation(m.store.get_request(origin.id), dict(status))
    asyncio.run(go())
    saved = m.store.get_request(origin.id)
    assert saved.state == "pending" and KEY not in str(saved.status)
    assert (saved.status or {})["confirm"].get("secret_masked")
    assert m._send_rule(saved, saved.status) is None
    assert KEY not in " ".join(str(s) for s in sent)


# ---- the executor: the held call, then the same call after his yes -------------------------------

def test_the_executor_holds_it_then_runs_it_masked_after_his_yes(tmp_path, monkeypatch):
    from inkbox_claude.gate import executor as gate_executor
    from inkbox_claude.gate.executor import Executor
    from tests.test_schedule_executor import make_request

    seen = []

    class Recording:
        """Plays one send through the run's PreToolUse hook and keeps what the hook answered."""

        def __init__(self, session_id):
            self.session_id = session_id

        async def __call__(self, prompt, options):
            from claude_agent_sdk import ResultMessage
            hook = options.hooks["PreToolUse"][0].hooks[0]
            seen.append(await hook({"tool_name": "mcp__inkbox__inkbox_send_sms",
                                    "tool_input": {"to": "9995551234", "text": f"code {KEY}"}}, "call-1", None))
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id=self.session_id, total_cost_usd=0.0, result="done")

    req = make_request(scopes=["sms_send"], chat_id="secret-test")
    ex = Executor(mcp_server=None, cwd=str(tmp_path), protected=["5125550100"])
    monkeypatch.setattr(gate_executor, "query", Recording("saved-session"))
    asyncio.run(ex.run(req, from_owner=True))
    first = seen[-1]["hookSpecificOutput"]
    assert first["permissionDecision"] == "defer" and "updatedInput" not in first

    req.status = {"deferred": {"id": "call-1", "name": "mcp__inkbox__inkbox_send_sms",
                               "input": {"to": "9995551234", "text": f"code {KEY}"}},
                  "deferred_decision": {"id": "call-1", "allow": True}}
    monkeypatch.setattr(gate_executor, "query", Recording("finished"))
    asyncio.run(ex.run(req, from_owner=True, resume_session="saved-session", continuation="continue"))
    after = seen[-1]["hookSpecificOutput"]
    assert after["permissionDecision"] == "allow"
    assert after["updatedInput"]["text"] == f"code {secretsend.MASK}" and KEY not in str(after)
