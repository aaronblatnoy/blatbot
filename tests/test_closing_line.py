"""A run's closing text, to him in his own chat, is held to the rule send_message already has
(gate/closingline.py, 2026-12-12: a closing note about him in the third person had been delivered as the
answer)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from inkbox_claude.gate import askwords, closingline, wording
from tests.test_gate import ROBIN_PHONE, approver_meta, make_manager
from tests.quiet import until_quiet

DEFECT = "Stopping here per Robin's signal to wait."

ORDINARY = [
    "The 3:15 train gets in at 4:40.",
    "Your calendar is free Tuesday afternoon, and Wednesday after 2.",
    "Done. The report is saved to your Drive.",
    "I checked the log: no record of that call.",
    "I could not find a chat named Harbor. Closest is Harbor Crew Chat.",
    "Stopping the build is not needed; it finished at 4:02.",
    "Waiting for your go-ahead on the draft.",
    "Holding the draft until you say so.",
    "Two options: <b>Morning</b> or <b>Afternoon</b>.",
]

THIRD_PERSON_NOTES = [
    DEFECT,
    "I'll stop here, waiting on Robin.",
    "Waiting for Robin's go-ahead.",
    "Holding off, Robin said to wait.",
    "Stopping here as Robin asked.",
]


def _fake_model(reply):
    calls = []

    async def ask(system, prompt):
        calls.append((system, prompt))
        return reply(prompt) if callable(reply) else reply
    ask.calls = calls
    return ask


def owner_session(m):
    s = m.get("owner")
    s.mode, s.reply_meta = "imessage", approver_meta()
    return s


# -- the detector -------------------------------------------------------------------------------

def test_the_defect_line_is_a_working_note_about_him():
    kinds = closingline.found(DEFECT)
    assert "third person" in kinds and "stopping" in kinds
    assert closingline.working_note(DEFECT, kinds)


def test_ordinary_endings_are_untouched():
    for text in ORDINARY:
        assert closingline.found(text) == [], text


def test_every_third_person_note_is_withheld_not_rewritten():
    for text in THIRD_PERSON_NOTES:
        verdict, out, _ = asyncio.run(closingline.vet(text, model=_fake_model("SHOULD NOT BE ASKED")))
        assert verdict == "withhold" and out == text, text


def test_a_fact_a_question_or_length_keeps_it_from_being_a_note():
    for text in ("Robin's flight is on hold until Tuesday at 4.",
                 "Waiting on Robin's reply: should I send it?",
                 "Robin's draft is saved. " + "It has a lot in it. " * 3 + "Stopping here."):
        assert not closingline.working_note(text, closingline.found(text)), text


def test_a_quoted_message_to_someone_else_is_not_read():
    text = "Draft for Dana:\n<blockquote>Robin asked me to confirm Tuesday.</blockquote>"
    assert closingline.found(text) == []


def test_inability_wording_is_left_to_the_send_path_not_held_here():
    assert closingline.found("I don't have a record of that call.") == []


# -- delivery ------------------------------------------------------------------------------------

def test_a_run_that_only_decided_to_wait_delivers_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    m.executor.quota_state = lambda: {"state": "ok"}
    s = owner_session(m)
    asked = asyncio.run(s.deliver_run_text(DEFECT, "Task #5 done: wait\nResult:\n" + DEFECT))
    assert asked is True, "handled: the caller must not send it by another route"
    assert sent == []
    system = [r for r in m.store.history(s.record_id, limit=10) if r.get("kind") == "system"]
    assert any(DEFECT in r["text"] for r in system), "the suppression is written down with the whole text"


def test_a_real_answer_naming_him_is_spoken_to_him(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    m.executor.quota_state = lambda: {"state": "ok"}
    s = owner_session(m)
    original = "Robin's calendar is free Tuesday at 3 and Wednesday at 4. Robin has one call on Thursday."
    fixed = "Your calendar is free Tuesday at 3 and Wednesday at 4. You have one call on Thursday."
    model = _fake_model(fixed)
    monkeypatch.setattr(askwords, "_model", model)
    assert asyncio.run(s.deliver_run_text(original, "Task #6 done: calendar\nResult:\n" + original)) is True
    texts = [x[1] for x in sent]
    assert texts and all("Robin" not in t for t in texts)
    assert "free Tuesday at 3" in texts[0]


def test_a_rewrite_that_loses_the_facts_falls_to_the_ask_rewrite_as_before(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    m.executor.quota_state = lambda: {"state": "ok"}
    s = owner_session(m)
    original = "Robin's calendar is free Tuesday at 3 and Wednesday at 4. Robin has one call on Thursday."
    model = _fake_model("You are busy.")
    monkeypatch.setattr(askwords, "_model", model)
    assert asyncio.run(s.deliver_run_text(original, "Task #7 done: calendar\nResult:\n" + original)) is True
    assert [x[1] for x in sent] == ["You are busy."], "the faithful check refused it; the established ask rewrite was used"
    assert len(model.calls) >= 3


def test_when_no_rewrite_comes_back_the_answer_is_delivered_as_written_never_dropped(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    m.executor.quota_state = lambda: {"state": "ok"}
    s = owner_session(m)
    original = "Robin's calendar is free Tuesday at 3 and Wednesday at 4. Robin has one call on Thursday."

    async def broken(system, prompt):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(askwords, "_model", broken)
    assert asyncio.run(s.deliver_run_text(original, "Task #7 done: calendar\nResult:\n" + original)) is True
    assert [x[1] for x in sent] == [original]


def test_an_ordinary_answer_is_delivered_as_before_with_no_model_call(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    m.executor.quota_state = lambda: {"state": "ok"}
    s = owner_session(m)
    model = _fake_model("SHOULD NOT BE ASKED")
    monkeypatch.setattr(askwords, "_model", model)
    text = "The 3:15 train gets in at 4:40."
    assert asyncio.run(s.deliver_run_text(text, "Task #8 done: train\nResult:\n" + text)) is True
    assert [x[1] for x in sent] == [text]
    assert model.calls == []


def test_what_others_are_told_is_not_changed(tmp_path, monkeypatch):
    """A third-person mention of him is right in a message to someone else: only his own chat is held."""
    m, sent = make_manager(tmp_path)
    s = m.get("c1")
    s.mode, s.reply_meta = "email", {"sender": "cand@hvc.example.edu", "to": "cand@hvc.example.edu", "subject": "Re: x"}
    assert closingline.owner_chat(s) is False
    assert asyncio.run(s.notify_failure("Robin asked me to wait on this.", "Task #9 failed: x", owner_words=True))
    assert [x[1] for x in sent if x[2] == "email"] == ["Robin asked me to wait on this."]


# -- a failure the run explained in its own words ---------------------------------------------------

def test_a_failure_that_is_only_a_working_note_is_not_sent(tmp_path):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    assert asyncio.run(s.notify_failure(DEFECT, "Task #10 failed: wait", owner_words=True)) is True
    assert sent == []


def test_a_failure_explained_to_him_as_you_is_still_delivered(tmp_path):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    text = 'No chat named "Harbor" on Telegram. Closest is "Harbor Crew Chat"; which one do you mean?'
    assert asyncio.run(s.notify_failure(text, "Task #11 failed: harbor", owner_words=True)) is True
    assert [x[1] for x in sent] == [text]


def test_a_fixed_failure_line_is_never_vetted(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    model = _fake_model("SHOULD NOT BE ASKED")
    monkeypatch.setattr(askwords, "_model", model)
    line = wording.still_working_message()
    asyncio.run(s.notify_failure(line, "Task #12 failed: x"))
    assert model.calls == []


# -- the Stop hook -------------------------------------------------------------------------------

def _hook(texts, closing, state=None, skip=None, last=""):
    state = {} if state is None else state
    hook = closingline.stop_hook(3, texts, closing, state, skip=skip, read_last=lambda path: last)
    return hook, state


def test_the_ending_is_sent_back_once_and_the_held_text_is_taken_out():
    texts, closing = ["Checking.", DEFECT], [DEFECT]
    hook, state = _hook(texts, closing, last=DEFECT)
    out = asyncio.run(hook({"transcript_path": "x"}))
    assert out["decision"] == "block" and "third person" in out["reason"]
    assert texts == ["Checking."] and closing == [] and state["held"] == [DEFECT]
    assert asyncio.run(hook({"stop_hook_active": True})) == {}, "sent back once only"


def test_a_clean_ending_is_left_alone():
    texts, closing = ["The 3:15 train gets in at 4:40."], ["The 3:15 train gets in at 4:40."]
    hook, state = _hook(texts, closing, last=texts[0])
    assert asyncio.run(hook({})) == {}
    assert texts and closing and state == {}


def test_an_ending_that_is_not_delivered_to_him_is_left_alone():
    hook, _ = _hook([DEFECT], [DEFECT], skip=lambda: True, last=DEFECT)
    assert asyncio.run(hook({})) == {}


def test_the_closing_text_is_read_from_what_the_run_said_when_the_transcript_is_not_there():
    texts, closing = [DEFECT], [DEFECT]
    hook, _ = _hook(texts, closing, last="")
    assert asyncio.run(hook({}))["decision"] == "block"


# -- a run that was sent back and ended with nothing --------------------------------------------------

def test_a_held_ending_with_nothing_after_it_is_not_delivered(tmp_path):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    req = SimpleNamespace(id=21)
    status = {"closing_held": [DEFECT], "final_status": "(no status text)", "ok": True}
    assert m._closing_held_back(req, status, s) is True
    status = {"closing_held": [DEFECT], "final_status": "Your calendar is free Tuesday.", "ok": True}
    assert m._closing_held_back(req, status, s) is False, "what the run said after being sent back is delivered"
    assert m._closing_held_back(req, {"final_status": "(no status text)"}, s) is False, "an ordinary empty run is as before"


# -- more ---------------------------------------------------------------------------------------

def test_a_failure_explanation_that_names_him_is_spoken_to_him(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    text = "No chat named Harbor on Telegram. Robin's closest match is Harbor Crew Chat, with 3 members."
    monkeypatch.setattr(askwords, "_model", _fake_model(
        "No chat named Harbor on Telegram. Your closest match is Harbor Crew Chat, with 3 members."))
    assert asyncio.run(s.notify_failure(text, "Task #13 failed: harbor", owner_words=True)) is True
    assert [x[1] for x in sent] == ["No chat named Harbor on Telegram. Your closest match is Harbor Crew Chat, with 3 members."]


def test_the_hook_applies_only_to_his_own_private_chat(tmp_path):
    m, _ = make_manager(tmp_path)
    own = SimpleNamespace(schedule_id=None, mode="telegram", chat_id="owner")
    assert closingline.hook_applies(m, own, True) is True
    assert closingline.hook_applies(m, own, False) is False, "someone else's request"
    assert closingline.hook_applies(m, SimpleNamespace(schedule_id=7, mode="telegram", chat_id="owner"), True) is False
    assert closingline.hook_applies(m, SimpleNamespace(schedule_id=None, mode="voice", chat_id="owner"), True) is False
    assert closingline.hook_applies(m, SimpleNamespace(schedule_id=None, mode="email", chat_id="owner"), True) is False
    assert closingline.hook_applies(m, own, True, feed_run=True) is False


def test_the_faithful_check_refuses_a_summary_or_a_lost_figure():
    original = "Robin's calendar is free Tuesday at 3 and Wednesday at 4. Robin has one call on Thursday."
    assert closingline.faithful(original, "Your calendar is free Tuesday at 3 and Wednesday at 4. You have one call on Thursday.")
    assert not closingline.faithful(original, "You are busy.")
    assert not closingline.faithful(original, "Your calendar is free Tuesday at 3 and Wednesday. You have one call on Thursday.")
    assert not closingline.faithful(original, original), "still names him"


# -- the executor wires it in ------------------------------------------------------------------------

def _owner_request(mode="telegram"):
    from inkbox_claude.gate.store import Request, sha256
    prompt = "wait"
    return Request(id=5151, chat_id="owner", sender="Robin", sender_name="Robin", mode=mode, subject="",
                   original_message=prompt, summary=prompt, scopes=[], prompt=prompt, prompt_sha256=sha256(prompt),
                   state="approved", revision=0, status={}, raw_output=None, created_at=0, updated_at=0)


class _Ends:
    """A run that ends with a given closing text; if the Stop hook sends it back, it says `after` (or nothing)."""

    def __init__(self, text, after=None):
        self.text, self.after, self.blocked = text, after, None

    async def __call__(self, prompt, options):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
        self.options = options
        yield AssistantMessage(content=[TextBlock(text=self.text)], model="example-model")
        stop = [h for m in (options.hooks or {}).get("Stop", []) for h in m.hooks]
        for hook in stop:
            out = await hook({"transcript_path": "", "stop_hook_active": False}, None, None)
            if out.get("decision") == "block":
                self.blocked = out["reason"]
                if self.after:
                    yield AssistantMessage(content=[TextBlock(text=self.after)], model="example-model")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="example-session")


def _run(monkeypatch, tmp_path, script, req, from_owner=True):
    from inkbox_claude.gate import executor as executor_module
    from inkbox_claude.gate.executor import Executor
    monkeypatch.setattr(executor_module, "query", script)
    return asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(req, from_owner=from_owner))


def test_a_run_sent_back_that_ends_with_nothing_has_nothing_to_deliver(monkeypatch, tmp_path):
    script = _Ends(DEFECT + "\nSTATUS: OK")
    status = _run(monkeypatch, tmp_path, script, _owner_request())
    assert script.blocked and "third person" in script.blocked
    assert status["closing_held"] == [DEFECT + "\nSTATUS: OK"]
    assert DEFECT not in status["raw"] and DEFECT not in status["summary"]
    assert status["final_status"] in ("", "(no status text)")


def test_a_run_sent_back_that_rewrites_delivers_only_the_rewrite(monkeypatch, tmp_path):
    script = _Ends("Robin's train leaves at 3:15.\nSTATUS: OK", after="Your train leaves at 3:15.\nSTATUS: OK")
    status = _run(monkeypatch, tmp_path, script, _owner_request())
    assert status["final_status"] == "Your train leaves at 3:15."
    assert "Robin" not in status["raw"] and "Robin" not in status["summary"]


def test_an_ordinary_ending_is_never_sent_back(monkeypatch, tmp_path):
    script = _Ends("The 3:15 train gets in at 4:40.\nSTATUS: OK")
    status = _run(monkeypatch, tmp_path, script, _owner_request())
    assert script.blocked is None and "closing_held" not in status
    assert status["final_status"] == "The 3:15 train gets in at 4:40."


def test_someone_elses_request_and_a_call_have_no_such_hook(monkeypatch, tmp_path):
    for req, owner in ((_owner_request(), False), (_owner_request("voice"), True), (_owner_request("email"), True)):
        script = _Ends("Robin asked me to wait.\nSTATUS: OK")
        status = _run(monkeypatch, tmp_path, script, req, from_owner=owner)
        assert script.blocked is None and "closing_held" not in status
        assert "Robin asked me to wait." in status["final_status"]


# -- a run sent back for an answer that then says nothing: the answer is never lost -------------------

ANSWER = "Robin's flight to Boston leaves at 3:15 and lands at 7:40. Robin has a bag to check."
ANSWER_YOU = "Your flight to Boston leaves at 3:15 and lands at 7:40. You have a bag to check."


def _silent_status(monkeypatch, tmp_path, held_text):
    """The status of a real Executor.run whose ending was sent back and which then said nothing."""
    script = _Ends(held_text)
    return _run(monkeypatch, tmp_path, script, _owner_request()), script


def test_a_held_answer_is_put_back_when_the_run_says_nothing(monkeypatch, tmp_path):
    status, script = _silent_status(monkeypatch, tmp_path, ANSWER + "\nSTATUS: OK")
    assert script.blocked and "answer" in script.blocked and "no text" in script.blocked
    assert "Never write" in script.blocked
    assert status["final_status"] == ANSWER and ANSWER in status["summary"] and status["ok"] is True
    assert status["closing_held"], "what was held is still recorded"


def test_a_held_working_note_is_still_nothing(monkeypatch, tmp_path):
    status, _ = _silent_status(monkeypatch, tmp_path, DEFECT + "\nSTATUS: OK")
    assert status["final_status"] in ("", "(no status text)") and DEFECT not in status["summary"]


def test_of_several_held_endings_the_last_answer_is_the_answer():
    note = DEFECT + "\nSTATUS: OK"
    first, second = "Robin's train is at 3:15.\nSTATUS: OK", "Robin's train is at 3:15 and he has a seat.\nSTATUS: OK"
    assert closingline.held_answer([first, second, note]) == second, "a later working note does not hide the answer"
    assert closingline.held_answer([note]) == ""
    assert closingline.held_answer([]) == ""


def test_the_sent_back_reason_never_reads_as_say_nothing_for_an_answer():
    reason = closingline.sent_back_reason(["third person"])
    assert "answer, a result or a question" in reason and "speaking to him as \"you\"" in reason
    assert "nothing but a note" in reason


def _drive_live(m, sent, status):
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    m.executor.result = status
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Flight",
                                 request=RouterRequest(prompt="my flight", scopes=["lakeside_drive_read"], summary="Flight"))

    async def go():
        await m.get("robin").handle_inbound("when is my flight", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    return [t for _, t, *_ in sent if t != "On it."]


def test_live_path_a_held_answer_reaches_him_spoken_to_as_you(monkeypatch, tmp_path):
    status, _ = _silent_status(monkeypatch, tmp_path, ANSWER + "\nSTATUS: OK")
    m, sent = make_manager(tmp_path / "m")
    m.executor.quota_state = lambda: {"state": "ok"}
    monkeypatch.setattr(askwords, "_model", _fake_model(ANSWER_YOU))
    out = _drive_live(m, sent, status)
    assert out and ANSWER_YOU in out[-1] and "Robin" not in out[-1] and "3:15" in out[-1]


def test_live_path_a_held_answer_is_delivered_as_written_when_no_rewrite_comes_back(monkeypatch, tmp_path):
    status, _ = _silent_status(monkeypatch, tmp_path, ANSWER + "\nSTATUS: OK")
    m, sent = make_manager(tmp_path / "m")
    m.executor.quota_state = lambda: {"state": "ok"}

    async def broken(system, prompt):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(askwords, "_model", broken)
    out = _drive_live(m, sent, status)
    assert out and "3:15 and lands at 7:40" in out[-1], "a real answer is never dropped"


def test_live_path_a_held_working_note_delivers_nothing_and_is_written_down(monkeypatch, tmp_path, caplog):
    import logging
    status, _ = _silent_status(monkeypatch, tmp_path, DEFECT + "\nSTATUS: OK")
    m, sent = make_manager(tmp_path / "m")
    m.executor.quota_state = lambda: {"state": "ok"}
    with caplog.at_level(logging.WARNING):
        out = _drive_live(m, sent, status)
    # The working note is never delivered; the direct message still ends with words (gate/dmfloor.py): one plain
    # line that it is done.
    from inkbox_claude.gate import wording
    assert DEFECT not in " ".join(out) and set(out) <= {wording.dm_floor_line("done")}
    assert any("[closingline]" in r.getMessage() and DEFECT in r.getMessage() for r in caplog.records)
    rows = [r for r in m.store.history(m.get("robin").record_id, limit=20) if r.get("kind") == "system"]
    assert any(DEFECT in r["text"] and "Not delivered" in r["text"] for r in rows)


def _late(m, status):
    t = m.store.create_task("flight")
    req = m.store.create_request(chat_id="owner", sender=ROBIN_PHONE, sender_name="Robin", mode="imessage", subject="",
                                 original_message="when is my flight", summary="flight", scopes=[], prompt="p",
                                 state="running", task_id=t["id"])
    s = owner_session(m)
    asyncio.run(m.deliver_late_result(req, status))
    return req, s


def test_late_path_a_held_answer_reaches_him_and_a_working_note_does_not(monkeypatch, tmp_path):
    answer_status, _ = _silent_status(monkeypatch, tmp_path, ANSWER + "\nSTATUS: OK")
    m, sent = make_manager(tmp_path / "a")
    m.executor.quota_state = lambda: {"state": "ok"}
    monkeypatch.setattr(askwords, "_model", _fake_model(ANSWER_YOU))
    _late(m, answer_status)
    texts = [x[1] for x in sent if x[2] == "imessage"]
    assert texts and ANSWER_YOU in texts[-1] and "Robin" not in texts[-1]

    note_status, _ = _silent_status(monkeypatch, tmp_path, DEFECT + "\nSTATUS: OK")
    m2, sent2 = make_manager(tmp_path / "b")
    m2.executor.quota_state = lambda: {"state": "ok"}
    _late(m2, note_status)
    assert [x for x in sent2 if x[2] == "imessage"] == []


def test_failure_path_a_held_explanation_that_names_him_reaches_him(monkeypatch, tmp_path):
    held = "No chat named Harbor on Telegram. Robin's closest match is Harbor Crew Chat, with 3 members.\nSTATUS: FAILED"
    status, _ = _silent_status(monkeypatch, tmp_path, held)
    assert status["ok"] is False and "Harbor Crew Chat" in status["final_status"]
    m, sent = make_manager(tmp_path / "m")
    monkeypatch.setattr(askwords, "_model", _fake_model(
        "No chat named Harbor on Telegram. Your closest match is Harbor Crew Chat, with 3 members."))
    _late(m, status)
    texts = [x[1] for x in sent if x[2] == "imessage"]
    assert texts and "Your closest match is Harbor Crew Chat, with 3 members." in texts[-1] and "Robin" not in texts[-1]
