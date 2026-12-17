"""A meeting note is work for him only where a next step is his (gate/meetingnotes.py own_steps; the fact
own_next_steps; the rule in gate/arrive.py), and the deal-team application's own chore of filing a recorded
call's note is never an arriving item. Made-up people and notes; the model is a stub."""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude import instance
from inkbox_claude.gate import arrive, feedspecs, meetingnotes, prepare, settings
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision, prompt_body
from tests.test_arrive import _body, _manager, _recorded, _world  # noqa: F401
from tests.test_arrive_floors import NOTE, _meeting_item, _stored

FIRST, FULL = "Sam", "Sam Owner"
NOW = 1_800_000_000.0

OFFER = {"kind": "work", "title": "Send the revised quote", "text": "I will draft the quote you promised Theo.",
         "task": "Draft the revised quote for Theo and send it to me.", "why": "he said he would send it"}


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    monkeypatch.setattr(sg, "_OWNER_FIRST", FIRST)
    monkeypatch.setattr(arrive, "_OWNER_FIRST", FIRST)
    monkeypatch.setattr(instance, "OWNER_NAME", FULL)
    for k in ("ARRIVE_JEV", "ARRIVE_SUGGEST_BAR"):
        monkeypatch.delenv(k, raising=False)
    settings.invalidate()
    yield
    settings.invalidate()


def note(summary, nid="not_Aa11b", title="Supplier sync"):
    return {**NOTE, "note_id": nid, "title": title, "summary": summary}


MINE = ("Quick sync about the quote.\n\n## Next steps\n- Sam: send the revised quote to Theo\n"
        "- Priya books the site visit\n- Theo will confirm the delivery date")
THEIRS = ("Quick sync about the quote.\n\n## Next steps\n- Priya to book the site visit\n"
          "- Confirm the delivery date with the vendor (Theo, Priya)")
UNNAMED = ("Quick sync about the quote.\n\n## Next steps\n- Priya to book the site visit\n"
           "- Send five sample files to Sam\n- Draft the summary memo")


# -- which next-step lines are his ---------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Sam: send the revised quote", "sam - send the revised quote", "Sam – send the revised quote",
    "Sam to send the revised quote", "Sam will send the revised quote", "SAM WILL SEND IT",
    "Sam Owner: send the revised quote", "Sam Owner to send the revised quote",
    "You to confirm the date", "you will confirm the date", "You: confirm the date",
    "Confirm the date (owner: Sam)", "Confirm the date (Owner: Sam Owner)", "Confirm the date with Theo @Sam",
    "@sam please confirm the date",
    "Send the revised quote to the vendor (Sam)", "Send the quote (Sam, Priya)", "Send the quote (Priya & Sam)",
    "Send the quote (Priya and Sam).", "Send the quote (Priya + Sam)  ", "Send the quote (Theo/Sam)",
    "Send the quote (Sam Owner)", "Send the quote (sam)"])
def test_a_line_that_names_him_as_the_one_to_act_is_his(line):
    assert meetingnotes.own_steps([line], FIRST, FULL) == [line]


@pytest.mark.parametrize("line", [
    "Priya to send the revised quote", "Theo will confirm the delivery date", "Priya: ask Sam for the quote",
    "Ask Sam to send the quote", "Priya to send Sam the quote", "Samantha to send the quote", "Sam-Lee to send the quote",
    "Young to send the quote", "Send the quote to you", "Confirm the date (owner: Priya)",
    "Mail theo@sam.example the quote", "Someone to follow up", "Send five sample files to Sam",
    "Send the quote (Priya)", "Send the quote (Priya, Theo)", "Send the quote to Sam.", "Send the quote (Samantha)",
    "Send the quote (Sam) to Priya"])
def test_a_line_for_other_people_or_that_only_mentions_him_is_not(line):
    assert meetingnotes.own_steps([line], FIRST, FULL) == []


@pytest.mark.parametrize("line", [
    "Send the quote (Priya)", "Send the quote (Priya, Theo Brandt)", "Send the quote (Priya & Theo).",
    "Priya: ask Sam", "Priya to book it", "Theo will confirm the date", "Priya - book it", "Confirm (owner: Priya)"])
def test_a_line_that_names_only_other_people_as_the_doers_is_explicitly_someone_elses(line):
    assert meetingnotes.is_someone_elses(line, FIRST, FULL) and not meetingnotes.is_his(line, FIRST, FULL)


