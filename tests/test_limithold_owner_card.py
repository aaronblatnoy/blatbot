from inkbox_claude.gate import cardcontract  # noqa: E402
"""After the usage limit lifts, only the owner's own fresh request from his own chat runs on its own; anything
else waits on ONE card to him with Run and Drop per request (gate/limithold.py).

The incident this guards (2026-12-14): two requests from someone else in a group were held for hours, and when
the account was switched the next probe ran them and answered in the group, hours late and out of context, with
no one asking the owner. Every identity, chat and message here is made up; no model is called."""
import asyncio
import json
import time
from types import SimpleNamespace

from inkbox_claude import telegram
from inkbox_claude.gate import cardtemplates, limithold
from inkbox_claude.gateway import InkboxGateway
from inkbox_claude.gate.store import Store

from test_limithold import LIMIT, FakeManager, FakeSession, FakeTelegram, ask

GROUP = "tg:-100777"
HOUR = 3600


def group_ask(m, text, who="Dana Lee"):
    m.store.set_thread(GROUP, "idle", mode="telegram",
                       meta={"telegram_chat_id": "-100777", "conversation_kind": "group", "group_title": "Ops Crew"})
    return ask(m, who=who, chat=GROUP, text=text)


def hold_at(m, req, when, monkeypatch):
    """Hold `req` as if its run met the limit at `when` (epoch seconds)."""
    monkeypatch.setattr(time, "time", lambda: when)
    asyncio.run(limithold.hold(m, m.store.get_request(req.id), LIMIT, FakeSession()))


def keys(kw):
    """The keyboard a send carries: its card's, laid out by the renderer (gate/cardcontract.py)."""
    if kw.get("card_data") is not None:
        return cardcontract.render(kw["card_data"], opened=True).keyboard
    return cardcontract.render(cardcontract.notice(kw.get("buttons") or [])).keyboard


def cards(m):
    return [(text, kw) for text, kw in m.sent if any(
        cardcontract.data_of(b).startswith("limit:one:") for row in keys(kw) for b in row)]


def callbacks(buttons):
    if buttons and isinstance(buttons, dict):
        buttons = keys(buttons)
    return [b["callback_data"] for row in buttons for b in row if b["callback_data"] not in ("card:more", "card:less")]


def deliver(m, text, kw, mid="77"):
    """The card as it stands after delivery on Telegram: its outbox row with its buttons, known by its id."""
    meta = cardcontract.put(dict(kw.get("extra_meta") or {}), cardcontract.render(kw["card_data"]))
    row = m.store.add_outbox("42", "tg:42", "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:42:{mid}")


def tap(data, who="42"):
    return {"id": "t1", "data": data, "from_id": who, "is_bot": False, "chat_type": "private", "chat_id": "42",
            "message_id": "77"}


def test_tonights_incident_a_group_request_held_for_hours_goes_to_one_card_not_to_the_group(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    start = time.time() - 5 * HOUR
    monkeypatch.setattr(time, "time", lambda: start)
    m.executor.note_quota_hit(start, "Dec 14, 9pm (America/New_York)")
    first = group_ask(m, "can you pull the venue list")
    second = group_ask(m, "and send the budget sheet here")
    hold_at(m, first, start, monkeypatch)                  # held about 15:00
    hold_at(m, second, start + 2 * HOUR, monkeypatch)      # held about 17:10
    m.sent.clear()

    # 19:39 the account is switched; the next tick sees the limit lifted.
    now = start + 4.75 * HOUR
    monkeypatch.setattr(time, "time", lambda: now)
    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))

    assert m.ran == [], "nothing that was asked in the group runs on its own"
    assert len(m.sent) == 1, "exactly one message: the card to the owner"
    text, kw = m.sent[0]
    assert kw.get("kind") == "approval" and "ask" not in kw
    shown = telegram.visible(text)
    assert shown.startswith("Held during the usage limit — Dana Lee\n")
    assert "Dana Lee · Ops Crew" in shown and shown.count(cardtemplates.TRIGGER_MARK) == 2
    assert "venue list" in shown and "budget sheet" in shown
    assert callbacks(keys(kw)) == [f"limit:one:run:{first.id}", f"limit:one:drop:{first.id}",
                                        f"limit:one:run:{second.id}", f"limit:one:drop:{second.id}"]
    assert [b["text"] for row in keys(kw) for b in row if b["text"] != "Hide"] == ["Run 1", "Drop 1", "Run 2", "Drop 2"]
    assert kw["extra_meta"] == {limithold.CARD_IDS: [first.id, second.id]}
    for r in (first, second):
        fresh = m.store.get_request(r.id)
        assert fresh.state == "pending" and limithold.on_card(fresh)

    # The next ticks and kicks never run them and never send a second card.
    asyncio.run(limithold.tick(m))
    asyncio.run(limithold.kick(m))
    asyncio.run(limithold.release(m, force=True))
    assert m.ran == [] and len(m.sent) == 1


