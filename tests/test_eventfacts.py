"""Every inbox event carries its facts, built once where it is made (gate/eventfacts.py): the common shape on every
kind, a watched source's batch carrying each item's full facts, the deciding step reading them instead of building
them, an event written before this still handled, and no way to add an event without facts. Made-up data only."""
from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import re

import pytest

from inkbox_claude.gate import arrive, eventfacts, feeds, settings
from inkbox_claude.gate import suggestions as sg
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store
from tests.arrive_shape import Model, answer, decision

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY = "work-mail-server:m-41"
MAIL = {"key": KEY, "title": "Next prospect batches", "when": "Wed, 16 Dec 2026 16:55:00 -0500",
        "detail": "Dana Reyes <dana@example.org>"}
BODY = ("Could you pull two more batches of prospects for next week, split by sector? "
        "Healthcare first if you can. Thanks.")


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "facts.db"))
    p = s.create_person(display="Dana Reyes", note="runs the partner desk at the client firm")
    s.add_contact(p["id"], "email", "dana@example.org")
    yield s
    s._db.close()


def _facts(store, event_id):
    row = store._db.execute("SELECT meta_json FROM inbox_events WHERE id=?", (event_id,)).fetchone()
    return json.loads(row["meta_json"])[eventfacts.KEY]


def _common(f, kind):
    assert set(eventfacts.COMMON) <= set(f), f
    assert f["kind"] == kind
    assert isinstance(f["origin"], dict) and f["origin"].get("kind")
    assert isinstance(f["at"], float) and f["at"] > 0
    assert isinstance(f["who"], dict) and isinstance(f["what"], str)


# -- every kind is written with facts in the common shape -----------------------------------------------------

def test_a_message_carries_who_it_is_from_what_it_says_and_where_it_came_from(store):
    eid = store.insert_inbox_event("email:dana", "email", "e-1", "email", BODY,
                                   {"sender": "dana@example.org", "subject": "Prospect batches",
                                    "contact": {"name": "Dana"}})
    f = _facts(store, eid)
    _common(f, "message")
    assert f["origin"] == {"kind": "chat", "channel": "email", "chat_id": "email:dana", "event": "e-1"}
    assert f["who"] == {"name": "Dana Reyes", "handle": "dana@example.org",
                        "who_they_are": "runs the partner desk at the client firm"}
    assert f["what"] == "Prospect batches"
    assert f["says"].startswith("Could you pull two more batches")


def test_a_message_from_someone_unknown_names_only_what_it_carries(store):
    eid = store.insert_inbox_event("tg:-5", "telegram", "u-9", "telegram",
                                   "[telegram group: Hikers | from: Robin]\nlighting a fire tonight",
                                   {"sender": "telegram:555", "telegram_user_id": "555", "contact": {"name": "Robin"},
                                    "conversation_kind": "group", "group_title": "Hikers"})
    f = _facts(store, eid)
    _common(f, "message")
    assert f["who"] == {"name": "Robin", "handle": "telegram:555"}
    assert f["what"] == "lighting a fire tonight" and f["group"] == "Hikers"
    assert "telegram group" not in f["says"]


def test_a_feed_batch_a_webhook_and_an_agent_message_carry_the_common_shape(store):
    feed = store.insert_inbox_event(OWNER_THREAD, "feeds", "feed:mail:x", "external", "New mail items",
                                    {"event_type": "feed", "source": "mail", "items": [MAIL], "more_count": 0,
                                     "origin": {"kind": "timer", "timer_id": 3, "source": "mail"}}, kind="external")
    f = _facts(store, feed)
    _common(f, "feeds")
    assert f["origin"] == {"kind": "timer", "timer_id": 3, "source": "mail"}
    assert f["source"] == "mail" and f["count"] == 1 and f["what"] == "Next prospect batches"
    hook = store.insert_inbox_event("hook:1", "external", "webhook:hook:1", "external", "Rebuild the report",
                                    {"event_type": "webhook", "directive": "x"}, kind="external")
    _common(_facts(store, hook), "webhook")
    a2a = store.insert_inbox_event("a2a:1:c", "external", "a2a-inbound:t:m", "external", "",
                                   {"event_type": "a2a_inbound", "registry_key": "t:m", "data": {}}, kind="external")
    _common(_facts(store, a2a), "a2a")


