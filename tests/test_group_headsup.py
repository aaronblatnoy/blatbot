"""Robin hears at once when someone else asks Blatbot for something in a group (gate/headsup.py).

A request a person makes to Blatbot in a group is not a feed item, so NOTIFY_FEEDS (the switch meant
for watched feeds) never holds back its heads-up (2026-12-10): when Blatbot takes it on, Robin gets one
plain message in his own chat right then, whatever the notify switches say, and never a second one
repeating it (the ask card goes under it as a reply; the watched-chat feed stays quiet about the
same message). Nothing new is posted in the group. A real manager and a throwaway store; the
channel is a recording stub, so nothing is sent anywhere. Fictional ids only."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import headsup, notify, outcomes, settings
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_notify_quiet import SWITCHES
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_owner_channel import TG, build
from tests.quiet import until_quiet

GROUP = "tg:-100"
BOT = "xy_blatbot"
MARK = "4242"

SPEC = ("Robin, build a Donors tab in Dugout under My desk, next to Mandates and Precedents. The goal is "
        "that anyone on the team can pull a ranked donors list for a mandate in minutes.\n\n1. Buyer database")
MENTION = f"@{BOT} do thee above texts"


@pytest.fixture(autouse=True)
def _feeds_off(monkeypatch):
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setenv("GATE_GROUP_PLAIN_TALK", "0")
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def group_meta(user=MARK, addressed=True, reply=False):
    meta = {"sender": f"telegram:{user}", "to": "-100", "telegram_chat_id": "-100", "telegram_user_id": user,
            "contact": {"name": "Luke Ashworth"}, "conversation_kind": "group",
            "group_title": "Cobalt HQ Team Chat", "addressed": addressed}
    if reply:
        meta["reply_to_message_id"] = "tg:-100:7"
    return meta


def trust_mark(m):
    m.store.set_role("cobalt teammate", ["calendar"], "")
    m.store.set_trust(f"telegram:{MARK}", person="Luke Ashworth", role="cobalt teammate")


def route_calendar(m, summary="build the Donors tab"):
    m.router.next = RouterOutput(reply=None, task="new", task_title="Donors tab",
                                 request=RouterRequest(prompt="build it", scopes=["calendar"], summary=summary))


def to_owner(channel):
    return [(t, text, meta) for t, text, mode, meta in channel.sent if t == TG]


def to_group(channel):
    return [(t, text) for t, text, mode, meta in channel.sent if t == GROUP]


async def say(m, body, meta):
    await m.get(GROUP).handle_inbound(body, "telegram", meta)
    await until_quiet()


# --- the one message --------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_trusted_persons_group_request_texts_robin_at_once_with_the_feeds_switch_off(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    assert notify.allowed("feeds") is False
    await say(m, SPEC, group_meta(addressed=False))
    route_calendar(m)
    await say(m, MENTION, group_meta())
    mine = to_owner(channel)
    assert len(mine) == 1, mine
    _, text, meta = mine[0]
    assert telegram.visible(text) == (
        "Luke asked for something in Cobalt HQ Team Chat\n\nWho: Luke Ashworth\n"
        "Asked: build a Donors tab in Dugout under My desk, next to Mandates and Precedents\nNow: Working on it")
    assert meta.get("telegram_silent") is not True
    assert meta["headsup_for"] == m.store.get_request(1).id
    # Plain words only: no ids, no run or task numbers, none of its own prompt, no refusal.
    assert "#" not in text and "T1" not in text and "can't" not in text.lower() and "prompt" not in text.lower()
    # Nothing is kept as a quiet feed item: this is not a feed item.
    assert [r for r in m.store.console_outbox(200) if r.get("status") == notify.QUIET_STATUS
            and "feeds" in str(r.get("target"))] == []
    await m.close_all()


@pytest.mark.asyncio
async def test_a_reply_to_blatbot_counts_as_a_request_made_to_it(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    route_calendar(m)
    await say(m, "please send the deck to the team", group_meta(addressed=False, reply=True))
    mine = to_owner(channel)
    assert len(mine) == 1 and "Asked: please send the deck to the team\nNow: Working on it" in telegram.visible(mine[0][1])
    await m.close_all()


@pytest.mark.asyncio
async def test_a_message_not_made_to_blatbot_gets_no_heads_up(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    route_calendar(m)
    await say(m, "someone should book the room for Friday", group_meta(addressed=False))
    assert to_owner(channel) == []
    await m.close_all()


@pytest.mark.asyncio
async def test_a_request_that_needs_his_yes_is_its_card_and_nothing_else(tmp_path, monkeypatch):
    """No heads-up goes beside a card that already names the person, the chat and their words."""
    m, channel = build(tmp_path, monkeypatch)
    route_calendar(m)                      # Luke is not trusted for anything here
    await say(m, MENTION, group_meta())
    mine = to_owner(channel)
    assert len(mine) == 1, mine
    assert m.store.get_request(1).state == "pending"
    assert mine[0][2].get("card_for") == "#1" or "ask_request_id" in mine[0][2]
    assert "headsup_for" not in mine[0][2]
    await m.close_all()


@pytest.mark.asyncio
async def test_robin_asking_in_a_group_is_not_told_about_his_own_request(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    route_calendar(m)
    s = m.get(GROUP)
    meta = group_meta(user="700100")
    await s.handle_inbound(MENTION, "telegram", meta)
    await until_quiet()
    assert [x for x in to_owner(channel) if "headsup_for" in x[2]] == []
    await m.close_all()


# --- the card after it is a reply under it ----------------------------------------------------------

@pytest.mark.asyncio
async def test_a_card_that_follows_goes_under_the_heads_up(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    route_calendar(m)
    await say(m, MENTION, group_meta())
    first = to_owner(channel)
    assert len(first) == 1
    heads_up_id = first[0][2].get("headsup_for")
    assert heads_up_id == 1
    await m.send_to_approver("task → Cobalt CRM\n\nDonors tab", kind="approval", ask=1)
    after = to_owner(channel)
    assert len(after) == 2
    mid = headsup.reply_target(m.store, 1)
    assert mid.isdigit()
    assert after[1][2].get("telegram_reply_to") == mid
    # Only the card is a reply; the heads-up itself replies to nothing.
    assert "telegram_reply_to" not in first[0][2]
    await m.close_all()


# --- the watched chat does not say it again ---------------------------------------------------------

def feed_request(m, chat="-100", extra="", title=None):
    title = title or f"Luke Ashworth: {extra}@{BOT} do thee above texts"
    prompt = ("Nobody asked for this. These items arrived by themselves from cobalt_chat.\n"
              f'[{{"key": "{chat}:27419-27423", "title": "{title}"}}]')
    tid = m.store.create_task("Feed", [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin", mode="telegram",
                                 subject="", original_message="feed", summary="feed", scopes=[], prompt=prompt,
                                 state="approved", task_id=tid)
    m.store.set_state(req.id, "approved", status={"feed_source": "cobalt_chat"})
    return m.store.get_request(req.id)


@pytest.mark.asyncio
async def test_the_feed_stays_quiet_about_a_message_already_told(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    route_calendar(m)
    await say(m, MENTION, group_meta())
    before = len(to_owner(channel))
    log = {}
    said = await outcomes.send_message({"text": "Luke Ashworth asked for a Donors tab."}, m,
                                       feed_request(m), log)
    assert "Nothing was sent" in said
    assert len(to_owner(channel)) == before
    assert "already told" in log["quiet"]
    # With the switch ON the feed would otherwise have texted a second time.
    monkeypatch.setenv("NOTIFY_FEEDS", "1")
    settings.invalidate()
    log = {}
    await outcomes.send_message({"text": "Luke Ashworth asked for a Donors tab."}, m, feed_request(m), log)
    assert len(to_owner(channel)) == before
    await m.close_all()


@pytest.mark.asyncio
async def test_other_feed_items_stay_gated_exactly_as_before(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    route_calendar(m)
    await say(m, MENTION, group_meta())
    before = len(to_owner(channel))
    # A different chat, or a message nobody addressed to Blatbot: still a quiet feed item.
    for req in (feed_request(m, chat="-999"),
                feed_request(m, chat="-100", title="Bruno: lunch?")):
        log = {}
        said = await outcomes.send_message({"text": "Bruno asked about lunch."}, m, req, log)
        assert "Recorded for Robin's console" in said and "NOTIFY_FEEDS off" in log["quiet"]
    assert len(to_owner(channel)) == before
    await m.close_all()


# --- "do the above" means the messages just above, from the same person -----------------------------

def row(kind, text):
    return {"kind": kind, "text": text}


def test_do_the_above_reads_the_same_persons_message_just_above():
    history = [row("inbound", "Bruno Fairley: hi blatbot how is your day going today"),
               row("outbound", "Pretty good, thanks for asking."),
               row("inbound", "Luke Ashworth: " + SPEC),
               row("inbound", f"Luke Ashworth: {MENTION}")]
    assert headsup.ask_line(MENTION, history, "Luke Ashworth") == (
        "build a Donors tab in Dugout under My desk, next to Mandates and Precedents")


def test_do_the_above_ignores_what_other_people_said_in_between():
    history = [row("inbound", "Luke Ashworth: " + SPEC),
               row("inbound", "Bruno Fairley: Confirming receipt. will look into this with robin. quick turns."),
               row("inbound", f"Luke Ashworth: {MENTION}")]
    assert headsup.ask_line(MENTION, history, "Luke Ashworth").startswith("build a Donors tab")


def test_a_group_tagged_history_row_is_read_the_same_way():
    tag = "[telegram group: Cobalt HQ Team Chat | from: Luke Ashworth | your reply goes to the whole group]\n"
    history = [row("inbound", tag + SPEC), row("inbound", tag + MENTION)]
    assert headsup.ask_line(tag + MENTION, history, "Luke Ashworth").startswith("build a Donors tab")


def test_a_clear_ask_is_used_as_it_stands_and_kept_short():
    assert headsup.ask_line("@xy_blatbot can you pull the Q3 comps for Acme?", [], "Luke") == (
        "can you pull the Q3 comps for Acme")
    long = headsup.ask_line("@xy_blatbot " + "word " * 80, [], "Luke")
    assert len(long) <= headsup.MAX_ASK + 3 and long.endswith("...")


@pytest.mark.asyncio
async def test_the_run_for_that_message_is_given_the_messages_above(tmp_path, monkeypatch):
    """A request to do what the messages above say: the run's prompt holds the specs written just above it."""
    m, channel = build(tmp_path, monkeypatch)
    trust_mark(m)
    await say(m, SPEC, group_meta(addressed=False))
    s = m.get(GROUP)
    task = m.store.create_task("Donors tab", [])
    history = [h for h in m.store.history(s.record_id, limit=20) if h.get("kind") in ("inbound", "outbound")]
    prompt = s.build_task_prompt(MENTION, history, task)
    above, _, _ = prompt.partition("--- THE TASK THIS BELONGS TO ---")
    assert MENTION in above and "build a donors tab in dugout under my desk" in above.lower()
    assert above.index("RECENT CONVERSATION WITH THEM") < above.index("Donors tab")
    await m.close_all()
