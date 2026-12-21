"""A run's question about the owner's own request in a group is asked in that group (gate/groupask.py).

The case (2026-12-14): in a Telegram group with one other person and the bot, the owner asked the bot to
schedule announcement and reminder emails around a board meeting. The run asked him which date and time to
lock, with one answer button, and the question went to his private chat instead of the group. His words:
it should have gone to the group chat.

Now the question is posted in the group as a reply to his message, its answers as buttons; only his tap or
his reply answers it; anyone else's tap is refused with one short line shown to that person alone (nothing in
the chat; 2026-12-21) and anyone else's message is their own; a
question that would show the group something from his private reads still goes to him privately; someone
else's request in a group is unchanged. A real manager on a throwaway store; the channel is a recording stub,
so nothing is sent anywhere. Every person, group and id here is made up."""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardtemplates, groupask
from inkbox_claude.gate.router import RouterOutput
from tests.test_owner_channel import IM, OWNER_TG, TG, build
from tests.test_stay_on_channel import _clean_settings  # noqa: F401 - the same settings reset

GROUP_ID = "-100555"
GROUP = f"tg:{GROUP_ID}"
OTHER_TG = "555001"
ASKED = ("@helper schedule an email for the week before announcing the Acme board meeting on "
         "Wednesday January 20, one the morning of, and one two days before reminding")
QUESTION = ("Should I lock Wednesday, January 20 for the Acme board meeting, and what time that evening, "
            "so I can set the announcement and reminder emails around it?")
ANSWER = "Jan 20, 8pm"


def ask_status(question=QUESTION, options=(ANSWER,), reads=(), **private):
    digest = groupask.digest(None, list(reads), resumed=False)
    digest.update(private)
    return {"ok": False, "ask": {"kind": "input", "question": question, "options": list(options)},
            "deferred": {"kind": "ask", "id": "call-7", "session_id": "s", "name": "mcp__host__ask_owner",
                         "input": {"question": question}},
            "summary": "", "raw": "", "tool_calls": ["mcp__host__ask_owner"], groupask.PRIVATE_KEY: digest}


def group_request(m, *, sender=f"telegram:{OWNER_TG}", name="Sam Owner", text=ASKED, said=()):
    m.store.set_thread(GROUP, "idle", mode="telegram", meta={"telegram_chat_id": GROUP_ID,
                                                            "conversation_kind": "group",
                                                            "group_title": "Acme Board"})
    for line in said:
        m.store.add_message(GROUP, "inbound", line, "telegram")
    inbound = m.store.add_message(GROUP, "inbound", text, "telegram")
    m.store.record_inbound_arrival(inbound, arrived_at=1.0, sender=sender, chat_id=GROUP,
                                   source_id=f"{GROUP}:42")
    tid = m.store.create_task("Board emails", [])["id"]
    return m.store.create_request(chat_id=GROUP, sender=sender, sender_name=name, mode="telegram", subject="",
                                  original_message=text, summary="Schedule the board meeting emails",
                                  scopes=[], prompt=f"p {text}", state="running", task_id=tid, inbound_id=inbound)


def asks(channel, rid):
    return [(target, text, mode, meta) for target, text, mode, meta in channel.sent
            if (meta or {}).get("ask_request_id") == rid]


def provider_id(m, rid):
    for r in m.store._db.execute("SELECT meta_json, provider_message_id FROM outbox ORDER BY id").fetchall():
        if f'"ask_request_id": {rid}' in (r["meta_json"] or ""):
            return r["provider_message_id"]
    return None


def group_meta(user, **extra):
    return {"sender": f"telegram:{user}", "telegram_user_id": user, "telegram_chat_id": GROUP_ID, "to": GROUP_ID,
            "conversation_kind": "group", "group_title": "Acme Board", "addressed": True, **extra}


def record_resumes(m):
    resumed = []

    async def execute(req, **kw):
        resumed.append((req.id, kw))
        return ""
    m.execute = execute
    return resumed


def taps(monkeypatch):
    said, edits = [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit(chat, mid, text, buttons=None, html=False):
        edits.append((str(chat), str(mid), text))

    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit)
    return said, edits


