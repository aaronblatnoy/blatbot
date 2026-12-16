"""The card contract (gate/cardcontract.py): every card is data rendered by one renderer, and the only way out
(telegram.py) lets a card go only in a shape that meets the owner's layouts.

A (2026-12-10), a send or ask: <b>icon destination</b> / the exact words, about 200 characters at rest / 📎 the
file / one italic ↩ line of the asking words. No blockquote, no "Why:", no labels, no "from your", no raw ids,
nothing twice, at most three buttons at rest, More swaps in the same layout whole, Hide swaps back.
B (2026-12-15), an approval: title / I would: / one line per thing / the trigger / Run, Skip, More.
C, a proof: the words, On Approve, one row Approve, Disapprove, Comment.

Invented people, chats and files only; no model is called and nothing reaches Telegram (the stand-in records it).
"""
import asyncio
import logging

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardcontract as cc
from tests import cardcases


def html(text):
    return telegram.to_html(text)


def lines_of(text):
    return [ln for ln in telegram.visible(text).split("\n") if ln.strip()]


@pytest.fixture(autouse=True)
def _fresh_health():
    cc.reset_health()
    yield
    cc.reset_health()


# ---------------------------------------------------------------------------------------------
# the card he was sent on 2026-12-15, through the real held-send path
# ---------------------------------------------------------------------------------------------

CLIP_CAPTION = "Sunrise from the north ridge, all three of us at the top."
REPLY_BLOCK = ("--- THE MESSAGE THIS REPLIES TO: Blatbot (@example_bot, a bot), Tue 21:51 ---\n(a clip)\n"
               + CLIP_CAPTION + "\n--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\n")


def _forward_card(tmp_path, monkeypatch):
    m, sent = cardcases.owner_manager(tmp_path, monkeypatch)
    req = cardcases.held(m, REPLY_BLOCK + "send this video to Weekend Hikers", "mcp__host__telegram_send",
                         {"chat": "Weekend Hikers", "text": CLIP_CAPTION, "file_path": "/tmp/ridge-sunrise.mp4"})
    _, text, _, meta = [s for s in sent if (s[3] or {}).get("ask_request_id") == req.id][-1]
    return m, req, text, meta


def test_a_forwarded_clip_is_a_layout_a_card(tmp_path, monkeypatch):
    """The send card he called the card they worked weeks to fix, sent the way it went: header 💬 and the chat,
    the clip's own words exactly, one 📎 line, one trigger line with his asking words; the replied-to message is
    not quoted (it is the thing being sent), no "Telegram" word, no "From ...:" prefix, three buttons at rest."""
    m, req, text, meta = _forward_card(tmp_path, monkeypatch)
    shown = html(text)
    rows = lines_of(text)
    assert shown.startswith("<b>💬 Weekend Hikers</b>\n")
    assert rows[1] == CLIP_CAPTION
    assert rows[2] == "📎 ridge-sunrise.mp4"
    assert rows[3].startswith("↩ send this video to Weekend Hikers")
    assert len(rows) == 4
    assert "<i>↩ send this video to Weekend Hikers" in shown and shown.count("<i>") == 1
    assert "<blockquote" not in shown and "Telegram" not in telegram.visible(text)
    assert telegram.visible(text).count(CLIP_CAPTION) == 1 and "From " not in telegram.visible(text)
    labels = [b["text"] for row in meta["telegram_buttons"] for b in row]
    assert labels == ["Send", "Skip", "More"]
    # The card travels as data on the Outbox row, and the gate finds nothing wrong with it.
    assert meta["card"]["kind"] == cc.SEND
    assert cc.check(text, meta["telegram_buttons"], meta["card"]) == []


def test_more_swaps_in_the_same_layout_whole_and_hide_swaps_back(tmp_path, monkeypatch):
    m, req, text, meta = _forward_card(tmp_path, monkeypatch)
    card = cc.Card.from_dict(meta["card"])
    opened = cc.render(card, opened=True)
    assert lines_of(opened.text)[:3] == lines_of(text)[:3]
    labels = [b["text"] for row in opened.keyboard for b in row]
    assert labels[:3] == ["Send", "Skip", "Hide"] and "Edit" in labels[3:]
    assert [b["callback_data"] for row in opened.keyboard for b in row][2] == f"ask:{req.id}:less"
    assert cc.validate(opened) == []
    folded = cc.render(card)
    assert folded.text == text


# ---------------------------------------------------------------------------------------------
# the renderer: each kind's layout and limits
# ---------------------------------------------------------------------------------------------

