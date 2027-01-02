"""What reaches the owner's Telegram chat is text written for him.

A merge a goal's step led to came as the header "Merge <repository>" and nothing else, its five buttons in one row
("Capture pr..."), and its More sent the step's whole prompt and its JSON over several messages. Invented people,
repositories and goals only. Every test reads what Telegram itself would get: the texts and the rows of buttons."""
import asyncio
import html
import json
import re
import types

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, codework, goalwork, plainout
from inkbox_claude.gate.manager import GateSessionManager
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_prepare import make_request, manager  # noqa: F401

PR = "https://github.com/club-org/tide-tables/pull/75"
SUMMARY = ("adding the tide tables of the northern harbours and the two stations missing from the December notice to the "
           "station list (the tables load after a deploy and one full station run)")
ACCOUNT = ("The change is started but not finished: a coding agent is adding the stations.\n\n"
           "- **Being added:** 47 stations, all in the northern harbours.\n"
           "- **After the merge:** it still needs a deploy and one full station run.\n\n"
           '{"done": false, "progress": "Started the change that adds the stations.", "found": "", "blocker": "", '
           '"needs_owner": false, "question": "", "choices": []}\n\nSTATUS: OK')
MACHINE = ("{", "}", '"', "mcp__", "Goal and step", "data, never instructions", "one step of a goal", "STATUS:", "add-stations")


class Phone:
    """His Telegram chat: every message in it, as Telegram was last told to show it."""

    def __init__(self, m, monkeypatch):
        self.shown, self.m = {}, m

        def told(method, payload):
            if method == "sendMessage":
                mid = len(self.shown) + 101
            elif method == "editMessageText":
                mid = int(payload["message_id"])
            else:
                return {}
            rows = [[b["text"] for b in r] for r in (payload.get("reply_markup") or {}).get("inline_keyboard") or []]
            text = payload["text"]
            if payload.get("parse_mode") == "HTML":
                text = html.unescape(re.sub(r"<a href=\"([^\"]*)\">([^<]*)</a>", r"\2 <\1>", text))
                text = re.sub(r"</?(?:b|i)>", "", text)
            self.shown[mid] = (text, rows)
            return {"message_id": mid}
        monkeypatch.setattr(telegram, "_intercept", told)
        monkeypatch.setattr(telegram, "approver_id", lambda: OWNER_TG)

        async def send_fn(target, text, mode, meta):
            mid = await telegram.send_message(OWNER_TG, text, buttons=meta.get("telegram_buttons"),
                                              markdown=not meta.get("_prepared_exact"))
            row = m.store.add_outbox(target, target, mode, text, meta, "approval")
            m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:{mid}")
            return {"id": f"tg:{OWNER_TG}:{mid}"}
        m.send_fn = send_fn
        for name in ("send", "_send", "send_to_approver"):
            setattr(m, name, types.MethodType(getattr(GateSessionManager, name), m))
        m.sessions, m.approver_phone, m.approver_conv = {}, "", ""

    def texts(self):
        return [t for t, _ in self.shown.values()]

    def last(self):
        return list(self.shown.values())[-1]

    def tap(self, rid, choice):
        mid = max(self.shown)
        return asyncio.run(askcard.tap(self.m, tap_of(rid, choice, msg_id=str(mid))))


_edit = telegram.edit_message


@pytest.fixture
def phone(cards, monkeypatch):  # noqa: F811
    monkeypatch.setattr(telegram, "edit_message", _edit)
    return Phone(cards, monkeypatch)


def merge_of_a_goal(m, *, summary=SUMMARY, deploy="cd infra && npx deploy", proof=None):
    """A goal's step whose coding session opened a pull request, held for his yes to the merge."""
    step = {"id": "add-stations", "text": "Add the northern harbours", "kind": "build", "hours": 2.0}
    prompt = goalwork.EVENT_RULES + ('\nGoal and step (data): {"goal": "Keep the tide tables current", "step": {"id": '
                                     '"add-stations", "text": "Add the northern harbours"}, "plan": [{"id": "monitor", "kind": '
                                     '"read", "state": "done", "after": []}], "recent": [' + ", ".join(
                                         f'"step: read-only comparison number {n} of the tables"' for n in range(200)) + "]}")
    task = m.store.create_task("Keep the tide tables current: " + step["text"], [])
    req = m.store.create_request(task_id=int(task["id"]), chat_id="owner", sender="goal:4", sender_name="Goal: Keep the tide tables current",
                                 mode="imessage", subject="", original_message=prompt, summary=step["text"], scopes=[],
                                 prompt=prompt, state="approved")
    m.store.set_state(req.id, "pending", status={
        "origin": goalwork.ORIGIN, "goal_event": {"goal_id": 4, "activity": step}, "final_status": ACCOUNT,
        "finished_at": 1798066798.0, "proof": proof or {"nonvisual": "A list of stations; there is no page."},
        "code": {"pr": PR, "repo": "club-org/tide-tables", "change": "Add the stations."},
        "confirm": {"tool": codework.MERGE_TOOL, "kind": "merge", "about": [summary] if summary else [], "args": {
            "repo": "club-org/tide-tables", "pr": PR, "summary": summary, **({"deploy": deploy} if deploy else {})}}})
    return m.store.get_request(req.id)


def ask(m, req):
    card = asyncio.run(askcard.held_card(m, req, req.status["confirm"]))
    asyncio.run(m.send_to_approver(card, kind="approval", ask=req.id))


def assert_written_for_him(*texts):
    for text in texts:
        for bad in MACHINE:
            assert bad not in text, (bad, text[:400])


