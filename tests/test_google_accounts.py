"""Each Google Workspace connection works for exactly one account, from settings (gate/googleaccounts.py)."""
import asyncio
import types

import pytest

from inkbox_claude.gate import googleaccounts as ga
from inkbox_claude.gate import jevagent, permhook, outcomes
from inkbox_claude.gate.scopes import ORG_ACCOUNT, OWNER_ACCOUNT

WORK = "work-google"
WORK_MAIL = "dana@work.example"
SIDE = "side-google"
SIDE_MAIL = "dana@side.example"
CLI_SIGNIN = "someone@assistant.example"      # the address the assistant's own sign-in runs under
AUTH = ("**ACTION REQUIRED: Google Authentication Needed for Gmail (x)**\n\nTo proceed, the user must "
        "authorize this application. Call start_google_auth.")


@pytest.fixture(autouse=True)
def listed(monkeypatch, tmp_path):
    monkeypatch.setenv("GATE_WORK_GOOGLE_ACCOUNT", WORK_MAIL)
    monkeypatch.setattr(ga, "CONNECTIONS", [{"server": WORK, "account_env": "GATE_WORK_GOOGLE_ACCOUNT"},
                                            {"server": SIDE, "account": SIDE_MAIL},
                                            {"server": "empty-google", "account_env": "GATE_UNSET_GOOGLE_ACCOUNT"}])
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / f"{WORK_MAIL}.json").write_text("{}")
    monkeypatch.setattr(ga, "_server_cfg", lambda server: {"env": {ga.CREDENTIALS_ENV: str(creds)}}
                        if server == WORK else {"env": {ga.CREDENTIALS_ENV: str(tmp_path / "none")}})
    monkeypatch.setattr(ga, "_FAULTS", {})
    yield


def test_wrong_address_goes_out_with_the_connections_account():
    args = {"user_google_email": CLI_SIGNIN, "query": "from:david"}
    pinned = ga.pin(f"mcp__{WORK}__search_gmail_messages", args)
    assert pinned == {"user_google_email": WORK_MAIL, "query": "from:david"}
    assert args["user_google_email"] == CLI_SIGNIN        # the caller's dict is not changed in place
    # As the permission hook returns it: an allowed call carries the account in updatedInput.
    out = ga.hook_result(permhook.hook_result("allow", ""), f"mcp__{WORK}__search_gmail_messages", args)
    assert out["hookSpecificOutput"]["updatedInput"]["user_google_email"] == WORK_MAIL
    # A refusal or a hold is left as it is.
    held = permhook.hook_result("defer", "Ask first.")
    assert ga.hook_result(held, f"mcp__{WORK}__draft_gmail_message", args) is held


def test_no_address_gets_it():
    assert ga.pin(f"mcp__{SIDE}__list_calendars", {}) == {"user_google_email": SIDE_MAIL}
    assert ga.pin(f"mcp__{WORK}__get_events", {"calendar_id": "primary"})["user_google_email"] == WORK_MAIL


def test_the_right_address_is_left_alone_and_nothing_logged(caplog):
    args = {"user_google_email": WORK_MAIL.upper()}
    with caplog.at_level("INFO"):
        assert ga.pin(f"mcp__{WORK}__search_gmail_messages", args) is args
    assert not caplog.records


def test_a_correction_logs_one_line_without_any_address(caplog):
    with caplog.at_level("INFO"):
        ga.pin(f"mcp__{WORK}__search_gmail_messages", {"user_google_email": CLI_SIGNIN})
    lines = [r.getMessage() for r in caplog.records if "googleaccounts" in r.getMessage()]
    assert len(lines) == 1 and "@" not in lines[0] and "another address" in lines[0]


def test_a_connection_not_listed_is_untouched():
    args = {"user_google_email": CLI_SIGNIN}
    assert ga.pin("mcp__other-google__search_gmail_messages", args) is args
    assert ga.pin("mcp__empty-google__search_gmail_messages", args) is args      # listed with no address
    assert ga.pin("Read", {"file_path": "/x"}) == {"file_path": "/x"}
    result = permhook.hook_result("allow", "")
    assert ga.hook_result(result, "mcp__other-google__get_events", args) is result