@pytest.mark.parametrize("line", [
    "Send five sample files to Sam", "Send the quote (Sam, Priya)", "Draft the memo", "Add to the data room",
    "Send the deck (Friday)", "Send the quote (TBD)", "Someone to follow up", "Send the quote (Sam Okafor)",
    "Send the quote to Priya", "You to confirm"])
def test_a_line_that_names_nobody_or_could_be_his_is_not_explicitly_someone_elses(line):
    assert not meetingnotes.is_someone_elses(line, FIRST, FULL)


def test_his_lines_keep_their_order_and_the_others_are_dropped():
    lines = ["Priya to book it", "Sam to send the quote", "Theo: confirm the date", "You to approve the budget"]
    assert meetingnotes.own_steps(lines, FIRST, FULL) == ["Sam to send the quote", "You to approve the budget"]
    assert meetingnotes.own_steps([], FIRST, FULL) == []


def test_with_no_name_known_only_you_names_him():
    assert meetingnotes.own_steps(["Sam to send it", "You to send it"], "the owner", "the owner") == ["You to send it"]


# -- the fact, on both paths ----------------------------------------------------------------------------------------

def deal_item(summary, nid="n-100"):
    marked = meetingnotes.next_step_lines(summary)
    steps = [t for t, _ in marked]
    return {"key": f"deal_meetings:{nid}:aaaa", "title": "Larkspur call", "when": "2026-12-16T18:00:00Z",
            "subject": "Larkspur call (Project Larkspur)", "gist": "Discussed the quote.",
            "attendees": ["Priya Nand", "Theo Brandt"], "next_steps": steps,
            "next_steps_detail": [d for _, d in marked], "held_at": 1_797_500_000.0}


def deal_facts(m, summary):
    it = deal_item(summary)
    return sg.item_facts(m.store, "deal_meetings", it, ref=sg.item_key("deal_meetings", it))


def stored_facts(m, summary):
    n = note(summary)
    _stored(m, n)
    it = _meeting_item(n)
    return sg.item_facts(m.store, "meetings", it, ref=sg.item_key("meetings", it))


