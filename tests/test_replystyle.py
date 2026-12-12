"""Replies to Aaron: the run's own words, short (gate/replystyle.py, 2026-12-10)."""

import asyncio
import json
import types

from inkbox_claude import telegram
from inkbox_claude.gate import executor, outcomes, replystyle

# The 4:42 PM answer to "what about from emails?" that started this (names are the test's own).
BLOB = (
    "From email, the one that matters: Dana Ruiz did email, today at 12:24pm ET, subject \"Granola // "
    "Gmail,\" to Sam, cc'ing you, Dev and Pat. He's asking why calls use Google Meet/Hangout instead of "
    "Teams+Outlook (\"why are we using google hangout? It's making me login with my personal gmail... can we "
    "get an Acme directed gmail so it looks more professional?\"). That's the email Pat referenced in the "
    "thread Max screenshotted, and it's still unanswered, same issue as item 2 on the list (Max wants Teams, "
    "not Meet).\n\n"
    "Also sitting unread in inbox, lower priority:\n"
    "- Lee Park (Dec 7): A pension plan called in and asked for a note sent to this "
    "address, worth a reply.\n"
    "- Sam's Dec 9 vendor call-prep email and the related calendar invite, both from before that "
    "call already happened.\n\n"
    "So \"from emails\" folds right into item 1/2 from before: Rob's email is the actual source, and it's a "
    "direct ask for Teams + a branded Acme email address, not just a vague preference."
)

TARGET = (
    "<b>Dana Ruiz</b> · Granola // Gmail · 12:24 PM · unanswered\n"
    "<blockquote>why are we using google hangout? … can we get an Acme directed gmail</blockquote>\n"
    "• Same ask as #2: Teams + an Acme email\n"
    "• Unread: <b>Lee Park</b> (Dec 7): a pension plan wants a note\n"
    "• Stale: Sam's vendor prep (call done)"
)


def _lines(text):
    return [ln for ln in text.splitlines() if ln.strip()]


def test_target_form_goes_out_untouched():
    rest, full = replystyle.shape(TARGET)
    assert rest == replystyle.spaced(TARGET) and full == ""


def test_a_blob_that_is_not_egregiously_long_goes_whole_without_its_wrap_up():
    """Was test_blob_is_cut_to_the_essentials_with_the_rest_behind_more. Since 2026-12-12 a reply
    is folded only when it is egregiously long; this one (about 800 characters) is not, so nothing
    is cut and there is no More. Its closing "So ..." paragraph is still dropped."""
    rest, full = replystyle.shape(BLOB)
    plain = replystyle.plain(rest)
    assert full == ""
    assert not any(ln.lstrip().lower().startswith("so ") for ln in _lines(rest))
    assert "Dana Ruiz" in plain and "vendor" in plain
    assert "…" not in plain.replace("google hangout? …", "")   # no cut-off; the quote's own ellipsis aside


def test_an_egregiously_long_reply_folds_to_a_summary_with_nothing_cut():
    """Was test_hard_cap_on_bullets_lines_and_characters (five of twenty bullets at rest). Folded,
    the reply is a very short executive summary: the answer line whole, never a partial list."""
    text = "Twenty things came in.\n" + "\n".join(f"• item {n} " + "word " * 12 for n in range(20))
    rest, full = replystyle.shape(text)
    assert replystyle.plain(rest) == "Twenty things came in."
    assert "•" not in rest and "…" not in rest
    assert full.count("•") == 20


def test_wrapup_is_dropped_even_when_short():
    rest, full = replystyle.shape("<b>3</b> unread from Max.\nSo nothing urgent today.")
    assert rest == "<b>3</b> unread from Max." and full == ""


def test_entities_bold_and_blockquote_offsets():
    plain, ents = replystyle.entities(TARGET)
    assert "<" not in plain.replace("…", "")
    kinds = {e["type"] for e in ents}
    assert kinds == {"bold", "blockquote"}
    for e in ents:
        seg = plain.encode("utf-16-le")[2 * e["offset"]: 2 * (e["offset"] + e["length"])].decode("utf-16-le")
        assert seg in ("Dana Ruiz", "Lee Park") or seg.startswith("why are we using")


def test_entities_tolerate_unclosed_and_stray_tags():
    plain, ents = replystyle.entities("a </b> <b>bold to the end")
    assert plain == "a  bold to the end" and ents == [{"type": "bold", "offset": 3, "length": 15}]


def test_plain_for_other_surfaces():
    out = replystyle.plain(TARGET)
    assert "<b>" not in out and "“why are we using" in out and "Dana Ruiz" in out


