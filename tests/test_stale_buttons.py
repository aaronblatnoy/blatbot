"""An action button on a Telegram message dies with the action it offered (gate/stalebuttons.py).

The owner's rule (2026-12-12): a button whose action is done or no longer relevant is removed, and a
keyboard redrawn later (by More, say) never brings an offer back. These tests drive the real handlers
over a real store; only Telegram (edit_message, answer_tap) is mocked.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import cardcontract
from inkbox_claude.gate import (agentmux, codework, followbuttons, limithold, ownerdelivery, replystyle,
                                stalebuttons, wording)
from inkbox_claude.gate.manager import GateSession
from tests.test_followup_phrases import (APPROVER_CONV, RecordingExecutor, _fail_request, approver_meta,
                                          make_legacy_manager)
from tests.test_limithold import FakeManager, LIMIT, FakeSession, ask

# Egregiously long, so it folds behind More (a short reply goes out whole and has no More to keep).
LONG = ("Status.\n" + "\n".join(f"• Entry {i} " + "word " * 12 for i in range(20))
        + "\nWant me to start the MVP slice?")


class Telegram:
    """What Telegram was asked to show: every edit, every answer to a tap."""

    def __init__(self, monkeypatch):
        self.edits, self.said = [], []

        async def edit(chat_id, message_id, text, buttons=None, html=False, **kw):
            self.edits.append(SimpleNamespace(chat=str(chat_id), mid=str(message_id), text=text,
                                              buttons=buttons or [], html=html))

        async def answer(callback_id, text=""):
            self.said.append(text)

        monkeypatch.setattr(telegram, "edit_message", edit)
        monkeypatch.setattr(telegram, "answer_tap", answer)

    @property
    def shown(self):
        return callbacks(self.edits[-1].buttons)


def callbacks(rows):
    return [b.get("callback_data") for r in rows or [] for b in r if b.get("callback_data")]


def put(m, text, meta, mid="17"):
    """A message as it stands after delivery: its outbox row, known by its Telegram id."""
    row = m.store.add_outbox("42", "tg:42", "telegram", text, meta, "reply")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:42:{mid}")
    return row


def stored(m, mid="17"):
    return json.loads(m.store.outbox_by_provider_id(f"tg:42:{mid}")["meta_json"])


def tap(data, mid="17", who="42"):
    return {"id": "t", "from_id": who, "is_bot": False, "chat_id": "42", "chat_type": "private",
            "message_id": mid, "data": data}


def owner_manager(tmp_path):
    m, sent = make_legacy_manager(tmp_path)
    m.approver_telegram_id = "42"
    m.executor = RecordingExecutor()
    return m, sent


async def drain():
    for _ in range(5):
        await asyncio.sleep(0)


def folded(text, meta):
    """A long reply collapsed the way the gateway does it now: under a summary of all of it
    (replystyle.prepare_summarized); on its own a reply is never folded."""
    return asyncio.run(replystyle.prepare_summarized(
        text, "telegram", meta, model=AsyncMock(return_value="Every item on the list is done and nothing is waiting.")))


def offer_reply(m, parent):
    text, meta = folded(LONG, {"_request_id": parent.id})
    assert callbacks(meta["telegram_buttons"]) == ["offer:go", "offer:no", replystyle.MORE_DATA]
    return text, meta


# -- the offer ------------------------------------------------------------------------------------------

def test_the_diagnosed_sequence_start_then_more_then_less(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    monkeypatch.setattr(m, "_asked_by_owner", lambda req: True)
    execute = AsyncMock()
    monkeypatch.setattr(m, "execute", execute)
    text, meta = offer_reply(m, parent)
    put(m, text, meta)

    async def go():
        assert (await ownerdelivery.tap(m, tap("offer:go")))["result"] == "started"
        await drain()
        # Start was accepted: the offer is gone on Telegram and in the stored copy; More stays (something is folded).
        assert tg.shown == [replystyle.MORE_DATA] and tg.edits[-1].text == meta["reply_rest"]
        assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]
        assert (await replystyle.tap(m, tap(replystyle.MORE_DATA)))["result"] == "opened"
        assert tg.shown == [replystyle.LESS_DATA] and tg.edits[-1].text == meta["reply_full"]
        assert (await replystyle.tap(m, tap(replystyle.LESS_DATA)))["result"] == "folded"
        assert tg.shown == [replystyle.MORE_DATA] and tg.edits[-1].text == meta["reply_rest"]
        assert (await replystyle.tap(m, tap(replystyle.MORE_DATA)))["result"] == "opened"
        assert tg.shown == [replystyle.LESS_DATA]
        # A second tap on the dead Start is answered, takes the buttons off again, and starts nothing.
        assert (await ownerdelivery.tap(m, tap("offer:go")))["result"] == "already"
        assert tg.said[-1] == "Already handled."
        assert tg.shown == [replystyle.LESS_DATA] and tg.edits[-1].text == meta["reply_full"]
    asyncio.run(go())
    assert execute.await_count == 1
    assert not any(c.startswith("offer:") for c in callbacks(stored(m)["telegram_buttons"]))


def test_starting_while_the_reply_is_opened_keeps_it_opened(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    monkeypatch.setattr(m, "_asked_by_owner", lambda req: True)
    monkeypatch.setattr(m, "execute", AsyncMock())
    text, meta = offer_reply(m, parent)
    put(m, text, meta)

    async def go():
        await replystyle.tap(m, tap(replystyle.MORE_DATA))
        assert tg.shown == ["offer:go", "offer:no", replystyle.LESS_DATA]
        await ownerdelivery.tap(m, tap("offer:go"))
        assert tg.edits[-1].text == meta["reply_full"] and tg.shown == [replystyle.LESS_DATA]
    asyncio.run(go())


def test_not_now_also_takes_the_offer_off_and_keeps_more(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    monkeypatch.setattr(m, "_asked_by_owner", lambda req: True)
    execute = AsyncMock()
    monkeypatch.setattr(m, "execute", execute)
    text, meta = offer_reply(m, parent)
    put(m, text, meta)
    out = asyncio.run(ownerdelivery.tap(m, tap("offer:no")))
    assert out["result"] == "dismissed" and tg.shown == [replystyle.MORE_DATA]
    assert not execute.called and callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


def test_a_listed_choice_is_taken_and_every_choice_goes(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    inbound = []

    class Session:
        async def handle_inbound(self, text, mode, meta):
            inbound.append(text)

    monkeypatch.setattr(m, "get", lambda cid: Session())
    meta = {"reply_options": ["Open it", "Check its status"], "reply_rest": "Dugout what?",
            "telegram_buttons": [[{"text": "Open it", "callback_data": "offer:o0"},
                                  {"text": "Check its status", "callback_data": "offer:o1"}]]}
    put(m, "Dugout what?", meta)

    async def go():
        assert (await ownerdelivery.tap(m, tap("offer:o1")))["result"] == "started"
        assert tg.edits[-1].buttons == [] and stored(m)["telegram_buttons"] == []
        # The other choice on the same message is dead too, and says so when tapped.
        assert (await ownerdelivery.tap(m, tap("offer:o0")))["result"] == "already"
    asyncio.run(go())
    assert inbound == ["Check its status"]


def test_a_tap_on_an_offer_whose_request_is_gone_is_answered_and_removed(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    monkeypatch.setattr(m, "_asked_by_owner", lambda req: True)
    execute = AsyncMock()
    monkeypatch.setattr(m, "execute", execute)
    text, meta = offer_reply(m, parent)
    put(m, text, meta)
    m.store.set_state(parent.id, "cancelled")
    out = asyncio.run(ownerdelivery.tap(m, tap("offer:go")))
    assert out["result"] == "unknown" and tg.said[-1] == "This action has no original request."
    assert tg.shown == [replystyle.MORE_DATA] and callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]
    assert not execute.called


def test_stopping_a_request_takes_its_offers_off(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    text, meta = offer_reply(m, parent)
    put(m, text, meta)
    monkeypatch.setattr(agentmux, "sessions", lambda: [])
    monkeypatch.setattr(codework, "_forget", lambda rid: None)
    asyncio.run(m.stop_request(parent))
    assert tg.shown == [replystyle.MORE_DATA]
    assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


def test_typing_what_a_choice_says_takes_the_choices_off(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    meta = {"reply_options": ["Open it", "Check its status"], "reply_rest": "Dugout what?",
            "telegram_buttons": [[{"text": "Open it", "callback_data": "offer:o0"},
                                  {"text": "Check its status", "callback_data": "offer:o1"}]]}
    put(m, "Dugout what?", meta)
    session = GateSession("tg:42", m)
    session.mode = "telegram"
    session.reply_meta = {"sender": "telegram:42", "telegram_user_id": "42", "telegram_chat_id": "42",
                          "conversation_kind": "direct"}
    # Something else typed leaves them as they are.
    asyncio.run(stalebuttons.typed_offer(m, "what time is it"))
    assert not tg.edits
    asyncio.run(m.handle_followup_phrase(session, "check its status."))
    assert tg.edits[-1].buttons == [] and stored(m)["telegram_buttons"] == []


# -- the failure notice ---------------------------------------------------------------------------------

def failure_message(m, req):
    """A failure notice long enough to fold, with Try again / Send what you have and More."""
    text, meta = folded(
        "Screenshots didn't go through.\n" + "\n".join(f"• Step {i} done " + "word " * 12 for i in range(20)),
        {"telegram_buttons": [[{"text": "Try again", "callback_data": f"follow:{req.id}:retry"},
                               {"text": "Send what you have", "callback_data": f"follow:{req.id}:partial"}]],
         "failure_request_id": req.id})
    assert callbacks(meta["telegram_buttons"]) == [f"follow:{req.id}:retry", f"follow:{req.id}:partial",
                                                    replystyle.MORE_DATA]
    put(m, text, meta)
    return text, meta


def test_try_again_tapped_then_more_and_less(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    req = _fail_request(m, chat_id="tg:42", sender="telegram:42", sender_name="Robin", mode="telegram")
    text, meta = failure_message(m, req)

    async def go():
        assert (await followbuttons.tap(m, tap(f"follow:{req.id}:retry")))["result"] == "handled"
        await drain()
        assert tg.shown == [replystyle.MORE_DATA]
        assert (await replystyle.tap(m, tap(replystyle.MORE_DATA)))["result"] == "opened"
        assert tg.shown == [replystyle.LESS_DATA] and tg.edits[-1].text == meta["reply_full"]
        assert (await replystyle.tap(m, tap(replystyle.LESS_DATA)))["result"] == "folded"
        assert tg.shown == [replystyle.MORE_DATA]
        # Tapped again: answered, nothing retried a second time, the buttons stay off.
        assert (await followbuttons.tap(m, tap(f"follow:{req.id}:retry")))["result"] == "already"
        assert tg.said[-1] == "Already handled." and tg.shown == [replystyle.MORE_DATA]
    asyncio.run(go())
    assert len(m.executor.ran) == 1
    assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


def test_typed_try_again_takes_the_failure_buttons_off(tmp_path, monkeypatch):
    m, _ = make_legacy_manager(tmp_path)
    m.executor = RecordingExecutor()
    tg = Telegram(monkeypatch)
    req = _fail_request(m, chat_id=APPROVER_CONV, sender="+15550100001", sender_name="Robin", mode="imessage")
    failure_message(m, req)

    async def go():
        await m.get(APPROVER_CONV).handle_inbound("try again", mode="imessage", meta=approver_meta())
        await drain()
    asyncio.run(go())
    assert len(m.executor.ran) == 1
    assert tg.shown == [replystyle.MORE_DATA]
    assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


def test_typed_send_what_you_have_takes_the_failure_buttons_off(tmp_path, monkeypatch):
    m, _ = make_legacy_manager(tmp_path)
    m.executor = RecordingExecutor()
    tg = Telegram(monkeypatch)
    req = _fail_request(m, chat_id=APPROVER_CONV, sender="+15550100001", sender_name="Robin", mode="imessage",
                        status={"ok": False, "error": "boom", "final_status": "Two screenshots captured"})
    failure_message(m, req)
    asyncio.run(m.get(APPROVER_CONV).handle_inbound("send what you have", mode="imessage", meta=approver_meta()))
    assert tg.shown == [replystyle.MORE_DATA]


def test_a_failure_button_whose_window_passed_is_answered_and_removed(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    req = _fail_request(m, chat_id="tg:42", sender="telegram:42", sender_name="Robin", mode="telegram",
                        age_seconds=13 * 3600)
    failure_message(m, req)
    out = asyncio.run(followbuttons.tap(m, tap(f"follow:{req.id}:retry")))
    assert out["result"] == "stale" and tg.said[-1] == "This action is no longer available."
    assert tg.shown == [replystyle.MORE_DATA] and not m.executor.ran
    assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


def test_a_button_missing_from_the_stored_copy_is_removed_from_the_screen(tmp_path, monkeypatch):
    """Telegram still shows a button the stored copy no longer has (an earlier edit failed): a tap clears it."""
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    req = _fail_request(m, chat_id="tg:42", sender="telegram:42", sender_name="Robin", mode="telegram")
    put(m, "It failed.", {"telegram_buttons": []})
    out = asyncio.run(followbuttons.tap(m, tap(f"follow:{req.id}:retry")))
    assert out["result"] == "unknown" and tg.said[-1] == "This action is no longer available."
    assert tg.edits[-1].buttons == [] and tg.edits[-1].text == "It failed."


def test_a_telegram_edit_that_fails_is_logged_and_does_not_stop_the_action(tmp_path, monkeypatch, caplog):
    m, _ = owner_manager(tmp_path)
    Telegram(monkeypatch)
    parent = ask(m, text="Build Donors")
    monkeypatch.setattr(m, "_asked_by_owner", lambda req: True)
    execute = AsyncMock()
    monkeypatch.setattr(m, "execute", execute)
    text, meta = offer_reply(m, parent)
    put(m, text, meta)

    async def broken(*a, **kw):
        raise RuntimeError("telegram editMessageText failed (400)")

    monkeypatch.setattr(telegram, "edit_message", broken)

    async def go():
        out = await ownerdelivery.tap(m, tap("offer:go"))
        await drain()
        return out
    with caplog.at_level("WARNING"):
        out = asyncio.run(go())
    assert out["result"] == "started" and execute.await_count == 1
    assert any(r.levelname == "WARNING" and "buttons" in r.getMessage() for r in caplog.records)
    # The stored copy was cleaned anyway, so a later More cannot bring the offer back.
    assert callbacks(stored(m)["telegram_buttons"]) == [replystyle.MORE_DATA]


# -- "Yes to which?" ------------------------------------------------------------------------------------

def pending(m, text):
    task = m.store.create_task(text)
    req, _ = m.store.create_request_once(chat_id="c", sender="someone", sender_name="Someone", mode="email",
                                         subject="", original_message=text, summary=text, scopes=["web"],
                                         prompt=text, state="pending", task_id=task["id"], bypass_dedupe=True)
    return req


def which_message(m, one, two, mid="19"):
    put(m, "Yes to which?", {"telegram_buttons": [
        [{"text": "Donors tab", "callback_data": f"which:{one.id}:yes"}],
        [{"text": "Doug note", "callback_data": f"which:{two.id}:yes"}]]}, mid=mid)


def test_a_chosen_option_takes_the_whole_question_off(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    one, two = pending(m, "Donors tab"), pending(m, "Doug note")
    which_message(m, one, two)
    decide = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(m, "decide_request", decide)
    out = asyncio.run(followbuttons.tap(m, tap(f"which:{one.id}:yes", mid="19")))
    assert out["result"] == "handled" and decide.await_count == 1
    assert tg.edits[-1].buttons == [] and stored(m, "19")["telegram_buttons"] == []
    assert tg.edits[-1].text == "Yes to which?"


def test_a_typed_name_takes_the_question_off(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    one, two = pending(m, "Donors tab"), pending(m, "Doug note")
    which_message(m, one, two)
    decide = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(m, "decide_request", decide)
    m._which_choice = {"decision": "yes", "ids": [one.id, two.id], "at": time.time(), "chat": "tg:42", "schedules": []}
    session = GateSession("tg:42", m)
    assert asyncio.run(m._answer_named_choice(session, "donors")) is True
    assert decide.await_count == 1 and decide.call_args.args[0] == one.id
    assert tg.edits[-1].buttons == [] and stored(m, "19")["telegram_buttons"] == []


def test_an_option_that_was_decided_another_way_goes_alone(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    one, two = pending(m, "Donors tab"), pending(m, "Doug note")
    which_message(m, one, two)
    m.store.set_state(two.id, "done")              # decided by "#N yes" or an ask card meanwhile
    decide = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(m, "decide_request", decide)
    out = asyncio.run(followbuttons.tap(m, tap(f"which:{two.id}:yes", mid="19")))
    assert out["result"] == "already" and tg.said[-1] == "Already handled." and not decide.called
    # The other option can still be used, so it stays.
    assert tg.shown == [f"which:{one.id}:yes"]
    assert callbacks(stored(m, "19")["telegram_buttons"]) == [f"which:{one.id}:yes"]


def test_a_newer_which_question_replaces_the_older(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    one, two = pending(m, "Donors tab"), pending(m, "Doug note")
    which_message(m, one, two)
    m._which_choice = {"decision": "yes", "ids": [one.id, two.id], "at": time.time(), "chat": "tg:42", "schedules": []}
    session = GateSession("tg:42", m)
    session.mode = "imessage"
    asyncio.run(m._ask_which(session, [one, two], "yes"))
    assert tg.edits[-1].buttons == [] and stored(m, "19")["telegram_buttons"] == []


# -- Stop / Keep running --------------------------------------------------------------------------------

def test_stop_taken_by_any_route_takes_the_control_off_and_keeps_the_link(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    req = ask(m, text="Build Donors")
    put(m, "Running.", {"_reply_shaped": True, "telegram_buttons": [[
        {"text": "Stop", "callback_data": f"control:{req.id}:stop"},
        {"text": "Watch", "url": "https://console.example/terminal"}]]})
    monkeypatch.setattr(agentmux, "sessions", lambda: [])
    monkeypatch.setattr(codework, "_forget", lambda rid: None)
    asyncio.run(m.stop_request(req))
    assert tg.edits[-1].buttons == [[{"text": "Watch", "url": "https://console.example/terminal"}]]
    assert stored(m)["telegram_buttons"] == [[{"text": "Watch", "url": "https://console.example/terminal"}]]


def test_a_stop_tapped_after_the_request_finished_is_answered_and_removed(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    req = ask(m, text="Build Donors")
    m.store.set_state(req.id, "done")
    put(m, "Running.", {"telegram_buttons": [[{"text": "Stop", "callback_data": f"control:{req.id}:stop"}]]})
    out = asyncio.run(followbuttons.tap(m, tap(f"control:{req.id}:stop")))
    assert out["result"] == "already" and tg.said[-1] == "Already finished."
    assert tg.edits[-1].buttons == [] and stored(m)["telegram_buttons"] == []


# -- the usage-limit notice -----------------------------------------------------------------------------

def notice(m, mid="9"):
    return put(m, limithold.notice_line("3:10pm (America/New_York)"), cardcontract.attach({}, limithold.buttons()), mid=mid)


def test_run_now_takes_the_notice_buttons_off_in_the_stored_copy_too(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    m.approver_telegram_id = "42"
    tg = Telegram(monkeypatch)
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    reqs = [ask(m) for _ in range(2)]
    for r in reqs:
        asyncio.run(limithold.hold(m, r, LIMIT, FakeSession()))
    notice(m)
    older = notice(m, mid="3")

    async def go():
        out = await limithold.tap(m, tap("limit:run", mid="9"))
        await asyncio.sleep(0.2)
        return out
    assert asyncio.run(go())["result"] == "run" and m.ran == [r.id for r in reqs]
    assert (tg.edits[0].text, tg.edits[0].buttons) == ("Running them.", [])
    assert stored(m, "9")["telegram_buttons"] == []
    # An older notice of an earlier window goes with it.
    assert stored(m, "3")["telegram_buttons"] == []


def test_the_notice_loses_its_buttons_when_the_held_requests_run_by_themselves(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    tg = Telegram(monkeypatch)
    m.executor.note_quota_hit(time.time(), LIMIT["reset_time"])
    req = ask(m)
    asyncio.run(limithold.hold(m, req, LIMIT, FakeSession()))
    notice(m)
    m.executor.clear_quota()
    assert asyncio.run(limithold.release(m)) == 1
    assert stored(m, "9")["telegram_buttons"] == []
    assert tg.edits and tg.edits[-1].buttons == []


def test_a_new_limit_notice_replaces_the_older_one(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    Telegram(monkeypatch)
    notice(m)
    assert callbacks(stored(m, "9")["telegram_buttons"]) == ["limit:run", "limit:drop"]
    asyncio.run(limithold._tell_once(m, LIMIT, "3:10pm (America/New_York)"))
    assert stored(m, "9")["telegram_buttons"] == []


# -- the helper itself ----------------------------------------------------------------------------------

def test_settle_keeps_more_and_links_and_only_takes_action_buttons(tmp_path, monkeypatch):
    m, _ = owner_manager(tmp_path)
    tg = Telegram(monkeypatch)
    meta = {"reply_full": "the whole", "reply_rest": "short", "telegram_buttons": [
        [{"text": "Go", "callback_data": "offer:go"}, {"text": "Docs", "url": "https://example.com"}],
        [{"text": "More", "callback_data": replystyle.MORE_DATA}]]}
    row_id = put(m, "short", meta)
    row = m.store.get_outbox(row_id)
    assert asyncio.run(stalebuttons.settle(m, row, chat_id="42", message_id="17")) is True
    assert [b for r in tg.edits[-1].buttons for b in r] == [{"text": "Docs", "url": "https://example.com"},
                                                            {"text": "More", "callback_data": replystyle.MORE_DATA}]
    # Nothing left to take off and no force: Telegram is not touched again.
    before = len(tg.edits)
    assert asyncio.run(stalebuttons.settle(m, m.store.get_outbox(row_id), chat_id="42", message_id="17")) is False
    assert len(tg.edits) == before
