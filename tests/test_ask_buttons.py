"""Choices and approvals reach the owner as buttons, never as numbered text (2026-12-12, after an
approval went out as a numbered list in plain text), and every ask on Telegram carries its buttons, in his own
chat and in a group, where only his own tap counts (2026-12-21). Fictional people and addresses only."""
import asyncio
import json as _json
import types

import pytest as _pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, goals, ownerdelivery, replystyle, schedules
from inkbox_claude.gate import followbuttons as _fb
from inkbox_claude.gate import groupask as _groupask

ASK = "Approve a browser probe of https://example.org/mcp to confirm the server is live?"
NUMBERED = ASK + "\n\n1. Probe it now\n2. Not now"


def test_numbered_answers_are_lifted_from_a_question():
    text, opts = askcard.lift_options(NUMBERED)
    assert text == ASK and opts == ["Probe it now", "Not now"]
    text, opts = askcard.lift_options("Which login?\n\n1. the shared admin\n\n2) Dana adds me")
    assert text == "Which login?" and opts == ["the shared admin", "Dana adds me"]


def test_a_list_that_is_not_a_choice_stays_text():
    assert askcard.lift_options("Steps\n\n1. one\n2. two\n3. three\n4. four\n5. five")[1] == []
    assert askcard.lift_options("1. Probe it now\n2. Not now")[1] == []              # no question above it
    assert askcard.lift_options("Which?\n\n2. b\n3. c")[1] == []                      # does not start at 1
    assert askcard.lift_options("Which?\n\n1. " + "x" * 90 + "\n2. y")[1] == []         # an item is a paragraph


def test_a_goals_choices_are_its_answer_buttons():
    req = types.SimpleNamespace(status={"goal_ask": 4, "choices": ["Probe it now", "Not now"]})
    assert askcard.options_of(req) == ["Probe it now", "Not now"]
    assert askcard.wants_words(req)
    rows = askcard.option_rows(9, askcard.options_of(req))
    assert [b["text"] for r in rows for b in r] == ["Probe it now", "Not now"]
    assert rows[0][1]["callback_data"] == "ask:9:o1"


def test_a_reply_that_lists_answers_gets_buttons():
    shown, choices, listed = replystyle.options_in("Which one first?\n\n1. Probe it now\n2. Not now")
    assert shown == "Which one first?" and choices == ["Probe it now", "Not now"] and listed
    for q in ("Dugout what: open it, check its status, or the Donors tab build?",
              "Pick one: the shared admin, or Dana adds me?"):
        shown, choices, listed = replystyle.options_in(q)
        assert shown == q and len(choices) >= 2 and not listed
    assert replystyle.options_in("Dugout what: open it, check its status, or the Donors tab build?")[1] == [
        "Open it", "Check its status", "The Donors tab build"]


def test_ordinary_questions_and_lists_are_not_turned_into_buttons():
    for text in ("Is it live or down?",
                 "Do you want me to check the logs or restart the service?",
                 "Both pieces finished.\n\n1. AdvancedMD is live.\n2. The test message went out.\n3. Nothing is left.",
                 "Where did you see it?",
                 "The deploy finished. Want the logs?"):
        assert replystyle.options_in(text)[1] == [], text


def test_prepare_puts_the_choices_on_the_message_and_only_on_telegram_in_a_direct_chat():
    meta = {"conversation_kind": "direct"}
    text, out = replystyle.prepare(NUMBERED, "telegram", dict(meta))
    assert text == ASK
    rows = out["telegram_buttons"]
    assert [b["text"] for r in rows for b in r] == ["Probe it now", "Not now"]
    assert [b["callback_data"] for r in rows for b in r] == ["offer:o0", "offer:o1"]
    assert out["reply_options"] == ["Probe it now", "Not now"]
    text, out = replystyle.prepare(NUMBERED, "imessage", dict(meta))
    assert "1. Probe it now" in text and "telegram_buttons" not in out
    text, out = replystyle.prepare(NUMBERED, "telegram", {"conversation_kind": "group"})
    assert "telegram_buttons" not in out and "1. Probe it now" in text