def test_prepare_telegram_adds_more_button_and_keeps_the_whole():
    long = "Twenty things came in.\n" + "\n".join(f"• item {n} " + "word " * 12 for n in range(20))
    text, meta = replystyle.prepare(long, "telegram", {"telegram_chat_id": "1"})
    assert meta["_reply_shaped"] and meta["reply_full"] and meta["reply_rest"] == text
    assert meta["telegram_buttons"][-1] == [{"text": "More", "callback_data": replystyle.MORE_DATA}]
    short, meta2 = replystyle.prepare(TARGET, "telegram", {})
    assert "telegram_buttons" not in meta2 and short == replystyle.spaced(TARGET)
    plain, meta3 = replystyle.prepare(TARGET, "imessage", {})
    assert "<b>" not in plain and "telegram_buttons" not in meta3


def test_every_run_prompt_carries_the_rule():
    for prompt in (executor.EXECUTOR_SYSTEM, executor.EXECUTOR_SYSTEM_OUTCOMES, executor.SCHEDULE_RUN_ENDINGS):
        assert replystyle.RULE in prompt


def test_telegram_send_with_html_sends_entities(monkeypatch):
    calls = []

    async def fake_call(method, payload):
        calls.append((method, payload))
        return {"message_id": 5}

    monkeypatch.setattr(telegram, "_call", fake_call)
    asyncio.run(telegram.send_message("9", TARGET, html=True))
    payload = calls[0][1]
    assert "<b>" not in payload["text"] and {e["type"] for e in payload["entities"]} == {"bold", "blockquote"}


def test_more_tap_opens_and_folds_only_for_owner(monkeypatch):
    edits, said = [], []

    async def fake_edit(chat, mid, text, buttons=None, html=False):
        edits.append((text, buttons, html))

    async def fake_answer(cid, text=""):
        said.append(text)

    monkeypatch.setattr(telegram, "edit_message", fake_edit)
    monkeypatch.setattr(telegram, "answer_tap", fake_answer)
    meta = {"reply_full": "the whole", "reply_rest": "short"}
    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: {"meta_json": json.dumps(meta)})
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store)
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": replystyle.MORE_DATA}
    assert asyncio.run(replystyle.tap(mgr, tap))["result"] == "opened"
    assert edits[-1][0] == "the whole" and edits[-1][1][0][0]["text"] == "Less" and edits[-1][2]
    assert asyncio.run(replystyle.tap(mgr, {**tap, "data": replystyle.LESS_DATA}))["result"] == "folded"
    assert edits[-1][0] == "short"
    assert asyncio.run(replystyle.tap(mgr, {**tap, "from_id": "99"}))["result"] == "refused"


def test_owner_send_message_is_flagged_and_recorded_plain(monkeypatch):
    sent, recorded = [], []

    async def fake_send(target, text, mode, meta, **kw):
        sent.append((text, meta))
        return {"id": "x"}

    store = types.SimpleNamespace(
        add_message=lambda *a, **k: recorded.append(a[2]), task_event=lambda *a, **k: None,
        responses_to=lambda _id: [])
    mgr = types.SimpleNamespace(send=fake_send, store=store, _outbox_enabled=lambda: False)
    req = types.SimpleNamespace(id=1, status={}, schedule_id=None, inbound_id=3, chat_id="owner", task_id=None)
    dest = {"target": "tg:42", "mode": "telegram", "meta": {"telegram_chat_id": "42"}, "record": "owner",
            "who": "Aaron", "owner": True, "requester": True}
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    monkeypatch.setattr(outcomes, "resolve", lambda *a, **k: dest)
    monkeypatch.setattr(outcomes, "_task_id", lambda *a: None)
    from inkbox_claude.gate import ownerroute
    monkeypatch.setattr(ownerroute, "targets", lambda m: {})
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": TARGET}, mgr, req))
    assert out.startswith("Sent") and sent[0][1].get("_owner_reply") is True
    assert recorded and "<b>" not in recorded[0]


def test_owner_answer_from_a_claude_run_is_its_own_words_not_the_writer(tmp_path):
    """A run of Aaron's that ends without send_message: its own closing text goes out, shaped,
    and the writer model (DeepSeek) is never asked to phrase it."""
    from test_gate import make_manager, approver_meta
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    m, sent = make_manager(tmp_path)
    m.executor.result = {"ok": True, "summary": BLOB, "tool_calls": [], "raw": BLOB + "\nSTATUS: OK",
                         "engine": "claude:sonnet"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Email check",
                                 request=RouterRequest(prompt="check mail", scopes=["tamid_drive_read"],
                                                       summary="Email check"))
    m.router.next_note = RouterOutput(reply="WRITER REWRITE", task="T1")

    async def go():
        await m.get("aaron").handle_inbound("what about from emails?", "imessage", approver_meta())
        await asyncio.sleep(0.2)
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert "WRITER REWRITE" not in outbound
    assert not any(c.get("action") is False for c in m.router.calls)
    answer = outbound[-1]
    assert answer.startswith("From email, the one that matters") and "<b>" not in answer
    # Not egregiously long, so it is the run's whole answer: nothing cut, only the wrap-up gone.
    assert "vendor" in answer and "So \"from emails\"" not in answer
