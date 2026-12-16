"""Every setting the console can change, changed from the owner's chat through one card that waits for his
tap (gate/settingcard.py). Throwaway databases and invented people only; no model is called (the fast model
is stubbed where a test needs it) and nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import json
import re
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api as console_api
from inkbox_claude.gate import cardcontract
from inkbox_claude.gate import chatreply, notify, settingcard
from inkbox_claude.gate import settings as gate_settings
from test_gate import approver_meta, make_manager, stranger_meta  # noqa: E402

OWNER = "42"
B0, B1 = telegram.BOLD


def owner_meta(**extra):
    return {"sender": f"telegram:{OWNER}", "to": OWNER, "telegram_chat_id": OWNER,
            "telegram_user_id": OWNER, "conversation_kind": "direct", **extra}


@pytest.fixture
def m(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    manager.approver_telegram_id = OWNER
    gate_settings.bind(manager.store)
    gate_settings.invalidate()
    manager.sent = sent
    monkeypatch.setattr(telegram, "answer_tap", AsyncMock())
    monkeypatch.setattr(telegram, "edit_message", AsyncMock())
    applied = []
    real = console_api.settings_set

    def spy(store, payload):
        applied.append(dict(payload))
        return real(store, payload)
    monkeypatch.setattr(console_api, "settings_set", spy)
    manager.applied = applied
    yield manager
    gate_settings.invalidate()


_MSG = iter(range(100, 10_000))


def say(m, text, meta=None, chat=f"tg:{OWNER}", mode="telegram"):
    """His message in his private Telegram chat; returns the card that came back as (text, meta), with
    the outbox row marked delivered under a Telegram message id, as the gateway would."""
    before = len(m.sent)
    asyncio.run(m.get(chat).handle_inbound(text, mode, meta or owner_meta()))
    assert len(m.sent) == before + 1, f"one answer to {text!r}"
    _chat, shown, _mode, sent_meta = m.sent[-1]
    row = m.store._db.execute("SELECT id FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
    message_id = str(next(_MSG))
    m.store.set_outbox_state(row["id"], "sent", provider_message_id=f"tg:{OWNER}:{message_id}")
    sent_meta = dict(sent_meta, _message_id=message_id, _row=row["id"])
    return shown, sent_meta


def buttons(meta):
    """Every button the card offers (those past three at rest are behind More, gate/cardcontract.py)."""
    card = cardcontract.card_of(meta)
    return [b.label for b in card.buttons] if card is not None else []


def tap(m, meta, label, **who):
    data = next(b.data for b in cardcontract.card_of(meta).buttons if b.label == label)
    t = {"id": "tap", "data": data, "chat_id": OWNER, "from_id": OWNER, "chat_type": "private", "is_bot": False,
         "message_id": meta["_message_id"], **who}
    return asyncio.run(settingcard.tap(m, t))["result"]


def edited(m):
    """The card as it reads after the last edit: (its words, its buttons)."""
    call = telegram.edit_message.call_args
    card = call.kwargs.get("card")
    return call.args[2], ([b.label for b in card.buttons] if card is not None else
                          [b["text"] for r in call.kwargs.get("buttons") or [] for b in r])


def plain(text):
    return telegram.visible(text)


def rules_ok(text):
    """His standing rules for what the bot sends him: no setting key or id, no instruction, nothing cut."""
    assert not re.search(r"\b[A-Z]+(?:_[A-Z]+)+\b", text), f"a setting key reached him: {text!r}"
    assert not re.search(r"#\d+|\bfeed:\w|set:\w", text), f"an id reached him: {text!r}"
    assert "…" not in text and "..." not in text
    assert not re.search(r"\b(?:Say|Type|Reply with|Tap|Click)\b", text), f"an instruction: {text!r}"


# ---------------------------------------------------------------------------------------------------
# an on/off knob, a choice knob, a number knob
# ---------------------------------------------------------------------------------------------------

def test_turning_suggestions_on_waits_for_the_tap_and_applies_through_the_console(m):
    text, meta = say(m, "turn suggestions on")
    assert text == f"{B0}Suggestions{B1}\nOff → On"
    assert buttons(meta) == ["Turn on", "Not now"]
    rules_ok(plain(text))
    assert gate_settings.get("GATE_SUGGESTIONS") is False and m.applied == [], "nothing changes before the tap"
    assert tap(m, meta, "Turn on") == "applied"
    assert m.applied == [{"name": "GATE_SUGGESTIONS", "value": True}], "the console's own function"
    assert gate_settings.get("GATE_SUGGESTIONS") is True
    assert edited(m) == (f"{B0}Suggestions on.{B1}", [])
    stored = json.loads(m.store.get_outbox(meta["_row"])["meta_json"])
    assert stored["telegram_buttons"] == [], "the stored copy loses its buttons too"
    # a second tap does nothing and is answered
    assert tap(m, meta, "Turn on") == "already"
    assert telegram.answer_tap.call_args.args[1] == "Already handled."
    assert len(m.applied) == 1


def test_switching_the_quick_reply_model(m):
    text, meta = say(m, "use the stronger model for quick replies")
    assert plain(text) == "Model for ordinary requests\nSonnet → Opus"
    assert buttons(meta) == ["Switch to Opus", "Not now"]
    assert tap(m, meta, "Switch to Opus") == "applied"
    assert gate_settings.get("GATE_FAST_MODEL") == "opus"
    assert plain(edited(m)[0]) == "Model for ordinary requests: Opus."


def test_a_number_setting(m):
    text, meta = say(m, "set the group bar to 0.6")
    assert plain(text) == "Bar for speaking in a group unprompted\n0.45 → 0.6"
    assert buttons(meta) == ["Set to 0.6", "Not now"]
    assert tap(m, meta, "Set to 0.6") == "applied"
    assert gate_settings.get("GATE_GROUP_REPLY_MIN") == 0.6
    assert plain(edited(m)[0]) == "Bar for speaking in a group unprompted: 0.6."


@pytest.mark.parametrize("words,key,before", [
    ("turn suggestions on", "GATE_SUGGESTIONS", False),
    ("use the stronger model for quick replies", "GATE_FAST_MODEL", "sonnet"),
    ("set the group bar to 0.6", "GATE_GROUP_REPLY_MIN", 0.45),
])
def test_not_now_changes_nothing(m, words, key, before):
    _text, meta = say(m, words)
    assert tap(m, meta, "Not now") == "dismissed"
    assert gate_settings.get(key) == before and m.applied == []
    words_after, left = edited(m)
    assert " still " in plain(words_after) and left == []
    assert tap(m, meta, "Not now") == "already"


@pytest.mark.parametrize("who", [{"from_id": "9"}, {"chat_type": "group"}, {"chat_id": "-100"}, {"is_bot": True}])
def test_a_tap_from_anyone_else_or_in_a_group_does_nothing(m, who):
    _text, meta = say(m, "turn suggestions on")
    assert tap(m, meta, "Turn on", **who) == "refused"
    assert telegram.answer_tap.call_args.args[1] == "Only the owner can answer this."
    assert gate_settings.get("GATE_SUGGESTIONS") is False and m.applied == []
    assert tap(m, meta, "Turn on") == "applied", "the owner's own tap still works afterwards"


def test_a_tampered_button_does_nothing(m):
    _text, meta = say(m, "turn suggestions on")
    card = cardcontract.card_of(meta)
    card.buttons = [cardcontract.Button("Turn on", "set:deadbeef:go")]
    meta = cardcontract.put(dict(meta), cardcontract.render(card))
    assert tap(m, meta, "Turn on") == "unknown"
    assert gate_settings.get("GATE_SUGGESTIONS") is False


# ---------------------------------------------------------------------------------------------------
# which one, already set, not allowed, a question
# ---------------------------------------------------------------------------------------------------

def test_words_that_could_mean_several_settings_list_them_by_name(m):
    text, meta = say(m, "turn on notices")
    assert plain(text) == "Turn on which?"
    assert buttons(meta) == ["Goal texts", "People texts", "Suggestion texts", "All notice texts", "Not now"]
    assert tap(m, meta, "Goal texts") == "picked"
    words_now, offered = edited(m)
    assert plain(words_now) == "Goal texts\nOff → On" and offered == ["Turn on", "Not now"]
    assert m.applied == [], "choosing which one changes nothing yet"
    meta = dict(meta, telegram_buttons=telegram.edit_message.call_args.kwargs["buttons"],
                card=telegram.edit_message.call_args.kwargs["card"].to_dict())
    assert tap(m, meta, "Turn on") == "applied"
    assert gate_settings.get("NOTIFY_GOALS") is True and gate_settings.get("NOTIFY_PEOPLE") is False


def test_an_ambiguous_ask_read_by_the_model_is_checked_by_code(m):
    calls = []

    async def model(messages, **kw):
        calls.append(messages)
        facts = json.loads(messages[1]["content"])
        ids = {row["id"] for row in facts["catalogue"]}
        assert {"GATE_GROUP_PLAIN_TALK", "GATE_GROUP_REPLY_MIN", "NOTIFY_GOALS"} <= ids
        return json.dumps({"intent": "change", "matches": [
            {"id": "GATE_GROUP_PLAIN_TALK", "value": "off"}, {"id": "GATE_GROUP_REPLY_MIN", "value": "1"},
            {"id": "NOT_A_SETTING", "value": "on"}]})
    m.router._chat = model
    text, meta = say(m, "reply in groups only when asked")
    assert len(calls) == 1 and m.router.calls == []
    assert plain(text) == "Which one?"
    assert buttons(meta) == ["Group chatter", "Bar for speaking in a group unprompted", "Not now"]
    assert tap(m, meta, "Bar for speaking in a group unprompted") == "picked"
    assert plain(edited(m)[0]) == "Bar for speaking in a group unprompted\n0.45 → 1"


def test_code_keeps_only_what_the_registry_has():
    assert settingcard.checked({"intent": "change", "matches": [{"id": "NOT_A_SETTING", "value": "on"}]}) is None
    assert settingcard.checked({"intent": "delete", "matches": [{"id": "GATE_SUGGESTIONS", "value": "on"}]}) is None
    assert settingcard.checked({"intent": "change", "matches": [{"id": "GATE_SUGGESTIONS", "value": ""}]}) is None
    assert settingcard.checked("not json") is None
    ask = settingcard.checked({"intent": "ask", "matches": [{"id": "GATE_FAST_MODEL", "value": "x"}]})
    assert ask.intent == "ask" and [(s.key, v) for s, v in ask.options] == [("GATE_FAST_MODEL", "")]


def test_a_value_already_set_says_so_and_offers_nothing(m):
    text, meta = say(m, "turn suggestions off")
    assert plain(text) == "Suggestions\nAlready off."
    assert buttons(meta) == [] and "setting_card" not in meta


def test_a_value_the_setting_does_not_take_offers_the_ones_it_does(m):
    text, meta = say(m, "set the model for hard requests to gpt")
    assert plain(text) == "Model for hard requests\nOpus"
    assert buttons(meta) == ["Switch to Sonnet", "Switch to Haiku", "Not now"]
    assert tap(m, meta, "Switch to Haiku") == "applied"
    assert gate_settings.get("GATE_STRONG_MODEL") == "haiku"
    text, meta = say(m, "set the group bar to 7")
    assert plain(text) == "Bar for speaking in a group unprompted\n0.45\n0 to 1"
    assert buttons(meta) == ["Set to 0", "Set to 1", "Not now"]
    assert gate_settings.get("GATE_GROUP_REPLY_MIN") == 0.45


def test_a_question_answers_in_the_same_layout(m):
    text, meta = say(m, "is suggestions on?")
    assert plain(text) == "Suggestions\nOff" and buttons(meta) == ["Turn on"]
    assert m.applied == []
    text, meta2 = say(m, "what model do quick replies use?")
    assert plain(text) == "Model for ordinary requests\nSonnet"
    assert buttons(meta2) == ["Switch to Opus", "Switch to Haiku"]
    text, meta3 = say(m, "what is the group bar set to")
    assert plain(text) == "Bar for speaking in a group unprompted\n0.45" and buttons(meta3) == []
    assert tap(m, meta, "Turn on") == "applied" and gate_settings.get("GATE_SUGGESTIONS") is True


# ---------------------------------------------------------------------------------------------------
# secrets, the registry, NOTIFY switches, who may
# ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("words,name", [
    ("set my telegram bot token to 123456789:AAFakeFakeFakeFakeFakeFake", "Telegram bot token"),
    ("change the stripe api key to sk_live_FAKEfakeFAKEfake0000", "Stripe API key"),
    ("set the inkbox key to ik_fake_0000000000000000", "Inkbox key"),
    ("update my password to hunter2hunter2", "Keys and tokens"),
])
def test_a_secret_is_never_changed_or_repeated_by_chat(m, words, name):
    calls = []

    async def model(*a, **kw):
        calls.append(a)
        return "{}"
    m.router._chat = model
    before = dict(m.store.settings())
    text, meta = say(m, words)
    assert plain(text) == f"{name}\nChanged in the console."
    assert buttons(meta) == []
    value = words.rsplit(" ", 1)[1]
    assert value not in text and all(value not in str(s[1]) for s in m.sent)
    assert calls == [] and m.router.calls == [], "the secret never reaches a model"
    assert dict(m.store.settings()) == before


def test_how_secrets_are_recognised():
    assert settingcard.secret_name("my telegram bot token") == "Telegram bot token"
    assert settingcard.secret_name("the github token") == "GitHub personal access token"
    assert settingcard.secret_name("notion sign in") is None or settingcard.secret_name("notion sign in")
    assert settingcard.secret_name("the group bar") is None
    assert settingcard.secret_name("the group bar", "sk-ant-FAKEfakeFAKEfake0000") == "Keys and tokens"


def test_a_knob_added_to_the_registry_is_changeable_with_no_other_code(m, monkeypatch):
    knob = {"name": "WIDGET_POLISH", "kind": "bool", "default": False, "group": "Speaking",
            "label": "Polish the widgets", "help": "Make every widget shine."}
    monkeypatch.setattr(gate_settings, "KNOBS", gate_settings.KNOBS + [knob])
    text, meta = say(m, "turn on polish the widgets")
    assert plain(text) == "Polish the widgets\nOff → On"
    assert tap(m, meta, "Turn on") == "applied"
    assert gate_settings.get("WIDGET_POLISH") is True
    assert m.applied == [{"name": "WIDGET_POLISH", "value": True}]
    choice = {"name": "WIDGET_COLOR", "kind": "choice", "default": "red", "choices": ["red", "blue"],
              "group": "Speaking", "label": "Widget color"}
    monkeypatch.setattr(gate_settings, "KNOBS", gate_settings.KNOBS + [choice])
    text, meta = say(m, "set the widget color to blue")
    assert plain(text) == "Widget color\nRed → Blue" and buttons(meta) == ["Switch to Blue", "Not now"]


def test_a_notify_switch_works_the_same(m, monkeypatch):
    monkeypatch.delenv("NOTIFY_ALL", raising=False)       # the suite turns every topic on (conftest.py)
    gate_settings.invalidate()
    assert not notify.allowed("goals")
    text, meta = say(m, "turn on goal texts")
    assert plain(text) == "Goal texts\nOff → On"
    assert not notify.allowed("goals")
    assert tap(m, meta, "Turn on") == "applied"
    assert notify.allowed("goals")
    assert plain(edited(m)[0]) == "Goal texts on."
    text, meta = say(m, "stop texting me goal notices")
    assert plain(text) == "Goal texts\nOn → Off"


def test_every_notify_switch_is_a_setting_chat_can_change():
    keys = {s.key for s in settingcard.switches()}
    assert {sw for sw, _what in notify.TOPICS.values()} | {notify.ALL} <= keys


def test_nothing_changes_for_someone_else(m):
    before = len(m.router.calls)
    asyncio.run(m.get("c1").handle_inbound("turn suggestions on", "email", stranger_meta()))
    assert m.sent[-1][1] == chatreply.NOT_OWNER_REFUSAL
    assert len(m.router.calls) == before and gate_settings.get("GATE_SUGGESTIONS") is False


def test_nothing_changes_in_a_group(m):
    asyncio.run(m.get("tg:-100").handle_inbound(
        "turn suggestions on", "telegram",
        {"sender": f"telegram:{OWNER}", "to": "-100", "telegram_chat_id": "-100", "telegram_user_id": OWNER,
         "conversation_kind": "group", "group_title": "Invented Team"}))
    assert m.sent[-1][1] == chatreply.GROUP_REFUSAL
    assert gate_settings.get("GATE_SUGGESTIONS") is False and m.applied == []


def test_on_imessage_the_typed_label_is_the_tap(m):
    s = m.get("robin")
    asyncio.run(s.handle_inbound("turn suggestions on", "imessage", approver_meta()))
    assert m.sent[-1][1] == "Suggestions\n\nOff → On\n\nTurn on · Not now"
    assert gate_settings.get("GATE_SUGGESTIONS") is False
    asyncio.run(s.handle_inbound("Turn on", "imessage", approver_meta()))
    assert m.sent[-1][1] == "Suggestions on."
    assert gate_settings.get("GATE_SUGGESTIONS") is True
    # once used, the same words are not a tap again: nothing changes
    asyncio.run(s.handle_inbound("turn suggestions off", "imessage", approver_meta()))
    asyncio.run(s.handle_inbound("thanks", "imessage", approver_meta()))
    asyncio.run(s.handle_inbound("Turn off", "imessage", approver_meta()))
    assert gate_settings.get("GATE_SUGGESTIONS") is True, "a label after other talk is not a tap"


def test_the_old_feed_command_opens_the_same_card(m):
    text, meta = say(m, "feed mail off")
    assert plain(text) == "Mail feed\nOn → Off"
    from inkbox_claude.gate import feeds
    assert "mail" not in feeds.disabled()
    assert tap(m, meta, "Turn off") == "applied"
    assert "mail" in feeds.disabled()


def test_pause_every_schedule_goes_through_the_card_and_the_schedules_page_function(m, monkeypatch):
    calls = []
    real = console_api.schedules_global
    monkeypatch.setattr(console_api, "schedules_global", lambda mgr, p: calls.append(p) or real(mgr, p))
    text, meta = say(m, "pause every schedule")
    assert plain(text) == "Schedules\nRunning → Paused" and buttons(meta) == ["Pause", "Not now"]
    assert tap(m, meta, "Pause") == "applied"
    assert calls == [{"paused": True}] and gate_settings.get("GATE_SCHEDULES_PAUSED") is True
    assert plain(edited(m)[0]) == "Schedules paused."


# ---------------------------------------------------------------------------------------------------
# the whole registry
# ---------------------------------------------------------------------------------------------------

def _another(sw):
    cur = sw.current()
    if sw.kind == "bool":
        return "off" if cur else "on"
    if sw.kind == "choice":
        return next(c for c in sw.choices if c != str(cur))
    if sw.kind == "number":
        lo, hi = sw.knob.get("min"), sw.knob.get("max")
        target = lo if lo is not None and float(lo) != float(cur) else hi if hi is not None else float(cur) + 1
        return str(target)
    return "a new text"


def test_every_setting_has_a_plain_name_and_a_card(tmp_path):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "all.db"))
    gate_settings.bind(store)
    gate_settings.invalidate()
    every = settingcard.switches()
    assert {k["name"] for k in gate_settings.KNOBS} <= {s.key for s in every}
    for sw in every:
        assert sw.name and "_" not in sw.name and sw.name != sw.key, sw.key
        card = settingcard.render(settingcard.Ask("change", [(sw, _another(sw))]), False)
        assert card.text.startswith(sw.name + "\n\n") and " → " in card.text, (sw.key, card.text)
        assert card.buttons[-1] == ("Not now", "no") and card.buttons[0][1] == "go"
        rules_ok(card.text)
        for label, _ in card.buttons:
            rules_ok(label)
        asked = settingcard.render(settingcard.Ask("ask", [(sw, "")]), False)
        assert asked.text.startswith(sw.name + "\n\n"), sw.key
        rules_ok(asked.text)
        if sw.kind == "choice":
            for c in sw.choices:
                assert sw.word(c) != c or c[:1].isupper() or c.isdigit(), f"{sw.key}: {c} has no plain word"
    gate_settings.invalidate()


def test_the_registry_names_resolve_back_to_their_setting(tmp_path):
    """Each setting's own plain name, said with a verb, opens its own card (or a short list that holds it)."""
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "names.db"))
    gate_settings.bind(store)
    gate_settings.invalidate()
    for sw in settingcard.switches():
        if sw.kind != "bool":
            continue
        ask = settingcard.match(f"turn {'off' if sw.current() else 'on'} the {sw.name}", store)
        assert ask is not None and sw.key in [s.key for s, _ in ask.options], sw.key
    gate_settings.invalidate()


