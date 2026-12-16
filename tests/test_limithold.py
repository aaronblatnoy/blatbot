"""The usage limit holds requests instead of failing them (gate/limithold.py). Every model call here is a stand-in:
the limit is simulated by the status a run would come back with, never by a real call."""
import asyncio
import time

from inkbox_claude.console import api
from inkbox_claude.gate import limithold, wording
from inkbox_claude.gate.executor import Executor, quota_reset_epoch
from inkbox_claude.gate.store import Store

LIMIT = {"ok": False, "quota_error": True, "reset_time": "3:10pm (America/New_York)",
         "error": "You've hit your session limit, resets 3:10pm (America/New_York)"}


class FakeSession:
    def typing_stop(self):
        pass


class FakeManager:
    def __init__(self, tmp_path):
        self.store = Store(str(tmp_path / "g.db"))
        self.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=self)
        self.sent, self.cards, self.ran = [], [], []
        self.relimit = False

    def task_note(self, req, kind, text, state=None):
        tid = self.store.task_id_for_request(req.id)
        if tid:
            self.store.task_event(tid, kind, text, chat_id=req.chat_id, request_id=req.id, state=state)

    async def send_to_approver(self, text, **kw):
        if kw.get("card_data") is not None:
            # A card goes as the renderer lays it out (gate/cardcontract.py), as manager.send_to_approver sends it.
            from inkbox_claude.gate import cardcontract
            text = cardcontract.render(kw["card_data"]).text
        self.sent.append((text, kw))

    async def card_outcome(self, rid, line, **kw):
        self.cards.append((rid, line))

    async def execute(self, req, notify=True, **kw):
        self.ran.append(req.id)
        if self.relimit:
            self.executor.note_quota_hit(time.time(), "3:10pm (America/New_York)")
            await limithold.hold(self, self.store.get_request(req.id), LIMIT, FakeSession())
            return ""
        self.store.set_state(req.id, "done")
        return ""


def ask(m, who="owner", chat="owner", text="do the thing"):
    task = m.store.create_task(text)
    req, _ = m.store.create_request_once(chat_id=chat, sender=who, sender_name=who, mode="telegram", subject=text,
                                         original_message=text, summary=text, scopes=[], prompt=text, state="running",
                                         task_id=task["id"], bypass_dedupe=True)
    return req


def run(coro):
    return asyncio.run(coro)


def test_a_request_that_meets_the_limit_is_held_not_failed_and_robin_is_told_once(tmp_path):
    m = FakeManager(tmp_path)
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    a, b = ask(m), ask(m, who="dana", chat="group-1")
    for req in (a, b):
        assert run(limithold.hold(m, req, LIMIT, FakeSession())) is not None
    held = limithold.held_requests(m.store)
    assert [r.id for r in held][:2] == [a.id, b.id] and all(r.state == "pending" for r in held)
    assert held[0].status["hold_reason"] == "usage limit"
    assert len(m.sent) == 1, "one line per limit window"
    assert run(limithold.hold(m, ask(m), LIMIT, FakeSession())) == "", "a later request in the window is held without a repeat"
    assert len(m.sent) == 1
    text, kw = m.sent[0]
    assert text.startswith("Held till ") and text.endswith("3:10pm — usage limit.")
    assert kw["buttons"] == limithold.buttons()
    assert [b.url for b in kw["buttons"] if b.url] == ["https://claude.ai/settings/usage"]
    assert "ask" not in kw, "not an ask: his next message is never read as its answer"
    # nothing at all went to the group's person: the only send is the owner's notice
    assert all("dana" not in t.lower() for t, _ in m.sent)


def test_a_new_limit_window_gets_its_own_line(tmp_path):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, LIMIT["reset_time"])
    run(limithold.hold(m, ask(m), LIMIT, FakeSession()))
    m.executor.clear_quota()
    later = {**LIMIT, "reset_time": "11:40pm (America/New_York)"}      # a different stretch of the limit
    m.executor.note_quota_hit(now + 10, later["reset_time"])
    run(limithold.hold(m, ask(m), later, FakeSession()))
    assert len(m.sent) == 2


