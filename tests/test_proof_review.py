"""Approve and Disapprove on a proof that names a checklist box (gate/proofreview.py, gate/tickbox.py).

Approve ticks the box as the owner's own Telegram account, and the people who keep that checklist see the
tick, so nothing here touches Telegram: the checklist bot is a fake (FakeClient, invented deliverables and
boxes), the tick runner is a stub, and every Bot API call is replaced. Throwaway databases, made-up people.
"""
from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import imagetool, localproof, manager as gm, proofreview, tickbox
from inkbox_claude.gate.router import RouterOutput
from test_gate import APPROVER_CONV, FakeExecutor, FakeRouter

OWNER = "777000111"
CAPTION = "Checkout page, desktop and phone"
DELIVERABLE = "SHOP 2. Checkout"
BOX = "Payment form"
# What he is told after his words on a proof that names no sender are kept (never a bare "Noted.").
NOBODY = "Kept with the proof; no sender is on record, so it is not delivered anywhere yet."


# --- a checklist bot that is not Telegram ---------------------------------------------------------

class Button:
    def __init__(self, text, message):
        self.text = text
        self._message = message

    async def click(self):
        self._message.clicks.append(self.text)
        self._message.bot.tapped.append(self.text)
        if self._message.bot.ticks:
            # The bot redraws the checklist: a ticked box leaves the buttons.
            self._message.buttons = [[b for b in row if b is not self] for row in self._message.buttons]


class Message:
    def __init__(self, bot, mid, text, boxes, out=False):
        self.bot, self.id, self.text, self.out, self.clicks = bot, mid, text, out, []
        self.buttons = [[Button(b, self)] for b in boxes] if boxes else None


class FakeClient:
    """iter_messages / get_messages over invented checklist messages, newest first."""

    def __init__(self, messages=None, ticks=True):
        self.tapped, self.ticks = [], ticks
        self.messages = []
        for mid, text, boxes in messages or []:
            self.messages.append(Message(self, mid, text, boxes))

    async def iter_messages(self, bot, limit=80):
        for m in self.messages[:limit]:
            yield m

    async def get_messages(self, bot, ids=None):
        return next((m for m in self.messages if m.id == ids), None)


def checklist(ticks=True):
    return FakeClient([
        (30, "SHOP 2. Checkout: the page that takes payment. 1 of 3 done", ["Payment form", "Receipt email sent to the bu…",
                                                                              "Untick one"]),
        (20, "SHOP 2. Checkout: an older copy of the checklist", ["Payment form", "Receipt email"]),
        (10, "SHOP 3. Courier hand-off", ["Label printed", "Label scanned", "Untick one"]),
    ], ticks=ticks)


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(tickbox, "SETTLE_S", 0)


def tick(client, deliverable, box, mode="tap"):
    return asyncio.run(tickbox.run(client, "shoplist_bot", deliverable, box, mode))


def test_the_box_is_tapped_on_the_newest_copy_and_confirmed_by_reading_it_again():
    c = checklist()
    out = tick(c, "shop 2.  checkout", "payment")
    assert out["result"] == "ticked" and out["box"] == "Payment form"
    assert c.messages[0].clicks == ["Payment form"] and c.messages[1].clicks == []
    assert "Payment form" not in out["boxes"]


def test_zero_or_several_matches_tap_nothing():
    c = checklist()
    assert tick(c, "SHOP 9.", "Payment")["result"] == "no_deliverable"
    assert tick(c, "SHOP 3.", "Label")["result"] == "several_boxes"
    assert tick(c, "SHOP 3.", "Parcel")["result"] == "no_box"
    assert c.tapped == []


def test_the_untick_control_is_never_a_box():
    c = checklist()
    assert tick(c, "SHOP 3.", "Untick")["result"] == "no_box"
    assert tick(c, "SHOP 3.", "Untick one")["result"] == "no_box"
    assert c.tapped == []


