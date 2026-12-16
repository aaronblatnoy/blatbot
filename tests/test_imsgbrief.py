"""Robin's texts as one card (gate/imsgbrief.py), the Mac's brief and thread reads behind it, and the guarantees on
a send from his Messages: never without his yes, never twice, never patient data, never in the foreground.
Synthetic chat.db and Contacts fixtures only (tests/test_macmessages.py); osascript is replaced in every send test."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude.gate import cardcontract

from inkbox_claude.gate import hosttools, imsgbrief, macmessages, permhook, replystyle
from tests.test_macmessages import mac, run  # noqa: F401  (fixture)


# ---------------------------------------------------------------------------
# the Mac's brief and thread
# ---------------------------------------------------------------------------

def test_brief_lists_what_waits_on_him_and_never_patient_data(mac, monkeypatch):
    # The fixture's messages are dated 2026-12-01..03 and the brief looks back at most 14 days, so the clock is
    # pinned just after them; read on the real clock the test began failing on 2026-12-15 as they aged out.
    from datetime import timezone
    pinned = datetime(2026, 12, 4, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(macmessages.time, "time", lambda: pinned)
    out = run("brief", hours=24 * 3650, limit=25)
    assert out["ok"]
    items = {it["title"]: it for it in out["items"]}
    dana = items["Dana Whitfield"]
    # Robin wrote at 18:05; after it: two messages, the second withheld (patient data), the reaction left out.
    assert not dana["answered"] and [w["text"] for w in dana["waiting"]] == ["See you at the usual place", "[withheld]"]
    assert dana["waiting"][0]["first"] == "Dana"
    assert items["Weekend Crew"]["group"] and items["Weekend Crew"]["waiting"][0]["text"] == "Who is bringing snacks for dinner?"
    # The chat with a patient-data contact name and the one on deny.txt are never there.
    assert "Sam Patient Intake" not in items and not any("+1646" in it["chat"] for it in out["items"])
    assert "chat=" in out["text"] and "waiting on Robin" in out["text"] and "short=Dana" in out["text"]


def test_sign_in_codes_never_leave_the_mac():
    for text in ("375091 is your Link verification code.", "Your Chase security code is 1234",
                 "Use code: 884213 to log in", "Your one-time passcode: 99812"):
        assert macmessages._shown_text(text) == macmessages.CODE_WITHHELD, text
    for text in ("the dress code is casual", "call me at 5", "room 2401 is yours"):
        assert macmessages._shown_text(text) == text, text


def test_brief_window_and_thread(mac):
    assert run("brief", hours=1)["items"] == []
    out = macmessages.handle({"op": "thread", "args": {"chat": "Dana Whitfield", "limit": 3}})
    assert out["ok"] and out["title"] == "Dana Whitfield"
    assert [m["first"] for m in out["messages"]] == ["You", "Dana", "Dana"]
    assert out["messages"][-1]["text"] == "[withheld]"
    assert not macmessages.handle({"op": "thread", "args": {"chat": "Sam Patient Intake"}})["ok"]


# ---------------------------------------------------------------------------
# a send: key, once, never patient data, dry run
# ---------------------------------------------------------------------------

@pytest.fixture
def osa(monkeypatch):
    calls = []
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: calls.append(argv) or SimpleNamespace(returncode=0, stdout="sent", stderr=""))
    return calls


def send(args, confirmed=True):
    return macmessages.handle({"op": "send", "args": args, "confirmed": confirmed})


def test_a_retried_send_never_goes_out_twice(mac, osa):
    args = {"chat": "Dana Whitfield", "text": "On my way", "key": "req-1:tu-1"}
    assert send(args)["text"] == "Sent to Dana Whitfield."
    again = send(args)
    assert again["ok"] and again.get("duplicate") and len(osa) == 1
    # a different approval (key) of the same words is a new send
    assert send({**args, "key": "req-2:tu-9"})["ok"] and len(osa) == 2


def test_a_send_that_may_have_gone_out_is_not_retried(mac, monkeypatch):
    def timeout(argv, **k):
        raise macmessages.subprocess.TimeoutExpired(argv, 60)
    monkeypatch.setattr(macmessages.subprocess, "run", timeout)
    args = {"chat": "Dana Whitfield", "text": "Running late", "key": "req-3:tu-1"}
    assert "may not have been sent" in send(args)["reason"]
    ran = []
    monkeypatch.setattr(macmessages.subprocess, "run", lambda argv, **k: ran.append(argv))
    out = send(args)
    assert not out["ok"] and "may already have gone out" in out["reason"] and ran == []


def test_a_refused_send_can_be_tried_again(mac, monkeypatch):
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: SimpleNamespace(returncode=1, stdout="", stderr="no buddy"))
    args = {"chat": "Dana Whitfield", "text": "hello", "key": "req-4:tu-1"}
    assert "refused" in send(args)["reason"]
    monkeypatch.setattr(macmessages.subprocess, "run",
                        lambda argv, **k: SimpleNamespace(returncode=0, stdout="sent", stderr=""))
    assert send(args)["ok"]


def test_patient_data_words_are_never_sent(mac, osa):
    for text in ("the patient chart is ready", "your insurance claim went through"):
        out = send({"chat": "Dana Whitfield", "text": text, "key": "k-phi"})
        assert not out["ok"] and "patient data" in out["reason"]
    assert osa == []
    assert macmessages.send({"chat": "Dana Whitfield", "text": "billing for the clinic"}, True).startswith("ERROR")


def test_dry_run_resolves_but_sends_nothing(mac, osa, tmp_path, monkeypatch):
    out = send({"chat": "Dana Whitfield", "text": "hi", "dry_run": True})
    assert out["ok"] and out["dry_run"] and out["text"] == "Dry run: would send to Dana Whitfield." and osa == []
    assert not send({"chat": "Sam Patient Intake", "text": "hi", "dry_run": True})["ok"]


def test_messages_is_opened_hidden_never_activated():
    script = macmessages.SEND_SCRIPT
    assert 'open -g -j -a Messages' in script and "activate" not in script and "quit" not in script


def test_gateway_send_carries_the_approval_key_and_dry_run(monkeypatch, tmp_path):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    seen = []
    monkeypatch.setattr(macmessages, "request", lambda op, args, **k: seen.append((op, args, k))
                        or {"ok": True, "text": "Dry run: would send to Dana.", "chat": "Dana", "dry_run": True})
    monkeypatch.setenv("MAC_MESSAGES_DRY_RUN", "1")
    out = macmessages.send({"chat": "Dana", "text": "hi"}, True, "71:tu-1")
    op, args, kw = seen[0]
    assert op == "send" and kw["confirmed"] is True and args["dry_run"] is True
    assert args["key"] == macmessages.send_key("Dana", "hi", "71:tu-1") != macmessages.send_key("Dana", "hi", "72:tu-1")
    assert out.startswith("Dry run")
    logged = (tmp_path / "state" / "imessage-dryrun.jsonl").read_text().strip().splitlines()
    assert json.loads(logged[-1])["text"] == "hi"


def test_no_send_without_his_yes(monkeypatch):
    """The tool body sends only for the exact deferred call he approved; anything else is refused unsent."""
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")
    fake = Mock(return_value="Sent.")
    monkeypatch.setattr(macmessages, "send", fake)
    out = asyncio.run(hosttools.imessage_send({"chat": "Dana", "text": "hi"}, confirmed=False))
    assert out.startswith("ERROR: Not sent") and not fake.called
    assert asyncio.run(hosttools.imessage_send({"chat": "Dana", "text": "hi"}, confirmed=True, key="9:tu"))
    assert fake.call_args.args == ({"chat": "Dana", "text": "hi"}, True, "9:tu")


# ---------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------

ITEMS = [
    {"chat": "5e1c942b", "who": "Maple and Cedar Podcast", "from": "Toby", "asks": ["Who records tomorrow?"],
     "reply": True},
    {"chat": "1918a43f", "who": "Bruno/Bram/Luke", "from": "Bram",
     "asks": ["Fri noon PST invite with Ollie", "Contract follow-up to Remy Calloway", "Granola into Teams"], "reply": True},
    {"chat": "+14075550108", "who": "Vera Moran", "from": "Vera", "asks": ["Just said yup, probably confirming something"],
     "reply": True},
    {"chat": "+15305550132", "who": "Tobias Quinn", "from": "Tobias",
     "asks": ["Said well just u see bro plus a withheld message"], "reply": True},
]


def test_acknowledgements_and_guesses_are_not_items():
    """Acknowledgements and guesses are not action items that need his reply (2026-12-10)."""
    items = imsgbrief.clean_items(ITEMS)
    assert [i["who"] for i in items] == ["Maple and Cedar Podcast", "Bruno/Bram/Luke"]
    for words in ("Just said yup, probably confirming something", "Said well just u see bro plus a withheld message",
                  "yup", "ok", "lol", "Thanks!"):
        assert not imsgbrief.is_ask(words), words
    assert imsgbrief.is_ask("Who records tomorrow?") and imsgbrief.is_ask("Granola into Teams")
    text = imsgbrief.render(items)
    assert "Vera" not in text and "Tobias" not in text and "withheld" not in text and "probably" not in text
    assert not any("Vera" in b.label or "Tobias" in b.label for b in imsgbrief.buttons(items))


def test_card_reads_like_duet_one_ask_per_line_and_the_lead_matches():
    items = imsgbrief.clean_items(ITEMS)
    text = imsgbrief.render(items)
    assert text == ("iMessage: Toby and Bram are waiting on you.\n\n"
                    "<b>Needs your reply</b>\n\n"
                    "1. <b>Maple and Cedar Podcast.</b> Who records tomorrow?\n\n"
                    "2. <b>Bruno/Bram/Luke</b>\n"
                    "      Fri noon PST invite with Ollie\n"
                    "      Contract follow-up to Remy Calloway\n"
                    "      Granola into Teams")
    plain, ents = replystyle.entities(text)
    assert "<b>" not in plain and {e["type"] for e in ents} == {"bold"}


def test_nothing_is_ever_cut_short():
    """An ask is never cut off halfway: its whole words are shown."""
    long = {"chat": "c", "who": "Bram", "from": "Bram", "reply": True,
            "asks": ["Set up a Fri noon PST invite with Ollie, send Remy Calloway a follow-up on the NDA, and more"]}
    with pytest.raises(imsgbrief.Rewrite) as e:
        imsgbrief.clean_items([long])
    assert "shorter" in str(e.value)
    with pytest.raises(imsgbrief.Rewrite):
        imsgbrief.clean_items([{**long, "asks": ["Contract follow-up to Remy…"]}])
    many = [{"chat": f"c{n}", "who": f"Person {n}", "from": f"P{n}", "asks": [f"Question number {n}?"], "reply": True}
            for n in range(7)]
    items = imsgbrief.clean_items(many)
    for text in (imsgbrief.render(items, limit=imsgbrief.AT_REST), imsgbrief.render(items)):
        plain, _ = replystyle.entities(text)
        for line in plain.splitlines():
            assert not line.rstrip().endswith(("…", "...")), line
    rest = replystyle.entities(imsgbrief.render(items, limit=imsgbrief.AT_REST))[0]
    assert "Person 3" in rest and "Person 4" not in rest                       # whole items behind More
    assert "Person 6" in replystyle.entities(imsgbrief.render(items))[0]
    card = imsgbrief.card_of({"items": items, "text": imsgbrief.render(items, limit=imsgbrief.AT_REST),
                              "full": imsgbrief.render(items)})
    assert _flat(cardcontract.render(card).keyboard)[-1] == {"text": "More", "callback_data": "im:m"}


def test_lead_when_nothing_needs_him():
    assert imsgbrief.render([]) == "iMessage: nothing needs you right now."
    fyi = imsgbrief.clean_items([{"chat": "c", "who": "Dana", "from": "Dana", "asks": ["Dinner moved to 8"],
                                  "reply": False}])
    assert imsgbrief.lead(fyi) == "iMessage: nothing needs your reply; one thing to know."


def test_buttons_full_names_and_numbered_opens():
    items = imsgbrief.clean_items(ITEMS)
    rows = imsgbrief.buttons(items)
    assert [(b.label, b.data) for b in rows] == [("Reply to Maple and Cedar Podcast", "im:d:0"),
                                                 ("Reply to Bruno/Bram/Luke", "im:d:1"),
                                                 ("Open 1", "im:o:0"), ("Open 2", "im:o:1")]
    pressed = imsgbrief.buttons(items, state={"d:0": "Drafting…"})
    assert (pressed[0].label, pressed[0].data) == ("Drafting…", "im:x")          # a second tap does nothing
    retry = imsgbrief.buttons(items, state={"d:0": "Draft failed" + imsgbrief.RETRY_MARK})
    assert retry[0].data == "im:d:0"
    assert all(len(b.data) <= 64 for b in rows)
    # At rest the card shows at most three buttons (gate/cardcontract.py): the replies first, the opens behind More.
    card = imsgbrief.card_of({"items": items, "text": imsgbrief.render(items), "full": ""})
    assert [b["text"] for b in _flat(cardcontract.render(card).keyboard)] == [
        "Reply to Maple and Cedar Podcast", "Reply to Bruno/Bram/Luke", "More"]


def test_thread_view_names_days_not_times_and_never_clips():
    now = datetime.fromisoformat("2026-12-10T20:00-05:00")
    long = "word " * 80
    msgs = [{"first": "Bram", "text": "set up another invite for ollie", "at": "2026-12-09T15:46-05:00"},
            {"first": "You", "text": "on it", "at": "2026-12-10T09:00-05:00"},
            {"first": "Bram", "text": "", "files": ["deck.pdf"], "at": "2026-12-10T09:05-05:00"},
            {"first": "Bram", "text": long, "at": "2026-12-10T09:06-05:00"}]
    text = imsgbrief.render_thread("Bruno, Bram, Luke", msgs, now=now)
    assert text.startswith("<b>Bruno, Bram, Luke</b>\n\n<i>Yesterday</i>\n\n<b>Bram</b>  set up another invite for ollie"
                           "\n\n<i>Today</i>\n\n<b>You</b>  on it\n\n<b>Bram</b>  sent deck.pdf")
    assert long.strip() in text and "…" not in text


# ---------------------------------------------------------------------------
# no ids, ever
# ---------------------------------------------------------------------------

def test_no_internal_id_reaches_robin():
    from inkbox_claude.gate import ownertext
    said = ("Draft a reply from my Messages to Maple and Cedar Podcast (chat Maple and Cedar Podcast, chat id "
            "5e1c942bcec54d9bbb16bd10ffcfd9b3). They want: who records.")
    out = ownertext.strip_ids(said)
    assert "5e1c942b" not in out and "chat id" not in out and out.startswith("Draft a reply")
    for raw, gone in (("conversation_id=90321a75-f1ef-4740-b180-48d0e4aa9e2b done", "90321a75"),
                      ("the group -1001234567890 said hi", "-100"),
                      ("hash 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 here", "9f86d0"),
                      ("message id 6184 was sent", "6184")):
        assert gone not in ownertext.strip_ids(raw), raw
    link = "see https://github.com/x/y/commit/da5434aa71db193a5deaf5dfdcbd98ba5c5f1f89 ok"
    assert ownertext.strip_ids(link) == link                                    # links stay whole
    assert ownertext.strip_ids("call +1 212 555 0142 at 5") == "call +1 212 555 0142 at 5"


def test_a_reply_button_hands_on_only_its_own_words():
    item = imsgbrief.clean_items(ITEMS)[0]
    said = imsgbrief.draft_request(item)
    assert said == "Reply to Maple and Cedar Podcast on iMessage"
    assert imsgbrief.subject_of(said) == "Maple and Cedar Podcast" and imsgbrief.subject_of("hello") == ""


def test_his_own_question_card_has_no_you_header_ids_or_quoted_prompt():
    from inkbox_claude import telegram
    from inkbox_claude.gate.manager import GateSessionManager
    m = object.__new__(GateSessionManager)
    m._asked_by_owner = lambda req: True
    req = SimpleNamespace(id=1036, original_message="Reply to Maple and Cedar Podcast on iMessage")
    text = m.ask_question_text(req, "Toby asked who is recording tomorrow. Who is?")
    shown = telegram.visible(text)
    assert shown == "Maple and Cedar Podcast. Toby asked who is recording tomorrow. Who is?"
    assert "You" not in shown and "5e1c" not in shown


# ---------------------------------------------------------------------------
# the tool and the taps: Robin only
# ---------------------------------------------------------------------------

@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")


def test_show_is_robin_only_and_goes_out_as_a_card(switched_on, monkeypatch):
    from inkbox_claude.gate import outcomes
    sent = AsyncMock(return_value="Sent to Robin on Telegram.")
    monkeypatch.setattr(outcomes, "send_message", sent)
    assert asyncio.run(imsgbrief.show({"items": ITEMS}, None, None, False)) == imsgbrief.REFUSAL
    sent.assert_not_called()
    out = asyncio.run(imsgbrief.show({"items": ITEMS}, "m", "r", True))
    assert out.startswith("Sent") and "end the run" in out
    args, kw = sent.await_args.args, sent.await_args.kwargs
    assert args[0]["to"] == "requester" and args[0]["text"].startswith("iMessage: Toby and Bram")
    assert kw["card_meta"]["telegram_buttons"][0][0]["callback_data"] == "im:d:0"
    bad = {"items": [{"chat": "c", "who": "Bram", "from": "Bram", "asks": ["x " * 40]}]}
    assert "shorter" in asyncio.run(imsgbrief.show(bad, "m", "r", True)) and sent.await_count == 1


def test_permission_hook_refuses_the_card_to_anyone_else():
    import inspect
    from inkbox_claude.gate import executor
    assert '"mcp__host__texts_brief"' in inspect.getsource(permhook)
    assert '"mcp__host__texts_brief"' in inspect.getsource(executor)


def test_card_goes_only_to_robin(monkeypatch):
    from inkbox_claude.gate import outcomes
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    monkeypatch.setattr(outcomes, "resolve", lambda *a, **k: {"owner": False, "mode": "telegram", "meta": {},
                                                              "target": "x", "record": "x", "who": "Bob",
                                                              "requester": True})
    req = SimpleNamespace(id=1, status={}, schedule_id=None, inbound_id=None)
    out = asyncio.run(outcomes.send_message({"text": "hi"}, Mock(), req, card_meta={"telegram_buttons": []}))
    assert out == "A card goes only to Robin."


class Store:
    def __init__(self, meta, requests=()):
        self.meta = meta
        self.requests = list(requests)

    def outbox_by_provider_id(self, pid):
        return {"meta_json": json.dumps(self.meta)}

    def recent_requests(self, state="", limit=100):
        return self.requests

    def get_request(self, rid):
        return next((r for r in self.requests if r.id == rid), None)


def _tap(data, who="42", chat="42", chat_type="private"):
    return {"id": "cb1", "from_id": who, "is_bot": False, "chat_id": chat, "chat_type": chat_type,
            "message_id": "900", "data": data}


@pytest.fixture
def tg(monkeypatch):
    from inkbox_claude import telegram
    calls = {"edit": [], "ack": [], "sent": [], "order": []}

    async def ack(i, t=""):
        calls["ack"].append(t)
        calls["order"].append("ack")

    async def edit(*a, **k):
        calls["edit"].append((a, k))
        calls["order"].append("edit")

    async def send(*a, **k):
        calls["sent"].append((a, k))
        calls["order"].append("send")
    monkeypatch.setattr(telegram, "answer_tap", ack)
    monkeypatch.setattr(telegram, "edit_message", edit)
    monkeypatch.setattr(telegram, "send_message", send)
    imsgbrief._PRESSED.clear()
    imsgbrief._OPENED.clear()
    return calls


def _manager(requests=()):
    items = imsgbrief.clean_items(ITEMS)
    return SimpleNamespace(approver_telegram_id="42", store=Store({"imsg_brief": {
        "items": items, "text": imsgbrief.render(items, limit=imsgbrief.AT_REST), "full": imsgbrief.render(items)}},
        requests))


def test_taps_are_honoured_only_from_robin_in_his_chat(switched_on, tg):
    m = _manager()
    for t in (_tap("im:d:0", who="7"), _tap("im:d:0", chat="-100", chat_type="group")):
        assert asyncio.run(imsgbrief.tap(m, t))["result"] == "refused"
    assert tg["edit"] == []


def test_reply_tap_answers_at_once_and_shows_it_is_drafting(switched_on, tg):
    out = asyncio.run(imsgbrief.tap(_manager(), _tap("im:d:0")))
    assert out["result"] == "draft" and out["say"] == "Reply to Maple and Cedar Podcast on iMessage"
    assert tg["order"][:2] == ["ack", "edit"] and tg["ack"][0] == "Drafting reply to Maple and Cedar Podcast"
    (args, kw) = tg["edit"][-1]
    assert _flat(kw["buttons"])[0] == {"text": "Drafting…", "callback_data": "im:x"}
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:x")))["result"] == "busy"   # no duplicate


def test_the_reply_button_follows_its_run_to_the_draft_card(switched_on, tg):
    run = SimpleNamespace(id=7, original_message="Reply to Maple and Cedar Podcast on iMessage", created_at=1e10,
                          state="pending", status={"confirm": {"tool": "mcp__host__imessage_send"}})
    label = asyncio.run(imsgbrief.watch_draft(_manager([run]), _tap("im:d:0"), 0, run.original_message, 1e10,
                                              timeout_s=2, every_s=0.01))
    assert label == "Drafted ✓" and _flat(tg["edit"][-1][1]["buttons"])[0]["text"] == "Drafted ✓"
    failed = SimpleNamespace(**{**vars(run), "state": "failed", "status": {}})
    label = asyncio.run(imsgbrief.watch_draft(_manager([failed]), _tap("im:d:0"), 0, run.original_message, 1e10,
                                              timeout_s=2, every_s=0.01))
    assert label.startswith("Draft failed") and _flat(tg["edit"][-1][1]["buttons"])[0]["callback_data"] == "im:d:0"


def test_open_replies_to_the_card_with_the_thread(switched_on, tg, monkeypatch):
    monkeypatch.setattr(macmessages, "request", lambda op, args, **k: {
        "ok": True, "title": "Bruno, Bram, Luke", "messages": [{"first": "Bram", "text": "invite ollie", "at": ""}]})
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:o:1")))["result"] == "opened"
    assert tg["ack"][0] == "Opening Bruno/Bram/Luke" and tg["order"][:2] == ["ack", "edit"]
    (args, kw) = tg["sent"][-1]
    assert "<b>Bram</b>  invite ollie" in args[1] and kw["reply_to"] == "900" and kw["html"]
    # The Open buttons are behind More at rest; the card's own data carries the pressed state.
    assert any((b.label, b.data) == ("Opened ✓", "im:x") for b in tg["edit"][-1][1]["card"].buttons)


def test_more_opens_whole_items_and_less_folds(switched_on, tg):
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:m")))["result"] == "opened_all"
    assert asyncio.run(imsgbrief.tap(_manager(), _tap("im:l")))["result"] == "folded"


def test_a_reply_tap_enters_the_gate_as_his_own_message():
    from inkbox_claude import telegram
    from inkbox_claude.gateway import InkboxGateway
    upd = InkboxGateway._typed_by_owner(_tap("im:d:0"), "Reply to Maple and Cedar Podcast on iMessage")
    u = telegram.parse_update(upd)
    assert u["from_id"] == "42" and u["chat_id"] == "42" and not u["is_group"]
    assert u["text"] == "Reply to Maple and Cedar Podcast on iMessage"
    assert telegram.parse_tap(upd) is None


def _flat(rows):
    return [b for r in rows or [] for b in r]
