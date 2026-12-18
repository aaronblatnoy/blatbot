"""Every direct message ends with words to the person who sent it (gate/dmfloor.py; the owner, 2026-12-18: "any dm to
the assistant on any channel needs a response").

One test per way a direct message used to end with nothing said, each proving the sender now hears something; the
two floors speaking once and only when nothing was said; and what they leave alone (a group chat, a reaction, an
automated sender, a scheduled run). Every channel's one-to-one path is covered at least once.

A real manager and a throwaway store; the router and the runner are fakes; every name and address is invented. No
network.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from inkbox_claude.gate import dmfloor, wording
from inkbox_claude.gate.manager import CONSOLE_CHAT
from inkbox_claude.gate.router import RouterOutput, RouterRequest

from test_gate import make_manager

FLOOR = "the floor answered"

# One person writing one to one on every channel the gateway serves: (chat, mode, meta).
CHANNELS = {
    "email": ("mail:dana", "email", {"sender": "dana@lakeside.example", "to": "dana@lakeside.example",
                                     "subject": "Re: the order", "contact": {"id": "c1", "name": "Dana Reyes"}}),
    "sms": ("sms:+15550104444", "sms", {"sender": "+15550104444", "to": "+15550104444"}),
    "imessage": ("im:+15550105555", "imessage", {"sender": "+15550105555", "to": "+15550105555",
                                                "conversation_id": "conv-dana"}),
    "whatsapp": ("wa:+15550106666", "whatsapp", {"sender": "+15550106666", "to": "+15550106666"}),
    "telegram": ("tg:4040", "telegram", {"sender": "telegram:4040", "to": "4040", "telegram_chat_id": "4040",
                                         "telegram_user_id": "4040", "conversation_kind": "direct"}),
}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    dmfloor.reset()
    monkeypatch.setattr(dmfloor, "LATER_S", 0.0)
    yield
    dmfloor.reset()


def to(sent, chat):
    return [t for c, t, _mode, _meta in sent if c == chat]


async def settle(n=40):
    for _ in range(n):
        await asyncio.sleep(0.01)


def say(m, chat, mode, meta, text):
    async def go():
        await m.get(chat).handle_inbound(text, mode, dict(meta))
        await settle()
    asyncio.run(go())


def dm_request(m, chat, mode, meta, *, state="approved", text="please send me the order list"):
    """A request made from a person's direct message, as the chain makes one."""
    s = m.get(chat)
    s.mode, s.reply_meta = mode, dict(meta)
    m.store.set_thread(chat, "idle", mode, s.reply_meta_for_store())
    inbound = m.store.add_message(s.record_id, "inbound", text, mode)
    task = m.store.create_task("order list")
    return m.store.create_request(chat_id=chat, sender=meta["sender"], sender_name="Dana Reyes", mode=mode,
                                  subject="", original_message=text, summary="Send the order list",
                                  scopes=["web"], prompt="P", state=state, task_id=task["id"], inbound_id=inbound)


def run(m, req):
    async def go():
        await m.execute(m.store.get_request(req.id))
        await settle()
    asyncio.run(go())


# --- exits of an inbound direct message --------------------------------------------------------------------

@pytest.mark.parametrize("channel", sorted(CHANNELS))
def test_a_turn_that_decides_to_say_nothing_still_answers_on_every_channel(tmp_path, channel, caplog):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS[channel]
    m.router.next = RouterOutput(reply=None, request=None)          # the chain decides nothing needs saying
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.gate.dmfloor"):
        say(m, chat, mode, meta, "is the order ready?")
    assert to(sent, chat) == [wording.dm_floor_line("nothing")]
    assert any(f"[dm] {chat}: nothing was said; {FLOOR}" in r.getMessage() for r in caplog.records)


def test_the_owner_on_the_console_is_answered_too(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=None)
    say(m, CONSOLE_CHAT, "console", {"sender": CONSOLE_CHAT, "_console_owner": True}, "anything new?")
    assert to(sent, CONSOLE_CHAT)