def test_a_button_the_bot_cut_short_matches_the_longer_box_text():
    c = checklist()
    out = tick(c, "SHOP 2.", "Receipt email sent to the buyer")
    assert out["result"] == "ticked" and c.tapped == ["Receipt email sent to the bu…"]


def test_a_tap_the_checklist_does_not_show_is_unconfirmed():
    c = checklist(ticks=False)
    assert tick(c, "SHOP 2.", "Payment")["result"] == "unconfirmed"


def test_a_box_already_marked_ticked_is_not_tapped_again():
    c = FakeClient([(5, "SHOP 4. Returns", ["✅ Refund rules", "⬜ Return label"])])
    assert tick(c, "SHOP 4.", "Refund")["result"] == "already_ticked"
    assert tick(c, "SHOP 4.", "Return label")["result"] == "ticked"
    assert c.tapped == ["⬜ Return label"]


def test_list_reads_only():
    c = checklist()
    out = tick(c, "SHOP 3.", "", mode="list")
    assert out == {"result": "listed", "boxes": ["Label printed", "Label scanned", "Untick one"]} and c.tapped == []


def test_the_tap_holds_the_session_lock_file(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_SESSION", str(tmp_path / "account.session"))
    assert tickbox.lock_path() == str(tmp_path / "account.session") + ".lock"
    assert "fcntl.flock(held, fcntl.LOCK_EX)" in Path(tickbox.__file__).read_text()


# --- the proof, its buttons and the taps ----------------------------------------------------------

def make_manager(tmp_path, *, telegram_owner=True):
    sent = []
    ids = itertools.count(500)

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))
        tg = (meta or {}).get("telegram_chat_id")
        return {"id": f"tg:{tg}:{next(ids)}" if tg else f"msg-{next(ids)}"}

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV, approver_phone="+15550100001")
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    if telegram_owner:
        m.approver_telegram_id = OWNER
    m.router = FakeRouter()
    m.router.next = RouterOutput(reply="On it.", request=None)
    m.executor = FakeExecutor()
    return m, sent


class Runner:
    def __init__(self, *results):
        self.calls, self.results = [], list(results)

    async def __call__(self, args):
        self.calls.append(dict(args))
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(imagetool, "GENERATED_DIR", tmp_path / "generated")
    monkeypatch.setattr(telegram, "answer_tap", AsyncMock())
    monkeypatch.setattr(telegram, "edit_buttons", AsyncMock())
    m, sent = make_manager(tmp_path)
    runner = Runner({"result": "ticked", "box": BOX, "boxes": []})
    proofreview.set_runner(runner)
    shot = tmp_path / "checkout.png"
    from PIL import Image
    Image.new("RGB", (40, 30), "white").save(shot)
    yield SimpleNamespace(m=m, sent=sent, runner=runner, shot=shot, tmp=tmp_path)
    proofreview.set_runner(None)


def send_proof(env, **tick):
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "about": "checkout page",
                                              "tick": tick or {"deliverable": DELIVERABLE, "box": BOX}}))
    assert out["ok"], out
    env.keys = env.sent[-1][3]["telegram_buttons"]
    return out


def keyboard(env):
    return env.keys


def press(env, label, *, keys=None, **who):
    keys = keys or keyboard(env)
    if keys and isinstance(keys[0], list) and keys[0] and not isinstance(keys[0][0], dict):
        keys = [b for row in keys for b in row]
    if keys and not isinstance(keys[0], list):
        # Buttons as data (proofreview.buttons): as the renderer lays them out (gate/cardcontract.py).
        from inkbox_claude.gate import cardcontract
        keys = cardcontract.render(cardcontract.Card(cardcontract.PROOF, buttons=keys)).keyboard
    data = next(b["callback_data"] for r in keys for b in r if b["text"] == label)
    t = {"id": "q1", "data": data, "chat_id": OWNER, "from_id": OWNER, "chat_type": "private", "is_bot": False,
         "message_id": env.message_id, **who}
    return asyncio.run(proofreview.tap(env.m, t))["result"]


