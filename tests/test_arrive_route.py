"""Ignore or suggested, before the one decision on arriving items (gate/arrive.py route_item): one Jev probability
question per item, asked from the facts its event carries, with hints stated by code. Jev is a stub; a real manager
on a throwaway store, a recording channel and a stub decision model. Fictional names and data only."""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude.gate import arrive, settings
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision, prompt_keys
from tests.test_arrive import KEY, MAIL, NEWS, WORK, _body, _manager, _recorded, _world  # noqa: F401

OWNER = "Sam"
NEWS_KEY = NEWS["key"]

ASK_FACTS = {"key": f"mail:{KEY}", "source": "mail", "from": "Dana Reyes",
             "who_they_are": "runs the partner desk at the client firm", "when": "Wed, 16 Dec 2026 16:55:00 -0500",
             "subject": "Next prospect batches",
             "says": "Hi Sam, could you pull two more batches of prospects by Friday, split by sector?",
             "asks_owner_directly": True, "deadline": "by Friday", "reading": ""}
NEWS_FACTS = {"key": f"mail:{NEWS_KEY}", "source": "mail", "from": "Noreply", "who_they_are": "",
              "when": "Wed, 16 Dec 2026 16:40:00 -0500", "subject": "This week in widgets",
              "says": "Our weekly newsletter: five new widgets. Unsubscribe or manage preferences.",
              "asks_owner_directly": False, "deadline": "", "reading": ""}


class Jev:
    """A stub Jev: answers each question with p(facts) (a number, or an exception to raise); keeps what it was given."""

    def __init__(self, p):
        self.p = p
        self.calls = []

    async def __call__(self, state, question):
        self.calls.append((state, question))
        got = self.p(state) if callable(self.p) else self.p
        if isinstance(got, Exception):
            raise got
        return got


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    monkeypatch.setattr(arrive, "_OWNER_FIRST", OWNER)
    monkeypatch.delenv("ARRIVE_JEV", raising=False)
    monkeypatch.delenv("ARRIVE_SUGGEST_BAR", raising=False)
    settings.invalidate()
    yield
    settings.invalidate()


def _route(facts, jev):
    return asyncio.run(arrive.route_item(facts, jev=jev))


def _handle(m, items, model, jev, facts):
    return asyncio.run(arrive.handle(m, "mail", [dict(i) for i in items], model=model, content=_body,
                                     origin={"kind": "timer", "timer_id": 7, "source": "mail"}, facts=facts, jev=jev))


# -- the hints ---------------------------------------------------------------------------------------------------

def test_an_email_addressed_to_him_with_a_task_carries_those_hints_and_is_suggested():
    names, lines = arrive.hints_for(ASK_FACTS)
    assert {"addressed_to_owner", "has_task", "asks_specific", "known_sender"} <= set(names)
    assert "broadcast" not in names and "unknown_sender" not in names
    jev = Jev(0.93)
    r = _route(ASK_FACTS, jev)
    assert (r["route"], r["by"], r["p"]) == ("suggested", "jev", 0.93)
    state, question = jev.calls[0]
    assert state["hints"] == lines and "runs the partner desk" in " ".join(state["hints"])
    # His guidance is the question's weighting.
    assert any("nearly always yes" in x for x in question["count_as_yes"])
    assert any("asks something specific of him" in x for x in question["count_as_yes"])


def test_an_item_asking_something_specific_of_him_is_suggested():
    facts = {**ASK_FACTS, "who_they_are": "", "says": "Could you send the signed form back today?", "subject": "Form"}
    names, _ = arrive.hints_for(facts)
    assert "asks_specific" in names
    r = _route(facts, Jev(0.81))
    assert r["route"] == "suggested" and r["by"] == "jev"


