"""Asks answered like a poll (the owner's rule, 2026-12-04).

Permission asks on iMessage read like polls and never show a chat's id. An ask shows who, the group,
their words and one line of what would happen; a tapback or an inline reply on it answers it;
a bare yes/no with several open asks is asked back by name. Since 2026-12-07, until Inkbox ships
polls, every ask ends with its "#N yes / no" line again; the
tapback and inline-reply answers stay. No network.
"""

from __future__ import annotations

import pytest
import asyncio
import itertools
import re
from types import SimpleNamespace

from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import ownertext
from inkbox_claude.gate.router import RouterOutput

from test_gate import APPROVER_CONV, FakeExecutor, FakeRouter, approver_meta
from tests.quiet import until_quiet

GROUP_MSG = (
    "[inkbox:group_imessage conversation_id=90321a75-0000-4000-8000-000000000001 from=+15595550100 "
    "participants=+13475550101,+14075550102,+15595550100 reply_mode=conversation_id | "
    "contact_id=9a8b0000-0000-4000-8000-000000000002 contact_phones=['+15595550100']]\n"
    "Group iMessage response policy: you receive every message in this group so you can track context.\n"
    "Reply only when the latest message clearly addresses this Inkbox agent, asks it to act, or a visible "
    "answer would be expected from the agent.\n"
    "Treat ordinary group chatter as context only.\n"
    "If no visible reply is warranted, return exactly [SILENT].\n"
    "Check ur shared with me folder"
)
BANNED = re.compile(r"\[inkbox:|response policy|\[SILENT\]|conversation_id|contact_id|"
                    r"[0-9a-f]{8}-[0-9a-f]{4}-|\bvia imessage\b|lakeside_drive_read|crew_brain_read", re.I)


def make_manager(tmp_path):
    sent = []
    ids = itertools.count(1)

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))
        return {"id": f"msg-{next(ids)}"}

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV, approver_phone="+15550100001")
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.router = FakeRouter()
    m.router.next = RouterOutput(reply=None, request=None)
    m.executor = FakeExecutor()
    return m, sent


def pending_ask(m, *, name="Sam Lee", chat="imessage:group-1", original=GROUP_MSG, sender="+15595550100",
                scopes=("lakeside_drive_read",), state="pending", summary=None):
    return m.store.create_request(
        chat_id=chat, sender=sender, sender_name=name, mode="imessage", subject="",
        original_message=original, summary=summary or original, scopes=list(scopes), prompt=f"do it for {name}",
        state=state, task_id=m.store.create_task(f"task for {name}")["id"])


def provider_id_of(m, req_id):
    rows = m.store._db.execute("SELECT meta_json, provider_message_id FROM outbox ORDER BY id").fetchall()
    for r in rows:
        if f'"ask_request_id": {req_id}' in (r["meta_json"] or ""):
            return r["provider_message_id"]
    return None


async def robin(m, text, **extra):
    await m.get("robin").handle_inbound(text, "imessage", {**approver_meta(), **extra})
    await until_quiet()


def test_the_ask_is_who_where_their_words_and_one_line(tmp_path):
    m, sent = make_manager(tmp_path)
    person = m.store.create_person(display="Desmond Pruitt")
    m.store.add_contact(person["id"], "phone", "+15595550100")
    req = pending_ask(m, name="")
    text = m.format_request(req)
    assert text == ("Desmond Pruitt, iMessage group\n\nNext: Do what they ask and answer them.\n\n"
                    + ownertext.DETAIL + "“Check ur shared with me folder”")
    assert not re.search(r"(?m)^#\d+ yes", text)
    assert not BANNED.search(text)


def test_a_phone_number_only_when_no_name_is_known_and_his_own_words_read_you(tmp_path):
    m, _ = make_manager(tmp_path)
    stranger = pending_ask(m, name="")
    assert m.format_request(stranger).startswith("+15595550100, iMessage group\n\n")
    own = pending_ask(m, name="Robin Vale", sender="+15550100001",
                      original=GROUP_MSG.replace("Check ur shared with me folder", "find dinner nearby"))
    own_text = m.format_request(own)
    assert own_text.startswith("You, iMessage group\n\nNext: Do what you asked.\n\n")
    assert ownertext.DETAIL + "“find dinner nearby”" in own_text


def test_scrub_takes_markers_policy_and_ids_out_anywhere():
    assert ownertext.scrub(GROUP_MSG) == "Check ur shared with me folder"
    cut = GROUP_MSG[:150]
    assert ownertext.scrub(cut) == ""
    assert ownertext.scrub("see 90321a75-0000-4000-8000-000000000001 now") == "see now"