def shown(env):
    """The buttons on the photo after the last change: their labels, row by row."""
    call = telegram.edit_buttons.call_args
    return [[b["text"] for b in row] for row in call.args[2]]


def answered(env):
    return telegram.answer_tap.call_args.args[1]


def the_item(env):
    return proofreview.items(env.m.store)[0]


def test_a_proof_with_a_box_goes_out_with_approve_and_disapprove_on_the_photo(env):
    out = send_proof(env)
    target, text, mode, meta = env.sent[-1]
    assert (target, text, mode) == (f"tg:{OWNER}", CAPTION, "telegram")
    assert meta["photo_buttons"] and meta["generated_images"]
    assert [[b["text"] for b in r] for r in meta["telegram_buttons"]] == [["Approve", "Disapprove", "Comment"]]
    for row in meta["telegram_buttons"]:
        for b in row:
            assert len(b["callback_data"].encode()) <= 64 and BOX not in b["callback_data"]
    item = the_item(env)
    assert item["status"] == "open" and item["deliverable"] == DELIVERABLE and item["box"] == BOX
    assert item["bot"] == "shoplist_bot" and item["message_id"] == out["message_id"]
    assert out["buttons"] == ["Approve", "Disapprove", "Comment"]


def test_a_file_without_a_box_is_sent_exactly_as_before(env):
    doc = env.tmp / "notes.txt"
    doc.write_text("notes")
    asyncio.run(localproof.send(env.m, {"path": str(doc), "caption": CAPTION}))
    meta = env.sent[-1][3]
    assert "telegram_buttons" not in meta and "photo_buttons" not in meta
    assert proofreview.items(env.m.store) == []


def send_plain(env, **extra):
    out = asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": CAPTION, "about": "checkout page",
                                              **extra}))
    assert out["ok"], out
    env.keys = env.sent[-1][3]["telegram_buttons"]
    env.message_id = out["message_id"]
    return out


def test_every_photo_proof_carries_the_buttons_with_no_tick_target(env):
    out = send_plain(env)
    meta = env.sent[-1][3]
    assert meta["photo_buttons"] and out["buttons"] == ["Approve", "Disapprove", "Comment"]
    assert [[b["text"] for b in r] for r in env.keys] == [["Approve", "Disapprove", "Comment"]]
    item = the_item(env)
    assert item["status"] == "open" and not proofreview.has_target(item)
    listed = proofreview.summary(env.m.store)
    assert len(listed) == 1 and listed[0]["caption"] == CAPTION and listed[0]["status"] == "open"


def test_approve_without_a_target_only_marks_it_approved(env):
    send_plain(env)
    assert press(env, "Approve") == "approved"
    assert env.runner.calls == []
    assert shown(env) == [["Approved"]]
    assert the_item(env)["status"] == "approved"
    assert proofreview.summary(env.m.store)[0]["outcome"] == "Approved"
    assert press(env, "Approve") == "already" and env.runner.calls == []


def test_disapprove_without_a_target_asks_what_to_change_and_keeps_the_reply(env):
    send_plain(env)
    assert press(env, "Disapprove") == "disapproved"
    assert env.runner.calls == [] and shown(env) == [["Disapproved"]]
    question = env.sent[-1]
    assert question[1] == "What should change in this?"
    out = say(env, "the heading is too small on the phone")
    assert [t for _c, t, _m, _meta in out] == [NOBODY]
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["the heading is too small on the phone"]
    assert proofreview.summary(env.m.store)[0]["comments"] == ["the heading is too small on the phone"]


def test_the_tick_path_is_unchanged_with_a_target(env):
    env.message_id = send_proof(env)["message_id"]
    assert proofreview.has_target(the_item(env))
    assert press(env, "Approve") == "ticked"
    assert env.runner.calls and env.runner.calls[0]["box"] == BOX
    assert shown(env) == [[f"Ticked: {BOX}"]]