def test_both_paths_carry_the_next_steps_and_the_ones_that_are_his(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    for facts in (deal_facts(m, MINE), stored_facts(m, MINE)):
        assert facts["next_steps"] == ["Sam: send the revised quote to Theo", "Priya books the site visit",
                                       "Theo will confirm the delivery date"]
        assert facts["own_next_steps"] == ["Sam: send the revised quote to Theo"]
        assert facts["unassigned_next_steps"] == ["Priya books the site visit"]      # names nobody as the doer
        assert facts["asks_owner_directly"] is True


def test_a_note_with_next_steps_none_of_which_is_his_has_an_empty_list_and_asks_nothing(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    for facts in (deal_facts(m, THEIRS), stored_facts(m, THEIRS)):
        assert len(facts["next_steps"]) == 2
        assert facts["own_next_steps"] == [] and facts["asks_owner_directly"] is False
        assert facts["unassigned_next_steps"] == []                          # both are explicitly someone else's


def test_a_receiver_at_the_end_of_a_line_is_not_the_doer(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    for facts in (deal_facts(m, UNNAMED), stored_facts(m, UNNAMED)):
        assert facts["own_next_steps"] == [] and facts["asks_owner_directly"] is False
        assert facts["unassigned_next_steps"] == ["Send five sample files to Sam", "Draft the summary memo"]


DETAILED = ("Notes.\n\n## Next steps\n- Send the revised quote to the vendor (Sam)\nInclude the discount tiers.\n"
            "Cc the finance lead.\n- Book the site visit (Priya)\nAsk for the Monday slot.\n- Draft the memo\nKeep it short.")


def test_a_detail_line_travels_with_its_step_and_is_never_counted_on_its_own(tmp_path, monkeypatch):
    marked = meetingnotes.next_step_lines(DETAILED)
    assert [d for _, d in marked] == [False, True, True, False, True, False, True]
    assert meetingnotes.next_steps(DETAILED)[1] == "Include the discount tiers."
    m, _ = _manager(tmp_path, monkeypatch)
    for facts in (deal_facts(m, DETAILED), stored_facts(m, DETAILED)):
        assert facts["own_next_steps"] == ["Send the revised quote to the vendor (Sam)", "Include the discount tiers.",
                                           "Cc the finance lead."]
        assert facts["unassigned_next_steps"] == ["Draft the memo", "Keep it short."]
        assert facts["asks_owner_directly"] is True
    # a section with no bullets has one step per line
    assert [d for _, d in meetingnotes.next_step_lines("## Next steps\nCall Dana\nSend deck")] == [False, False]


def test_a_note_without_a_next_steps_section_has_empty_lists_on_both_paths(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    for facts in (deal_facts(m, "Quick sync only"), stored_facts(m, "Quick sync only")):
        assert facts["next_steps"] == [] and facts["own_next_steps"] == [] and facts["asks_owner_directly"] is False
        assert facts["unassigned_next_steps"] == []


def test_the_stored_path_reads_the_section_with_the_one_function_the_deal_path_uses(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    seen = []
    real = meetingnotes.next_step_lines
    monkeypatch.setattr(meetingnotes, "next_step_lines", lambda text: seen.append(text) or real(text))
    stored_facts(m, MINE)
    assert seen and "Sam: send the revised quote to Theo" in seen[0]
    seen.clear()                      # and the deal-team path reads it with the same function
    day = {"calendar": {"events": [{"id": "ev-1", "title": "Larkspur call", "start": "2026-12-16T18:00:00Z"}]}}
    filed = {"notes": [{"note": {"id": "n-1", "title": "Larkspur call", "summary": MINE}}]}
    feedspecs.meeting_items([day], {"ev-1": filed}, NOW)
    assert seen and "Sam: send the revised quote to Theo" in seen[0]


def test_a_note_that_was_never_stored_has_no_work_of_his(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    it = _meeting_item(note(MINE, nid="not_absent2"))
    facts = sg.item_facts(m.store, "meetings", it, ref=sg.item_key("meetings", it))
    assert facts["own_next_steps"] == [] and facts["asks_owner_directly"] is False
    assert facts["unassigned_next_steps"] == []


# -- the decision reads them, and code holds the line --------------------------------------------------------------

def _decide(m, facts, source, item, model):
    return asyncio.run(arrive.decide(m, source, [item], model=model, content=_body, now=NOW,
                                     facts={item["key"]: facts}))[0]


def test_the_facts_reach_the_decision_prompt(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    facts = deal_facts(m, MINE)
    it = deal_item(MINE)
    model = Model(answer([decision(it["key"], "nothing")]))
    _decide(m, facts, "deal_meetings", it, model)
    shown = prompt_body(model.calls[0][1])["items"][0]["facts"]
    assert shown["next_steps"] == facts["next_steps"] and shown["own_next_steps"] == ["Sam: send the revised quote to Theo"]
    assert shown["attendees"] == ["Priya Nand", "Theo Brandt"]
    assert shown["unassigned_next_steps"] == ["Priya books the site visit"]


def test_the_guidance_holds_both_rules():
    assert "Housekeeping inside another application is never offered and never prepared" in arrive.SYSTEM
    assert "choosing which company or record it belongs under" in arrive.SYSTEM
    assert "the only card is for work he himself has to do that comes out of the meeting" in arrive.SYSTEM
    assert "(the item's own_next_steps)" in arrive.SYSTEM
    assert "Never offer to file, summarise, share or record the note" in arrive.SYSTEM
    assert "a next step that names nobody (unassigned_next_steps) may be his" in arrive.SYSTEM
    assert "say in why which step you took as his" in arrive.SYSTEM


@pytest.mark.parametrize("path", ["deal_meetings", "meetings"])
def test_a_card_for_a_note_whose_every_step_is_someone_elses_is_nothing_and_no_work_is_prepared(tmp_path, monkeypatch, path):
    m, channel = _manager(tmp_path, monkeypatch)
    if path == "meetings":
        facts, it = stored_facts(m, THEIRS), _meeting_item(note(THEIRS))
    else:
        facts, it = deal_facts(m, THEIRS), deal_item(THEIRS)
    model = Model(answer([decision(it["key"], "card", prepare=True, kind="agent", task="File the note", offer=OFFER,
                                   todo="owner", direct=True, why="a note to file")]))
    d = _decide(m, facts, path, it, model)
    assert (d["outcome"], d["why"], d["todo"], d["direct_ask"], d["offer"]) == (
        "nothing", "a meeting note with nothing for him to do", "none", False, None)
    assert d["verdict"]["verdict"] == "skip"
    out = asyncio.run(arrive.handle(m, path, [dict(it)], model=model, content=_body, facts={it["key"]: facts},
                                    origin={"kind": "timer", "source": path}))
    ref = sg.item_key(path, it)
    assert out["outcomes"] == {ref: "nothing"} and out["cards"] == []
    assert [c for c in channel.sent if c[3].get("ask_request_id")] == []
    assert sg._rows(m.store, "SELECT request_id FROM prepared_actions") == []
    assert _recorded(m)[ref]["why"] == "a meeting note with nothing for him to do"


@pytest.mark.parametrize("path", ["deal_meetings", "meetings"])
@pytest.mark.parametrize("summary", [MINE, UNNAMED, "Quick sync only"])
def test_the_model_decision_stands_for_a_note_with_a_step_of_his_a_step_naming_nobody_or_no_section(
        tmp_path, monkeypatch, path, summary):
    m, _ = _manager(tmp_path, monkeypatch)
    if path == "meetings":
        facts, it = stored_facts(m, summary), _meeting_item(note(summary))
    else:
        facts, it = deal_facts(m, summary), deal_item(summary)
    model = Model(answer([decision(it["key"], "card", offer=OFFER, todo="owner", why="he said he would send it")]))
    d = _decide(m, facts, path, it, model)
    assert d["outcome"] == "card" and d["todo"] == "owner" and d["offer"]["title"] == "Send the revised quote"


def test_the_rule_needs_evidence_and_does_not_touch_other_sources_or_direct_asks(tmp_path, monkeypatch):
    other = {"source": "meetings", "next_steps": ["Priya to book it"], "own_next_steps": [], "unassigned_next_steps": []}
    assert arrive.note_without_his_work("meetings", other)
    assert arrive.note_without_his_work("deal_meetings", {**other, "source": "deal_meetings"})
    assert not arrive.note_without_his_work("mail", {**other, "source": "mail"})
    assert not arrive.note_without_his_work("meetings", {**other, "asks_owner_directly": True})
    assert not arrive.note_without_his_work("meetings", {**other, "own_next_steps": ["You to call Theo"]})
    assert not arrive.note_without_his_work("meetings", {**other, "unassigned_next_steps": ["Draft the memo"]})
    assert not arrive.note_without_his_work("meetings", {**other, "next_steps": []})        # no section: no evidence
    assert not arrive.note_without_his_work("meetings", {"source": "meetings"})
    gone = {k: v for k, v in other.items() if k != "unassigned_next_steps"}                   # an older event
    assert not arrive.note_without_his_work("meetings", gone)
    facts = stored_facts(m := _manager(tmp_path, monkeypatch)[0], THEIRS)
    it = _meeting_item(note(THEIRS))
    model = Model(answer([decision(it["key"], "info", why="worth knowing")]))
    assert _decide(m, facts, "meetings", it, model)["outcome"] == "info"      # only a card is held back


# -- the application's own filing chore is not an item -------------------------------------------------------------

ROWS = {"rows": [
    {"key": "call-1", "kind": "call", "deal": {"name": "Project Larkspur"}, "subject": "Sponsor call",
     "when": "2026-12-15T04:22:20Z", "ask": "Choose the company to file this call under", "state": "open",
     "verb": "Choose", "worker": None},
    {"key": "run-1", "kind": "automation", "deal": {"name": "Project Larkspur"}, "subject": "Weekly update agent",
     "when": "2026-12-15T04:22:20Z", "ask": "Review changes", "state": "open", "verb": "Review", "worker": None},
    {"key": "reply-1", "kind": "reply", "deal": {"name": "Project Larkspur"}, "subject": "Note from Theo",
     "when": "2026-12-15T04:22:20Z", "ask": "Answer Theo", "state": "open", "verb": "Reply", "worker": None},
]}


def test_a_call_row_is_not_an_item_but_an_automation_or_a_reply_row_still_is():
    spec = feedspecs.by_name()["deal_tasks"]
    got = feedspecs.items_from(spec, json.dumps(ROWS), NOW)
    assert [i["title"] for i in got] == ["Weekly update agent", "Note from Theo"]
    assert not any(i["key"].startswith("deal_tasks:call-1") for i in got)