def test_a_thumbs_up_tapback_on_the_ask_runs_it(tmp_path):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m)
    asyncio.run(m.send_approval_text(req))
    pid = provider_id_of(m, req.id)
    assert pid, "the iMessage id is kept on the outbox row"
    asyncio.run(robin(m, "[inkbox:imessage_reaction from=+15550100001 reaction=like]",
                      reaction="like", reply_to_id=pid))
    assert m.executor.ran == [req.id]


def test_a_heart_custom_thumbs_down_and_a_question_mark(tmp_path):
    m, sent = make_manager(tmp_path)
    yes_req, no_req, q_req = pending_ask(m, name="A"), pending_ask(m, name="B", chat="c2"), pending_ask(m, name="C", chat="c3")
    for r in (yes_req, no_req, q_req):
        asyncio.run(m.send_approval_text(r))
    asyncio.run(robin(m, "[inkbox:imessage_reaction]", reaction="love", reply_to_id=provider_id_of(m, yes_req.id)))
    asyncio.run(robin(m, "[inkbox:imessage_reaction]", reaction="custom:\U0001F44E",
                      reply_to_id=provider_id_of(m, no_req.id)))
    asyncio.run(robin(m, "[inkbox:imessage_reaction]", reaction="question", reply_to_id=provider_id_of(m, q_req.id)))
    assert m.executor.ran == [yes_req.id]
    assert m.store.get_request(no_req.id).state == "rejected"
    assert m.store.get_request(q_req.id).state == "pending", "a question mark is not an answer"
    said = [t for _, t, _, _ in sent if t.startswith("Dropped")]
    assert said == ["Dropped B's “Check ur shared with me folder”. Nothing was done."]


def test_an_inline_reply_answers_the_ask_it_is_on(tmp_path):
    m, sent = make_manager(tmp_path)
    first, second = pending_ask(m, name="A"), pending_ask(m, name="B", chat="c2")
    asyncio.run(m.send_approval_text(first))
    asyncio.run(m.send_approval_text(second))
    asyncio.run(robin(m, "no", reply_to_message_id=provider_id_of(m, first.id)))
    assert m.store.get_request(first.id).state == "rejected"
    assert m.store.get_request(second.id).state == "pending"
    asyncio.run(robin(m, "edit: only the shared folder", reply_to_message_id=provider_id_of(m, second.id)))
    revised = m.store.get_request(second.id)
    assert revised.revision == 1 and revised.prompt.endswith("only the shared folder")
    assert sent[-1][1].startswith("Answer B, revised — Check ur shared with me") and "With your change" in sent[-1][1]
    assert "With your change: only the shared folder" in sent[-1][1]
    assert '↩ B in iMessage group: Check ur shared with me folder' in sent[-1][1]


def test_a_tapback_on_an_answered_ask_says_its_state_once_and_changes_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m)
    asyncio.run(m.send_approval_text(req))
    pid = provider_id_of(m, req.id)
    asyncio.run(robin(m, "x", reaction="dislike", reply_to_id=pid))
    asyncio.run(robin(m, "x", reaction="dislike", reply_to_id=pid))
    assert m.store.get_request(req.id).state == "rejected"
    assert sent[-1][1] == "Sam Lee's “Check ur shared with me folder” was already dropped."
    assert not any(BANNED.search(t) for _, t, _, _ in sent)


def test_bare_yes_with_two_open_asks_is_asked_back_by_name_and_a_name_answers(tmp_path):
    m, sent = make_manager(tmp_path)
    sam = pending_ask(m, name="Sam Lee", original="Check ur shared with me folder")
    pat = pending_ask(m, name="Pat Kim", chat="c2", original="send me the deck")
    sent.clear()
    asyncio.run(robin(m, "yes"))
    assert m.executor.ran == []
    assert sent[-1][1] == "Nothing waiting here.", "Unasked requests from other chats never enter bare-yes disambiguation"
    asyncio.run(m.send_approval_text(pat))
    asyncio.run(robin(m, "yes"))
    assert m.executor.ran == [pat.id] and m.store.get_request(sam.id).state == "pending"


def test_yes_with_a_name_picks_one_of_several(tmp_path):
    m, _ = make_manager(tmp_path)
    sam = pending_ask(m, name="Sam Lee", original="Check ur shared with me folder")
    pending_ask(m, name="Pat Kim", chat="c2", original="send me the deck")
    asyncio.run(robin(m, "yes sam"))
    assert m.executor.ran == [sam.id]