def test_a_tick_target_is_refused_when_it_cannot_work(env, tmp_path):
    for bad in ({"deliverable": DELIVERABLE}, {"box": BOX}, "SHOP 2", {"deliverable": DELIVERABLE, "box": BOX,
                                                                           "bot": "not a username!"}):
        with pytest.raises(localproof.Refused):
            asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": "x", "tick": bad}))
    doc = tmp_path / "notes.txt"
    doc.write_text("notes")
    with pytest.raises(localproof.Refused, match="photo or a clip"):
        asyncio.run(localproof.send(env.m, {"path": str(doc), "caption": "x",
                                            "tick": {"deliverable": DELIVERABLE, "box": BOX}}))
    m2, sent2 = make_manager(tmp_path / "b", telegram_owner=False)
    with pytest.raises(localproof.Refused, match="Telegram"):
        asyncio.run(localproof.send(m2, {"path": str(env.shot), "caption": "x",
                                         "tick": {"deliverable": DELIVERABLE, "box": BOX}}))
    assert sent2 == [] and len(env.sent) == 0


def test_approve_ticks_the_box_once_and_shows_it_on_the_photo(env):
    env.message_id = send_proof(env)["message_id"]
    assert press(env, "Approve") == "ticked"
    assert env.runner.calls == [{"bot": "shoplist_bot", "deliverable": DELIVERABLE, "box": BOX, "mode": "tap"}]
    assert answered(env) == f"Ticked: {BOX}"
    assert shown(env) == [[f"Ticked: {BOX}"]]
    assert telegram.edit_buttons.call_args.args[:2] == (OWNER, env.message_id)
    stored = json.loads(env.m.store.get_outbox(the_item(env)["outbox_id"])["meta_json"])
    assert stored["proof_review"]["status"] == "ticked"
    assert [[b["text"] for b in r] for r in stored["telegram_buttons"]] == [[f"Ticked: {BOX}"]]
    # A second Approve (the old buttons still on a screen) does nothing and says so.
    assert press(env, "Approve", keys=[[proofreview._b("Approve", the_item(env)["id"], "a")]]) == "already"
    assert answered(env) == "Already ticked. Nothing changed."
    assert len(env.runner.calls) == 1
    # The outcome button only says where it stands.
    assert press(env, f"Ticked: {BOX}", keys=proofreview.buttons(the_item(env)["id"], the_item(env))) == "status"
    assert answered(env) == f"Already ticked: {BOX}." and len(env.runner.calls) == 1


def test_no_matching_box_ticks_nothing_and_offers_try_again(env):
    env.runner.results = [{"result": "no_deliverable", "boxes": []}]
    env.message_id = send_proof(env, deliverable="TEST ONLY no such deliverable", box=BOX)["message_id"]
    assert press(env, "Approve") == "failed"
    assert answered(env) == "Not ticked: no checklist starts with “TEST ONLY no such deliverable”."
    assert shown(env) == [["Not ticked: no such checklist"], ["Try again", "Disapprove", "Comment"]]
    assert the_item(env)["status"] == "failed"
    keys = proofreview.buttons(the_item(env)["id"], the_item(env))
    env.runner.results = [{"result": "several_boxes", "boxes": ["Payment form", "Payment form copy"]}]
    assert press(env, "Try again", keys=keys) == "failed"
    assert answered(env) == f"Not ticked: more than one box starts with “{BOX}”."
    assert len(env.runner.calls) == 2


def test_a_tick_that_fails_outright_is_shown_never_lost(env):
    async def broken(args):
        raise RuntimeError("no network")
    proofreview.set_runner(broken)
    env.message_id = send_proof(env)["message_id"]
    assert press(env, "Approve") == "failed"
    assert answered(env) == "Not ticked: the Telegram account could not be reached."
    assert shown(env) == [["Not ticked: could not reach it"], ["Try again", "Disapprove", "Comment"]]