def test_the_instructions_name_every_listed_connections_account():
    text = ga.instructions()
    for server, account in [(WORK, WORK_MAIL), (SIDE, SIDE_MAIL), (ga.ORG_SERVER, ORG_ACCOUNT),
                            (ga.OWNER_SERVER, OWNER_ACCOUNT)]:
        assert f"- every mcp__{server}__ tool takes user_google_email={account}" in text
    assert "empty-google" not in text
    assert "never a mailbox" in text and "signed in under" in text


def test_the_run_prompts_carry_the_account_lines():
    from inkbox_claude.gate import executor
    for prompt in (executor.EXECUTOR_SYSTEM, executor.SCHEDULE_EXECUTOR_SYSTEM, executor.EXECUTOR_SYSTEM_OUTCOMES):
        assert f"mcp__{ga.ORG_SERVER}__ tool takes user_google_email={ORG_ACCOUNT}" in prompt
        assert f"mcp__{ga.OWNER_SERVER}__ tool takes user_google_email={OWNER_ACCOUNT}" in prompt
        assert "never a mailbox" in prompt


def test_the_two_existing_account_settings_still_work():
    assert ga.account_for(ga.ORG_SERVER) == ORG_ACCOUNT
    assert ga.account_for(ga.OWNER_SERVER) == OWNER_ACCOUNT
    assert ga.pin(f"mcp__{ga.ORG_SERVER}__search_gmail_messages", {"user_google_email": CLI_SIGNIN}) == \
        {"user_google_email": ORG_ACCOUNT}
    assert ga.pin(f"mcp__{ga.OWNER_SERVER}__get_events", {})["user_google_email"] == OWNER_ACCOUNT
    assert "(Robin's own calendar and mail)" in ga.instructions()


def test_the_shared_tool_box_pins_the_account_on_every_engine():
    seen = []

    async def fake(self, name, args):
        seen.append((name, dict(args)))
        return "ok"

    box = jevagent.ToolBox(None, {})
    box._mcp_text = types.MethodType(fake, box)
    assert asyncio.run(box.call(f"mcp__{WORK}__search_gmail_messages", {"user_google_email": CLI_SIGNIN})) == "ok"
    assert asyncio.run(box.call("mcp__other-google__search_gmail_messages", {"user_google_email": CLI_SIGNIN})) == "ok"
    assert seen == [(f"mcp__{WORK}__search_gmail_messages", {"user_google_email": WORK_MAIL}),
                    ("mcp__other-google__search_gmail_messages", {"user_google_email": CLI_SIGNIN})]


def _box(answers):
    calls = []

    async def fake(self, name, args):
        calls.append(dict(args))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    box = jevagent.ToolBox(None, {})
    box._mcp_text = types.MethodType(fake, box)
    return box, calls


def test_auth_needed_on_a_signed_in_connection_is_retried_once():
    box, calls = _box([AUTH, "3 messages from David"])
    out = asyncio.run(box.call(f"mcp__{WORK}__search_gmail_messages", {"user_google_email": CLI_SIGNIN}))
    assert out == "3 messages from David"
    assert calls == [{"user_google_email": WORK_MAIL}] * 2


def test_auth_needed_raised_as_an_error_is_retried_too():
    box, calls = _box([RuntimeError(AUTH), "the thread"])
    assert asyncio.run(box.call(f"mcp__{WORK}__get_gmail_thread_content", {})) == "the thread"
    assert len(calls) == 2


