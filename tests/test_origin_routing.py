"""An answer goes where it was asked, and nowhere else unless the owner named another place (gate/destination.py).

The owner's rule (2026-12-24): work he asked for in a group showed typing, progress and results in his private chat. Each
request keeps the chat it was asked in, everything said about it goes there, a thing goes to another chat only when his
own words (or his yes on a card showing it) named that chat, and the one place every message is written out checks it.

A real manager on a throwaway store; the channel is a recording stub, so nothing is sent anywhere. Every person, group,
address and id here is made up."""
from __future__ import annotations

import ast
import asyncio
import functools
import json
import logging
import pathlib
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import destination, groupask, outcomes, permhook, runguard, sessionloop, understand  # noqa: F401
from inkbox_claude.gate.manager import HELD_FOR_OWNER, OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_gate import approver_meta
from tests.test_group_ask import GROUP, GROUP_ID, OTHER_TG, group_meta, group_request, taps
from tests.test_owner_channel import IM, OWNER_TG, TG, build
from tests.quiet import until_quiet
from tests.test_stay_on_channel import _clean_settings  # noqa: F401 - the same settings reset

OTHER_GROUP = "tg:-100777"
PRIVATE = {"telegram_chat_id": OWNER_TG, "telegram_user_id": OWNER_TG, "conversation_kind": "direct",
           "sender": f"telegram:{OWNER_TG}"}


def places(channel):
    return [t for t, _, _, _ in channel.sent]


def typing_seen(m):
    seen = []

    async def ping(chat_id, mode, meta):
        seen.append(str((meta or {}).get("telegram_chat_id") or (meta or {}).get("conversation_id") or chat_id))
    m.typing_fn = destination.typing(ping)
    return seen


def other_group(m, title="Weekend Hikers"):
    m.store.set_thread(OTHER_GROUP, "idle", mode="telegram", meta={
        "telegram_chat_id": OTHER_GROUP[3:], "conversation_kind": "group", "group_title": title})


class Run:
    """A run that says progress while it works, then ends with its answer."""

    def __init__(self, m, during=None, answer="The hall opens at nine."):
        self.m, self.during, self.answer, self.ran = m, during, answer, []

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.ran.append(req.id)
        session = self.m._run_sessions.get(req.id) or self.m.get(req.chat_id)
        await self.m._say_working(session, req, "Still on the hall, 1 min in.", progress=True)
        if self.during is not None:
            await self.during(req)
        return {"ok": True, "summary": self.answer, "raw": self.answer, "tool_calls": ["WebSearch"]}


def works(m, run, summary="Hall hours"):
    m.executor = run
    m.router.next = RouterOutput(reply="On it.", task="new", task_title=summary,
                                 request=RouterRequest(prompt="look it up", scopes=["web"], summary=summary))
    m.router.next_note = RouterOutput(reply=run.answer, task="T1")


async def settle():
    await until_quiet()


def requests(m):
    ids = [r["id"] for r in m.store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()]
    return [m.store.get_request(int(i)) for i in ids]


def request_in(m, chat, text, *, mode="telegram", sender=f"telegram:{OWNER_TG}", state="running", by_owner=True):
    inbound = m.store.add_message(OWNER_THREAD if chat == TG else chat, "inbound", text, mode)
    tid = m.store.create_task("Work", [])["id"]
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name="Sam Owner", mode=mode, subject="",
                                 original_message=text, summary="Work", scopes=[], prompt=f"p {text}", state=state,
                                 task_id=tid, inbound_id=inbound)
    destination.name_places(m, req, text, by_owner=by_owner)
    return m.store.get_request(req.id)


async def as_run(req, coro):
    token = runguard.bind(req.id)
    try:
        return await coro
    finally:
        runguard.unbind(token)


