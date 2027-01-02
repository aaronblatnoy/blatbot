"""One made-up message of every kind the owner can be sent on its own (gate/ownergate.py KINDS), each made by the code
that makes the real one, and read back as it left through the real send path.

Used by tests/test_message_goldens.py, which pins each whole message: a kind with no case here fails the suite, and so
does a case that breaks a rule. Invented people, places and work only; no model is called and nothing is sent."""
import asyncio
import json
import time
from types import SimpleNamespace

from inkbox_claude import telegram
from inkbox_claude.gate import (agentmodel, arrive, cardspec, failedwrite, feeds, goals, headsup, limithold, meetlinks,
                                notdone, originals, ownergate, permprompt, readycard, schedules, steplimit)

NOW = 1765579200.0                      # a fixed afternoon in the past: every message shows the same time
SAM = "Sam Rivera"
MAIL = {"key": "mail:1", "title": "Spring market stall", "from": SAM, "from_address": "sam@example.com",
        "when": "2025-12-12T22:40:00Z"}
WORDS = "Hi Robin,\n\nCan you hold the corner stall for us? We need power for two lights.\n\nSam"
ORIGINAL = {"kind": "original", "of": "email", "email": {
    "from": [[SAM, "sam@example.com"]], "to": [["Robin Vale", "robin@example.com"]],
    "date": "2025-12-12T22:40:00Z", "subject": "Spring market stall", "body": WORDS}}
CHAT = {"key": "telegram:1", "title": "Long table", "from": SAM, "when": "2025-12-12T22:40:00Z",
        "said": "Can you ask Robin to bring the long table on Saturday? Nine is fine."}
SCHEDULE = SimpleNamespace(title="Garden weather", cadence_kind="daily", timezone="America/New_York", scopes=[],
                           consecutive_failures=1)


def _req(item=MAIL, original=ORIGINAL, source="mail", **prepare):
    return SimpleNamespace(id=7, state="running", chat_id="owner", summary="Hold the corner stall", original_message="",
                           sender="", sender_name="", mode="email",
                           status={"feed_source": source, "prepare": {"item": dict(item), "original": dict(original), **prepare}})


RESULT = {"header": "The corner stall is free in April", "source": "Sam Rivera · Telegram · Fri 12/12 5:40 PM", "plan": ["Read the plan"],
          "result": "The corner stall is free on all four Saturdays in April.\n\n"
                    "Power: two sockets, enough for two lights.\n\n"
                    "Cost: $40 a day, paid the week before.\n\n"
                    "Next: tell Sam it is free."}


def _result(m):
    item = {**CHAT, "said": "Is the corner stall free in April? We need power for two lights."}
    return readycard.result_text(_req(item, originals.chat_original("telegram", item), "telegram", result=RESULT), RESULT), {}


def _session(m, **fields):
    rec = {"state": "open", "words": permprompt.words(fields)}
    return permprompt.as_card(rec), {"buttons": permprompt.buttons("a" * 32, rec)}


def _held(m):
    from tests.cardcases import request
    reqs = [request(m, "book the hall for Friday", status={}), request(m, "send Dana the list of names", status={})]
    return limithold.card_text(m, reqs), {"buttons": limithold.card_buttons(reqs)}


def _goal(m):
    items = [{"line": "Open the spring market by April 4", "adopted": True}, {"line": "The hall is booked", "adopted": False}]
    undo, meta = goals.undo_button(items)
    return goals.compose_notice(items), {"buttons": undo, "extra_meta": meta}


def _schedule(run, **kw):
    service = schedules.ScheduleService.__new__(schedules.ScheduleService)
    return service.notice_text(SCHEDULE, run, NOW + 86400)