# --- tonight's case --------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tonights_question_is_posted_in_the_group_as_a_reply_to_his_message(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m)
    await m.handle_ask(req, ask_status())
    sent = asks(channel, req.id)
    assert len(sent) == 1, channel.sent
    target, text, mode, meta = sent[0]
    assert (target, mode) == (GROUP, "telegram")
    assert text == QUESTION                                    # the question alone: no headline, no trigger
    assert meta["telegram_reply_to"] == "42"                    # a reply to his message
    assert meta["telegram_buttons"] == [[{"text": ANSWER, "callback_data": f"ask:{req.id}:o0"}]]
    assert not any(t in (TG, IM) for t, _, _, _ in channel.sent)   # nothing in his private chats
    status = m.store.get_request(req.id).status
    assert status[groupask.POSTED_KEY]["chat"] == GROUP and m.store.get_request(req.id).state == "pending"
    assert cardtemplates.GROUP_QUESTION_BUTTONS == ("{answers}",)
    await m.close_all()


@pytest.mark.asyncio
async def test_only_his_tap_answers_it_and_anyone_elses_is_refused(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    said, edits = taps(monkeypatch)
    resumed = record_resumes(m)
    req = group_request(m)
    await m.handle_ask(req, ask_status())
    msg = provider_id(m, req.id).rsplit(":", 1)[1]
    tap = {"id": "t1", "chat_id": GROUP_ID, "chat_type": "supergroup", "message_id": msg,
           "data": f"ask:{req.id}:o0", "is_bot": False}
    out = await askcard.tap(m, {**tap, "from_id": OTHER_TG})
    # One short line to the one who tapped (Telegram shows it to that person alone); nothing in the chat.
    assert out["result"] == "refused" and said == ["Only the owner can answer this."] and edits == []
    assert m.store.get_request(req.id).state == "pending" and resumed == []
    out = await askcard.tap(m, {**tap, "id": "t2", "from_id": OTHER_TG, "data": f"ask:{req.id}:yes"})
    assert out["result"] == "refused" and m.store.get_request(req.id).state == "pending"
    out = await askcard.tap(m, {**tap, "id": "t3", "from_id": OWNER_TG})
    assert out["result"] == "answered" and out["answer"] == ANSWER
    fresh = m.store.get_request(req.id)
    assert fresh.state == "approved" and fresh.status["deferred_decision"]["answer"] == ANSWER
    assert edits and edits[-1][:2] == (GROUP_ID, msg) and edits[-1][2].endswith(ANSWER)
    await asyncio.sleep(0.05)
    assert [rid for rid, _ in resumed] == [req.id]
    await m.close_all()


@pytest.mark.asyncio
async def test_his_reply_in_the_group_answers_it_and_someone_elses_reply_is_their_own(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    said, edits = taps(monkeypatch)
    resumed = record_resumes(m)
    req = group_request(m)
    await m.handle_ask(req, ask_status())
    pid = provider_id(m, req.id)
    m.router.next = RouterOutput(reply="Noted.", request=None)
    calls = len(m.router.calls)
    await m.get(GROUP).handle_inbound("8pm is too late, make it 6pm", "telegram",
                                      group_meta(OTHER_TG, reply_to_message_id=pid, message_id=f"{GROUP}:50"))
    await asyncio.sleep(0.05)
    assert m.store.get_request(req.id).state == "pending" and resumed == []
    assert len(m.router.calls) > calls                          # handled as their own message
    await m.get(GROUP).handle_inbound("8pm works", "telegram",
                                      group_meta(OWNER_TG, reply_to_message_id=pid, message_id=f"{GROUP}:51"))
    await asyncio.sleep(0.05)
    fresh = m.store.get_request(req.id)
    assert fresh.state == "approved" and fresh.status["deferred_decision"]["answer"] == "8pm works"
    assert [rid for rid, _ in resumed] == [req.id]
    assert edits and edits[-1][0] == GROUP_ID and edits[-1][2].endswith("8pm works")   # buttons gone
    assert not any(t in (TG, IM) for t, _, _, _ in channel.sent)
    await m.close_all()


@pytest.mark.asyncio
async def test_his_typed_answer_button_in_the_group_answers_it(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    taps(monkeypatch)
    resumed = record_resumes(m)
    req = group_request(m)
    await m.handle_ask(req, ask_status())
    await m.get(GROUP).handle_inbound(f"@helper {ANSWER}", "telegram",
                                      group_meta(OWNER_TG, message_id=f"{GROUP}:52"))
    await asyncio.sleep(0.05)
    fresh = m.store.get_request(req.id)
    assert fresh.state == "approved" and ANSWER in fresh.status["deferred_decision"]["answer"]
    await m.close_all()


# --- what stays private ------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_question_carrying_something_from_his_mail_goes_to_him_privately(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    mail = "From: Riley Park <riley@example.org>\nThe board dinner moved to Harbor Grill, Jan 20 at 7:30pm."
    req = group_request(m)
    await m.handle_ask(req, ask_status("Should I book Harbor Grill at 7:30pm for the dinner?", ["Yes", "No"],
                                       reads=[mail]))
    sent = asks(channel, req.id)
    assert len(sent) == 1 and sent[0][0] in (TG, IM)            # his private chat, as before
    assert groupask.POSTED_KEY not in m.store.get_request(req.id).status
    await m.close_all()


@pytest.mark.asyncio
async def test_what_the_group_already_said_may_be_asked_there(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    mail = "From: Riley Park <riley@example.org>\nThe board dinner moved to Harbor Grill, Jan 20 at 7:30pm."
    req = group_request(m, said=["Dinner is at Harbor Grill this time, 7:30pm"])
    await m.handle_ask(req, ask_status("Should I book Harbor Grill at 7:30pm for the dinner?", ["Yes", "No"],
                                       reads=[mail]))
    assert [t for t, _, _, _ in asks(channel, req.id)] == [GROUP]
    await m.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [{"unknown": True}, {"overflow": True}])
async def test_reads_not_kept_fail_closed(tmp_path, monkeypatch, private):
    m, channel = build(tmp_path, monkeypatch)
    req = group_request(m)
    await m.handle_ask(req, ask_status("Should I copy Riley Park on them?", ["Yes", "No"], **private))
    assert [t for t, _, _, _ in asks(channel, req.id)] in ([TG], [IM])
    await m.close_all()


@pytest.mark.asyncio
async def test_someone_elses_request_and_a_silent_group_are_unchanged(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    theirs = group_request(m, sender=f"telegram:{OTHER_TG}", name="Dana Guest")
    await m.handle_ask(theirs, ask_status())
    assert [t for t, _, _, _ in asks(channel, theirs.id)] in ([TG], [IM])
    m.store.set_response_mode(GROUP, "silent")
    own = group_request(m, text=ASKED + " please")
    await m.handle_ask(own, ask_status())
    assert [t for t, _, _, _ in asks(channel, own.id)] in ([TG], [IM])
    await m.close_all()


@pytest.mark.asyncio
async def test_a_private_question_is_not_answered_from_the_group(tmp_path, monkeypatch):
    # A question that went to his private chat is never answered by a reply or a typed answer in the group.
    m, channel = build(tmp_path, monkeypatch)
    taps(monkeypatch)
    resumed = record_resumes(m)
    req = group_request(m)
    await m.handle_ask(req, ask_status(unknown=True, options=["Riley Park"]))
    pid = provider_id(m, req.id)
    assert not pid.startswith(GROUP)
    m.router.next = RouterOutput(reply="Noted.", request=None)
    await m.get(GROUP).handle_inbound("@helper Riley Park", "telegram",
                                      group_meta(OWNER_TG, reply_to_message_id=pid, message_id=f"{GROUP}:53"))
    await asyncio.sleep(0.05)
    assert m.store.get_request(req.id).state == "pending" and resumed == []
    await m.close_all()


# --- the rule's parts --------------------------------------------------------------------------------------

def test_terms_are_names_dates_numbers_and_addresses():
    assert groupask.terms(QUESTION) == {"jan 20", "acme"}
    assert groupask.terms("Book it at 8pm for $450 with riley@example.org?") >= {"8pm", "450", "riley@example.org"}
    assert groupask.terms("Should I send it now, or wait until Monday?") == set()
    assert "jan 20" in groupask.words("the 20th of January works")


def test_which_reads_are_private():
    assert not groupask.private_tool("mcp__host__memory_search")       # the group's own conversation
    assert not groupask.private_tool("WebSearch")
    assert groupask.private_tool("mcp__mail__search_threads")
    assert groupask.private_tool("mcp__host__mac_messages")
    assert groupask.private_tool("mcp__host__vault_read")
    ask = "mcp__host__" + __import__("inkbox_claude.gate.outcomes", fromlist=["x"]).ASK_TOOL_NAME
    assert groupask.private_tool(ask) and not groupask.private_tool(ask, answered_in_group=True)


def test_the_digest_carries_over_every_resume_and_fails_closed_when_lost():
    first = groupask.digest(None, ["Dinner at Harbor Grill, Jan 20"], resumed=False)
    assert {"harbor", "grill", "jan 20"} <= set(first["terms"]) and not first["unknown"]
    second = groupask.digest(first, [], resumed=True)
    assert set(second["terms"]) == set(first["terms"]) and second["segments"] == 2
    assert groupask.digest(None, [], resumed=True)["unknown"]
    json.dumps(second)                                        # kept on the request's status as it is