def test_timers_follow_ups_goals_and_sessions_carry_the_common_shape(store):
    sched = store.insert_inbox_event(OWNER_THREAD, "timer", "schedule:1:5", "timer", "",
                                     {"schedule_id": 1, "request_id": 0, "run_id": 2}, kind="timer")
    f = _facts(store, sched)
    _common(f, "schedule")
    assert f["origin"]["kind"] == "timer" and f["origin"]["schedule_id"] == 1
    ready = store.insert_inbox_event(OWNER_THREAD, "timer", "followup:9", "timer", "The export finished",
                                     {"followup_id": 9, "origin": {"kind": "finished", "followup_id": 9,
                                                                   "waiter": "#4", "link_id": 2}}, kind="timer")
    f = _facts(store, ready)
    _common(f, "followup")
    assert f["origin"]["kind"] == "finished" and f["what"] == "The export finished"
    proof = store.insert_inbox_event(OWNER_THREAD, "timer", "followup:10", "timer", "Approved: the courier page",
                                     {"followup_id": 10, "proof": {"id": "p1", "caption": "Courier page",
                                                                   "from": {"name": "docs session"}}}, kind="timer")
    f = _facts(store, proof)
    _common(f, "proof")
    assert f["who"] == {"name": "docs session"}
    goal = store.insert_inbox_event(OWNER_THREAD, "goal", "goal:1:7", "goal", "Club app: a step",
                                    {"origin": "goal", "goal_id": 1, "request_id": 7, "what": "a step",
                                     "timer": {"kind": "goal", "timer_id": 4}}, kind="goal")
    f = _facts(store, goal)
    _common(f, "goal")
    assert f["origin"]["kind"] == "goal" and f["origin"]["timer"] == {"kind": "goal", "timer_id": 4}
    assert f["what"] == "a step"
    sess = store.insert_inbox_event("session:s1", "session", "proof:t1", "session", "a proof went out",
                                    {"session_event": {"what": "proof", "origin": {"session_id": "s1",
                                                                                   "name": "docs session"}}},
                                    kind="session")
    f = _facts(store, sess)
    _common(f, "session")
    assert f["origin"]["session_id"] == "s1" and f["who"] == {"name": "docs session"} and f["what"] == "proof"


def test_facts_a_producer_built_are_kept_and_the_callers_meta_is_left_alone(store):
    meta = {"event_type": "feed", "source": "mail", "items": [MAIL], eventfacts.KEY: {"items": {KEY: {"x": 1}}}}
    eid = store.insert_inbox_event(OWNER_THREAD, "feeds", "feed:mail:y", "external", "New mail items", meta,
                                   kind="external")
    assert meta[eventfacts.KEY] == {"items": {KEY: {"x": 1}}}
    f = _facts(store, eid)
    _common(f, "feeds")
    assert f["items"] == {KEY: {"x": 1}}


def test_a_builder_that_fails_still_leaves_the_common_shape(store, monkeypatch):
    def boom(store, a):
        raise RuntimeError("no")
    monkeypatch.setitem(eventfacts.BUILDERS, "message", boom)
    eid = store.insert_inbox_event("c1", "tg", "e1", "telegram", "hello there\nsecond line", {})
    f = _facts(store, eid)
    _common(f, "message")
    assert f["what"] == "hello there"


def test_facts_hold_only_the_opening_of_content(store):
    long = "word " * 2000
    eid = store.insert_inbox_event("c1", "tg", "e1", "telegram", long, {})
    f = _facts(store, eid)
    assert len(f["says"]) <= eventfacts.SAYS_MAX + 1 and len(json.dumps(f)) < 1500


# -- the watcher builds each item's full facts before it writes the event -------------------------------------

class _Gateway:
    def __init__(self, store):
        self.store, self.events = store, []

    def _ensure_inbox(self):
        return self

    def submit(self, chat_id, source, source_event_id, mode, body, meta, kind="message"):
        eid = self.store.insert_inbox_event(chat_id, source, source_event_id, mode, body, meta, kind=kind)
        self.events.append(eid)
        return "queued"

    async def send(self, *a, **kw):
        pass


