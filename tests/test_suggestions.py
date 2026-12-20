"""Suggestion passes: at most two offers to Robin, quiet when there is nothing, "#id yes"
runs it as his own request, "#id no" dismisses it for good."""

from __future__ import annotations

from tests.suggest_shape import plan_for, shaped

import asyncio
import json
import re
import time
from datetime import datetime
from types import SimpleNamespace

from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import lookahead as sg_lookahead
from inkbox_claude.gate import suggestions as sg

APPROVER_CONV = "conv-robin"


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _nothing_coming_up(monkeypatch):
    """No test reaches a real calendar, inbox or course site."""
    async def none(now):
        return {}
    monkeypatch.setattr(sg_lookahead, "gather", none)


def _manager(tmp_path):
    sent = []

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV)
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.store.add_message(gm.OWNER_THREAD, "inbound", "make the orgcomm doc on my marlow drive", "imessage")
    return m, sent


def _model(items, quiet=""):
    async def call(system, prompt):
        call.prompts.append(prompt)
        return json.dumps({"suggestions": [shaped(i) for i in items], "quiet_reason": quiet})
    call.prompts = []
    return call


IDEA = {"kind": "deadline", "text": "Your orgcomm deliverable is due Friday; I can outline it in a Google Doc on your Marlow Drive.",
        "task": "Outline the orgcomm deliverable in a Google Doc on my Marlow Drive and send me the link.",
        "why": "he asked for the doc", "refs": ["message 2h ago"]}
# An offer to reply rests on the message it answers (gate/cardspec.py reply rules): an idea of the sweep with no message
# under it is a follow-up he set, not a reply.
IDEA2 = {"kind": "followup", "text": "I can draft the reply to Bruno about the NDA he asked for Tuesday.",
         "task": "Draft a reply to Bruno Fairley with the NDA he asked for and show it to me.", "why": "open thread",
         "refs": []}