# --- asked in a group, answered in that group -------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("user", [OWNER_TG, OTHER_TG])
async def test_asked_in_a_group_everything_is_said_in_that_group(tmp_path, monkeypatch, user):
    m, channel = build(tmp_path, monkeypatch)
    seen = typing_seen(m)

    async def more(req):
        # Said through the function that talks to the owner, and the send tool called with his own name.
        if user == OWNER_TG:
            await m.send_to_approver("Halfway: one page left.", about=req)
            await outcomes.send_message({"to": "owner", "text": "The hall opens at nine."}, m, req)
    works(m, Run(m, more))
    monkeypatch.setattr(type(m.store), "trust_for", lambda self, handles: {"scopes": ["web"], "level": "trusted"},
                        raising=False)
    await m.get(GROUP).handle_inbound("@helper when does the hall open", "telegram",
                                      group_meta(user, message_id=f"{GROUP}:60"))
    await settle()
    said = [(t, text) for t, text, _, _ in channel.sent]
    if user == OWNER_TG:
        assert m.executor.ran and any("Still on the hall" in x for _, x in said), said
        assert set(places(channel)) == {GROUP}, said                # nothing in either of his private chats
    else:
        to_them = [x for t, x in said if t not in (TG, IM)]
        assert to_them and {t for t, _ in said} - {TG, IM} == {GROUP}, said
    assert seen and set(seen) == {GROUP_ID}                         # typing too
    req = requests(m)[0]
    assert req.origin["chat"] == GROUP and req.origin["asked"] is True
    await m.close_all()


@pytest.mark.asyncio
async def test_someone_elses_answer_goes_to_their_group(tmp_path, monkeypatch):
    from inkbox_claude.gate import grouppost

    async def fits(text, who):
        return True, text
    monkeypatch.setattr(grouppost, "ensure", fits)      # how a group reply is worded is its own test
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "0")
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m, sender=f"telegram:{OTHER_TG}", name="Dana Guest", text="@helper when does the hall open")
    out = await as_run(req, outcomes.send_message({"to": "requester", "text": "It opens at nine."}, m, req))
    assert out.startswith("Sent to") and places(channel) == [GROUP]
    await m.close_all()