def test_auth_needed_twice_becomes_the_fault_not_a_sign_in_ask():
    store = types.SimpleNamespace(status={}, notes=[])
    store.get_request = lambda rid: types.SimpleNamespace(id=rid, status=dict(store.status), state="running")
    store.put_status = lambda rid, key, value: store.status.__setitem__(key, value)
    manager = types.SimpleNamespace(store=store, task_note=lambda req, kind, text: store.notes.append((kind, text)))
    req = types.SimpleNamespace(id=7, status={}, schedule_id=None)
    box, calls = _box([AUTH, AUTH])
    box._request, box._manager = req, manager
    with pytest.raises(RuntimeError) as err:
        asyncio.run(box.call(f"mcp__{WORK}__search_gmail_messages", {}))
    assert len(calls) == 2
    text = str(err.value)
    assert "Authentication Needed" not in text and "start_google_auth" not in text
    assert WORK in text and "never ask him to sign in" in text and "@" not in text
    # Recorded for the console: on the request's status and as a task note.
    assert store.status[ga.STATUS_KEY][0]["server"] == WORK
    assert store.notes and store.notes[0][0] == "note"
    # The run may not then ask him to sign in, reconnect, forward or paste ...
    for words in ("Reconnect the work Google sign-in.", "Can you forward David's email or paste its text here?",
                  "Please sign in to Google again."):
        decision, reason, _ = permhook.decide(
            req, outcomes.ASK_TOOL, {"question": words, "kind": "input"}, {outcomes.ASK_TOOL}, from_owner=True,
            protected=[], manager=None, confirm_sends=False, owner_handle=lambda *_: True)
        assert decision == "deny" and reason.startswith("Not asked.") and WORK in reason
        decision, reason, _ = permhook.decide(
            req, outcomes.SEND_TOOL, {"to": "owner", "text": words}, {outcomes.SEND_TOOL}, from_owner=True,
            protected=[], manager=None, confirm_sends=False, owner_handle=lambda *_: True)
        assert decision == "deny" and WORK in reason
    # ... while an ordinary question is still asked.
    assert ga.ask_refusal(req, "Which of the two venues should I hold?") == ""


def test_no_retry_when_the_connection_has_no_credential_for_its_account():
    box, calls = _box([AUTH])
    assert asyncio.run(box.call(f"mcp__{SIDE}__search_gmail_messages", {})) == AUTH
    assert len(calls) == 1
    assert ga.ask_refusal(types.SimpleNamespace(id=8, status={}), "Please sign in to Google again.") == ""


def test_the_claude_engine_hook_retries_and_replaces_the_answer(monkeypatch):
    tries = []

    async def retry(tool, args):
        tries.append((tool, ga.pin(tool, args)))
        return True, "the message from David"

    monkeypatch.setattr(ga, "retry", retry)
    blocks = [{"type": "text", "text": AUTH}]
    out = asyncio.run(ga.post_tool({"tool_name": f"mcp__{WORK}__get_gmail_message_content",
                                    "tool_input": {"user_google_email": CLI_SIGNIN, "message_id": "m1"},
                                    "tool_response": blocks}, types.SimpleNamespace(id=9, status={})))
    assert tries == [(f"mcp__{WORK}__get_gmail_message_content", {"user_google_email": WORK_MAIL, "message_id": "m1"})]
    assert out["hookSpecificOutput"]["updatedMCPToolOutput"] == [{"type": "text", "text": "the message from David"}]
    # An ordinary answer, and any other connection, is left alone.
    assert asyncio.run(ga.post_tool({"tool_name": f"mcp__{WORK}__get_events", "tool_response": "events"})) == {}
    assert asyncio.run(ga.post_tool({"tool_name": "mcp__other-google__get_events", "tool_response": AUTH})) == {}
    assert len(tries) == 1


def test_the_claude_engine_hook_names_the_fault_after_a_second_refusal(monkeypatch):
    async def retry(tool, args):
        return False, AUTH

    monkeypatch.setattr(ga, "retry", retry)
    req = types.SimpleNamespace(id=10, status={})
    out = asyncio.run(ga.post_tool({"tool_name": f"mcp__{WORK}__search_gmail_messages", "tool_input": {},
                                    "tool_response": {"content": [{"type": "text", "text": AUTH}], "isError": True}},
                                   req))
    replaced = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert replaced["isError"] is False and "never ask him to sign in" in replaced["content"][0]["text"]
    assert ga.faults(req) == [WORK]


def test_the_sign_in_refusal_still_applies_without_a_fault():
    from inkbox_claude.gate import ownernamed
    assert ga.ask_refusal(types.SimpleNamespace(id=11, status={}), "Please sign in to Google again.") == ""
    assert ownernamed.signin_refusal("Which venue?") == ""
