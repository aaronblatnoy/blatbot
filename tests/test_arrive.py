"""One decision per arriving item (gate/arrive.py): one model call per batch decides each item once, with its
content in view; that decision alone says whether the owner gets a card, what it is, and whether a to-do is
recorded. A real manager on a throwaway store, a recording channel and a stub model. Fictional names only."""
from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import arrive, lookahead, notify, notwanted, ownerroute, prepare, settings, todos
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision
from tests.test_owner_channel import OWNER_TG, TG, build

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY = "work-mail-server:m-41"
MAIL = {"key": KEY, "title": "Next prospect batches", "when": "Wed, 16 Dec 2026 16:55:00 -0500",
        "detail": "Dana Reyes <dana@example.org>"}
BODY = ("Could you pull two more batches of prospects for next week, split by sector? "
        "Healthcare first if you can. Thanks.")
NEWS = {"key": "work-mail-server:m-77", "title": "Your grade is posted", "when": "Wed, 16 Dec 2026 16:40:00 -0500",
        "detail": "Course site <noreply@example.org>"}
WORK = {"rests_on": [f"mail:{KEY}"], "from": "Dana Reyes", "asked": "Two more prospect batches, split by sector.",
        "thing": "request", "kind": "work", "title": "Pull the prospect batches for Dana",
        "would_do": "Dana asked for two more prospect batches split by sector; I will pull them for you to check.",
        "task": "Pull two more batches of prospects split by sector, healthcare first, and send them to me.",
        "why_now": "Dana asked today", "needs": "yes", "deadline": "", "more": ""}
TIP = {"kind": "prep", "title": "Prep for the vendor call", "text": "I will pull the vendor notes into one page.",
       "task": "Pull the vendor notes into one page and send them to me.", "why": "a call is coming up"}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    async def none(now):
        return {}
    monkeypatch.setattr(lookahead, "gather", none)
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("GATE_PREPARE", "1")
    # These tests are the decision and its offer cards: work first off (tests/test_ready_card.py has it on).
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    monkeypatch.setattr("inkbox_claude.gate.goalbeat.triage_goals", lambda store: [])
    monkeypatch.setattr(prepare, "work_capabilities", lambda systems=None: {
        "file_worker": False, "agent": False, "repo_agent": False, "assignment": False, "discussion": False})
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def _manager(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    p = m.store.create_person(display="Dana Reyes", note="runs the partner desk at the client firm")
    m.store.add_contact(p["id"], "email", "dana@example.org")
    m.execute = AsyncMock()
    monkeypatch.setattr(todos, "enabled", lambda: True)
    monkeypatch.setattr(todos, "place", lambda conf, **kw: ("Work", "source"))
    return m, channel


async def _body(source, item):
    return BODY if item.get("key") == KEY else ""


def _cards(channel):
    return [c for c in channel.sent if c[3].get("ask_request_id")]


def _recorded(m):
    return {r["key"]: r for r in sg.arrivals(m.store, 50)}


def _run(m, items, model, source="mail", **kw):
    return asyncio.run(arrive.handle(m, source, [dict(i) for i in items], model=model, content=_body,
                                     origin={"kind": "timer", "timer_id": 7, "source": source}, **kw))


def test_an_email_asking_for_work_is_one_call_one_card_one_to_do_and_no_run(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, "card", offer=WORK, todo="owner", direct=True, why="Dana asks him")]))
    out = _run(m, [MAIL], model)
    assert len(model.calls) == 1
    # Its content was in view of the one call.
    assert "two more batches of prospects" in model.calls[0][1]
    cards = _cards(channel)
    assert len(cards) == 1 and (cards[0][0], cards[0][2]) == (TG, "telegram")
    rid = cards[0][3]["ask_request_id"]
    assert out["cards"] == [rid]
    assert cards[0][3]["origin"] == {"kind": "timer", "timer_id": 7, "source": "mail"}
    rec = _recorded(m)[sg.item_key("mail", MAIL)]
    entry = todos.get(m.store, rec["todo_id"])
    assert entry and rid in (entry["card_request_id"], entry["request_id"])     # the to-do is that same card
    assert asyncio.run(todos.forward(m, entry["id"])) in ("own card", "already")
    m.execute.assert_not_called()                  # no run until he says yes
    assert len(_cards(channel)) == 1
    assert rec["outcome"] == "card" and rec["card_request_id"] == rid
    assert len([e for e in todos.entries(m.store, None) if rid in (e["card_request_id"], e["request_id"])]) == 1