@pytest.mark.asyncio
async def test_his_card_for_a_group_request_is_in_the_group_and_only_he_can_press_it(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    taps(monkeypatch)
    other_group(m)
    req = group_request(m, text="@helper post the plan to Weekend Hikers")
    destination.name_places(m, req, req.original_message, by_owner=True)
    m.store.put_status(req.id, groupask.PRIVATE_KEY, groupask.digest(None, [], resumed=False))
    req = m.store.get_request(req.id)
    held = await m.hold_message(req, OTHER_GROUP, "The plan", "telegram", {"telegram_chat_id": OTHER_GROUP[3:],
                                                                          "group_title": "Weekend Hikers"})
    (target, _, _, meta), = channel.sent
    assert target == GROUP and meta["group_ask"] is True and meta["telegram_buttons"]
    row = m.store.newest_card(held.id)
    tap = {"from_id": OWNER_TG, "chat_type": "supergroup", "is_bot": False}
    assert groupask.tap_allowed(OWNER_TG, tap, row) and not groupask.tap_allowed(OWNER_TG, {**tap, "from_id": OTHER_TG}, row)
    channel.sent.clear()
    await m.decide_request(held.id, "yes")
    assert [t for t, x, _, _ in channel.sent if x == "The plan"] == [OTHER_GROUP]
    assert [t for t, x, _, _ in channel.sent if x.startswith("Sent to")] == [GROUP]     # that it went: where he asked
    await m.close_all()


@pytest.mark.asyncio
async def test_a_card_that_would_show_the_group_his_private_reads_stays_in_his_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    other_group(m)
    req = group_request(m, text="@helper post the plan to Weekend Hikers")
    m.store.put_status(req.id, groupask.PRIVATE_KEY, groupask.digest(None, ["From: Riley Park, Harbor Grill"],
                                                                     resumed=False))
    await m.hold_message(m.store.get_request(req.id), OTHER_GROUP, "Dinner is at Harbor Grill", "telegram",
                         {"telegram_chat_id": OTHER_GROUP[3:], "group_title": "Weekend Hikers"})
    assert set(places(channel)) <= {TG, IM} and channel.sent
    await m.close_all()


@pytest.mark.asyncio
async def test_a_line_back_to_his_words_in_a_group_with_no_request_goes_there(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)

    async def command(self, session, text):
        await self.send_to_approver("No open tasks.")
        return True
    monkeypatch.setattr(type(m), "handle_task_command", command)
    monkeypatch.setattr(type(m.get(GROUP)), "_inbound_chain",
                        lambda self, body, notify, sent_before: self.m.handle_task_command(self, body))
    await m.get(GROUP).handle_inbound("tasks", "telegram", group_meta(OWNER_TG, message_id=f"{GROUP}:61"))
    assert places(channel) == [GROUP] and destination.group_turn() is None
    await m.close_all()


@pytest.mark.asyncio
async def test_a_card_whose_buttons_work_only_in_his_chat_stays_there_and_a_failure_is_said_in_the_group(
        tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m)
    keep = [[{"text": "Keep going", "callback_data": "x"}]]
    await m.send_to_approver("Stopped early.", kind="approval", buttons=keep, about=req)
    assert places(channel) == [TG] and channel.sent[0][3]["telegram_buttons"] == keep
    channel.sent.clear()
    m.store.set_state(req.id, "failed", status={"error": "no venue found"})
    await m.send_to_approver("I could not book it.", failure=req)
    assert places(channel) == [GROUP] and "telegram_buttons" not in channel.sent[0][3]
    await m.close_all()


# --- asked in his private chat ----------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_asked_in_his_private_chat_everything_stays_there(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    seen = typing_seen(m)
    works(m, Run(m))
    await m.get(TG).handle_inbound("when does the hall open", "telegram", dict(PRIVATE))
    await settle()
    assert m.executor.ran and set(places(channel)) == {TG} and set(seen) == {OWNER_TG}
    await m.close_all()


# --- asked by email ---------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_asked_by_email_answered_on_that_thread(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    chat = "contact-9"

    def mail(subject, mid):
        return {"to": "dana@example.org", "sender": "dana@example.org", "subject": subject, "message_id": mid,
                "thread_id": f"t-{mid}"}
    m.store.set_thread(chat, "idle", mode="email", meta=mail("Hall hours", "<one@example.org>"))
    req = request_in(m, chat, "When does the hall open?", mode="email", sender="dana@example.org", by_owner=False)
    # A second email from the same person, about something else, arrives before the answer goes out.
    m.store.set_thread(chat, "idle", mode="email", meta=mail("Parking", "<two@example.org>"))
    s = m.get(chat)
    s.mode, s.reply_meta = "email", mail("Parking", "<two@example.org>")
    await as_run(req, outcomes.send_message({"to": "requester", "text": "It opens at nine."}, m, req))
    (target, _, mode, meta), = channel.sent
    assert (target, mode) == (chat, "email") and meta["to"] == "dana@example.org"
    assert meta["subject"] == "Hall hours" and meta["message_id"] == "<one@example.org>"
    await m.close_all()


@pytest.mark.asyncio
async def test_the_email_channel_replies_in_the_thread():
    from inkbox_claude import gateway
    sent = []
    identity = SimpleNamespace(send_email=lambda **kw: sent.append(kw) or SimpleNamespace(id="m1"))
    gw = SimpleNamespace(cfg=SimpleNamespace(identity="x"), _active_call_ws={},
                         _inkbox=SimpleNamespace(get_identity=lambda _i: identity))
    await gateway.InkboxGateway.send_to_contact(gw, "contact-9", "It opens at nine.", "email", {
        "to": "dana@example.org", "subject": "Hall hours", "message_id": "<one@example.org>"})
    assert sent[0]["in_reply_to_message_id"] == "<one@example.org>" and sent[0]["subject"] == "Re: Hall hours"


# --- a place he named -------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_it_to_a_named_group_from_his_private_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "1")
    other_group(m)
    req = request_in(m, TG, "send the plan to Weekend Hikers")
    assert [e["addresses"] for e in req.named] == [["t:-100777"]] and req.named[0]["by"] == "owner"
    asked_first = permhook.decide(req, outcomes.SEND_TOOL, {"to": "Weekend Hikers", "text": "The plan"},
                                  [outcomes.SEND_TOOL], from_owner=True, protected=[], manager=m, confirm_sends=False,
                                  owner_handle=lambda *_: False)
    assert asked_first[0] != "deny"                                 # decided as it always was, not refused
    await m._say_working(m.get(TG), req, "Still on the plan, 1 min in.", progress=True)
    out = await as_run(req, outcomes.send_message({"to": "Weekend Hikers", "text": "The plan"}, m, req))
    assert out.startswith("Held for")                               # his yes first, as before
    held = [r for r in m.store.pending() if (r.status or {}).get("held_message")][0]
    assert held.status["held_message"]["target"] == OTHER_GROUP
    assert held.origin == req.origin                                # the card's request was asked where this one was
    assert set(places(channel)) == {TG}                             # its card: his private chat
    channel.sent.clear()
    await m.decide_request(held.id, "yes")
    assert [(t, x) for t, x, _, _ in channel.sent] == [(OTHER_GROUP, "The plan"), (TG, "Sent to Weekend Hikers.")]
    await m.close_all()


@pytest.mark.asyncio
async def test_what_the_understanding_step_read_is_kept_and_resolved(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    other_group(m)
    req = request_in(m, TG, "put it up for the hikers too")
    destination.name_places(m, req, "", by_owner=True, chosen=understand._send_to({"send_to": ["the Weekend Hikers"]}))
    assert destination.is_named(m, m.store.get_request(req.id), OTHER_GROUP, "telegram", {})
    assert '"send_to"' in understand.SYSTEM
    await m.close_all()


@pytest.mark.parametrize("words,expect", [
    ("send the plan to Weekend Hikers", ["t:-100777"]),
    ("forward this in Weekend Hikers and text dana@example.org", ["t:-100777", "e:dana@example.org"]),
    ("what did Weekend Hikers say about the plan", []),             # named, but not as somewhere to send
    ("summarize the plan", []),
    ("send me the plan", []),                                       # "me" is whoever is asking, here
])
def test_the_places_words_name(tmp_path, monkeypatch, words, expect):
    m, _ = build(tmp_path, monkeypatch)
    other_group(m)
    found = destination.places_in(m, words, "owner")
    assert sorted(a for e in found for a in e["addresses"]) == sorted(expect)


@pytest.mark.asyncio
async def test_somebody_named_by_no_known_name_waits_for_his_yes_on_the_exact_card(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "0")
    req = request_in(m, TG, "email the venue about the deposit")
    mail = ("email:desk@example.org", "Is the deposit due?", "email", {"to": "desk@example.org", "_inkbox_tool": True})
    assert await as_run(req, m.send(*mail)) is HELD_FOR_OWNER and set(places(channel)) == {TG}
    held = [r for r in m.store.pending() if (r.status or {}).get("held_message")][0]
    channel.sent.clear()
    await m.decide_request(held.id, "yes")
    assert "email:desk@example.org" in places(channel)
    # What the understanding step read settles it: then only the place it read is named.
    known = request_in(m, TG, "email the venue about the deposit")
    destination.name_places(m, known, "", by_owner=True, chosen=["frontdesk@example.org"])
    known = m.store.get_request(known.id)
    assert destination.standing(m, known, "e:frontdesk@example.org") == "yes"
    assert destination.standing(m, known, "e:desk@example.org") == ""
    await m.close_all()


@pytest.mark.parametrize("words,unsettled", [
    ("send it", True), ("ok looks good, send it now", True), ("reply to them", True), ("text the plumber", True),
    ("what is in the message", False), ("send me the list", False), ("post a summary here", False),
])
def test_words_that_say_send_but_not_where_need_his_yes_on_the_card(tmp_path, monkeypatch, words, unsettled):
    m, _ = build(tmp_path, monkeypatch)
    assert [e["addresses"] for e in destination.places_in(m, words, "owner")] == ([[]] if unsettled else [])


@pytest.mark.asyncio
async def test_dm_me_from_a_group_reaches_his_private_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m, text="@helper dm me the list")
    destination.name_places(m, req, req.original_message, by_owner=True)
    await as_run(req, m.send(TG, "The list", "telegram", {"telegram_chat_id": OWNER_TG, destination.TALK: True}))
    assert places(channel) == [TG]
    await m.close_all()


# --- a place nobody named ---------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_thing_to_a_chat_nobody_named_is_refused_and_logged(tmp_path, monkeypatch, caplog):
    m, channel = build(tmp_path, monkeypatch)
    other_group(m)
    req = request_in(m, TG, "write up the plan")
    with caplog.at_level(logging.WARNING):
        out = await as_run(req, outcomes.send_message({"to": "Weekend Hikers", "text": "The plan"}, m, req))
    assert out == destination.NOT_NAMED and channel.sent == [] and m.store.pending() == []
    assert f"[outbox] #{req.id} destination refused" in caplog.text
    # The same at the run's call, so no card is raised for it either.
    decision = permhook.decide(req, outcomes.SEND_TOOL, {"to": "Weekend Hikers", "text": "The plan"},
                               [outcomes.SEND_TOOL], from_owner=True, protected=[], manager=m, confirm_sends=True,
                               owner_handle=lambda *_: False)
    assert decision[0] == "deny" and decision[2] == "destination"
    # And through the assistant's own send tools.
    with pytest.raises(destination.Refused):
        await as_run(req, m.send("email:dana@example.org", "The plan", "email", {"to": "dana@example.org",
                                                                                "_inkbox_tool": True}))
    assert channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
async def test_talk_addressed_to_the_wrong_chat_goes_to_the_origin(tmp_path, monkeypatch, caplog):
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m)
    with caplog.at_level(logging.WARNING):
        await as_run(req, m.send(TG, "Still on it.", "telegram", {
            "telegram_chat_id": OWNER_TG, destination.TALK: True, "telegram_buttons": [[{"text": "Stop"}]],
            "_fallback": {"target": IM, "mode": "imessage", "text": "Still on it.", "meta": {}}}, record=False))
    (target, _, _, meta), = channel.sent
    assert target == GROUP and meta["telegram_chat_id"] == GROUP_ID
    assert "_fallback" not in meta and "telegram_buttons" not in meta      # nothing that leads back to his private chat
    assert f"[outbox] #{req.id} destination corrected" in caplog.text
    await m.close_all()