def test_a_tap_on_a_listed_choice_is_that_choice_from_him(monkeypatch):
    edits, said, inbound = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    meta = {"reply_options": ["Open it", "Check its status"],
            "telegram_buttons": [[{"text": "Open it", "callback_data": "offer:o0"},
                                  {"text": "Check its status", "callback_data": "offer:o1"}]]}
    row = {"text": "Dugout what?", "meta_json": __import__("json").dumps(meta)}
    settings = {}

    class Session:
        async def handle_inbound(self, text, mode, m):
            inbound.append((text, mode))

    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, settings=lambda: settings,
                                  set_setting=lambda k, v: settings.__setitem__(k, v))
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store, get=lambda cid: Session())
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "offer:o1"}
    out = asyncio.run(ownerdelivery.tap(mgr, tap))
    assert out["result"] == "started" and inbound == [("Check its status", "telegram")]
    again = asyncio.run(ownerdelivery.tap(mgr, tap))
    assert again["result"] == "already" and len(inbound) == 1
    # An index the message never offered is refused.
    bad = asyncio.run(ownerdelivery.tap(mgr, {**tap, "message_id": "8", "data": "offer:o5"}))
    assert bad["result"] == "unknown" and len(inbound) == 1


def test_tapping_a_goal_answer_button_answers_the_goal(monkeypatch):
    said, edits, decided = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    async def decide(manager, req, answer):
        decided.append((req.id, answer))
        return {"ok": True, "reply": "Got it, going on with that."}

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    monkeypatch.setattr(goals, "decide", decide)
    req = types.SimpleNamespace(id=7, state=goals.ASKED_STATE, status={"goal_ask": 3, "choices": ["Probe it now", "Not now"]})
    row = {"id": 3, "meta_json": '{"ask_request_id": 7, "ask_options": ["Probe it now", "Not now"]}', "text": ASK}
    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, get_request=lambda rid: req,
                                  newest_card=lambda rid: row)
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store)
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "ask:7:o0", "text": ASK}
    out = asyncio.run(askcard.tap(mgr, tap))
    assert out["result"] == "answered" and decided == [(7, "Probe it now")]
    assert edits and edits[-1].endswith("Probe it now")


# -- every ask on Telegram carries its buttons, in his own chat and in a group (2026-12-21) ----------------------
#
# The owner, 2026-12-21, about a schedule's question a group got as plain text, answered only by typing "yes" with a
# mention: "this should have came with a button. in fact all of these should come with a button. it should be a
# determinsitic thing." Every ask Blatbot puts on Telegram goes through one of the send paths below; each lays its
# buttons on by code. In a group only his own verified tap counts (the Telegram user id Telegram stamps on the tap),
# on the newest message of an ask still open, once; anyone else's tap gets one short line and changes nothing.
# Real manager, ScheduleService and store; the channel and Telegram are recording fakes. Made-up people and groups.

_OWNER = "42"
_OTHER = "555001"
_GROUP_ID = "-100777"
_GROUP = f"tg:{_GROUP_ID}"
_DIRECT = {"telegram_chat_id": _OWNER, "telegram_user_id": _OWNER, "sender": f"telegram:{_OWNER}",
           "conversation_kind": "direct"}
_IN_GROUP = {"telegram_chat_id": _GROUP_ID, "telegram_user_id": _OWNER, "sender": f"telegram:{_OWNER}",
             "conversation_kind": "group", "group_title": "Garden Club", "addressed": True}

# The kinds of ask that have answers to tap, by the stamp their message carries.
_ASK_STAMPS = ("ask_schedule_id", "ask_request_id")


def asks_without_buttons(sent):
    """THE check (deterministic, by code): every ask sent on Telegram that has answers carries its buttons. An ask
    is a message of kind approval stamped with what it asks about; a piece of a long card under it carries none."""
    missing = []
    for target, text, mode, meta in sent:
        meta = meta or {}
        if mode != "telegram" or meta.get("card_piece") or not any(meta.get(k) for k in _ASK_STAMPS):
            continue
        if not meta.get("telegram_buttons"):
            missing.append((target, text.split("\n", 1)[0]))
    return missing


def _owner_manager(tmp_path, monkeypatch):
    from tests.test_schedule_flow import make_manager
    monkeypatch.setenv("GATE_APPROVER_TELEGRAM_ID", _OWNER)
    m, sent = make_manager(tmp_path)
    m.approver_conv = ""
    m.approver_telegram_id = _OWNER
    m.store.set_thread(_GROUP, "idle", mode="telegram", meta=dict(_IN_GROUP))
    return m, sent


