"""A reply to the owner is never cut and never carries a button with no context (2026-12-15).

A short reply ending in "Anything you want me to push, reschedule, or cover ...?" reached him as
"Sorry to hear that. / • Rest up. / Anything you" under two buttons, "Push, reschedule, or" and "Not now": the
closing sentence was cut where the trigger words began, and its tail became a button label cut at 22 characters.
The sentences below are invented; they have the same shape."""
import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import blob, replystyle
from test_group_plain_talk import _manager, OWNER_TG

VAGUE = "Glad that is sorted. Rest up. Anything you want me to move, cancel, or draft for you tomorrow?"
QUESTION = "Anything you want me to move, cancel, or draft for you tomorrow?"


def _labels(meta):
    return [b["text"] for row in meta.get("telegram_buttons") or [] for b in row]


def test_the_live_shape_keeps_its_whole_closing_question_and_has_no_buttons():
    shaped = blob.restructure(VAGUE)          # what the send path hands on: lead line, bullet, question
    assert shaped.endswith(QUESTION)
    text, meta = replystyle.prepare(shaped, "telegram", {})
    assert replystyle.plain(text).endswith(QUESTION)
    assert not meta.get("telegram_buttons") and not meta.get("reply_action")
    assert replystyle.offer(shaped) == (shaped, "")


def test_the_quick_reply_path_sends_the_whole_question_and_no_buttons(tmp_path):
    m, sent = _manager(tmp_path, "")
    private = m.get("tg:" + OWNER_TG)
    private.mode = "telegram"
    private.reply_meta = {"telegram_user_id": OWNER_TG, "telegram_chat_id": OWNER_TG,
                          "sender": "telegram:" + OWNER_TG, "conversation_kind": "direct"}
    asyncio.run(private.send_to_sender(VAGUE, role="answer"))
    row = [s for s in sent if s[0] == private.chat_id][-1]
    assert telegram.visible(row[1]).endswith(QUESTION)
    assert not (row[3] or {}).get("telegram_buttons")


@pytest.mark.parametrize("closing", [
    "Anything you want me to push, reschedule, or cover tonight?",
    "Is there something you want me to send?",
    "Want me to check anything?",
    "Want me to move the call, or the whole afternoon?",
    "Want me to move the call, cancel it, or draft a note?",
])
def test_a_vague_or_many_way_question_is_not_an_offer(closing):
    for reply in ("Sorry about that.\n\n" + closing, "Sorry about that. Rest up. " + closing):
        shaped = blob.restructure(reply)
        text, meta = replystyle.prepare(shaped, "telegram", {})
        assert replystyle.plain(text).endswith(closing)
        assert not meta.get("telegram_buttons")


@pytest.mark.parametrize("closing,label", [
    ("Want me to push tonight's meetings?", "Push tonight's meetings"),
    ("Do you want me to push tonight's meetings?", "Push tonight's meetings"),
    ("Say the word and I'll push tonight's meetings.", "Push tonight's meetings"),
    ("Shall I send Dana the signed copy?", "Send Dana the signed copy"),
])
def test_a_concrete_offer_is_a_whole_label_and_a_line_that_says_what_it_does(closing, label):
    text, meta = replystyle.prepare("Sorry to hear that.\n\n" + closing, "telegram", {})
    assert _labels(meta) == [label, "Not now"]
    shown = replystyle.plain(text)
    assert shown.startswith("Sorry to hear that.")
    assert ("I can " + label[0].lower() + label[1:] + ".") in shown      # the line above the buttons
    assert "Say the word" not in shown and "Want me" not in shown        # the offer sentence is gone whole
    assert meta["reply_action"] == label


def test_no_label_is_a_cut_phrase():
    for reply in ("Done.\n\nWant me to push tonight's meetings to tomorrow morning and tell everyone?",
                  "Done.\n\nWant me to push the review for the Monday meeting with the whole team?",
                  "Done.\n\nWant me to send it to?"):
        text, meta = replystyle.prepare(reply, "telegram", {})
        assert not meta.get("telegram_buttons")
        assert replystyle.plain(text) == replystyle.plain(reply)         # the sentence stays, whole
    assert replystyle.offer_label("push, reschedule, or cover for you tonight") == ""
    assert replystyle.offer_label("send the signed copy to") == ""
    assert replystyle.offer_label("push tonight's meetings") == "Push tonight's meetings"
    # Whatever label is made is a whole action of the action's own words.
    for action in ("restart the backend fix", "send Dana the signed copy", "open the weekly report"):
        label = replystyle.offer_label(action)
        assert label.lower() == action.lower() and len(label) <= replystyle.OFFER_LABEL_MAX


def test_an_action_with_no_object_has_no_button_unless_words_above_say_what_it_is():
    text, meta = replystyle.prepare("Want me to start it?", "telegram", {})
    assert replystyle.plain(text) == "Want me to start it?" and not meta.get("telegram_buttons")
    text, meta = replystyle.prepare("The spec is ready. Want me to start it?", "telegram", {})
    assert replystyle.plain(text).endswith("I can start it.") and _labels(meta) == ["Start it", "Not now"]


def test_the_sentence_before_an_offer_is_never_cut_by_it():
    for before in ("Hey!", "It is built.", "Backend fix is live. Docs are not."):
        text, action = replystyle.offer(before + " Want me to open the weekly report?")
        assert text.startswith(before) and action == "Open the weekly report"
    # The trigger words in the middle of a sentence are not an offer: nothing is cut off the sentence.
    text, action = replystyle.offer("Is there anything else you want me to open the report for?")
    assert (text, action) == ("Is there anything else you want me to open the report for?", "")
    text, action = replystyle.offer("Dana asked if you want me to open the weekly report")
    assert (text, action) == ("Dana asked if you want me to open the weekly report", "")


def test_a_choice_list_keeps_its_question_and_gets_whole_labels_or_none():
    text, meta = replystyle.prepare("Where to next: open it, check its status, or the report build?", "telegram", {})
    assert replystyle.plain(text).startswith("Where to next:")
    assert _labels(meta) == ["Open it", "Check its status", "The report build"]
    text, meta = replystyle.prepare("Next: open the full weekly report with every attachment included, or skip it.",
                                    "telegram", {})
    assert not meta.get("telegram_buttons")


def test_a_long_whole_label_gets_a_row_of_its_own():
    _, meta = replystyle.prepare("Done.\n\nWant me to restart the backend fix?", "telegram", {})
    assert _labels(meta) == ["Restart the backend fix", "Not now"]
    assert [len(row) for row in meta["telegram_buttons"]] == [1, 1]
    _, meta = replystyle.prepare("Done.\n\nWant me to restart it now?", "telegram", {})
    assert [len(row) for row in meta["telegram_buttons"]] == [2]


def test_a_card_that_has_its_own_buttons_still_loses_only_its_offer_sentence():
    buttons = [[{"text": "Start", "callback_data": "ask:1:o0"}]]
    text, meta = replystyle.prepare("Ready.\n\nWant me to start it?", "telegram", {"telegram_buttons": buttons})
    assert text == "Ready." and meta["telegram_buttons"] == buttons
    text, meta = replystyle.prepare("Ready. Anything you want me to push, move, or cover?", "telegram",
                                    {"telegram_buttons": buttons})
    assert "Anything you want me to push, move, or cover?" in text