@pytest.mark.asyncio
async def test_routing_details_that_disagree_with_the_target_are_caught(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    other_group(m)
    req = request_in(m, TG, "write up the plan")
    with pytest.raises(destination.Refused):        # addressed to his chat, delivered to another: the channel reads meta
        await as_run(req, m.send(TG, "The plan", "telegram", {"telegram_chat_id": OTHER_GROUP[3:]}))
    assert channel.sent == []
    await m.close_all()


@pytest.mark.asyncio
async def test_a_place_someone_else_named_waits_for_his_yes(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "0")
    other_group(m)
    req = group_request(m, sender=f"telegram:{OTHER_TG}", name="Dana Guest", text="@helper post it in Weekend Hikers")
    destination.name_places(m, req, req.original_message, by_owner=False)
    req = m.store.get_request(req.id)
    out = await as_run(req, m.send(OTHER_GROUP, "The plan", "telegram", {"telegram_chat_id": OTHER_GROUP[3:]}))
    assert out is HELD_FOR_OWNER and OTHER_GROUP not in places(channel) and set(places(channel)) <= {TG, IM}
    await m.close_all()


def test_typing_never_shows_in_another_chat():
    seen = []

    async def ping(chat_id, mode, meta):
        seen.append(meta["telegram_chat_id"])
    asyncio.run(destination.typing(ping)(GROUP, "telegram", {"telegram_chat_id": OWNER_TG}))
    assert seen == [GROUP_ID]


# --- nothing asked for it ---------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_what_no_request_asked_for_reaches_his_private_chat(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver("A new email from the landlord.", kind="proactive")                 # a feed notice
    await m.send_to_approver("The club inbox is empty again.", kind="proactive", unprompted=True, topic="goals")
    sched = SimpleNamespace(id=4, chat_id=OWNER_THREAD, origin_mode="imessage",
                            origin_chat_id=json.dumps({"chat_id": IM, "meta": approver_meta()}))
    await m.send_schedule_notice(sched, "Weekly summary: nothing new.")
    asked = group_request(m)                                        # even from inside a run asked for in a group
    await as_run(asked, m.send_to_approver("Two goals moved.", kind="proactive", unprompted=True, topic="goals"))
    assert set(places(channel)) == {TG} and len(channel.sent) == 4
    await m.close_all()


def test_an_older_database_gains_the_two_fields(tmp_path):
    from inkbox_claude.gate.store import Store
    path = tmp_path / "old.db"
    old = Store(str(path))
    for column in ("origin_json", "named_json"):
        old._db.execute(f"ALTER TABLE requests DROP COLUMN {column}")
    old._db.commit()
    s = Store(str(path))
    tid = s.create_task("Work", [])["id"]
    req = s.create_request(chat_id=TG, sender="x", sender_name="", mode="telegram", subject="", original_message="a",
                           summary="a", scopes=[], prompt="a", state="running", task_id=tid, inbound_id=3)
    assert req.origin == {"chat": TG, "mode": "telegram", "meta": {"telegram_chat_id": OWNER_TG}, "asked": True}


# --- the structure: one way out, checked there ------------------------------------------------------------------------

ROOT = pathlib.Path(__file__).resolve().parents[1] / "inkbox_claude"


_parse = functools.lru_cache(maxsize=None)(ast.parse)       # two tests walk the same modules; a tree is only read


def _calls(tree, wanted):
    """{innermost function: [call, ...]} for each `x.<name>(...)` with (x's last name, name) in `wanted`."""
    out = {}

    def walk(node, fn):
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                base = child.func.value
                name = base.attr if isinstance(base, ast.Attribute) else base.id if isinstance(base, ast.Name) else ""
                if (name, child.func.attr) in wanted:
                    out.setdefault(here, []).append(child)
            walk(child, here)
    walk(tree, "")
    return out


def senders(source, rel):
    owner = {"m", "manager"} | ({"self"} if rel == "gate/manager.py" else set())
    return {f"{rel}:{fn}" for fn in _calls(_parse(source), {(o, "send") for o in owner})}


def bypasses(source, rel):
    """Functions that write to the Outbox or the channel without manager.send."""
    wanted = {(o, n) for o in ("self", "m", "manager", "store") for n in ("_send", "send_fn", "add_outbox")}
    return {f"{rel}:{fn}" for fn in _calls(_parse(source), wanted)}


# manager.send is the only caller of _send. The rest is the delivery of rows already checked, and rows no person reads.
PAST_THE_CHECK = {
    "gate/manager.py:send", "gate/manager.py:_send", "gate/manager.py:_deliver_outbox",
    "gate/manager.py:_outbox_fallback", "gate/manager.py:_fallback_outbox", "gate/manager.py:_dispatch_held",
    "gate/manager.py:send_schedule_notice",         # only with the Outbox switched off
    "gate/notify.py:keep",                          # kept for the console, never sent
    "gate/sessionloop.py:queue",                    # a review written into the session that sent the proof
}


def _tree():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if not rel.startswith("gate/replay/") and rel != "sessions.py":     # the replay's stub; the pre-gate manager
            yield rel, path.read_text()


@pytest.mark.slow
def test_every_sender_is_on_the_list_with_its_origin():
    found = set().union(*(senders(src, rel) for rel, src in _tree()))
    assert not found - set(destination.SOURCES), "a new sender: add it to destination.SOURCES with its origin"
    assert not set(destination.SOURCES) - found, "no longer sends: take it off destination.SOURCES"


@pytest.mark.slow
def test_nothing_reaches_the_outbox_past_the_check():
    found = set().union(*(bypasses(src, rel) for rel, src in _tree()))
    assert not found - PAST_THE_CHECK, "sends past the destination check: use manager.send"
    src = (ROOT / "gate/manager.py").read_text()
    send = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.AsyncFunctionDef) and n.name == "send")
    body = ast.get_source_segment(src, send)
    assert 0 < body.index("destination.ruling(self, target, mode, meta)") < body.index("self._send(")


