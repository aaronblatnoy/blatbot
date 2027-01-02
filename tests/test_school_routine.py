"""The school routine (gate/schoolwork.py): a quiz on the coursework feed is checked, answered and
saved (never submitted), put on one card, submitted only after Approve, and the result comes back as
a screenshot with one line. A fake quiz page and a fake model stand in for the LMS and the answering
model; no real browser or LMS server is started. Courses, quizzes and people are made up."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, callclass, feeds, permhook, prepare, profilehold, quizpage, schoolwork, settings
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.manager import GateSessionManager
from inkbox_claude.gate.store import Store

OWNER_TG = "700000001"
COURSE = "Intro to Widgets"
QUIZ = "Practice Set 3"

QUESTIONS = [
    {"n": 1, "kind": "choice", "text": "Which widget part turns first when the crank moves?", "image": False,
     "options": ["The spring", "The gear", "The lever", "All of the above"], "checked": []},
    {"n": 2, "kind": "choice", "text": "A widget earns 40 or 80 with equal odds, forever, at a 10% rate. "
     "What is it worth?", "image": False,
     "options": ["V = (.5*40+.5*80)/.1 = $600", "V = (.5*40)/.1 = $200", "V = 80/.1 = $800", "None"],
     "checked": []},
]


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def quiz_item(now: float, hours: float = 30, **extra) -> dict:
    at = iso(now + hours * 3600)
    return {"key": f"due:q{hours}", "title": QUIZ, "when": at, "detail": COURSE, "course_id": 9101,
            "source": "quiz", "item_id": 5501, "course_name": COURSE, "due_date": at, **extra}


SUMMARY_OPEN = {"time_limit": None, "attempts_allowed": None, "completed": 0, "in_progress": False, "due": "",
                "password": False, "proctored": False, "can_start": True, "can_continue": False, "title": QUIZ}


class FakePage:
    """The quiz page: what quizpage.py would answer, with every operation recorded."""

    def __init__(self, summary=None, questions=None):
        self.summary = dict(summary or SUMMARY_OPEN)
        self.questions = [dict(q, checked=list(q["checked"])) for q in (questions or QUESTIONS)]
        self.ops = []
        self.submit_result = None
        self.history = [{"id": "90001", "files": "Memo.pdf (10 KB)", "date": "Dec 10, 2026 9:00 PM"}]

    async def __call__(self, req):
        self.ops.append(req)
        op = req["op"]
        if op == "status":
            return {"ok": True, "summary": dict(self.summary), "shot": "/nonexistent/summary.png"}
        if op == "open":
            if self.summary.get("completed") and not self.summary.get("in_progress"):
                return {"ok": True, "summary": dict(self.summary), "done": True}
            self.summary["in_progress"] = True
            return {"ok": True, "summary": dict(self.summary), "questions": self.questions, "saved": 0,
                    "total": len(self.questions), "more_pages": False}
        if op == "fill":
            for a in req["answers"]:
                self.questions[a["n"] - 1]["checked"] = [a["choice"]]
            return {"ok": True, "summary": dict(self.summary), "questions": self.questions,
                    "saved": len(self.questions), "total": len(self.questions), "more_pages": False}
        if op == "history":
            return {"ok": True, "submissions": list(self.history), "shot": self.shot}
        if op == "submit":
            if self.submit_result is not None:
                return self.submit_result
            got = [[q["options"][i] for i in q["checked"]] for q in self.questions]
            if got != [[a["text"]] for a in req["answers"]]:
                return {"ok": True, "submitted": False, "error": "the saved answers are not the ones on the card"}
            self.summary.update(in_progress=False, completed=1)
            return {"ok": True, "submitted": True, "pressed": True, "score": "2 / 2 - 100 %",
                    "after": dict(self.summary), "shot": self.shot}
        raise AssertionError(op)


def model_answers(choices, *, calc2="(.5*40+.5*80)/.1"):
    async def ask(system, prompt):
        if "disagree" in system:
            return '{"choice": 2, "short": "first part to turn", "why": "The gear meshes with the crank.", "calc": ""}'
        picks = choices.pop(0) if choices and isinstance(choices[0], list) else choices
        return "Working it out.\n" + json.dumps({"answers": [
            {"n": 1, "choice": picks[0], "short": "Which part turns first", "why": "The gear meshes with the crank.",
             "calc": ""},
            {"n": 2, "choice": picks[1], "short": "Value of the widget", "why": "Average earnings over the rate.",
             "calc": calc2}]})
    return ask


@pytest.fixture
def school(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "school.db"))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv("GATE_PREPARE", "1")
    monkeypatch.setenv("SCHOOL_ROUTINE", "1")
    monkeypatch.setenv("PREPARE_EXPIRE_HOURS", "24")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    m = object.__new__(GateSessionManager)
    m.store = store
    m.approver_conv = "conv-owner"
    m.approver_telegram_id = OWNER_TG
    m.send = AsyncMock(return_value="sent")
    m.task_note = Mock()
    m._cancel_auto_followups = Mock()
    m._arm_reminder = Mock()
    m._run_sessions = {}
    m.get = lambda *a: SimpleNamespace(typing_stop=lambda: None, notify_after_request=AsyncMock(return_value=True))
    m.schedules = SimpleNamespace(expire_stale_proposals=AsyncMock(), is_proposal_request=lambda *a: False,
                                  finished=AsyncMock(return_value=False))
    m._phrase_confirmation = AsyncMock(return_value="")
    m._outbox_enabled = lambda: False
    m.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    store.set_thread(f"tg:{OWNER_TG}", "idle", mode="telegram", meta={"telegram_chat_id": OWNER_TG})
    edits = []

    async def edit_message(chat_id, message_id, text):
        edits.append(text)
    monkeypatch.setattr(telegram, "edit_message", edit_message)

    async def settle(manager, rid, line):     # the Telegram card shows the outcome in place
        edits.append(line)
        return True
    monkeypatch.setattr(askcard, "settle", settle)
    page = FakePage()
    page.shot = str(tmp_path / "result.png")
    (tmp_path / "result.png").write_bytes(b"\x89PNG fake")
    monkeypatch.setattr(schoolwork, "RUNNER", page)
    monkeypatch.setattr(schoolwork, "ASK", model_answers([2, 1]))
    yield SimpleNamespace(m=m, page=page, edits=edits, store=store)
    settings.invalidate()


def sends(m):
    return [(c.args[0], c.args[1], c.args[2], c.args[3]) for c in m.send.call_args_list]


async def settle():
    for _ in range(50):
        if not schoolwork._TASKS:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("school tasks did not finish")


async def poll(m, items, now):
    await schoolwork.on_poll(m, "coursework", items, now)
    await settle()
    await feeds.tell_due_soon(m, "coursework", items, now)


def ops(page):
    return [o["op"] for o in page.ops]


# --- 1. notice and check ---------------------------------------------------------------------

def test_a_quiz_already_completed_is_dropped_silently(school):
    school.page.summary.update(completed=1)
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 20)], now))
    assert ops(school.page) == ["status"]
    assert sends(school.m) == []
    assert schoolwork.row(school.store, schoolwork.ident(quiz_item(now)))["state"] == schoolwork.DONE


def test_a_quiz_far_off_is_watched_and_nothing_is_opened(school):
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 24 * 6)], now))
    assert school.page.ops == [] and sends(school.m) == []
    assert schoolwork.row(school.store, schoolwork.ident(quiz_item(now)))["state"] == schoolwork.WATCH


@pytest.mark.parametrize("change,reason", [
    ({"proctored": True}, "proctored"), ({"password": True}, "password"),
    ({"time_limit": "30 minutes", "in_progress": True}, "already open")])
def test_a_quiz_that_is_proctored_locked_or_used_up_is_never_started(school, change, reason):
    school.page.summary.update(change)
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 20)], now))
    assert ops(school.page) == ["status"]          # read the summary page, never opened
    told = [s for s in sends(school.m) if telegram.visible(s[1]).startswith("Due soon")]
    assert len(told) == 1 and "Not started by me:" in told[0][1] and reason in told[0][1]


def test_an_exam_is_never_touched_only_told(school):
    now = time.time()
    item = quiz_item(now, 20, title="Midterm Exam 1")
    asyncio.run(poll(school.m, [item], now))
    asyncio.run(poll(school.m, [item], now + 600))       # nor on a later poll
    assert school.page.ops == []
    told = [s for s in sends(school.m) if telegram.visible(s[1]).startswith("Due soon")]
    assert len(told) == 1 and "Not started by me" in told[0][1]


def test_the_feeds_triage_leaves_quizzes_to_the_routine(school):
    row = {"key": "k", "verdict": "tell", "kind": "other", "task": ""}
    prepare.safeguard("coursework", quiz_item(time.time()), row, {"assignment": True, "file_worker": True,
                                                                  "discussion": True, "agent": False,
                                                                  "repo_agent": False})
    assert row["verdict"] == "skip"


# --- 2 and 3. prepare and the card -----------------------------------------------------------

def carded(school, now=None):
    now = time.time() if now is None else now
    item = quiz_item(now, 30)
    asyncio.run(poll(school.m, [item], now))
    return item


def test_an_untimed_unlimited_quiz_is_answered_saved_and_put_on_one_card(school):
    carded(school)
    assert ops(school.page) == ["status", "open", "fill"]      # never submit before the tap
    fill = school.page.ops[2]
    assert [(a["n"], a["choice"]) for a in fill["answers"]] == [(1, 1), (2, 0)]
    cards = [s for s in sends(school.m) if s[3].get("telegram_buttons")]
    assert len(cards) == 1 and len(sends(school.m)) == 1        # the card replaces the due-soon notice
    target, text, mode, meta = cards[0]
    from inkbox_claude import telegram
    lines = telegram.visible(text).splitlines()
    assert mode == "telegram" and lines[0] == f"Approval needed: Submit {QUIZ} for {COURSE}"
    from inkbox_claude.gate import askcard
    assert "…" not in telegram.visible(text)
    assert "1. Which part turns first" in telegram.visible(text)
    assert "card_more" not in meta
    full = telegram.visible(text)
    assert "1. Which part turns first\n→ The gear\nThe gear meshes with the crank." in full
    assert "→ V = (.5*40+.5*80)/.1 = $600" in full
    labels = [b["text"] for row in meta["telegram_buttons"] for b in row]
    # Every answer is on the card at rest: opened, it shows nothing more, so it has no More
    # (the owner's decision, 2026-12-14: More only when expanding adds something).
    assert full.split("\n", 1)[0] == lines[0]
    assert labels == ["Submit", "Edit", "Skip"]
    req = school.store.get_request(meta["ask_request_id"])
    assert req.state == "pending" and req.status["confirm"]["tool"] == schoolwork.SUBMIT_TOOL


def test_the_next_poll_and_a_restart_do_nothing_more(school):
    now = time.time()
    item = carded(school, now)
    before = (len(school.page.ops), len(sends(school.m)))
    asyncio.run(poll(school.m, [item], now + 300))
    asyncio.run(poll(school.m, [item], now + 3 * 3600))
    assert (len(school.page.ops), len(sends(school.m))) == before


def test_a_preparation_that_died_with_the_process_is_picked_up_again(school):
    now = time.time()
    item = quiz_item(now, 30)
    key = schoolwork.ident(item)
    schoolwork._seen(school.store, key, schoolwork.due_at(item), now, item)
    schoolwork.claim(school.store, key, (schoolwork.WATCH,), schoolwork.PREPARING, now - 3600)
    asyncio.run(poll(school.m, [item], now))
    assert ops(school.page) == ["status", "open", "fill"]
    assert schoolwork.row(school.store, key)["state"] == schoolwork.CARDED


def test_the_two_passes_disagree_and_a_third_settles_it(school, monkeypatch):
    monkeypatch.setattr(schoolwork, "ASK", model_answers([[1, 1], [2, 1]]))
    carded(school)
    assert school.page.ops[2]["answers"][0]["choice"] == 1      # the referee's option 2


def test_arithmetic_that_does_not_give_the_chosen_number_is_redone(school, monkeypatch):
    calls = []

    async def ask(system, prompt):
        calls.append(prompt)
        if "comes to" in prompt:
            return json.dumps({"answers": [{"n": 2, "choice": 1, "short": "Value", "why": "Average over rate.",
                                            "calc": "(.5*40+.5*80)/.1"}]})
        return json.dumps({"answers": [
            {"n": 1, "choice": 2, "short": "Part", "why": "Gear.", "calc": ""},
            {"n": 2, "choice": 3, "short": "Value", "why": "Wrong.", "calc": "(.5*40+.5*80)/.1"}]})
    monkeypatch.setattr(schoolwork, "ASK", ask)
    carded(school)
    assert any("comes to 600" in c for c in calls)
    assert school.page.ops[2]["answers"][1]["text"] == "V = (.5*40+.5*80)/.1 = $600"


def test_questions_the_routine_does_not_answer_are_left_to_the_notice(school):
    school.page.questions[1]["kind"] = "text"
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 20)], now))
    assert ops(school.page) == ["status", "open"]
    told = [s for s in sends(school.m) if telegram.visible(s[1]).startswith("Due soon")]
    assert len(told) == 1 and "single choice" in told[0][1]


# --- 4 and 5. approve submits, the screenshot comes back -------------------------------------

def the_card(school):
    target, text, mode, meta = [s for s in sends(school.m) if s[3].get("telegram_buttons")][0]
    return meta["ask_request_id"]


def decide(school, rid, choice):
    async def go():
        out = await school.m.decide_request(rid, choice, actor="Robin", source="telegram card")
        for _ in range(100):
            req = school.store.get_request(rid)
            if req.state not in ("approved", "running"):
                break
            await asyncio.sleep(0.01)
        return out
    return asyncio.run(go())


def test_approve_submits_exactly_the_card_and_sends_the_screenshot_with_one_line(school):
    carded(school)
    rid = the_card(school)
    school.m.send.reset_mock()
    assert decide(school, rid, "yes")["ok"]
    submit = [o for o in school.page.ops if o["op"] == "submit"]
    assert len(submit) == 1
    assert [a["text"] for a in submit[0]["answers"]] == ["The gear", "V = (.5*40+.5*80)/.1 = $600"]
    out = sends(school.m)
    assert len(out) == 1
    target, text, mode, meta = out[0]
    assert mode == "telegram" and meta.get("photo_caption") and meta["generated_images"] == [school.page.shot]
    assert text.startswith(f"{QUIZ}. Submitted ") and "Score 2 / 2 - 100 %." in text and "\n" not in text
    assert school.store.get_request(rid).state == "done"
    assert school.edits[-1] == "Submitted."
    assert schoolwork.row(school.store, schoolwork.ident(quiz_item(time.time())))["state"] == schoolwork.SUBMITTED


def test_reject_leaves_the_attempt_and_says_nothing_more(school):
    carded(school)
    rid = the_card(school)
    school.m.send.reset_mock()
    assert decide(school, rid, "no")["ok"]
    assert "submit" not in ops(school.page)
    assert sends(school.m) == []
    assert school.edits[-1].startswith("Skipped.")
    assert school.store.get_request(rid).state == "rejected"


def test_a_deadline_that_passed_submits_nothing_and_says_so(school):
    now = time.time()
    carded(school, now)
    rid = the_card(school)
    req = school.store.get_request(rid)
    status = dict(req.status)
    status["confirm"] = {**status["confirm"], "args": {**status["confirm"]["args"], "due_at": now - 60}}
    school.store.set_state(rid, "pending", status=status)
    school.m.send.reset_mock()
    assert decide(school, rid, "yes")["ok"]
    assert "submit" not in ops(school.page)
    out = sends(school.m)
    assert len(out) == 1 and "was not submitted" in out[0][1] and "deadline" in out[0][1]
    assert school.store.get_request(rid).state == "failed"


def test_a_changed_attempt_is_not_submitted_and_he_hears_exactly_why(school):
    carded(school)
    rid = the_card(school)
    school.page.questions[0]["checked"] = [0]           # someone changed an answer in the attempt
    school.m.send.reset_mock()
    decide(school, rid, "yes")
    out = sends(school.m)
    assert len(out) == 1
    text = out[0][1]
    assert "was not submitted" in text and "not the ones on the card" in text and "still open" in text
    assert school.store.get_request(rid).state == "failed"


def test_a_school_card_lives_until_its_deadline_not_24_hours(school):
    now = time.time()
    carded(school, now)
    rid = the_card(school)
    req = school.store.get_request(rid)
    assert schoolwork.lapsed(req, now + 25 * 3600) is False
    assert schoolwork.lapsed(req, now + 31 * 3600) is True
    school.store._db.execute("UPDATE requests SET updated_at=? WHERE id=?", (now - 30 * 3600, rid))
    school.store._db.commit()
    assert rid not in [r.id for r in school.store.expire_older_than(3600)]


def test_an_interrupted_submit_reads_the_quiz_and_says_where_it_stands(school):
    carded(school)
    rid = the_card(school)
    school.store.set_state(rid, "running")
    school.m.send.reset_mock()
    asyncio.run(schoolwork.interrupted(school.m, school.store.get_request(rid)))
    text = sends(school.m)[0][1]
    assert "interrupted before it went through" in text and "nothing was submitted" in text


def test_the_real_quiz_page_driver_never_runs_under_tests(monkeypatch):
    out = asyncio.run(schoolwork._run_driver({"command": "/bin/false"}, {"op": "status"}))
    assert out["ok"] is False and "tests" in out["error"]


def test_the_routine_is_off_without_an_lms_connection(school, monkeypatch):
    monkeypatch.setattr(schoolwork, "RUNNER", None)
    monkeypatch.setattr(schoolwork, "connection", lambda: None)
    now = time.time()
    assert asyncio.run(schoolwork.on_poll(school.m, "coursework", [quiz_item(now, 20)], now)) == 0
    assert schoolwork.handles(quiz_item(now)) is False


# --- the LMS browser: reads, steps, and the submit no run may press ----------------------------

def tool(name):
    return f"mcp__brightspace__{name}"


@pytest.mark.parametrize("name,args,cls", [
    ("bs_browser_navigate", {"url": "https://lms.example.edu/d2l/home"}, callclass.READ),
    ("bs_browser_snapshot", {}, callclass.READ),
    ("bs_browser_screenshot", {"full_page": True}, callclass.READ),
    ("bs_browser_click", {"role": "radio", "name": "Option B"}, callclass.STEP),
    ("bs_browser_select", {"ref": "e4", "values": ["Week 3"]}, callclass.STEP),
    ("bs_browser_click", {"role": "button", "name": "Submit Quiz"}, callclass.HELD),
    ("bs_browser_click", {"role": "button", "name": "Confirm"}, callclass.HELD),
    ("bs_browser_press", {"key": "Enter"}, callclass.HELD),
    ("bs_browser_type", {"ref": "e2", "text": "x", "submit": True}, callclass.HELD),
    ("bs_browser_evaluate", {"expression": "1"}, callclass.HELD),
])
def test_lms_browser_calls_are_classed_by_code(name, args, cls):
    assert callclass.classify(tool(name), args).cls == cls


def test_a_run_pressing_submit_is_refused_not_held(school):
    req = SimpleNamespace(id=1, status={}, schedule_id=None)
    decision, reason, kind = permhook.decide(
        req, tool("bs_browser_click"), {"role": "button", "name": "Submit Quiz"}, {tool("bs_browser_click")},
        from_owner=True, protected=[], manager=school.m, confirm_sends=True, owner_handle=lambda *a: False)
    assert decision == "deny" and kind == "school" and "approved school submit" in reason


def test_a_click_by_reference_is_named_from_a_snapshot_and_refused_when_it_is_submit(monkeypatch):
    snap = json.dumps({"ok": True, "data": {"refs": [{"ref": "e7", "role": "button", "name": "Submit Quiz"},
                                                     {"ref": "e8", "role": "radio", "name": "The gear"}]}})

    async def shared_call(server, spec, name, args, wait=None):
        assert name == "bs_browser_snapshot"
        return SimpleNamespace(content=[SimpleNamespace(text=snap)])
    monkeypatch.setattr(profilehold, "shared_call", shared_call)
    run = lambda args: asyncio.run(profilehold._lms_refusal("brightspace", {}, "bs_browser_click", args, 1))
    assert "Submit" in run({"ref": "e7"})
    assert run({"ref": "e8"}) == ""
    assert "could not be named" in run({"ref": "e99"})


# --- the quiz page's own reading -------------------------------------------------------------

def test_the_summary_page_is_read_into_fields():
    text = ("Summary - Practice Set 3\nQuiz Details\nCurrent User\nA Student (username: x)\nTime Limit\nUnlimited\n"
            "Availability\nDue on Dec 9, 2026 11:59 PM\nAttempts\nAllowed - Unlimited, Completed - 0\n"
            "Instructions\nClick \"Start Quiz\" to begin Attempt 1.\nStart Quiz!")
    s = quizpage.parse_summary(text, ["Start Quiz!"])
    assert s["time_limit"] is None and s["attempts_allowed"] is None and s["completed"] == 0
    assert s["can_start"] and not s["in_progress"] and s["due"].startswith("Dec 9, 2026")
    assert quizpage.startable(s) == "" and schoolwork.startable(s) == ""
    timed = quizpage.parse_summary(text.replace("Time Limit\nUnlimited", "Time Limit\n30 minutes")
                                   .replace("Allowed - Unlimited", "Allowed - 1"), ["Start Quiz!"])
    assert "time limit" in quizpage.startable(timed) and quizpage.startable(timed, allow_limited=True) == ""
    done = quizpage.parse_summary(text.replace("Completed - 0", "Completed - 1"), [])
    assert done["completed"] == 1 and schoolwork.completed(done)


def test_question_html_is_read_into_plain_text():
    raw = [{"name": "q1", "kind": "radio", "text": "&lt;p&gt;What is 2 + 2?&lt;/p&gt;",
            "options": [{"html": "&amp;lt;p&amp;gt;4&amp;lt;/p&amp;gt;", "checked": True}, {"html": "5", "checked": False}]},
           {"name": "q2", "kind": "textarea", "text": "Explain.", "options": []}]
    qs = quizpage.questions_from(raw)
    assert qs[0]["text"] == "What is 2 + 2?" and qs[0]["options"] == ["4", "5"] and qs[0]["checked"] == [0]
    assert schoolwork.supported({"questions": qs, "total": 2}) == "it has questions that are not single choice"


def test_arithmetic_is_recomputed_safely():
    assert schoolwork.arithmetic("(.5*100+.5*(1-.1)*50)/.1") == pytest.approx(725)
    assert schoolwork.arithmetic("__import__('os')") is None
    assert schoolwork.calc_agrees("(.5*100+.5*(1-.1)*50)/.1", "V = ... = $725") is True
    assert schoolwork.calc_agrees("(.5*100+.5*50)/.1", "V = ... = $725") is False
    assert schoolwork.calc_agrees("", "All of the above") is None


# --- slice 2: timed or limited quizzes, and assignments ----------------------------------------

TIMED = {"time_limit": "30 minutes", "attempts_allowed": 2}


def test_a_timed_limited_quiz_goes_on_a_card_and_is_never_started_before_the_tap(school):
    school.page.summary.update(TIMED)
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 30)], now))
    assert ops(school.page) == ["status"]
    out = sends(school.m)
    assert len(out) == 1 and out[0][3].get("telegram_buttons")
    text = out[0][1]
    from inkbox_claude import telegram
    text = telegram.visible(text)
    assert text.startswith(f"Approval needed: Submit {QUIZ} for {COURSE}") and "30 minutes" in text
    assert "Attempt 1 of 2" in text
    assert [b["text"] for row in out[0][3]["telegram_buttons"] for b in row] == ["Submit", "Edit", "Skip"]



def test_a_timer_too_short_to_answer_in_is_left_to_the_notice(school):
    school.page.summary.update({"time_limit": "5 minutes"})
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 20)], now))
    assert ops(school.page) == ["status"]
    told = [x for x in sends(school.m) if telegram.visible(x[1]).startswith("Due soon")]
    assert len(told) == 1 and "too short" in told[0][1]


def test_approving_a_timed_quiz_starts_answers_and_submits_in_one_go(school):
    school.page.summary.update(TIMED)
    carded(school)
    rid = the_card(school)
    school.m.send.reset_mock()
    assert decide(school, rid, "yes")["ok"]
    assert ops(school.page) == ["status", "open", "fill", "submit"]
    assert school.page.ops[1].get("allow_limited") is True
    out = sends(school.m)
    assert len(out) == 1 and out[0][3].get("photo_caption") and "Score 2 / 2" in out[0][1]


def test_a_timed_quiz_with_a_question_it_cannot_answer_stops_before_submitting(school):
    school.page.summary.update(TIMED)
    school.page.questions[1]["kind"] = "text"
    carded(school)
    rid = the_card(school)
    school.m.send.reset_mock()
    decide(school, rid, "yes")
    assert ops(school.page) == ["status", "open"]
    text = sends(school.m)[0][1]
    assert "attempt 1 started, but" in text and "30 minutes timer is running" in text and "finish it yourself" in text
    assert school.store.get_request(rid).state == "failed"


def assignment_item(now, hours=20, **extra):
    at = iso(now + hours * 3600)
    return {"key": f"due:a{hours}", "title": "Memo 2", "when": at, "detail": COURSE, "course_id": 9101,
            "source": "assignment", "item_id": 7701, "assignment_id": 7701, "course_name": COURSE,
            "due_date": at, **extra}


@pytest.mark.parametrize("entities,told", [([{"submissions": [{"submission_id": 1}]}], 0),
                                           ([{"submissions": []}], 1)])
def test_an_assignment_due_soon_is_checked_for_a_submission_first(school, monkeypatch, entities, told):
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        return json.dumps({"ok": True, "data": {"entities": entities}})
    monkeypatch.setattr(feeds, "call", call)
    now = time.time()
    item = assignment_item(now)
    asyncio.run(poll(school.m, [item], now))
    asyncio.run(poll(school.m, [item], now + 600))
    assert calls == [("mcp__brightspace__bs_my_submissions", {"course": "9101", "assignment": "7701"})]
    assert len([x for x in sends(school.m) if telegram.visible(x[1]).startswith("Due soon")]) == told


def test_an_assignment_with_a_prepared_card_gets_no_notice(school, monkeypatch):
    now = time.time()
    item = assignment_item(now)
    tid = school.store.create_task("Prepared actions", [])["id"]
    req, _ = school.store.create_prepared_request(source="coursework", item=item, task="Submit", kind="submit",
                                                 prompt="p", scopes=[], task_id=tid, limit=10)
    prepare.record(school.store, req.id, "pending")
    monkeypatch.setattr(feeds, "call", AsyncMock(side_effect=AssertionError("no check needed")))
    asyncio.run(poll(school.m, [item], now))
    assert sends(school.m) == []


def test_an_assignment_card_is_a_school_card_with_the_file():
    now = time.time()
    item = assignment_item(now, 50)
    req = SimpleNamespace(id=5, status={"feed_source": "coursework", "prepare": {"item": item}})
    d = askcard.describe(req, "mcp__brightspace__bs_submit_assignment",
                         {"course": "9101", "assignment": "7701", "file_paths": ["/w/out/Memo 2.pdf"], "confirm": True})
    assert d["kind"] == "school" and d["who"] == COURSE
    assert d["fields"][0] == "Memo 2" and d["fields"][1].startswith("due ") and d["fields"][2] == "file: Memo 2.pdf"


def test_an_assignment_ask_lives_until_its_deadline(school):
    now = time.time()
    req = SimpleNamespace(status={"school": {"due_at": now + 50 * 3600}})
    assert schoolwork.lapsed(req, now + 30 * 3600) is False


def test_an_approved_assignment_comes_back_as_its_history_page_with_one_line(school):
    now = time.time()
    item = assignment_item(now, 50)
    req = SimpleNamespace(id=9, status={"feed_source": "coursework", "prepare": {"item": item},
                                        "confirm": {"args": {"file_paths": ["/w/out/Memo 2.pdf"]}}})
    asyncio.run(schoolwork.after_assignment(school.m, req, {"ok": True}, True))
    out = sends(school.m)
    assert len(out) == 1 and out[0][3].get("photo_caption")
    assert out[0][1].startswith("Memo 2. Submitted ") and "File: Memo 2.pdf." in out[0][1] and "1 submission on record" in out[0][1]
    assert [o["op"] for o in school.page.ops] == ["history"]
    school.m.send.reset_mock()
    asyncio.run(schoolwork.after_assignment(school.m, req, {"ok": False, "error": "the upload was refused"}, False))
    text = sends(school.m)[0][1]
    assert text.startswith("Memo 2 was not submitted: the upload was refused.") and "1 submission on record" in text


def test_an_exam_or_group_assignment_is_only_told():
    row = {"key": "k", "verdict": "act", "kind": "submit", "task": "x"}
    prepare.safeguard("coursework", assignment_item(time.time(), 50, title="Group Project Final Report"), row,
                      {"assignment": True, "file_worker": True, "discussion": True, "agent": True, "repo_agent": True})
    assert row["verdict"] == "tell"


@pytest.mark.parametrize("text,mins", [("30 minutes", 30), ("1 hour 15 minutes", 75), ("90 min", 90),
                                       ("Unlimited", None)])
def test_time_limits_are_read_in_minutes(text, mins):
    assert schoolwork.minutes(text) == mins


def test_a_browser_step_naming_a_delete_waits_for_his_yes():
    v = callclass.classify(tool("bs_browser_click"), {"role": "button", "name": "Delete draft"})
    assert v.cls == callclass.HELD and v.kind == "delete"


def test_an_attempt_he_started_himself_is_never_overwritten(school):
    school.page.summary.update(in_progress=True, can_start=False, can_continue=True)
    school.page.questions[0]["checked"] = [3]          # his own answer, already in the attempt
    now = time.time()
    asyncio.run(poll(school.m, [quiz_item(now, 20)], now))
    assert ops(school.page) == ["status", "open"]      # read, never filled
    told = [x for x in sends(school.m) if telegram.visible(x[1]).startswith("Due soon")]
    assert len(told) == 1 and "answers in it" in told[0][1]