def _send(**kw):
    base = dict(header="Weekend Hikers", icon="💬", body="See you at the trailhead at 7.",
                trigger="↩ tell the hikers when we meet · 5:40 PM",
                buttons=[cc.Button("Send", "ask:7:yes"), cc.Button("Skip", "ask:7:no"),
                         cc.Button("Edit", "ask:7:edit", more=True), cc.Button("Always allow", "ask:7:always", more=True)],
                toggle=("ask:7:more", "ask:7:less"))
    base.update(kw)
    return cc.Card(cc.SEND, **base)


def test_a_long_draft_is_cut_at_rest_and_whole_behind_more():
    words = " ".join(f"word{i}" for i in range(120))
    r = cc.render(_send(body=words))
    body = lines_of(r.text)[1]
    assert len(body) <= cc.BODY_REST + 1 and body.endswith("…")
    opened = cc.render(_send(body=words), opened=True)
    assert words in telegram.visible(opened.text)
    assert cc.validate(r) == [] and cc.validate(opened) == []


def test_at_most_three_buttons_at_rest():
    many = [cc.Button(f"Choice {i}", f"ask:7:o{i}") for i in range(5)]
    card = cc.Card(cc.QUESTION, header="Which trail?", buttons=many, toggle=("ask:7:more", "ask:7:less"))
    r = cc.render(card)
    assert [b["text"] for row in r.keyboard for b in row] == ["Choice 0", "Choice 1", "More"]
    opened = cc.render(card, opened=True)
    assert sorted(b["text"] for row in opened.keyboard for b in row) == sorted(
        ["Choice 0", "Choice 1", "Hide", "Choice 2", "Choice 3", "Choice 4"])


def test_no_more_when_it_opens_nothing():
    card = cc.Card(cc.SEND, header="Sam Rivera", icon="💬", body="Running late.", trigger="↩ text Sam · 5:40 PM",
                   buttons=[cc.Button("Send", "ask:7:yes"), cc.Button("Skip", "ask:7:no"),
                            cc.Button("Edit", "ask:7:edit", more=True)])
    r = cc.render(card)
    assert [b["text"] for row in r.keyboard for b in row] == ["Send", "Skip", "Edit"] and not r.more


def test_an_approval_card_is_layout_b():
    card = cc.Card(cc.APPROVAL, header="Update deal on Example Crm — Harbor renewal", would=True,
                   lines=["mark the Harbor renewal deal as won"], trigger="↩ mark the harbor deal won · 5:40 PM",
                   buttons=[cc.Button("Update", "ask:7:yes"), cc.Button("Skip", "ask:7:no")])
    r = cc.render(card)
    assert lines_of(r.text) == ["Update deal on Example Crm — Harbor renewal", "I would:",
                                "mark the Harbor renewal deal as won", "↩ mark the harbor deal won · 5:40 PM"]
    assert cc.validate(r) == []


def test_a_title_that_says_its_task_again_is_caught_and_keeps_its_name():
    card = cc.Card(cc.APPROVAL, header="Access for Sam Rivera — look up and manage the club calendar", would=True,
                   lines=["look up and manage the club calendar"], trigger="↩ Sam Rivera: when do we meet? · 5:40 PM",
                   buttons=[cc.Button("Allow", "ask:7:yes"), cc.Button("Skip", "ask:7:no")])
    assert any(p.startswith("said twice: header and line 1") for p in cc.validate(cc.render(card)))
    fixed = cc.repair(card)
    assert fixed.header == "Access for Sam Rivera" and fixed.lines == ["look up and manage the club calendar"]
    assert cc.validate(cc.render(fixed)) == []


def test_a_proof_card_is_layout_c():
    card = cc.Card(cc.PROOF, text="The trail map page\n\nOn Approve: merge it", buttons=[
        cc.Button("Approve", "tick:ab12:a"), cc.Button("Disapprove", "tick:ab12:d"), cc.Button("Comment", "tick:ab12:c")])
    r = cc.render(card)
    assert [[b["text"] for b in row] for row in r.keyboard] == [["Approve", "Disapprove", "Comment"]]
    assert cc.validate(r) == []
    stray = card.copy(buttons=card.buttons + [cc.Button("Merge now", "tick:ab12:m")])
    assert any("does not have" in p for p in cc.validate(cc.render(stray, opened=True)))


