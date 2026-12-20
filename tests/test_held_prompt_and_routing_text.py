"""2026-11-18 live defects: the held-message prompt shows names, not ids; titles,
summaries and memory carry only the person's words, never the group marker; the
email-only signature is stripped before a non-email message is stored or sent."""

from __future__ import annotations

import asyncio
import re

import pytest

from inkbox_claude.gate import graphmem, ownertext, wording
from inkbox_claude.gate.manager import HANDOFF_LINE

from test_gate import make_manager

GROUP = "whatsapp:3c5b0000-aaaa-4aaa-8aaa-aaaaaaaa0001"
GROUP_META = {"conversation_kind": "group", "group_title": "Presidents of Lakeside & Entourage",
              "conversation_id": "3c5b0000-aaaa-4aaa-8aaa-aaaaaaaa0001"}
MARKED = (
    "[inkbox:group_whatsapp conversation_id=3c5b0000-aaaa-4aaa-8aaa-aaaaaaaa0001 from=+14075550101 "
    "group='Presidents of Lakeside & Entourage' participants=+12015550102,+14075550101 "
    "reply_mode=conversation_id | contact_id=8a930000-aaaa-4aaa-8aaa-aaaaaaaa0002 contact_phones=['+14075550101']]\n"
    "Group WhatsApp response policy: you receive every message in this group so you can track context.\n"
    "Reply only when the latest message clearly addresses this Inkbox agent, asks it to act, or a visible "
    "answer would be expected from the agent.\n"
    "Treat ordinary group chatter as context only.\n"
    "If no visible reply is warranted, return exactly [SILENT].\n"
    "blatbot change my role from Director of Quant to Director of Attendance Management"
)
WORDS = "blatbot change my role from Director of Quant to Director of Attendance Management"


@pytest.fixture(autouse=True)
def hold_on(monkeypatch):
    monkeypatch.setenv("GATE_HOLD_SENDS_TO_OTHERS", "1")


# -- defect 4: the held prompt -------------------------------------------------------

def test_held_prompt_names_the_recipient_and_shows_no_ids(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("x")
    origin = m.store.create_request(chat_id="c1", sender="a@b.example", sender_name="A", mode="email", subject="",
                                    original_message="m", summary="s", scopes=[], prompt="p", state="running",
                                    task_id=t["id"])
    sent.clear()
    held = asyncio.run(m.hold_message(origin, GROUP, "Jacob is on the Fund track.", "whatsapp",
                                      dict(GROUP_META), chat_id=GROUP))
    prompt = [t for _, t, mode, _ in sent if mode == "imessage"][-1]
    assert prompt.startswith(
        "Message Presidents of Lakeside & Entourage — Jacob is on the Fund track.\n\n"
        "To: Presidents of Lakeside & Entourage\nOn: WhatsApp\n\n"
        "I would send this to Presidents of Lakeside & Entourage. Nothing has been sent yet:\n\nJacob is on the Fund track.")
    assert "↩ A: m" in prompt
    assert not re.search(r"#\d+|Held message from", prompt)
    assert [meta for _, _, mode, meta in sent if mode == "imessage"][-1].get("ask_request_id") == held.id
    assert m.store.get_request(held.id).summary == "Send to Presidents of Lakeside & Entourage"


def test_a_long_held_message_is_whole_on_imessage(tmp_path):
    """No buttons on iMessage, so no More: the exact held message is all there before a yes."""
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("x")
    origin = m.store.create_request(chat_id="c1", sender="a@b.example", sender_name="A", mode="email", subject="",
                                    original_message="m", summary="s", scopes=[], prompt="p", state="running",
                                    task_id=t["id"])
    text = " ".join(f"Line {i} of the update for the group." for i in range(30))
    sent.clear()
    asyncio.run(m.hold_message(origin, GROUP, text, "whatsapp", dict(GROUP_META), chat_id=GROUP))
    prompt = [t for _, t, mode, _ in sent if mode == "imessage"][-1]
    # The message does not fit the headline whole, so the headline goes without it (it is right under).
    assert prompt.startswith("Message Presidents of Lakeside & Entourage\n\n") and "…" not in prompt
    assert text in prompt and "Line 29 of the update for the group." in prompt


def test_recipient_without_a_name_never_shows_a_uuid(tmp_path):
    m, _ = make_manager(tmp_path)
    assert m._recipient_label(GROUP, {"conversation_id": "3c5b0000-aaaa-4aaa-8aaa-aaaaaaaa0001"}) == "someone"
    assert m._recipient_label("whatsapp:+14075550199", {"to": "+14075550199"}) == "+14075550199"
    assert m._recipient_label("x", {"contact": {"name": "Bruno Fairley"}}) == "Bruno Fairley"


# -- defect 5: titles and summaries ----------------------------------------------------

def test_marker_with_bracketed_lists_is_stripped_whole():
    title, _, words = ownertext.split_group_tag(MARKED)
    assert words == WORDS and title == "Presidents of Lakeside & Entourage"
    assert wording.fallback_title_from_message(MARKED) == WORDS


def test_a_task_title_from_a_marked_message_is_only_the_words(tmp_path):
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    m, _ = make_manager(tmp_path)
    s = m.get(GROUP)
    out = RouterOutput(reply=None, task="new", request=RouterRequest(prompt="p", scopes=["web"], summary=MARKED))
    task = m.resolve_task(s, out, message=MARKED)
    assert task["title"] == WORDS


# -- defect 6: memory gets only the words ---------------------------------------------

def test_memory_episode_carries_only_the_words_and_the_group_name():
    body = graphmem.episode(GROUP, "inbound", MARKED, mode="whatsapp", message_id=7, speaker="Robin")
    msg = body["messages"][0]
    assert msg["content"] == WORDS
    assert "4075550101" not in str(body) and "policy" not in msg["content"]
    assert msg["role"] == "Robin"
    assert "Presidents of Lakeside & Entourage" in msg["source_description"]


# -- defect 7: the email-only signature ------------------------------------------------

def test_signature_is_stripped_before_a_whatsapp_message_is_stored_and_sent(tmp_path):
    m, sent = make_manager(tmp_path)
    sent.clear()
    asyncio.run(m.send("whatsapp:+14075550199", HANDOFF_LINE, "whatsapp", {"to": "+14075550199"},
                       chat_id="c-wa", role="answer"))
    expected = "Thanks! I'll confirm that with Robin and get back to you shortly."
    assert [t for chat, t, *_ in sent if chat == "whatsapp:+14075550199"] == [expected]
    stored = [r["text"] for r in m.store.history("c-wa", limit=5) if r["kind"] == "outbound"]
    assert stored == [expected]


def test_email_keeps_the_signature(tmp_path):
    m, sent = make_manager(tmp_path)
    sent.clear()
    asyncio.run(m.send("cand@hvc.example.edu", HANDOFF_LINE, "email", {"to": "cand@hvc.example.edu"}, chat_id="c-mail"))
    assert [t for chat, t, *_ in sent if chat == "cand@hvc.example.edu"] == [HANDOFF_LINE]