def test_only_his_own_fresh_request_from_his_own_chat_runs_alone(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now - 2 * HOUR, LIMIT["reset_time"])
    fresh_own = ask(m, text="what is on my calendar")
    stale_own = ask(m, text="summarize the thread")
    other_dm = ask(m, who="Sam Roe", chat="sam-dm", text="are we still on")
    in_group = group_ask(m, "who is bringing snacks")
    hold_at(m, stale_own, now - 31 * 60, monkeypatch)
    hold_at(m, other_dm, now - 60, monkeypatch)
    hold_at(m, in_group, now - 60, monkeypatch)
    hold_at(m, fresh_own, now - 29 * 60, monkeypatch)
    monkeypatch.setattr(time, "time", lambda: now)

    assert limithold.runs_alone(m, m.store.get_request(fresh_own.id))
    assert not limithold.runs_alone(m, m.store.get_request(stale_own.id)), "held 30 minutes or more"
    assert not limithold.runs_alone(m, m.store.get_request(other_dm.id)), "someone else's"
    assert not limithold.runs_alone(m, m.store.get_request(in_group.id)), "a group's"

    m.sent.clear()
    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))
    assert m.ran == [fresh_own.id]
    (text, kw), = cards(m)
    assert callbacks(keys(kw))[::2] == [f"limit:one:run:{r.id}" for r in (stale_own, other_dm, in_group)]
    assert "You · " in telegram.visible(text) and "Sam Roe" in telegram.visible(text)


def test_his_own_request_answering_for_someone_else_waits_for_him(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, LIMIT["reset_time"])
    fed = ask(m, text="reply to the mail")
    hold_at(m, fed, now, monkeypatch)
    st = dict(m.store.get_request(fed.id).status)
    m.store.set_state(fed.id, "pending", status={**st, "feed_source": "gmail"})
    sent_on = ask(m, text="tell the team")
    hold_at(m, sent_on, now, monkeypatch)
    st = dict(m.store.get_request(sent_on.id).status)
    m.store.set_state(sent_on.id, "pending", status={**st, "sends": [{"to": "the team", "requester": False}]})
    assert not limithold.runs_alone(m, m.store.get_request(fed.id))
    assert not limithold.runs_alone(m, m.store.get_request(sent_on.id))


def test_a_re_hold_keeps_the_first_held_time(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now - HOUR, LIMIT["reset_time"])
    req = ask(m)
    hold_at(m, req, now - 25 * 60, monkeypatch)
    monkeypatch.setattr(time, "time", lambda: now)
    m.executor.clear_quota()
    m.relimit = True                       # the release meets the limit again and holds it again
    asyncio.run(limithold.tick(m))
    assert m.ran == [req.id]
    again = m.store.get_request(req.id)
    assert limithold.is_held(again) and limithold.held_since(again) == now - 25 * 60
    monkeypatch.setattr(time, "time", lambda: now + 6 * 60)
    assert not limithold.runs_alone(m, again), "31 minutes after it was first held"