class _Telegram:
    def __init__(self, monkeypatch):
        self.edits, self.said = [], []

        async def edit(chat_id, message_id, text, buttons=None, html=False):
            self.edits.append((str(chat_id), str(message_id), text, buttons or []))

        async def answer(callback_id, text=""):
            self.said.append(text)

        monkeypatch.setattr(telegram, "edit_message", edit)
        monkeypatch.setattr(telegram, "answer_tap", answer)


async def _propose(m, *, chat, meta, title="Seed swap reminder"):
    from inkbox_claude.gate.router import RouterOutput, ScheduleProposal

    out = RouterOutput(reply="", request=None, schedule=ScheduleProposal(
        title=title, prompt="Post a reminder about the seed swap in the group.", cadence_kind="once",
        cadence={"at": "2031-03-07T09:00:00"}, timezone="America/New_York", scopes=["stored_files"]))

    class _Router:
        async def route(self, **kw):
            return out.model_copy(deep=True)

        async def plan_query(self, **kw):
            return None

    m.router = _Router()
    await m.get(chat).handle_inbound("@helper remind the club about the seed swap on march 7 at 9am",
                                     mode="telegram", meta=dict(meta))
    await asyncio.sleep(0.05)
    return [s for s in m.store.schedules(states=["proposed"]) if s.title == title][0]


def _question(sent, schedule_id):
    for target, text, mode, meta in reversed(sent):
        if (meta or {}).get("ask_schedule_id") == schedule_id and mode == "telegram" and (
                meta or {}).get("telegram_buttons"):
            return target, text, meta
    raise AssertionError("no question with buttons was sent")


def _delivered(m, target, text, meta, mid):
    """The message as Telegram took it: its outbox row, known by its chat and message id."""
    chat = target.removeprefix("tg:")
    row = m.store.add_outbox(target, target, "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{chat}:{mid}")
    return row


def _tap(data_, *, mid, who=_OWNER, chat=_GROUP_ID, chat_type="supergroup", tid="t"):
    return {"id": tid, "from_id": who, "is_bot": False, "chat_id": chat, "chat_type": chat_type,
            "message_id": str(mid), "data": data_}


@_pytest.mark.asyncio
@_pytest.mark.parametrize("where", ["his own chat", "a group"])
async def test_a_schedules_question_carries_its_buttons_in_his_chat_and_in_a_group(tmp_path, monkeypatch, where):
    m, sent = _owner_manager(tmp_path, monkeypatch)
    chat, meta = (f"tg:{_OWNER}", _DIRECT) if where == "his own chat" else (_GROUP, _IN_GROUP)
    schedule = await _propose(m, chat=chat, meta=meta)
    target, text, qmeta = _question(sent, schedule.id)
    assert target == chat                                   # asked where he asked: routing unchanged
    assert [b["callback_data"] for r in qmeta["telegram_buttons"] for b in r] == [
        f"whichs:{schedule.id}:yes", f"whichs:{schedule.id}:edit", f"whichs:{schedule.id}:no"]
    assert text.startswith(f'Set up "{schedule.title}"?')
    assert asks_without_buttons(sent) == []
    await m.close_all()


