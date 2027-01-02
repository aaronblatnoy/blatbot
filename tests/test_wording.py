"""Tests for inkbox_claude.gate.wording: turning a failed run's status into
plain words, and assembling the whole result message a person receives."""

from __future__ import annotations

from inkbox_claude.gate import wording


def test_fallback_title_drops_the_bridge_group_tag():
    tagged = ("[telegram group: Lantern Crew Chat | from: Robin Vale | your reply goes to the whole "
              "group; answer only what was asked of you]\nblatbot, can you send desmond my repo")
    assert wording.fallback_title_from_message(tagged) == "blatbot, can you send desmond my repo"
    assert wording.fallback_title_from_message("plain ask") == "plain ask"


def test_plain_dashes_writes_em_dashes_out_as_punctuation():
    assert wording.plain_dashes("Elmwood check \u2014 results") == "Elmwood check, results"
    assert wording.plain_dashes("I checked the log \u2014 there's no record.") == "I checked the log, there's no record."
    assert wording.plain_dashes("sent \u2014 Blatbot") == "sent, Blatbot"
    assert wording.plain_dashes("Thanks for today.\n\u2014 Blatbot") == "Thanks for today.\n- Blatbot"
    assert wording.plain_dashes("and then \u2014") == "and then"
    assert wording.plain_dashes("done \u2014 , really") == "done, really"
    assert wording.plain_dashes("open 9\u20135, 2024\u201325") == "open 9\u20135, 2024\u201325", "ranges keep their en dash"
    assert wording.plain_dashes("the list \u2013 all eight") == "the list, all eight", "a spaced en dash is an em dash in disguise"
    plain = "No dashes here, just a comma."
    assert wording.plain_dashes(plain) is plain
    assert wording.plain_dashes("") == ""


BUFFER_ERROR = (
    "Failed to decode JSON: JSON message exceeded maximum buffer size of "
    "1048576 bytes while reading from the executor's stdout pipe."
)


def test_buffer_size_error_maps_to_plain_clause():
    status = {"ok": False, "error": BUFFER_ERROR, "tool_calls": []}
    assert wording.failure_in_words(status) == "input too large"
    assert wording.next_step(status) == ""


def test_timeout_maps_to_plain_clause():
    status = {"ok": False, "error": "timed out after 300s", "tool_calls": []}
    assert wording.failure_in_words(status) == "Request timed out"


def test_timeout_wins_over_denied_tools_present():
    # A timeout can carry a denied list from steps taken before it ran out of
    # time; the timeout signature still wins.
    status = {"ok": False, "error": "timed out after 300s",
              "denied": [{"tool": "mcp__lakeside-admin__lakeside_update_member", "reason": "scope"}]}
    assert wording.failure_in_words(status) == "Request timed out"


def test_permission_refusal_names_the_scope_label(monkeypatch):
    fake_scopes = {"lakeside_write": {"tools": ["mcp__lakeside-drive__modify_sheet_values"]}}
    monkeypatch.setattr(wording._scopes, "SCOPES", fake_scopes)
    monkeypatch.setattr(wording.schedprop, "LABELS", {"lakeside_write": "change Lakeside's sheets"})
    status = {"ok": False, "error": "", "denied": [{"tool": "mcp__lakeside-drive__modify_sheet_values", "reason": "scope"}]}
    assert wording.failure_in_words(status) == "permission needed to change Lakeside's sheets"
    assert wording.next_step(status) == ""


def test_permission_refusal_with_unknown_tool_falls_back():
    status = {"ok": False, "error": "", "denied": [{"tool": "mcp__made-up__frobnicate", "reason": "scope"}]}
    assert wording.failure_in_words(status) == "permission needed to do part of this"
    assert wording.next_step(status) == ""


def test_held_without_denied_tools_is_also_a_refusal():
    status = {"ok": False, "error": "", "held": True, "denied": []}
    assert wording.failure_in_words(status) == "permission needed to do part of this"


