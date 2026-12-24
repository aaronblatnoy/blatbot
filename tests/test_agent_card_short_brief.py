"""A card that starts an agent says in a few lines what the agent will do; its whole brief is behind More.

The owner, 2026-12-24, about such a card with a 110-word paragraph under "Brief:": "this is too much text slop." The run
that proposes the agent writes the list with the brief (start_agent's `outline`, held to gate/outline.py's rules); a launch
with none gets its lines from the brief by code. The card check refuses a brief, or any long text nobody will receive, on a
card at rest. What someone will receive stays whole. Made-up people, addresses and repositories; no model is called."""
import asyncio
import json

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import cardspec, heldedit, outline, permhook, readycard, workactions
from tests.test_a_card_he_can_read import Phone, phone  # noqa: F401
from tests.test_approval_card_format import hold, laid
from tests.test_askcard import cards  # noqa: F401
from tests.test_card_answer_event import m  # noqa: F401
from tests.test_card_spec import RESPONSE
from tests.test_one_task_a_card import MAIL, START, WORK, arrives
from tests.test_prepare import make_request, manager  # noqa: F401

REPO = "club-org/harbour-map"
BRIEF = (f"Set up the deploy pipeline for {REPO}: confirm the repository exists and is private first (if it does not, stop "
         "and report), then add a staging environment that every merge deploys to, block deploys to main until the tests "
         "pass, add a one-step rollback, invite the GitHub user riley-park with write access, and prove all of it with a "
         "small placeholder app that shows the build number; do not touch any other repository. Done means the pull request "
         "is open with its checks passing and the rollback was tried once on staging.")
OUTLINE = ["Set up a staging environment", "Block deploys to main until tests pass", "Add one-step rollback",
           "Invite riley-park to the repository"]
B0, B1 = telegram.BOLD


def work_card(p, **args):
    """The work's card of an email that asks for it, as it is in his chat: (request, text, opened, buttons, its record)."""
    req = arrives(p.m, [MAIL, {**WORK, "args": {"repo": REPO, "brief": BRIEF, **args}}], action="Set up the deploys")
    child = p.m.store.get_request([i for i in req.status["prepare"]["family"] if i != req.id][0])
    text, markup, full, _ = readycard.render(child, child.id, "telegram", p.m)
    return child, text, full, markup, cardspec.task_data(p.m, child, "ready")


def bullets(text):
    return [ln[2:] for ln in telegram.visible(text).split("\n") if ln.startswith("• ")]


def labels(markup):
    return [b["text"] for row in markup for b in row]


def test_a_launch_with_an_outline_shows_it_and_keeps_the_brief_behind_more(phone):  # noqa: F811
    _req, text, full, markup, data = work_card(phone, outline=OUTLINE)
    rest = telegram.visible(text)
    assert f"I would start\nRepository: {REPO}\n\nWill do:\n• " + "\n• ".join(OUTLINE) in rest
    assert "Brief:" not in rest and "Done means" not in rest and "…" not in rest
    assert telegram.visible(full).endswith("Brief:\n" + BRIEF) and "<blockquote" not in telegram.to_html(full)
    assert labels(markup) == ["Start", "Edit", "Skip", "More"]
    assert cardspec.validate("ready", text, markup, task=data) == []


def test_an_approval_that_starts_an_agent_is_the_same(m):  # noqa: F811
    req = hold(m, START, {"repo": REPO, "brief": BRIEF, "outline": OUTLINE})
    rest, markup, full = laid(m, req)
    shown = telegram.visible(rest)
    assert shown.startswith("Approval needed: ") and bullets(rest) == OUTLINE and "Brief:" not in shown
    assert "Brief:\n" + BRIEF in telegram.visible(full) and labels(markup)[-1] == "More"
    data = cardspec.task_data(m, req, cardspec.HELD)
    assert cardspec.validate(cardspec.HELD, rest, markup, task=data) == []


@pytest.mark.parametrize("words", ["Brief:", "Will do:"])
def test_the_raw_paragraph_at_rest_is_refused(phone, words):  # noqa: F811
    _req, text, _full, markup, data = work_card(phone, outline=OUTLINE)
    listed = f"{B0}Will do:{B1}\n• " + "\n• ".join(OUTLINE)
    assert listed in text
    bad = text.replace(listed, f"{B0}{words}{B1}\n{BRIEF}")
    assert cardspec.validate("ready", bad, markup, task=data)


@pytest.mark.parametrize("given", [None, [], ["Everything"], [BRIEF] * 3])
def test_a_launch_with_no_outline_that_holds_still_shows_a_short_list(phone, given):  # noqa: F811
    _req, text, full, markup, data = work_card(phone, **({} if given is None else {"outline": given}))
    lines = bullets(text)
    assert 1 <= len(lines) <= outline.LINES_MAX and all(len(x.split()) <= outline.WORDS_MAX for x in lines)
    assert "Add a one-step rollback" in lines and "Block deploys to main until the tests pass" in lines
    assert not any("Done means" in x or "stop and report" in x or ";" in x or "(" in x or "…" in x for x in lines)
    assert BRIEF not in telegram.visible(text) and BRIEF in telegram.visible(full)
    assert cardspec.validate("ready", text, markup, task=data) == []