@_pytest.mark.asyncio
async def test_in_a_group_only_his_tap_answers_the_question_once_and_the_card_says_what_happened(
        tmp_path, monkeypatch):
    m, sent = _owner_manager(tmp_path, monkeypatch)
    tg = _Telegram(monkeypatch)
    schedule = await _propose(m, chat=_GROUP, meta=_IN_GROUP)
    target, text, qmeta = _question(sent, schedule.id)
    _delivered(m, target, text, qmeta, mid=31)
    yes = f"whichs:{schedule.id}:yes"

    # Anyone else in the group: one short line, nothing changes, the card keeps its buttons.
    out = await _fb.tap(m, _tap(yes, mid=31, who=_OTHER))
    assert out["result"] == "refused" and tg.said == ["Only the owner can answer this."]
    assert m.store.get_schedule(schedule.id).state == "proposed" and tg.edits == []
    out = await _fb.tap(m, {**_tap(yes, mid=31, who=_OWNER), "is_bot": True})
    assert out["result"] == "refused" and m.store.get_schedule(schedule.id).state == "proposed"

    # His tap: the same decision as his typed yes; the card in the group shows what happened, buttons gone.
    before = len(sent)
    out = await _fb.tap(m, _tap(yes, mid=31))
    assert out["result"] == "handled"
    assert m.store.get_schedule(schedule.id).state == "active"
    chat, mid, shown, buttons = tg.edits[-1]
    assert (chat, mid, buttons) == (_GROUP_ID, "31", [])
    assert shown.startswith("Set up for ") and shown.split("\n\n", 1)[1] == text.split("\n\n", 1)[1]
    assert len(sent) == before                              # the edited card is the answer; nothing new posted
    stored = _json.loads(m.store.outbox_by_provider_id(f"tg:{_GROUP_ID}:31")["meta_json"])
    assert stored["telegram_buttons"] == []

    # Again, or Skip after it: answered once; nothing more changes.
    again = await _fb.tap(m, _tap(yes, mid=31, tid="t2"))
    assert again["result"] == "already" and tg.said[-1] == "Already answered."
    skip = await _fb.tap(m, _tap(f"whichs:{schedule.id}:no", mid=31, tid="t3"))
    assert skip["result"] == "already" and m.store.get_schedule(schedule.id).state == "active"
    await m.close_all()


@_pytest.mark.asyncio
async def test_in_a_group_skip_is_his_typed_no_and_an_older_question_cannot_be_tapped(tmp_path, monkeypatch):
    m, sent = _owner_manager(tmp_path, monkeypatch)
    tg = _Telegram(monkeypatch)
    schedule = await _propose(m, chat=_GROUP, meta=_IN_GROUP)
    target, text, qmeta = _question(sent, schedule.id)
    _delivered(m, target, text, qmeta, mid=40)
    # Asked again (an edit to it): the older message loses its buttons, only the newest can be answered.
    await m.schedules._ask(m.store.get_schedule(schedule.id), text)
    _t, text2, qmeta2 = _question(sent, schedule.id)
    _delivered(m, target, text2, qmeta2, mid=41)
    old = await _fb.tap(m, _tap(f"whichs:{schedule.id}:yes", mid=40))
    assert old["result"] == "unknown" and m.store.get_schedule(schedule.id).state == "proposed"
    out = await _fb.tap(m, _tap(f"whichs:{schedule.id}:no", mid=41))
    assert out["result"] == "handled" and m.store.get_schedule(schedule.id).state == "ended"
    assert tg.edits[-1][:2] == (_GROUP_ID, "41") and tg.edits[-1][2].startswith("Skipped.")
    await m.close_all()


@_pytest.mark.asyncio
async def test_in_a_group_edit_asks_there_and_his_next_words_there_change_it(tmp_path, monkeypatch):
    m, sent = _owner_manager(tmp_path, monkeypatch)
    tg = _Telegram(monkeypatch)
    schedule = await _propose(m, chat=_GROUP, meta=_IN_GROUP)
    target, text, qmeta = _question(sent, schedule.id)
    _delivered(m, target, text, qmeta, mid=50)
    out = await _fb.tap(m, _tap(f"whichs:{schedule.id}:edit", mid=50))
    assert out["result"] == "editing" and tg.said[-1] == "Editing"
    assert sent[-1][0] == _GROUP and sent[-1][1] == schedules.EDIT_QUESTION
    # The router hears, in that group, which question his next words change; in his own chat it does not.
    assert "(he tapped Edit on it" in m.get(_GROUP)._schedules_context()
    assert "(he tapped Edit on it" not in m.get(f"tg:{_OWNER}")._schedules_context()
    await m.close_all()


def _held_request(m, chat, *, schedule_id):
    tid = m.store.create_task("Seed swap", [])["id"]
    req = m.store.create_request(chat_id=chat, sender=f"telegram:{_OWNER}", sender_name="Sam Owner",
                                 mode="telegram", subject="", original_message="seed swap reminder",
                                 summary="Seed swap reminder", scopes=["web"], prompt="p", state="running",
                                 task_id=tid, schedule_id=schedule_id)
    status = {"confirm": {"tool": "mcp__inkbox__send_email",
                          "args": {"to": ["members@garden-club.example"], "subject": "Seed swap",
                                   "body": "The seed swap is on March 7 at 9am."},
                          "about": ["Email the club about the seed swap"]}}
    m.store.set_state(req.id, "pending", status=status)
    return m.store.get_request(req.id)