def test_network_failure_names_the_system_from_the_last_tool_call():
    status = {"ok": False, "error": "connection refused", "tool_calls": ["mcp__coolify__deploy"]}
    assert wording.failure_in_words(status) == "Coolify connection failed"


def test_login_failure_names_the_system():
    status = {"ok": False, "error": "401 unauthorized, session expired",
              "tool_calls": ["mcp__quickbooks__qb_run_report"]}
    assert wording.failure_in_words(status) == "QuickBooks connection failed"


def test_network_failure_with_unidentifiable_tool_is_generic():
    status = {"ok": False, "error": "connection refused", "tool_calls": ["mcp__some-unlisted-server__thing"]}
    assert wording.failure_in_words(status) == "Service connection failed"


def test_network_failure_with_no_tool_calls_is_generic():
    status = {"ok": False, "error": "DNS resolution failed", "tool_calls": []}
    assert wording.failure_in_words(status) == "Service connection failed"


def test_unrecognized_error_is_generic():
    status = {"ok": False, "error": "KeyError: 'foo'", "tool_calls": []}
    assert wording.failure_in_words(status) == "key error"
    assert wording.next_step(status) == ""


def test_failure_message_shape_has_no_raw_text():
    status = {"ok": False, "error": BUFFER_ERROR, "final_status": "", "tool_calls": []}
    msg = wording.failure_message("pull the Q3 numbers", status)
    assert msg == "Pull the Q3 numbers didn't go through: input too large."
    assert "Traceback" not in msg and "JSON" not in msg and "Exception" not in msg
    assert "bytes" not in msg and "scope" not in msg
    assert not any(c in msg for c in "*_`#")


def test_failure_message_offers_partial_findings_when_present():
    status = {"ok": False, "error": "timed out after 300s",
              "final_status": "Checked 4 of 10 vendors before it ran out of time."}
    msg = wording.failure_message("audit the vendor list", status)
    assert "\n" not in msg and "say" not in msg.lower()
    assert wording.failure_buttons(4, status)[0][1]["text"] == "Send what you have"
    assert "Checked 4 of 10 vendors" not in msg  # the raw narration itself is never echoed


def test_failure_message_has_no_partial_offer_when_nothing_was_found():
    status = {"ok": False, "error": "timed out after 300s", "final_status": ""}
    msg = wording.failure_message("audit the vendor list", status)
    assert "send what you have" not in msg


def test_failure_message_never_says_that_failed():
    for status in (
        {"ok": False, "error": BUFFER_ERROR},
        {"ok": False, "error": "timed out after 10s"},
        {"ok": False, "error": "", "denied": [{"tool": "x", "reason": "scope"}]},
        {"ok": False, "error": "weird traceback garbage"},
    ):
        msg = wording.failure_message("do a thing", status)
        assert "That failed" not in msg


def test_success_message_keeps_a_sentence_as_is():
    assert wording.success_message("I checked the calendar: three events on Tuesday.") == \
        "I checked the calendar: three events on Tuesday."


def test_success_message_adds_done_prefix_to_a_fragment():
    assert wording.success_message("booked") == "Done. booked"


def test_success_message_handles_empty_result():
    assert wording.success_message("") == "Done."
    assert wording.success_message("   ") == "Done."


# -- one channel after a call ends -------------------------------------------
# These reuse the gate test harness (tests/test_gate.py) rather than duplicate it.

import asyncio

from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_gate import make_manager, voice_meta, approver_meta, ROBIN_PHONE
from tests.quiet import until_quiet


def _phone_manager(tmp_path, *, trust, active):
    m, sent = make_manager(tmp_path)
    m.approver_phone = ROBIN_PHONE
    m.voice_trust_approver = trust
    m.call_active = lambda chat_id: active
    return m, sent