def test_pass_sends_numbered_offers_to_robin_only(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        model = _model([IDEA, IDEA2, {**IDEA, "text": "third one"}])
        out = await sg.run_pass(m, "2026-11-27T09:00", model=model)
        assert out["outcome"] == "sent" and len(out["sent"]) == 2
        texts = [t for _, t, _, _ in sent]
        assert len(texts) == 2
        for sid, text, (_, _, _, meta) in zip(out["sent"], texts, sent):
            assert not re.search(r"(?m)^#\d+ yes", text) and meta.get("ask_request_id") == sid
            assert "[" not in text and "STATUS" not in text
            assert m.store.get_request(sid).state == sg.SUGGESTED
        assert all(target == f"imessage:{APPROVER_CONV}" for target, _, _, _ in sent)
        rows = m.store._db.execute("SELECT kind FROM outbox").fetchall()
        assert {r["kind"] for r in rows} == {"proactive"}
        # The same slot never runs twice.
        again = await sg.run_pass(m, "2026-11-27T09:00", model=model)
        assert again["outcome"] == "skipped" and len(sent) == 2
        # Suggested requests are not pending: a bare yes cannot pick them up.
        assert m.store.pending() == []
    asyncio.run(run())


def test_suggestions_go_over_imessage_even_when_he_last_used_telegram(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        m.approver_telegram_id = "999001"
        # His most recent direct chat is Telegram; suggestions still go to iMessage.
        m.store.set_thread("tg:999001", "idle", "telegram",
                           {"telegram_chat_id": "999001", "sender": "telegram:999001"})
        m.store.add_message("tg:999001", "inbound", "hey from telegram", "telegram")
        out = await sg.run_pass(m, "s-imessage", model=_model([IDEA]))
        assert out["outcome"] == "sent"
        assert sent and sent[0][0] == f"imessage:{APPROVER_CONV}" and sent[0][2] == "imessage"
        assert m.store.get_request(out["sent"][0]).mode == "imessage"
    asyncio.run(run())


def test_pass_stays_quiet(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        out = await sg.run_pass(m, "s1", model=_model([], "nothing new"))
        assert out == {"outcome": "quiet", "sent": [], "note": "nothing new"}
        assert sent == []
    asyncio.run(run())


def test_unanswered_lapse_at_the_next_slot_instead_of_blocking(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        first = await sg.run_pass(m, "s1", model=_model([IDEA, IDEA2]))
        assert len(first["sent"]) == 2
        # Two still unanswered no longer hold the next pass back: they lapse and it asks again.
        model = _model([{"kind": "prep", "text": "Your 2pm with Luke is in 3h; I can pull a one-page prep.",
                         "task": "Make me a one-page prep for my 2pm with Luke from my email and calendar."}])
        out = await sg.run_pass(m, "s2", model=model)
        assert model.prompts and out["outcome"] == "sent" and len(sent) == 3
        for sid in first["sent"]:
            assert sg.get(m.store, sid)["status"] == "expired"
            assert m.store.get_request(sid).state == "expired"
        assert [r["id"] for r in sg.pending(m.store)] == out["sent"]
        # A late yes within a day still runs the lapsed one.
        ran = []

        async def fake_execute(req, notify=True, **kw):
            ran.append(req.id)
            return ""
        m.execute = fake_execute
        res = await sg.decide(m, first["sent"][0], "yes")
        await asyncio.sleep(0)
        assert res["ok"] and ran == [first["sent"][0]]
        # A late no turns the other into a dismissal.
        res = await sg.decide(m, first["sent"][1], "no")
        assert res["state"] == "dismissed"
        # Past a day, a lapsed one is gone.
        m.store._db.execute("UPDATE suggestions SET created_at=created_at-? WHERE id=?", (sg.EXPIRE_S + 60, out["sent"][0]))
        m.store._db.commit()
        await sg.run_pass(m, "s3", model=_model([]))
        res = await sg.decide(m, out["sent"][0], "yes")
        assert not res["ok"] and "lapsed" in res["reply"]
    asyncio.run(run())


def test_dismissed_is_never_repeated(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        out = await sg.run_pass(m, "s1", model=_model([IDEA]))
        sid = out["sent"][0]
        res = await sg.decide(m, sid, "no")
        assert res["state"] == "dismissed"
        assert m.store.get_request(sid).state == "rejected"
        again = await sg.decide(m, sid, "no")
        assert again["reply"] == "That suggestion was dismissed."
        reworded = {**IDEA, "text": "I can redo the orgcomm Google Doc on your Marlow Drive, it failed Sunday."}
        out = await sg.run_pass(m, "s2", model=_model([reworded]))
        assert out["outcome"] == "quiet" and len(sent) == 1
    asyncio.run(run())


def test_yes_runs_it_as_his_own_request(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        ran = []

        async def fake_execute(req, notify=True, **kw):
            ran.append(req)
            return ""
        m.execute = fake_execute
        out = await sg.run_pass(m, "s1", model=_model([IDEA]))
        sid = out["sent"][0]
        session = SimpleNamespace(record_id=gm.OWNER_THREAD, mode="imessage", reply_meta={"sender": "+15550001111"})
        assert await sg.handle_reply(m, session, f"#{sid} yes") is True
        await asyncio.sleep(0)
        req = m.store.get_request(sid)
        assert req.state == "approved" and req.scopes and req.prompt == sg.run_prompt(IDEA["task"], plan_for(IDEA))
        assert ran and ran[0].id == sid
        assert sg.get(m.store, sid)["status"] == "accepted"
        # Not a suggestion id: left for the ordinary commands.
        assert await sg.handle_reply(m, session, "#99999 yes") is False
    asyncio.run(run())


def test_console_decide_goes_through_the_suggestion(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        out = await sg.run_pass(m, "s1", model=_model([IDEA]))
        sid = out["sent"][0]
        res = await m.decide_request(sid, "no", actor="console")
        assert res["ok"] and res["state"] == "dismissed"
        view = sg.console_view(m.store)
        assert view["rows"][0]["status"] == "dismissed" and view["passes"]
    asyncio.run(run())


def test_due_slot_and_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("SUGGESTION_TIMES", "9:00, 1pm, 18:00")
    at = datetime(2026, 11, 27, 13, 10, tzinfo=sg.TZ).timestamp()
    assert sg.due_slot(at) == "2026-11-27T13:00"
    assert sg.due_slot(at + 3600) is None

    async def run():
        m, sent = _manager(tmp_path)
        out = await sg.run_pass(m, "s1", model=_model([IDEA]))
        sid = out["sent"][0]
        assert sg.expire_old(m.store, time.time() + sg.EXPIRE_S + 5) == 1
        assert sg.get(m.store, sid)["status"] == "expired"
        assert m.store.get_request(sid).state == "expired"
    asyncio.run(run())


def _failed(m, summary, status, chat_id=None, ago=3600):
    req = m.store.create_request(chat_id=chat_id or gm.OWNER_THREAD, sender="Robin", sender_name="Robin",
                                 mode="imessage", subject="", original_message=summary, summary=summary,
                                 scopes=["marlow_drive_write"], prompt=summary, state="failed",
                                 task_id=m.store.create_task("t", [])["id"])
    m.store.set_state(req.id, "failed", status=status)
    m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (time.time() - ago, req.id))
    m.store._db.commit()
    return req.id


DOWN = {"ok": False, "summary": "Marlow Drive tools are currently disconnected.\n\nSTATUS: FAILED"}


def test_retry_only_when_fresh_single_and_cause_gone(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        rid = _failed(m, "Make the orgcomm Google Doc on my Marlow Drive", DOWN)
        old = _failed(m, "Summarize the pitch deck into a Google Doc", DOWN, ago=2 * 86400)
        twice = [_failed(m, "Case briefing from the operations course", DOWN) for _ in range(2)]
        noaccess = _failed(m, "Set the WhatsApp chat mode", {"ok": False, "summary": "needs the chat-admin tool, "
                           "which isn't in this task's granted access"})

        async def up(server):
            return server == "marlow-drive"

        async def down(server):
            return False
        lines = await sg.retry_candidates(m, time.time(), probe=up)
        assert len(lines) == 1 and f"request #{rid}" in lines[0] and "marlow-drive answers now" in lines[0]
        assert not any(f"#{i}" in " ".join(lines) for i in [old, noaccess, *twice])
        assert await sg.retry_candidates(m, time.time(), probe=down) == []
        # A retry that cites the candidate is kept; one that invents a retry is screened out.
        good = {"kind": "retry", "text": "Marlow Drive is back; I can make the orgcomm Google Doc now.",
                "task": "Make the orgcomm Google Doc on my Marlow Drive.", "refs": [f"request #{rid}"]}
        bad = {"kind": "other", "text": "I can try the case briefing again.",
               "task": "Retry the case briefing.", "refs": [f"request #{twice[0]}"]}
        out = await sg.run_pass(m, "s1", model=_model([good, bad]), probe=up)
        assert len(out["sent"]) == 1 and sg.get(m.store, out["sent"][0])["kind"] == "retry"
        # Answered by a later request on the same thing: no longer a candidate.
        later = m.store.create_request(chat_id=gm.OWNER_THREAD, sender="Robin", sender_name="Robin", mode="imessage",
                                       subject="", original_message="x", summary="Make the orgcomm Google Doc on my Marlow Drive",
                                       scopes=[], prompt="x", state="done", task_id=m.store.create_task("t2", [])["id"])
        assert later and await sg.retry_candidates(m, time.time(), probe=up) == []
    asyncio.run(run())


def test_quota_retry_only_when_quota_is_back(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        rid = _failed(m, "Check my Marlow calendar for next week", {"ok": False, "quota_error": True,
                      "error": "Blatbot's model quota is exhausted until 9pm"})
        m.executor.quota_state = lambda: {"state": "exhausted"}
        assert await sg.retry_candidates(m, time.time()) == []
        m.executor.quota_state = lambda: {"state": "ok"}
        lines = await sg.retry_candidates(m, time.time())
        assert len(lines) == 1 and f"#{rid}" in lines[0] and "quota is back" in lines[0]
    asyncio.run(run())


def test_never_speaks_in_a_group_chat(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        group = "tg:-100200300"
        m.store.set_thread(group, "idle", "telegram", {"group_title": "The Weekend Hikers Club", "conversation_kind": "group"})
        m.store.add_message(group, "inbound", "can someone summarize the trip call", "telegram")
        idea = {"kind": "other", "text": "I'll post the summary of the trip call in Hikers Club.",
                "task": "Post a summary of the trip call for the hikers."}
        idea2 = {"kind": "other", "text": "I'll weigh in on the lawyer point in the group chat.",
                 "task": "Reply in the group with the lawyer point."}
        model = _model([idea, idea2])
        out = await sg.run_pass(m, "s1", model=model)
        assert out["outcome"] == "quiet" and sent == []
        assert "group chat" in out["note"]
        # The group's own chatter is not shown as Robin's.
        assert "summarize the trip call" not in model.prompts[0]
    asyncio.run(run())


def test_kinds_he_lets_lapse_are_not_offered_again(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        sg._ensure(m.store)
        now = time.time()
        for i, text in enumerate(["I can try the Marlow Drive doc again.", "I'll retry the Brightpath check.",
                                  "The case briefing failed; I can run it again."]):
            m.store._db.execute("INSERT INTO suggestions(id, pass_slot, text, task, status, created_at) "
                                "VALUES(?,?,?,?,?,?)", (9000 + i, "old", text, text, "expired", now - 86400 * (i + 1)))
        m.store._db.commit()
        avoid = sg.avoided_kinds(m.store, now)
        assert avoid["retry"] == (0, 3) and "group post" in avoid
        rid = _failed(m, "Make the orgcomm Google Doc on my Marlow Drive", DOWN)

        async def up(server):
            return True
        retry = {"kind": "retry", "text": "Marlow Drive is back; I can make the orgcomm doc now.",
                 "task": "Make the orgcomm Google Doc on my Marlow Drive.", "refs": [f"request #{rid}"]}
        model = _model([retry, IDEA2])
        out = await sg.run_pass(m, "s1", model=model, probe=up)
        assert len(out["sent"]) == 1 and sg.get(m.store, out["sent"][0])["text"] == IDEA2["text"]
        prompt = model.prompts[0]
        assert "retry: 3 offered in the last 30 days, 0 taken" in prompt
        assert "let it lapse (retry" in prompt
        assert f"request #{rid}" not in prompt.split("--- RETRY CANDIDATES ---")[1].split("---")[0]
    asyncio.run(run())


def test_preview_records_and_sends_nothing(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        first = await sg.run_pass(m, "s1", model=_model([IDEA]))
        out = await sg.preview(m, model=_model([IDEA2, {**IDEA2, "text": "I'll post it in the group chat",
                                                         "task": "post it in the group chat"}]))
        assert out["ok"] and len(out["would_send"]) == 1 and out["would_send"][0]["text"] == IDEA2["text"]
        assert out["screened_out"][0]["reason"] == "would speak in a group chat"
        assert "RECENT DIRECT MESSAGES" in out["context"]
        assert len(sent) == 1 and sg.get(m.store, first["sent"][0])["status"] == "pending"
        assert len(sg.recent(m.store)) == 1 and len(sg.passes(m.store)) == 1
    asyncio.run(run())


def test_what_is_coming_up_leads_the_context(tmp_path):
    async def run():
        m, sent = _manager(tmp_path)
        m.store._db.execute("DELETE FROM messages")
        m.store._db.commit()

        async def ahead(now):
            return {sg_lookahead.BLOCK_CALENDAR: ["Fri 11am (in 10h) for 30m: Acme Legal <> Robin & Sam: "
                                                  "Research Call; with mike@acmelegal.example; Robin has not answered the invite"],
                    sg_lookahead.BLOCK_SESSIONS: ["1. Mac brightpath-frontend working: fixing the case page"]}
        prep = {"kind": "prep", "text": "Your 11am with Acme Legal is in 10 hours; I can put together a one-page prep.",
                "task": "Make me a one-page prep for my 11am Acme Legal research call and send it to me."}
        model = _model([prep])
        out = await sg.run_pass(m, "s1", model=model, ahead=ahead)
        assert out["outcome"] == "sent" and sg.get(m.store, out["sent"][0])["kind"] == "prep"
        prompt = model.prompts[0]
        assert prompt.index("NEXT 36 HOURS") < prompt.index("HOW ROBIN ANSWERED")
        assert "Acme Legal" in prompt and "fixing the case page" in prompt
        # His own Claude Code sessions alone are not something to act on.
        async def only_sessions(now):
            return {sg_lookahead.BLOCK_SESSIONS: ["1. Mac working"]}
        model2 = _model([prep])
        out = await sg.run_pass(m, "s2", model=model2, ahead=only_sessions)
        assert out["outcome"] == "quiet" and model2.prompts == []
    asyncio.run(run())