@_pytest.mark.asyncio
@_pytest.mark.parametrize("where", ["his own chat", "a group"])
async def test_a_scheduled_runs_held_call_is_asked_with_its_buttons(tmp_path, monkeypatch, where):
    # A scheduled run's held write asks on its schedule's own chat (manager.ask_confirmation): it used to go as
    # words only, in his own chat as well as in a group.
    m, sent = _owner_manager(tmp_path, monkeypatch)
    chat, meta = (f"tg:{_OWNER}", _DIRECT) if where == "his own chat" else (_GROUP, _IN_GROUP)
    schedule = await _propose(m, chat=chat, meta=meta)
    await m.schedules.decide(schedule.id, True)
    req = _held_request(m, schedule.chat_id, schedule_id=schedule.id)
    sent.clear()
    await m.send_schedule_notice(m.store.get_schedule(schedule.id), "Email the club about the seed swap",
                                 kind="approval", ask=req.id)
    cards = [(t, x, mo, me) for t, x, mo, me in sent if (me or {}).get("ask_request_id") == req.id
             and not (me or {}).get("card_piece")]
    assert len(cards) == 1
    target, _text, mode, cmeta = cards[0]
    assert (target, mode) == (chat, "telegram")
    data_ = [b["callback_data"] for r in cmeta["telegram_buttons"] for b in r]
    assert f"ask:{req.id}:yes" in data_ and f"ask:{req.id}:no" in data_
    assert cmeta["card_for"] == f"#{req.id}"
    if where == "a group":
        # Edit and Always allow are his own chat's; the card is marked as posted in the group.
        assert not any(d.endswith((":edit", ":always")) for d in data_)
        assert cmeta.get("group_ask") is True
    assert asks_without_buttons(sent) == []
    await m.close_all()


@_pytest.mark.asyncio
async def test_in_a_group_only_his_tap_on_a_held_call_counts_and_goes_where_his_private_tap_goes(
        tmp_path, monkeypatch):
    m, sent = _owner_manager(tmp_path, monkeypatch)
    tg = _Telegram(monkeypatch)
    schedule = await _propose(m, chat=_GROUP, meta=_IN_GROUP)
    await m.schedules.decide(schedule.id, True)
    req = _held_request(m, schedule.chat_id, schedule_id=schedule.id)
    sent.clear()
    await m.send_schedule_notice(m.store.get_schedule(schedule.id), "Email the club about the seed swap",
                                 kind="approval", ask=req.id)
    target, text, _mode, cmeta = [s for s in sent if (s[3] or {}).get("card_for") == f"#{req.id}"][0]
    _delivered(m, target, text, cmeta, mid=60)
    answered = []

    async def answered_with(manager, r, t, choice, option, text=""):
        # The one function his tap in his own chat also reaches: the answer as an inbox event (cardanswer).
        answered.append((r.id, choice, str(t.get("chat_id"))))
        return {"ok": True}

    monkeypatch.setattr(askcard, "_answered", answered_with)
    yes = f"ask:{req.id}:yes"
    out = await askcard.tap(m, _tap(yes, mid=60, who=_OTHER))
    assert out["result"] == "refused" and tg.said[-1] == "Only the owner can answer this." and answered == []
    # Edit and Always allow are not offered in a group, and a button the message does not carry is not taken.
    for choice in ("edit", "always"):
        out = await askcard.tap(m, _tap(f"ask:{req.id}:{choice}", mid=60, tid=choice))
        assert out["result"] == "refused" and answered == []
    out = await askcard.tap(m, _tap(yes, mid=60, tid="t9"))
    assert out["result"] == "approved" and answered == [(req.id, "yes", _GROUP_ID)]
    assert m.store.get_request(req.id).state == "pending"   # carried out by the answer's own step, not the tap
    await m.close_all()


def test_a_group_tap_is_allowed_only_from_the_owner_on_a_card_posted_in_that_group():
    row = {"meta_json": _json.dumps({"group_ask": True, "telegram_buttons": []})}
    base = {"from_id": _OWNER, "is_bot": False, "chat_type": "supergroup"}
    assert _groupask.tap_allowed(_OWNER, base, row)
    assert not _groupask.tap_allowed(_OWNER, {**base, "from_id": _OTHER}, row)
    assert not _groupask.tap_allowed(_OWNER, {**base, "is_bot": True}, row)
    assert not _groupask.tap_allowed(_OWNER, {**base, "chat_type": "private"}, row)
    assert not _groupask.tap_allowed(_OWNER, base, {"meta_json": "{}"})
    assert not _groupask.tap_allowed("", base, row)