# ---------------------------------------------------------------------------------------------
# the validator: each rule the owner set
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("change,rule", [
    (dict(icon=""), "header without its icon"),
    (dict(header="Telegram Weekend Hikers"), "a channel word where the icon belongs"),
    (dict(trigger=""), "trigger lines: 0 (exactly 1)"),
    (dict(lines=["Why: they asked for it tonight"]), "a label line"),
    (dict(lines=["from your Telegram"]), '"from your ..."'),
    (dict(header="Weekend Hikers #12"), "a raw id"),
    (dict(trigger="↩ Weekend Hikers: send it · 5:40 PM"), "the trigger names the header's own destination"),
    (dict(body="See you at the trailhead at seven tonight.",
          trigger="↩ See you at the trailhead at seven tonight. · 5:40 PM"), "the trigger quotes the body"),
])
def test_the_validator_catches_each_rule(change, rule):
    assert any(p.startswith(rule) for p in cc.validate(cc.render(_send(**change)))), rule


def test_a_blockquote_is_never_a_card():
    r = cc.render(_send())
    r.text = r.text.replace(telegram.visible(r.text).split("\n")[1],
                            telegram.BLOCK[0] + "See you at the trailhead at 7." + telegram.BLOCK[1])
    assert "a blockquote" in cc.validate(r)


# ---------------------------------------------------------------------------------------------
# the gate at the only way out
# ---------------------------------------------------------------------------------------------

def _stand_in(monkeypatch):
    calls = []

    async def call(method, payload, timeout=20.0):
        calls.append((method, payload))
        return {"message_id": 41}
    monkeypatch.setattr(telegram, "_call", call)
    return calls


def test_buttons_without_card_data_go_as_the_minimal_card_and_are_counted(monkeypatch, caplog):
    calls = _stand_in(monkeypatch)
    rows = [[{"text": x, "callback_data": f"ask:7:{x.lower()}"} for x in ("Send", "Skip", "Edit", "Always", "Hide")]]
    with caplog.at_level(logging.ERROR, logger="inkbox_claude.gate.cardcontract"):
        asyncio.run(telegram.send_message("777", "Telegram Weekend Hikers\n\nFrom Robin: hi", buttons=rows))
    sent = calls[-1][1]
    assert len([b for row in sent["reply_markup"]["inline_keyboard"] for b in row]) == 3
    assert "bypassed the card contract" in caplog.text and "test_card_contract" in caplog.text
    assert cc.health()["bypassed"] == 1 and cc.health()["last"][-1]["path"].startswith("test_card_contract")


def test_a_card_changed_after_rendering_is_rebuilt_from_its_data(monkeypatch, caplog):
    calls = _stand_in(monkeypatch)
    card = _send()
    r = cc.render(card)
    with caplog.at_level(logging.ERROR, logger="inkbox_claude.gate.cardcontract"):
        asyncio.run(telegram.send_message("777", r.text + "\n\nWhy: because", buttons=r.keyboard, card=card))
    assert "Why:" not in calls[-1][1]["text"] and cc.health()["rebuilt"] == 1


def test_a_card_whose_data_breaks_the_contract_is_repaired_before_it_goes(monkeypatch):
    calls = _stand_in(monkeypatch)
    card = _send(header="Telegram Weekend Hikers #12", trigger="")
    asyncio.run(telegram.send_message("777", "", card=card))
    shown = calls[-1][1]["text"]
    assert shown.startswith("<b>💬 Weekend Hikers</b>") and shown.count("<i>↩") == 1
    assert cc.health()["repaired"] == 1


def test_edits_pass_the_same_gate(monkeypatch):
    calls = _stand_in(monkeypatch)
    card = _send()
    opened = cc.render(card, opened=True)
    asyncio.run(telegram.edit_message("777", "41", opened.text, buttons=opened.keyboard, card=card, opened=True))
    assert calls[-1][0] == "editMessageText" and cc.health()["rebuilt"] == 0
    asyncio.run(telegram.edit_message("777", "41", "<b>x</b>" + telegram.BOLD[0] + "y" + telegram.BOLD[1],
                                      buttons=[[{"text": "Go", "callback_data": "x"}]]))
    assert cc.health()["bypassed"] == 1


def test_a_plain_message_passes_unchanged(monkeypatch):
    calls = _stand_in(monkeypatch)
    asyncio.run(telegram.send_message("777", "Done: the map is up."))
    assert calls[-1][1]["text"] == "Done: the map is up." and cc.health()["checked"] == 0


# ---------------------------------------------------------------------------------------------
# the outcome of a tap is the same card with what happened under it
# ---------------------------------------------------------------------------------------------

def test_an_outcome_keeps_the_card_and_drops_its_buttons(tmp_path, monkeypatch):
    m, req, text, meta = _forward_card(tmp_path, monkeypatch)
    card = askcard.settled_card(None, "Sent.", meta=meta)
    r = cc.render(card)
    assert lines_of(r.text)[:2] == lines_of(text)[:2] and lines_of(r.text)[-1] == "Sent."
    assert r.keyboard == [] and cc.validate(r) == []