def test_a_telegram_line_that_names_him_and_asks_is_a_specific_ask_even_without_the_fact():
    facts = {"key": "telegram:t-1", "source": "telegram", "from": "Lee Park", "who_they_are": "", "when": "",
             "subject": "", "says": "Sam, send me the deck when you land", "asks_owner_directly": False,
             "deadline": "", "reading": ""}
    names, lines = arrive.hints_for(facts)
    assert {"addressed_to_owner", "asks_specific"} <= set(names)
    assert "unknown_sender" not in names            # chat senders are not looked up by mail address
    banter = {**facts, "says": "haha that game last night"}
    assert arrive.hints_for(banter)[0] == ["chat_remark"]


def test_a_newsletter_carries_the_broadcast_hint():
    names, _ = arrive.hints_for(NEWS_FACTS)
    assert "broadcast" in names and "addressed_to_owner" not in names and "asks_specific" not in names


def test_the_hints_and_state_hold_nothing_beyond_the_facts(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    tail = "The vault combination is in the blue folder on the third shelf."
    body = "Hi Sam, could you pull two more batches by Friday? " + "More context here. " * 30 + tail
    facts = sg.item_facts(m.store, "mail", MAIL, ref=sg.item_key("mail", MAIL), content=body)
    assert tail not in json.dumps(facts)            # the facts hold only the opening
    names, lines = arrive.hints_for(facts)
    state = arrive.jev_state(facts, lines)
    sent = json.dumps(state)
    assert tail not in sent and "blue folder" not in sent
    assert set(state["item"]) <= set(arrive.SENT_FACTS)
    for k, v in state["item"].items():
        assert v == facts[k]
    # Every hint sentence is fixed words plus values the facts hold.
    for line in lines:
        assert "batches" not in line and "context" not in line


def test_credentials_in_the_facts_are_masked_before_jev_sees_them():
    jev = Jev(0.7)
    _route({**ASK_FACTS, "says": "Hi Sam, the key is sk-ant-api03-" + "A" * 40 + " can you rotate it?"}, jev)
    assert "A" * 40 not in json.dumps(jev.calls[0][0])


# -- failures, the bar and the switch ----------------------------------------------------------------------------

@pytest.mark.parametrize("p", [RuntimeError("boom"), 1.7, "not a number"])
def test_a_failed_judgment_is_suggested_by_default(p, caplog):
    r = _route(NEWS_FACTS, Jev(p))
    assert (r["route"], r["by"], r["p"]) == ("suggested", "default", None)
    assert any(rec.levelname == "WARNING" and "suggested by default" in rec.getMessage() for rec in caplog.records)


def test_a_judgment_past_its_time_is_suggested_by_default(monkeypatch):
    monkeypatch.setattr(arrive, "JEV_TIMEOUT_S", 0.01)

    async def slow(state, question):
        await asyncio.sleep(1)
        return 0.0
    r = _route(NEWS_FACTS, slow)
    assert (r["route"], r["by"]) == ("suggested", "default")


def test_no_key_is_suggested_by_default(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    r = _route(NEWS_FACTS, None)
    assert (r["route"], r["by"]) == ("suggested", "default")


def test_the_bar_is_a_setting(monkeypatch):
    assert _route(NEWS_FACTS, Jev(0.3))["route"] == "suggested"         # at the default bar: suggested
    assert _route(NEWS_FACTS, Jev(0.29))["route"] == "ignore"
    monkeypatch.setenv("ARRIVE_SUGGEST_BAR", "0.5")
    settings.invalidate()
    r = _route(NEWS_FACTS, Jev(0.5))
    assert r["route"] == "suggested" and r["bar"] == 0.5
    assert _route(NEWS_FACTS, Jev(0.4))["route"] == "ignore"


def test_the_switch_turns_the_step_off(monkeypatch):
    monkeypatch.setenv("ARRIVE_JEV", "0")
    settings.invalidate()
    jev = Jev(0.0)
    r = _route(NEWS_FACTS, jev)
    assert (r["route"], r["by"]) == ("suggested", "default") and jev.calls == []


def test_a_direct_ask_is_never_ignored():
    r = _route({**ASK_FACTS, "who_they_are": ""}, Jev(0.1))
    assert r["route"] == "suggested" and r["p"] == 0.1 and r["floor"] == "asks_owner_directly" and r["by"] == "floor"


def test_facts_that_may_concern_patient_information_are_not_sent():
    jev = Jev(0.0)
    r = _route({**NEWS_FACTS, "says": "The patient chart for tomorrow is attached."}, jev)
    assert (r["route"], r["by"]) == ("suggested", "default") and jev.calls == []


# -- wired in front of the decision ------------------------------------------------------------------------------

def test_a_newsletter_is_ignored_recorded_as_nothing_with_its_judgment_and_makes_no_claude_call(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(NEWS_KEY, "card", offer=WORK)]))
    out = _handle(m, [NEWS], model, Jev(0.04), {NEWS_KEY: NEWS_FACTS})
    assert model.calls == []
    ref = sg.item_key("mail", NEWS)
    assert out["outcomes"] == {ref: "nothing"} and out["cards"] == []
    rec = _recorded(m)[ref]
    assert rec["outcome"] == "nothing" and rec["todo_id"] is None and rec["card_request_id"] is None
    stored = rec["decision"]["route"]
    # The four things a later tuning step compares with what he did: the hints, Jev's p, the bar, the route.
    assert stored["hints"] and "broadcast" in stored["hints"]
    assert stored["p"] == 0.04 and stored["bar"] == 0.3 and stored["route"] == "ignore"
    assert [c for c in channel.sent if c[3].get("ask_request_id")] == []


