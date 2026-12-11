"""When Blatbot is missing something only Aaron can give, the message is the question
(gate/askwords.py, 2026-12-10)."""

import asyncio
import types

from inkbox_claude.gate import askcard, askwords, executor, outcomes, permhook, replystyle

# The message Aaron highlighted: "i don't like the wording of i can't do x, it would be better if it j asked me
# for the thing".
CANT = (
    "I can't draft the reply to Tyler without knowing who's actually recording tomorrow, that's a fact only "
    "Aaron has, and his answer (\"see my iMessages\") didn't resolve it. I've already asked twice without "
    "getting a usable answer, so I'll stop here rather than guess at something a real person would act on."
)
ASK = "<b>Judea and Samaria Podcast.</b> Who is recording tomorrow?"
ASKED_FOR = "Draft a reply from my Messages to Judea and Samaria Podcast (chat Judea and Samaria Podcast). They want: tyler asking who's recording tomorrow."


def test_the_highlighted_message_is_detected_in_every_way_it_was_wrong():
    assert set(askwords.found(CANT)) == {"inability", "stopping", "bookkeeping", "third person"}


def test_each_forbidden_wording_is_caught_alone():
    for text, kind in [
        ("I can’t read those without LinkedIn.", "inability"),
        ("I'm unable to open the file.", "inability"),
        ("I am not able to see that chat.", "inability"),
        ("I won't be able to finish until then.", "inability"),
        ("I don't have the file.", "inability"),
        ("I'll stop here.", "stopping"),
        ("I've already asked twice.", "bookkeeping"),
        ("Your answer didn't resolve it.", "bookkeeping"),
        ("Only Aaron knows who is recording.", "third person"),
        ("Waiting on his answer.", "third person"),
    ]:
        assert kind in askwords.found(text), text


def test_clean_messages_pass():
    for text in [ASK, "The Mac is offline, so nothing was read.",
                 "Connect LinkedIn to let me read those.",
                 "<b>Tyler</b> asked who is recording.\n<blockquote>Aaron, can you do it?</blockquote>"]:
        assert askwords.found(text) == [], text


def test_the_highlighted_message_is_rewritten_into_the_one_question():
    seen = {}

    async def model(system, prompt):
        seen["prompt"] = prompt
        return ASK

    out = asyncio.run(askwords.ensure(CANT, ASKED_FOR, model=model))
    assert out == ASK
    assert "Judea and Samaria Podcast" in seen["prompt"] and CANT in seen["prompt"]
    assert askwords.subject_of(ASKED_FOR) == "Judea and Samaria Podcast"
    assert askwords.subject_of("Reply to Sean/Pete/Mark on iMessage") == "Sean/Pete/Mark"


def test_a_bad_rewrite_is_tried_again_then_the_message_goes_as_written():
    answers = iter(["I can't tell who is recording.", ASK])

    async def model(system, prompt):
        return next(answers)

    assert asyncio.run(askwords.ensure(CANT, "", model=model)) == ASK

    async def stubborn(system, prompt):
        return "I'm unable to say."

    assert asyncio.run(askwords.ensure(CANT, "", model=stubborn)) == CANT


def test_a_genuine_no_option_failure_comes_through_as_one_plain_line():
    calls = []

    async def model(system, prompt):
        calls.append(prompt)
        return "The file was deleted."

    plain_line = "The Mac is offline, so nothing was read."
    assert asyncio.run(askwords.ensure(plain_line, "", model=model)) == plain_line and not calls
    # Same failure said as an inability: rewritten to the one plain line.
    assert asyncio.run(askwords.ensure("I can't open the file, it was deleted.", "", model=model)) == \
        "The file was deleted."


def test_every_run_prompt_carries_the_rule():
    assert askwords.RULE in replystyle.RULE
    for prompt in (executor.EXECUTOR_SYSTEM, executor.EXECUTOR_SYSTEM_OUTCOMES, executor.SCHEDULE_RUN_ENDINGS):
        assert "WHEN YOU NEED SOMETHING FROM HIM" in prompt