def test_only_ordinary_requests_are_held(tmp_path):
    m = FakeManager(tmp_path)
    req = ask(m)
    sched = type("R", (), {"schedule_id": 3, "status": {}, "id": 9})()
    assert limithold.eligible(req, LIMIT) and not limithold.eligible(sched, LIMIT)
    prepared = type("R", (), {"schedule_id": None, "status": {"prepare": {}}, "id": 9})()
    assert not limithold.eligible(prepared, LIMIT) and not limithold.eligible(req, {**LIMIT, "timed_out": True})


def test_the_held_requests_run_oldest_first_when_the_limit_lifts(tmp_path):
    m = FakeManager(tmp_path)
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    reqs = [ask(m) for _ in range(3)]
    for r in reqs:
        run(limithold.hold(m, r, LIMIT, FakeSession()))
    assert run(limithold.tick(m)) == 0 and m.ran == [], "nothing runs while the limit stands"
    m.executor.clear_quota()                                  # a run succeeded, or the reset time passed
    assert run(limithold.tick(m)) == 3
    assert m.ran == [r.id for r in reqs]
    assert not limithold.held_requests(m.store)


def test_a_run_that_meets_the_limit_again_stops_the_release(tmp_path):
    m = FakeManager(tmp_path)
    reqs = [ask(m) for _ in range(3)]
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    for r in reqs:
        run(limithold.hold(m, r, LIMIT, FakeSession()))
    m.executor.clear_quota()
    m.relimit = True
    run(limithold.tick(m))
    assert m.ran == [reqs[0].id], "the first one met the limit again; the rest wait"
    assert len(limithold.held_requests(m.store)) == 3


class FakeTelegram:
    def __init__(self):
        self.edits, self.answers = [], []

    async def answer_tap(self, tap_id, text=""):
        self.answers.append(text)

    async def edit_message(self, chat_id, message_id, text, buttons=None, html=False, **kw):
        self.edits.append((text, buttons))


def tap(data, who="42"):
    return {"id": "t1", "data": data, "from_id": who, "is_bot": False, "chat_type": "private", "chat_id": "42", "message_id": "9"}


def test_run_them_now_and_drop_them(tmp_path, monkeypatch):
    from inkbox_claude import telegram
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "answer_tap", fake.answer_tap)
    monkeypatch.setattr(telegram, "edit_message", fake.edit_message)
    m = FakeManager(tmp_path)
    m.approver_telegram_id = "42"
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    reqs = [ask(m) for _ in range(2)]
    for r in reqs:
        run(limithold.hold(m, r, LIMIT, FakeSession()))
    # someone else's tap does nothing
    assert run(limithold.tap(m, tap("limit:drop", who="7")))["result"] == "refused"
    assert len(limithold.held_requests(m.store)) == 2
    out = run(limithold.tap(m, tap("limit:drop")))
    assert out["result"] == "dropped" and m.ran == []
    assert {m.store.get_request(r.id).state for r in reqs} == {"rejected"}
    assert fake.edits[-1] == ("Dropped.", [])
    # a second window, then "Run them now" clears the cooldown and runs them in order
    (tmp_path / "b").mkdir()
    m2 = FakeManager(tmp_path / "b")
    m2.approver_telegram_id = "42"
    m2.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    again = [ask(m2) for _ in range(2)]
    for r in again:
        run(limithold.hold(m2, r, LIMIT, FakeSession()))

    async def go():
        out = await limithold.tap(m2, tap("limit:run"))
        await asyncio.sleep(0.2)
        return out
    out = run(go())
    assert out["result"] == "run" and m2.ran == [r.id for r in again]
    assert fake.edits[-1] == ("Running them.", [])


