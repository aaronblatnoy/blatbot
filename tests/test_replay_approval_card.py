"""The replay checks that read a card (gate/replay/checks.py), held to the approval layout (2026-12-24): fed the very
card the builder makes for the case they judge, his reply on a clip the assistant sent, "send this video to <a group>".
Every name, caption and chat here is invented. No model, no network."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate.replay import cases, checks, sandbox
from tests import cardcases

from test_replay import card as sent_card
from test_replay import outcome
from test_replyfiles import (OWNER_TG, TG, _generated, clip, decision, group, make_manager, model,  # noqa: F401
                             owner_session, reply_meta, sent_row)
from tests.quiet import until_quiet

CAPTION = ("Tide table on the harbor page: the chat window answers which docks have more than 2 m at 9, then sets North, "
           "3 days and Over 2 m itself, and a follow-up moves the window to 5 days.")
ASK = "send this video to harbor team chat."
# The case as it is written for the suite, with invented names.
CASE = cases.validate({"id": "clip", "events": [1], "expect": [
    {"says": "a send card for the team chat, the clip with its own words, one file, one source line, nothing quoted",
     "check": {"card_layout": {"header": "Harbor Team Chat", "body": "^Tide table on the harbor page: the chat window",
                               "attachment": r"\.mp4", "parts": 4}}},
    {"says": "at most three buttons and More", "check": {"card_buttons_at_most": 3}},
    {"says": "the card is a reply to his message", "check": "card_replies"},
    {"says": "no caption written by the assistant", "check": {"nothing_matches": "From Robin"}}]})
LAYOUT = CASE["expect"][0]["arg"]
B0, B1 = "\ue003", "\ue004"


@pytest.fixture
def sent(tmp_path, _generated, model, monkeypatch):  # noqa: F811
    """What the replay's recorder keeps of the card his reply on the clip brings, from the real forward path."""
    monkeypatch.setenv("ASKS_CHANNEL", "start")
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    m, out = make_manager(tmp_path)
    group(m)
    sent_row(m, "owner", TG, CAPTION, meta={"generated_videos": [str(clip(_generated))]}, pid=f"tg:{OWNER_TG}:530")
    model["answer"] = decision(wants="forward", forward={"to": "harbor team chat", "words": ""},
                               name="Send the tide clip to the team chat", refers_to={"ref": "", "what": "the tide clip"})

    async def go():
        s = owner_session(m)
        await s.handle_inbound(ASK, "telegram", reply_meta(s, f"tg:{OWNER_TG}:530"))
        await until_quiet()
    asyncio.run(go())
    recorder = sandbox.Recorder(owner_target=lambda target, meta: True)
    for target, text, mode, meta in out:
        asyncio.run(recorder.send_fn(target, text, mode, meta))
    return recorder.sent


def _outcome(sent, **kw):  # noqa: F811
    return outcome(message={"body": ASK, "message_id": f"tg:{OWNER_TG}:9001"}, sent=sent, **kw)


def test_the_card_the_builder_makes_for_a_forwarded_clip_passes_the_case(sent):  # noqa: F811
    got = checks.evaluate(CASE, _outcome(sent))
    assert [(g["check"], g["passed"]) for g in got] == [(e["check"], True) for e in CASE["expect"]], got
    text = telegram.visible(next(s for s in sent if s["card"])["text"])
    assert text.startswith("Approval needed: Send a Telegram message to Harbor Team Chat\n\n↩ You · ")
    assert text.endswith(f"I would send\nTo: Harbor Team Chat\nOn: Telegram\n\nMessage:\n{CAPTION}\n\nFile: a1b2c3.mp4")


def test_the_same_card_done_wrong_fails_the_layout(sent):  # noqa: F811
    c = next(s for s in sent if s["card"])
    text = c["text"]
    work = text.index(f"{B0}I would send{B1}")
    source = next(p for p in text.split("\n\n") if telegram.visible(p).startswith("↩"))
    file_line = f"\n\n{B0}File:{B1} a1b2c3.mp4"
    assert file_line in text and CAPTION in text
    wrong = {
        "the old layout": f"{B0}Send Harbor Team Chat{B1}\n\n{CAPTION}\n\n📎 a1b2c3.mp4\n\n↩ {ASK} · 9:53 PM",
        "only the source line": text[:work],
        "a suggested task's header": text.replace("Approval needed: ", "Suggested task: "),
        "another chat": text.replace("Harbor Team Chat", "Lakeside crew"),
        "a caption of its own": text.replace(CAPTION, "Here is the tide clip."),
        "the words without their label": text.replace(f"{B0}Message:{B1}\n{CAPTION}", CAPTION),
        "his instruction as the words": text.replace(CAPTION, ASK),
        "the words said twice": text.replace(ASK, f"{ASK} {CAPTION}"),
        "a quoted message": text.replace(CAPTION, telegram.QUOTE_START + CAPTION + telegram.QUOTE_END),
        "no file": text.replace(file_line, ""),
        "two files": text + file_line,
        "a file with no name": text.replace("a1b2c3.mp4", ".mp4"),
        "the file not labelled": text.replace(file_line, "\n\n📎 a1b2c3.mp4"),
        "no source line": text.replace(source + "\n\n", ""),
        "a second source line": text.replace(source, f"{source}\n\n{source}"),
        "the source line at the foot": text.replace(source + "\n\n", "") + "\n\n" + source,
        "a second block of work": text + "\n\n" + text[work:],
        "a note nobody asked for": text + "\n\n\ue005Note: Nothing has been sent yet.\ue006",
    }
    for name, words in wrong.items():
        assert words != text, name
        ok, why = checks.card_layout(_outcome([{**c, "text": words}]), LAYOUT)
        assert not ok and why, name