def test_a_turn_that_breaks_still_answers(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["sms"]

    async def broken(**_kw):
        raise RuntimeError("the reply writer is down")
    m.router.route = broken                                          # a model call that errors
    say(m, chat, mode, meta, "can you call me back?")
    assert to(sent, chat) == [wording.dm_floor_line("nothing")]


def test_a_step_that_takes_the_message_and_says_nothing_is_caught(tmp_path, monkeypatch):
    from inkbox_claude.gate.manager import GateSession
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["imessage"]

    async def swallowed(self, body):
        return True                                                  # e.g. taken as the answer to an open question
    monkeypatch.setattr(GateSession, "_follow_up_on_open_requests", swallowed)
    say(m, chat, mode, meta, "yes that works")
    assert to(sent, chat) == [wording.dm_floor_line("nothing")]


def test_a_message_taken_into_running_work_without_a_word_hears_it_was_taken_in(tmp_path, monkeypatch):
    from inkbox_claude.gate.manager import GateSession
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["whatsapp"]
    dm_request(m, chat, mode, meta, state="running")                 # a run of this chat is busy

    async def steered(self, body):
        return True                                                  # folded into it, no acknowledgement
    monkeypatch.setattr(GateSession, "_follow_up_on_open_requests", steered)
    say(m, chat, mode, meta, "and add the invoices too")
    assert to(sent, chat) == [wording.dm_floor_line("taken")]


def test_a_message_deduped_onto_a_request_that_waits_hears_it_was_taken_in(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["email"]
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"],
                                                                   summary="book the call"))
    say(m, chat, mode, meta, "can we do tue 6pm?")
    first = to(sent, chat)
    assert first                                                     # told it waits on the owner
    say(m, chat, mode, meta, "can we do tue 6pm?")                   # the same ask again: deduped onto it
    assert to(sent, chat) == first + [wording.dm_floor_line("taken")]


