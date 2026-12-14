"""A request is the owner's only when its own message is from him (2026-12-14).

A group chat's session takes the routing of whoever wrote in it last. When that was the owner, the
whole group counted as his own chat (_approver_chat_ids), so every request from that group was judged
his: shown as "You", run with his access, its held steps passed under his own-task rules, and its result
said and delivered as his. Now his is decided by the verified sender stored with the request, on every
channel the bot has groups on; who spoke last, and which chat it is, decide nothing.

Kept: his own messages in a group are still his requests with his access, and his answer to someone
else's ask still answers it. No network.
"""

from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.gate import askcard, hosttools, outcomes, permhook
from inkbox_claude.gate.scopes import OWNER_ONLY_SCOPES

from test_ask_poll import make_manager

OWNER_TG = "6755550195"
OWNER_PHONE = "+15550100001"         # make_manager's approver_phone
SAM_TG = "4242"
SAM_PHONE = "+15550100777"


def _tg(uid, name):
    return {"sender": f"telegram:{uid}", "to": "-5275550107", "telegram_chat_id": "-5275550107",
            "telegram_user_id": uid, "contact": {"name": name}, "conversation_kind": "group",
            "group_title": "Weekend Hikers", "addressed": True}


def _wa(phone, name):
    return {"conversation_id": "wa-group-1", "sender": phone, "contact": {"name": name},
            "conversation_kind": "group", "group_title": "Weekend Hikers", "message_id": "wa-1",
            "participants": [OWNER_PHONE, phone]}


# Each channel the bot has groups on, where a group's session reads as the owner while he was the
# last to write in it: Telegram (his user id) and WhatsApp (his number).
CHANNELS = {
    "telegram": {"chat": "tg:-5275550107", "owner": (f"telegram:{OWNER_TG}", _tg(OWNER_TG, "Robin Vale")),
                 "sam": (f"telegram:{SAM_TG}", _tg(SAM_TG, "Sam Rivera"))},
    "whatsapp": {"chat": "whatsapp:wa-group-1", "owner": (OWNER_PHONE, _wa(OWNER_PHONE, "Robin Vale")),
                 "sam": (SAM_PHONE, _wa(SAM_PHONE, "Sam Rivera"))},
}


def _manager(tmp_path, channel):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_TG
    c = CHANNELS[channel]
    m.store.set_thread(c["chat"], "idle", mode=channel,
                       meta={"conversation_kind": "group", "group_title": "Weekend Hikers"})
    return m, sent


def _request(m, channel, who="sam", *, scopes=("web",), state="pending", words="what is on the calendar this week"):
    c = CHANNELS[channel]
    sender = c[who][0]
    return m.store.create_request(
        chat_id=c["chat"], sender=sender, sender_name="Sam Rivera" if who == "sam" else "Robin Vale",
        mode=channel, subject="", original_message=words, summary=words, scopes=list(scopes),
        prompt=words, state=state, task_id=m.store.create_task(words)["id"])


def _speaks(m, channel, who):
    """Someone writes in the group: the session takes that message's routing, as _handle_inbound does."""
    c = CHANNELS[channel]
    s = m.get(c["chat"])
    s.mode = channel
    s.reply_meta = dict(c[who][1])
    assert s.in_group()
    return s


@pytest.fixture(params=sorted(CHANNELS))
def channel(request):
    return request.param


# -- the mechanism -------------------------------------------------------------------------------


def test_owner_speaking_last_in_a_group_does_not_make_someone_elses_request_his(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel)
    s = _speaks(m, channel, "owner")
    assert s.is_approver()                      # his own message is his, with his power, in this turn
    assert CHANNELS[channel]["chat"] not in m._approver_chat_ids()
    assert not m._is_owner_request(req)
    assert not m._owner_message(req)
    assert not m._asked_by_owner(req)
    assert not m._own_task(req)
    assert not hosttools.owner_asked_request(m, req)