CASES = {
    "result": _result,
    "update": lambda m: ("<b>The stall plan changed on Friday</b>\n\nSam moved the lights to the north side.\n\n"
                         "- The corner stall still has power.\n- Dana has the new plan.", {}),
    "answer": lambda m: ("The hall is free on Friday. Should I book it?", {"kind": "reply"}),
    "notice": lambda m: ("The stall plan could not be opened. The link Sam sent has expired.", {}),
    "status": lambda m: (m.result_notice(_req(), "hold the corner stall", "Sam has the corner stall on April 4.", ok=True,
                                         own=True), {}),
    "message copy": lambda m: (m.fyi_text(SimpleNamespace(
        reply_meta={}, mode="sms", _sender_name=lambda: SAM, _sender=lambda: "+15550100"), "Is the corner stall free in April?"), {}),
    "heads-up": lambda m: (headsup.compose(SAM, "Spring market", "who has the key to the hall"), {}),
    "told": lambda m: (arrive.told_text("telegram", {"item": dict(CHAT), "facts": {"from": SAM}, "ref": "1"},
                                        SAM, "bring the long table on Saturday", "Sat Dec 13, 9:00 AM"), {}),
    "news": lambda m: (arrive.info_text([
        {"facts": {"from": SAM, "subject": "The market opens at nine"}, "why": "An hour earlier than last year"},
        {"facts": {"from": "Dana Whitfield", "subject": "The hall has new lights"}, "why": ""}]), {}),
    "not done": lambda m: (notdone.text(_req(closing_words="The plan has no stall numbers. Sam did not say which day.")), {}),
    "write failed": lambda m: (lambda call, status: (failedwrite.text(_req(), call, status), {
        "buttons": failedwrite.buttons(_req(), call, status)}))(
        {"tool": "mcp__host__merge_pr", "kind": "merge", "args": {"repo": "stall-plan", "pr": "https://example.com/pull/4",
                                                                 "summary": "Add the stall numbers"}},
        {"error": "Not merged: merge conflict"}),
    "build": lambda m: ("Stall numbers on the plan didn't reach a PR — the tests did not pass.", {
        "buttons": [[{"text": "Try again", "callback_data": "code:7:retry"}]]}),
    "sent": lambda m: (ownergate.message("Your message to Sam Rivera went out", [("To", SAM), ("On", "Telegram"),
                                                                                ("Message", "The corner stall is yours.")]),
                       {"buttons": [[{"text": "Stop sending these", "callback_data": "set:rule:3"}]]}),
    "change ask": lambda m: (ownergate.message(f"{SAM} wants to change Spring market stalls",
                                               [("Message", "Put the lights on the north side")]),
                             {"buttons": [[{"text": "Apply", "callback_data": "ask:7:yes"},
                                           {"text": "Skip", "callback_data": "ask:7:no"}]]}),
    "step limit": lambda m: (steplimit.headline(_req(), steplimit.TURNS), {"buttons": steplimit.buttons(7)}),
    "limit": lambda m: (limithold.notice_line("Fri 3:10pm"), {"buttons": limithold.buttons()}),
    "held list": _held,
    "goal": _goal,
    "due": lambda m: (feeds.due_text({"title": "Essay two", "course_name": "Field Biology",
                                      "due_date": "2025-12-13T04:59:00Z"}, NOW), {}),
    "meeting": lambda m: (lambda made: (made[0], {"buttons": made[1]}))(meetlinks.render(
        SimpleNamespace(title="Stall plan review", start=NOW + 600, link="https://meet.google.com/abc-defg-hij"), "telegram", NOW)),
    "schedule": lambda m: (_schedule({"outcome": "incomplete", "result_line": "I could not find a forecast for Saturday",
                                      "reason": "no forecast"}), {"kind": "schedule"}),
    "follow-up": lambda m: ("Sam has not answered about the corner stall. I wrote on Tuesday and nothing has come back.", {}),
    "question": lambda m: ("Which hall should Sam have?\n\nThe north hall has power. The south hall is bigger.",
                           {"buttons": [[{"text": "North hall", "callback_data": "ask:7:o0"},
                                         {"text": "South hall", "callback_data": "ask:7:o1"}]]}),
    "access": lambda m: (ownergate.message("Access for Sam Rivera to the market calendar", [
        ("Access", "Look up the market calendar, to see the free days in April"),
        ("Question", "Let the assistant look it up for this?")]),
        {"buttons": [[{"text": "Allow", "callback_data": "ask:7:yes"}, {"text": "Skip", "callback_data": "ask:7:no"}]]}),
    "start": lambda m: (ownergate.message("Draw the stall plan", [("Work", "A page with every stall and its number")]),
                        {"buttons": [[{"text": "Start", "callback_data": "ask:7:yes"}]]}),
    "session prompt": lambda m: _session(m, session="Garden plans", agent=True, tool="Bash", what="Count the beds in the plan",
                                         command="grep -c bed plan.txt\nwc -l plan.txt"),
    "session question": lambda m: _session(
        m, session="Garden plans", question="Which color should the shed be?", options=[
            {"label": "Green", "description": "Matches the hedge"}, {"label": "Blue", "description": "Matches the door"},
            {"label": "Leave it"}], context=["The paint shop closes at five.", "Dana likes both."]),
    "proof": lambda m: ("The stall plan with its numbers", {"extra_meta": {"_build_proof": True}}),
}


def sent(s, kind):
    """{"text", "buttons", "more"} of one case as it left: what he sees at rest, its buttons, and what More opens."""
    text, kw = CASES[kind](s.m)
    kw = {"kind": "proactive", **kw}
    before = len(s.out)
    asyncio.run(s.m.send_to_approver(text, channel="telegram", card_kind=kind, exact=telegram.is_card(text), unprompted=True, **kw))
    assert len(s.out) == before + 1, f"{kind}: one message goes"
    out, meta = s.out[-1][0], json.loads(s.row()["meta_json"])
    return {"text": out, "buttons": [[b["text"] for b in r] for r in meta.get("telegram_buttons") or []],
            "more": str(meta.get("reply_full") or "") if "More" in str(meta.get("telegram_buttons")) else "", "meta": meta}