def test_only_the_owners_own_tap_counts(env):
    env.message_id = send_proof(env)["message_id"]
    for who in ({"from_id": "555"}, {"chat_type": "group", "chat_id": "-100200"}, {"is_bot": True}):
        assert press(env, "Approve", **who) == "refused"
        assert press(env, "Disapprove", **who) == "refused"
    assert answered(env) == "Only the owner can answer this."
    assert env.runner.calls == [] and telegram.edit_buttons.call_count == 0
    assert the_item(env)["status"] == "open" and len(env.sent) == 1


def test_a_tap_on_another_message_or_an_unknown_item_does_nothing(env):
    env.message_id = send_proof(env)["message_id"]
    keys = keyboard(env)
    env.message_id = "999"
    assert press(env, "Approve", keys=keys) == "unknown"
    env.message_id = the_item(env)["message_id"]
    assert press(env, "Approve", keys=[[{"text": "Approve", "callback_data": "tick:00000000:a"}]]) == "unknown"
    assert env.runner.calls == []


def owner_meta(**extra):
    return {"sender": f"telegram:{OWNER}", "to": OWNER, "telegram_chat_id": OWNER, "telegram_user_id": OWNER,
            "conversation_kind": "direct", **extra}


def say(env, text, **extra):
    before = len(env.sent)
    asyncio.run(env.m.get(f"tg:{OWNER}").handle_inbound(text, "telegram", owner_meta(**extra)))
    return env.sent[before:]


def disapprove(env):
    env.message_id = send_proof(env)["message_id"]
    assert press(env, "Disapprove") == "disapproved"
    assert answered(env) == "Disapproved. Nothing was ticked."
    assert shown(env) == [["Disapproved"]]
    target, question, mode, meta = env.sent[-1]
    assert question == f"What should change in {BOX} before it is ticked?"
    assert meta["telegram_reply_to"] == env.message_id and target == f"tg:{OWNER}"
    return the_item(env)


def test_disapprove_ticks_nothing_asks_once_and_keeps_his_answer(env):
    item = disapprove(env)
    assert env.runner.calls == [] and item["question_message_id"]
    out = say(env, "the card field overlaps the button on the phone")
    assert [t for _c, t, _m, _meta in out] == [f"{NOBODY} {BOX} stays unticked."]
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["the card field overlaps the button on the phone"]
    assert item["status"] == "disapproved"
    stored = json.loads(env.m.store.get_outbox(item["outbox_id"])["meta_json"])
    assert stored["proof_review"]["comments"] == ["the card field overlaps the button on the phone"]
    assert proofreview.summary(env.m.store)[0]["comments"] == ["the card field overlaps the button on the phone"]
    # His next message is a new message again.
    out = say(env, "what's on my calendar tomorrow?")
    assert [t for _c, t, _m, _meta in out] == ["On it."]
    assert len(the_item(env)["comments"]) == 1
    # Approve after Disapprove is not offered; a stale tap says where it stands.
    assert press(env, "Approve") == "already" and env.runner.calls == []


def _age_the_question(env):
    item = the_item(env)
    token = item.pop("id")
    item["asking"]["at"] -= proofreview.TAKES_NEXT_S + 5
    proofreview._save(env.m.store, token, item)


def test_an_unrelated_message_is_not_swallowed_by_the_question(env):
    disapprove(env)

    class Judge:
        async def judge_answers(self, *, message, questions):
            return {"Q1": 0.05}
    env.m.answer_judge = Judge()
    _age_the_question(env)          # inside ten minutes his next message is the comment; after, it is judged
    out = say(env, "what's on my calendar tomorrow?")
    assert [t for _c, t, _m, _meta in out] == ["On it."]
    assert the_item(env)["comments"] == []
    # A reply on the question is always its answer.
    q = the_item(env)["question_message_id"]
    out = say(env, "make the button wider", reply_to_message_id=f"tg:{OWNER}:{q}")
    assert [t for _c, t, _m, _meta in out] == [f"{NOBODY} {BOX} stays unticked."]
    assert [c["text"] for c in the_item(env)["comments"]] == ["make the button wider"]