def test_a_group_he_writes_in_is_never_recorded_as_his_own_chat(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    m.router.next = type(m.router.next)(reply=None, request=None)
    c = CHANNELS[channel]
    asyncio.run(m.get(c["chat"]).handle_inbound("morning all", channel, dict(c["owner"][1])))
    assert c["chat"] not in m.store.owner_threads()


def test_after_a_restart_the_groups_stored_route_does_not_make_it_his(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    c = CHANNELS[channel]
    _speaks(m, channel, "owner")
    m.store.set_thread(c["chat"], "idle", mode=channel, meta=m.get(c["chat"]).reply_meta_for_store())
    m.sessions.clear()                           # the service restarted
    req = _request(m, channel)
    m.get(c["chat"])                             # the group's session comes back from its stored route
    assert not m._is_owner_request(req) and not m._asked_by_owner(req)
    assert not m._owner_message(req)


# -- a. how it is shown ---------------------------------------------------------------------------


def test_someone_elses_ask_is_shown_as_theirs_not_you(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel)
    _speaks(m, channel, "owner")
    assert m._ask_who(req) == "Sam Rivera"
    line = askcard.trigger(req, m)
    assert "You" not in str(line.get("line") or line), line
    assert "Sam Rivera" in str(line), line


# -- b. which permissions it runs with -------------------------------------------------------------


def test_someone_elses_approved_request_runs_with_their_access_not_his(tmp_path, channel):
    async def scenario():
        m, _ = _manager(tmp_path, channel)
        seen = []

        async def run(req, context="", prior_work="", model=None, **kw):
            seen.append(kw.get("from_owner"))
            return {"ok": True, "summary": "done", "tool_calls": ["x"], "raw": "done"}
        m.executor.run = run
        req = _request(m, channel)
        _speaks(m, channel, "owner")            # he wrote in the group, then approved from his own chat
        await m.decide_request(req.id, "yes", source="console")
        for _ in range(40):
            if seen:
                break
            await asyncio.sleep(0.05)
        assert seen and seen[0] is False, seen
    asyncio.run(scenario())


def test_someone_elses_run_cannot_reach_his_owner_only_access(tmp_path, channel):
    async def scenario():
        m, sent = _manager(tmp_path, channel)
        req = _request(m, channel, state="running")
        _speaks(m, channel, "owner")
        owner_only = sorted(OWNER_ONLY_SCOPES)[0] if OWNER_ONLY_SCOPES else None
        offered = hosttools.access_choices(req, hosttools.owner_asked_request(m, req))
        assert not (set(offered) & set(OWNER_ONLY_SCOPES))
        if owner_only:
            prompt = await m.handle_access_ask(req, {"access_request": {"scopes": [owner_only], "why": "x"}})
            assert prompt and prompt.startswith("Not available"), prompt
            assert owner_only not in m.store.get_request(req.id).scopes
        # An ordinary scope is asked of him, not granted at once as if he had asked.
        assert await m.handle_access_ask(req, {"access_request": {"scopes": ["email_send"], "why": "x"}}) is None
        assert "email_send" not in m.store.get_request(req.id).scopes
        assert m.store.get_request(req.id).state == "pending"
    asyncio.run(scenario())


def test_his_mac_and_owner_tools_stay_shut_to_someone_elses_run(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel, state="running")
    _speaks(m, channel, "owner")
    assert not permhook.owner_task(req, m, False)
    for tool in ("mcp__host__mac_files", "mcp__host__claude_session_send", "mcp__host__mac_messages"):
        decision, _, kind = permhook.decide(req, tool, {}, {tool}, from_owner=False, protected=[], manager=m,
                                            confirm_sends=False, owner_handle=None)
        assert decision == "deny" and kind == "commander_only", (tool, decision, kind)


# -- c. held steps, always-allow and one-yes rules --------------------------------------------------


def test_his_own_task_rules_do_not_cover_someone_elses_held_step(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel, state="running")
    _speaks(m, channel, "owner")
    assert not m._own_task(req)                 # an "always allow" send rule never applies to it
    assert not permhook.owner_task(req, m, False)   # a step is not his agentic task's, so it is held
    assert not m._answers_owner_in_place(req, CHANNELS[channel]["chat"], CHANNELS[channel]["chat"])
    assert "Sam Rivera" in m.ask_question_text(req, "Which week?")


# -- d. where its result goes ----------------------------------------------------------------------


def test_someone_elses_result_is_not_sent_or_said_as_his(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel, state="running")
    _speaks(m, channel, "owner")
    assert not outcomes._owner_request(m, req)
    dest = outcomes._to_requester(m, req, None)
    assert not dest["owner"] and dest["target"] == CHANNELS[channel]["chat"], dest
    # What the finished run's delivery reads (deliver_late_result, the result notice): not his request,
    # so its closing text is never sent to the group as his own words, nor its notice worded as his.
    assert not m._owner_message(req)
    assert "Sam Rivera" in m.result_notice(req, "Calendar", "Two dates are open.", ok=True,
                                           own=m._owner_message(req))


# -- e. his private memory, notes and saved texts ---------------------------------------------------


def test_someone_elses_run_is_offered_none_of_his_private_tools(tmp_path, channel):
    from inkbox_claude.gate import graphmem
    from inkbox_claude.gate.manager import _owner_request
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel, state="running")
    _speaks(m, channel, "owner")
    from_owner = _owner_request(m, req)          # what its run is started with (execute)
    assert from_owner is False
    # Neither the commander's tools (his Mac, his Claude sessions, his connections) nor the owner-gated
    # ones (his skills, his saved texts) are built into the run: the executor gives them to a run only
    # when from_owner or _asked_by_owner holds.
    assert not m._asked_by_owner(req) and not hosttools.owner_asked_request(m, req)
    assert graphmem.groups_for_request(m.store, req, from_owner) is not None    # never every memory group
    offered = hosttools.access_choices(req, hosttools.owner_asked_request(m, req))
    assert not (set(offered) & set(OWNER_ONLY_SCOPES))


# -- kept: his own words in a group are his ---------------------------------------------------------


def test_his_own_group_message_is_still_his_with_his_access(tmp_path, channel):
    m, _ = _manager(tmp_path, channel)
    req = _request(m, channel, who="owner", state="running")
    _speaks(m, channel, "sam")                  # someone else wrote after him
    assert m._asked_by_owner(req) and hosttools.owner_asked_request(m, req)
    assert m._own_task(req) and permhook.owner_task(req, m, False)
    assert m._ask_who(req) == "You"
    assert not m._is_owner_request(req)          # the group is still not his own chat
    assert m._owner_message(req)                 # but the message is his


def test_his_own_group_request_runs_as_his(tmp_path, channel):
    async def scenario():
        m, _ = _manager(tmp_path, channel)
        seen = []

        async def run(req, context="", prior_work="", model=None, **kw):
            seen.append(kw.get("from_owner"))
            return {"ok": True, "summary": "done", "tool_calls": ["x"], "raw": "done"}
        m.executor.run = run
        req = _request(m, channel, who="owner", state="approved")
        _speaks(m, channel, "sam")
        await m.execute(req, notify=False)
        assert seen and seen[0] is True, seen
    asyncio.run(scenario())


def test_his_answer_to_someone_elses_ask_still_answers_it(tmp_path, channel):
    async def scenario():
        m, _ = _manager(tmp_path, channel)
        m.executor.run = _done
        req = _request(m, channel)
        _speaks(m, channel, "owner")
        out = await m.decide_request(req.id, "yes", source="telegram")
        assert out.get("ok"), out
        assert m.store.get_request(req.id).state != "pending"
    asyncio.run(scenario())


async def _done(req, context="", prior_work="", model=None, **kw):
    return {"ok": True, "summary": "done", "tool_calls": ["x"], "raw": "done"}


# -- channels where a group never read as him: still never his -------------------------------------


@pytest.mark.parametrize("mode,chat,sender", [("imessage", "imessage:group-9", OWNER_PHONE),
                                              ("sms", "sms:group-9", OWNER_PHONE)])
def test_an_sms_or_imessage_group_message_never_runs_as_his(tmp_path, mode, chat, sender):
    m, _ = make_manager(tmp_path)
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name="Robin Vale", mode=mode, subject="",
                                 original_message="hi", summary="hi", scopes=[], prompt="hi", state="pending",
                                 task_id=m.store.create_task("hi")["id"])
    assert not m._sent_by_owner(req) and not m._owner_message(req)