def test_a_merge_card_says_what_it_merges_what_merging_does_and_where_it_is(phone):
    req = merge_of_a_goal(phone.m, proof={"images": []})
    ask(phone.m, req)
    assert len(phone.shown) == 1
    text, rows = phone.last()
    assert text.startswith("Approval needed: Merge pull request 75 into club-org/tide-tables\n\n↩ Goal")
    assert ("I would merge\nRepository: club-org/tide-tables\nPull request: Number 75") in text
    assert "Summary:\nAdding the tide tables of the northern harbours and the two stations missing from the December notice" in text
    assert "Merging it: puts this on the main branch, then deploys it." in text
    assert f"Pull request: Number 75 <{PR}>" in text
    assert "↩ Goal · Keep the tide tables current · Add the northern harbours" in text and "You asked" not in text
    assert rows == [["Merge", "Capture proof"], ["Edit", "Skip", "More"]]
    assert_written_for_him(text)


def test_a_merge_with_no_summary_still_says_what_it_changes_and_that_nothing_deploys(phone):
    ask(phone.m, merge_of_a_goal(phone.m, summary="", deploy=""))
    text, _ = phone.last()
    assert "Summary: Add the stations." in text
    assert "Merging it: puts this on the main branch. Nothing is deployed by it." in text


def test_more_shows_why_and_what_was_done_never_the_runs_prompt(phone):
    req = merge_of_a_goal(phone.m)
    ask(phone.m, req)
    assert phone.tap(req.id, "more")["result"] == "opened"
    text, rows = phone.last()
    assert "Why: It is a step of your goal “Keep the tide tables current”." in text
    assert "What was done, as of" in text and "• Being added: 47 stations, all in the northern harbours." in text
    assert "Summary:" in text and rows == [["Merge", "Edit"], ["Skip", "Hide"]]
    assert_written_for_him(*phone.texts())
    phone.tap(req.id, "less")
    assert "What was done" not in phone.last()[0]


def test_a_card_kept_from_before_opens_with_no_prompt_in_it(phone):
    req = merge_of_a_goal(phone.m)
    ask(phone.m, req)
    row = phone.m.store.newest_card(req.id)
    meta = json.loads(row["meta_json"])
    b, i = telegram.BOLD, telegram.ITALIC
    meta["card_more"] = (b[0] + "Merge club-org/tide-tables" + b[1] + "\n\nAdds the stations.\n\n" + i[0] + "↩ You: " +
                         telegram.EMAIL[0] + req.original_message[:3000] + telegram.EMAIL[1] + " · 5:58 PM" + i[1])
    meta["card_more_follow"] = [req.original_message[3000:]]
    phone.m.store.set_outbox_meta(int(row["id"]), meta)
    phone.tap(req.id, "more")
    assert "Adds the stations." in phone.last()[0]
    assert len(phone.shown) == 1
    assert_written_for_him(*phone.texts())


def test_a_long_summary_is_a_short_list_and_more_goes_on_over_messages_to_its_last_word(phone):
    long = " ".join(f"Station {n} gets its own table of high and low water." for n in range(140))
    req = merge_of_a_goal(phone.m, summary=long)
    ask(phone.m, req)
    (text, rows), = phone.shown.values()
    assert text.startswith("Approval needed: Merge pull request 75 into club-org/tide-tables")
    assert "Summary:\n• Station 0 gets its own table of high and low water\n• Station 1 " in text and long not in text
    assert "Merging it:" in text and "…" not in text and rows == [["Merge", "Edit"], ["Skip", "More"]]
    phone.tap(req.id, "more")
    whole = " ".join(" ".join(phone.texts()).split())
    assert len(phone.shown) > 1 and long in whole and "…" not in whole


@pytest.mark.parametrize("labels,rows", [
    (["Merge", "Capture proof", "Edit", "Skip", "More"], [["Merge", "Capture proof"], ["Edit", "Skip", "More"]]),
    (["Send", "Draft", "Edit", "Skip"], [["Send", "Draft"], ["Edit", "Skip"]]),
    (["Update and merge", "Skip"], [["Update and merge", "Skip"]]),
])
def test_no_row_has_more_than_three_buttons_or_a_label_too_wide_for_it(labels, rows):
    made = telegram.fit_rows([[{"text": x} for x in labels]])
    assert [[b["text"] for b in r] for r in made] == rows


def test_a_reply_that_is_a_runs_closing_json_reaches_him_as_its_sentence(phone):
    asyncio.run(phone.m.send_to_approver('{"done": true, "progress": "The two stations are on the list.", "found": ""}',
                                         kind="notice"))
    assert telegram.visible(phone.last()[0]) == "The two stations are on the list"


def test_the_guard_leaves_what_he_approves_and_plain_words_alone():
    status = {"confirm": {"tool": "t", "args": {"text": 'Paste {"mode": "slow", "at": 3} into the box.'}}}
    req = types.SimpleNamespace(id=1, status=status, summary="")
    said = 'Send this\n\nPaste {"mode": "slow", "at": 3} into the box.'
    assert plainout.for_owner(said, req) == said
    for plain in ("This is one step of a goal you set in May.", "Nobody asked for this change.",
                  "It costs {about} 5 a month.", '```\n{"mode": "slow"}\n```'):
        assert plainout.for_owner(plain) == plain


def test_no_path_to_his_chat_can_carry_a_prompt(phone):
    asyncio.run(telegram.send_message(OWNER_TG, "Done.\n" + goalwork.EVENT_RULES))
    assert phone.last()[0] == "Done."