def test_send_message_to_the_owner_goes_back_to_the_run_to_rewrite(monkeypatch):
    sent = []

    async def fake_send(target, text, mode, meta, **kw):
        sent.append(text)
        return {"id": "x"}

    store = types.SimpleNamespace(add_message=lambda *a, **k: None, task_event=lambda *a, **k: None,
                                  responses_to=lambda _id: [])
    mgr = types.SimpleNamespace(send=fake_send, store=store, _outbox_enabled=lambda: False)
    req = types.SimpleNamespace(id=9001, status={}, schedule_id=None, inbound_id=3, chat_id="owner", task_id=None)
    dest = {"target": "tg:42", "mode": "telegram", "meta": {"telegram_chat_id": "42"}, "record": "owner",
            "who": "Aaron", "owner": True, "requester": True}
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    monkeypatch.setattr(outcomes, "resolve", lambda *a, **k: dest)
    monkeypatch.setattr(outcomes, "_task_id", lambda *a: None)
    from inkbox_claude.gate import ownerroute
    monkeypatch.setattr(ownerroute, "targets", lambda m: {})
    askwords._REFUSED.clear()
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": CANT}, mgr, req))
    assert out.startswith("Not sent") and "ask_aaron" in out and not sent
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": ASK}, mgr, req))
    assert out.startswith("Sent") and sent == [ASK]


def test_ask_wording_is_checked_and_the_limit_no_longer_blocks_an_ask():
    q = "I can't draft this without knowing who is recording."
    assert askwords.refusal(askwords.found(q)).startswith("Not sent")
    assert askwords.found("Who is recording tomorrow?") == []
    import inspect
    src = inspect.getsource(permhook)
    assert "outcomes.ASK_LIMIT" not in src.split("if name == outcomes.ASK_TOOL:")[1].split("if name ==")[0]


def test_answer_buttons_for_knowable_options():
    rows = askcard.option_rows(7, ["Tyler", "Sean", "Mark", "Pete", "Extra"])
    assert [b["text"] for r in rows for b in r] == ["Tyler", "Sean", "Mark", "Pete"]
    assert rows[0][0]["callback_data"] == "ask:7:o0"
    assert askcard.parse_data("ask:7:o3") == (7, "o3")
    text, markup = askcard.deliverable(ASK, 7, "telegram", answer=True, options=["Tyler", "Sean"])
    assert [b["text"] for b in markup[0]] == ["Tyler", "Sean"]
    assert all(b["callback_data"] not in ("ask:7:yes", "ask:7:no") for r in markup for b in r)
    req = types.SimpleNamespace(status={"ask": {"question": "q", "kind": "input", "options": ["Tyler", "", "Sean"]}})
    assert askcard.options_of(req) == ["Tyler", "Sean"]
    assert askcard.options_of(types.SimpleNamespace(status={})) == []


def test_tapping_an_answer_button_answers_the_ask(monkeypatch):
    from inkbox_claude import telegram
    said, edits, decided = [], [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append(text)

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    req = types.SimpleNamespace(id=7, state="pending", status={"ask": {"kind": "input", "options": ["Tyler", "Sean"]}})
    row = {"id": 3, "meta_json": '{"ask_request_id": 7}', "text": ASK}

    async def decide(rid, decision, **kw):
        decided.append((rid, decision, kw.get("note")))
        return {"ok": True}

    store = types.SimpleNamespace(outbox_by_provider_id=lambda pid: row, get_request=lambda rid: req,
                                  newest_card=lambda rid: row)
    mgr = types.SimpleNamespace(approver_telegram_id="42", store=store, decide_request=decide)
    tap = {"id": "t", "from_id": "42", "chat_id": "42", "chat_type": "private", "message_id": "7",
           "data": "ask:7:o1", "text": ASK}
    out = asyncio.run(askcard.tap(mgr, tap))
    assert out["result"] == "answered" and decided == [(7, "answer", "Sean")]
    assert edits and edits[-1].endswith("Sean")


def test_the_exact_case_reaches_aaron_as_the_one_question(tmp_path, monkeypatch):
    """Aaron's request ends with the run's closing text: it goes out rewritten, and the run's own
    wording ("I can't ... without ...") never reaches him."""
    from test_gate import make_manager, approver_meta
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    prompts = []

    async def model(system, prompt):
        prompts.append(prompt)
        return ASK

    monkeypatch.setattr(askwords, "_model", model)
    m, sent = make_manager(tmp_path)
    m.executor.result = {"ok": True, "summary": CANT, "tool_calls": [], "raw": CANT + "\nSTATUS: OK",
                         "engine": "claude:sonnet"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Podcast reply",
                                 request=RouterRequest(prompt="reply to Tyler", scopes=["tamid_drive_read"],
                                                       summary="Podcast reply"))

    async def go():
        await m.get("aaron").handle_inbound(ASKED_FOR, "imessage", approver_meta())
        await asyncio.sleep(0.2)
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert any(t == "Judea and Samaria Podcast. Who is recording tomorrow?" for t in outbound), outbound
    assert not any("can't" in t or "Aaron" in t or "asked twice" in t for t in outbound)
    assert prompts and "Judea and Samaria Podcast" in prompts[0]