def test_a_mixed_batch_sends_only_the_suggested_item_to_the_decision(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, "card", offer=WORK, todo="owner", direct=True, why="Dana asks him")]))
    jev = Jev(lambda state: 0.92 if "Dana" in json.dumps(state) else 0.03)
    out = _handle(m, [MAIL, NEWS], model, jev, {KEY: ASK_FACTS, NEWS_KEY: NEWS_FACTS})
    assert len(jev.calls) == 2
    assert len(model.calls) == 1 and prompt_keys(model.calls[0][1]) == [KEY]
    rec = _recorded(m)
    asked, news = rec[sg.item_key("mail", MAIL)], rec[sg.item_key("mail", NEWS)]
    assert asked["outcome"] == "card" and len(out["cards"]) == 1
    assert asked["decision"]["route"]["p"] == 0.92 and asked["decision"]["route"]["route"] == "suggested"
    assert set(asked["decision"]["route"]) >= {"hints", "p", "bar", "route"}
    assert news["outcome"] == "nothing" and news["decision"]["route"]["p"] == 0.03


def test_a_suggested_item_the_decision_calls_nothing_keeps_jevs_p_beside_it(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(NEWS_KEY, "nothing", why="a newsletter")]))
    _handle(m, [NEWS], model, Jev(0.6), {NEWS_KEY: NEWS_FACTS})
    rec = _recorded(m)[sg.item_key("mail", NEWS)]
    assert len(model.calls) == 1
    assert rec["outcome"] == "nothing" and rec["decision"]["route"]["p"] == 0.6
    assert rec["decision"]["route"]["route"] == "suggested"


def test_a_batch_of_only_ignored_items_makes_no_claude_call(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    other = {**NEWS, "key": "work-mail-server:m-78", "title": "Your receipt"}
    model = Model(answer([]))
    out = _handle(m, [NEWS, other], model, Jev(0.02),
                  {NEWS_KEY: NEWS_FACTS, other["key"]: {**NEWS_FACTS, "subject": "Your receipt"}})
    assert model.calls == []
    assert set(out["outcomes"].values()) == {"nothing"} and len(out["outcomes"]) == 2


def test_a_failed_judgment_sends_the_item_on_to_the_decision(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(NEWS_KEY, "nothing", why="a newsletter")]))
    _handle(m, [NEWS], model, Jev(RuntimeError("down")), {NEWS_KEY: NEWS_FACTS})
    assert len(model.calls) == 1
    assert _recorded(m)[sg.item_key("mail", NEWS)]["decision"]["route"]["by"] == "default"


