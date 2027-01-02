"""The usage limit on every path (gate/limithold.py, gate/arrive.py): whichever Claude call meets it, it is recorded
once and the owner told once; an arriving item waits undecided and is decided once when it lifts; a request whose
fallback answer does not hold is held. Every model here is a stand-in and the limit is a simulated error."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import arrive, limithold, prepare, readycard, replydraft, schoolwork, settings, understand
from inkbox_claude.gate import suggestions as sg
from inkbox_claude.gate.executor import Executor, is_usage_limit_error, vision_answer
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.arrive_shape import Model, answer, decision
from tests.test_arrive import BODY, KEY, MAIL, WORK, _cards, _manager, _recorded, _world  # noqa: F401
from tests.test_gate import _jev_first, approver_meta, make_manager
from tests.quiet import until_quiet

_RESETS = datetime.now() + timedelta(days=3)            # always ahead, whatever day the suite runs
RESET, HELD_TILL = f"{_RESETS:%b} {_RESETS.day}, 3am", f"Held till {_RESETS:%a} 3am"
TEXT = (f"Claude Code returned an error result: You've hit your weekly limit · resets {RESET} (America/New_York) "
        "(exit code: 1)")
LIMIT = RuntimeError(TEXT)
PREPARE_ASK = prepare.ask_model         # the real one: the suite replaces it with a refusal
READ = "mcp__work-mail-server__search_gmail_messages"


class Inbox:
    """The event inbox as far as a release needs it: durable ids, one event each."""

    def __init__(self):
        self.events, self.ids = [], set()

    def submit(self, chat, source, event_id, mode, body, meta, kind="message"):
        if event_id in self.ids:
            return "duplicate"
        self.ids.add(event_id)
        self.events.append(meta)
        return "queued"


def _limited(m, tmp_path):
    m.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    inbox = Inbox()
    m.gateway = SimpleNamespace(_ensure_inbox=lambda: inbox)
    limithold.bind(m)
    return inbox


def _notices(channel):
    said = [telegram.visible(str(c[1])) for c in channel.sent if len(c) > 1] + [telegram.visible(str(c[0])) for c in channel.sent]
    return [t for t in said if t.startswith("Held till")]


def _handle(m, items, model, **kw):
    async def content(source, item):
        return BODY

    async def go():
        out = await arrive.handle(m, "mail", [dict(i) for i in items], model=model, content=content,
                                  origin={"kind": "timer", "timer_id": 7, "source": "mail"}, **kw)
        await asyncio.sleep(0.05)
        return out
    return asyncio.run(go())


def _decide_released(m, inbox, model, monkeypatch):
    """Every released event through the feed handler, as the inbox gives it."""
    monkeypatch.setattr(prepare, "ask_model", model)
    import json
    for meta in inbox.events:
        asyncio.run(m.handle_feed_event({"meta_json": json.dumps(meta)}))
    inbox.events.clear()


def _age(m, seconds):
    """The held items were first held `seconds` ago."""
    import json
    for row in arrive.held_rows(m.store):
        d = json.loads(row["decision_json"])
        d["held"]["since"] -= seconds
        sg._write(m.store, "UPDATE suggestion_items SET decision_json=? WHERE key=?", (json.dumps(d), row["key"]))


# --- one place recognises it ------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,is_limit", [
    (TEXT, True), ("You've hit your session limit", True), ("You've hit your monthly spend limit", True),
    ("API Error: rate limit reached, retry", False), ("Overloaded", False), ("The calendar tool timed out", False)])
def test_only_the_accounts_own_limit_counts(text, is_limit):
    assert is_usage_limit_error(text) is is_limit


@pytest.mark.parametrize("call", ["prepare", "suggestions", "understand", "schoolwork", "vision"])
def test_every_direct_call_records_the_limit_and_he_is_told_once(tmp_path, monkeypatch, call):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)

    async def query(prompt=None, options=None, **kw):
        raise LIMIT
        yield None
    monkeypatch.setattr("claude_agent_sdk.query", query)
    monkeypatch.setattr("inkbox_claude.gate.executor.query", query)
    pic = tmp_path / "a.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    calls = {"prepare": lambda: PREPARE_ASK("s", "p"), "suggestions": lambda: sg.ask_model("s", "p"),
             "understand": lambda: understand.ask_model("s", "p", "sonnet"), "schoolwork": lambda: schoolwork._ask("s", "p"),
             "vision": lambda: vision_answer([str(pic)], question="what is this")}

    async def go():
        for _ in range(2):
            with pytest.raises(limithold.UsageLimited) as hit:
                await calls[call]()
            assert RESET in hit.value.reset
        await until_quiet()
    asyncio.run(go())
    assert m.executor.quota_state()["state"] == "exhausted"
    assert len(_notices(channel)) == 1, channel.sent


def test_another_failure_passes_through_and_records_nothing(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)

    async def query(prompt=None, options=None, **kw):
        raise ValueError("overloaded")
        yield None
    monkeypatch.setattr("claude_agent_sdk.query", query)
    with pytest.raises(ValueError):
        asyncio.run(PREPARE_ASK("s", "p"))
    assert m.executor.quota_state()["state"] == "ok" and not channel.sent


# --- an arriving item waits and is decided once -------------------------------------------------------------------

def test_an_item_whose_decision_meets_the_limit_waits_and_is_decided_once(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    inbox = _limited(m, tmp_path)
    model = Model(LIMIT)
    out = _handle(m, [MAIL], model, facts={KEY: {"source": "mail", "from": "Dana Reyes", "says": BODY,
                                                 "asks_owner_directly": True}})
    assert out["outcomes"] == {f"mail:{KEY}": "held"} and len(model.calls) == 1, "no repair is asked"
    assert not _cards(channel) and len(_notices(channel)) == 1
    assert _recorded(m)[f"mail:{KEY}"]["outcome"] == "held"
    assert asyncio.run(limithold.tick(m)) == 0 and not inbox.events, "nothing goes back while the limit stands"

    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))
    assert len(inbox.events) == 1 and inbox.events[0]["facts"]["items"][KEY]["from"] == "Dana Reyes"
    assert inbox.events[0]["origin"]["timer_id"] == 7
    asyncio.run(limithold.tick(m))
    assert len(inbox.events) == 1, "one hold gives one event"
    again = Model(answer([decision(KEY, "card", offer=WORK, todo="owner", direct=True)]))
    _decide_released(m, inbox, again, monkeypatch)
    assert len(again.calls) == 1 and len(_cards(channel)) == 1
    assert _recorded(m)[f"mail:{KEY}"]["outcome"] == "card"
    asyncio.run(limithold.tick(m))
    assert not inbox.events and not arrive.held_open(m.store)


def test_the_limit_met_on_the_repair_holds_the_item_too(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)
    out = _handle(m, [MAIL], Model("not json", LIMIT))
    assert out["outcomes"] == {f"mail:{KEY}": "held"} and not _cards(channel)


def test_a_release_that_meets_the_limit_again_holds_the_item_from_its_first_time(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    inbox = _limited(m, tmp_path)
    _handle(m, [MAIL], Model(LIMIT))
    _age(m, 3600)
    since = arrive._held_of(arrive.held_rows(m.store)[0])["since"]
    m.executor.clear_quota(new_window=False)
    asyncio.run(limithold.tick(m))
    _decide_released(m, inbox, Model(LIMIT), monkeypatch)
    assert arrive._held_of(arrive.held_rows(m.store)[0])["since"] == since
    m.executor.clear_quota(new_window=False)
    asyncio.run(limithold.tick(m))
    assert len(inbox.events) == 1, "held again, so it goes back again"
    assert len(_notices(channel)) == 1, "the same window is not announced twice"


def test_a_failure_that_is_not_the_limit_keeps_the_safe_default(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)
    news = {**MAIL, "title": "Weekly notes", "detail": "Kim Lee <kim@example.org>"}
    out = _handle(m, [news], Model(RuntimeError("overloaded")), facts={KEY: {"source": "mail", "says": "Notes attached."}})
    assert out["outcomes"] == {f"mail:{KEY}": "nothing"} and not arrive.held_rows(m.store)


def test_many_waiting_items_come_out_on_one_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    inbox = _limited(m, tmp_path)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "1")
    settings.invalidate()
    items = [{**MAIL, "key": f"work-mail-server:m-{n}", "title": f"Request {n}",
              "detail": f"Person{n} Reyes <p{n}@example.org>"} for n in range(5)]
    for it in items:
        _handle(m, [it], Model(LIMIT))
    _age(m, 2 * 3600)
    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))
    assert len(inbox.events) == 1 and len(inbox.events[0]["items"]) == 5
    before = len(channel.sent)
    rows = [decision(it["key"], "card", prepare=True, kind="reply", task="Pull the list", todo="owner", direct=True,
                     offer={**WORK, "rests_on": [f"mail:{it['key']}"], "title": f"Pull list {n} for Person{n}",
                            "would_do": f"Pull list number {n}.", "task": f"Pull list number {n} and send it to me."})
            for n, it in enumerate(items)]
    model = Model(answer(rows))
    _decide_released(m, inbox, model, monkeypatch)
    assert len(model.calls) == 1 and "THESE ITEMS WAITED" in model.calls[0][1]
    assert len(channel.sent) == before, "nothing goes out item by item"
    m.execute.assert_not_called()
    asyncio.run(limithold.tick(m))
    asyncio.run(limithold.tick(m))
    sent = channel.sent[before:]
    assert len(sent) == 1, sent
    held = limithold.held_requests(m.store)
    assert len(held) == 5 and all(limithold.on_card(r) for r in held)
    text = limithold.card_text(m, held)
    assert "Pull list 3 for Person3" in text and "Person3 Reyes · email" in text

    # Run is the offer's yes, once; Drop dismisses it.
    async def taps():
        assert await limithold.run_one(m, held[0].id)
        assert limithold.drop_one(m, held[1].id)
        await until_quiet()
    asyncio.run(taps())
    m.execute.assert_called_once()
    assert sg.get(m.store, held[0].id)["status"] == "accepted" and sg.get(m.store, held[1].id)["status"] == "dismissed"
    assert "Person0 Reyes" in limithold.card_text(m, held), "a request that ran is still named by its item"


def test_a_draft_that_meets_the_limit_waits_with_its_item_and_no_notice_goes_out(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)
    # The decision broke its structure twice, so the item gets the plain card, whose reply is drafted directly.
    out = _handle(m, [MAIL], Model("no", "no", LIMIT),
                  facts={KEY: {"source": "mail", "from": "Dana Reyes", "says": BODY, "asks_owner_directly": True}})
    assert out["outcomes"] == {f"mail:{KEY}": "held"}
    assert len(channel.sent) == 1 and len(_notices(channel)) == 1, channel.sent


def test_a_prepared_reply_whose_draft_meets_the_limit_puts_its_item_back(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _limited(m, tmp_path)
    sg._ensure(m.store)
    tid = m.store.create_task("Prepared actions", [])["id"]
    ref = f"mail:{KEY}"
    req, _ = m.store.create_prepared_request(source="mail", item=dict(MAIL), task="Reply to Dana", kind="reply", prompt="p",
                                             scopes=[], task_id=tid, limit=99,
                                             prepare_extra={readycard.MARK: {"ref": ref, "origin": {"kind": "timer"}}})

    async def refuse(system, prompt):
        raise LIMIT
    monkeypatch.setattr(prepare, "ask_model", refuse)

    async def go():
        assert await readycard.draft_card_after(m, req, "the run failed") is None
        await until_quiet()
    asyncio.run(go())
    assert [r["key"] for r in arrive.held_rows(m.store)] == [ref]
    assert m.store.get_request(req.id).state == "done"
    assert len(channel.sent) == len(_notices(channel)) == 1, "only the limit's own line"


def test_a_direct_draft_gives_none_to_a_caller_that_does_not_wait():
    async def refuse(system, prompt):
        raise LIMIT
    assert asyncio.run(replydraft.direct({"from": "Dana", "words": "hi"}, ask=refuse)) is None
    with pytest.raises(limithold.UsageLimited):
        asyncio.run(replydraft.drafted({"from": "Dana", "words": "hi"}, ask=refuse, limit_raises=True))


# --- a request the fallback caller answered -----------------------------------------------------------------------

def _exchange(tmp_path, monkeypatch, *, grounded, tool=READ, wrote=False, ok=True, told_before=False):
    """His message, a Claude run that meets the limit, the fallback caller's result, and the grounding check."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    # The limit below lifts on Dec 25, a Friday in 2026: the clock runs from the Tuesday before it.
    real, began = time.time, time.time()
    monkeypatch.setattr(time, "time", lambda: 1798000000.0 + real() - began)
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["web"]

    async def judge_grounded(**kw):
        return {"grounded": grounded, "p": 0.9 if grounded else 0.1, "reason": "ok"}
    p.judge_grounded = judge_grounded
    m.jev_agent = None
    claude = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)

    async def run(req, *a, **kw):
        claude.note_quota_hit(time.time(), f"{RESET} (America/New_York)")
        return {"ok": False, "quota_error": True, "reset_time": f"{RESET} (America/New_York)", "error": TEXT,
                "tool_calls": []}
    claude.run = run
    m.executor = claude
    calls = []

    class Caller:
        async def run(self, req, context=""):
            calls.append(req.id)
            return {"ok": ok, "summary": "Mail from Dana: " + "the plan is attached. " * 100, "raw": "x",
                    "tool_calls": [tool], "steps": [{"tool": tool, "args": {}, "ok": True}], "wrote": wrote,
                    "engine": "jev", "error": None if ok else "gave up"}
    m.caller = Caller()
    monkeypatch.setattr("inkbox_claude.gate.toolclass.class_of", lambda t, a=None, **k: SimpleNamespace(read=t == READ))
    if told_before:
        claude.note_quota_hit(time.time(), f"{RESET} (America/New_York)")
        m.store.set_setting(limithold.TOLD_KEY, claude.quota_state()["window"])
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="See Dana's email",
                                 request=RouterRequest(prompt="read it", scopes=["web"], summary="See Dana's email"))

    async def route(**kw):
        if kw.get("action") is False:
            return RouterOutput(reply="Dana says the plan is attached.", task="T1")
        return m.router.next.model_copy(deep=True)
    m.router.route = route

    async def go():
        await m.get("robin").handle_inbound("see dana's email today", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    return m, [telegram.visible(t) for _, t, *_ in sent], calls


def test_a_refused_fallback_answer_is_held_with_the_plain_line(tmp_path, monkeypatch):
    m, said, calls = _exchange(tmp_path, monkeypatch, grounded=False)
    held = limithold.held_requests(m.store)
    assert len(held) == 1 and len(calls) == 1
    assert [t for t in said if t.startswith(HELD_TILL)] == [f"{HELD_TILL} — usage limit"], said
    assert not any("try again" in t.lower() or "could not put an answer" in t for t in said)
    assert m.executor.quota_state()["state"] == "exhausted", "the fallback's answer does not lift the limit"
    # Its next run waits for Claude: the caller is not asked again, and it is held as before, from its first time.
    since = held[0].status["held_since"]
    m.executor._quota_probe_at = 0

    async def go():
        await limithold.tick(m)
    asyncio.run(go())
    again = limithold.held_requests(m.store)
    assert len(calls) == 1 and [r.id for r in again] == [held[0].id] and again[0].status["held_since"] == since


def test_a_held_request_is_answered_when_the_limit_lifts(tmp_path, monkeypatch):
    m, said, _ = _exchange(tmp_path, monkeypatch, grounded=False, told_before=True)
    assert f"{HELD_TILL} — usage limit" in " ".join(said), "told earlier in the window: he still hears it on his question"
    sent_before = len(said)

    async def run(req, *a, **kw):
        return {"ok": True, "summary": "Dana sent the plan.", "final_status": "Dana sent the plan.", "raw": "x",
                "tool_calls": [READ], "engine": "claude:sonnet"}
    m.executor.run = run
    m.executor.clear_quota()
    out = []
    real = m.send_fn

    async def send(*a, **kw):
        out.append(a[1])
        return await real(*a, **kw)
    m.send_fn = send

    async def go():
        await limithold.tick(m)
        await until_quiet()
    asyncio.run(go())
    assert any("Dana sent the plan" in t for t in out), (sent_before, out)
    assert not limithold.held_requests(m.store)


def test_a_grounded_fallback_answer_still_goes_out(tmp_path, monkeypatch):
    m, said, _ = _exchange(tmp_path, monkeypatch, grounded=True)
    assert any("Dana says the plan is attached" in t for t in said) and not limithold.held_requests(m.store)
    assert m.executor.quota_state()["state"] == "exhausted"
    assert len([t for t in said if t.startswith("Held till")]) == 1


@pytest.mark.parametrize("ok", [True, False])
def test_a_fallback_that_wrote_is_never_held_or_run_again(tmp_path, monkeypatch, ok):
    m, said, calls = _exchange(tmp_path, monkeypatch, grounded=False, ok=ok, wrote=True,
                               tool="mcp__work-mail-server__send_gmail_message")
    assert not limithold.held_requests(m.store) and len(calls) == 1
    assert not any("try again" in t.lower() for t in said), said


def test_a_fallback_that_could_not_finish_is_held(tmp_path, monkeypatch):
    m, said, _ = _exchange(tmp_path, monkeypatch, grounded=False, ok=False)
    assert len(limithold.held_requests(m.store)) == 1
    assert not any("didn't go through" in t for t in said), said


def test_an_attempted_write_counts_as_one(monkeypatch):
    monkeypatch.setattr("inkbox_claude.gate.toolclass.class_of", lambda t, a=None, **k: SimpleNamespace(read=t == READ))
    assert not limithold.wrote({"steps": [{"tool": READ, "args": {}, "ok": True}]})
    assert limithold.wrote({"steps": [{"tool": "mcp__x__send_email", "args": {}, "ok": False}]})
    assert limithold.wrote({"tool_calls": ["mcp__x__unlisted"]})
