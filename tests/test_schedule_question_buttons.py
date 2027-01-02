"""A schedule's question carries buttons, and a plain reminder to himself never needs one.

The owner, 2026-12-17, about a "Set up ...?" question that came as plain text: "this should have buttons too".
- The question for a new schedule or reminder is one card with one row of buttons: the action ("Set up", or "Remind
  me" when it only messages him), Edit, Skip; a change to one he already has: Change, Edit, Skip.
- A tap does what his typed word does (the same decide), from the owner, in his own chat, once. Edit asks what to
  change in one line and his next words there change it. After an answer the card says what happened, keeps its
  facts and loses its buttons, whether he tapped or typed.
- "When" says each moment once. "It will" for a schedule that only messages him: "remind you here".
- "Remind me ... to <X>" is his to do: it only messages him and starts at once. "<X> for me" still asks.

Real manager, ScheduleService, schedprop, store; only the router's output, Telegram and the transport are faked.
Made-up people and events only."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import followbuttons, schedprop, schedules
from inkbox_claude.gate.router import RouterOutput, ScheduleCommand, ScheduleProposal
from tests.test_schedule_flow import make_manager
from tests.quiet import until_quiet

OWNER = "42"
TG_META = {"telegram_chat_id": OWNER, "telegram_user_id": OWNER, "sender": f"telegram:{OWNER}",
           "conversation_kind": "direct"}
TZ = "America/New_York"
EXPECTED = json.loads((Path(__file__).parent / "fixtures" / "card_templates.json").read_text())


class Telegram:
    """What Telegram was asked to show: every edit of a message, every answer to a tap."""

    def __init__(self, monkeypatch):
        self.edits, self.said = [], []

        async def edit(chat_id, message_id, text, buttons=None, html=False):
            self.edits.append(SimpleNamespace(chat=str(chat_id), mid=str(message_id), text=text,
                                              buttons=buttons or []))

        async def answer(callback_id, text=""):
            self.said.append(text)

        monkeypatch.setattr(telegram, "edit_message", edit)
        monkeypatch.setattr(telegram, "answer_tap", answer)


def owner_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_APPROVER_TELEGRAM_ID", OWNER)
    m, sent = make_manager(tmp_path)
    m.approver_conv = ""
    m.approver_telegram_id = OWNER
    return m, sent


def answer_with(m, out):
    class _Router:
        async def route(self, **kw):
            return out.model_copy(deep=True)

        async def plan_query(self, **kw):
            return None

    m.router = _Router()


async def say(m, words, out=None):
    """His message in his own Telegram chat with the bot, the router reading it as `out`."""
    if out is not None:
        answer_with(m, out)
    await m.get(f"tg:{OWNER}").handle_inbound(words, mode="telegram", meta=dict(TG_META))
    await until_quiet()


def asks(title, prompt, kind, cadence, scopes):
    return RouterOutput(reply="", request=None, schedule=ScheduleProposal(
        title=title, prompt=prompt, cadence_kind=kind, cadence=cadence, timezone=TZ, scopes=scopes))


def in_days(days, hour=9):
    at = (datetime.now(ZoneInfo(TZ)) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return at.replace(tzinfo=None).isoformat()


def card_of(sent, schedule_id):
    """The newest question sent about this schedule: (text, meta)."""
    for _target, text, _mode, meta in reversed(sent):
        if (meta or {}).get("ask_schedule_id") == schedule_id and (meta or {}).get("telegram_buttons"):
            return text, meta
    raise AssertionError("no question with buttons was sent")


def labels(meta):
    return [b["text"] for row in meta.get("telegram_buttons") or [] for b in row]


def data(meta):
    return [b["callback_data"] for row in meta.get("telegram_buttons") or [] for b in row]


def delivered(m, text, meta, mid="17"):
    """The question as it stands once Telegram took it: its outbox row, known by its message id."""
    row = m.store.add_outbox(f"tg:{OWNER}", f"tg:{OWNER}", "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER}:{mid}")
    return row


def tap(data_, mid="17", who=OWNER, chat=OWNER, chat_type="private"):
    return {"id": "t", "from_id": who, "is_bot": False, "chat_id": chat, "chat_type": chat_type,
            "message_id": mid, "data": data_}


async def proposed_one_off(m, sent):
    """'On the 20th, follow up with Sam for me': the assistant is to do it, with a write, so it asks."""
    await say(m, "on the 20th follow up with Sam Rivera about the spring fair registration for me",
              asks("Follow up with Sam Rivera", "Follow up with Sam Rivera about the spring fair registration.",
                   "once", {"at": in_days(3)}, ["stored_files"]))
    schedule = m.store.schedules(states=["proposed"])[0]
    return schedule, card_of(sent, schedule.id)


# -- the card and its buttons -----------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_new_one_off_asks_with_set_up_edit_skip(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    assert labels(meta) == ["Set up", "Edit", "Skip"]
    assert data(meta) == [f"whichs:{schedule.id}:yes", f"whichs:{schedule.id}:edit", f"whichs:{schedule.id}:no"]
    assert text.startswith('Set up "Follow up with Sam Rivera"?')
    assert f"It will: {schedprop.label('stored_files')}\n" in text


@pytest.mark.asyncio
async def test_a_repeating_reminder_asks_with_remind_me_and_a_repeating_schedule_with_set_up(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    await say(m, "remind me every monday at 9am to send the club newsletter",
              asks("Club newsletter", "Remind him to send the club newsletter.", "weekly",
                   {"day": "mon", "time": "09:00"}, ["stored_files"]))
    reminder = m.store.schedules(states=["proposed"])[0]
    text, meta = card_of(sent, reminder.id)
    # His own reminder: nothing beyond messaging him, whatever the router suggested; repeating, so it asks.
    assert reminder.scopes == []
    assert labels(meta) == ["Remind me", "Edit", "Skip"]
    assert "It will: remind you here" in text and "When: Mondays at 9:00 AM\n" in text

    await say(m, "every 4 hours check the team page",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 240}, ["web"]))
    watch = [s for s in m.store.schedules(states=["proposed"]) if s.id != reminder.id][0]
    assert labels(card_of(sent, watch.id)[1]) == ["Set up", "Edit", "Skip"]


@pytest.mark.asyncio
async def test_a_change_to_one_he_has_asks_with_change_edit_skip(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    await say(m, "every 4 hours check the team page",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 240}, ["web"]))
    schedule = m.store.schedules(states=["proposed"])[0]
    await m.schedules.decide(schedule.id, True)
    await m.schedules.edit(schedule.id, owner=True, changes={"prompt": "Check the team page and the scores page."})
    text, meta = card_of(sent, schedule.id)
    assert labels(meta) == ["Change", "Edit", "Skip"]
    assert text.startswith("Change Team page watch?")


@pytest.mark.asyncio
async def test_a_channel_without_buttons_gets_the_same_card_and_its_reply_line(tmp_path):
    from inkbox_claude.gate import ownertext
    from tests.test_schedule_flow import _propose_via_manager
    m, sent = make_manager(tmp_path)
    await _propose_via_manager(m, title="Team page watch", said="every 4 hours check the team page",
                               scopes=["web"])
    schedule = m.store.schedules(states=["proposed"])[0]
    _target, text, mode, meta = sent[-1]
    assert mode == "imessage" and not meta.get("telegram_buttons")
    # The reply line ask cards use on a channel without buttons (ownertext.reply_handle: none; his typed yes, no
    # or edit, a tapback or an inline reply answers it): the card is the same words.
    assert text == schedprop.format_proposal(schedule) + ownertext.reply_handle(schedule.id)


# -- taps -------------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_set_up_tap_is_the_typed_yes_and_the_card_says_what_happened(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    delivered(m, text, meta)
    before = len(sent)
    out = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes"))
    assert out["result"] == "handled"
    after = m.store.get_schedule(schedule.id)
    assert after.state == "active"
    shown = tg.edits[-1]
    assert shown.buttons == []
    head, facts = shown.text.split("\n\n", 1)
    assert head == f"Set up for {schedprop._day_time(after.next_run, after.timezone)}."
    assert facts == text.split("\n\n", 1)[1]           # the facts stay
    assert len(sent) == before                         # the edited card is the answer to a tap

    # A second tap changes nothing and says it was already answered.
    again = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes"))
    assert again["result"] == "already" and tg.said[-1] == "Already answered."
    assert m.store.get_schedule(schedule.id).state == "active"


@pytest.mark.asyncio
async def test_skip_tap_is_the_typed_no(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    delivered(m, text, meta)
    await followbuttons.tap(m, tap(f"whichs:{schedule.id}:no"))
    assert m.store.get_schedule(schedule.id).state == "ended"
    assert tg.edits[-1].text.split("\n\n", 1)[0] == "Skipped." and tg.edits[-1].buttons == []


@pytest.mark.asyncio
async def test_change_tap_applies_the_change(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    await say(m, "every 4 hours check the team page",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 240}, ["web"]))
    schedule = m.store.schedules(states=["proposed"])[0]
    await m.schedules.decide(schedule.id, True)
    await m.schedules.edit(schedule.id, owner=True, changes={"prompt": "Check the team page and the scores page."})
    text, meta = card_of(sent, schedule.id)
    delivered(m, text, meta, mid="18")
    await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes", mid="18"))
    after = m.store.get_schedule(schedule.id)
    assert after.state == "active" and after.prompt == "Check the team page and the scores page."
    assert tg.edits[-1].text.startswith("Changed. Next run ")


@pytest.mark.asyncio
async def test_a_tap_from_anyone_else_or_outside_his_chat_is_refused(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    delivered(m, text, meta)
    out = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes", who="99"))
    assert out["result"] == "refused"
    out = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes", who="99", chat="-1007", chat_type="group"))
    assert out["result"] == "refused"
    # His own tap in a group counts only on a question posted in that group (tests/test_ask_buttons.py): this
    # question is in his own chat, so a tap from another chat finds no such message and changes nothing.
    out = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:yes", chat="-1007", chat_type="group"))
    assert out["result"] == "unknown"
    assert m.store.get_schedule(schedule.id).state == "proposed"
    assert tg.said == ["Only the owner can answer this.", "Only the owner can answer this.",
                       "This action is no longer available."]


@pytest.mark.asyncio
async def test_typed_yes_still_works_and_edits_the_card(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    delivered(m, text, meta)
    await say(m, "yes")
    after = m.store.get_schedule(schedule.id)
    assert after.state == "active"
    assert tg.edits[-1].text.startswith("Set up for ") and tg.edits[-1].buttons == []
    assert sent[-1][1].startswith('Scheduled "')    # typed: the line in the chat still follows

    # A late yes on the answered question changes nothing and says so.
    await say(m, "yes")
    assert sent[-1][1] == "Already answered."
    assert m.store.get_schedule(schedule.id).state == "active"


@pytest.mark.asyncio
async def test_a_typed_button_label_is_the_tap(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    Telegram(monkeypatch)
    schedule, (text, meta) = await proposed_one_off(m, sent)
    delivered(m, text, meta)
    await say(m, "Skip")
    assert m.store.get_schedule(schedule.id).state == "ended"


# -- Edit -------------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_edit_asks_what_to_change_and_his_next_words_change_it(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    tg = Telegram(monkeypatch)
    await say(m, "every 4 hours check the team page",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 240}, ["web"]))
    schedule = m.store.schedules(states=["proposed"])[0]
    text, meta = card_of(sent, schedule.id)
    delivered(m, text, meta)
    out = await followbuttons.tap(m, tap(f"whichs:{schedule.id}:edit"))
    assert out["result"] == "editing" and tg.said[-1] == "Editing"
    assert sent[-1][1] == schedules.EDIT_QUESTION
    assert m.schedules.editing().id == schedule.id
    # The router is told which question his next words change.
    assert '(he tapped Edit on it' in m.get(f"tg:{OWNER}")._schedules_context()

    await say(m, "make it daily at 10am instead", RouterOutput(reply="", request=None, schedule_command=ScheduleCommand(
        action="change", target=None, changes={"cadence_kind": "daily", "cadence": {"time": "10:00"}})))
    changed = m.store.get_schedule(schedule.id)
    assert changed.state == "proposed" and changed.cadence_kind == "daily"
    new_text, new_meta = card_of(sent, schedule.id)
    assert new_text != text and "When: daily at 10:00 AM\n" in new_text
    assert labels(new_meta) == ["Set up", "Edit", "Skip"]
    assert m.schedules.editing() is None
    # The old question lost its buttons: only the newest can be answered.
    assert json.loads(m.store.outbox_by_provider_id(f"tg:{OWNER}:17")["meta_json"])["telegram_buttons"] == []


@pytest.mark.asyncio
async def test_his_words_after_edit_read_as_a_new_schedule_change_the_waiting_one(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    Telegram(monkeypatch)
    await say(m, "every 4 hours check the team page",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 240}, ["web"]))
    schedule = m.store.schedules(states=["proposed"])[0]
    await m.schedules.ask_edit(schedule.id)
    await say(m, "every 2 hours instead",
              asks("Team page watch", "Check the team page.", "every", {"minutes": 120}, ["web"]))
    open_ = m.store.schedules(states=["proposed"])
    assert [s.id for s in open_] == [schedule.id] and open_[0].cadence["minutes"] == 120


# -- "When" says each moment once ---------------------------------------------------------------------------------

def _schedule(**kw):
    base = dict(title="Follow up with Sam Rivera", cadence_kind="once", cadence={"at": "2026-12-20T09:00:00"},
                timezone=TZ, scopes=[], report_every_time=True, until=None, origin_chat_id="", report_mode="")
    base.update(kw)
    return SimpleNamespace(**base)


def _fixed_now(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, tzinfo=ZoneInfo(TZ)).timestamp()
    monkeypatch.setattr(schedprop, "time", SimpleNamespace(time=lambda: now))


def test_when_states_a_one_off_moment_once(monkeypatch):
    _fixed_now(monkeypatch)
    text = schedprop.format_proposal(_schedule())
    assert "When: Sun Dec 20 at 9:00 AM\n" in text
    assert "once on" not in text and "starting" not in text


def test_when_names_the_first_run_only_when_the_cadence_does_not(monkeypatch):
    _fixed_now(monkeypatch)
    daily = schedprop.format_proposal(_schedule(cadence_kind="daily", cadence={"time": "08:00"}))
    assert "When: daily at 8:00 AM\n" in daily
    later = schedprop.format_proposal(_schedule(cadence_kind="daily", cadence={
        "time": "08:00", "not_before": datetime(2027, 1, 4, 8, 0, tzinfo=ZoneInfo(TZ)).timestamp()}))
    assert "When: daily at 8:00 AM, starting " in later
    every = schedprop.format_proposal(_schedule(cadence_kind="every", cadence={"minutes": 240}))
    assert "When: every 4 hours, starting " in every


def test_a_year_other_than_this_one_is_named(monkeypatch):
    _fixed_now(monkeypatch)
    assert "When: Mon Jan 4, 2027 at 9:00 AM\n" in schedprop.format_proposal(
        _schedule(cadence={"at": "2027-01-04T09:00:00"}))


# -- the cards, whole (tests/fixtures/card_templates.json) ---------------------------------------------------------

def _cards(monkeypatch):
    _fixed_now(monkeypatch)
    one_off = _schedule(scopes=["stored_files"])
    reminder = _schedule(title="Club newsletter", cadence_kind="weekly", cadence={"day": "mon", "time": "09:00"})
    change = _schedule(title="Team page watch", cadence_kind="weekly", cadence={"day": "fri", "time": "16:00"},
                       scopes=["web"], report_every_time=False)
    return {
        "schedule: one-off": (schedprop.format_proposal(one_off), schedprop.action_kind(one_off)),
        "schedule: repeating reminder": (schedprop.format_proposal(reminder), schedprop.action_kind(reminder)),
        "schedule: change": (schedprop.format_change(change, {"prompt": "Check the team page and the scores page."}),
                             schedprop.action_kind(change, change=True)),
    }


@pytest.mark.parametrize("kind", ["schedule: one-off", "schedule: repeating reminder", "schedule: change"])
def test_each_schedule_card_is_its_template_whole(kind, monkeypatch):
    text, action = _cards(monkeypatch)[kind]
    want = EXPECTED[kind]
    assert text == want["telegram"] == want["imessage"]
    assert [b["text"] for row in schedprop.card_buttons(7, action) for b in row] == want["buttons"]


# -- a plain reminder to himself never needs the question ----------------------------------------------------------

@pytest.mark.asyncio
async def test_remind_me_to_follow_up_starts_with_no_question_and_no_send(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    words = "remind me on december 20th to follow up with Sam Rivera about the spring fair registration"
    # The router suggested a write for it, as it did live: his own reminder needs none.
    await say(m, words, asks("Follow up with Sam Rivera about the spring fair registration",
                             "Follow up with Sam Rivera about the spring fair registration.",
                             "once", {"at": in_days(3)}, ["stored_files"]))
    assert m.store.schedules(states=["proposed"]) == []
    schedule = m.store.schedules(states=["active"])[0]
    assert schedule.scopes == []
    assert "do not contact anyone" in schedule.prompt and "follow up with Sam Rivera" in schedule.prompt
    assert sent[-1][1].startswith('Scheduled "')
    assert not any((meta or {}).get("telegram_buttons") for *_rest, meta in sent)


@pytest.mark.asyncio
async def test_follow_up_for_me_on_the_20th_asks_with_buttons(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    schedule, (_text, meta) = await proposed_one_off(m, sent)
    assert schedule.state == "proposed" and schedule.scopes == ["stored_files"]
    assert labels(meta) == ["Set up", "Edit", "Skip"]


@pytest.mark.parametrize("words,task", [
    ("remind me on december 20th to follow up with Sam Rivera about the spring fair registration",
     "follow up with Sam Rivera about the spring fair registration"),
    ("Remind me tomorrow at 9am to email Dana the volunteer form", "email Dana the volunteer form"),
    ("can you remind me in 2 hours about the bake sale order", "the bake sale order"),
    ("remind me friday to file the club budget", "file the club budget"),
])
def test_a_plain_reminder_is_read_from_his_words(words, task):
    assert schedprop.reminder_task(words) == task


@pytest.mark.parametrize("words", [
    "on the 20th, follow up with Sam Rivera for me",
    "send Dana the volunteer form on Friday",
    "remind me to follow up with Sam Rivera",                    # no time: it asks
    "remind me on friday to have you send Dana the form",       # the doing handed to the assistant
    "remind Sam Rivera on friday to bring the banner",          # someone else's reminder
])
def test_anything_else_is_not_a_plain_reminder(words):
    assert schedprop.reminder_task(words) == ""


def test_a_plain_reminder_starts_unasked_only_once():
    assert schedules.starts_unasked("once", [], reminder=True)
    assert not schedules.starts_unasked("weekly", [], reminder=True)
    assert not schedules.starts_unasked("once", [])
    assert not schedules.starts_unasked("once", ["stored_files"], reminder=True)