def test_the_probe_never_runs_someone_elses_request(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, "Dec 30, 9pm (America/New_York)")
    theirs = group_ask(m, "post the minutes")
    hold_at(m, theirs, now, monkeypatch)
    m.sent.clear()

    # No minimal probe here: nothing runs, nothing is sent; it waits for the reset time.
    monkeypatch.setattr(time, "time", lambda: now + 601)
    assert asyncio.run(limithold.tick(m)) == 0
    assert m.ran == [] and m.sent == [] and m.executor.quota_state()["state"] == "exhausted"

    # A probe that still meets the limit: nothing runs, nothing is sent, the limit stands.
    asked = []

    async def still_limited():
        asked.append("probe")
        return False
    m.limit_probe = still_limited
    monkeypatch.setattr(time, "time", lambda: now + 1202)
    assert asyncio.run(limithold.tick(m)) == 0
    assert asked == ["probe"] and m.ran == [] and m.sent == []
    assert m.executor.quota_state()["state"] == "exhausted"

    # A probe that answers: the limit is over, and the group's request goes on the card, never run.
    async def lifted():
        asked.append("probe")
        return True
    m.limit_probe = lifted
    monkeypatch.setattr(time, "time", lambda: now + 1803)
    asyncio.run(limithold.tick(m))
    assert asked == ["probe", "probe"] and m.ran == []
    assert m.executor.quota_state()["state"] == "ok"
    assert len(cards(m)) == 1


def test_the_probe_uses_his_own_fresh_request_when_there_is_one(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    m.executor.note_quota_hit(now, "Dec 30, 9pm (America/New_York)")
    theirs = group_ask(m, "post the minutes")
    mine = ask(m, text="check my inbox")
    hold_at(m, theirs, now, monkeypatch)
    hold_at(m, mine, now, monkeypatch)

    async def never():
        raise AssertionError("no model probe while his own request can probe")
    m.limit_probe = never
    monkeypatch.setattr(time, "time", lambda: now + 601)
    asyncio.run(limithold.tick(m))
    assert m.ran == [mine.id], "the probe ran his request, then the lift put the group's on the card"
    assert len(cards(m)) == 1 and limithold.on_card(m.store.get_request(theirs.id))


def test_run_and_drop_on_the_card_decide_one_request_each(tmp_path, monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "answer_tap", fake.answer_tap)
    monkeypatch.setattr(telegram, "edit_message", fake.edit_message)
    m = FakeManager(tmp_path)
    m.approver_telegram_id = "42"
    now = time.time()
    m.executor.note_quota_hit(now - 3 * HOUR, LIMIT["reset_time"])
    a = group_ask(m, "pull the venue list")
    b = group_ask(m, "send the budget sheet")
    hold_at(m, a, now - 3 * HOUR, monkeypatch)
    hold_at(m, b, now - 3 * HOUR, monkeypatch)
    monkeypatch.setattr(time, "time", lambda: now)
    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))
    assert m.ran == []
    (card, kw), = cards(m)
    deliver(m, card, kw)

    # Someone else's tap does nothing.
    assert asyncio.run(limithold.tap(m, tap(f"limit:one:run:{a.id}", who="7")))["result"] == "refused"
    assert m.ran == [] and limithold.on_card(m.store.get_request(a.id))

    async def run_tap():
        out = await limithold.tap(m, tap(f"limit:one:run:{a.id}"))
        await asyncio.sleep(0.1)
        return out
    assert asyncio.run(run_tap())["result"] == "run"
    assert m.ran == [a.id], "Run runs that one request"
    assert m.store.get_request(a.id).state == "done"
    assert limithold.on_card(m.store.get_request(b.id)), "the other still waits"
    text, buttons = fake.edits[-1]
    assert callbacks(buttons) == [f"limit:one:run:{b.id}", f"limit:one:drop:{b.id}"]
    assert "1. ▶ " in telegram.visible(text)

    assert asyncio.run(limithold.tap(m, tap(f"limit:one:drop:{b.id}")))["result"] == "dropped"
    assert m.store.get_request(b.id).state == "rejected" and m.ran == [a.id]
    text, buttons = fake.edits[-1]
    assert buttons == [] and "2. ✕ " in telegram.visible(text)

    # A second tap on a decided item runs nothing.
    assert asyncio.run(limithold.tap(m, tap(f"limit:one:run:{b.id}")))["result"] == "gone"
    assert m.ran == [a.id]


def test_run_now_on_the_notice_runs_only_what_may_run_alone_and_cards_the_rest(tmp_path, monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "answer_tap", fake.answer_tap)
    monkeypatch.setattr(telegram, "edit_message", fake.edit_message)
    m = FakeManager(tmp_path)
    m.approver_telegram_id = "42"
    now = time.time()
    m.executor.note_quota_hit(now, LIMIT["reset_time"])
    theirs = group_ask(m, "post the minutes")
    mine = ask(m, text="check my inbox")
    hold_at(m, theirs, now, monkeypatch)
    hold_at(m, mine, now, monkeypatch)

    async def go():
        out = await limithold.tap(m, {**tap("limit:run"), "message_id": "9"})
        await asyncio.sleep(0.2)
        return out
    assert asyncio.run(go())["result"] == "run"
    assert m.ran == [mine.id]
    assert len(cards(m)) == 1 and limithold.on_card(m.store.get_request(theirs.id))