def test_an_email_to_prepare_makes_its_prepared_action_and_nothing_else(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, "card", prepare=True, kind="reply", task="Reply to Dana with the batches",
                                   offer=WORK, todo="owner", direct=True)]))
    _run(m, [MAIL], model)
    assert len(model.calls) == 1
    rows = sg._rows(m.store, "SELECT request_id FROM prepared_actions")
    assert len(rows) == 1
    m.execute.assert_awaited_once()               # the one run: the work prepared for his yes
    assert _cards(channel) == [] and sg.recent(m.store) == []     # no offer card beside it
    rec = _recorded(m)[sg.item_key("mail", MAIL)]
    assert rec["outcome"] == "prepared" and rec["card_request_id"] == rows[0]["request_id"]


def test_information_is_kept_with_the_setting_off_and_one_short_card_with_it_on(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(NEWS["key"], "info", why="the grade for the midterm is posted")]))
    _run(m, [NEWS], model)
    assert channel.sent == []
    assert _recorded(m)[sg.item_key("mail", NEWS)]["outcome"] == "kept"
    quiet = [r for r in m.store.outbox_rows() if r.get("status") == notify.QUIET_STATUS] \
        if hasattr(m.store, "outbox_rows") else sg._rows(m.store, "SELECT * FROM outbox WHERE status='quiet'")
    assert quiet

    monkeypatch.setenv("NOTIFY_FEEDS", "1")
    settings.invalidate()
    other = {**NEWS, "key": "work-mail-server:m-78"}
    _run(m, [other], Model(answer([decision(other["key"], "info", why="the class moved rooms")])))
    assert len(channel.sent) == 1 and "the class moved rooms" in telegram.visible(channel.sent[0][1])
    assert _recorded(m)[sg.item_key("mail", other)]["outcome"] == "info"


def _mute_work(m):
    assert sg._ensure(m.store)
    for i in range(3):
        sg._write(m.store, "INSERT INTO suggestions(id, pass_slot, text, task, kind, status, created_at) "
                           "VALUES(?,?,?,?,?,?,?)", (9000 + i, "old", f"Pull list {i}", f"pull {i}", "work",
                                                     "dismissed", __import__("time").time() - 3600))
    assert "work" in sg.avoided_kinds(m.store)


@pytest.mark.parametrize("direct", [False, True])
def test_a_muted_kind_silences_an_item_but_not_a_direct_ask(tmp_path, monkeypatch, direct):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_work(m)
    _run(m, [MAIL], Model(answer([decision(KEY, "card", offer=WORK, direct=direct)])))
    assert len(_cards(channel)) == (1 if direct else 0)
    assert _recorded(m)[sg.item_key("mail", MAIL)]["outcome"] == ("card" if direct else "screened")


@pytest.mark.parametrize("direct", [False, True])
def test_a_not_wanted_family_silences_an_item_but_not_a_direct_ask(tmp_path, monkeypatch, direct):
    m, channel = _manager(tmp_path, monkeypatch)
    notwanted.mark(m.store, source="mail", item={**MAIL, "key": "work-mail-server:m-1"}, origin="suggestion dismissed")
    _run(m, [MAIL], Model(answer([decision(KEY, "card", offer=WORK, direct=direct)])))
    assert len(_cards(channel)) == (1 if direct else 0)
    assert _recorded(m)[sg.item_key("mail", MAIL)]["outcome"] == ("card" if direct else "screened")