def _watch(store, monkeypatch):
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv("GATE_FEEDS", "1")
    monkeypatch.setenv("FEEDS_OFF", "")
    gw = _Gateway(store)

    class M:
        pass
    m = M()
    m.store, m.send_fn = store, gw.send
    return m, gw


def test_the_watchers_event_carries_each_items_full_facts(store, monkeypatch):
    m, gw = _watch(store, monkeypatch)
    reads = []

    async def read(source, item):
        reads.append(item["key"])
        return BODY if item["key"] == KEY else ""
    monkeypatch.setattr(sg, "read_content", read)
    try:
        assert asyncio.run(feeds.submit(m, "mail", [dict(MAIL)], origin={"timer_id": 3})) == 1
    finally:
        settings.bind(None)
        settings.invalidate()
    (eid,) = gw.events
    f = _facts(store, eid)
    _common(f, "feeds")
    assert f["origin"] == {"kind": "timer", "timer_id": 3, "source": "mail"}
    item = f["items"][KEY]
    assert item == sg.item_facts(store, "mail", MAIL, ref=sg.item_key("mail", MAIL), content=BODY)
    assert item["from"] == "Dana Reyes" and item["who_they_are"] == "runs the partner desk at the client firm"
    assert item["says"].startswith("Could you pull") and item["asks_owner_directly"] is True
    assert reads == [KEY]


def test_a_content_read_that_fails_or_hangs_leaves_no_says_from_the_body(store, monkeypatch):
    m, gw = _watch(store, monkeypatch)

    async def slow(source, item):
        await asyncio.sleep(5)
        return BODY
    monkeypatch.setattr(sg, "read_content", slow)
    monkeypatch.setattr(sg, "CONTENT_TIMEOUT_S", 0.05)
    try:
        asyncio.run(feeds.submit(m, "mail", [dict(MAIL)]))
    finally:
        settings.bind(None)
        settings.invalidate()
    item = _facts(store, gw.events[0])["items"][KEY]
    assert item == sg.item_facts(store, "mail", MAIL, ref=sg.item_key("mail", MAIL), content="")
    assert "prospects" not in item["says"]


def test_reads_are_capped_as_the_deciding_step_capped_them(store, monkeypatch):
    reads = []

    async def read(source, item):
        reads.append(item["key"])
        return ""
    items = [{"key": f"srv:m-{i}", "title": f"Note {i}", "detail": "a@example.org"} for i in range(8)]
    out = asyncio.run(eventfacts.arriving_items(store, "mail", items, content=read))
    assert len(out) == 8 and len(reads) == sg.MAX_CONTENT_READS


# -- the deciding step reads the facts from the event ---------------------------------------------------------

def _manager(tmp_path, monkeypatch):
    from tests import test_arrive
    return test_arrive._manager(tmp_path, monkeypatch)


@pytest.fixture
def world(monkeypatch):
    """The same world the one decision's own tests run in (tests/test_arrive.py)."""
    from inkbox_claude.gate import lookahead, notify, prepare

    async def none(now):
        return {}
    monkeypatch.setattr(lookahead, "gather", none)
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("GATE_PREPARE", "1")
    monkeypatch.setattr("inkbox_claude.gate.goalbeat.triage_goals", lambda store: [])
    monkeypatch.setattr(prepare, "work_capabilities", lambda systems=None: {
        "file_worker": False, "agent": False, "repo_agent": False, "assignment": False, "discussion": False})
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def test_the_decision_makes_no_content_read_when_the_event_carries_facts(tmp_path, monkeypatch, world):
    m, _ = _manager(tmp_path, monkeypatch)
    ref = sg.item_key("mail", MAIL)
    facts = {KEY: sg.item_facts(m.store, "mail", MAIL, ref=ref, content=BODY)}
    reads = []

    async def read(source, item):
        reads.append(item["key"])
        return "this should never be read"
    model = Model(answer([decision(KEY, "nothing")]))
    got = asyncio.run(arrive.decide(m, "mail", [dict(MAIL)], model=model, content=read, facts=facts))
    assert reads == [] and got[0]["facts"] == facts[KEY]
    prompt = json.loads(model.calls[0][1].split("\n\n", 2)[1])
    assert prompt["items"][0]["facts"] == facts[KEY]