def test_drop_on_the_notice_drops_what_waits_on_the_card_too(tmp_path, monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "answer_tap", fake.answer_tap)
    monkeypatch.setattr(telegram, "edit_message", fake.edit_message)
    m = FakeManager(tmp_path)
    m.approver_telegram_id = "42"
    now = time.time()
    m.executor.note_quota_hit(now, LIMIT["reset_time"])
    theirs = group_ask(m, "post the minutes")
    hold_at(m, theirs, now, monkeypatch)
    m.executor.clear_quota()
    asyncio.run(limithold.tick(m))
    assert limithold.on_card(m.store.get_request(theirs.id))
    out = asyncio.run(limithold.tap(m, {**tap("limit:drop"), "message_id": "9"}))
    assert out["result"] == "dropped" and m.store.get_request(theirs.id).state == "rejected" and m.ran == []


def test_the_notice_settling_leaves_the_card_buttons_alone(tmp_path):
    from inkbox_claude.gate import stalebuttons
    m = FakeManager(tmp_path)
    calls = []

    async def settle(manager, row, **kw):
        calls.append(row["id"])
        return True
    from tests import cardrows
    rows = [{"id": 1, "meta_json": json.dumps(cardrows.meta(limithold.buttons()))},
            {"id": 2, "meta_json": json.dumps({"telegram_buttons": [[{"text": "Run 1", "callback_data": "limit:one:run:5"},
                                                                       {"text": "Drop 1", "callback_data": "limit:one:drop:5"}]]})}]
    m.store.telegram_rows_like = lambda needle, limit: rows
    orig = stalebuttons.settle
    stalebuttons.settle = settle
    try:
        asyncio.run(stalebuttons.settle_limit_notices(m))
    finally:
        stalebuttons.settle = orig
    assert calls == [1]


def test_a_request_released_on_its_own_never_sends_under_an_always_rule(tmp_path, monkeypatch):
    from test_gate import make_manager
    from inkbox_claude.gate import alwaysrules
    m, _ = make_manager(tmp_path)
    req = ask(m, text="text the plumber")
    rule = {"id": 3, "label": "the plumber"}
    monkeypatch.setattr(alwaysrules, "covering_send", lambda *a, **k: rule)
    monkeypatch.setattr(m, "_own_task", lambda r: True)
    status = {"confirm": {"tool": "mcp__host__send_message", "args": {"to": "the plumber", "text": "hi"}}}
    assert m._send_rule(req, dict(status)) == rule
    req.status = {"released_from_limit": True, "released_alone": True}
    assert m._send_rule(req, dict(status)) is None


def test_health_says_how_long_the_owner_has_been_quiet(tmp_path, monkeypatch):
    from inkbox_claude import gateway as gateway_mod
    # Read the report as the endpoint builds it, whatever an earlier test did to aiohttp's helper.
    monkeypatch.setattr(gateway_mod.web, "json_response", lambda body: SimpleNamespace(text=json.dumps(body)))
    store = Store(str(tmp_path / "g.db"))
    gateway = InkboxGateway.__new__(InkboxGateway)
    gateway.cfg = SimpleNamespace(identity="test")
    gateway.sessions = SimpleNamespace(store=store, _approver_chat_ids=lambda: {"owner", "console:owner"})
    body = json.loads(asyncio.run(gateway._handle_health(None)).text)
    assert body["owner_quiet_s"] is None
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now - 300)
    store.add_message("owner", "inbound", "hello", "telegram")
    monkeypatch.setattr(time, "time", lambda: now - 60)
    store.add_message("tg:-100777", "inbound", "someone else in a group", "telegram")
    store.add_message("owner", "outbound", "hi", "telegram")
    monkeypatch.setattr(time, "time", lambda: now)
    body = json.loads(asyncio.run(gateway._handle_health(None)).text)
    assert body["owner_quiet_s"] == 300
    assert isinstance(body["owner_quiet_s"], int)