def test_the_structure_test_sees_a_bypass():
    assert bypasses("async def quick(manager):\n    await manager.send_fn('tg:1', 'x', 'telegram', {})", "gate/new.py")
    assert bypasses("def quick(store):\n    store.add_outbox('a', 'b', 'telegram', 'x', {}, 'reply')", "gate/new.py")
    assert senders("async def quick(manager):\n    await manager.send('tg:1', 'x', 'telegram', {})", "gate/new.py") \
        - set(destination.SOURCES)


def test_only_code_that_shows_him_a_card_marks_a_message_as_meant_for_his_own_chat():
    users = {rel for rel, src in _tree() if "TO_HIM" in src and rel != "gate/destination.py"}
    assert users == {"gate/manager.py", "gate/settingcard.py"}


# --- his yes to a run's own question names the place in that question --------------------------------------------------

def asks_him(m, req, question, options=("Yes", "No")):
    m.store.set_state(req.id, "pending", status={
        "deferred": {"kind": "ask", "id": "d1", "input": {"question": question}},
        "ask": {"question": question, "options": list(options), "kind": "input"}})
    return m.store.get_request(req.id)


@pytest.mark.parametrize("decision,note", [("answer", "Yes"), ("answer", "yes."), ("yes", "")])
def test_a_yes_to_a_question_that_names_a_group_names_that_group(tmp_path, monkeypatch, decision, note):
    m, _ = build(tmp_path, monkeypatch)
    other_group(m)
    req = asks_him(m, request_in(m, TG, "look at this"), "Should I also post the summary in the Weekend Hikers group?")
    where = destination.address(OTHER_GROUP, "telegram", {"telegram_chat_id": OTHER_GROUP[3:]})
    assert destination.standing(m, req, where) == ""
    destination.on_decision(m, req, decision, note, destination_owner())
    assert destination.standing(m, m.store.get_request(req.id), where) == "yes"