# ---------------------------------------------------------------------------------------------------
# a run's own tool (hosttools.admin_set_setting) answering his message
# ---------------------------------------------------------------------------------------------------

def _owner_request(m, text="turn on the suggestion pass for me"):
    session = m.get(f"tg:{OWNER}")
    session.mode = "telegram"
    session.reply_meta = owner_meta()
    task = m.store.create_task("settings")
    return m.store.create_request(chat_id=f"tg:{OWNER}", sender=f"telegram:{OWNER}", sender_name="Owner",
                                  mode="telegram", subject="", original_message=text, summary=text,
                                  scopes=["blatbot_admin"], prompt=text, state="approved", task_id=task["id"])


def _deliver_last(m):
    row = m.store._db.execute("SELECT id FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
    message_id = str(next(_MSG))
    m.store.set_outbox_state(row["id"], "sent", provider_message_id=f"tg:{OWNER}:{message_id}")
    return dict(m.sent[-1][3], _message_id=message_id, _row=row["id"])


def test_a_run_answering_his_message_sends_the_card_and_changes_nothing(m):
    from inkbox_claude.gate import hosttools
    req = _owner_request(m)
    seen = {}

    async def run(r, *a, **kw):
        seen["tool"] = await hosttools.admin_set_setting({"key": "GATE_SUGGESTIONS", "value": "true"}, m, True)
        return {"ok": True, "summary": seen["tool"], "raw": seen["tool"],
                "tool_calls": ["mcp__host__admin_set_setting"]}
    m.executor.run = run
    before = len(m.sent)
    asyncio.run(m.execute(m.store.get_request(req.id)))
    cards = [s for s in m.sent[before:] if (s[3] or {}).get("setting_card")]
    assert len(cards) == 1, "one card"
    assert plain(cards[0][1]) == "Suggestions\nOff → On"
    assert gate_settings.get("GATE_SUGGESTIONS") is False and m.applied == [], "the run changed nothing"
    tool = seen["tool"]
    assert tool.startswith("Not changed yet.") and "only when he taps" in tool and "(was" not in tool
    for _chat, text, _mode, _meta in m.sent[before:]:
        assert not re.search(r"Suggestions (?:on|are on)\b|\bnow on\b|\(was off\)", plain(text)), text
    # his tap applies it
    row = m.store._db.execute("SELECT id, provider_message_id FROM outbox WHERE meta_json LIKE '%setting_card%' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
    message_id = str(next(_MSG))
    m.store.set_outbox_state(row["id"], "sent", provider_message_id=f"tg:{OWNER}:{message_id}")
    assert tap(m, dict(cards[0][3], _message_id=message_id), "Turn on") == "applied"
    assert gate_settings.get("GATE_SUGGESTIONS") is True


def test_the_runs_tool_says_already_and_refuses_a_secret(m):
    from inkbox_claude.gate import hosttools, runguard
    req = _owner_request(m)
    token = runguard.bind(req.id)
    try:
        before = len(m.sent)
        out = asyncio.run(hosttools.admin_set_setting({"key": "GATE_SUGGESTIONS", "value": "off"}, m, True))
        assert out.startswith("No change needed") and plain(m.sent[-1][1]) == "Suggestions\nAlready off."
        secret = "sk-ant-FAKEfakeFAKEfake00000000"
        out = asyncio.run(hosttools.admin_set_setting({"key": "GATE_ASSISTANT_ROLE", "value": secret}, m, True))
        assert out.startswith("Not changed: keys, tokens and passwords") and secret not in out
        assert len(m.sent) == before + 1, "a secret sends no card"
        assert gate_settings.get("GATE_ASSISTANT_ROLE") == "" and m.applied == []
    finally:
        runguard.unbind(token)


def test_work_that_answers_no_message_of_his_keeps_the_direct_change(m):
    from inkbox_claude.gate import hosttools, runguard
    req = _owner_request(m)
    m.store.set_state(req.id, "approved", status={"followup_id": 7})
    token = runguard.bind(req.id)
    try:
        out = asyncio.run(hosttools.admin_set_setting({"key": "GATE_SUGGESTIONS", "value": "true"}, m, True))
    finally:
        runguard.unbind(token)
    assert out == "Send me suggestions: on (was off)."
    assert gate_settings.get("GATE_SUGGESTIONS") is True