@pytest.mark.parametrize("brief", ["x", "a deck", "word " * 90, "Fix the cart total."])
def test_any_brief_gives_a_list(brief):
    lines = outline.shown(None, brief)
    assert lines and all(1 < len(x.split()) <= outline.WORDS_MAX for x in lines)


def test_an_email_reply_is_whole_at_rest(phone):  # noqa: F811
    body = "Hi Riley,\n\n" + "The harbour map needs its own layer for the buoys we set out in spring. " * 12 + "\n\nBest,\nAlex"
    arrives(phone.m, [{**MAIL, "args": {**MAIL["args"], "body": body}}], action="")
    (text, _rows), = phone.shown.values()
    assert " ".join(body.split()) in " ".join(text.split()) and RESPONSE["subject"] in text


def test_a_message_is_whole_at_rest_and_keeps_every_rule(m):  # noqa: F811
    words = "Heats start at 8 AM on Saturday and every crew brings its own oars. " * 8
    req = hold(m, "mcp__host__telegram_send", {"chat": "Lakeside crew", "text": words})
    rest, markup, _full = laid(m, req)
    assert words.strip() in telegram.visible(rest) and not bullets(rest)
    assert cardspec.validate(cardspec.HELD, rest, markup, task=cardspec.task_data(m, req, cardspec.HELD)) == []


def test_a_long_task_description_is_a_short_list_and_whole_behind_more():
    long = ("Collect the depth beside each buoy from the spring survey, add the date it was last checked by the club, "
            "remove the three buoys that were taken out in October, compare the result with the printed chart in the "
            "club room, and list every difference for the harbour master.")
    data = {"kind": "ready", "rid": 4, "actions": ["Add a task to the club board"], "source": "Riley Park · email",
            "product": {"heading": "I would change", "lines": [], "items": ["What: Add a task", f"Description: {long}"]},
            "writes": [{"label": "Add", "data": "ask:4:yes", "own": True}]}
    text, markup, full = cardspec.task_card(data)
    assert long not in telegram.visible(text) and 1 < len(bullets(text)) <= 5
    assert "Whole description:\n" + long in telegram.visible(full) and "More" in labels(markup)
    assert cardspec.validate("ready", text, markup, task=data) == []
    raw = text.replace(text[text.index("Description:"):], f"Description:{B1} {long}")
    assert any("paragraph" in p for p in cardspec.validate("ready", raw, markup, task=data))
    # The same words as a text that is saved or published stay whole.
    page = {**data, "product": {**data["product"], "items": ["What: Update the page", f"Text: {long}"]}}
    text, markup, _full = cardspec.task_card(page)
    assert long in telegram.visible(text) and cardspec.validate("ready", text, markup, task=page) == []


def test_a_channel_with_no_more_has_the_brief_after_the_card(phone):  # noqa: F811
    req, _text, _full, _markup, data = work_card(phone, outline=OUTLINE)
    text = readycard.render(req, req.id, "imessage", phone.m)[0]
    assert text.index("Will do:") < text.index("Brief:\n" + BRIEF)
    assert cardspec.validate("ready", text, None, task=data) == []


# -- the outline the run writes ----------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["Add staging; add rollback", "Add rollback (one step)", "If it is missing, stop and report",
                                  "Done means the checks pass", "The staging environment", "Rollback",
                                  "Add a staging environment that every merge to the main branch deploys to"])
def test_a_line_that_is_not_plain_work_is_refused(line):
    assert outline.problems([*OUTLINE[:2], line])


def test_the_outline_has_three_to_five_lines():
    assert outline.problems(OUTLINE) == []
    for wrong in (None, "Add staging", OUTLINE[:2], OUTLINE + OUTLINE[:2], [1, 2, 3]):
        assert outline.problems(wrong)


def test_a_held_launch_is_asked_for_its_outline_once_then_held(manager):  # noqa: F811
    req, _ = make_request(manager)
    manager.store.set_state(req.id, "running", status={})
    req.status = {}
    said = workactions.hold_agent(manager, req, {"brief": BRIEF})
    assert said.startswith("Not held") and "outline" in said
    assert not manager.store.get_request(req.id).status.get("confirm")
    assert workactions.hold_agent(manager, req, {"brief": BRIEF}).startswith("Held")
    assert manager.store.get_request(req.id).status["confirm"]["args"]["brief"] == BRIEF


def test_a_launch_with_its_outline_is_held_at_once(manager):  # noqa: F811
    req, _ = make_request(manager)
    manager.store.set_state(req.id, "running", status={})
    req.status = {}
    assert workactions.hold_agent(manager, req, {"brief": BRIEF, "outline": OUTLINE}).startswith("Held")
    assert manager.store.get_request(req.id).status["confirm"]["args"]["outline"] == OUTLINE


