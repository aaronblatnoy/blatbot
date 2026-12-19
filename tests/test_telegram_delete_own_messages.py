"""Deleting the assistant's own Telegram messages (gate/tgdelete.py).

2026-12-19: asked to delete its last three messages in a group, a run said none of its tools could delete Telegram
messages, and the failure came with Try again. The Bot API's deleteMessage removes a bot's own message in a chat or
group within 48 hours, and every message the bot sends is in the outbox with the id Telegram gave it. So the tool
picks only from that record, says each message's result by when it was sent and its opening words, runs at once for
the owner in his direct chat and waits for his yes (a card whose button is Delete) for anyone else.

Made-up chats and messages only; a fake platform client, never the real one."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import hosttools, jevagent, permhook, scopes, tgdelete, wording, writekinds
from inkbox_claude.gate.store import Store

OWNER = "owner@example.com"
GROUP = "Weekend Hikers"
GROUP_TG = "-1009990001"
OTHER_TG = "-1009990002"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


class Manager:
    def __init__(self, store, owner=True):
        self.store = store
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "gate.db"))
    s.set_thread(f"tg:{GROUP_TG}", "idle", "telegram", {"conversation_kind": "group", "group_title": GROUP,
                                                      "telegram_chat_id": GROUP_TG})
    s.set_thread(f"tg:{OTHER_TG}", "idle", "telegram", {"conversation_kind": "group", "group_title": "Book Club",
                                                      "telegram_chat_id": OTHER_TG})
    s.set_thread("tg:4242", "idle", "telegram", {"telegram_chat_id": "4242"})
    return s


def sent(store, chat, message_id, text, *, ago_s, mode="telegram", provider=None):
    row = store.add_outbox(f"tg:{chat}", f"tg:{chat}", mode, text, {}, "reply")
    store.set_outbox_state(row, "sent", provider_message_id=provider or f"tg:{chat}:{message_id}")
    store._db.execute("UPDATE outbox SET sent_at=?, created_at=? WHERE id=?",
                      (time.time() - ago_s, time.time() - ago_s, row))
    store._db.commit()
    return row


def req(words="delete your last three messages in Weekend Hikers", *, chat_id="tg:4242", status=None,
        schedule_id=None):
    return SimpleNamespace(id=7, status=dict(status or {}), schedule_id=schedule_id, chat_id=chat_id, scopes=[],
                           mode="telegram", sender="telegram:1", prompt="", original_message=words, summary="",
                           created_at=time.time())


class FakeBot:
    """The bot's deleteMessage, made up: records each call; `refuse` maps a message id to Telegram's answer."""

    def __init__(self, refuse=None):
        self.calls = []
        self.refuse = dict(refuse or {})

    async def __call__(self, chat_id, message_id):
        self.calls.append((str(chat_id), int(message_id)))
        if message_id in self.refuse:
            raise RuntimeError(f"telegram deleteMessage failed (400): Bad Request: {self.refuse[message_id]}")
        return {}


@pytest.fixture
def bot(monkeypatch):
    from inkbox_claude import telegram
    fake = FakeBot()
    monkeypatch.setattr(tgdelete, "_delete_call", fake)
    monkeypatch.setattr(telegram, "enabled", lambda: True)

    async def never(*_a, **_k):
        raise AssertionError("the real platform was called")
    monkeypatch.setattr(telegram, "_call", never)
    return fake


def run(store, args, *, allowed=True, request=None, owner=True):
    return asyncio.run(tgdelete.run(args, manager=Manager(store, owner), request=request or req(), allowed=allowed))


def status_of(store, row):
    return store.get_outbox(row)["status"]


# ---- what it deletes ------------------------------------------------------------------------------

def test_the_last_three_in_a_group_are_exactly_those_and_their_records_are_marked(store, bot):
    old = sent(store, GROUP_TG, 10, "Trail map for Saturday is pinned.", ago_s=5000)
    rows = [sent(store, GROUP_TG, 11 + i, f"Message number {i} about the hike", ago_s=4000 - i * 1000)
            for i in range(3)]
    elsewhere = sent(store, OTHER_TG, 12, "Chapter four for next week.", ago_s=10)
    out = run(store, {"chat": GROUP, "last": 3})
    assert sorted(bot.calls) == [(GROUP_TG, 11), (GROUP_TG, 12), (GROUP_TG, 13)]
    assert all(status_of(store, r) == "deleted" for r in rows)
    assert status_of(store, old) == "sent" and status_of(store, elsewhere) == "sent"
    assert store.get_outbox(rows[0])["sent_at"] and store.get_outbox(rows[0])["provider_message_id"]
    assert f"{GROUP} on Telegram: 3 of 3 deleted." in out
    # Deleted ones are not listed or counted again.
    assert [r["id"] for r in store.own_telegram_sent(GROUP_TG)] == [old]


def test_a_message_not_in_its_own_record_can_never_be_deleted(store, bot):
    mine = sent(store, GROUP_TG, 20, "See you at the trailhead.", ago_s=600)
    sent(store, GROUP_TG, 0, "Sent elsewhere first", ago_s=300, provider=f"tg:{OTHER_TG}:21")   # not this chat's
    sent(store, GROUP_TG, 0, "Failed send", ago_s=200, provider="tg:-1009990001:not-a-number")
    sent(store, GROUP_TG, 22, "Over email", ago_s=100, mode="email")                            # not the bot
    out = run(store, {"chat": GROUP, "last": 10})
    assert bot.calls == [(GROUP_TG, 20)]
    assert status_of(store, mine) == "deleted" and "1 of 1 deleted" in out
    # No input takes a message id: the schema has none, and a number past the listing is refused.
    assert set(tgdelete.SCHEMA["properties"]) == {"chat", "last", "numbers", "list"}
    assert tgdelete.SCHEMA["additionalProperties"] is False
    out = run(store, {"chat": GROUP, "numbers": [21]})
    assert out.startswith("ERROR") and "no number 21" in out and len(bot.calls) == 1


def test_a_message_past_the_limit_is_too_old_and_the_others_still_go(store, bot):
    old = sent(store, GROUP_TG, 30, "Last month's photos are up.", ago_s=tgdelete.LIMIT_S + 60)
    new = sent(store, GROUP_TG, 31, "Carpool leaves at eight.", ago_s=120)
    out = run(store, {"chat": GROUP, "last": 2})
    assert bot.calls == [(GROUP_TG, 31)]
    assert status_of(store, new) == "deleted" and status_of(store, old) == "sent"
    assert "1 of 2 deleted" in out
    assert "- Too old to delete (Telegram allows 48 hours):" in out and "Last month's photos are up." in out


def test_the_platform_refusing_one_is_said_with_its_reason(store, bot):
    sent(store, GROUP_TG, 40, "First reminder about boots.", ago_s=900)
    refused = sent(store, GROUP_TG, 41, "Second reminder about water.", ago_s=600)
    gone = sent(store, GROUP_TG, 42, "Third reminder about snacks.", ago_s=300)
    bot.refuse = {41: "message can't be deleted for everyone", 42: "message to delete not found"}
    out = run(store, {"chat": GROUP, "last": 3})
    assert "- Refused by Telegram (message can't be deleted for everyone):" in out
    assert "Second reminder about water." in out and status_of(store, refused) == "sent"
    assert "- Already gone:" in out and status_of(store, gone) == "deleted"
    assert "1 of 3 deleted" in out


def test_the_result_names_messages_by_time_and_opening_words_never_ids(store, bot):
    sent(store, GROUP_TG, 50, "<b>Weather</b> looks clear for the ridge walk on Saturday morning, bring layers.",
         ago_s=300)
    listing = run(store, {"chat": GROUP, "list": True}, allowed=False)
    out = run(store, {"chat": GROUP, "numbers": [1]})
    for text in (listing, out):
        assert GROUP in text and "“Weather looks clear for the ridge walk on" in text
        assert tgdelete.when_sent(time.time() - 300) in text
        for raw in (GROUP_TG, "tg:", ":50", "<b>"):
            assert raw not in text, raw
    assert listing.splitlines()[1].startswith("1. ")


def test_here_is_the_chat_the_request_came_from(store, bot):
    sent(store, "4242", 60, "Here is the summary you asked for.", ago_s=60)
    sent(store, GROUP_TG, 61, "Group note.", ago_s=60)
    out = run(store, {"chat": "here", "last": 1}, request=req("delete your last message", chat_id="tg:4242"))
    assert bot.calls == [("4242", 60)] and "1 of 1 deleted" in out


def test_last_counts_only_messages_sent_before_the_request(store, bot):
    earlier = sent(store, GROUP_TG, 70, "Before he asked.", ago_s=600)
    r = req()
    r.created_at = time.time() - 300
    later = sent(store, GROUP_TG, 71, "Deleting my last messages now.", ago_s=60)
    asyncio.run(tgdelete.run({"chat": GROUP, "last": 1}, manager=Manager(store), request=r, allowed=True))
    assert bot.calls == [(GROUP_TG, 70)]
    assert status_of(store, earlier) == "deleted" and status_of(store, later) == "sent"


def test_without_the_owner_or_his_yes_nothing_is_deleted(store, bot):
    row = sent(store, GROUP_TG, 80, "Hello all.", ago_s=60)
    assert run(store, {"chat": GROUP, "last": 1}, allowed=False) == tgdelete.REFUSAL
    assert bot.calls == [] and status_of(store, row) == "sent"


# ---- who may: the owner in his direct chat runs it, anyone else asks him first -------------------------

def decide(store, r, args, *, from_owner):
    return permhook.decide(r, tgdelete.TOOL, args, [tgdelete.TOOL], from_owner=from_owner, protected=[OWNER],
                           manager=Manager(store, owner=from_owner), confirm_sends=False, owner_handle=owner_handle)


def test_asked_by_the_owner_in_his_direct_chat_it_runs(store):
    assert decide(store, req(chat_id="tg:4242"), {"chat": GROUP, "last": 3}, from_owner=True) == ("allow", "", "")


def test_asked_by_someone_else_it_waits_for_the_owner(store):
    r = req(chat_id=f"tg:{GROUP_TG}")
    decision, reason, kind = decide(store, r, {"chat": GROUP, "last": 3}, from_owner=False)
    assert (decision, kind) == ("defer", "destructive") and GROUP in reason
    # The owner asking in the group is held too: only his direct chat runs it at once.
    assert decide(store, r, {"chat": GROUP, "last": 3}, from_owner=True)[0] == "defer"


@pytest.mark.parametrize("status,schedule_id", [({}, 4), ({"followup_id": 3}, None), ({"suggestion_id": 2}, None)])
def test_background_work_never_deletes_at_once(store, status, schedule_id):
    r = req(chat_id="tg:4242", status=status, schedule_id=schedule_id)
    assert decide(store, r, {"chat": GROUP, "last": 3}, from_owner=True)[0] == "defer"


def test_a_listing_always_runs(store):
    assert decide(store, req(chat_id=f"tg:{GROUP_TG}"), {"chat": GROUP, "list": True}, from_owner=False)[0] == "allow"


def test_the_request_to_the_owner_is_a_card_whose_button_is_delete(store):
    from inkbox_claude.gate import askcard, cardtemplates
    sent(store, GROUP_TG, 90, "Parking is at the north lot.", ago_s=900)
    sent(store, GROUP_TG, 91, "Bring a headlamp.", ago_s=600)
    args = {"chat": GROUP, "last": 2}
    call = {"tool": tgdelete.TOOL, "args": args}
    r = SimpleNamespace(id=1, status={"confirm": call}, summary="Delete messages", original_message="x",
                        chat_id=f"tg:{GROUP_TG}", sender="telegram:2", sender_name="Sam Rivera", created_at=time.time())
    m = Manager(store, owner=False)
    kind, slots = askcard.template_slots(r, "", manager=m)
    head = cardtemplates.fill(kind, slots)
    assert head == f"Delete 2 of my messages in {GROUP} on Telegram" and not cardtemplates.problem(head)
    fields = askcard.describe(r, call["tool"], args, manager=m)["fields"]
    assert len(fields) == 2 and "“Bring a headlamp.”" in fields[0] and "“Parking is at the north lot.”" in fields[1]
    assert not any(GROUP_TG in f or "tg:" in f for f in fields)
    assert writekinds.of_call(tgdelete.TOOL, args) == "delete"
    assert askcard.action_verb(r, "", held=True) == "Delete"


def test_his_yes_on_the_card_lets_the_resumed_call_through(store):
    args = {"chat": GROUP, "last": 3}
    status = {"deferred": {"name": tgdelete.TOOL, "input": dict(args)}, "deferred_decision": {"allow": True}}
    r = req()
    fake = SimpleNamespace(store=SimpleNamespace(get_request=lambda _i: SimpleNamespace(id=7, status=status)))
    assert tgdelete.confirmed_in(r, fake, args)
    assert not tgdelete.confirmed_in(r, fake, {**args, "last": 4})
    no = SimpleNamespace(store=SimpleNamespace(get_request=lambda _i: SimpleNamespace(
        id=7, status={**status, "deferred_decision": {"allow": False}})))
    assert not tgdelete.confirmed_in(r, no, args)


def test_the_jev_engine_deletes_only_for_the_owner_or_after_his_yes(store, bot):
    sent(store, GROUP_TG, 95, "One more thing.", ago_s=60)
    box = jevagent.ToolBox(None, {}, manager=Manager(store, owner=False), request=req(chat_id=f"tg:{GROUP_TG}"))
    assert asyncio.run(box.call(tgdelete.TOOL, {"chat": GROUP, "last": 1})) == tgdelete.REFUSAL
    box._confirmed = True
    assert "1 of 1 deleted" in asyncio.run(box.call(tgdelete.TOOL, {"chat": GROUP, "last": 1}))
    assert bot.calls == [(GROUP_TG, 95)]


# ---- registered like the other Telegram tools --------------------------------------------------------

def test_it_is_registered_as_a_host_tool():
    assert tgdelete.TOOL in jevagent.VIRTUAL_TOOLS
    assert jevagent.is_write_tool(tgdelete.TOOL) and jevagent.is_destructive(tgdelete.TOOL, {})
    assert not jevagent.is_outbound_message(tgdelete.TOOL, {"chat": GROUP, "last": 1})
    assert scopes.TOOL_PURPOSE[tgdelete.TOOL] == tgdelete.PURPOSE
    from mcp import types as mt
    server = hosttools.sdk_server(is_commander=True)
    inst = server["instance"] if isinstance(server, dict) else server
    listed = asyncio.run(jevagent._call_server(inst, "tools/list", mt.ListToolsRequest, None))
    assert "telegram_delete_own_messages" in {t.name for t in listed.tools}


# ---- a failure no tool can fix offers no retry ------------------------------------------------------

def test_a_failure_caused_by_a_missing_capability_carries_no_retry_button():
    said = ("I couldn't delete the three messages, so they're still up. None of my tools can delete Telegram "
            "messages. Blocker: no tool can delete its own messages in a Telegram group.")
    assert wording.failure_buttons(5, {"final_status": said}) == []
    assert wording.failure_buttons(5, {"final_status": "Done.", "no_capability": True}) == []
    # Any other failure keeps Try again.
    row = wording.failure_buttons(5, {"final_status": "The calendar answered 503 twice, so nothing was booked."})
    assert row[0][0]["text"] == "Try again"
    assert wording.failure_buttons(5, {"error": "RuntimeError: boom", "final_status": "no tool can do that"}
                                   )[0][0]["text"] == "Try again"


# ---- the Jev engine's guard holds it by the same rule -------------------------------------------------

def _guard(store, r, args):
    from inkbox_claude.gate import jevgraph
    state = {"round": 1, "steps": [], "chosen": tgdelete.TOOL,
             "filled": [{"tool": tgdelete.TOOL, "args": args, "primary": True, "__round__": 1}]}
    agent = SimpleNamespace(protected=[], manager=Manager(store, owner=r.chat_id == "owner"))
    rt = {"agent": agent, "judge": None, "prose": "", "req": r, "box": None}
    return asyncio.run(jevgraph.guard(state, {"configurable": {"rt": rt}}))


def test_the_jev_engine_holds_it_by_the_same_rule(store):
    args = {"chat": GROUP, "last": 2}
    # His own ask in his own thread: the call goes ahead.
    assert _guard(store, req(chat_id="owner"), args)["batch"] == [(tgdelete.TOOL, args)]
    # Someone else's ask, in a group: held for his yes.
    held = _guard(store, req(chat_id=f"tg:{GROUP_TG}"), args)
    assert held["outcome"] == "confirm" and held["confirm"]["tool"] == tgdelete.TOOL
    # A listing goes ahead for anyone.
    listing = {"chat": GROUP, "list": True}
    assert _guard(store, req(chat_id=f"tg:{GROUP_TG}"), listing)["batch"] == [(tgdelete.TOOL, listing)]