# -- the dry run -------------------------------------------------------------------------------------------------

def test_the_dry_run_shows_each_verdict_and_records_nothing(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    jev = Jev(lambda state: 0.9 if "Dana" in json.dumps(state) else 0.05)
    rows = asyncio.run(arrive.route_preview(m.store, "mail", [MAIL, NEWS], content=_body, jev=jev))
    by_key = {r["key"]: r for r in rows}
    assert by_key[KEY]["route"] == "suggested" and by_key[KEY]["p"] == 0.9
    assert by_key[NEWS_KEY]["route"] == "ignore" and by_key[NEWS_KEY]["p"] == 0.05
    for r in rows:
        assert {"facts", "route", "p", "why", "hints", "hint_lines", "by", "bar"} <= set(r)
    assert "two more batches" in by_key[KEY]["facts"]["says"]
    assert sg.arrivals(m.store, 50) == []           # nothing claimed or recorded
    assert [c for c in channel.sent] == []          # nothing sent


# -- the sender's organization (suggestions.same_organization) ---------------------------------------------------

PUBLIC = "gmail" + ".com"          # a public mail provider (kept apart so no line reads as an address)


def _org_item(sender: str) -> dict:
    return {"key": "box-server:m-9", "title": "Numbers for the review", "when": "Wed, 16 Dec 2026 10:00:00 -0500",
            "detail": f"Pat Lee <{sender}>"}


def _org_facts(m, monkeypatch, sender, mailbox="sam@acmewidgets.example", own=(), source="mail"):
    monkeypatch.setattr(sg, "_mail_account", lambda server: mailbox if server == "box-server" else "")
    monkeypatch.setattr(sg, "_own_domains", lambda: set(own))
    item = _org_item(sender)
    return sg.item_facts(m.store, source, item, ref=sg.item_key(source, item), content="Hi Sam, could you check these?")


def test_a_sender_on_the_mailbox_domain_is_his_own_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = _org_facts(m, monkeypatch, "pat@mail.acmewidgets.example")
    assert facts["same_organization"] is True
    assert "pat@" not in json.dumps(facts)                  # the boolean only, never the address
    names, lines = arrive.hints_for(facts)
    assert "same_organization" in names and "unknown_sender" not in names
    assert "The sender is in his own organization." in lines


def test_one_of_his_own_organization_domains_counts_too(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = _org_facts(m, monkeypatch, "pat@northwind.example", mailbox=f"sam@{PUBLIC}", own={"northwind.example"})
    assert facts["same_organization"] is True


def test_his_own_domains_come_from_the_accounts_already_named(monkeypatch):
    from inkbox_claude.gate import feeds, scopes
    monkeypatch.setattr(scopes, "OWNER_ACCOUNT", f"sam@{PUBLIC}")
    monkeypatch.setattr(scopes, "ORG_ACCOUNT", "ops@northwind.example")
    monkeypatch.setattr(feeds, "work_account", lambda: "sam@contoso-labs.example")
    assert sg._own_domains() == {"northwind.example", "contoso-labs.example"}


def test_a_public_mail_provider_is_never_an_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = _org_facts(m, monkeypatch, f"pat@{PUBLIC}", mailbox=f"sam@{PUBLIC}", own={PUBLIC})
    assert facts["same_organization"] is False
    names, _ = arrive.hints_for({**facts, "memory_facts": 0})
    assert "same_organization" not in names and "unknown_sender" in names


def test_another_company_is_an_unknown_sender_as_today(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = _org_facts(m, monkeypatch, "pat@globex-supply.example")
    assert facts["same_organization"] is False
    names, _ = arrive.hints_for({**facts, "memory_facts": 1})
    assert "unknown_sender" in names and "same_organization" not in names


def test_a_source_that_is_not_mail_is_never_the_same_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    assert _org_facts(m, monkeypatch, "pat@acmewidgets.example", source="calendar")["same_organization"] is False
    assert sg.same_organization("telegram", _org_item("pat@acmewidgets.example")) is False


def test_an_unreadable_mailbox_is_not_the_same_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    assert _org_facts(m, monkeypatch, "pat@acmewidgets.example", mailbox="")["same_organization"] is False


def test_an_event_written_before_these_facts_says_nothing_about_who_the_sender_is():
    # No same_organization and no memory_facts: neither hint comes from the graph, and unknown_sender is never
    # given on the strength of a missing number. A sender in his people records is still known_sender.
    old = {k: v for k, v in NEWS_FACTS.items() if k not in ("same_organization", "memory_facts")}
    names, lines = arrive.hints_for(old)
    assert not {"unknown_sender", "known_sender", "same_organization"} & set(names)
    assert arrive.hints_for({**old, "same_organization": False}) == (names, lines)
    assert "known_sender" in arrive.hints_for({**old, "who_they_are": "his landlord"})[0]


def test_the_stored_decision_lists_the_organization_hint(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = {**NEWS_FACTS, "from": "Pat Lee", "same_organization": True}
    _handle(m, [NEWS], Model(answer([])), Jev(0.1), {NEWS_KEY: facts})
    stored = _recorded(m)[sg.item_key("mail", NEWS)]["decision"]["route"]
    assert "same_organization" in stored["hints"] and "unknown_sender" not in stored["hints"]
    assert stored["route"] == "ignore" and stored["p"] == 0.1


# -- who the sender is, from the memory graph (suggestions.memory_counts) ------------------------------------------

class Graph:
    """A stub of the console's graph search (console.memgraph.search): results by name, or an exception, or a delay."""

    def __init__(self, results=None, error=None, delay=0.0):
        self.results, self.error, self.delay, self.asked = results or [], error, delay, []

    def __call__(self, q, limit=8):
        import time
        self.asked.append(q)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return {"results": [dict(r) for r in self.results]}


def _graph(monkeypatch, graph):
    from inkbox_claude.console import memgraph
    monkeypatch.setattr(memgraph, "available", lambda: True)
    monkeypatch.setattr(memgraph, "search", graph)
    return graph


SENDER = {"key": "box-server:m-12", "title": "Thursday", "when": "", "detail": "Rowan Hale <rowan@globex-supply.example>"}


def _counted(m, item=SENDER, source="mail"):
    counts = asyncio.run(sg.memory_counts(m.store, source, [item]))
    facts = sg.item_facts(m.store, source, item, ref=sg.item_key(source, item), content="Hi Sam, see you Thursday.",
                          memory_facts=counts.get(item["key"]))
    return counts, facts


def test_a_sender_the_graph_knows_well_is_known(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    _graph(monkeypatch, Graph([{"id": "n1", "name": "Rowan Hale", "facts": 40, "type": "person"}]))
    counts, facts = _counted(m)
    assert facts["memory_facts"] == 40
    assert "Rowan" not in json.dumps({k: v for k, v in facts.items() if k not in ("from", "says")})
    names, lines = arrive.hints_for(facts)
    assert "known_sender" in names and "unknown_sender" not in names
    assert "The sender is someone he already has a history with." in lines
    assert not any("40" in x for x in lines)


def test_a_sender_the_graph_barely_knows_and_no_record_is_unknown(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    _graph(monkeypatch, Graph([{"id": "n1", "name": "Rowan Hale", "facts": 2}]))
    _, facts = _counted(m)
    names, _ = arrive.hints_for(facts)
    assert facts["memory_facts"] == 2 and "unknown_sender" in names and "known_sender" not in names
    # The same sender in his own organization is not a stranger.
    assert "unknown_sender" not in arrive.hints_for({**facts, "same_organization": True})[0]


def test_a_sender_between_the_bars_gets_neither_hint(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    _graph(monkeypatch, Graph([{"id": "n1", "name": "Rowan Hale", "facts": 5}]))
    _, facts = _counted(m)
    names, _ = arrive.hints_for(facts)
    assert facts["memory_facts"] == 5 and not {"known_sender", "unknown_sender"} & set(names)


@pytest.mark.parametrize("graph", [Graph(error=RuntimeError("down")), Graph(delay=0.5)])
def test_a_graph_that_fails_or_is_slow_gives_no_count_and_neither_hint(tmp_path, monkeypatch, graph):
    m, _ = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(sg, "MEMORY_LOOKUP_S", 0.05)
    _graph(monkeypatch, graph)
    counts, facts = _counted(m)
    assert counts == {} and "memory_facts" not in facts
    assert not {"known_sender", "unknown_sender"} & set(arrive.hints_for(facts)[0])


def test_no_graph_configured_gives_no_count(tmp_path, monkeypatch):
    from inkbox_claude.console import memgraph
    m, _ = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(memgraph, "available", lambda: False)
    counts, facts = _counted(m)
    assert counts == {} and "memory_facts" not in facts


def test_the_name_must_match_whole_ignoring_case(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    _graph(monkeypatch, Graph([{"id": "n1", "name": "Rowan Hale Jr", "facts": 90},
                               {"id": "n2", "name": "rowan  HALE", "facts": 33}]))
    assert _counted(m)[1]["memory_facts"] == 33
    _graph(monkeypatch, Graph([{"id": "n1", "name": "Rowan Hale Jr", "facts": 90}]))
    assert _counted(m)[1]["memory_facts"] == 0


def test_no_lookup_without_a_person_name(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    graph = _graph(monkeypatch, Graph([{"id": "n1", "name": "Noreply", "facts": 50}]))
    bare = {**SENDER, "detail": "orders@globex-supply.example"}
    robot = {**SENDER, "detail": "Globex <noreply@globex-supply.example>"}
    counts = asyncio.run(sg.memory_counts(m.store, "mail", [bare, robot]))
    assert counts == {} and graph.asked == []
    assert asyncio.run(sg.memory_counts(m.store, "calendar", [SENDER])) == {} and graph.asked == []


def test_lookups_for_a_batch_run_together(tmp_path, monkeypatch):
    import time
    m, _ = _manager(tmp_path, monkeypatch)
    _graph(monkeypatch, Graph([], delay=0.3))
    items = [{**SENDER, "key": f"box-server:m-{i}", "detail": f"Person {chr(65 + i)} <p{i}@globex-supply.example>"}
             for i in range(5)]
    start = time.monotonic()
    counts = asyncio.run(sg.memory_counts(m.store, "mail", items))
    assert time.monotonic() - start < 1.2 and set(counts.values()) == {0}


def test_the_known_bar_is_a_setting(monkeypatch):
    facts = {**NEWS_FACTS, "from": "Rowan Hale", "memory_facts": 12}
    assert "known_sender" in arrive.hints_for(facts)[0]
    monkeypatch.setenv("ARRIVE_KNOWN_FACTS", "20")
    settings.invalidate()
    assert "known_sender" not in arrive.hints_for(facts)[0]
    assert "known_sender" in arrive.hints_for({**facts, "memory_facts": 20})[0]


def test_the_stored_decision_keeps_the_memory_count(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = {**NEWS_FACTS, "from": "Rowan Hale", "memory_facts": 2}
    _handle(m, [NEWS], Model(answer([])), Jev(0.05), {NEWS_KEY: facts})
    stored = _recorded(m)[sg.item_key("mail", NEWS)]["decision"]["route"]
    assert stored["memory_facts"] == 2 and "unknown_sender" in stored["hints"]


def test_the_count_is_not_sent_to_jev():
    jev = Jev(0.7)
    _route({**ASK_FACTS, "memory_facts": 77}, jev)
    assert "77" not in json.dumps(jev.calls[0][0])