def test_the_limit_state_survives_a_restart_and_health_reads_it(tmp_path):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, "3:10pm (America/New_York)")
    before = m.executor.quota_state()
    assert before["state"] == "exhausted" and before["reset_time"] == "3:10pm (America/New_York)"
    # a restart: a new executor on the same store has never seen a run fail
    reborn = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    after = reborn.quota_state()
    assert after["state"] == "exhausted" and after["reset_time"] == "3:10pm (America/New_York)" and after["window"] == before["window"]
    reborn.clear_quota()
    assert Executor(mcp_server=None, cwd=str(tmp_path), manager=m).quota_state() == {"state": "ok"}
    # a lapsed reset time reads ok again, and a success clears it
    m.executor._quota_until = now - 5
    m.executor._persist_quota()
    assert Executor(mcp_server=None, cwd=str(tmp_path), manager=m).quota_state() == {"state": "ok"}


def test_the_reset_time_gives_the_cooldown():
    base = 1_800_000_000.0
    assert quota_reset_epoch("not a time", base) is None
    at = quota_reset_epoch("3:10pm (America/New_York)", base)
    assert at is not None and base < at <= base + 24 * 3600
    assert quota_reset_epoch("3pm", base) > base


def test_a_dated_reset_time_and_one_window_for_one_stretch_of_the_limit(tmp_path):
    base = 1_797_000_000.0          # 2026-12-11
    at = quota_reset_epoch("Dec 14, 9pm (America/New_York)", base)
    assert at is not None and 2.5 * 86400 < at - base < 4 * 86400
    from inkbox_claude.gate.executor import quota_reset_time
    assert quota_reset_time("You've hit your monthly spend limit \u00b7 your weekly limit resets Dec 14, 9pm (America/New_York) (exit code: 1)") \
        == "Dec 14, 9pm (America/New_York)"
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, "Dec 14, 9pm (America/New_York)")
    first = m.executor.quota_state()
    assert first["state"] == "exhausted" and first["until"] <= now + 6 * 3600 + 1, "probed again within six hours"
    m.executor.clear_quota(new_window=False)       # the cooldown lapsed before the reset time; the probe meets the same limit
    m.executor.note_quota_hit(now + 7 * 3600, "Dec 14, 9pm (America/New_York)")
    assert m.executor.quota_state()["window"] == first["window"], "the same stretch of the limit is the same window"
    # a window that really ended is forgotten: the next limit with the same reset time is told again
    run(limithold.hold(m, ask(m), LIMIT, FakeSession()))
    assert len(m.sent) == 1
    m.executor.clear_quota()
    m.executor.note_quota_hit(now + 9 * 3600, "Dec 14, 9pm (America/New_York)")
    run(limithold.hold(m, ask(m), LIMIT, FakeSession()))
    assert len(m.sent) == 2


def test_nothing_said_about_the_limit_says_cant():
    status = {"ok": False, "quota_error": True, "error": LIMIT["error"], "reset_time": LIMIT["reset_time"]}
    for text in (wording.failure_message("the deck", status), wording.same_limit_message(status),
                 wording.failure_message("the deck", {"ok": False, "error": "usage limit"}), wording.same_limit_message({})):
        assert "can't" not in text.lower() and "cannot" not in text.lower() and "couldn't" not in text.lower(), text
    assert "3:10pm" in wording.failure_message("x", status)


def test_a_held_message_is_marked_in_the_inbox_view(tmp_path):
    m = FakeManager(tmp_path)
    store = m.store
    first = store.insert_inbox_event("owner", "console", "e1", "telegram", "do the thing", {})
    req = ask(m, text="do the thing")
    store.set_state(req.id, "running")
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    run(limithold.hold(m, store.get_request(req.id), LIMIT, FakeSession()))
    lanes = api.inbox_view(store)["lanes"]
    events = [e for lane in lanes for e in lane["events"]]
    assert any(e["id"] == first and e.get("held") for e in events)


def test_a_derived_session_name_never_carries_profanity():
    from inkbox_claude.gate import cleantext
    assert cleantext.clean_title("Nigga i don't read this technical shit @xy_blatbot") == ""
    assert cleantext.clean_title("fuck bro blatbot youre selling") == ""
    assert cleantext.clean_title("Push the prospecting email batch live") == "Push the prospecting email batch live"