def test_a_typed_handle_still_works_silently(tmp_path):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m)
    pending_ask(m, name="Pat Kim", chat="c2")
    asyncio.run(robin(m, f"#{req.id} yes"))
    assert m.executor.ran == [req.id]


def test_the_next_text_after_a_question_is_its_answer(tmp_path):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m, state="running")
    status = {"ok": False, "ask": {"question": "Which folder?", "kind": "input"},
              "deferred": {"kind": "ask", "id": "call-1", "session_id": "s"}}
    asyncio.run(m.handle_ask(req, status))
    ask = [t for _, t, _, meta in sent if (meta or {}).get("ask_request_id") == req.id][-1]
    assert ask == ("Sam Lee, iMessage group: your answer is needed\n\nWhich folder?\n\n"
                   "“Check ur shared with me folder”")
    assert not re.search(r"(?m)^#\d+ and your answer", ask)
    resumed = []

    async def execute(_req, **kw):
        resumed.append(kw)
    m.execute = execute
    asyncio.run(robin(m, "the Lakeside one"))
    answered = m.store.get_request(req.id)
    assert answered.state == "approved"
    assert answered.status["deferred_decision"]["answer"] == "the Lakeside one"


def test_on_telegram_a_reply_to_the_ask_answers_it(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_conv = ""
    m.approver_telegram_id = "777"
    req = pending_ask(m)
    asyncio.run(m.send_approval_text(req))
    assert sent[-1][2] == "telegram" and sent[-1][3].get("ask_request_id") == req.id
    pid = provider_id_of(m, req.id)
    other = pending_ask(m, name="Pat Kim", chat="c2")

    async def go():
        await m.get("tg:777").handle_inbound("yes", "telegram", {
            "sender": "telegram:777", "telegram_user_id": "777", "telegram_chat_id": "777",
            "conversation_kind": "direct", "reply_to_message_id": pid})
        await until_quiet()
    asyncio.run(go())
    assert m.executor.ran == [req.id] and m.store.get_request(other.id).state == "pending"


def test_telegram_meta_keeps_the_message_a_reply_is_on():
    from inkbox_claude.gateway import InkboxGateway as G
    u = {"chat_id": "777", "from_id": "777", "name": "Robin", "is_group": False,
         "reply_to": {"message_id": "55", "is_bot": True}}
    assert G._telegram_meta(u)["reply_to_message_id"] == "tg:777:55"
    u["reply_to"] = {"message_id": "56", "is_bot": False}
    assert G._telegram_meta(u)["reply_to_message_id"] == "tg:777:56"
    u["message_id"] = "57"
    assert G._telegram_meta(u)["message_id"] == "tg:777:57"


def test_every_kind_of_ask_has_no_number_line(tmp_path):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m)
    asyncio.run(m.send_approval_text(req))
    assert not re.search(r"(?m)^#\d+ yes", sent[-1][1])
    assert not re.search(r"(?m)^#\d+ and your answer", m.ask_question_text(req, "Which folder?"))
    assert not re.search(r"(?m)^#\d+ yes", gm.wording.hold_line("Send it?", req.id))
    assert ownertext.reply_handle(0) == ""


def test_a_run_that_outran_the_live_budget_reads_still_working_not_could_not_finish(tmp_path):
    m, _ = make_manager(tmp_path)
    req = pending_ask(m, name="Robin Vale", sender="+15550100001", original="give a rundown of the project")
    still = gm.wording.still_working_message()
    own = m.result_notice(req, "give a rundown of the project", still, ok=False, own=True)
    assert own.startswith("Still working, all good\n\nAsked: give a rundown of the project")
    assert "Could not finish" not in own and "I'll text you" not in own
    other = m.result_notice(pending_ask(m), "Check ur shared with me folder", still, ok=False)
    assert other.startswith("Still working for Sam Lee, all good")
    failed = m.result_notice(req, "x", "It broke.", ok=False, own=True)
    assert failed == "X didn't go through: hit an error."


def test_a_stop_names_what_already_went_out_never_a_chat_id():
    line = gm.wording.stopped_line(843, ["iMessage to 8a930000-aaaa-4aaa-8aaa-aaaaaaaa0002"])
    assert line == "Stopped. Already sent before the stop: iMessage to someone."