def test_failed_voice_request_after_hangup_sends_once_and_stores_once(tmp_path):
    m, sent = _phone_manager(tmp_path, trust=True, active=False)
    m.executor.result = {"ok": False, "error": "connection refused", "tool_calls": ["mcp__coolify__deploy"], "raw": "connection refused"}
    # The initial ack ("On it.") is the only router.route call this turn makes: a
    # failed request's message is always wording.py's own text ("it could not reach
    # Coolify", built from the status and the known tool->system name), never a model's
    # rephrasing of it -- so no next_note canned reply is needed or used here.
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Deploy the app", scopes=["web"], summary="deploy the app"))

    async def go():
        await m.get("p1").handle_inbound("deploy the app for me", "voice", voice_meta())
        await until_quiet()
    asyncio.run(go())

    result_sends = [row for row in sent if "Coolify connection failed" in row[1]]
    assert len(result_sends) == 1, f"expected exactly one send of the result, got {result_sends}"
    assert result_sends[0][2] in ("imessage", "sms")
    rows = m.store.history("p1", limit=50) + m.store.history(OWNER_THREAD, limit=50)
    stored = [row for row in rows if row["kind"] == "outbound" and "Coolify connection failed" in row["text"]]
    assert len(stored) == 1, f"expected exactly one stored outbound row for the result, got {stored}"
    assert "connection refused" not in result_sends[0][1]


# -- messages while a request is still running --------------------------------

def test_fixed_progress_phrases_are_recognized():
    for text in ("are you working on it?", "Are you working on this", "status",
                 "how's it going?", "did you start?", "any update?"):
        assert wording.is_progress_question(text)


def test_question_mark_with_no_new_task_verb_is_a_progress_question():
    assert wording.is_progress_question("is that done yet?")
    assert wording.is_progress_question("almost there?")


def test_question_mark_naming_a_new_task_is_not_a_progress_question():
    assert not wording.is_progress_question("can you also email Bob?")
    assert not wording.is_progress_question("could you book Tuesday at 6 instead?")


def test_plain_statement_is_not_a_progress_question():
    assert not wording.is_progress_question("it's in the Fall 2026 responses sheet")
    assert not wording.is_progress_question("")


def test_progress_status_line_uses_latest_step_when_available():
    started = 1_700_000_000.0
    line = wording.progress_status_line(started, "now working on get events", "pull my schedule")
    assert line.startswith("Yes. Started ")
    assert line.endswith("now working on get events.")


def test_progress_status_line_falls_back_to_summary():
    started = 1_700_000_000.0
    line = wording.progress_status_line(started, None, "pull my schedule")
    assert line.endswith("still working on pull my schedule.")


def test_latest_step_from_tool_calls():
    # What is being done, in plain words: never the tool's name (2026-12-23).
    assert wording.latest_step_from_tool_calls(["mcp__lakeside-drive__read_sheet_values"]) == \
        "working in a spreadsheet"
    assert wording.latest_step_from_tool_calls([]) is None
    assert wording.latest_step_from_tool_calls(None) is None


def test_progress_reply_during_a_run(tmp_path):
    m, sent = make_manager(tmp_path)
    m.executor = _HoldingExecutor()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x",
                                 request=RouterRequest(prompt="pull it", scopes=["web"], summary="pull the report"))

    async def go():
        s = m.get("robin")
        await s.handle_inbound("pull the report", "imessage", approver_meta())
        await m.executor.started.wait()
        await s.handle_inbound("are you working on it?", "imessage", approver_meta())
        m.executor.release.set()
        await until_quiet()
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert outbound[0] == "On it."
    assert "pull the report: running," in outbound[1] and not outbound[1].startswith(("Yes", "No"))


class _HoldingExecutor:
    """A minimal stand-in: blocks on run() until released, like test_gate's
    HoldingExecutor, without importing test_gate's FakeExecutor base (keeps this
    file's harness fixtures self-contained aside from make_manager/voice_meta)."""

    def __init__(self):
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.ran = []
        self.result = {"ok": True, "summary": "Found it.", "tool_calls": ["mcp__host__rows_where"], "raw": "x"}

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.started.set()
        self.ran.append(req.id)
        await self.release.wait()
        return self.result