def test_a_prepared_run_is_asked_for_its_outline_once_then_held(manager):  # noqa: F811
    req, _ = make_request(manager)
    status = {k: v for k, v in req.status.items() if k != "confirm"}
    status["prepare"] = {k: v for k, v in status["prepare"].items() if k not in ("held", "more")}
    manager.store.set_state(req.id, "running", status=status)
    req = manager.store.get_request(req.id)

    def call():
        return permhook.decide(req, START, {"brief": BRIEF}, {START}, from_owner=False, protected=[], manager=manager,
                               confirm_sends=True, owner_handle=lambda *a: False)
    assert "outline" in call()[1] and not manager.store.get_request(req.id).status["prepare"].get("held")
    assert call()[1].startswith(permhook.HELD_PREFIX)
    assert manager.store.get_request(req.id).status["prepare"]["held"]["args"]["brief"] == BRIEF


def test_the_tool_requires_the_outline_only_where_there_is_a_card():
    assert "outline" in workactions.START_AGENT_SCHEMA["required"]
    assert "outline" not in workactions.START_OWN_AGENT_SCHEMA["properties"]


# -- Edit --------------------------------------------------------------------------------------------------------

NEW_BRIEF = BRIEF.replace("add a one-step rollback, ", "")
NEW_OUTLINE = [OUTLINE[0], OUTLINE[1], OUTLINE[3]]


def revise(*answers, **args):
    left, asked = list(answers), []

    async def ask(system, prompt):
        asked.append(system + prompt)
        return json.dumps(left.pop(0))
    call = {"repo": REPO, "brief": BRIEF, "outline": OUTLINE, "model": "opus", **args}
    return asyncio.run(heldedit.revise(START, call, "leave the rollback out", {"kind": "agent"}, ask=ask)), asked


def test_an_edit_changes_the_brief_and_its_list():
    new, asked = revise({"changes": {"brief": NEW_BRIEF, "outline": NEW_OUTLINE}})
    assert (new["brief"], new["outline"], new["repo"]) == (NEW_BRIEF, NEW_OUTLINE, REPO) and outline.EDIT_RULE in asked[0]


def test_an_edit_that_leaves_the_list_behind_is_asked_again_then_the_list_comes_from_the_new_brief():
    new, asked = revise({"changes": {"brief": NEW_BRIEF}}, {"changes": {"brief": NEW_BRIEF, "outline": NEW_OUTLINE}})
    assert new["outline"] == NEW_OUTLINE and len(asked) == 2
    new, _ = revise({"changes": {"brief": NEW_BRIEF}}, {"changes": {"brief": NEW_BRIEF}})
    assert new["brief"] == NEW_BRIEF and not any("rollback" in x for x in outline.shown(new["outline"], new["brief"])[:4])


def test_an_edit_never_changes_only_what_he_reads():
    assert revise(*[{"changes": {"outline": NEW_OUTLINE}}] * 2)[0] is None


# -- More --------------------------------------------------------------------------------------------------------

def test_a_brief_longer_than_one_message_is_whole_after_more(phone):  # noqa: F811
    long = "\n\n".join(f"Add layer {n} to the harbour map with the depth beside each buoy and the date it was checked."
                       for n in range(90))
    req, *_ = work_card(phone, brief=long)
    before = len(phone.shown)
    phone.tap(req.id, "more")
    said = " ".join(" ".join(phone.texts()).split())
    assert len(phone.shown) > before and " ".join(long.split()) in said
    assert all(len(t) <= 4096 for t in phone.texts())


def test_his_own_email_that_starts_an_agent_has_the_same_card(phone, monkeypatch):  # noqa: F811
    monkeypatch.setattr(readycard, "own_email", readycard.marked)
    from tests.test_card_spec import prepared
    req = prepared(phone.m, action="Set up the deploys")
    status = dict(phone.m.store.get_request(req.id).status)
    status["prepare"] = {**status["prepare"], "held": {**WORK, "args": {"repo": REPO, "brief": BRIEF, "outline": OUTLINE}}}
    phone.m.store.set_state(req.id, "running", status=status)
    from inkbox_claude.gate import prepare
    asyncio.run(prepare.finish(phone.m, phone.m.store.get_request(req.id), {"ok": True}))
    text, rows = phone.last()
    assert "Will do:\n• " + "\n• ".join(OUTLINE) in text and "Brief:" not in text and "Original email" in text
    assert [b for r in rows for b in r] == ["Start", "Edit", "Skip", "More"]


def test_the_work_a_brief_names_first_is_never_left_out():
    brief = ("Add a CSV export of the task list to the tracker. Also add a reminder the day before a task is due: one "
             "message to its owner. Then run the tests.")
    assert outline.split(brief) == ["Add a CSV export of the task list", "Add a reminder the day before a task is due",
                                    "Run the tests"]