def test_a_batch_of_lookups_is_capped_and_prepared_without_cards(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    items = [{"key": f"work-mail-server:m-{i}", "title": f"Vendor note {i}", "detail": f"Vendor {i} <v{i}@example.org>"}
             for i in range(5)]
    words = [("apple", "orchard", "harvest"), ("bridge", "steel", "cable"), ("canal", "barge", "lock"),
             ("dune", "sand", "wind"), ("ember", "forge", "anvil")]
    offers = [dict(TIP, title=f"Prep the {a} call", text=f"I will gather the {a} {b} {c} figures.",
                   task=f"Gather {a} {b} {c} figures into one page", refs=[it["key"]])
              for (a, b, c), it in zip(words, items)]
    model = Model(answer([decision(it["key"], "card", offer=o) for it, o in zip(items, offers)]))
    _run(m, items, model)
    assert len(model.calls) == 1
    cards = _cards(channel)
    # Internal lookups start immediately; the batch limit and once-per-item record still hold.
    assert cards == [] and m.execute.await_count == arrive.MAX_CARDS
    outcomes = [r["outcome"] for r in _recorded(m).values()]
    assert sorted(outcomes) == ["prepared"] * arrive.MAX_CARDS + ["screened"] * (5 - arrive.MAX_CARDS)


def test_a_failed_model_call_gives_the_safe_default(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    reply = {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Re: Next prospect batches",
             "body": "Hi Dana,\n\nThanks, I will pull the two batches split by sector, healthcare first.\n\nBest,\nSam"}
    model = Model(RuntimeError("down"), "not json at all", json.dumps({"response": reply}))
    _run(m, [MAIL, NEWS], model)
    # One repair attempt, then the safe default: for the email asking him, the plain card with its response from
    # the one direct draft (gate/replydraft.py).
    assert len(model.calls) == 3
    cards = _cards(channel)
    assert len(cards) == 1 and "Read the email from Dana Reyes" not in telegram.visible(cards[0][1])  # in its record
    assert "I will pull the two batches split by sector" in telegram.visible(cards[0][1])
    rec = _recorded(m)
    assert rec[sg.item_key("mail", MAIL)]["outcome"] == "card"
    assert rec[sg.item_key("mail", NEWS)]["outcome"] == "nothing"
    assert rec[sg.item_key("mail", MAIL)]["decision"]["default"] is True


def test_every_item_ends_with_exactly_one_recorded_outcome_and_is_decided_once(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    third = {**NEWS, "key": "work-mail-server:m-90", "title": "Newsletter"}
    model = Model(answer([decision(KEY, "card", offer=WORK, direct=True), decision(NEWS["key"], "info", why="noted"),
                          decision(third["key"], "nothing", why="a newsletter")]))
    _run(m, [MAIL, NEWS, third], model)
    rec = _recorded(m)
    assert len(rec) == 3 and all(r["outcome"] for r in rec.values())
    assert {r["outcome"] for r in rec.values()} == {"card", "kept", "nothing"}
    _run(m, [MAIL, NEWS, third], model)            # the same items again: never decided twice
    assert len(model.calls) == 1 and len(_recorded(m)) == 3


def test_nothing_is_ever_sent_to_a_group_chat(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    m.store.set_thread("tg:-100200", "idle", mode="telegram", meta={"group_title": "Vendor desk",
                                                                   "conversation_kind": "group"})
    post = dict(TIP, title="Post the update", text="I will post the update in the group chat for you.",
                task="Post the vendor update in the group chat")
    _run(m, [MAIL], Model(answer([decision(KEY, "card", offer=post, direct=True)])))
    assert {t for t, _, _, _ in channel.sent} == {TG}            # his private chat, never the group
    card = _cards(channel)[0]
    assert "group chat" not in telegram.visible(card[1])          # the direct ask arrives as the plain card
    other = {**NEWS, "key": "work-mail-server:m-91"}
    _run(m, [other], Model(answer([decision(other["key"], "card", offer=post)])))
    assert len(_cards(channel)) == 1
    assert _recorded(m)[sg.item_key("mail", other)]["outcome"] == "screened"


def test_the_daily_sweep_prepares_internal_work_through_its_own_path(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)

    async def ahead(now):
        return {lookahead.BLOCK_CALENDAR: ["in 3h: vendor call"]}

    async def model(system, prompt):
        return json.dumps({"suggestions": [{"rests_on": ["event vendor call"], "from": "", "asked": "",
                                            "thing": "event", "kind": "prep", "title": "Prep for the vendor call",
                                            "would_do": "Your vendor call is in 3h; I will pull the notes.",
                                            "task": "Pull the vendor notes into one page and send them to me.",
                                            "why_now": "in 3h", "needs": "yes", "deadline": "", "more": "",
                                            "plan": ["Read the vendor call notes in the shared Vendors folder",
                                                     "Send you a one-page summary of them here"]}],
                           "quiet_reason": ""})
    out = asyncio.run(sg.run_pass(m, "sweep-test", model=model, ahead=ahead))
    assert out["outcome"] == "sent" and _cards(channel) == []
    m.execute.assert_awaited_once()
    assert out["sent"] == [m.execute.call_args.args[0].id]


# --- no second judgment of an arriving item -------------------------------------------------------------------

def test_the_old_entry_points_are_gone_or_thin_calls_into_the_one_step():
    assert not hasattr(sg, "consider") and not hasattr(sg, "on_items")
    assert not hasattr(todos, "consider") and not hasattr(todos, "on_item")
    tree = ast.parse((ROOT / "inkbox_claude/gate/prepare.py").read_text())
    triage = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "triage")
    calls = {ast.unparse(c.func) for c in ast.walk(triage) if isinstance(c, ast.Call)}
    assert "arrive.decide" in calls and not any("ask_model" in c for c in calls)


def _model_callers():
    """Every function in the arriving-item modules that calls a model."""
    found = set()
    for name in ("arrive", "prepare", "suggestions", "todos", "feeds", "notwanted", "manager", "headsup", "outcomes"):
        path = ROOT / f"inkbox_claude/gate/{name}.py"
        stack = []

        class V(ast.NodeVisitor):
            def visit_FunctionDef(self, n):
                stack.append(n.name)
                self.generic_visit(n)
                stack.pop()
            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Call(self, n):
                f = ast.unparse(n.func)
                if f.rsplit(".", 1)[-1] in ("ask_model", "ask_structured", "query", "_ask"):
                    found.add(f"{name}.{'.'.join(stack)}")
                self.generic_visit(n)
        V().visit(ast.parse(path.read_text()))
    return found


def test_no_second_judgment_of_an_arriving_item_can_be_added_back():
    # The one decision (arrive), the sweep (suggestions.think), the check of a drafted write (prepare.check), the
    # owner's own added lines (todos.classify) and the model wrappers themselves. A new caller fails here: add it
    # only if it is not a judgment on an arriving item.
    assert {c for c in _model_callers() if not c.startswith("manager.")} == {
        "arrive.decide", "prepare.check", "prepare.ask_model", "suggestions.ask_model", "suggestions.think",
        "todos.classify"}
    tree = ast.parse((ROOT / "inkbox_claude/gate/manager.py").read_text())
    handler = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle_feed_event")
    calls = {ast.unparse(c.func) for c in ast.walk(handler) if isinstance(c, ast.Call)}
    assert "arrive.handle" in calls
    assert not {c for c in calls if c.split(".")[-1] in ("execute", "create_request_once", "triage", "consider",
                                                         "on_items", "send_to_approver")}


def test_the_feed_event_goes_through_the_one_decision(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = []

    async def handle(manager, source, items, *, origin=None, **kw):
        seen.append((source, [i["key"] for i in items], origin))
        return {"outcomes": {}, "cards": []}
    monkeypatch.setattr(arrive, "handle", handle)
    event = {"meta_json": json.dumps({"event_type": "feed", "source": "mail", "items": [MAIL], "more_count": 0,
                                      "origin": {"kind": "timer", "timer_id": 3, "source": "mail"}})}
    asyncio.run(m.handle_feed_event(event))
    assert seen == [("mail", [KEY], {"kind": "timer", "timer_id": 3, "source": "mail"})]
    m.execute.assert_not_called()