# -- "try again" / "send what you have" ----------------------------------------

def test_try_again_recognized():
    for text in ("try again", "Try it again.", "retry", "please try again?"):
        assert wording.is_try_again(text)
    assert not wording.is_try_again("try the other sheet instead")


def test_send_what_you_have_recognized():
    for text in ("send what you have", "Send me what you have."):
        assert wording.is_send_what_you_have(text)
    assert not wording.is_send_what_you_have("send the invoice")


def test_retry_window():
    now = 1_700_100_000.0
    assert wording.within_retry_window(now - 60, now)
    assert wording.within_retry_window(now - 11 * 3600, now)
    assert not wording.within_retry_window(now - 13 * 3600, now)
    assert not wording.within_retry_window(None, now)


def test_send_what_you_have_text_prefers_final_status():
    status = {"final_status": "Checked 4 of 10 vendors.", "raw": "raw narration", "summary": "s"}
    assert wording.send_what_you_have_text(status) == "Checked 4 of 10 vendors."


def test_send_what_you_have_text_falls_back_when_nothing_was_found():
    assert wording.send_what_you_have_text({}) == "There is nothing more to send; the run left no findings."


def test_retry_request_recreates_with_same_prompt_and_scopes(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(
        prompt="P1 exact prompt", scopes=["calendar"], summary="look something up"))
    asyncio.run(m.get("c1").handle_inbound("look it up", "email", {"sender": "cand@hvc.example.edu", "to": "cand@hvc.example.edu",
                                                                   "subject": "x", "contact": {"id": "c1", "name": "Cand"}}))
    rid = m.store.pending()[0].id
    original = m.store.get_request(rid)
    m.store.set_state(rid, "failed", status={"ok": False, "error": "connection refused"})
    failed = m.store.get_request(rid)

    retried = m.retry_request(failed, approved=False)
    assert retried.id != failed.id
    assert retried.prompt == original.prompt and retried.scopes == original.scopes
    assert retried.summary == "look something up"
    assert retried.state == "pending"          # needed approval before; needs it again

    retried2 = m.retry_request(failed, approved=True)
    assert retried2.state == "approved"


def test_send_it_is_not_taken_as_send_what_you_have():
    assert wording.is_send_what_you_have("send it") is False


def test_a_read_scope_with_a_changing_tool_is_not_read_only():
    assert wording.truly_read_only("web") is True
    assert wording.truly_read_only("contacts") is False
    assert wording.truly_read_only("marlow_calendar") is False
    assert wording.truly_read_only("email_send") is False


# -- usage-limit classification (item 7): a session/usage/rate limit, quota,
# overload, or exhausted credit balance is its own case, with its own wording,
# and never offers "try again" as an immediate fix. --------------------------

SESSION_LIMIT_ERROR = (
    "Claude Code returned an error result: You've hit your session limit "
    "· resets 3:10pm (America/New_York) (exit code: 1)"
)


def test_usage_limit_with_reset_time_names_the_time_and_does_not_offer_try_again():
    status = {"ok": False, "error": SESSION_LIMIT_ERROR, "tool_calls": []}
    msg = wording.failure_message("check the schedule", status)
    assert msg.startswith("Held till ") and msg.endswith("3:10pm — usage limit.")
    assert "say \"try again\"" not in msg.lower()
    assert "exit code" not in msg and "Claude Code" not in msg


def test_usage_limit_without_a_reset_time_still_classifies(tmp_path=None):
    status = {"ok": False, "error": "rate limit exceeded, please slow down", "tool_calls": []}
    msg = wording.failure_message("look something up", status)
    assert msg == "Held — usage limit."