def destination_owner():
    from inkbox_claude.instance import OWNER_FIRST
    return OWNER_FIRST


@pytest.mark.parametrize("decision,note,actor", [
    ("answer", "No", None), ("no", "", None), ("answer", "only the first page", None), ("answer", "Yes", "someone else")])
def test_any_other_answer_names_nothing(tmp_path, monkeypatch, decision, note, actor):
    m, _ = build(tmp_path, monkeypatch)
    other_group(m)
    req = asks_him(m, request_in(m, TG, "look at this"), "Should I also post the summary in the Weekend Hikers group?")
    destination.on_decision(m, req, decision, note, actor or destination_owner())
    where = destination.address(OTHER_GROUP, "telegram", {"telegram_chat_id": OTHER_GROUP[3:]})
    assert destination.standing(m, m.store.get_request(req.id), where) == ""


def test_a_yes_to_a_question_naming_two_places_still_needs_the_exact_card(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    other_group(m)
    m.store.set_thread("tg:-100888", "idle", mode="telegram", meta={
        "telegram_chat_id": "-100888", "conversation_kind": "group", "group_title": "Book Circle"})
    req = asks_him(m, request_in(m, TG, "look at this"),
                   "Should I post it in the Weekend Hikers group, or send it to Book Circle?")
    destination.on_decision(m, req, "answer", "Yes", destination_owner())
    where = destination.address(OTHER_GROUP, "telegram", {"telegram_chat_id": OTHER_GROUP[3:]})
    assert destination.standing(m, m.store.get_request(req.id), where) == "ask"