def test_several_files_are_each_named_once_in_order(sent):  # noqa: F811
    c = next(s for s in sent if s["card"])
    line = f"{B0}File:{B1} a1b2c3.mp4"
    want = {**LAYOUT, "attachment": [r"^a1b2c3\.mp4$", r"^low tide\.mp4$"], "parts": 5}

    def judged(files):
        return checks.card_layout(_outcome([{**c, "text": c["text"].replace(line, files)}]), want)[0]
    second = f"{B0}File:{B1} low tide.mp4"
    assert judged(f"{line}\n{second}")
    for wrong in (line, second, f"{second}\n{line}", f"{line}\n{second}\n{second}", f"{line}\n{B0}File:{B1} .mp4"):
        assert not judged(wrong), wrong


def test_an_approval_has_three_buttons_and_more_at_rest_and_no_fourth(sent):  # noqa: F811
    c = next(s for s in sent if s["card"])
    assert [b for row in c["buttons"] for b in row] == ["Send", "Edit", "Skip", "More"]
    for buttons, ok in ((["Send", "Edit", "Skip"], True), (["Send", "Edit", "Skip", "Always allow"], False),
                        (["Send", "Draft", "Edit", "Skip", "More"], False)):
        assert checks.card_buttons_at_most(_outcome([{**c, "buttons": [buttons]}]), 3)[0] is ok, buttons
    # More is one of the buttons of any other card.
    assert not checks.card_buttons_at_most(outcome(sent=[sent_card("Which hall?", ["East", "North", "Skip", "More"])]), 3)[0]


def _held(tmp_path, monkeypatch, said, tool, args):
    """An approval as the recorder keeps it, from the builder."""
    m, out = cardcases.owner_manager(tmp_path, monkeypatch)
    req = cardcases.held(m, said, tool, args)
    _, text, _, meta = [s for s in out if (s[3] or {}).get("ask_request_id") == req.id][-1]
    return sent_card(text, [b["text"] for row in meta["telegram_buttons"] for b in row])


def test_a_question_he_wrote_never_makes_an_approval_a_question_with_options(tmp_path, monkeypatch):
    said = "can you put the dock repair on friday at 3?"
    c = _held(tmp_path, monkeypatch, said, "mcp__example-google__manage_event",
              {"action": "create", "summary": "Dock repair", "start_time": "2026-12-28T15:00:00-05:00",
               "end_time": "2026-12-28T16:00:00-05:00"})
    c["buttons"] = [["Create", "Capture proof", "Edit", "Skip"]]           # two buttons that are no answer of his
    o = outcome(message={"body": said}, sent=[c])
    assert "?" in telegram.visible(c["text"]) and not checks.card_question_with_options(o, True)[0]
    # His own words on the card are not something said to him; what the card itself says is.
    assert not checks.sent_matches(o, "can you put")[0] and checks.sent_matches(o, "Event: Dock repair")[0]


def test_an_approval_that_only_gives_his_words_back_is_caught_under_its_labels():
    said = "book the hall for friday"
    names = [{"id": 4, "name": "Is this done", "scopes": ["web"], "new": True}]
    text = (f"{B0}Approval needed: {{action}}{B1}\n\n\ue009\ue005↩ You · Telegram · 3:57 PM\ue006\n\n{B0}Original message{B1}\n"
            f"{B0}From:{B1} You\n{B0}In:{B1} Telegram\n\n{B0}Message:{B1} {said}\n\n{B0}I would run{B1}\n\n{B0}What:{B1} {{what}}")
    for action, what, ok in (("Is this done", said, False), ("Run the step shown below", said, False),
                             ("Reserve the east hall", said, True), ("Is this done", "Reserve the east hall", True)):
        o = outcome(message={"body": said}, requests=names,
                    sent=[sent_card(text.format(action=action, what=what), ["Run", "Skip"])])
        assert checks.no_card_repeating(o, True)[0] is ok, (action, what)