def test_usage_limit_wins_over_an_incidental_quota_mention_in_a_denied_tool():
    # A usage-limit error has nothing to do with a denied scope, even when the
    # raw text happens to also mention a tool that was refused earlier in the run.
    status = {"ok": False, "error": "overloaded_error: the model is overloaded",
             "denied": [{"tool": "mcp__lakeside-drive__modify_sheet_values", "reason": "scope"}]}
    msg = wording.failure_message("update the sheet", status)
    assert msg.startswith("Held") and "usage limit" in msg


def test_a_live_runs_own_narration_about_a_third_party_rate_limit_is_not_our_usage_limit():
    # The run completed normally (it has "ok"/"tool_calls", no "error") and explained
    # in its own words that a TOOL it called was rate-limited -- that is not Blatbot's
    # own Claude Code session/weekly/monthly limit, and must not be reported as one.
    status = {"ok": False, "tool_calls": ["mcp__cobalt-crm__crm_people_list"], "denied": [], "held": False,
              "final_status": "The cobalt-crm MCP server is not available -- it returns no tools "
                              "(connection failed with a 429 rate-limit error)."}
    assert wording.failure_category(status) != "usage_limit"


def test_a_genuine_live_quota_exhaustion_is_still_caught_via_error():
    status = {"ok": False, "final_status": "",
              "error": "Claude Code returned an error result: You've hit your session limit "
                       "· resets 3:10pm (America/New_York) (exit code: 1)"}
    assert wording.failure_category(status) == "usage_limit"


def test_a_stored_schedule_run_record_still_classifies_from_final_status():
    # A persisted schedule run (store._schedule_run_from_row) has no "ok" and no
    # "error" column at all -- schedules.py folds the original error into its
    # stored final_status because there is nowhere else to put it -- so that shape
    # must keep reading final_status for this classification.
    stored_run = {"final_status": "You've hit your weekly limit - resets Oct 16, 2pm (exit code: 1)",
                  "result_line": "", "denied": []}
    assert wording.failure_category(stored_run) == "usage_limit"


def test_progress_reply_failed_branch_uses_plain_title_not_raw_summary(tmp_path):
    """Item A11: _progress_reply's failed branch names the request by
    wording.plain_title, same as every other place a request is named -- never the
    raw summary, which for a call request is a hand-off transcript, not a title."""
    m, sent = make_manager(tmp_path)
    s = m.get("robin")
    t = m.store.create_task("deploy the app")
    handoff_summary = "live phone call with an unidentified caller: deploy the app, context: none"
    req = m.store.create_request(chat_id="robin", sender="+15550100001", sender_name="Caller", mode="voice",
                                 subject="", original_message="deploy the app", summary=handoff_summary,
                                 scopes=["web"], prompt="deploy the app", state="failed", task_id=t["id"])
    m.store.set_state(req.id, "failed", status={"ok": False, "error": "connection refused",
                                                "tool_calls": ["mcp__coolify__deploy"], "raw": "connection refused"})
    reply = s._progress_reply(req)
    assert handoff_summary not in reply
    assert "live phone call with an unidentified caller" not in reply


def test_a_run_that_stopped_and_explained_is_reported_in_its_own_words():
    status = {"ok": False, "tool_calls": ["mcp__host__telegram_find_chats"], "denied": [],
              "final_status": 'No chat named "Harbor" on Telegram.\n\n**Missing**: the actual name of the chat. '
                              'Closest: "Harbor Crew Chat". Please confirm which one.\n\n'
                              'STATUS: FAILED — could not find a chat matching "Harbor"'}
    msg = wording.failure_message("the request from the 11:24 PM call", status)
    assert msg == ('No chat named "Harbor" on Telegram.\n\nMissing: the actual name of the chat. '
                   'Closest: "Harbor Crew Chat". Please confirm which one.')
    assert "something broke" not in msg and "try again" not in msg and "STATUS" not in msg
    assert "didn't go through" not in msg and "hit an error" not in msg
    # Its own words are the whole of it: no button offers to send them a second time.
    assert [b["text"] for row in wording.failure_buttons(7, status) for b in row] == ["Try again"]


