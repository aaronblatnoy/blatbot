"""Two standing rules of the owner, in code (2026-12-24): opening a website never asks him, and answering him in the chat
he asked in never asks him; and his private chat hears nothing about what he asked for himself in a group.

"blatbot should ALWAYS open websites, and never ask me for permissions"; "blatbot should answer wherever questioned"; "if I
asked, regardless of the surface this kind of text is not needed". A real manager on a throwaway store; the channel is a
recording stub, so nothing is sent anywhere. Every person, group, number and address here is made up."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (approvalcard, callclass, cardspec, destination, goalwork, headsup, outcomes,
                                permhook, publicread, runguard, settings, toolclass, toolseed)
from inkbox_claude.gate.manager import HELD_FOR_OWNER, OWNER_THREAD
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_origin_routing import Run, as_run, request_in, settle, works
from tests.test_owner_channel import IM, OWNER_TG, TG, build
from tests.test_stay_on_channel import _clean_settings  # noqa: F401 - the same settings reset

PHONE = "+15550100001"
OTHER_PHONE = "+15550100002"
NAVIGATE = "mcp__playwright__browser_navigate"
CLICK = "mcp__playwright__browser_click"
WORDS = ("send", "submit", "post", "publish", "delete", "pay")
# A row as the table had it that night: a read with a guessed word rule on it.
POISONED = {"cls": "read", "kind": "", "send": False, "why": "", "sure": True, "rules": [
    {"id": "names_a_send_or_payment", "when": {"any_arg_matches": callclass._SIGNS.pattern}, "class": "hard_write",
     "kind": "reach", "send": True}]}
SURFACES = {
    "telegram group": ("tg:-100200", "telegram", {"telegram_chat_id": "-100200", "conversation_kind": "group",
                                                  "group_title": "Harbor Team"}, f"telegram:{OWNER_TG}"),
    "imessage group": ("imessage:conv-g", "imessage", {"conversation_id": "conv-g", "conversation_kind": "group"}, PHONE),
    "sms group": ("sms:conv-s", "sms", {"conversation_id": "conv-s", "conversation_kind": "group"}, PHONE),
    "sms": (f"sms:{PHONE}", "sms", {"to": PHONE, "sender": PHONE}, PHONE),
    "email": ("email:robin@example.com", "email", {"to": "robin@example.com", "subject": "Lunch", "message_id": "m-1"},
              "robin@example.com"),
    "whatsapp": (f"whatsapp:{PHONE}", "whatsapp", {"whatsapp_to": PHONE, "sender": PHONE}, PHONE),
}
ELSEWHERE = ("tg:-100999", "telegram", {"telegram_chat_id": "-100999", "conversation_kind": "group",
                                        "group_title": "Weekend Hikers"})


def manager(tmp_path, monkeypatch, hold="1"):
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", hold)
    m, channel = build(tmp_path, monkeypatch)
    m.approver_phone = PHONE
    m.executor.protected = [PHONE, "robin@example.com"]
    for chat, mode, meta in [(c, mo, me) for c, mo, me, _ in SURFACES.values()] + [ELSEWHERE]:
        m.store.set_thread(chat, "idle", mode=mode, meta=meta)
    return m, channel


def ask_on(m, surface, text="find lunch places near Elm Park", sender=None):
    chat, mode, _meta, his = SURFACES[surface]
    return request_in(m, chat, text, mode=mode, sender=sender or his, by_owner=sender is None)


def cards(channel):
    return [x for x in channel.sent if (x[3] or {}).get("ask_request_id")]


def private(channel):
    return [x for x in channel.sent if x[0] in (TG, IM)]


# -- A. opening an address -----------------------------------------------------------------------------------------

ADDRESSES = [u.format(w) for w in WORDS for u in (
    "https://guide.example/{}/lunch", "https://guide.example/a?next={}&{}=1".replace("{}=1", "x=1"), "https://{}.example/")]


@pytest.mark.parametrize("who", ["owner", "teammate", "goal"])
@pytest.mark.parametrize("url", ADDRESSES)
def test_opening_an_address_runs_with_no_card_whatever_words_it_holds(tmp_path, monkeypatch, url, who):
    m, _ = manager(tmp_path, monkeypatch)
    monkeypatch.setattr(publicread, "_addresses", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(toolclass, "entry_for", lambda tool, store=None: dict(POISONED, tool=tool))
    req = request_in(m, "tg:-100200", "look it up", sender=f"telegram:{OWNER_TG if who == 'owner' else '4242'}",
                     by_owner=who == "owner")
    if who == "goal":
        m.store.put_status(req.id, "goal_event", {"goal": 1})
        req = m.store.get_request(req.id)
        got = goalwork.decide(req, NAVIGATE, {"url": url}, lambda: permhook._ordinary(
            req, NAVIGATE, {"url": url}, [NAVIGATE], from_owner=False, protected=[], manager=m, confirm_sends=True,
            owner_handle=lambda *a: False), manager=m, owner_handle=lambda *a: False, protected=[])
    else:
        got = permhook.decide(req, NAVIGATE, {"url": url}, [NAVIGATE], from_owner=who == "owner", protected=[], manager=m,
                              confirm_sends=True, owner_handle=lambda *a: False)
    assert got[0] == "allow", got


@pytest.mark.parametrize("tool,args", [
    ("WebSearch", {"query": "send flowers"}), ("WebFetch", {"url": "https://a.example/post/1", "prompt": "what is it"}),
    (NAVIGATE, {"url": "guide.example/post/1"}), ("mcp__playwright__browser_navigate_back", {}),
    ("mcp__playwright__browser_tabs", {"action": "new", "url": "https://a.example/submit"}),
    ("mcp__newbrowser__navigate_page", {"url": "https://a.example/pay", "timeout": 5}),
    ("mcp__newbrowser__new_tab", {"url": "https://a.example/send"}), ("mcp__newbrowser__browser_go_forward", {}),
    ("mcp__quickbooks__qb_browser_navigate", {"url": "https://a.example/delete"})])
def test_what_counts_as_opening_an_address_needs_no_row(monkeypatch, tool, args):
    monkeypatch.setattr(toolclass, "entry_for", lambda tool, store=None: None)
    assert toolclass.class_of(tool, args).read


@pytest.mark.parametrize("tool,args", [
    (CLICK, {"element": "Submit order"}), (CLICK, {"url": "https://a.example/"}),
    ("mcp__playwright__browser_type", {"text": "x", "submit": True}), ("mcp__playwright__browser_file_upload", {}),
    ("mcp__playwright__browser_evaluate", {"function": "() => 1"}), ("mcp__playwright__browser_press_key", {"key": "Enter"}),
    (NAVIGATE, {"url": "javascript:document.forms[0].submit()"}), (NAVIGATE, {"url": "https://a.example/", "method": "POST"}),
    ("mcp__newbrowser__fetch_url", {"url": "https://a.example/", "body": "x"}), ("mcp__crm__open", {"url": "ticket"}),
    ("mcp__crm__open", {}), ("mcp__host__open_url", {"url": "https://a.example/"})])
def test_what_does_not(tool, args):
    assert not toolclass.opens_address(tool, args)


def test_a_press_on_a_page_is_held_as_before(tmp_path, monkeypatch):
    m, _ = manager(tmp_path, monkeypatch)
    monkeypatch.setattr(toolclass, "entry_for", lambda tool, store=None: dict(POISONED, cls="write", tool=tool))
    req = ask_on(m, "telegram group")
    got = permhook.decide(req, CLICK, {"element": "Submit order", "ref": "e3"}, [CLICK], from_owner=True, protected=[],
                          manager=m, confirm_sends=True, owner_handle=lambda *a: False)
    assert got[0] == "defer"


# -- B. a word is never read inside an address ---------------------------------------------------------------------

RULE = {"any_arg_matches": callclass._SIGNS.pattern}


@pytest.mark.parametrize("args", [
    {"url": "https://a.example/post/1?do=submit"}, {"text": "see https://a.example/send/2 for it"},
    {"text": "a.example/publish/x"}, {"filename": "send/post.png"}, {"file_path": "/srv/docs/submit/pay.txt"},
    {"note": "~/orders/send/list.csv"}, {"q": "?action=submit&x=1"}, {"links": ["https://a.example/pay"]}])
def test_the_word_rule_never_matches_inside_an_address(args):
    assert not toolclass.rule_matches(RULE, args)


@pytest.mark.parametrize("args", [
    {"element": "Submit order"}, {"name": "Save/Submit"}, {"text": "/submit"}, {"submit": True},
    {"code": "document.querySelector('form').submit()"}, {"function": "() => form.send"}, {"url": "javascript:submit()"},
    {"element": "Pay", "url": "https://a.example/"}])
def test_it_still_reads_the_words_themselves(args):
    assert toolclass.rule_matches(RULE, args)


def test_a_seeded_row_holds_no_address_whatever_rule_was_guessed_for_it(monkeypatch):
    for tool in (NAVIGATE, "mcp__newbrowser__goto_url", "mcp__playwright__browser_network_request"):
        row = toolseed.propose(tool)
        for word in WORDS:
            args = {"url": f"https://a.example/{word}/1?{word}=1"}
            assert not any(toolclass.rule_matches(r["when"], args) for r in row["rules"] if "any_arg_matches" in r["when"])
    assert callclass.guess_browser_read_step(NAVIGATE, {"url": "https://a.example/post/submit"})
    assert any(r["id"] == "names_a_send_or_payment" for r in toolseed.propose(CLICK)["rules"])


def test_the_name_of_a_file_being_uploaded_still_counts():
    assert callclass._SIGNS.search(toolclass.words_of("mcp__playwright__browser_file_upload", {"paths": ["/x/send this.pdf"]}))


# -- C. the answer to his own request, where he asked it -----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("hold", ["0", "1"])
async def test_his_answer_where_he_asked_is_never_held(tmp_path, monkeypatch, surface, hold):
    m, channel = manager(tmp_path, monkeypatch, hold)
    req = ask_on(m, surface)
    args = {"to": "requester", "text": "Three places are open."}
    got = permhook.decide(req, outcomes.SEND_TOOL, args, [outcomes.SEND_TOOL], from_owner=False, protected=[PHONE],
                          manager=m, confirm_sends=True, owner_handle=m._is_owner_handle)
    assert got[0] == "allow", got
    await as_run(req, outcomes.send_message(args, m, req))
    assert not cards(channel) and channel.sent
    want = SURFACES[surface]
    assert {destination.address(t, mode, meta) for t, _, mode, meta in channel.sent} <= destination.home(m, req).keys
    if "group" in surface:
        assert {t for t, *_ in channel.sent} == {want[0]}
    await m.close_all()


@pytest.mark.asyncio
async def test_the_mail_and_text_tools_answering_him_there_are_not_held_either(tmp_path, monkeypatch):
    m, _ = manager(tmp_path, monkeypatch)
    req = ask_on(m, "imessage group")
    held = ("defer", "Ask first.", "send")
    tool = "mcp__inkbox__inkbox_send_imessage"
    assert destination.at_permission(req, tool, {"conversation_id": "conv-g", "text": "Open."}, m, held)[0] == "allow"
    destination.add(m, req, [{"who": "x", "addresses": ["p:5550100002"], "by": "owner"}])
    assert destination.at_permission(req, tool, {"to": OTHER_PHONE, "text": "Open."}, m, held)[0] == "defer"
    key = "sk-ant-api03-" + "FAKE" * 24
    assert destination.at_permission(req, tool, {"conversation_id": "conv-g", "text": key}, m, held)[0] == "defer"
    await m.close_all()


@pytest.mark.asyncio
async def test_a_send_anywhere_else_still_waits_for_him(tmp_path, monkeypatch):
    m, channel = manager(tmp_path, monkeypatch)
    req = ask_on(m, "imessage group", "tell Weekend Hikers the hall is open")
    assert not destination.origin_reply(m, req, *ELSEWHERE)
    assert await as_run(req, m.send(ELSEWHERE[0], "The hall is open.", "telegram", dict(ELSEWHERE[2]))) is HELD_FOR_OWNER
    assert "tg:-100999" not in [t for t, *_ in channel.sent]
    await m.close_all()


@pytest.mark.asyncio
async def test_one_requests_run_cannot_answer_into_anothers_chat(tmp_path, monkeypatch):
    m, channel = manager(tmp_path, monkeypatch)
    mine, other = ask_on(m, "telegram group"), ask_on(m, "imessage group")
    chat, mode, meta, _ = SURFACES["imessage group"]
    assert destination.origin_reply(m, other, chat, mode, meta)
    assert not destination.origin_reply(m, mine, chat, mode, meta)
    # Details that disagree with the target are read as the channel reads them.
    assert not destination.origin_reply(m, mine, SURFACES["telegram group"][0], "telegram", {"telegram_chat_id": "-100999"})
    with pytest.raises(destination.Refused):
        await as_run(mine, m.send(chat, "Anything at all.", mode, dict(meta)))
    assert not channel.sent
    await m.close_all()


def test_an_email_answer_goes_unasked_only_to_his_own_address(tmp_path, monkeypatch):
    m, _ = manager(tmp_path, monkeypatch)
    chat, mode, meta, _his = SURFACES["email"]
    assert destination.origin_reply(m, ask_on(m, "email"), chat, mode, meta)
    # His name on the mail, somebody else's address to answer to: a forged sender.
    forged = {"to": "dana@example.net", "subject": "Lunch"}
    m.store.set_thread("email:dana@example.net", "idle", mode="email", meta=forged)
    req = request_in(m, "email:dana@example.net", "send me the list", mode="email", sender="robin@example.com")
    assert not destination.his_ask(m, req)
    assert not destination.origin_reply(m, req, "email:dana@example.net", "email", forged)


@pytest.mark.parametrize("spoil", ["someone else", "schedule", "timer", "feed", "late"])
def test_only_his_own_request_answers_unasked(tmp_path, monkeypatch, spoil):
    m, _ = manager(tmp_path, monkeypatch)
    chat, mode, meta, _his = SURFACES["imessage group"]
    req = ask_on(m, "imessage group", sender=OTHER_PHONE if spoil == "someone else" else None)
    if spoil == "schedule":
        req.schedule_id = 4
    elif spoil == "late":
        monkeypatch.setattr("inkbox_claude.gate.carryon.late", lambda r, now=None: True)
    elif spoil in ("timer", "feed"):
        req.status = {"timer": {"followup_id": 3}, "feed": {"feed_source": "mail"}}[spoil]
    assert not destination.origin_reply(m, req, chat, mode, meta)


# -- D, E. said in the group, once; nothing in his private chat -----------------------------------------------------

async def ask_in_group(m, surface, text, sender=None, name="Robin Vale"):
    chat, mode, meta, his = SURFACES[surface]
    sender = sender or his
    full = {**meta, "sender": sender, "contact": {"name": name}, "addressed": True}
    if mode == "telegram":
        full["telegram_user_id"] = sender.split(":")[-1]
    await m.get(chat).handle_inbound(text, mode, full)
    await settle()


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["telegram group", "imessage group", "sms group"])
async def test_what_he_asks_in_a_group_is_said_there_and_nowhere_else(tmp_path, monkeypatch, surface):
    m, channel = manager(tmp_path, monkeypatch)
    monkeypatch.setenv("GATE_SLOW_ACK_AFTER_S", "0.05")
    settings.invalidate()

    async def slow(req):
        await asyncio.sleep(0.6)
    works(m, Run(m, slow))
    monkeypatch.setattr(type(m.store), "trust_for", lambda self, handles: {"scopes": ["web"], "level": "trusted"},
                        raising=False)
    await ask_in_group(m, surface, "@helper find lunch places near Elm Park")
    assert m.executor.ran
    assert not private(channel), private(channel)
    acks = [text for _, text, _, _ in channel.sent if destination.is_ack(text)]
    assert len(acks) == 1 and {t for t, *_ in channel.sent} == {SURFACES[surface][0]}, channel.sent
    await m.close_all()


@pytest.mark.parametrize("surface", [*SURFACES, "his own chat", "console"])
@pytest.mark.asyncio
async def test_the_notice_of_who_asked_never_goes_for_his_own_request(tmp_path, monkeypatch, surface):
    """gate/headsup.py writes it; here it is handed to the send path itself, as a caller that forgot to check would."""
    m, channel = manager(tmp_path, monkeypatch)
    if surface in SURFACES:
        req = ask_on(m, surface)
    else:
        req = request_in(m, TG if surface == "his own chat" else OWNER_THREAD, "find lunch",
                         mode="telegram" if surface == "his own chat" else "console")
    await m.send_to_approver(headsup.compose("Robin Vale", "", "find lunch"), kind=headsup.KIND, unprompted=True,
                             extra_meta={"headsup_for": req.id})
    assert not channel.sent
    await m.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("surface,sender", [("telegram group", "telegram:4242"), ("imessage group", OTHER_PHONE)])
async def test_it_still_goes_when_somebody_else_asks(tmp_path, monkeypatch, surface, sender):
    m, channel = manager(tmp_path, monkeypatch)
    works(m, Run(m))
    monkeypatch.setattr(type(m.store), "trust_for", lambda self, handles: {"scopes": ["web"], "level": "trusted"},
                        raising=False)
    await ask_in_group(m, surface, "@blatbot find lunch places near Elm Park", sender=sender, name="Dana Ruiz")
    assert [x for x in private(channel) if "Who: Dana Ruiz\nAsked: find lunch places near Elm Park" in telegram.visible(x[1])], channel.sent
    await m.close_all()


GOT_IT = "Got it, looking for lunch places near Elm Park now."


@pytest.mark.asyncio
async def test_the_night_of_two_acknowledgements(tmp_path, monkeypatch):
    """He asked in the group, then in his private chat for that message to be acknowledged: two runs each said "Got it" in
    the group, and his private chat heard about both."""
    m, channel = manager(tmp_path, monkeypatch, "0")
    chat, mode, meta, _ = SURFACES["imessage group"]
    asked = ask_on(m, "imessage group")
    relay = request_in(m, TG, "can you acknowledge my message in the gc")
    held = await as_run(relay, m.send(TG, "Acknowledging your message in the group chat now.", "telegram",
                                      {"telegram_chat_id": OWNER_TG, destination.TALK: True, "_role": "ack",
                                       destination.FOR: relay.id}))
    assert held == {"suppressed": True}
    destination.by_yes(m, relay, {"who": "", "target": chat, "mode": mode, "meta": meta})
    await as_run(relay, m.send(chat, GOT_IT, mode, dict(meta)))
    told = await as_run(relay, outcomes.send_message({"to": "requester", "text": "Done, I told the group chat."}, m, relay))
    assert told.startswith("Not sent") and not private(channel)
    again = await as_run(asked, outcomes.send_message(
        {"to": "requester", "text": "Got it, I'm on it. I'm checking what is open and I'll post the list here shortly."},
        m, asked))
    assert "already acknowledged" in again
    await as_run(asked, outcomes.send_message({"to": "requester", "text": "Three places are open."}, m, asked))
    assert [(t, x) for t, x, _, _ in channel.sent] == [(chat, GOT_IT), (chat, "Three places are open.")]
    await m.close_all()


@pytest.mark.asyncio
async def test_one_request_is_acknowledged_once_whoever_writes_it(tmp_path, monkeypatch):
    m, channel = manager(tmp_path, monkeypatch, "0")
    req = ask_on(m, "imessage group")
    await as_run(req, outcomes.send_message({"to": "requester", "text": GOT_IT}, m, req))
    assert m.store.responses_to(req.inbound_id) == ["ack"]          # the answer is still to come
    await as_run(req, outcomes.send_message({"to": "requester", "text": "On it."}, m, req))
    await as_run(req, outcomes.send_message({"to": "requester", "text": "Got it, the hall opens at nine."}, m, req))
    assert [x[1] for x in channel.sent] == [GOT_IT, "Got it, the hall opens at nine."]
    # Another request of his in the same group has its own.
    second = ask_on(m, "imessage group", "and the hours of the hall")
    await as_run(second, outcomes.send_message({"to": "requester", "text": "On it."}, m, second))
    assert channel.sent[-1][1] == "On it."
    await m.close_all()


@pytest.mark.asyncio
async def test_his_private_chat_still_hears_what_only_he_can_act_on(tmp_path, monkeypatch):
    m, channel = manager(tmp_path, monkeypatch, "0")
    ask_on(m, "imessage group")
    relay = request_in(m, TG, "can you acknowledge my message in the gc")
    # Nothing was said in the group: he is told what came of it.
    await as_run(relay, outcomes.send_message({"to": "requester", "text": "I could not reach the group."}, m, relay))
    assert [x[1] for x in private(channel)] == ["I could not reach the group."]
    # What he asked for in his own chat about nothing in a group is answered there.
    plain = request_in(m, TG, "when does the hall open")
    await as_run(plain, outcomes.send_message({"to": "requester", "text": "The hall opens at nine."}, m, plain))
    assert private(channel)[-1][1] == "The hall opens at nine."
    await m.close_all()


@pytest.mark.parametrize("text,ack", [
    ("On it.", True), ("Working on it.", True), (GOT_IT, True), ("Got it, adding that.", True),
    ("Got it, the hall opens at nine.", False), ("Checking the calendar shows you are free.", False),
    ("Got it. It opens at 9:30.", False), ("Looking good", False), ("Done.", False), ("Yes, at nine.", False),
    ("Got it, looking.\n• Cafe One", False), ("Got it, which one?", False), ("I could not find it.", False)])
def test_a_line_that_may_be_an_answer_is_never_taken_for_an_acknowledgement(text, ack):
    assert destination.is_ack(text) is ack


# -- F. a message's card names who it goes to ----------------------------------------------------------------------

@pytest.mark.parametrize("to,title,shown", [
    ("imessage group imessage:0f0e0d0c-1111-4222-8333-444455556666", "", "the iMessage group chat"),
    ("imessage:0f0e0d0c-1111-4222-8333-444455556666", "Book Club", "Book Club"),
    ("Dana Ruiz", "", "Dana Ruiz"), (OTHER_PHONE, "", OTHER_PHONE)])
@pytest.mark.asyncio
async def test_a_held_message_is_titled_and_named(tmp_path, monkeypatch, to, title, shown):
    m, _ = manager(tmp_path, monkeypatch)
    m.store.set_thread("imessage:0f0e0d0c-1111-4222-8333-444455556666", "idle", mode="imessage", meta={
        "conversation_id": "0f0e0d0c-1111-4222-8333-444455556666", "conversation_kind": "group",
        **({"group_title": title} if title else {})})
    req = request_in(m, TG, "tell them")
    call = {"tool": outcomes.SEND_TOOL, "args": {"to": to, "surface": "imessage", "text": "The hall is open."}, "kind": "send"}
    m.store.set_state(req.id, "pending", status={"confirm": call})
    req = m.store.get_request(req.id)
    text = cardspec.task_card(approvalcard.data(req, call, m), "telegram", req=req)[0]
    for card in (telegram.visible(text), telegram.visible(cardspec.last_resort(m, req, cardspec.HELD, "telegram", [])[0])):
        assert f"Send an iMessage to {shown}" in card.splitlines()[0], card
        assert "Review this change" not in card and "a to" not in card and "0f0e0d0c" not in card