def test_the_feed_event_hands_its_facts_to_the_one_decision(tmp_path, monkeypatch, world):
    m, _ = _manager(tmp_path, monkeypatch)
    seen = []

    async def handle(manager, source, items, *, origin=None, facts=None, **kw):
        seen.append(facts)
        return {"outcomes": {}, "cards": []}
    monkeypatch.setattr(arrive, "handle", handle)
    given = {KEY: {"key": f"mail:{KEY}", "from": "Dana Reyes"}}
    event = {"meta_json": json.dumps({"event_type": "feed", "source": "mail", "items": [MAIL], "more_count": 0,
                                      eventfacts.KEY: {"kind": "feeds", "items": given}})}
    asyncio.run(m.handle_feed_event(event))
    assert seen == [given]


def test_an_event_written_before_facts_is_still_decided_with_facts_built_on_pickup(tmp_path, monkeypatch, world,
                                                                                    caplog):
    m, _ = _manager(tmp_path, monkeypatch)
    reads = []

    async def read(source, item):
        reads.append(item["key"])
        return BODY
    monkeypatch.setattr(sg, "read_content", read)
    model = Model(answer([decision(KEY, "nothing", why="nothing for him")]))
    monkeypatch.setattr("inkbox_claude.gate.prepare.ask_model", model)
    event = {"meta_json": json.dumps({"event_type": "feed", "source": "mail", "items": [MAIL], "more_count": 0,
                                      "origin": {"kind": "timer", "timer_id": 3, "source": "mail"}})}
    with caplog.at_level("INFO"):
        asyncio.run(m.handle_feed_event(event))
    assert reads == [KEY] and len(model.calls) == 1
    prompt = json.loads(model.calls[0][1].split("\n\n", 2)[1])
    assert prompt["items"][0]["facts"]["says"].startswith("Could you pull")
    assert any("built on pickup" in r.getMessage() for r in caplog.records)


# -- no event can be added without facts -----------------------------------------------------------------------

def test_events_are_written_in_one_place_and_that_place_attaches_facts():
    """A new producer that writes inbox_events another way, or an insert method that stops attaching facts, fails
    here."""
    writers = []
    for path in sorted((ROOT / "inkbox_claude").rglob("*.py")):
        text = path.read_text()
        for m in re.finditer(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+inbox_events\b", text, re.I):
            writers.append((path.relative_to(ROOT).as_posix(), text[:m.start()].count("\n") + 1))
    assert [w[0] for w in writers] == ["inkbox_claude/gate/store.py"], writers
    tree = ast.parse((ROOT / "inkbox_claude/gate/store.py").read_text())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "insert_inbox_event")
    assert fn.lineno <= writers[0][1] <= fn.end_lineno
    calls = [ast.unparse(c.func) for c in ast.walk(fn) if isinstance(c, ast.Call)]
    assert "eventfacts.attach" in calls
    # The facts are attached before the row is written, and the row is written with them.
    src = ast.unparse(fn)
    assert src.index("eventfacts.attach") < src.index("INSERT INTO inbox_events")


def test_every_event_a_producer_writes_has_facts(tmp_path):
    s = Store(str(tmp_path / "all.db"))
    for i, (kind, meta) in enumerate([("message", {}), ("timer", {"schedule_id": 1}), ("goal", {"goal_id": 1}),
                                      ("external", {"event_type": "feed", "source": "mail"}),
                                      ("session", {"session_event": {"what": "x"}}), ("brand-new-kind", {})]):
        s.insert_inbox_event("c", "src", f"e{i}", "m", "body", meta, kind=kind)
    rows = s._db.execute("SELECT kind, meta_json FROM inbox_events").fetchall()
    assert len(rows) == 6
    for r in rows:
        f = json.loads(r["meta_json"]).get(eventfacts.KEY)
        assert f and set(eventfacts.COMMON) <= set(f), (r["kind"], f)
    s._db.close()
