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
    assert _route(NEWS_FACTS, Jev(0.5))["route"] == "suggested"         # at the bar: suggested
    assert _route(NEWS_FACTS, Jev(0.49))["route"] == "ignore"
    monkeypatch.setenv("ARRIVE_SUGGEST_BAR", "0.3")
    settings.invalidate()
    r = _route(NEWS_FACTS, Jev(0.4))
    assert r["route"] == "suggested" and r["bar"] == 0.3
    assert _route(NEWS_FACTS, Jev(0.2))["route"] == "ignore"


def test_the_switch_turns_the_step_off(monkeypatch):
    monkeypatch.setenv("ARRIVE_JEV", "0")
    settings.invalidate()
    jev = Jev(0.0)
    r = _route(NEWS_FACTS, jev)
    assert (r["route"], r["by"]) == ("suggested", "default") and jev.calls == []


def test_a_direct_ask_is_never_ignored():
    r = _route(ASK_FACTS, Jev(0.1))
    assert r["route"] == "suggested" and r["p"] == 0.1 and r["floor"] == "asks_owner_directly"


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
    assert stored["p"] == 0.04 and stored["bar"] == 0.5 and stored["route"] == "ignore"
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
    names, _ = arrive.hints_for(facts)
    assert "same_organization" not in names and "unknown_sender" in names


def test_another_company_is_an_unknown_sender_as_today(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = _org_facts(m, monkeypatch, "pat@globex-supply.example")
    assert facts["same_organization"] is False
    names, _ = arrive.hints_for(facts)
    assert "unknown_sender" in names and "same_organization" not in names


def test_a_source_that_is_not_mail_is_never_the_same_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    assert _org_facts(m, monkeypatch, "pat@acmewidgets.example", source="calendar")["same_organization"] is False
    assert sg.same_organization("telegram", _org_item("pat@acmewidgets.example")) is False


def test_an_unreadable_mailbox_is_not_the_same_organization(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    assert _org_facts(m, monkeypatch, "pat@acmewidgets.example", mailbox="")["same_organization"] is False


def test_an_event_written_before_the_fact_reads_as_it_always_did():
    old = {k: v for k, v in NEWS_FACTS.items() if k != "same_organization"}
    assert "same_organization" not in old
    names, lines = arrive.hints_for(old)
    assert "unknown_sender" in names and "same_organization" not in names
    assert arrive.hints_for({**old, "same_organization": False}) == (names, lines)


def test_the_stored_decision_lists_the_organization_hint(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = {**NEWS_FACTS, "from": "Pat Lee", "same_organization": True}
    _handle(m, [NEWS], Model(answer([])), Jev(0.1), {NEWS_KEY: facts})
    stored = _recorded(m)[sg.item_key("mail", NEWS)]["decision"]["route"]
    assert "same_organization" in stored["hints"] and "unknown_sender" not in stored["hints"]
    assert stored["route"] == "ignore" and stored["p"] == 0.1