def test_the_check_catches_an_ask_sent_without_its_buttons():
    sent = [("tg:-1", "Set up \"Seed swap\"?\n\nWhen: Fri", "telegram", {"ask_schedule_id": 3}),
            ("tg:-1", "Run it?", "telegram", {"ask_request_id": 4, "telegram_buttons": [[{"text": "Run"}]]}),
            ("tg:-1", "the rest of it", "telegram", {"ask_request_id": 4, "card_piece": True}),
            ("imessage:x", "Set up?", "imessage", {"ask_schedule_id": 3}),
            ("tg:-1", "Done.", "telegram", {})]
    assert asks_without_buttons(sent) == [("tg:-1", 'Set up "Seed swap"?')]


def test_a_long_schedule_name_keeps_its_whole_question_line():
    # 2026-12-21: a proposal whose name ran past the header rule's word count went out as 'Update for you: Set up
    # "Send spring schedule' (cut mid-name, no closing quote, no question mark). Its first line is its own template.
    from inkbox_claude.gate import schedprop
    name = "Send the spring schedule to the Garden Club Spring 2031 Board chat"
    schedule = types.SimpleNamespace(title=name, cadence_kind="once", cadence={"at": "2031-01-05T09:00:00"},
                                     timezone="America/New_York", scopes=["stored_files"], report_every_time=False,
                                     until=None, origin_chat_id="", report_mode="")
    assert schedprop.format_proposal(schedule).split("\n", 1)[0] == f'Set up "{name}"?'
    change = schedprop.format_change(schedule, {"prompt": "Post it in the group."})
    assert change.split("\n", 1)[0] == f"Change {name}?"


# -- every goal ask carries its buttons (2026-12-21) ---------------------------------------------------------------
#
# The brief, item D: anything a goal makes Blatbot ask him comes with buttons. The goal asks the gateway sends are a
# goal's one question (goalbeat.ask_once: its answers, then Drop this goal), a write a goal step holds and a goal
# tool's held change (manager.ask_confirmation: the card's own buttons), and a proposed goal
# (test_suggestions_telegram: Take on / Skip / More). A failed step is not sent to him as a message (he hears about a
# goal only when it is taken on, needs his yes, is met, is blocked on him or goes off track); its Retry and Skip are
# on the goal's card on the console. Made-up goals only.

def test_every_goal_ask_carries_its_buttons(tmp_path, monkeypatch):
    from tests import cardcases
    from tests.test_goal_tools import ADD, GOAL, _shop
    from inkbox_claude.gate import goalbeat
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    g = _shop(m)
    asked = asyncio.run(goalbeat.ask_once(m, goals.get(m.store, g["id"]),
                                          "Which supplier should I order the first stock from?",
                                          ["Green Leaf Wholesale", "Seed Barn"]))
    step = cardcases.held(m, "order the first stock", "mcp__inkbox__send_email",
                          {"to": ["orders@green-leaf.example"], "subject": "First order",
                           "body": "Please send the spring starter pack."})
    change = cardcases.held(m, "add a step after fit out the shop: paint the sign", ADD,
                            {"goal": GOAL, "step": "Paint the sign", "after": ["Fit out the shop"], "hours": 2})
    assert asked and asks_without_buttons(sent) == []

    def buttons(rid):
        metas = [me for _t, _x, mo, me in sent if (me or {}).get("ask_request_id") == rid
                 and not (me or {}).get("card_piece")]
        assert metas, rid
        return [b["text"] for r in metas[-1]["telegram_buttons"] for b in r]

    assert buttons(asked)[:3] == ["Green Leaf Wholesale", "Seed Barn", goals.DROP_GOAL]
    assert buttons(step.id) and buttons(change.id)[:3] == ["Add step", "Edit", "Skip"]


def test_the_check_catches_a_goal_question_sent_without_its_buttons():
    sent = [("tg:42", "Open the garden shop. Which supplier?", "telegram", {"ask_request_id": 9})]
    assert asks_without_buttons(sent) == [("tg:42", "Open the garden shop. Which supplier?")]