def test_a_reply_on_some_other_message_is_about_that_message(env):
    disapprove(env)
    out = say(env, "send this one to the team", reply_to_message_id=f"tg:{OWNER}:12")
    assert [t for _c, t, _m, _meta in out] == ["On it."]
    assert the_item(env)["comments"] == []


def test_the_question_is_not_answered_once_something_else_was_said(env):
    disapprove(env)
    _age_the_question(env)
    asyncio.run(localproof.send(env.m, {"path": str(env.shot), "caption": "Another page"}))
    out = say(env, "looks fine to me")
    assert [t for _c, t, _m, _meta in out] == ["On it."]
    assert the_item(env)["comments"] == []


# --- the gateway puts the buttons on the photo itself ---------------------------------------------

def test_the_gateway_sends_the_buttons_on_the_photo_only_when_asked(monkeypatch, tmp_path):
    from inkbox_claude.gateway import InkboxGateway
    g = InkboxGateway.__new__(InkboxGateway)
    g._tg_turn, g._tg_answered = {}, {}
    photos, texts = [], []

    async def send_photo(chat, path, caption="", buttons=None, **kw):
        photos.append((chat, caption, buttons))
        return 41

    async def send_message(chat, text, buttons=None, **kw):
        texts.append((chat, text, buttons))
        return "40"
    monkeypatch.setattr(telegram, "send_photo", send_photo)
    monkeypatch.setattr(telegram, "send_message", send_message)
    keys = [[{"text": "Approve", "callback_data": "tick:0a1b2c3d:a"}]]
    base = {"telegram_chat_id": OWNER, "generated_images": [str(tmp_path / "a.png")], "photo_caption": True,
            "_prepared_exact": True, "telegram_buttons": keys}
    out = asyncio.run(g.send_to_contact(f"tg:{OWNER}", CAPTION, "telegram", {**base, "photo_buttons": True}))
    assert out == {"id": f"tg:{OWNER}:41"} and photos == [(OWNER, CAPTION, keys)] and texts == []
    photos.clear()
    asyncio.run(g.send_to_contact(f"tg:{OWNER}", CAPTION, "telegram", base))
    assert texts == [(OWNER, CAPTION, keys)] and photos == [(OWNER, "", None)], "other buttons: as before"


def test_an_unconfirmed_tap_then_no_open_box_is_ticked(env):
    env.runner.results = [{"result": "unconfirmed", "box": BOX, "boxes": [BOX]}]
    env.message_id = send_proof(env)["message_id"]
    assert press(env, "Approve") == "failed"
    assert answered(env) == ("Not ticked: the tap went in but the checklist does not show it ticked yet.")
    assert shown(env) == [["Not ticked: not confirmed"], ["Try again", "Disapprove", "Comment"]]
    env.runner.results = [{"result": "no_box", "boxes": ["Receipt email"]}]
    assert press(env, "Try again", keys=proofreview.buttons(the_item(env)["id"], the_item(env))) == "ticked"
    assert answered(env) == f"Ticked: {BOX}" and shown(env) == [[f"Ticked: {BOX}"]]


def test_a_tick_cut_off_by_a_restart_can_be_tried_again(env):
    env.message_id = send_proof(env)["message_id"]
    item = the_item(env)
    token = item.pop("id")
    proofreview._save(env.m.store, token, dict(item, status="ticking"))
    assert press(env, "Approve") == "ticked"
    assert len(env.runner.calls) == 1 and the_item(env)["status"] == "ticked"
    assert [h["what"] for h in the_item(env)["history"]] == ["interrupted", "approve"]