def test_a_session_made_after_a_restart_starts_on_the_threads_own_channel(tmp_path):
    # After a restart, a group's notice still goes out on the group's own channel (2026-12-07).
    m, _ = make_manager(tmp_path)
    meta = {"conversation_id": "10900000-aaaa-4aaa-8aaa-aaaaaaaa0003", "conversation_kind": "group"}
    m.store.set_thread("whatsapp:group-9", "idle", "whatsapp", meta)
    fresh = m.get("whatsapp:group-9")
    assert fresh.mode == "whatsapp" and fresh.reply_meta["conversation_kind"] == "group"
    assert m.get("never-seen").mode == "email"


@pytest.mark.parametrize("owner", [False, True])
def test_plain_run_headline_names_the_work_and_nonowner_requester(tmp_path, owner):
    m, sent = make_manager(tmp_path)
    req = pending_ask(m, name="Luke Ashworth", sender=m.approver_phone if owner else "+15595550100",
                      original="Who has moved the needle most for outbound in the last 2 weeks?",
                      summary="outbound movers, last 2 weeks")
    asyncio.run(m.send_approval_text(req))
    text = sent[-1][1]
    expected = "For you: Outbound movers, last 2 weeks" if owner else "Answer Luke Ashworth — Outbound movers, last 2 weeks"
    assert text.startswith(expected)
    assert "Who has moved the needle most for outbound" in text
    assert len(text) <= 400


def _telegram_owner(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_conv = ""
    m.approver_telegram_id = "777"
    return m, sent


def test_more_on_a_strangers_ask_opens_their_whole_words(tmp_path, monkeypatch):
    """The More button on a plain ask opens the card with the requester's whole message."""
    from unittest.mock import AsyncMock
    from inkbox_claude import telegram
    from inkbox_claude.gate import askcard
    from inkbox_claude.gate import prepare
    m, sent = _telegram_owner(tmp_path)
    # Their long words get a one-sentence summary at rest (a stub model here); the whole is behind More.
    monkeypatch.setattr(prepare, "ask_model", AsyncMock(return_value="Sam Lee asks for the shared folder to be checked."))
    words = "Check ur shared folder. " + "Detail sentence here please. " * 50 + "THE LAST WORDS"
    req = pending_ask(m, original=words)
    asyncio.run(m.send_approval_text(req))
    text, meta = sent[-1][1], sent[-1][3]
    shown = telegram.visible(text)
    assert [b["text"] for row in meta["telegram_buttons"] for b in row] == ["Run", "Skip", "More"]
    # At rest a one-sentence summary of their words (kept on the ask), never a cut piece of them.
    assert "THE LAST WORDS" not in shown and "↩ Sam Lee asks for the shared folder to be checked" in shown
    rows = m.store._db.execute("SELECT id, meta_json FROM outbox ORDER BY id").fetchall()
    row = [r for r in rows if f'"ask_request_id": {req.id}' in (r["meta_json"] or "")][-1]
    m.store.set_outbox_state(row["id"], "sent", provider_message_id="tg:777:91")
    edit = AsyncMock()
    monkeypatch.setattr(telegram, "edit_message", edit)
    monkeypatch.setattr(telegram, "answer_tap", AsyncMock())
    tap = {"id": "t", "data": f"ask:{req.id}:more", "chat_id": "777", "from_id": "777",
           "chat_type": "private", "is_bot": False, "message_id": "91"}
    assert asyncio.run(askcard.tap(m, tap))["result"] == "opened"
    opened = telegram.visible(edit.call_args.args[2])
    assert opened.startswith("Answer Sam Lee — ") and "Next: Do what they ask" in opened
    assert "It would use: read" in opened           # the access, on the opened card only
    assert opened.count("THE LAST WORDS") == 1 and opened.count("Check ur shared folder.") == 1


def test_an_edited_ask_says_revised_and_shows_the_change_at_rest(tmp_path):
    """After his edit the re-sent card is not the old card again: revised, with his change."""
    from inkbox_claude import telegram
    m, sent = _telegram_owner(tmp_path)
    req = pending_ask(m)
    asyncio.run(m.send_approval_text(req))
    before = telegram.visible(sent[-1][1])
    out = asyncio.run(m.decide_request(req.id, "edit", actor="Robin", note="only the shared folder"))
    assert out["ok"]
    after = telegram.visible(sent[-1][1])
    assert after != before and sent[-1][2] == "telegram"
    assert after.startswith("Answer Sam Lee, revised — ")
    assert "With your change: only the shared folder" in after
    assert "Next: Do what they ask" in after and "↩ Sam Lee · iMessage group · " in after and ": Check ur shared with me folder" in after