def test_an_exception_still_gets_the_plain_failure_wording():
    status = {"ok": False, "error": "Failed to decode JSON: JSON message exceeded maximum buffer size of 1048576 bytes...",
              "final_status": "partial notes"}
    assert wording.run_own_explanation(status) == ""
    assert "input too large" in wording.failure_message("the task", status)



# ---------------------------------------------------------------------------
# Access, room-mode and setting lines: the state, never the action
# ---------------------------------------------------------------------------

def test_access_line_states_the_state_and_only_says_was_when_it_changed():
    from inkbox_claude.gate import wording as w
    changed = w.access_line("Desmond Pruitt", ["cobalt teammate"], ["calendar"],
                            old_roles=["general"], old_scopes=[])
    assert changed == "Desmond Pruitt: cobalt teammate (was general); can look up and manage the Lakeside calendar."
    same = w.access_line("Desmond Pruitt", ["cobalt teammate"], ["calendar"],
                         old_roles=["cobalt teammate"], old_scopes=["calendar"])
    read_back = w.access_line("Desmond Pruitt", ["cobalt teammate"], ["calendar"])
    assert same == read_back == "Desmond Pruitt: cobalt teammate; can look up and manage the Lakeside calendar."


def test_access_line_names_a_grant_by_label_never_by_scope_id():
    from inkbox_claude.gate import wording as w
    line = w.access_line("Desmond Pruitt", ["general"], ["calendar"], old_roles=["general"], old_scopes=[])
    assert line == ("Desmond Pruitt: general; can look up and manage the Lakeside calendar "
                    "(was nothing without asking).")
    line = w.access_line("Desmond Pruitt", ["general"], [], old_roles=["general"], old_scopes=["calendar"])
    assert line == ("Desmond Pruitt: general; asks you before doing anything "
                    "(removed: look up and manage the Lakeside calendar).")
    for text in (line, w.mode_line("Room", "mention", old_mode="natural")):
        assert "\u2014" not in text and "calendar" not in text.split(":")[0] and "*" not in text


def test_mode_line_change_repeat_and_read_back():
    from inkbox_claude.gate import wording as w
    assert w.mode_line("Lantern Crew Chat", "silent", old_mode="mention") == \
        "Lantern Crew Chat: silent, never speaks (was mention)."
    assert w.mode_line("Lantern Crew Chat", "silent", old_mode="silent") == \
        w.mode_line("Lantern Crew Chat", "silent") == "Lantern Crew Chat: silent, never speaks."
    assert w.mode_line("Room", "mention", default=True) == "Room: mention, speaks only when named (the default)."


def test_setting_line_change_and_unchanged():
    from inkbox_claude.gate import wording as w
    assert w.setting_line("Bar for speaking in a group unprompted", 0.6, "number", old_value=0.45,
                          changed=True) == "Bar for speaking in a group unprompted: 0.6 (was 0.45)."
    assert w.setting_line("Bar for speaking in a group unprompted", 0.6, "number", old_value=0.6,
                          changed=True) == "Bar for speaking in a group unprompted: 0.6."
    assert w.setting_line("Show me anything it would send", False, "bool", old_value=True, changed=True) == \
        "Show me anything it would send: off (was on)."
    assert w.setting_line("Which engine does the work", "jev", "choice", old_value="claude", changed=True,
                          restart=True) == "Which engine does the work: jev (was claude); takes effect after a restart."


def test_who_has_line():
    from inkbox_claude.gate import wording as w
    assert w.who_has_line("look up and manage the Lakeside calendar", ["Desmond Pruitt", "Bruno Fairley"]) == \
        "Look up and manage the Lakeside calendar: Bruno Fairley and Desmond Pruitt."
    assert w.who_has_line("cobalt teammate", []) == "Cobalt teammate: nobody but you."