def test_an_answered_message_gets_no_second_line(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["telegram"]
    m.router.next = RouterOutput(reply="Yes, it ships today.", request=None)
    say(m, chat, mode, meta, "is the order ready?")
    assert to(sent, chat) == ["Yes, it ships today."]


# --- what the inbound floor leaves alone -------------------------------------------------------------------

def test_a_group_chat_is_unchanged(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=None)
    meta = {"sender": "+15550107777", "to": "grp-shop", "conversation_kind": "group", "group_title": "Shop Team"}
    say(m, "grp-shop", "imessage", meta, "[inkbox:group_imessage Shop Team] lunch at noon")
    assert to(sent, "grp-shop") == []


def test_a_reaction_is_unchanged(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["imessage"]
    m.router.next = RouterOutput(reply=None, request=None)
    say(m, chat, mode, {**meta, "reaction": "liked"}, 'Liked "see you then"')
    assert to(sent, chat) == []


@pytest.mark.parametrize("extra", [{"sender": "noreply@shop.example", "to": "noreply@shop.example"},
                                   {"agent_identity": {"name": "an ordering agent"}}])
def test_an_automated_sender_is_unchanged(tmp_path, extra):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["email"]
    m.router.next = RouterOutput(reply=None, request=None)
    say(m, chat, mode, {**meta, **extra}, "Your order has shipped.")
    assert to(sent, chat) == []


# --- exits of a request that came from a direct message ----------------------------------------------------

def test_a_run_that_ends_quiet_tells_the_sender_in_one_line(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["sms"]
    req = dm_request(m, chat, mode, meta)
    m.executor.result = {"ok": True, "summary": "", "raw": "", "tool_calls": [], "outcome": "quiet",
                         "quiet_reason": "nothing new since yesterday"}
    run(m, req)
    assert to(sent, chat) == [wording.dm_floor_line("done")]


def test_a_run_that_fails_tells_the_sender(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["telegram"]
    req = dm_request(m, chat, mode, meta)
    m.executor.result = {"ok": False, "error": "TimeoutError: the shop site did not answer", "tool_calls": []}
    run(m, req)
    said = to(sent, chat)
    assert len(said) == 1 and said[0]


def test_a_run_that_is_stopped_tells_the_sender(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["whatsapp"]
    req = dm_request(m, chat, mode, meta)

    async def slow(r, **_kw):
        await asyncio.sleep(5)
        return {"ok": True, "summary": "late", "tool_calls": []}
    m.executor.run = slow

    async def go():
        task = asyncio.ensure_future(m.execute(m.store.get_request(req.id)))
        await asyncio.sleep(0.05)
        await m.stop_request(m.store.get_request(req.id))
        await asyncio.gather(task, return_exceptions=True)
        await settle()
    asyncio.run(go())
    assert wording.dm_floor_line("stopped") in to(sent, chat)


def test_a_request_declined_by_the_owner_tells_the_sender(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["email"]
    req = dm_request(m, chat, mode, meta, state="pending")

    async def go():
        m.store.set_state(req.id, "rejected")
        await settle()
    asyncio.run(go())
    assert to(sent, chat) == [wording.dm_floor_line("declined")]


def test_a_request_that_runs_out_of_time_tells_the_sender(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["imessage"]
    req = dm_request(m, chat, mode, meta, state="pending")

    async def go():
        m.store.set_state(req.id, "expired")
        await settle()
    asyncio.run(go())
    assert to(sent, chat) == [wording.dm_floor_line("expired")]


def test_a_run_whose_answer_is_held_for_the_owner_tells_the_sender_it_was_taken_in(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["sms"]
    req = dm_request(m, chat, mode, meta)

    async def held_run(r, **_kw):
        await m.hold_message(r, chat, "The order ships Friday.", mode, dict(meta), chat_id=chat)
        return {"ok": True, "summary": "", "raw": "", "tool_calls": [], "outcome": "quiet", "quiet_reason": "held"}
    m.executor.run = held_run
    run(m, req)
    assert to(sent, chat) == [wording.dm_floor_line("taken")]


def test_the_request_floor_speaks_once_and_not_after_an_answer(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["telegram"]
    req = dm_request(m, chat, mode, meta, state="done")

    async def go():
        await dmfloor.after_request(m, req.id)
        await dmfloor.after_request(m, req.id)
    asyncio.run(go())
    assert to(sent, chat) == [wording.dm_floor_line("done")]
    other = dm_request(m, chat, mode, meta, state="running")
    s = m.get(chat)
    s.inbound_id = other.inbound_id

    async def answered():
        await s.send_to_sender("Here is the order list.", role="answer")
        m.store.set_state(other.id, "done")
        await dmfloor.after_request(m, other.id)
    asyncio.run(answered())
    assert to(sent, chat)[-1] == "Here is the order list."


def test_an_acknowledgement_alone_does_not_count_as_the_end(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["sms"]
    req = dm_request(m, chat, mode, meta, state="running")
    s = m.get(chat)
    s.inbound_id = req.inbound_id

    async def go():
        await s.send_to_sender("On it.", role="ack")
        m.store.set_state(req.id, "done")
        await dmfloor.after_request(m, req.id)
    asyncio.run(go())
    assert to(sent, chat) == ["On it.", wording.dm_floor_line("done")]


def test_the_owners_own_request_that_ends_quiet_tells_him(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P", scopes=["calendar"], summary="s"))
    m.executor.result = {"ok": True, "summary": "", "raw": "", "tool_calls": [], "outcome": "quiet",
                         "quiet_reason": "nothing new"}
    say(m, CONSOLE_CHAT, "console", {"sender": CONSOLE_CHAT, "_console_owner": True}, "check the shop inbox")
    assert m.executor.ran
    assert to(sent, CONSOLE_CHAT)[-1:] == [wording.dm_floor_line("done")]


def test_a_scheduled_or_group_request_is_unchanged(tmp_path):
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["sms"]
    req = dm_request(m, chat, mode, meta, state="done")
    m.store._db.execute("UPDATE requests SET inbound_id=NULL WHERE id=?", (req.id,))
    m.store._db.commit()
    asyncio.run(dmfloor.after_request(m, req.id))
    group = dm_request(m, "grp-shop", "imessage", {"sender": "+15550107777", "to": "grp-shop",
                                                   "conversation_kind": "group"}, state="done")
    asyncio.run(dmfloor.after_request(m, group.id))
    assert to(sent, chat) == [] and to(sent, "grp-shop") == []


def test_a_fragment_handed_to_a_running_run_waits_for_that_runs_end(tmp_path, monkeypatch):
    from inkbox_claude.gate.manager import GateSession
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["telegram"]
    req = dm_request(m, chat, mode, meta, state="running")

    async def handed(self, body):
        # As a burst fragment or a steer is: kept as an addition to the run, no acknowledgement of its own.
        m.store.claim_run_message(int(self.inbound_id), req.id)
        return True
    monkeypatch.setattr(GateSession, "_follow_up_on_open_requests", handed)
    say(m, chat, mode, meta, "and the invoices too")
    assert to(sent, chat) == []                                      # the run's answer covers it...

    async def ended():
        m.store.set_state(req.id, "done")
        await settle()
    asyncio.run(ended())
    assert to(sent, chat) == [wording.dm_floor_line("done")]         # ...and its end is told


def test_the_owners_typed_yes_on_a_card_is_answered(tmp_path):
    from test_gate import approver_meta
    m, sent = make_manager(tmp_path)
    chat, mode, meta = CHANNELS["email"]
    pending = dm_request(m, chat, mode, meta, state="pending")

    async def go():
        await m.send_approval_text(m.store.get_request(pending.id))
        before = len(sent)
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await settle()
        return before
    before = asyncio.run(go())
    assert m.store.get_request(pending.id).state != "pending"
    assert [x for x in sent[before:] if x[2] == "imessage"]          # he hears something for his yes
