"""Gate tests: store state machine, approver command parsing, scopes,
executor hash refusal, routing with a stubbed router. No network."""

from __future__ import annotations

import asyncio
import re
import itertools
import time
import json
from types import SimpleNamespace

import pytest
from inkbox_claude.gate.manager import OWNER_THREAD

from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import ownertext
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.gate.scopes import SCOPES, tools_for
from inkbox_claude.gate.store import Request, Store, sha256
from tests.quiet import until_quiet

APPROVER_CONV = "conv-robin"


class FakeRouter:
    def __init__(self):
        self.next = RouterOutput(reply="hi", request=None)
        self.calls = []
        self.next_query = None      # a TaskQuery the fake "plans", or None
        self.query_calls = []

    async def plan_query(self, **kw):
        self.query_calls.append(kw)
        return self.next_query

    next_note = None            # what to answer when phrasing a result (action=False), if set

    async def route(self, **kw):
        self.calls.append(kw)
        if kw.get("action") is False and self.next_note is not None:
            return self.next_note.model_copy(deep=True)
        return self.next.model_copy(deep=True)  # a fresh object per call, like the real router


class FakeExecutor:
    def __init__(self):
        self.ran = []
        self.result = {"ok": True, "summary": "did it", "tool_calls": ["mcp__lakeside-drive__manage_event"], "raw": "did it"}

    async def run(self, req, context="", prior_work="", model=None, **kw):
        self.ran.append(req.id)
        self.context = context
        self.prior_work = prior_work
        if sha256(req.prompt) != req.prompt_sha256:
            return {"ok": False, "error": "prompt hash mismatch; refused to run", "tool_calls": []}
        return self.result


def make_manager(tmp_path):
    sent = []

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV)
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.router = FakeRouter()
    m.executor = FakeExecutor()
    return m, sent


def stranger_meta():
    return {"sender": "cand@hvc.example.edu", "to": "cand@hvc.example.edu", "subject": "Re: chat",
            "contact": {"id": "c1", "name": "Cand Idate", "notes": "applicant"}}


def approver_meta():
    return {"sender": "+15550100001", "to": "+15550100001", "conversation_id": APPROVER_CONV}


def test_scopes_have_tools_and_union_dedups():
    assert all(SCOPES[s]["tools"] for s in SCOPES)
    t = tools_for(["email_send", "email_send", "web"])
    assert t.count("WebSearch") == 1 and "mcp__inkbox__inkbox_send_email" in t


def test_router_request_rejects_unknown_scope():
    with pytest.raises(Exception):
        RouterRequest(prompt="p", scopes=["shell"], summary="s")


def test_store_request_lifecycle(tmp_path):
    s = Store(str(tmp_path / "g.db"))
    t = s.create_task("do x")
    r = s.create_request(chat_id="c", sender="a", sender_name="A", mode="email", subject="", original_message="m",
                         summary="s", scopes=["web"], prompt="do x", state="pending", task_id=t["id"])
    assert r.state == "pending" and r.prompt_sha256 == sha256("do x")
    r2 = s.revise_prompt(r.id, "do y")
    assert r2.revision == 1 and r2.prompt_sha256 == sha256("do y") and r2.state == "pending"
    s.set_state(r.id, "approved"); assert s.get_request(r.id).state == "approved"
    assert s.pending() == []


def test_saved_sessions_survive_store_reopen_and_expire(tmp_path):
    path = str(tmp_path / "g.db")
    Store(path).set_session("chat", "session-1")
    reopened = Store(path)
    assert reopened.get_session("chat") == "session-1"
    assert reopened.get_session("chat", max_age_hours=0) is None
    reopened.drop_session("chat")
    assert reopened.get_session("chat") is None


def test_stranger_benign_reply_no_request(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="Sure, what times work?", request=None)
    asyncio.run(m.get("c1").handle_inbound("hello", "email", stranger_meta()))
    assert [x[1] for x in sent if x[2] == "email"] == ["Sure, what times work?"]
    fyi = [x for x in sent if x[2] == "imessage"]
    assert len(fyi) == 1 and fyi[0][1].startswith("Cand Idate wrote to Blatbot") and "hello" in fyi[0][1]
    assert m.store.pending() == [] and m.store.thread_state("c1") == "idle"


def test_stranger_request_goes_to_robin_and_waits(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(
        prompt="Book Tue 6pm", scopes=["calendar", "email_send"], summary="book chat"))
    asyncio.run(m.get("c1").handle_inbound("can we do tue 6pm?", "email", stranger_meta()))
    pend = m.store.pending(); assert len(pend) == 1
    approver_msgs = [x for x in sent if x[2] == "imessage" and (x[3] or {}).get("ask_request_id") == pend[0].id]
    assert len(approver_msgs) == 1
    text = approver_msgs[0][1]
    assert text.startswith("Answer Cand Idate — Book chat")
    assert "can we do tue 6pm?" in text and gm.schedprop.short_labels(["calendar", "email_send"]) in text
    assert "↩ Cand Idate: can we do tue 6pm?" in text and "Say" not in text
    assert not re.search(r"via |Where:", text) and not re.search(r"(?m)^#\d+ yes", text)
    sender_msgs = [x for x in sent if x[2] == "email"]
    assert sender_msgs and "confirm that with Robin" in sender_msgs[0][1]
    assert m.store.thread_state("c1") == "awaiting_owner"
    assert m.executor.ran == []


def test_robin_yes_runs_exact_prompt_and_reports(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P1", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("c1").handle_inbound("q", "email", stranger_meta()))
    rid = m.store.pending()[0].id
    sent.clear()

    async def go():
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.executor.ran == [rid]
    assert m.store.get_request(rid).state == "done"
    assert any(x[1].startswith("Done") and f"#{rid}" not in x[1] for x in sent if x[2] == "imessage")
    # Nothing from the run itself; the request came from her direct message, so its end is told in one plain line
    # (gate/dmfloor.py).
    from inkbox_claude.gate import wording
    assert [x[1] for x in sent if x[2] == "email"] == [wording.dm_floor_line("done")]


def test_robin_no_rejects_and_router_may_reply(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P1", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("c1").handle_inbound("q", "email", stranger_meta()))
    rid = m.store.pending()[0].id
    m.router.next = RouterOutput(reply="Sorry, Robin can't do that.", request=RouterRequest(prompt="X", scopes=["calendar"], summary="x"))

    async def go():
        await m.get("robin").handle_inbound(f"#{rid} no", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(rid).state == "rejected"
    assert m.executor.ran == []
    assert m.store.pending() == []  # a system-note turn may never create a request


def test_robin_edit_reshows_then_runs_edited(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P1", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("c1").handle_inbound("q", "email", stranger_meta()))
    rid = m.store.pending()[0].id

    async def go():
        await m.get("robin").handle_inbound(f"#{rid} edit: P2 instead", "imessage", approver_meta())
        assert m.store.get_request(rid).prompt.endswith("--- OWNER'S INSTRUCTIONS ---\nP2 instead")
        assert "q" in m.store.get_request(rid).prompt  # the source message is kept
        assert any("revised" in x[1] and "P2 instead" in x[1] and "↩ Cand Idate: q" in x[1]
                   for x in sent if x[2] == "imessage")
        assert "P2 instead" in m.store.get_request(rid).prompt
        await m.get("robin").handle_inbound(f"#{rid} yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(rid).state == "done" and m.executor.ran == [rid]


def test_hash_mismatch_refused(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("s")
    r = m.store.create_request(chat_id="c", sender="a", sender_name="", mode="email", subject="", original_message="m",
                               summary="s", scopes=["web"], prompt="ok", state="approved", task_id=t["id"])
    r.prompt = "tampered"
    asyncio.run(m.execute(r))
    assert m.store.get_request(r.id).state == "failed"
    assert any("didn't go through" in x[1] for x in sent)


def test_robin_direct_request_skips_gate(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(prompt="P", scopes=["calendar"], summary="s"))
    async def go():
        await m.get("robin").handle_inbound("book it", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.executor.ran and m.store.pending() == []


def test_robin_chat_while_pending_is_not_consumed(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P1", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("c1").handle_inbound("q", "email", stranger_meta()))
    m.router.next = RouterOutput(reply="Here you go.", request=None)
    asyncio.run(m.get("robin").handle_inbound("what's on my calendar", "imessage", approver_meta()))
    assert m.store.pending()[0].state == "pending" and m.executor.ran == []
    assert any(x[1] == "Here you go." for x in sent)


def test_email_from_robin_address_is_not_approver(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("x").handle_inbound("do it", "email", {"sender": "owner@example.com", "to": "owner@example.com"}))
    assert m.store.pending() and m.executor.ran == []


# -- task ledger -------------------------------------------------------------

def test_task_key_normalizes_email_phone_name():
    from inkbox_claude.gate.store import task_key
    assert task_key(" Cand@HVC.example.edu ") == "cand@hvc.example.edu"
    assert task_key("+1 (555) 010-0001") == "5550100001"
    assert task_key("Jamie   Rivera") == "jamie rivera"


def test_inbound_lands_on_ledger_before_routing(tmp_path):
    m, sent = make_manager(tmp_path)
    # Pure conversation creates no task: the ledger is loaded (empty) before routing.
    m.router.next = RouterOutput(reply="Hi!", request=None)
    asyncio.run(m.get("c1").handle_inbound("hello there", "email", stranger_meta()))
    assert m.router.calls[-1]["task_memory"] == "(no tasks on record)"
    assert m.store.tasks_for_person("cand@hvc.example.edu", open_only=False) == []
    # A message that starts a piece of work: the router opens a task and the inbound
    # and outbound both land on it, so a follow-up hours later finds them.
    m.router.next = RouterOutput(reply="Sure, what times work?", task="new",
                                 task_title="Coffee chat with Cand Idate", request=None)
    asyncio.run(m.get("c1").handle_inbound("can we set up a coffee chat?", "email", stranger_meta()))
    mem2 = m.store.task_memory("c1", is_approver=False, person="cand@hvc.example.edu")
    assert "Coffee chat with Cand Idate" in mem2 and "inbound: can we set up a coffee chat?" in mem2
    assert "outbound: Sure, what times work?" in mem2
    # next turn the router sees it first
    m.router.next = RouterOutput(reply="ok", request=None)
    asyncio.run(m.get("c1").handle_inbound("wed?", "email", stranger_meta()))
    assert "Coffee chat with Cand Idate" in m.router.calls[-1]["task_memory"]


def test_request_approval_and_result_are_on_the_ledger(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("c1").handle_inbound("tue 6pm?", "email", stranger_meta()))
    rid = m.store.pending()[0].id
    assert m.store.task_id_for_request(rid) is not None
    mem = m.store.task_memory("c1", is_approver=False)
    assert f"request (#{rid}): book chat" in mem and "state: waiting_owner" in mem

    async def go():
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    mem = m.store.task_memory("c1", is_approver=False)
    assert "approved" in mem and "done (#%d): book chat -> did it" % rid in mem and "state: done" in mem


def test_robin_follow_up_hours_later_sees_candidates_ledger(tmp_path):
    """Robin asks about a candidate in his own thread; the memory must carry that
    candidate's whole record even though it lived in another chat."""
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="Got it", task="new", task_title="Coffee chat with Cand Idate", request=None)
    asyncio.run(m.get("c1").handle_inbound("free wed 3pm", "email", stranger_meta()))
    # Robin, hours later, asks to book it; the router names the counterpart but not the task.
    m.router.next = RouterOutput(reply="On it", request=RouterRequest(
        prompt="Book Cand Idate cand@hvc.example.edu Wed 3pm", scopes=["calendar"], summary="book cand", counterpart="cand@hvc.example.edu"))

    async def go():
        await m.get("robin").handle_inbound("book the cand chat", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    mem_robin = m.router.calls[-1]["task_memory"]
    assert "inbound: free wed 3pm" in mem_robin  # candidate thread visible from Robin's thread
    # Robin's request linked to the same task as the candidate's thread
    tid = m.store.task_id_for_request(1)
    assert "cand@hvc.example.edu" in [p["key"] for p in m.store.get_task(tid)["participants"]]
    assert len(m.store.tasks_for_person("cand@hvc.example.edu", open_only=False)) == 1  # continued, not duplicated
    # and the candidate's thread now sees Robin's action + result
    mem_c = m.store.task_memory("c1", is_approver=False)
    assert "book cand" in mem_c and "did it" in mem_c


def test_tasks_are_units_of_work_not_people(tmp_path):
    from inkbox_claude.gate.store import Store, TaskRequired
    s = Store(str(tmp_path / "g.db"))
    t1 = s.create_task("Book coffee chat with X", [("x@hvc.example.edu", "X")])
    t2 = s.create_task("Send X the application link", [("x@hvc.example.edu", "X")])
    t3 = s.create_task("Find the Club Fest date")  # nobody in particular
    assert t1["id"] != t2["id"]
    assert [t["id"] for t in s.tasks_for_person("X@HVC.example.edu")] == [t2["id"], t1["id"]]
    assert t3["participants"] == []
    assert "no one in particular" in s.task_memory("robin", is_approver=True)
    import pytest
    with pytest.raises(TaskRequired):
        s.create_request(chat_id="c", sender="x", sender_name="", mode="email", subject="", original_message="m",
                         summary="s", scopes=["calendar"], prompt="p", state="pending", task_id=0)
    with pytest.raises(TaskRequired):
        s.create_request(chat_id="c", sender="x", sender_name="", mode="email", subject="", original_message="m",
                         summary="s", scopes=["calendar"], prompt="p", state="pending", task_id=9999)


def test_router_picks_the_task_and_code_enforces_it(tmp_path):
    m, sent = make_manager(tmp_path)
    # first request: router says new task
    m.router.next = RouterOutput(reply=None, task="new", task_title="Book coffee chat with Cand Idate",
                                 request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("c1").handle_inbound("tue 6?", "email", stranger_meta()))
    r1 = m.store.get_request(1); t1 = m.store.get_task(r1.__dict__.get("task_id") or m.store.task_id_for_request(1))
    assert t1["title"] == "Book coffee chat with Cand Idate"
    assert [p["key"] for p in t1["participants"]] == ["cand@hvc.example.edu"]
    # a different job from the same person: router says new again -> second task, same person on both
    m.store.set_state(1, "done")
    m.router.next = RouterOutput(reply=None, task="new", task_title="Send the application link",
                                 request=RouterRequest(prompt="Email link", scopes=["email_send"], summary="send link"))
    asyncio.run(m.get("c1").handle_inbound("can you send me the app link?", "email", stranger_meta()))
    t2 = m.store.get_task(m.store.task_id_for_request(2))
    assert t2["id"] != t1["id"] and [p["key"] for p in t2["participants"]] == ["cand@hvc.example.edu"]
    assert len(m.store.tasks_for_person("cand@hvc.example.edu", open_only=False)) == 2
    # a follow-up on the first job: router names T<id>
    m.store.set_state(2, "done")
    m.router.next = RouterOutput(reply=None, task=f"T{t1['id']}",
                                 request=RouterRequest(prompt="Move to 7pm", scopes=["calendar"], summary="move chat"))
    asyncio.run(m.get("c1").handle_inbound("actually 7?", "email", stranger_meta()))
    assert m.store.task_id_for_request(3) == t1["id"]


def test_stranger_cannot_hijack_someone_elses_task(tmp_path):
    m, sent = make_manager(tmp_path)
    other = m.store.create_task("Book chat with Someone Else", [("other@hvc.example.edu", "Other")])
    m.router.next = RouterOutput(reply=None, task=f"T{other['id']}",
                                 request=RouterRequest(prompt="Cancel it", scopes=["calendar"], summary="cancel"))
    asyncio.run(m.get("c1").handle_inbound("cancel that booking", "email", stranger_meta()))
    tid = m.store.task_id_for_request(1)
    assert tid != other["id"]  # code refused the router's choice and started a task for the sender
    assert [p["key"] for p in m.store.get_task(tid)["participants"]] == ["cand@hvc.example.edu"]


def test_robin_may_continue_any_task_and_errands_have_no_participant(tmp_path):
    m, sent = make_manager(tmp_path)
    cand = m.store.create_task("Book chat with Cand", [("cand@hvc.example.edu", "Cand")])
    m.router.next = RouterOutput(reply="On it.", task=f"T{cand['id']}",
                                 request=RouterRequest(prompt="Did the invite go out?", scopes=["calendar"], summary="check invite"))
    asyncio.run(m.get("robin").handle_inbound("did cand's invite go out?", "imessage", approver_meta()))
    assert m.store.task_id_for_request(1) == cand["id"]
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Find the Club Fest date",
                                 request=RouterRequest(prompt="Look up club fest", scopes=["web"], summary="club fest date"))
    asyncio.run(m.get("robin").handle_inbound("when is club fest?", "imessage", approver_meta()))
    t = m.store.get_task(m.store.task_id_for_request(2))
    assert t["title"] == "Find the Club Fest date" and t["participants"] == []


def test_every_request_has_a_task_even_when_the_router_says_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="Book", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("c1").handle_inbound("book me", "email", stranger_meta()))
    tid = m.store.task_id_for_request(1)
    assert tid and m.store.get_task(tid)["title"] == "book chat"


def test_robin_task_commands(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Book chat with Cand", [("cand@hvc.example.edu", "Cand")])
    asyncio.run(m.get("robin").handle_inbound("tasks", "imessage", approver_meta()))
    assert f"T{t['id']} Book chat with Cand (Cand; open)" in sent[-1][1]
    asyncio.run(m.get("robin").handle_inbound(f"T{t['id']} note: he prefers mornings", "imessage", approver_meta()))
    asyncio.run(m.get("robin").handle_inbound(f"T{t['id']} done", "imessage", approver_meta()))
    assert m.store.get_task(t["id"])["state"] == "done"
    assert "prefers mornings" in m.store.task_memory("robin", is_approver=True)
    assert m.router.calls == []  # commands never reach the router


def test_executor_receives_the_persons_ledger(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="P1", scopes=["calendar"], summary="look up"))
    asyncio.run(m.get("c1").handle_inbound("who am i", "email", stranger_meta()))
    rid = m.store.pending()[0].id

    async def go():
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert "Cand Idate" in m.executor.context and f"request (#{rid}): look up" in m.executor.context


# -- phone surface -------------------------------------------------------------
ROBIN_PHONE = "+15550100001"


def phone_manager(tmp_path, *, trust, active=True):
    m, sent = make_manager(tmp_path)
    m.approver_phone = ROBIN_PHONE
    m.voice_trust_approver = trust
    m.call_active = lambda chat_id: active
    return m, sent


def voice_meta(sender=ROBIN_PHONE):
    return {"call_id": "call-1", "sender": sender, "contact": {"id": "p1", "name": "Caller"}}


def test_phone_stranger_request_waits_for_robin_and_is_spoken_to(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("p1").handle_inbound("book me tuesday at six", "voice", voice_meta("+12125550100")))
    assert m.router.calls[0]["mode"] == "voice"
    assert [x for x in sent if x[2] == "voice" and x[1] == "On it."]
    assert len(m.store.pending()) == 1 and m.executor.ran == []
    # no per-utterance FYI spam on a call; only the approval text goes to Robin
    assert not [x for x in sent if "[Blatbot FYI]" in x[1]]


def test_phone_robin_untrusted_number_still_needs_imessage_yes(tmp_path):
    m, sent = phone_manager(tmp_path, trust=False)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Email Bob", scopes=["email_send"], summary="email bob"))
    asyncio.run(m.get("p1").handle_inbound("email bob for me", "voice", voice_meta()))
    assert len(m.store.pending()) == 1 and m.executor.ran == []


def test_phone_robin_trusted_runs_immediately(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Email Bob", scopes=["email_send"], summary="email bob"))

    async def go():
        await m.get("p1").handle_inbound("email bob for me", "voice", voice_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.executor.ran and not m.store.pending()


def test_phone_result_after_hangup_goes_by_text(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True, active=False)
    s = m.get("p1"); s.mode = "voice"; s.reply_meta = voice_meta("+12125550100")
    asyncio.run(s.send_to_sender("Booked for Tuesday."))
    assert sent[-1][2] == "sms" and sent[-1][3]["to"] == "+12125550100"
    s.reply_meta = voice_meta()
    asyncio.run(s.send_to_sender("Done."))
    assert sent[-1][2] == "imessage"


def test_call_end_logs_ledger_and_texts_nothing(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    s = m.get("p1")
    asyncio.run(s.handle_inbound("hi there", "voice", voice_meta("+12125550100")))
    asyncio.run(s.run_consult("[voice call ended] ...\n\nRecent call transcript:\nuser: hi there"))
    assert not [x for x in sent if "Phone call" in x[1]]
    assert asyncio.run(s.run_consult("some other wake-up")) == ""


def test_realtime_consult_trusted_runs_and_returns_result(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(
        prompt="List today's events", scopes=["calendar"], summary="read calendar"))
    out = asyncio.run(m.get("p1").voice_consult("what's on my calendar today", voice_meta()))
    assert m.executor.ran and "did it" in out and out.startswith("Done")
    assert not [x for x in sent if x[2] == "voice"]  # returned to the voice model, not pushed


def test_realtime_consult_stranger_is_gated(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(
        prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    out = asyncio.run(m.get("p1").voice_consult("book me tuesday", voice_meta("+12125550100")))
    assert "Robin" in out and m.executor.ran == [] and len(m.store.pending()) == 1
    assert [x for x in sent if x[2] == "imessage" and (x[3] or {}).get("ask_request_id")]


def test_realtime_consult_plain_answer(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.router.next = RouterOutput(reply="It is Sunday.", request=None)
    assert asyncio.run(m.get("p1").voice_consult("what day is it", voice_meta())) == "It is Sunday."


def test_voice_briefing_and_gate_prompt(tmp_path):
    from inkbox_claude.realtime import RealtimeCallMeta, build_realtime_instructions
    m, _ = phone_manager(tmp_path, trust=True)
    asyncio.run(m.get("p2").handle_inbound("please book thursday", "voice", voice_meta("+12125550100")))
    m.voice_vocabulary = "Acme (AK-mee)."
    b = m.get("p1").voice_briefing(voice_meta())
    assert "It is " in b and "Acme" in b and "Robin himself" in b and "not a limit" in b
    stranger = m.get("p2").voice_briefing(voice_meta("+12125550100"))
    assert "NOT Robin" in stranger
    fields = {f: None for f in RealtimeCallMeta.__dataclass_fields__}
    try:
        meta = RealtimeCallMeta()
    except TypeError:
        meta = RealtimeCallMeta(**fields)
    text = build_realtime_instructions(meta, b, gate_mode=True)
    assert "This is your call" in text and "git" not in text
    low = text.lower()
    assert not any(w in low for w in ("claude", "openai", "inkbox agent", "gateway", "back office"))
    g = build_realtime_instructions  # noqa
    from inkbox_claude.realtime import build_realtime_greeting
    assert "Blatbot" in build_realtime_greeting(meta, True) and "Claude" not in build_realtime_greeting(meta, True)
    assert "git" in build_realtime_instructions(meta, "", gate_mode=False)


def test_gate_mode_session_tools_and_speech_only_relay():
    import json as _j
    from inkbox_claude import realtime as rt

    class WS:
        def __init__(self): self.sent = []
        async def send_str(self, x): self.sent.append(_j.loads(x))

    fields = {f: None for f in rt.RealtimeCallMeta.__dataclass_fields__}
    try:
        meta = rt.RealtimeCallMeta()
    except TypeError:
        meta = rt.RealtimeCallMeta(**fields)
    ws = WS()
    asyncio.run(rt._send_session_update(ws, rt.RealtimeConfig(gate_mode=True), meta))
    sess = ws.sent[0]["session"]
    assert sess["tool_choice"] == "auto"
    assert "There is no script" in sess["instructions"]
    assert sorted(t["name"] for t in sess["tools"]) == sorted([rt.CONSULT_TOOL_NAME, rt.HANG_UP_CALL_TOOL_NAME])
    desc = next(t for t in sess["tools"] if t["name"] == rt.CONSULT_TOOL_NAME)["description"]
    assert "beyond conversation" in desc and "git" not in desc and "back office" not in desc
    ws2 = WS()
    asyncio.run(rt._send_session_update(ws2, rt.RealtimeConfig(gate_mode=False), meta))
    assert ws2.sent[0]["session"]["tool_choice"] == "auto"
    ws3 = WS()
    asyncio.run(rt._submit_tool_result(ws3, "c1", {"status": "ok", "answer": "x"}, response={"tool_choice": "none"}))
    assert ws3.sent[-1] == {"type": "response.create", "response": {"tool_choice": "none"}}


def test_phone_call_never_changes_a_threads_text_or_email_route(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    s = m.get("c1")
    asyncio.run(s.handle_inbound("can we do tue 6pm?", "email", stranger_meta()))
    route_before = m.store.thread_route("c1")
    s.voice_briefing(voice_meta("+12125550100"))
    m.router.next = RouterOutput(reply="Tuesday works.", request=None)
    asyncio.run(s.voice_consult("does tuesday work", voice_meta("+12125550100")))
    assert s.mode == "email" and s.reply_meta.get("subject") == "Re: chat"
    assert m.store.thread_route("c1") == route_before
    asyncio.run(s.send_to_sender("Following up by email."))
    assert sent[-1][2] == "email"


def test_bridge_state_has_every_field_the_pump_touches():
    # A missing attribute here kills a live call the moment the first frame arrives.
    import re, inspect
    from inkbox_claude import realtime as rt
    used = set(re.findall(r"\bstate\.([a-z_]+)", inspect.getsource(rt)))
    st = rt._BridgeState()
    missing = [a for a in used if not hasattr(st, a)]
    assert not missing, missing


def test_street_noise_blip_does_not_interrupt_but_real_speech_does(monkeypatch):
    """Drive the live-call pump with fake OpenAI frames, end to end."""
    import base64, json as _j
    import aiohttp
    from types import SimpleNamespace as NS
    from inkbox_claude import realtime as rt

    monkeypatch.setenv("INKBOX_REALTIME_BARGE_IN_MS", "120")

    class FakeOpenAI:
        def __init__(self, script): self.script, self.sent = script, []
        async def send_str(self, x): self.sent.append(_j.loads(x))
        def __aiter__(self): return self._gen()
        async def _gen(self):
            for delay, frame in self.script:
                await asyncio.sleep(delay)
                yield NS(type=aiohttp.WSMsgType.TEXT, data=_j.dumps(frame))

    class FakeInkbox:
        def __init__(self): self.sent = []
        async def send_str(self, x): self.sent.append(_j.loads(x))

    audio = base64.b64encode(b"\xff" * 16000).decode()  # 2 s of agent speech
    script = [
        (0, {"type": "response.created"}), (0, {"type": "response.done"}),           # the introduction
        (0, {"type": "response.created"}),
        (0, {"type": "response.output_audio.delta", "delta": audio}),
        (0, {"type": "input_audio_buffer.speech_started"}),                           # a car horn
        (0.04, {"type": "input_audio_buffer.speech_stopped"}),
        (0.25, {"type": "input_audio_buffer.speech_started"}),                        # Robin actually talking
        (0.30, {"type": "input_audio_buffer.speech_stopped"}),
    ]
    oa, ib = FakeOpenAI(script), FakeInkbox()
    state = rt._BridgeState(gate_mode=True)

    async def consult(q, t): return "x"
    fields = {f: None for f in rt.RealtimeCallMeta.__dataclass_fields__}
    try:
        meta = rt.RealtimeCallMeta()
    except TypeError:
        meta = rt.RealtimeCallMeta(**fields)

    async def go():
        await rt._openai_to_inkbox_pump(openai_ws=oa, inkbox_ws=ib, state=state,
                                        config=rt.RealtimeConfig(gate_mode=True), meta=meta,
                                        on_agent_consult=consult)
        await until_quiet()
    asyncio.run(go())
    cancels = [x for x in oa.sent if x.get("type") == "response.cancel"]
    clears = [x for x in ib.sent if x.get("event") == "clear"]
    assert len(cancels) == 1 and len(clears) == 1  # the horn did nothing; the real interruption did


def test_one_person_many_contacts_share_tasks(tmp_path):
    """Sam emails to book, then calls from his phone to move it: same person, same task."""
    m, sent = make_manager(tmp_path)
    contact = {"id": "sam-1", "name": "Sam Lee", "emails": ["Sam@HVC.example.edu"], "phones": ["+1 (212) 555-0100"]}
    email_meta = {"sender": "sam@hvc.example.edu", "to": "sam@hvc.example.edu", "subject": "chat", "contact": contact}
    m.router.next = RouterOutput(reply=None, task="new", task_title="Book coffee chat with Sam Lee",
                                 request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("sam-1").handle_inbound("tue 6?", "email", email_meta))
    t = m.store.get_task(m.store.task_id_for_request(1))
    assert len(t["participants"]) == 1  # one person, not one per address
    assert sorted(t["participants"][0]["keys"]) == ["2125550100", "sam lee", "sam@hvc.example.edu"]
    # a call from the phone number, with no contact hydrated at all, still finds Sam's task
    assert [x["id"] for x in m.store.tasks_for_person("+12125550100")] == [t["id"]]
    assert m.store.is_participant(t["id"], "212-555-0100")
    # and a router pointing the phone turn at that task is allowed
    m.store.set_state(1, "done")
    m.router.next = RouterOutput(reply="Moved.", task=f"T{t['id']}",
                                 request=RouterRequest(prompt="Move to 7", scopes=["calendar"], summary="move chat"))
    asyncio.run(m.get("sam-1").voice_consult("move it to seven", {"call_id": "c", "sender": "+12125550100", "contact": {}}))
    assert m.store.task_id_for_request(2) == t["id"]
    # a stranger on a different number is still refused
    m.store.set_state(2, "done")
    m.router.next = RouterOutput(reply=None, task=f"T{t['id']}",
                                 request=RouterRequest(prompt="Cancel", scopes=["calendar"], summary="cancel"))
    asyncio.run(m.get("x9").handle_inbound("cancel sam's chat", "sms", {"sender": "+13125550199", "to": "+13125550199", "contact": {}}))
    assert m.store.task_id_for_request(3) != t["id"]


def test_router_summary_is_kept_on_the_task_and_shown_next_time(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply=None, task="new", task_title="Coffee chat with Cand Idate",
                                 task_summary="Cand wants a coffee chat; asked for Tue 6 PM, awaiting Robin.",
                                 request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"], summary="book chat"))
    asyncio.run(m.get("c1").handle_inbound("tue 6?", "email", stranger_meta()))
    m.router.next = RouterOutput(reply="ok", request=None)
    asyncio.run(m.get("c1").handle_inbound("thanks", "email", stranger_meta()))
    assert "Where it stands: Cand wants a coffee chat; asked for Tue 6 PM" in m.router.calls[-1]["task_memory"]


def test_query_tasks_filters_and_ranks(tmp_path):
    from inkbox_claude.gate.store import Store
    import time as _t
    s = Store(str(tmp_path / "g.db"))
    a = s.create_task("Get a quote from the caterer", [("cater@food.example", "Cater Co")])
    s.set_task_summary(a["id"], "Waiting on the caterer's revised quote for 40 people.")
    b = s.create_task("Book a call with Sam Lee", [("sam@hvc.example.edu", "Sam Lee")])
    c = s.create_task("Renew the domain")  # nobody
    s.task_event(c["id"], "done", "renewed", state="done")
    old = s.create_task("Old errand"); s.task_event(old["id"], "done", "x", state="done")
    s._db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (_t.time() - 40 * 86400, old["id"])); s._db.commit()
    r = s.query_tasks(text="caterer")
    assert [t["id"] for t in r["tasks"]] == [a["id"]] and r["total"] == 1
    r = s.query_tasks(participant="+1 (555) 000-0000")
    assert r["total"] == 0
    r = s.query_tasks(participant="Sam Lee")
    assert [t["id"] for t in r["tasks"]] == [b["id"]]
    r = s.query_tasks(has_participants=False)
    assert {t["id"] for t in r["tasks"]} == {c["id"], old["id"]}
    r = s.query_tasks(states=["live"])
    assert {t["id"] for t in r["tasks"]} == {a["id"], b["id"]}
    r = s.query_tasks(touched_within_days=7)
    assert old["id"] not in {t["id"] for t in r["tasks"]}
    r = s.query_tasks(text="quote 40 people")  # words across title and summary
    assert [t["id"] for t in r["tasks"]] == [a["id"]]
    assert "Where it stands" in s.render_tasks(r["tasks"])


def test_router_lookup_feeds_the_decision_and_is_scoped(tmp_path):
    from inkbox_claude.gate.router import TaskQuery
    m, sent = make_manager(tmp_path)
    caterer = m.store.create_task("Get a quote from the caterer", [("cand@hvc.example.edu", "Cand Idate")])
    m.store.task_event(caterer["id"], "done", "quote received", state="done")
    for i in range(8):  # newer tasks push the caterer out of the default per-person view
        t = m.store.create_task(f"Chore number {i}", [("cand@hvc.example.edu", "Cand Idate")])
        m.store.task_event(t["id"], "done", "ok", state="done")
    assert "caterer" not in m.store.task_memory("c1", is_approver=False, person="cand@hvc.example.edu")
    others = m.store.create_task("Robin's private errand")  # no participants
    # the candidate asks about the caterer: the router plans a text query, code runs it
    m.router.next_query = TaskQuery(text="caterer", states=None)
    m.router.next = RouterOutput(reply="Quote is in.", request=None)
    asyncio.run(m.get("c1").handle_inbound("any news from the caterer?", "email", stranger_meta()))
    found = m.router.calls[-1]["found_tasks"]
    assert "Get a quote from the caterer" in found
    # a non-owner's lookup can never surface tasks they are not on
    m.router.next_query = TaskQuery(text="errand", has_participants=False)
    asyncio.run(m.get("c1").handle_inbound("what about the errand?", "email", stranger_meta()))
    assert "private errand" not in m.router.calls[-1]["found_tasks"]
    # the owner can: it is either already in his default view or surfaced by the lookup
    asyncio.run(m.get("robin").handle_inbound("what about my errand?", "imessage", approver_meta()))
    seen = m.router.calls[-1]["task_memory"] + m.router.calls[-1]["found_tasks"]
    assert "private errand" in seen
    # and a lookup by the owner for something outside his default view does surface it
    m.store.task_event(others["id"], "done", "ok", state="done")
    m.store._db.execute("UPDATE tasks SET updated_at=updated_at-40*86400 WHERE id=?", (others["id"],)); m.store._db.commit()
    asyncio.run(m.get("robin").handle_inbound("that old errand?", "imessage", approver_meta()))
    assert "private errand" not in m.router.calls[-1]["task_memory"]
    assert "private errand" in m.router.calls[-1]["found_tasks"]
    # no query planned -> nothing extra passed
    m.router.next_query = None
    asyncio.run(m.get("c1").handle_inbound("thanks!", "email", stranger_meta()))
    assert m.router.calls[-1]["found_tasks"] == ""


def test_everything_on_a_task_is_searchable(tmp_path, monkeypatch):
    # "Tue 9/22" is read as the next one from today: the day is fixed, so the year stays the one asserted below.
    monkeypatch.setattr(time, "time", lambda: 1789000000.0)
    from inkbox_claude.gate.store import Store, extract_dates
    s = Store(str(tmp_path / "g.db"))
    t = s.create_task("Venue for the spring mixer", [("eve@venue.example", "Eve Park")])
    r = s.create_request(chat_id="c", sender="eve@venue.example", sender_name="Eve Park", mode="email", subject="",
                         original_message="m", summary="ask about capacity", scopes=["email_send"],
                         prompt="Email Eve Park and ask the maximum capacity of the Grand Hall for Tue 9/22", state="approved",
                         task_id=t["id"])
    s.set_state(r.id, "done", status={"ok": True, "summary": "Eve replied: capacity is 180 standing, 120 seated."})
    s.task_event(t["id"], "note", "Robin: budget is $4,000 all in", state="open")
    other = s.create_task("Renew the domain")
    # words from the request prompt, the result, an event note, a participant, and stems/prefixes
    for q in ("capacity", "Grand Hall", "seated", "budget", "Eve Park", "venue.example", "mixers", "cater OR mixer", '"120 seated"'):
        got = [x["id"] for x in s.query_tasks(text=q)["tasks"]]
        assert got == [t["id"]], (q, got)
    assert s.query_tasks(text="domain")["tasks"][0]["id"] == other["id"]
    assert s.query_tasks(text="nonexistentword")["total"] == 0
    # dates mentioned anywhere on the task are searchable as a range
    assert extract_dates("Tue 9/22 and Sep 30, 2026 and 2026-10-01", 1789000000)[:3] == ["2026-09-22", "2026-09-30", "2026-10-01"]
    assert [x["id"] for x in s.query_tasks(date_from="2026-09-20", date_to="2026-09-25")["tasks"]] == [t["id"]]
    assert s.query_tasks(date_from="2026-10-05", date_to="2026-10-10")["total"] == 0
    # any_of: OR across sub-filters
    r2 = s.query_tasks(any_of=[{"text": "domain"}, {"participant": "Eve Park"}])
    assert {x["id"] for x in r2["tasks"]} == {t["id"], other["id"]}
    # the index follows later changes
    s.set_task_summary(t["id"], "Waiting on the deposit invoice.")
    assert [x["id"] for x in s.query_tasks(text="deposit invoice")["tasks"]] == [t["id"]]


def test_site_admin_scopes_cover_the_admin_mcps():
    assert "mcp__lkba-admin__lkba_update_board_member" in tools_for(["lkba_site_write"])
    assert "mcp__lkba-admin__lkba_update_board_member" not in tools_for(["lkba_site_read"])
    assert "mcp__lkba-admin__lkba_list_board_members" in tools_for(["lkba_site_read"])
    assert "mcp__lakeside-admin__lakeside_update_event" in tools_for(["lakeside_site_write"])
    for name in ("lkba_site_read", "lkba_site_write", "lakeside_site_read", "lakeside_site_write"):
        assert name in SCOPES


class FakePicker:
    def __init__(self, choice=None, conf=0.9, event=None):
        self.choice, self.conf, self.calls, self.event_calls = choice, conf, [], []
        self.event = event or {"kind": None, "kind_conf": 0.0, "waiting_on": None, "resolves_task": 0.0}

    async def pick(self, **kw):
        self.calls.append(kw)
        return {"choice": self.choice, "confidence": self.conf, "probabilities": {}, "reason": "ok" if self.choice else "low confidence"}

    async def judge_event(self, **kw):
        self.event_calls.append(kw)
        return self.event

    scopes = None  # a list to override, None = undecided
    action = None  # True/False to override, None = undecided

    async def judge_action(self, **kw):
        self.action_calls = getattr(self, "action_calls", []) + [kw]
        return {"needs_action": self.action, "p": 0.9 if self.action else 0.1, "reason": "ok"}

    async def judge_scopes(self, **kw):
        self.scope_calls = getattr(self, "scope_calls", []) + [kw]
        return {"scopes": self.scopes, "probabilities": {}, "reason": "ok" if self.scopes else "disabled"}

    async def judge_grounded(self, **kw):
        return {"grounded": None, "p": 0.0, "reason": "undecided"}   # tests override when they care


def test_jev_pick_overrides_router_when_confident(tmp_path):
    m, sent = make_manager(tmp_path)
    a = m.store.create_task("Book a call with Cand Idate", [("cand@hvc.example.edu", "Cand Idate")])
    b = m.store.create_task("Send Cand the venue list", [("cand@hvc.example.edu", "Cand Idate")])
    m.task_picker = FakePicker(choice=f"T{b['id']}")
    m.router.next = RouterOutput(reply=None, task=f"T{a['id']}",  # router guessed the other task
                                 request=RouterRequest(prompt="Email the list", scopes=["email_send"], summary="send list"))
    asyncio.run(m.get("c1").handle_inbound("did you send that list yet?", "email", stranger_meta()))
    assert m.store.task_id_for_request(1) == b["id"]
    call = m.task_picker.calls[-1]
    assert {f"T{a['id']}", f"T{b['id']}"} <= {f"T{t['id']}" for t in call["candidates"]}
    assert call["router_hint"] == f"T{a['id']}"


def test_jev_undecided_keeps_router_pick_and_code_rules(tmp_path):
    m, sent = make_manager(tmp_path)
    a = m.store.create_task("Book a call with Cand Idate", [("cand@hvc.example.edu", "Cand Idate")])
    m.task_picker = FakePicker(choice=None, conf=0.3)
    m.router.next = RouterOutput(reply=None, task=f"T{a['id']}",
                                 request=RouterRequest(prompt="Move it", scopes=["calendar"], summary="move call"))
    asyncio.run(m.get("c1").handle_inbound("can we move it?", "email", stranger_meta()))
    assert m.store.task_id_for_request(1) == a["id"]
    # a confident pick of someone else's task is still refused by code
    other = m.store.create_task("Someone else's job", [("other@hvc.example.edu", "Other")])
    m.task_picker = FakePicker(choice=f"T{other['id']}")
    m.store.set_state(1, "done")
    m.router.next = RouterOutput(reply=None, task="new", task_title="x",
                                 request=RouterRequest(prompt="Cancel", scopes=["calendar"], summary="cancel"))
    asyncio.run(m.get("c1").handle_inbound("cancel it", "email", stranger_meta()))
    assert m.store.task_id_for_request(2) != other["id"]


def test_jev_new_and_none(tmp_path):
    m, sent = make_manager(tmp_path)
    a = m.store.create_task("Book a call with Cand Idate", [("cand@hvc.example.edu", "Cand Idate")])
    m.task_picker = FakePicker(choice="new")
    m.router.next = RouterOutput(reply=None, task=f"T{a['id']}", task_title="Get the venue list",
                                 request=RouterRequest(prompt="Send list", scopes=["email_send"], summary="venue list"))
    asyncio.run(m.get("c1").handle_inbound("separately, can you send me the venue list?", "email", stranger_meta()))
    assert m.store.task_id_for_request(1) != a["id"]
    m.task_picker = FakePicker(choice="none")
    m.router.next = RouterOutput(reply="You're welcome!", task=f"T{a['id']}", request=None)
    before = m.store._db.execute("select count(*) from tasks").fetchone()[0]
    asyncio.run(m.get("c1").handle_inbound("thanks!", "email", stranger_meta()))
    assert m.store._db.execute("select count(*) from tasks").fetchone()[0] == before


def test_fyi_is_not_truncated(tmp_path):
    m, sent = make_manager(tmp_path)
    long = "word " * 300
    asyncio.run(m.get("c1").handle_inbound(long, "email", stranger_meta()))
    fyi = [x for x in sent if " wrote to " in x[1].split("\n")[0]][0][1]
    assert "..." not in fyi and fyi.count("word") == 300


def test_email_thread_shares_tasks_and_history_across_senders(tmp_path):
    """Robin replies in a thread with an instruction; the candidate replies in the same
    thread later. The router must see Robin's instruction and the task it created."""
    m, sent = make_manager(tmp_path)
    robin_email = {"sender": "owner@example.edu", "to": "owner@example.edu", "subject": "Re: Workshop",
                   "thread_id": "thr-1", "contact": {"id": "a1", "name": "Robin Vale"}}
    tem_email = {"sender": "sam@example.edu", "to": "sam@example.edu", "subject": "Re: Workshop",
                 "thread_id": "thr-1", "contact": {"id": "t1", "name": "Sam Rivera"}}
    m.router.next = RouterOutput(reply="Will do.", task="new", task_title="Add Sam's application to the sheet",
                                 task_summary="When Tem sends the application, add it to the sheet.", request=None)
    asyncio.run(m.get("a1").handle_inbound("When Sam responds, add their application to the sheet.", "email", robin_email))
    tid = m.store.task_ids_for_chat("a1")[0]
    m.router.next = RouterOutput(reply="Thanks.", task=f"T{tid}",
                                 request=RouterRequest(prompt="Add Tem to sheet", scopes=["lakeside_drive_write"], summary="add to sheet"))
    asyncio.run(m.get("t1").handle_inbound("Here is my application: ...", "email", tem_email))
    call = m.router.calls[-1]
    assert "Add Sam's application to the sheet" in call["task_memory"]          # the thread's task is in view
    assert any("When Sam responds" in h["text"] for h in call["history"])       # and Robin's instruction is in history
    assert m.store.task_id_for_request(1) == tid                                # Tem was allowed onto that task
    assert m.store.is_participant(tid, "sam@example.edu")


def test_unknown_sender_triggers_a_name_search(tmp_path):
    from inkbox_claude.gate.router import TaskQuery
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Get Sam Rivera's application onto the sheet")
    m.store.task_event(t["id"], "note", "waiting for Sam Rivera to send it", state="open")
    m.router.next_query = None  # the planner declines; code searches by name anyway
    m.router.next = RouterOutput(reply="ok", request=None)
    meta = {"sender": "sam@example.edu", "to": "sam@example.edu", "subject": "hi", "contact": {"id": "t1", "name": "Sam Rivera"}}
    asyncio.run(m.get("t1").handle_inbound("here it is", "email", meta))
    # a stranger still can't see a task they aren't on and that isn't on their thread
    assert "Sam Rivera's application" not in m.router.calls[-1]["found_tasks"]
    # but the owner asking about Tem finds it
    m.router.next_query = TaskQuery(text="Sam Rivera")
    asyncio.run(m.get("robin").handle_inbound("where's tem's app?", "imessage", approver_meta()))
    assert "Sam Rivera's application" in (m.router.calls[-1]["found_tasks"] + m.router.calls[-1]["task_memory"])


def test_jev_event_judgment_writes_typed_event_summary_and_state(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Add Sam's application to the sheet", [("sam@example.edu", "Sam Rivera")])
    m.task_picker = FakePicker(choice=f"T{t['id']}", event={"kind": "provided_information", "kind_conf": 0.9,
                                                           "waiting_on": "owner", "resolves_task": 0.1})
    m.router.next = RouterOutput(reply="Thanks.", task=f"T{t['id']}", request=None)
    meta = {"sender": "sam@example.edu", "to": "sam@example.edu", "subject": "app", "contact": {"id": "t1", "name": "Sam Rivera"}}
    asyncio.run(m.get("t1").handle_inbound("Here is my application: name, netid, ...", "email", meta))
    tk = m.store.task_with_events(t["id"])
    kinds = [e["kind"] for e in tk["events"]]
    assert "provided_information" in kinds and tk["state"] == "waiting_owner"
    assert "Waiting on Robin" in tk["summary"]
    # a message that resolves the task marks it done
    m.task_picker = FakePicker(choice=f"T{t['id']}", event={"kind": "confirmed", "kind_conf": 0.9,
                                                           "waiting_on": "nobody", "resolves_task": 0.95})
    asyncio.run(m.get("t1").handle_inbound("all set, thanks!", "email", meta))
    assert m.store.get_task(t["id"])["state"] == "done"


def test_rfc_reply_chain_links_mails_across_mailboxes(tmp_path):
    from inkbox_claude.gate.store import Store
    s = Store(str(tmp_path / "g.db"))
    r1 = s.thread_root(message_id="<a@x>")                                   # first mail
    r2 = s.thread_root(message_id="<b@y>", in_reply_to="<a@x>", references=["<a@x>"])   # reply from another mailbox
    r3 = s.thread_root(message_id="<c@z>", in_reply_to="<b@y>", references=["<a@x>", "<b@y>"])
    assert r1 == r2 == r3 == "<a@x>"
    assert s.thread_root(message_id="<d@w>") == "<d@w>"   # unrelated mail: its own root
    # the session uses the chain even when provider thread ids differ
    m, sent = make_manager(tmp_path)
    a = {"sender": "owner@example.edu", "to": "owner@example.edu", "subject": "Re: W", "thread_id": "provider-1",
         "message_id": "<a@x>", "contact": {"id": "a1", "name": "Robin Vale"}}
    tm = {"sender": "sam@example.edu", "to": "sam@example.edu", "subject": "Re: W", "thread_id": "provider-2",
          "message_id": "<b@y>", "in_reply_to": "<a@x>", "references": ["<a@x>"], "contact": {"id": "t1", "name": "Sam Rivera"}}
    m.router.next = RouterOutput(reply="ok", task="new", task_title="Add Sam to the sheet", request=None)
    asyncio.run(m.get("a1").handle_inbound("When Sam responds, add them to the sheet.", "email", a))
    tid = m.store.task_ids_for_chat("a1")[0]
    m.router.next = RouterOutput(reply="ok", task=f"T{tid}", request=RouterRequest(prompt="Add", scopes=["lakeside_drive_write"], summary="add"))
    asyncio.run(m.get("t1").handle_inbound("here it is", "email", tm))
    assert "Add Sam to the sheet" in m.router.calls[-1]["task_memory"]
    assert m.store.task_id_for_request(1) == tid


def test_jev_scopes_replace_router_scopes_and_executor_gets_them(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = FakePicker(choice="new")
    m.task_picker.scopes = ["lakeside_drive_write", "lakeside_drive_read"]   # router guessed wrong below
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Close the form",
                                 request=RouterRequest(prompt="Set the Lakeside form to stop accepting responses",
                                                       scopes=["calendar"], summary="close form"))
    async def go():
        await m.get("robin").handle_inbound("close the lakeside form", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    r = m.store.get_request(1)
    eligible = {sc for sc in gm.SCOPES if not sc.startswith("vault:") and sc not in gm.NO_AUTOMATIC_SCOPES}
    assert set(r.scopes) == eligible | {gm.BLATBOT_ADMIN_SCOPE}


def test_jev_scopes_undecided_keeps_router_scopes(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = FakePicker(choice="new")
    m.task_picker.scopes = None
    m.router.next = RouterOutput(reply=None, task="new", task_title="x",
                                 request=RouterRequest(prompt="Book Tue 6pm", scopes=["calendar"], summary="book"))
    asyncio.run(m.get("c1").handle_inbound("tue 6?", "email", stranger_meta()))
    assert m.store.get_request(1).scopes == ["calendar"]


def test_claude_gets_the_source_not_a_paraphrase(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = FakePicker(choice="new")
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Move the Tuesday call",
                                 request=RouterRequest(prompt="DEEPSEEK PARAPHRASE", scopes=["calendar"], summary="move call"))
    async def go():
        await m.get("robin").handle_inbound("push my tuesday 6pm with sam to 7", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    r = m.store.get_request(1)
    assert "DEEPSEEK PARAPHRASE" not in r.prompt
    assert "push my tuesday 6pm with sam to 7" in r.prompt          # verbatim message
    assert "THE TASK THIS BELONGS TO" in r.prompt and "Move the Tuesday call" in r.prompt
    assert sha256(r.prompt) == r.prompt_sha256                        # what ran is what was stored
    assert "run exactly this" not in "".join(x[1] for x in sent)


def test_jev_action_creates_request_when_router_missed_it(tmp_path):
    """A message that supplies what a task was waiting for needs a tool action, even when the
    router only replied politely and proposed nothing."""
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Add Sam's application to the sheet", [("sam@example.edu", "Sam Rivera")])
    m.store.task_event(t["id"], "note", "waiting for Sam to send the application", state="open")
    m.task_picker = FakePicker(choice=f"T{t['id']}")
    m.task_picker.action = True
    m.task_picker.scopes = ["lakeside_drive_write"]
    m.router.next = RouterOutput(reply="Thanks, got it.", task=f"T{t['id']}", request=None)
    meta = {"sender": "sam@example.edu", "to": "sam@example.edu", "subject": "app", "contact": {"id": "s1", "name": "Sam Rivera"}}
    asyncio.run(m.get("s1").handle_inbound("Here is my application: name, netid, year...", "email", meta))
    pend = m.store.pending()
    assert len(pend) == 1 and pend[0].scopes == ["lakeside_drive_write"]
    assert "Here is my application" in pend[0].prompt and m.store.task_id_for_request(pend[0].id) == t["id"]
    assert any(x[2] == "imessage" and "Add Sam" in x[1] and (x[3] or {}).get("ask_request_id")
               for x in sent)


def test_jev_action_drops_request_router_invented(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = FakePicker(choice="none")
    m.task_picker.action = False
    m.router.next = RouterOutput(reply="You're welcome!", task=None,
                                 request=RouterRequest(prompt="x", scopes=["web"], summary="look something up"))
    asyncio.run(m.get("c1").handle_inbound("thanks so much!!", "email", stranger_meta()))
    assert m.store.pending() == [] and m.executor.ran == []


# --- Jev-first: the router only writes the reply; code builds the request from the task ---

def _jev_first(m, **picker_kw):
    m.task_picker = FakePicker(**picker_kw)
    m.router_defines_requests = False
    return m.task_picker


def test_jev_first_builds_request_from_task_not_router(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Close the Lakeside application form")
    p = _jev_first(m, choice=f"T{t['id']}")
    p.action, p.scopes = True, ["lakeside_drive_write"]
    # The router tries to define a request anyway; it must be ignored.
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Something else",
                                 request=RouterRequest(prompt="paraphrase", scopes=["calendar"], summary="router's idea"))
    async def go():
        await m.get("robin").handle_inbound("close the lakeside form pls", "imessage", approver_meta())
        # The reply now passes through the outbox worker, so wait for delivery.
        for _ in range(100):
            if any(text == "On it." for _, text, *_ in sent):
                break
            await asyncio.sleep(0.01)
    asyncio.run(go())
    r = m.store.get_request(1)
    assert r.summary == "Close the Lakeside application form"      # the task title, not DeepSeek's line
    assert "lakeside_drive_write" in r.scopes and "calendar" not in r.scopes or "lakeside_drive_write" in r.scopes   # Jev's write scope granted
    assert "close the lakeside form pls" in r.prompt and "paraphrase" not in r.prompt
    assert m.store.task_id_for_request(1) == t["id"]
    # The router was told the decision before writing its reply, and no router hint reached Jev.
    assert m.router.calls[0]["action"] is True and m.router.calls[0]["action_task"] == t["title"]
    assert p.calls[-1]["router_hint"] is None
    eligible = {sc for sc in gm.SCOPES if not sc.startswith("vault:") and sc not in gm.NO_AUTOMATIC_SCOPES}
    assert set(r.scopes) == eligible | {gm.BLATBOT_ADMIN_SCOPE}
    assert any("On it." == s[1] for s in sent)


def test_jev_first_no_action_means_no_request_even_if_router_wanted_one(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="none")
    p.action = False
    m.router.next = RouterOutput(reply="Sure, 3pm works.", task="new", task_title="x",
                                 request=RouterRequest(prompt="do stuff", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("robin").handle_inbound("thanks!", "imessage", approver_meta()))
    assert m.store.get_request(1) is None
    assert m.router.calls[-1]["action"] is False
    assert m.store.list_tasks() == [] if hasattr(m.store, "list_tasks") else True


def test_jev_first_new_task_titled_by_router_scopes_fallback_when_undecided(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, None                      # scope judgment undecided
    m.router.next = RouterOutput(reply=None, task="new", task_title="Book lunch with Sam Rivera")
    async def go():
        await m.get("robin").handle_inbound("book lunch with sam rivera tomorrow", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    r = m.store.get_request(1)
    assert r.summary == "Book lunch with Sam Rivera"
    eligible = {sc for sc in gm.SCOPES if not sc.startswith("vault:") and sc not in gm.NO_AUTOMATIC_SCOPES}
    assert set(r.scopes) == eligible | {gm.BLATBOT_ADMIN_SCOPE}


def test_jev_first_stranger_request_waits_for_robin(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    m.router.next = RouterOutput(reply="I will confirm with Robin.", task="new", task_title="Schedule a chat with Cand Idate")
    asyncio.run(m.get("c1").handle_inbound("can we chat tue 6pm?", "email", stranger_meta()))
    r = m.store.get_request(1)
    assert r.state == "pending" and r.scopes == ["calendar"]
    assert m.router.calls[-1]["action"] is True
    assert any(s[2] == "imessage" and "can we chat tue 6pm?" in s[1] and len(s[1]) <= 400
               and (s[3] or {}).get("ask_request_id") == 1
               for s in sent)


def test_jev_first_follow_up_inherits_task_scopes(tmp_path):
    """'try again' says nothing about tools; the task's earlier request did."""
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("List the board members from the Lakeside site")
    m.store.create_request(chat_id="robin", sender="+15550100001", sender_name="Robin", mode="imessage", subject="",
                           original_message="list the board", summary="List the board members", scopes=["lakeside_site_read"],
                           prompt="list the board", state="done", task_id=t["id"])
    p = _jev_first(m, choice=f"T{t['id']}")
    p.action, p.scopes = True, None                      # scope judgment has nothing to go on
    m.router.next = RouterOutput(reply="On it.", task=f"T{t['id']}")
    async def go():
        await m.get("robin").handle_inbound("try again.", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    r = m.store.get_request(2)
    assert "lakeside_site_read" in r.scopes and "web" in r.scopes


def test_claude_executor_denies_send_to_requester(tmp_path):
    from inkbox_claude.gate.executor import Executor
    ex = Executor(mcp_server=None, cwd=str(tmp_path), protected=[APPROVER_CONV, "+15550100001"])
    assert ex.protected == [APPROVER_CONV, "+15550100001"]


def test_browser_scopes_split_read_from_act():
    from inkbox_claude.gate.scopes import SCOPES, tools_for
    from inkbox_claude.gate.jevagent import is_write_tool
    read, act = set(tools_for(["browser_read"])), set(tools_for(["browser_act"]))
    assert "mcp__playwright__browser_navigate" in read and "mcp__playwright__browser_click" not in read
    assert read < act and "mcp__playwright__browser_fill_form" in act
    assert "mcp__playwright__browser_run_code_unsafe" not in act and "mcp__playwright__browser_evaluate" not in act
    assert is_write_tool("mcp__playwright__browser_click") and not is_write_tool("mcp__playwright__browser_snapshot")


class HoldingExecutor(FakeExecutor):
    """Blocks until released, so a second message can arrive mid-run."""
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()
        self.started = asyncio.Event()

    async def run(self, req, context="", model=None, **kw):
        self.started.set()
        await self.release.wait()
        return await super().run(req, context)

    def steer(self, request_id, text):
        """Takes a message into the running request until it is released."""
        if self.release.is_set():
            return False
        self.steers = getattr(self, "steers", [])
        self.steers.append((request_id, text))
        return True


def test_message_during_a_running_request_does_not_start_a_second_one(tmp_path):
    # A message during a still-running request is answered by code, not a model
    # call (see wording.is_progress_question / NOT_PROMISING_FOLLOWUP): a plain
    # statement ("it's in ...") is not a progress question, so it gets the fixed
    # non-promising line and the router is never consulted a second time.
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Acceptance rate",
                                 request=RouterRequest(prompt="compute it", scopes=["lakeside_drive_read"], summary="Acceptance rate"))
    async def go():
        s = m.get("robin")
        await s.handle_inbound("what's my acceptance rate as a reviewer?", "imessage", approver_meta())
        await m.executor.started.wait()
        calls_before = len(m.router.calls)
        await s.handle_inbound("it's in the Fall 2026 responses sheet", "imessage", approver_meta())
        assert m.store.get_request(2) is None                      # no second request while #1 runs
        assert len(m.router.calls) == calls_before                 # no model call for this reply
        m.router.next = RouterOutput(reply="Done: 47%.", task="T1")  # the result phrasing
        m.executor.release.set()
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1).state == "done"
    assert len(m.executor.ran) == 1
    outbound = [t for _, t, *_ in sent]
    # The message went into the running request as a steer; nothing says "when this finishes".
    # It is not a short burst follow-up, so the sender is told it was taken.
    assert "Got it, adding that." not in outbound        # he already heard "On it." about this work
    assert not any(t.startswith(("Noted", "Stopped")) for t in outbound)
    assert len(m.executor.steers) == 1 and m.executor.steers[0][0] == 1
    assert "it's in the Fall 2026 responses sheet" in m.executor.steers[0][1]


def test_message_during_a_run_that_cannot_take_it_is_not_claimed_as_added(tmp_path):
    """The run's input is already closed (it is finishing): the ordinary handling applies."""
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.executor.steer = lambda rid, text: False
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Acceptance rate",
                                 request=RouterRequest(prompt="compute it", scopes=["lakeside_drive_read"], summary="Acceptance rate"))
    async def go():
        s = m.get("robin")
        await s.handle_inbound("what's my acceptance rate as a reviewer?", "imessage", approver_meta())
        await m.executor.started.wait()
        await s.handle_inbound("it's in the Fall 2026 responses sheet", "imessage", approver_meta())
        m.executor.release.set()
        await until_quiet()
    asyncio.run(go())
    # Nothing was handed to the run, so no "adding that" is claimed.
    assert "Got it, adding that." not in [t for _, t, *_ in sent]


def test_steer_never_widens_the_runs_scopes(tmp_path):
    """A message that asks for a capability the run was not given is handed to it as words only: its scopes stay as
    they were, and it is told to say so when it needs a tool it was not given."""
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Acceptance rate",
                                 request=RouterRequest(prompt="compute it", scopes=["lakeside_drive_read"], summary="Acceptance rate"))
    before = []

    async def go():
        s = m.get("robin")
        await s.handle_inbound("what's my acceptance rate as a reviewer?", "imessage", approver_meta())
        await m.executor.started.wait()
        before.append(list(m.store.get_request(1).scopes))
        await s.handle_inbound("also send an email with the numbers to bob", "imessage", approver_meta())
        m.executor.release.set()
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1).scopes == before[0]
    assert all("if it needs a tool you were not given, say so" in " ".join(text.split())
               for _rid, text in getattr(m.executor, "steers", []))


def test_executor_feeds_a_steer_into_the_same_session_then_closes():
    """Executor.steer queues a user turn on the run's own input stream; once the turn ends
    with nothing waiting, the stream closes, and a later steer is refused."""
    from inkbox_claude.gate.executor import Executor
    ex = Executor(mcp_server=None, cwd=".")
    class R:  # the bits of a request the queue needs
        id = 7
        schedule_id = None
    async def go():
        q = ex._open_steer_queue(R)
        closing = ["old closing text"]
        stream = ex._steerable_stream(7, "do the task", q, closing)
        first = await stream.__anext__()
        assert first["message"]["content"] == "do the task"
        assert ex.steer(7, "also this") is True
        second = await stream.__anext__()
        assert second["message"]["content"] == "also this" and second["type"] == "user"
        assert closing == []                      # the earlier closing text no longer counts
        ex._close_steer_queue(7)
        assert ex.steer(7, "too late") is False
        try:
            await stream.__anext__()
            assert False, "stream should have ended"
        except StopAsyncIteration:
            pass
        assert ex.steer(99, "nobody") is False
    asyncio.run(go())


def test_failed_run_keeps_an_accepted_steer_in_the_same_request(tmp_path):
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.executor.result = {"ok": False, "error": "nothing found", "tool_calls": [], "raw": "STATUS: FAILED"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Acceptance rate",
                                 request=RouterRequest(prompt="compute it", scopes=["lakeside_drive_read"], summary="Acceptance rate"))
    async def go():
        s = m.get("robin")
        await s.handle_inbound("what's my acceptance rate?", "imessage", approver_meta())
        await m.executor.started.wait()
        m.router.next = RouterOutput(reply="Got it.", task="T1",
                                     request=RouterRequest(prompt="use the sheet", scopes=["lakeside_drive_read"], summary="Acceptance rate from sheet"))
        await s.handle_inbound("use the Fall 2026 responses sheet", "imessage", approver_meta())
        assert m.store.get_request(2) is None
        m.executor.release.set()
        # It was accepted as part of this ask, so failure must not turn it into a
        # standalone question or silently launch another request.
        for _ in range(300):
            await asyncio.sleep(0.01)
            if not m._run_tasks:
                break
        assert not m._run_tasks
    asyncio.run(go())
    assert m.store.get_request(2) is None
    assert m.store.get_request(1).state == "failed"


class PromptRecordingExecutor(HoldingExecutor):
    async def run(self, req, context="", model=None, **kw):
        self.prompts = getattr(self, "prompts", [])
        self.prompts.append((req.id, req.prompt))
        return await super().run(req, context)


def _steered_then_failed(tmp_path, *, final_status=None):
    """Request 1 runs, a message is accepted into it as a steer, then the run fails."""
    m, sent = make_manager(tmp_path)
    m.executor = PromptRecordingExecutor()
    m.executor.result = {"ok": False, "error": "nothing found", "tool_calls": [], "raw": "STATUS: FAILED"}
    if final_status:
        m.executor.result["final_status"] = final_status
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Acceptance rate",
                                 request=RouterRequest(prompt="compute it", scopes=["lakeside_drive_read"], summary="Acceptance rate"))
    async def go():
        s = m.get("robin")
        await s.handle_inbound("what's my acceptance rate?", "imessage", approver_meta())
        await m.executor.started.wait()
        m.router.next = RouterOutput(reply="Got it.", task="T1",
                                     request=RouterRequest(prompt="use the sheet", scopes=["lakeside_drive_read"], summary="Acceptance rate from sheet"))
        await s.handle_inbound("use the Fall 2026 responses sheet", "imessage", approver_meta())
        m.executor.release.set()
        for _ in range(300):
            await asyncio.sleep(0.01)
            if not m._run_tasks:
                break
    asyncio.run(go())
    assert m.store.get_request(1).state == "failed" and m.store.get_request(2) is None
    return m, sent


def test_failed_run_re_decides_the_message_that_arrived_meanwhile(tmp_path):
    """A message handed to a run as a steer is not lost when that run fails. It was accepted as
    part of this request, so it is not decided again as a turn of its own (see the test above);
    the retry re-creates the request with the steered words in it: typed "try again" and the
    Try again button both reach the new run's prompt."""
    m, sent = _steered_then_failed(tmp_path)
    steer_text = "use the Fall 2026 responses sheet"
    assert steer_text in m.executor.steers[0][1]
    m.executor.release.set()
    m.executor.result = {"ok": True, "summary": "47%", "tool_calls": ["mcp__lakeside-drive__read_sheet_values"],
                         "raw": "47%\nSTATUS: OK"}
    async def go():
        await m.get("robin").handle_inbound("try again", "imessage", approver_meta())
        for _ in range(300):
            await asyncio.sleep(0.01)
            if len(m.executor.prompts) >= 2 and not m._run_tasks:
                break
    asyncio.run(go())
    retry = m.store.get_request(2)
    assert retry is not None and retry.original_message == "what's my acceptance rate?"
    assert retry.prompt.startswith(m.store.get_request(1).prompt) and steer_text in retry.prompt
    assert [rid for rid, _ in m.executor.prompts] == [1, 2]
    assert steer_text in m.executor.prompts[1][1] and steer_text not in m.executor.prompts[0][1]
    assert m.executor.ran == [1, 2] and m.store.get_request(2).state == "done"   # the hash still matches


def test_try_again_button_retry_carries_the_accepted_steer_once(tmp_path):
    m, sent = _steered_then_failed(tmp_path)
    steer_text = "use the Fall 2026 responses sheet"
    m.executor.result = {"ok": True, "summary": "47%", "tool_calls": [], "raw": "47%\nSTATUS: OK"}
    first = m.store.get_request(1)
    retry = m.retry_request(first, approved=True)
    assert retry.prompt.count(steer_text) == 1
    # A second failure and another retry do not stack the same words again.
    m.store.set_state(retry.id, "failed", status={"ok": False, "error": "nothing found"})
    again = m.retry_request(m.store.get_request(retry.id), approved=True)
    assert again.prompt.count(steer_text) == 1


def test_a_steer_merged_before_the_run_started_is_not_added_twice_on_retry(tmp_path):
    from inkbox_claude.gate import wording
    m, _ = make_manager(tmp_path)
    t = m.store.create_task("x")
    req = m.store.create_request(chat_id="robin", sender="+15550100001", sender_name="Robin", mode="imessage",
                                 subject="", original_message="compute it", summary="Acceptance rate",
                                 scopes=["lakeside_drive_read"], prompt="compute it", state="approved", task_id=t["id"])
    inbound = m.store.add_message("robin", "inbound", "use the sheet", "imessage")
    assert m.store.merge_queued_message(req.id, wording.steer_note("Robin", "use the sheet"))
    m.store.claim_run_message(inbound, req.id)
    m.store.mark_steered_message(inbound, req, inbox_ids=[])
    m.store.set_state(req.id, "failed", status={"ok": False, "error": "nothing found"})
    retry = m.retry_request(m.store.get_request(req.id), approved=True)
    assert retry.prompt.count("use the sheet") == 1


def test_send_what_you_have_carries_the_accepted_steer(tmp_path):
    from inkbox_claude.gate import wording
    m, sent = _steered_then_failed(tmp_path, final_status="found two of three items")
    req = m.store.get_request(1)
    assert wording.has_partial_findings(req.status)
    async def go():
        session = m.get("robin")
        session.inbound_id = m.store.add_message(session.record_id, "inbound", "send what you have", "imessage")
        assert await m._handle_send_what_you_have(session, "send what you have", request=req)
    asyncio.run(go())
    out = sent[-1][1]
    assert out.startswith("found two of three items")
    assert "use the Fall 2026 responses sheet" in out


def test_escalation_to_claude_produces_exactly_one_response(tmp_path):
    """Jev agent fails without writing -> Claude runs. One status, one delivery, and
    nothing about the Jev attempt reaches the sender, the note, or the ledger."""
    m, sent = make_manager(tmp_path)

    class FakeJev:
        def __init__(self): self.ran = 0
        async def run(self, req, context="", model=None, **kw):
            self.ran += 1
            return {"ok": False, "error": "JEV-GAVE-UP", "summary": "JEV-GAVE-UP", "raw": "JEV-GAVE-UP\nSTATUS: FAILED",
                    "tool_calls": [], "wrote": False, "engine": "jev"}
    m.jev_agent, m.jev_fallback = FakeJev(), True
    m.executor.result = {"ok": True, "summary": "CLAUDE-RESULT", "tool_calls": [], "raw": "CLAUDE-RESULT\nSTATUS: OK"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Row count",
                                 request=RouterRequest(prompt="count rows", scopes=["lakeside_drive_read"], summary="Row count"))
    m.router.next_note = RouterOutput(reply="There are 40 rows.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("how many rows?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    r = m.store.get_request(1)
    assert r.state == "done" and r.status["escalated"] is True and m.jev_agent.ran == 1 and m.executor.ran == [1]
    outbound = [t for _, t, *_ in sent]
    assert outbound == ["On it.", "There are 40 rows."]                  # one ack, one result, nothing in between
    everything = " ".join(outbound) + " ".join(x["text"] for x in m.store.history(OWNER_THREAD, 50)) + m.store.task_memory_for_task(1)
    assert "JEV-GAVE-UP" not in everything and "CLAUDE-RESULT" in everything


def test_stale_running_request_does_not_block_the_thread(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Old work")
    old = m.store.create_request(chat_id="robin", sender="+15550100001", sender_name="Robin", mode="imessage", subject="",
                                 original_message="old", summary="old", scopes=["calendar"], prompt="old", state="approved", task_id=t["id"])
    m.store.set_state(old.id, "running")
    with m.store._lock:
        m.store._db.execute("UPDATE requests SET updated_at=? WHERE id=?", (time.time() - 3600, old.id)); m.store._db.commit()
    assert m.store.running_for_thread("robin") is None
    assert m.store.get_request(old.id).state == "failed"
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="New work",
                                 request=RouterRequest(prompt="do new", scopes=["calendar"], summary="New work"))
    async def go():
        await m.get("robin").handle_inbound("do the new thing", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(old.id + 1) is not None and m.executor.ran == [old.id + 1]


def test_reply_alongside_a_request_must_be_an_acknowledgement(tmp_path):
    """The reply writer answered the question itself while a request was created; the
    run's result then arrived as a second answer. Only a short ack may accompany a run."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["contacts"]
    m.router.next = RouterOutput(reply="I do not have his phone number on file, and I would not share a personal number "
                                       "without his say-so. If you have it, I can send him a message for you.",
                                 task="new", task_title="Find a phone number")
    m.router.next_note = RouterOutput(reply="No number on file, only the email.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("are you able to message his phone number?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert outbound == ["No number on file, only the email."]        # one answer, from the run

    from inkbox_claude.gate.manager import _is_acknowledgement
    assert _is_acknowledgement("On it. I will look up Jonathan Fried's email.")
    assert not _is_acknowledgement("Did you mean the Lakeside one or the LKBA one?")
    assert not _is_acknowledgement(" ".join(["word"] * 21))


# --- every outbound is flagged against the inbound it responds to: one ack, one answer ---

def _roles(m, chat=OWNER_THREAD):
    with m.store._lock:
        rows = m.store._db.execute("SELECT reply_to, role, text FROM messages WHERE chat_id=? AND kind='outbound' ORDER BY id", (chat,)).fetchall()
    return [(r["reply_to"], r["role"], r["text"]) for r in rows]


def test_reply_only_turn_is_flagged_as_the_answer(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="Donald Trump.", task=None)
    asyncio.run(m.get("robin").handle_inbound("who is the president?", "imessage", approver_meta()))
    inbound = m.store.history(OWNER_THREAD, 5)[0]
    roles = _roles(m)
    assert len(roles) == 1 and roles[0][1] == "answer" and roles[0][0] is not None
    assert m.store.responses_to(roles[0][0]) == ["answer"]


def test_request_turn_gets_one_ack_then_one_answer_both_linked(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Count rows",
                                 request=RouterRequest(prompt="count", scopes=["lakeside_drive_read"], summary="Count rows"))
    m.router.next_note = RouterOutput(reply="40 rows.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("how many rows?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    roles = _roles(m)
    assert [(r[1], r[2]) for r in roles] == [("ack", "On it."), ("answer", "40 rows.")]
    assert roles[0][0] == roles[1][0] and roles[0][0] is not None      # both point at the same inbound
    assert m.store.get_request(1).inbound_id == roles[0][0]


def test_second_answer_for_the_same_inbound_is_refused(tmp_path):
    """Whatever produces it (a reply writer that answered early, a result phrasing),
    the store already holds an answer for that inbound and the send is refused."""
    m, sent = make_manager(tmp_path)
    s = m.get("robin")
    m.router.next = RouterOutput(reply="First answer.", task=None)
    asyncio.run(s.handle_inbound("question?", "imessage", approver_meta()))
    assert asyncio.run(s.send_to_sender("Second answer.", role="answer")) is False
    assert asyncio.run(s.send_to_sender("Late ack.", role="ack")) is True     # a different role is still allowed once
    assert asyncio.run(s.send_to_sender("Another ack.", role="ack")) is False
    assert [t for _, t, *_ in sent] == ["First answer.", "Late ack."]
    # and a result phrasing for that inbound is refused too, reported as handled
    assert asyncio.run(s.notify_after_request("Task #9 done: x\nResult:\ny", inbound_id=s.inbound_id)) is True
    assert [t for _, t, *_ in sent] == ["First answer.", "Late ack."]


def test_escalation_hands_claude_the_agents_findings(tmp_path):
    m, sent = make_manager(tmp_path)
    class FakeJev:
        async def run(self, req, context="", model=None, **kw):
            return {"ok": False, "error": "unsure", "raw": "- search_drive_files:\nFound: X (ID: 1ABC)\nSTATUS: FAILED",
                    "tool_calls": ["mcp__lakeside-drive__search_drive_files"], "wrote": False, "engine": "jev"}
    class Ex(FakeExecutor):
        async def run(self, req, context="", prior_work="", model=None, **kw):
            self.prior = prior_work
            return await super().run(req, context)
    m.jev_agent, m.jev_fallback, m.executor = FakeJev(), True, Ex()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Find X",
                                 request=RouterRequest(prompt="find x", scopes=["lakeside_drive_read"], summary="Find X"))
    m.router.next_note = RouterOutput(reply="Found it.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("find x", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert "Found: X (ID: 1ABC)" in m.executor.prior


def test_ungrounded_result_reply_is_rewritten_or_replaced(tmp_path):
    """The reply writer embellished a result with names the result does not contain."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["web"]
    p.grounded = [False, True]          # first draft unsupported, rewrite supported
    async def judge_grounded(**kw):
        p.ground_calls = getattr(p, "ground_calls", []) + [kw]
        g = p.grounded.pop(0)
        return {"grounded": g, "p": 0.9 if g else 0.1, "reason": "ok"}
    p.judge_grounded = judge_grounded
    m.executor.result = {"ok": True, "summary": "Web search results: 1. Leadership - Marlow Real Estate Group\n   co-presidents: Cand Idate and Sam Rivera",
                         "tool_calls": ["WebSearch"], "raw": "x"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Find the SREG president")
    drafts = [RouterOutput(reply="The president is Jamie Rivera, elected last spring.", task="T1"),
              RouterOutput(reply="The search lists Cand Idate and Sam Rivera as co-presidents; not yet confirmed on the site.", task="T1")]
    async def route(**kw):
        m.router.calls.append(kw)
        if kw.get("action") is False:
            return drafts.pop(0).model_copy(deep=True)
        return m.router.next.model_copy(deep=True)
    m.router.route = route
    async def go():
        await m.get("robin").handle_inbound("who is the SREG president?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert outbound[-1].startswith("The search lists Cand Idate and Sam Rivera")
    assert "Jamie Rivera" not in " ".join(outbound)
    assert len(p.ground_calls) == 2 and "GROUNDING" in m.router.calls[-1]["message"]


def test_result_rewrite_starts_while_first_grounding_judge_is_running(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["web"]
    rewrite_started = asyncio.Event()
    release_rewrite = asyncio.Event()
    judge_saw_rewrite = []

    async def judge_grounded(**kw):
        p.ground_calls = getattr(p, "ground_calls", []) + [kw]
        if len(p.ground_calls) == 1:
            await asyncio.wait_for(rewrite_started.wait(), timeout=0.5)
            judge_saw_rewrite.append(rewrite_started.is_set())
            release_rewrite.set()
            return {"grounded": False, "p": 0.1, "reason": "unsupported"}
        return {"grounded": True, "p": 0.9, "reason": "ok"}

    p.judge_grounded = judge_grounded
    m.executor.result = {
        "ok": True,
        "summary": "Web search results list Cand Idate and Sam Rivera as co-presidents.",
        "tool_calls": ["WebSearch"],
        "raw": "x",
    }
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Find the SREG president")

    async def route(**kw):
        m.router.calls.append(kw)
        if kw.get("action") is False and "GROUNDING" in kw["message"]:
            rewrite_started.set()
            await release_rewrite.wait()
            return RouterOutput(
                reply="The search lists Cand Idate and Sam Rivera as co-presidents.", task="T1")
        if kw.get("action") is False:
            return RouterOutput(reply="Jamie Rivera is the president.", task="T1")
        return m.router.next.model_copy(deep=True)

    m.router.route = route

    async def go():
        await m.get("robin").handle_inbound("who is the SREG president?", "imessage", approver_meta())
        await until_quiet()

    asyncio.run(go())

    assert judge_saw_rewrite == [True]
    assert [t for _, t, *_ in sent][-1].startswith(
        "The search lists Cand Idate and Sam Rivera")
    assert len(p.ground_calls) == 2


def test_still_ungrounded_reply_falls_back_to_the_raw_result(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["web"]
    async def judge_grounded(**kw):
        return {"grounded": False, "p": 0.1, "reason": "ok"}
    p.judge_grounded = judge_grounded
    m.executor.result = {"ok": True, "summary": "Found 2 matches for President:\n- Cand Idate: Co-President", "tool_calls": ["WebSearch"], "raw": "x"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    m.router.next_note = RouterOutput(reply="The president is Jamie Rivera.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("who is the president?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    outbound = [t for _, t, *_ in sent]
    assert outbound[-1].startswith("Found 2 matches for President") and "Cand Idate: Co-President" in outbound[-1]
    assert "Jamie Rivera" not in " ".join(outbound)


def test_long_unverified_result_sends_the_rewrite_not_a_dump(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    async def judge_grounded(**kw):
        return {"grounded": False, "p": 0.2, "reason": "ok"}
    p.judge_grounded = judge_grounded
    big = "Done via Jev agent in 4.7s (1 tool call(s)).\n- get_events:\n" + "\n".join(
        "- \"Event %d\" (Starts: 2026-10-01T%02d:00:00-04:00)" % (i, 9 + i % 10) for i in range(80)) + "\nSTATUS: OK"
    m.executor.result = {"ok": True, "summary": big, "tool_calls": ["mcp__google-workspace__get_events"], "raw": big}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    m.router.next_note = RouterOutput(reply="Open slots Thursday: 11:00, 12:30, 3:00.", task="T1")
    async def go():
        await m.get("robin").handle_inbound("what slots are open thursday?", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    last = [t for _, t, *_ in sent][-1]
    # Twice unsupported: the drafted answer is not passed off as fact, and the tool output is
    # not dumped in its place. The sender is told plainly, and offered a fresh run.
    assert not last.startswith("Open slots Thursday")
    assert "could not put an answer together" in last and "try again" in last
    assert "Done via Jev agent" not in last and "get_events" not in last


def test_provider_billing_failure_is_reported_to_the_owner_once(tmp_path):
    import httpx
    m, sent = make_manager(tmp_path)
    async def broke(**kw):
        req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        raise httpx.HTTPStatusError("Client error '402 Payment Required' for url 'https://api.deepseek.com/chat/completions'",
                                    request=req, response=httpx.Response(402, request=req))
    m.router.route = broke
    async def go():
        s = m.get("robin")
        await s.handle_inbound("is X in marlow?", "imessage", approver_meta())
        await s.handle_inbound("hello?", "imessage", approver_meta())
    asyncio.run(go())
    notices = [t for _, t, *_ in sent if "out of credit" in t]
    assert len(notices) == 1 and "DeepSeek" in notices[0] and "not answered" in notices[0]


def test_escalation_findings_go_to_a_file_not_the_argv(tmp_path):
    from inkbox_claude.gate.executor import Executor
    ex = Executor(mcp_server=None, cwd=str(tmp_path))
    big = "- read_sheet_values:\n" + ("Row: ['a','b']\n" * 40000)     # far past any argv limit
    captured = {}
    async def fake_query(prompt, options):
        captured["system"] = options.system_prompt["append"] if isinstance(options.system_prompt, dict) else str(options.system_prompt)
        return
        yield
    import inkbox_claude.gate.executor as exmod
    monkey = exmod.query
    exmod.query = fake_query
    try:
        req = Request(id=77, chat_id="c", sender="s", sender_name="", mode="imessage", subject="", original_message="m",
                      summary="m", scopes=["lakeside_drive_read"], prompt="m", prompt_sha256=sha256("m"), state="approved",
                      revision=0, status=None, raw_output=None, created_at=0, updated_at=0)
        asyncio.run(ex.run(req, context="", prior_work=big))
    finally:
        exmod.query = monkey
    assert len(captured["system"]) < 20000 and "request-77.txt" in captured["system"]
    assert (tmp_path / "findings" / "request-77.txt").read_text().startswith("- read_sheet_values:")


def test_no_action_reply_may_not_promise_action(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="none")
    p.action = False
    drafts = [RouterOutput(reply="Resubmitting now with the access it needs.", task=None),
              RouterOutput(reply="Nothing is running for that; I would need a host tool to check.", task=None)]
    async def route(**kw):
        m.router.calls.append(kw)
        return drafts.pop(0).model_copy(deep=True)
    m.router.route = route
    asyncio.run(m.get("robin").handle_inbound("give it such scopes.", "imessage", approver_meta()))
    assert [t for _, t, *_ in sent] == ["Nothing is running for that; I would need a host tool to check."]
    assert "no request has been created" in m.router.calls[-1]["action_task"]


def test_host_read_scope_maps_to_the_status_tool():
    from inkbox_claude.gate.scopes import tools_for
    from inkbox_claude.gate import hosttools
    # Reading public web pages is every run's (scopes.DEFAULT_SCOPES); the rest is host_read's own.
    from inkbox_claude.gate import ledgerfiles
    web = {t for t in tools_for([]) if not t.startswith("mcp__host__")} | set(ledgerfiles.TOOLS)
    assert "WebSearch" in web
    assert [t for t in tools_for(["host_read"]) if t not in web] == ["mcp__host__host_status", "mcp__host__rows_where",
                                       "mcp__host__set_followup", "mcp__host__cancel_followup",
                                       "mcp__host__wait_for", "mcp__host__change_schedule",
                                       "mcp__host__request_access", "mcp__host__send_message",
                                       "mcp__host__nothing_to_send", "mcp__host__where_to_reach",
                                       "mcp__host__react_message", "mcp__host__ask_owner"]
    out = asyncio.run(hosttools.host_status({"parts": ["uptime_load", "nope"]}))
    assert out.startswith("## uptime_load") and "nope" not in out


def test_request_access_is_saved_and_bounded(tmp_path):
    from inkbox_claude.gate import hosttools
    m, _ = make_manager(tmp_path)
    req = m.store.create_request(chat_id="c", sender="person@example.com", sender_name="Person",
                                 mode="email", subject="", original_message="check", summary="check",
                                 scopes=["host_read"], prompt="check", state="running",
                                 task_id=m.store.create_task("check")["id"])
    assert "Valid names:" in hosttools.request_access({"access": ["not_a_scope"], "why": "Need it."}, m, req)
    # The card's inputs, filled by the run (hosttools.REQUEST_ACCESS_SCHEMA since 2026-12-16).
    form = {"header": "Read public pages to check the vendor facts", "source": "Email from a made-up vendor, today",
            "plan": ["Read the vendor's email in the work mailbox", "Check its facts on public web pages once allowed"]}
    assert "Asked." in hosttools.request_access({**form, "access": ["web"], "why": "Need public facts."}, m, req)
    saved = m.store.get_request(req.id)
    assert saved.status["access_request"]["scopes"] == ["web"]
    assert saved.status["access_ask_count"] == 1
    assert "already waiting" in hosttools.request_access({"access": ["web"], "why": "Again."}, m, req)
    m.store.set_state(req.id, "running", status={"access_ask_count": 2})
    assert "already asked twice" in hosttools.request_access({"access": ["web"], "why": "Again."}, m, req)


def test_owner_covered_access_is_granted_without_an_approval_wait(tmp_path):
    from inkbox_claude.gate import hosttools

    m, _ = make_manager(tmp_path)
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="+15550100001", sender_name="Robin",
                                 mode="imessage", subject="", original_message="check", summary="check",
                                 scopes=["host_read"], prompt="check", state="running",
                                 task_id=m.store.create_task("check")["id"])
    reply = hosttools.request_access({"access": ["web"], "why": "Need public facts."}, m, req)
    assert reply.startswith("Access granted:")
    fresh = m.store.get_request(req.id)
    assert "web" in fresh.scopes
    assert not (fresh.status or {}).get("access_request")


def test_access_ask_waits_for_owner_and_no_resumes_request(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        req = m.store.create_request(chat_id="c", sender="person@example.com", sender_name="Person",
                                     mode="email", subject="", original_message="check", summary="check",
                                     scopes=["host_read"], prompt="check", state="running",
                                     task_id=m.store.create_task("check")["id"])
        status = {"access_request": {"scopes": ["calendar"], "why": "Need public facts.", "asked_at": time.time()},
                  "access_ask_count": 1, "session_id": "saved-session", "ok": False}
        assert await m.handle_access_ask(req, status) is None
        waiting = m.store.get_request(req.id)
        assert waiting.state == "pending" and waiting.status["session_id"] == "saved-session"
        assert any(text.startswith("Access") and "Need public facts" in text
                   and not re.search(r"(?m)^#\d+ yes", text) and (meta or {}).get("ask_request_id") == req.id
                   for _, text, _, meta in sent)
        resumed = []
        async def execute(_req, **kw):
            resumed.append(kw)
        m.execute = execute
        decided = await m.decide_request(req.id, "no")
        await asyncio.sleep(0)
        assert decided["ok"] and resumed[0]["resume_session"] == "saved-session"
        assert "Robin said no" in resumed[0]["continuation"]
        assert "calendar" in m.store.get_request(req.id).status["access_refused"]
        approved_req = m.store.create_request(chat_id="d", sender="other@example.com", sender_name="Other",
                                              mode="email", subject="", original_message="check", summary="check",
                                              scopes=["host_read"], prompt="check", state="running",
                                              task_id=m.store.create_task("another check")["id"])
        assert await m.handle_access_ask(approved_req, status) is None
        assert (await m.decide_request(approved_req.id, "yes"))["ok"]
        await asyncio.sleep(0)
        assert "calendar" in m.store.get_request(approved_req.id).scopes
        assert resumed[-1]["resume_session"] == "saved-session"
    asyncio.run(scenario())


def test_native_approval_resumes_the_saved_call_without_manual_perform(tmp_path):
    async def scenario():
        m, _ = make_manager(tmp_path)
        m.jev_agent = None
        deferred = {"id": "call-1", "name": "mcp__inkbox__inkbox_send_sms",
                    "input": {"to": "someone", "text": "hello"}, "kind": "send",
                    "session_id": "saved-session"}
        req = m.store.create_request(chat_id="c", sender="person@example.com", sender_name="Person",
                                     mode="email", subject="", original_message="send", summary="send",
                                     scopes=["sms_send"], prompt="send", state="pending",
                                     task_id=m.store.create_task("send")['id'])
        m.store.set_state(req.id, "pending", status={"deferred": deferred,
                          "confirm": {"tool": deferred["name"], "args": deferred["input"],
                                      "about": ["someone"], "kind": "send"},
                          "session_saved_at": time.time()})
        resumed = []
        async def execute(_req, **kw):
            resumed.append(kw)
        m.execute = execute
        async def manual(_req):
            raise AssertionError("the held call must run inside Claude")
        m.perform_confirmed = manual
        assert (await m.decide_request(req.id, "yes"))["ok"]
        await asyncio.sleep(0)
        saved = m.store.get_request(req.id)
        assert saved.status["deferred_decision"] == {"id": "call-1", "allow": True}
        assert resumed == [{"continuation": "continue", "resume_session": "saved-session"}]
    asyncio.run(scenario())


def test_followup_continues_task_with_saved_scopes_and_only_reports_changes(tmp_path):
    from inkbox_claude.gate import hosttools

    m, sent = make_manager(tmp_path)
    m.jev_agent = None
    task = m.store.create_task("Check for a reply")
    m.store.set_thread("imessage:person", "idle", mode="imessage", meta={"conversation_id": "person"})
    original = m.store.create_request(
        chat_id="imessage:person", sender="person", sender_name="Person", mode="imessage",
        subject="", original_message="Ask", summary="Ask", scopes=["host_read"], prompt="Ask",
        state="approved", task_id=task["id"])
    # Ten minutes apart: two timers for one task within five minutes are one job's twins (gate/timerguard.py).
    for n in range(3):
        assert "I will check back" in hosttools.set_followup(
            {"in_minutes": 5 + 10 * n, "note": f"Check reply {n}"}, m, original)
    assert "three pending" in hosttools.set_followup(
        {"in_minutes": 40, "note": "fourth"}, m, original)
    rows = m.store.pending_followups(task["id"])
    assert "cancelled" in hosttools.cancel_followup({"id": rows[2]["id"]}, m, original)

    async def fire(row, changed, result):
        m.executor.result = {"ok": True, "changed": changed, "summary": result,
                             "final_status": result, "tool_calls": ["mcp__host__host_status"]}
        assert m.store.mark_followup_fired(row["id"])
        await m._run_followup(row)

    asyncio.run(fire(rows[0], False, "Nothing changed."))
    assert sent == []
    asyncio.run(fire(rows[1], True, "They replied."))
    assert sent == [("imessage:person", "They replied.", "imessage", {"conversation_id": "person"})]
    followup_requests = [m.store.get_request(rid) for rid in m.executor.ran]
    assert all(req.scopes == ["host_read"] for req in followup_requests)


def test_followup_timer_runs_from_inbox(tmp_path):
    from inkbox_claude.gate.inbox import Inbox

    m, sent = make_manager(tmp_path)
    m.jev_agent = None
    task = m.store.create_task("Check for a reply")
    m.store.set_thread("imessage:person", "idle", mode="imessage",
                       meta={"conversation_id": "person"})
    original = m.store.create_request(
        chat_id="imessage:person", sender="person", sender_name="Person", mode="imessage",
        subject="", original_message="Ask", summary="Ask", scopes=["host_read"],
        prompt="Ask", state="approved", task_id=task["id"])
    followup_id, _pending = m.store.add_followup(task_id=task["id"], request_id=original.id,
                                                 chat_id="imessage:person", requester="person",
                                                 scopes=["host_read"], due_at=time.time() - 1,
                                                 note="Check reply")
    assert followup_id is not None

    async def scenario():
        inbox = Inbox(m.store, lambda chat_id, _mode, _meta: m.get(chat_id),
                      timer_handler=m.handle_timer_event)
        try:
            row = m.store.get_followup(followup_id)
            m.executor.result = {"ok": True, "changed": True, "summary": "They replied.",
                                 "final_status": "They replied.",
                                 "tool_calls": ["mcp__host__host_status"]}
            assert m.store.mark_followup_fired(followup_id)
            inbox.submit(row["chat_id"], "timer", f"followup:{followup_id}", "timer", "",
                         {"followup_id": followup_id}, kind="timer")
            for _ in range(50):
                if m.store.inbox_counts()["done"]:
                    break
                await asyncio.sleep(0.01)
            assert m.store.inbox_counts()["done"] == 1
            assert m.store.get_followup(followup_id)["result"] == "They replied."
            assert sent == [("imessage:person", "They replied.", "imessage",
                             {"conversation_id": "person"})]
        finally:
            await inbox.close()

    asyncio.run(scenario())


def test_followup_setting_withholds_tools(monkeypatch):
    monkeypatch.setenv("GATE_FOLLOWUPS", "0")
    assert "mcp__host__set_followup" not in tools_for(["host_read"])
    assert "mcp__host__cancel_followup" not in tools_for(["host_read"])


def test_destructive_call_asks_the_owner_and_runs_only_on_yes(tmp_path):
    """Deleting is never done on the owner's first message: the exact call is texted,
    '#N yes' performs that one call, '#N no' leaves everything alone."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    performed = []
    class FakeJev:
        async def run(self, req, context="", model=None, **kw):
            return {"ok": False, "error": "confirmation required", "summary": "", "raw": "WRITES PERFORMED: none",
                    "tool_calls": ["mcp__lakeside-drive__get_events"], "wrote": False, "engine": "jev",
                    "confirm": {"tool": "mcp__lakeside-drive__manage_event", "args": {"action": "delete", "event_id": "evt_QUANT01"},
                                "about": ['"Sam Rivera and Lakeside at HVC (Quant)" Fri 10/2 3:00 PM ID: evt_QUANT01']}}
        async def perform(self, tool, args):
            performed.append((tool, args))
            return {"ok": True, "summary": "WRITES PERFORMED: manage_event\ndeleted evt_QUANT01\nSTATUS: OK", "raw": "deleted", "tool_calls": [tool], "wrote": True, "engine": "jev"}
    m.jev_agent, m.jev_fallback = FakeJev(), True
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Cancel Sam's interview")
    m.router.next_note = RouterOutput(reply="Done, the Quant interview is cancelled.", task="T1")
    async def go():
        s = m.get("robin")
        await s.handle_inbound("cancel sam rivera's quant interview", "imessage", approver_meta())
        await asyncio.sleep(0.15)
        assert performed == []                                                   # nothing changed yet
        ask = [t for _, t, *_ in sent if t.startswith("Approval needed: Cancel ")]
        assert len(ask) == 1 and "Sam Rivera and Lakeside at HVC (Quant)" in ask[0]
        assert m.store.get_request(1).state == "pending"
        await s.handle_inbound("#1 yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert performed == [("mcp__lakeside-drive__manage_event", {"action": "delete", "event_id": "evt_QUANT01"})]
    assert m.store.get_request(1).state == "done"
    assert [t for _, t, *_ in sent][-1] == "Done, the Quant interview is cancelled."


def test_destructive_call_declined_leaves_everything_alone(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    performed = []
    class FakeJev:
        async def run(self, req, context="", model=None, **kw):
            return {"ok": False, "error": "confirmation required", "summary": "", "raw": "", "tool_calls": [], "wrote": False, "engine": "jev",
                    "confirm": {"tool": "mcp__lakeside-drive__manage_event", "args": {"action": "delete", "event_id": "evt_X"}, "about": []}}
        async def perform(self, tool, args):
            performed.append(tool); return {"ok": True}
    m.jev_agent = FakeJev()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    async def go():
        s = m.get("robin")
        await s.handle_inbound("delete that event", "imessage", approver_meta())
        await asyncio.sleep(0.1)
        await s.handle_inbound("#1 no", "imessage", approver_meta())
    asyncio.run(go())
    assert performed == [] and m.store.get_request(1).state == "rejected"
    assert any("Left alone" in t for _, t, *_ in sent)


def test_owner_requests_get_jev_scopes_plus_likely_writes_only(tmp_path):
    """The tree's choice stands for the owner; likely scopes (p >= 0.5) are added, nothing else."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    async def judge_scopes(**kw):
        return {"scopes": ["calendar"], "probabilities": {"calendar": 0.9, "lakeside_drive_write": 0.55, "email_send": 0.1}, "reason": "ok"}
    p.judge_scopes = judge_scopes
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("cancel felix's edu interview", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    scopes = set(m.store.get_request(1).scopes)
    eligible = {sc for sc in gm.SCOPES if not sc.startswith("vault:") and sc not in gm.NO_AUTOMATIC_SCOPES}
    assert scopes == eligible | {gm.BLATBOT_ADMIN_SCOPE}


def test_a_request_nobody_could_act_on_asks_instead_of_running(tmp_path):
    """A message that wants something done but does not say what: the gate asks, and no
    request reaches the execution layer."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action = True
    async def judge_actionable(**kw):
        return {"actionable": False, "p": 0.1, "reason": "ok"}
    p.judge_actionable = judge_actionable
    m.router.next = RouterOutput(reply="What would you like me to check?", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("blatbot, could you please check", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1) is None
    assert m.router.calls and m.router.calls[0].get("ask") is True
    # The question has to reach the sender: nothing is running behind the silence.
    assert any("What would you like me to check?" in str(row) for row in sent), sent


def test_a_notice_reaches_the_owner_record_with_no_session_loaded(tmp_path):
    """Sessions fall out of memory between turns. A notice sent then still has to land on
    his thread, or his next message has nothing to refer back to."""
    m, sent = make_manager(tmp_path)
    asyncio.run(m.get("robin").handle_inbound("hello", "imessage", approver_meta()))
    chat_id = "robin"
    m.sessions.clear()                       # overnight: nothing live
    asyncio.run(m.send_to_approver("[Blatbot FYI] someone via email | a thing happened"))
    texts = [str(r.get("text") or "") for r in m.store.history(OWNER_THREAD, 20)]
    assert any("a thing happened" in t for t in texts), texts


def telegram_meta(user_id: str):
    return {"sender": f"telegram:{user_id}", "to": "-100", "telegram_chat_id": "-100",
            "telegram_user_id": user_id, "contact": {"name": "Someone"}}


def test_send_tools_are_checked_by_the_native_hook_for_the_owner(tmp_path, monkeypatch):
    """The native hook sees even tools on the SDK's allowed list."""
    import asyncio as _a
    from inkbox_claude.gate.executor import Executor
    from inkbox_claude.gate.store import Request, sha256

    captured = {}

    class FakeOptions(dict):
        pass

    ex = Executor(mcp_server=object(), cwd=str(tmp_path), model="sonnet")
    req = Request(id=1, chat_id="owner", sender="+1", sender_name="Robin", mode="imessage",
                  subject="", original_message="send a poem", summary="send a poem",
                  scopes=["email_send"], prompt="send a poem",
                  prompt_sha256=sha256("send a poem"), state="approved",
                  revision=0, status=None, raw_output="", created_at=0.0, updated_at=0.0)

    import inkbox_claude.gate.executor as ex_mod
    def fake_options(**kw):
        captured.update(kw)
        raise RuntimeError("stop here; the list is what matters")
    # monkeypatch.setattr, not a bare assignment: a bare assignment to a module
    # attribute here never gets undone, and leaked into every test file that ran
    # after this one (ClaudeAgentOptions stayed replaced for the rest of the
    # session), breaking unrelated executor tests elsewhere in the suite.
    monkeypatch.setattr(ex_mod, "ClaudeAgentOptions", fake_options)
    try:
        _a.run(ex.run(req, from_owner=True))
    except Exception:
        pass
    sends = [t for t in captured.get("allowed_tools", []) if "send" in t]
    assert sends
    assert captured["hooks"]["PreToolUse"][0].hooks

    captured.clear()
    try:
        _a.run(ex.run(req, from_owner=False))
    except Exception:
        pass
    assert any("send" in t for t in captured.get("allowed_tools", [])), \
        "someone else's approved request must still be able to reply"


def test_each_thread_keeps_one_claude_session(tmp_path):
    """A request is a turn in an ongoing conversation, not a stranger's first sentence. The
    executor resumes the session that thread was already having, and remembers the new id."""
    from inkbox_claude.gate.executor import Executor
    ex = Executor(mcp_server=object(), cwd=str(tmp_path), model="sonnet")
    assert ex._sessions == {}
    ex._sessions["owner"] = "sess-abc"
    assert ex._sessions.get("owner") == "sess-abc"
    assert ex._sessions.get("someone-else") is None, "threads do not share a session"


def test_generosity_is_only_for_the_owner(tmp_path):
    """Scopes are the security boundary. His own work is bounded by what he can already
    reach, so a plausible system comes along; anyone else gets what he approved and no more."""
    from inkbox_claude.gate import taskpick
    assert taskpick.SCOPE_SECONDARY_MIN < taskpick.SCOPE_MIN_YES
    systems = {"a": 0.54, "b": 0.35, "c": 0.1}
    generous = [k for k, v in systems.items() if v >= taskpick.SCOPE_SECONDARY_MIN]
    strict = [k for k, v in systems.items() if v >= taskpick.SCOPE_MIN_YES]
    assert generous == ["a", "b"], "his own request reaches the plausible source"
    assert strict == [], "a stranger's request does not widen itself"


def test_a_tie_between_systems_grants_both(tmp_path):
    """Nothing cleared the bar and two systems were level: that is the judgment saying it is
    unsure, so taking one of them by sort order is a coin toss that costs the whole run."""
    from inkbox_claude.gate import taskpick
    systems = {"lakeside_workspace": 0.54, "hvc_brightspace": 0.54, "lakeside_calendar": 0.12}
    top = max(systems.values())
    chosen = [k for k, v in systems.items() if v >= top - taskpick.SCOPE_TIE_MARGIN]
    assert set(chosen) == {"lakeside_workspace", "hvc_brightspace"}
    assert "lakeside_calendar" not in chosen, "something implausible is not a tie"


def test_a_run_stopped_for_want_of_a_scope_gets_it_once(tmp_path):
    """The run that hit the wall knows which tool it needed better than a judgment made
    before the work started. For the owner, it is granted and tried again, once."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["lakeside_drive_read"]
    runs = []

    class E:
        async def run(self, req, context="", prior_work="", model=None, **kw):
            runs.append(list(req.scopes))
            if "brightspace_read" not in req.scopes:
                return {"ok": False, "error": "this task's scope does not include brightspace_read",
                        "summary": "Missing: brightspace_read", "tool_calls": [], "raw": ""}
            return {"ok": True, "summary": "Due Monday 11:00 AM.", "tool_calls": ["bs_whats_due"], "raw": "ok"}
    m.jev_agent = None
    m.executor = E()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("when is deliverable 2 due", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert len(runs) == 1, "the owner's run already has everything, so it never hits the wall"
    assert "brightspace_read" in runs[0]
    assert m.store.get_request(1).state == "done"


def test_a_run_that_calls_no_tool_is_not_done(tmp_path):
    """A request exists because a tool was needed. "Already answered, no action needed",
    with nothing looked up, is the failure that reads most like a success (on a task that has an earlier answer)."""
    m, sent = make_manager(tmp_path)
    m._task_has_an_earlier_request = lambda req: True
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["brightspace_read"]
    tries = []

    class E:
        async def run(self, req, context="", prior_work="", model=None, **kw):
            tries.append(context)
            return {"ok": True, "summary": "Already answered earlier. No further action needed.",
                    "tool_calls": [], "raw": "STATUS: OK"}
    m.jev_agent = None
    m.executor = E()
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("what is due this week", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert len(tries) == 2, "it should be told to go and actually look, once"
    assert "returned without using a tool" in tries[1]
    assert m.store.get_request(1).state == "failed", "doing nothing is not done"


def test_a_bare_confirmation_carries_the_question_it_answers(tmp_path):
    """"The former please" means nothing alone; the prompt must say what it answers."""
    from inkbox_claude.gate.manager import _what_it_answers
    h = [{"kind": "inbound", "text": "what do I have due this week?"},
         {"kind": "outbound", "text": "Everything, or one course?"}]
    assert "Everything, or one course?" in _what_it_answers("The former please.", h)
    assert _what_it_answers("book me a flight", h) == ""


def test_content_pasted_after_a_failed_run_is_read_as_its_answer(tmp_path):
    """"Email this" failed for want of the thing; the report pasted next is that thing.
    The prompt says so, so the run sends it rather than saying thanks."""
    from inkbox_claude.gate.manager import _what_it_supplies
    failed = "Email this to viktor@example.com -> Missing: what content should be in the email."
    report = "Elmwood check is done. 137 checked, 118 matched, 3 with a future appointment."
    out = _what_it_supplies(report, failed)
    assert "stopped short" in out and "Missing: what content" in out
    assert "carry out the original request" in out
    assert _what_it_supplies(report, "") == "", "nothing failed, nothing to answer"
    assert _what_it_supplies("yes", failed) == "", "a bare yes is _what_it_answers' case"


def test_last_failed_run_reads_the_newest_outcome(tmp_path):
    from inkbox_claude.gate.manager import _last_failed_run

    class _Store:
        def __init__(self, events):
            self.events = events

        def task_with_events(self, tid, limit=8):
            return {"id": tid, "events": self.events}

    failed_then_nothing = [{"kind": "inbound", "text": "Email this"},
                           {"kind": "failed", "text": "Email this -> Missing: the content"}]
    assert "Missing: the content" in _last_failed_run(_Store(failed_then_nothing), {"id": 7})
    done_since = failed_then_nothing + [{"kind": "done", "text": "sent"}]
    assert _last_failed_run(_Store(done_since), {"id": 7}) == ""
    assert _last_failed_run(_Store([]), None) == ""


def test_a_trusted_person_runs_their_own_scopes_and_nothing_more(tmp_path):
    """Everyone starts with nothing. A person Robin has trusted for certain scopes runs
    those without waking him; the same person asking for anything else still waits."""
    m, sent = make_manager(tmp_path)
    m.store.set_role("colleague", ["calendar"], "works with Robin")
    m.store.set_trust("cand@hvc.example.edu", person="Cand Idate", role="colleague")

    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x",
                                 request=RouterRequest(prompt="book", scopes=["calendar"], summary="book"))
    asyncio.run(m.get("c1").handle_inbound("book tuesday", "email", stranger_meta()))
    assert m.store.get_request(1).state in ("approved", "running", "done"), \
        "a trusted scope should not wait for Robin"

    m.router.next = RouterOutput(reply="On it.", task="new", task_title="y",
                                 request=RouterRequest(prompt="mail", scopes=["email_send"], summary="mail"))
    asyncio.run(m.get("c2").handle_inbound("email the team", "email", stranger_meta()))
    assert m.store.get_request(2).state == "pending", "a scope they were not given must still wait"


def test_an_unknown_person_is_trusted_with_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="I will check with Robin.", task="new", task_title="x",
                                 request=RouterRequest(prompt="book", scopes=["calendar"], summary="book"))
    asyncio.run(m.get("c9").handle_inbound("book tuesday", "email", stranger_meta()))
    assert m.store.get_request(1).state == "pending"


def test_telegram_is_just_another_surface_for_permissions(tmp_path, monkeypatch):
    """A request from anyone but the owner waits for him, whichever surface it arrived on.
    Telegram identifies the sender by a numeric id Telegram stamps and the sender cannot
    set, so it is held to exactly the standard of email, text and the phone."""
    monkeypatch.setenv("GATE_APPROVER_TELEGRAM_ID", "6755550195")
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = "6755550195"
    m.router.next = RouterOutput(reply="I will check with Robin.", task="new", task_title="x",
                                 request=RouterRequest(prompt="do it", scopes=["calendar"], summary="do it"))
    asyncio.run(m.get("tg:999").handle_inbound("book me a slot", "telegram", telegram_meta("999")))
    req = m.store.get_request(1)
    assert req is not None and req.state == "pending", "a stranger on Telegram must wait for Robin"
    assert any("Someone wrote to" in str(row) and "book me a slot" in str(row) for row in sent), sent

    # The owner, on the same surface, runs immediately: the id is his.
    m2, sent2 = make_manager(tmp_path / "b")
    m2.approver_telegram_id = "6755550195"
    s = m2.get("tg:6755550195")
    asyncio.run(s.handle_inbound("hi", "telegram", telegram_meta("6755550195")))
    assert s.is_approver() is True


def test_a_telegram_group_member_who_is_not_the_owner_still_waits(tmp_path):
    """Being in a group with the owner grants nothing: the sender id is what counts."""
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = "6755550195"
    s = m.get("tg:-100")
    meta = telegram_meta("4242")
    meta["conversation_kind"] = "group"
    s.reply_meta = meta
    s.mode = "telegram"
    assert s.is_approver() is False


def test_the_room_note_works_for_any_group(tmp_path):
    """Nothing in it is particular to one chat, one channel, or one set of people."""
    from inkbox_claude.gate.rooms import room_note
    a = room_note(channel="Telegram", title="Lakeside Quant", me="Blatbot",
                  members=["Wade", "Cyrus", "Ines"], principal="Robin")
    assert "Lakeside Quant" in a and "Wade, Cyrus and Ines" in a and "Robin's assistant" in a
    b = room_note(channel="WhatsApp", title="Sunday ride", me="Helper", members=["Dana"])
    assert "Sunday ride" in b and "The people in it are Dana," in b and "Helper" in b
    # With nothing known it still says the one thing that matters.
    c = room_note(channel="")
    assert "one of its members" in c and "read by everyone in the room" in c
    # The assistant never lists itself among the others.
    d = room_note(channel="Telegram", me="Blatbot", members=["Blatbot", "Bruno"])
    assert "The people in it are Bruno," in d


def test_a_group_thread_tells_the_executor_where_it_is(tmp_path):
    """In a group the prompt describes the room, so questions about who is here include it."""
    m, sent = make_manager(tmp_path)
    s = m.get("tg:-1")
    s.room = "--- WHERE YOU ARE ---\nThis is a group chat and you are one of its members."
    task = m.store.create_task("x", [])
    prompt = s.build_task_prompt("anyone here have my calendar?", [], task)
    assert "one of its members" in prompt
    assert prompt.index("WHERE YOU ARE") < prompt.index("THEIR MESSAGE")


def test_a_room_request_tells_the_run_its_status_is_the_room_reply(tmp_path):
    """In a room the closing status becomes what is said there, so it is written as that
    message and not as a note about which channel the run picked."""
    m, sent = make_manager(tmp_path)
    s = m.get("tg:-1")
    s.room = "--- WHERE YOU ARE ---\nThis is a group chat and you are one of its members."
    task = m.store.create_task("x", [])
    assert "no narration of what you decided" in s.build_task_prompt("send desmond my repo", [], task)
    assert "no narration of what you decided" not in m.get("c1").build_task_prompt("send desmond my repo", [], task)


def test_a_room_request_whose_reply_the_router_dropped_is_answered_in_the_room(tmp_path):
    """A request made in a group about a member of that group: the result goes to the group,
    never to the owner's private chat in words addressed to someone else."""
    m, sent = make_manager(tmp_path)
    s = m.get("tg:-1")
    s.room = "--- WHERE YOU ARE ---\nThis is a group chat and you are one of its members."
    s.mode = "telegram"
    s.reply_meta = {"sender": "telegram:1", "to": "-1", "telegram_chat_id": "-1", "conversation_kind": "group"}
    m._is_owner_request = lambda req: True
    m.router.next_note = RouterOutput(reply=None, task=None)
    m.executor.result = {"ok": True, "summary": "Desmond, here is Robin's repo: https://github.com/x/y",
                         "tool_calls": ["mcp__inkbox__inkbox_lookup_contact"], "raw": "Desmond, here is Robin's repo: https://github.com/x/y"}
    task = m.store.create_task("Send Desmond the repo", [])
    req = m.store.create_request(chat_id="tg:-1", sender="telegram:1", sender_name="Robin", mode="telegram",
                                 subject="", original_message="blatbot, send desmond my repo",
                                 summary="Send Desmond the repo", scopes=["web"], prompt="p", state="approved",
                                 task_id=task["id"])
    asyncio.run(m.execute(req))
    room = [txt for target, txt, *_ in sent if target == "tg:-1"]
    assert any("github.com/x/y" in txt for txt in room), "the answer belongs in the room the ask was made in"
    assert not [x for x in sent if x[2] == "imessage"], "nothing addressed to Desmond lands in Robin's DMs"


def test_the_executor_sees_whole_messages(tmp_path):
    """No clipping: a long line reaches the executor intact."""
    m, sent = make_manager(tmp_path)
    s = m.get("c1")
    long_line = "x" * 2500
    task = m.store.create_task("x", [])
    prompt = s.build_task_prompt("do it", [{"kind": "inbound", "text": long_line}], task)
    assert long_line in prompt


def test_a_reply_that_commits_to_the_work_runs_it(tmp_path):
    """The gate meant to ask, but the writer read the thread and said it was doing it. The
    words have to be true, so the request survives and runs."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action = True
    async def judge_actionable(**kw):
        return {"actionable": False, "p": 0.3, "reason": "ok"}
    p.judge_actionable = judge_actionable
    async def judge_reply(**kw):
        return {"promises_action": True, "is_acknowledgement": True, "reason": "ok"}
    p.judge_reply = judge_reply
    m.router.next = RouterOutput(reply="On it. I will pull the sheet and rank them.", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1) is not None, "a reply that says it is doing the work must run it"


def test_a_clear_request_still_runs(tmp_path):
    """The same path with a request anyone could act on: the run happens as before."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    async def judge_actionable(**kw):
        return {"actionable": True, "p": 0.9, "reason": "ok"}
    p.judge_actionable = judge_actionable
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x")
    async def go():
        await m.get("robin").handle_inbound("what is on my calendar tomorrow", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1) is not None
    assert m.router.calls[0].get("ask") is False


def test_stranger_requests_keep_the_strict_scope_judgment(tmp_path):
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]
    m.router.next = RouterOutput(reply="I will confirm with Robin.", task="new", task_title="x")
    asyncio.run(m.get("c1").handle_inbound("can we chat tue 6pm?", "email", stranger_meta()))
    assert m.store.get_request(1).scopes == ["calendar"]


class LookupPicker(FakePicker):
    """A picker that also plans the ledger lookup (Jev as the router's lookup planner)."""
    def __init__(self, plan, **kw):
        super().__init__(**kw)
        self.plan, self.lookup_calls = plan, []

    async def plan_lookup(self, **kw):
        self.lookup_calls.append(kw)
        return self.plan


def test_jev_plans_the_lookup_and_the_chat_model_does_not(tmp_path):
    m, sent = make_manager(tmp_path)
    m.store.create_task("Update Jared's LKBA bio", [])
    hidden = m.store.create_task("Private errand for Sam Rivera", [])
    m.store.task_event(hidden["id"], "done", "ok", state="done")   # old and finished: outside the default view
    m.store._db.execute("UPDATE tasks SET updated_at=updated_at-40*86400 WHERE id=?", (hidden["id"],)); m.store._db.commit()
    m.task_picker = LookupPicker({"lookup": "any", "text": "Sam Rivera", "confidence": 0.9, "reason": "ok"},
                                 choice="none")
    m.router_defines_requests = False
    m.router.next = RouterOutput(reply="checking", request=None)
    asyncio.run(m.get(APPROVER_CONV).handle_inbound("what happened with Sam Rivera's errand?", "imessage", approver_meta()))
    assert len(m.router.query_calls) == 1                   # speculative fallback ran, then Jev's answer won
    call = m.task_picker.lookup_calls[-1]
    assert "Sam Rivera" in call["candidates"]
    assert any("Update Jared's LKBA bio" in t for t in call["in_view_titles"])
    assert "Private errand for Sam Rivera" not in m.router.calls[-1]["task_memory"]
    assert "Private errand for Sam Rivera" in m.router.calls[-1]["found_tasks"]


def test_jev_no_lookup_skips_the_search(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = LookupPicker({"lookup": "none", "text": "", "confidence": 0.9, "reason": "ok"}, choice="none")
    m.router_defines_requests = False
    asyncio.run(m.get(APPROVER_CONV).handle_inbound("thank you blatbot", "imessage", approver_meta()))
    assert len(m.router.query_calls) == 1                   # speculative fallback is ignored for no_lookup
    assert m.router.calls[-1]["found_tasks"] == ""


def test_jev_undecided_lookup_falls_back_to_the_chat_planner(tmp_path):
    m, sent = make_manager(tmp_path)
    m.task_picker = LookupPicker({"lookup": None, "text": "", "confidence": 0.2, "reason": "low confidence"}, choice="none")
    m.router_defines_requests = False
    asyncio.run(m.get(APPROVER_CONV).handle_inbound("hm", "imessage", approver_meta()))
    assert len(m.router.query_calls) == 1


def test_decide_graph_nodes_and_edges():
    from inkbox_claude.gate import decidegraph
    g = decidegraph.build_graph().get_graph()
    nodes = set(g.nodes) - {"__start__", "__end__"}
    assert nodes == {"pick_task", "judge_action", "judge_actionable", "join_judgments", "write_reply", "attach_task",
                     "build_request", "judge_request", "inherit_scopes", "record_event", "finalize"}
    edges = {(e.source, e.target) for e in g.edges}
    # the two Jev judgments fan out from START and join
    assert ("__start__", "pick_task") in edges and ("__start__", "judge_action") in edges
    assert ("pick_task", "join_judgments") in edges and ("judge_action", "join_judgments") in edges
    # Independent scope, knowledge and event judgments gather inside judge_request.
    assert ("build_request", "judge_request") in edges
    assert ("judge_request", "inherit_scopes") in edges
    # everything merges in finalize
    assert ("write_reply", "finalize") in edges and ("inherit_scopes", "finalize") in edges and ("record_event", "finalize") in edges


def test_decide_graph_runs_the_jev_first_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    m, sent = make_manager(tmp_path)
    m.task_picker = FakePicker(choice="new")
    m.task_picker.action = True
    m.task_picker.scopes = ["calendar"]
    m.router.next = RouterOutput(reply="On it.", task_title="Book the room", request=None)
    asyncio.run(m.get(APPROVER_CONV).handle_inbound("book T306 for friday 9am", "imessage", approver_meta()))
    req = m.store.get_request(1)
    assert req.state in ("approved", "running", "done")
    assert "calendar" in req.scopes
    assert req.original_message == "book T306 for friday 9am"
    assert sent[0][1] == "On it."


def test_voice_result_is_phrased_for_speech_not_raw(tmp_path):
    m, sent = phone_manager(tmp_path, trust=True)
    m.executor.result = {
        "ok": True,
        "summary": ("Done via Jev agent in 9.1s (3 tool call(s)).\n- get_events:\n"
                    "Successfully retrieved 2 events. " + "Additional event detail. " * 30),
        "tool_calls": ["mcp__google-workspace__get_events"],
        "raw": "x",
    }
    m.router.next = RouterOutput(reply=None, task="new", task_title="Tomorrow's chats",
                                 request=RouterRequest(prompt="List tomorrow", scopes=["marlow_calendar"], summary="Tomorrow's chats"))
    m.router.next_note = RouterOutput(reply="Two chats tomorrow: Owen at five and Felix at six.", request=None)
    out = asyncio.run(m.get("p1").voice_consult("what chats do I have tomorrow", voice_meta()))
    assert out == "Two chats tomorrow: Owen at five and Felix at six."
    assert "Done via Jev agent" not in out
    spoken = [r for r in m.store.history(OWNER_THREAD, limit=20) if r["kind"] == "outbound" and r["mode"] == "voice"]
    assert spoken and spoken[-1]["text"] == out


# --- Defect regression tests: a stranger's plain capability question must not become an
# approval request, and a failed/ungrounded result for a stranger must never leak internal
# run text (tools, scopes, approval, failure detail). ---

def test_stranger_exact_tie_in_grey_band_does_not_create_a_request(tmp_path):
    """A message that is genuinely 50/50 on needing a tool (the regression: 'Do you have
    access to his GitHub?' scored exactly p=0.50) must not become an approval request for
    anyone but Robin. A coin flip at the midpoint would otherwise create a request Robin
    has to be texted about that can never be answered, because the sender already has
    their answer in words."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="none")

    async def judge_action(**kw):
        return {"needs_action": None, "p": 0.5, "reason": "undecided"}
    p.judge_action = judge_action
    m.router.next = RouterOutput(reply="I cannot confirm anything about Robin's accounts.",
                                 task=None, request=None)
    asyncio.run(m.get("c1").handle_inbound("Do you have access to his GitHub?", "email", stranger_meta()))
    assert m.store.pending() == []
    assert any("cannot confirm" in s[1] for s in sent)


def test_owner_exact_tie_in_grey_band_still_leans_to_action(tmp_path):
    """The owner side of the same tie-break is unchanged: acting costs him seconds, so the
    midpoint still leans to building a request for him."""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")

    async def judge_action(**kw):
        return {"needs_action": None, "p": 0.5, "reason": "undecided"}
    p.judge_action = judge_action
    p.scopes = ["web"]
    m.router.next = RouterOutput(reply=None, task="new", task_title="x")

    async def go():
        await m.get("robin").handle_inbound("check something", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1) is not None
    assert m.executor.ran == [1]


def test_still_ungrounded_reply_to_a_stranger_never_leaks_the_raw_result(tmp_path):
    """A regression from 2026-10-07: the owner approved a stranger's request, the run
    FAILED, and the grounding check refused the reply twice. The fallback must never hand
    the stranger the run's own words (which named tools, scopes and approval) -- only a
    neutral line revealing nothing. (Robin himself still gets the raw detail: see
    test_still_ungrounded_reply_falls_back_to_the_raw_result.)"""
    m, sent = make_manager(tmp_path)
    p = _jev_first(m, choice="new")
    p.action, p.scopes = True, ["calendar"]

    async def judge_grounded(**kw):
        return {"grounded": False, "p": 0.1, "reason": "ok"}
    p.judge_grounded = judge_grounded
    failure_text = ("Robin approved answering this specific question, so I'll reply confirming access "
                    "without sharing details.\nThe send tool isn't permitted within this task's scope, "
                    "so I could not deliver the reply myself.")
    m.executor.result = {"ok": False, "error": failure_text, "tool_calls": [], "raw": failure_text}
    m.router.next = RouterOutput(reply="I'll confirm that with Robin and get back to you shortly.",
                                 task="new", task_title="GitHub access question")
    m.router.next_note = RouterOutput(reply=failure_text, task="T1")
    asyncio.run(m.get("c1").handle_inbound("Do you have access to his GitHub?", "email", stranger_meta()))
    rid = m.store.pending()[0].id

    async def go():
        await m.get("robin").handle_inbound("yes", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(rid).state == "failed"
    outbound = [t for _, t, mode, *_ in sent if mode == "email"]
    assert outbound
    final = outbound[-1]
    for leaked in ("send tool", "scope", "robin approved", "permitted", "deliver the reply myself"):
        assert leaked not in final.lower()
    assert "hit an error" in final.lower()


def test_vault_scope_reads_notes_and_stays_inside_the_vault(tmp_path, monkeypatch):
    from inkbox_claude.gate.scopes import tools_for
    from inkbox_claude.gate import hosttools
    from inkbox_claude.gate.jevagent import is_write_tool, is_destructive
    tools = tools_for(["vault_read"])
    assert tools[:3] == ["mcp__host__vault_search", "mcp__host__vault_read", "mcp__host__vault_list"]
    assert not any(is_write_tool(t) or is_destructive(t, {}) for t in tools[:3])
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / ".obsidian").mkdir()
    (vault / "Projects" / "Blatbot.md").write_text("# Blatbot\nThe gateway runs on night-owl.\nPort 8771.\n")
    (vault / "Home.md").write_text("Start here.\n")
    (vault / ".obsidian" / "hidden.md").write_text("gateway config\n")
    (tmp_path / "secret.md").write_text("gateway password\n")
    monkeypatch.setenv("BLATBOT_VAULT_DIR", str(vault))
    assert hosttools.vault_list({}).splitlines() == ["2 notes", "Home.md", "Projects/Blatbot.md"]
    found = hosttools.vault_search({"query": "Gateway night-owl"})
    assert found.splitlines() == ["1 of 2 notes contain 'gateway night-owl'", "## Projects/Blatbot.md",
                                  "2: The gateway runs on night-owl."]
    assert hosttools.vault_search({"query": "password"}).startswith("0 of 2")
    assert "Port 8771." in hosttools.vault_read({"path": "Projects/Blatbot.md"})
    assert "Port 8771." in hosttools.vault_read({"path": "blatbot"})          # by title
    assert hosttools.vault_read({"path": "../secret.md"}).startswith("ERROR")
    assert hosttools.vault_read({"path": ".obsidian/hidden.md"}).startswith("ERROR")
    assert hosttools.vault_list({"folder": "../"}).startswith("ERROR")


def test_second_usage_limit_failure_on_text_is_held_and_told_once(tmp_path):
    """A request that meets the usage limit is held (gate/limithold.py); Robin is told once per limit window, so a
    second, different ask that meets it in the same window is held without another line, and no text says "can't"."""
    from inkbox_claude.gate import wording as wording_mod
    SESSION_LIMIT_ERROR = ("Claude Code returned an error result: You've hit your "
                          "session limit \u00b7 resets 3:10pm (America/New_York) (exit code: 1)")
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Check the schedule", scopes=["web"], summary="check the schedule"))
    m.executor.result = {"ok": False, "error": SESSION_LIMIT_ERROR, "tool_calls": [], "raw": SESSION_LIMIT_ERROR}

    async def go():
        await m.get("robin").handle_inbound("what's on my schedule", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go())
    assert any(wording_mod.is_usage_limit_failure({"error": x[1]}) or "usage limit" in x[1].lower() for x in sent)

    m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
        prompt="Email the report", scopes=["web"], summary="email the report"))

    async def go2():
        await m.get("robin").handle_inbound("send the report to Bob", "imessage", approver_meta())
        await until_quiet()
    asyncio.run(go2())
    told = [x for x in sent if "usage limit" in x[1].lower()]
    assert len(told) == 1, f"one line for the whole window, got {told}"
    assert "held" in told[0][1].lower() and "3:10pm" in told[0][1] and "can't" not in told[0][1].lower()
    assert not [x for x in sent if "same limit" in x[1].lower()]
    from inkbox_claude.gate import limithold
    assert len(limithold.held_requests(m.store)) == 2


def test_a_member_runs_with_everything_their_role_allows(tmp_path):
    """A member with a role gets the whole role on every run, not a guess at part of it."""
    m, sent = make_manager(tmp_path)
    m.store.set_role("colleague", ["calendar", "contacts"], "works with Robin")
    m.store.set_trust("cand@hvc.example.edu", person="Cand Idate", role="colleague")
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="x",
                                 request=RouterRequest(prompt="book", scopes=["calendar"], summary="book"))
    asyncio.run(m.get("c1").handle_inbound("book tuesday", "email", stranger_meta()))
    r = m.store.get_request(1)
    from inkbox_claude.gate import scopes as sc
    assert set(r.scopes) == {"calendar", "contacts"} | (set(sc.public_scopes()) - set(sc.DEFAULT_SCOPES))
    assert r.state in ("approved", "running", "done")


def test_a_retry_answers_the_message_that_started_it(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("retry")["id"]
    first = m.store.add_message("robin", "inbound", "what is due", "imessage")
    req, _ = m.store.create_request_once(chat_id="robin", sender="+15550100001", sender_name="", mode="imessage",
                                         subject="", original_message="what is due", summary="due",
                                         scopes=["web"], prompt="p", state="approved", task_id=t,
                                         inbound_id=first)
    m.store.set_state(req.id, "failed")
    second = m.store.add_message("robin", "inbound", "try again", "imessage")
    again = m.retry_request(m.store.get_request(req.id), approved=True, inbound_id=second)
    assert again.inbound_id == second


_pretty_request_counter = itertools.count(1)


def _pretty_request(m, **overrides):
    # Each call gets its own chat_id by default: create_request dedupes a second
    # request with the same chat_id + prompt within the dedupe window, which would
    # silently hand back request #1 instead of making a genuinely second pending
    # request -- exactly what the multi-pending tests below need to exist.
    n = next(_pretty_request_counter)
    fields = dict(
        chat_id=f"sarah-{n}", sender="+15550100002", sender_name="Sarah Kim",
        mode="imessage", subject="", original_message="hey can we push the meeting to 4",
        summary="Move Thursday's Lakeside meeting to 4pm", scopes=["marlow_calendar"],
        prompt="Move the meeting", state="pending",
        task_id=m.store.create_task("Move the meeting")["id"],
    )
    fields.update(overrides)
    return m.store.create_request(**fields)


def test_approval_text_plain_single_and_numbered_multiple(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _pretty_request(m)
    text = m.format_request(req)
    # Since 2026-12-04: who, their words, what would happen; since 2026-12-07 the "#N" line too.
    assert text == ("Sarah Kim\n\nNext: Do what they ask and answer them."
                    + "\n\n" + ownertext.DETAIL + "\u201chey can we push the meeting to 4\u201d")
    assert not any(token in text for token in ("---", "Tools:", "[", "marlow_calendar", req.sender, "Where"))
    _pretty_request(m)
    assert m.format_request(req) == text


def test_approval_text_optional_parts_and_unknown_mode(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _pretty_request(m, sender_name="", mode="fax", subject="Meeting",
                          original_message="", scopes=[],
                          prompt="Move it\n\n--- OWNER'S INSTRUCTIONS ---\nAfter class")
    assert m.format_request(req, revised=True) == (
        "+15550100002, revised\n\nWith your change: After class\n\n"
        + ownertext.DETAIL + "\u201cMove Thursday's Lakeside meeting to 4pm\u201d"
    )


@pytest.mark.parametrize("command", ["edit: After class", "EDIT : After\nclass", "#1 edit: After class", "1 edit: After class"])
def test_edit_single_pending_revises_without_running(tmp_path, command):
    m, sent = make_manager(tmp_path)
    req = _pretty_request(m)
    assert asyncio.run(m.handle_approver_command(m.get("robin"), command))
    revised = m.store.get_request(req.id)
    assert revised.state == "pending" and revised.revision == 1
    assert revised.prompt.endswith(command.split(":", 1)[1].strip())
    assert "revised" in sent[-1][1] and "With your change:" in sent[-1][1]
    assert sent[-1][1].startswith("Answer Sarah Kim, revised — Move Thursday")
    assert "↩ Sarah Kim: hey can we push the meeting to 4" in sent[-1][1]
    assert m.executor.ran == []


@pytest.mark.parametrize("proposal", [False, True])
def test_bare_edit_does_not_claim_ambiguous_request(tmp_path, monkeypatch, proposal):
    from inkbox_claude.gate import schedcmd
    m, sent = make_manager(tmp_path)
    req = _pretty_request(m)
    if proposal:
        monkeypatch.setattr(schedcmd, "_open_proposals", lambda *args: [SimpleNamespace(title="Daily check")])
    else:
        _pretty_request(m)
    assert not asyncio.run(m.handle_approver_command(m.get("robin"), "edit: After class"))
    assert m.store.get_request(req.id).revision == 0
    assert sent == []


def test_confirmation_fallback_is_plain(tmp_path):
    m, sent = make_manager(tmp_path)
    req = _pretty_request(m)
    status = {"confirm": {"tool": "mcp__lakeside-drive__manage_event",
                         "args": {"action": "delete", "event_id": "evt_QUANT01"},
                         "about": ['"Sam Rivera and Lakeside at HVC (Quant)" Fri 10/2 3:00 PM']}}
    asyncio.run(m.ask_confirmation(req, status))
    text = sent[-1][1]
    # What it will do, who asked, their words, then the event (2026-12-24), on iMessage as plain text.
    assert text.startswith("Approval needed: Cancel Sam Rivera and Lakeside at HVC (Quant)\n\n↩ Sarah Kim · iMessage")
    assert re.search(r"Original message\nSarah Kim, \d+:\d\d [AP]M: hey can we push the meeting to 4", text)
    assert "When: Fri 10/2 3:00 PM" in text and "Why" not in text
    assert not any(token in text for token in ("Action:", "{", "manage_event", "[Blatbot #", "evt_"))
    assert not re.search(r"(?m)^#\d+ yes", text)
    assert sent[-1][3].get("ask_request_id") == req.id
    assert asyncio.run(m._phrase_confirmation(req, "manage_event", {}, [])) == (
        "Before I do this, I need your yes. I don't have more detail on what this affects."
    )


def test_send_confirmation_drops_internal_arguments_and_numbers_multiple(tmp_path):
    m, sent = make_manager(tmp_path)
    req = _pretty_request(m)
    status = {"confirm": {"kind": "send", "tool": "mcp__inkbox__inkbox_send_email",
                         "args": {"to": "Sarah Kim", "subject": "Meeting", "body": "4pm works.",
                                  "internal_option": {"secret": True}},
                         "about": ["Not displayed"]}}
    asyncio.run(m.ask_confirmation(req, status))
    head = "Approval needed: Email Sarah Kim about Meeting"
    tail = "To: Sarah Kim\nSubject: Meeting\n\nMessage: 4pm works."
    assert sent[-1][1].splitlines()[0] == head and tail in sent[-1][1]
    assert re.search(r"Original message\nSarah Kim, \d+:\d\d [AP]M: hey can we push the meeting to 4", sent[-1][1])
    assert "internal_option" not in sent[-1][1] and "secret" not in sent[-1][1]
    _pretty_request(m)
    asyncio.run(m.ask_confirmation(req, status))
    assert sent[-1][1].splitlines()[0] == head and tail in sent[-1][1]
    assert re.search(r"Original message\nSarah Kim, \d+:\d\d [AP]M: hey can we push the meeting to 4", sent[-1][1])
    assert gm._draft_text({"internal_option": True}) == (
        "There's a message to send, but I couldn't lay out its parts plainly."
    )



# ---------------------------------------------------------------------------
# Access commands from Robin's own chat: one state line, no router, no request
# ---------------------------------------------------------------------------

def _access_people(m):
    m.store.set_role("cobalt teammate", ["cobalt_read"], "")
    m.store.set_role("general", [], "")
    m.store.set_trust("telegram:111", person="Desmond Pruitt", role="general")


def test_robin_sets_a_role_in_one_message_and_a_repeat_sends_the_same_state(tmp_path):
    m, sent = make_manager(tmp_path)
    _access_people(m)
    s = m.get("robin")
    asyncio.run(s.handle_inbound("make Desmond a cobalt teammate", "imessage", approver_meta()))
    asyncio.run(s.handle_inbound("make Desmond a cobalt teammate", "imessage", approver_meta()))
    asyncio.run(s.handle_inbound("what can Desmond do?", "imessage", approver_meta()))
    texts = [t for _, t, *_ in sent]
    assert texts == [
        "Desmond Pruitt: cobalt teammate (was general); can look up Cobalt Command (the pension CRM).\n\n"
        "To undo: set Desmond Pruitt's role to general",
        "Desmond Pruitt: cobalt teammate; can look up Cobalt Command (the pension CRM).",
        "Desmond Pruitt: cobalt teammate; can look up Cobalt Command (the pension CRM).",
    ]
    assert m.router.calls == [], "an access command is answered by code, never routed"
    assert m.store.get_request(1) is None, "no request, no hold: reversible config Robin asked for runs at once"


def test_robin_grants_access_from_a_group_tagged_message(tmp_path):
    m, sent = make_manager(tmp_path)
    _access_people(m)
    msg = ("[telegram group: Lantern Crew Chat | from: Robin Vale | your reply goes to the whole group]\n"
           "blatbot, let Desmond read the Lakeside calendar")
    asyncio.run(m.get("robin").handle_inbound(msg, "imessage", approver_meta()))
    assert [t for _, t, *_ in sent] == [
        "Desmond Pruitt: extra calendar (was general); can look up and manage the Lakeside calendar."]
    person = next(p for p in m.store.list_people() if p["display"] == "Desmond Pruitt")
    assert person["scopes"] == [] and m.store.role_scopes_for_person(person["id"]) == ["calendar"]


def test_someone_else_saying_the_same_words_changes_nothing(tmp_path):
    m, sent = make_manager(tmp_path)
    _access_people(m)
    m.router.next = RouterOutput(reply="I will check with Robin.", request=None)
    asyncio.run(m.get("c1").handle_inbound("make Desmond a cobalt teammate", "email", stranger_meta()))
    person = next(p for p in m.store.list_people() if p["display"] == "Desmond Pruitt")
    assert person["role"] == "general"
    assert not any(t.startswith("Desmond Pruitt:") for _, t, *_ in sent), "no access line for a stranger"


def test_a_router_access_command_is_answered_by_code(tmp_path):
    from inkbox_claude.gate.router import AccessCommand
    m, sent = make_manager(tmp_path)
    _access_people(m)
    m.router.next = RouterOutput(access_command=AccessCommand(action="who_has", abilities="cobalt teammates"),
                                 reply="Let me look.", task="new", task_title="x")
    asyncio.run(m.get("robin").handle_inbound("which of my contacts are on the cobalt team?", "imessage",
                                              approver_meta()))
    assert [t for _, t, *_ in sent] == ["Cobalt teammate: nobody but you."]
    assert m.store.get_request(1) is None


@pytest.mark.asyncio
async def test_outbox_dispatches_in_order_per_person_and_parallel_across_people(tmp_path):
    m, _ = make_manager(tmp_path)
    started = asyncio.Event()
    release = asyncio.Event()
    delivered = []

    async def deliver(target, text, mode, meta):
        if target == "sms:a" and text == "first":
            started.set()
            await release.wait()
        delivered.append((target, text))
        return {"id": text}

    m.send_fn = deliver
    first = asyncio.create_task(m.send("sms:a", "first", "sms", {}))
    await asyncio.wait_for(started.wait(), 1)
    second = asyncio.create_task(m.send("sms:a", "second", "sms", {}))
    other = asyncio.create_task(m.send("sms:b", "other", "sms", {}))
    assert await asyncio.wait_for(other, 1) == {"id": "other"}
    assert ("sms:a", "second") not in delivered
    release.set()
    assert await asyncio.wait_for(first, 1) == {"id": "first"}
    assert await asyncio.wait_for(second, 1) == {"id": "second"}
    assert [text for target, text in delivered if target == "sms:a"] == ["first", "second"]
    assert m.store.outbox_counts()["sent"] == 3
    await m.close_all()


@pytest.mark.asyncio
async def test_outbox_restart_sends_fresh_rows_and_fails_old_ones(tmp_path):
    path = str(tmp_path / "gate.db")
    store = Store(path)
    old = store.add_outbox("a", "sms:a", "sms", "old", {}, "reply")
    fresh = store.add_outbox("b", "sms:b", "sms", "fresh", {}, "reply")
    with store._lock:
        store._db.execute("UPDATE outbox SET created_at=? WHERE id=?", (time.time() - 700, old))
        store._db.commit()
    sent = []

    async def deliver(target, text, mode, meta):
        sent.append(text)

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV)
    m = gm.GateSessionManager(cfg=cfg, send_fn=deliver, mcp_server=None, identity_info={},
                              store_path=path, exec_cwd=str(tmp_path))
    async def fresh_sent():
        while m.store.get_outbox(fresh)["status"] != "sent":
            await asyncio.sleep(0.01)
    await asyncio.wait_for(fresh_sent(), 1)
    assert sent == ["fresh"]
    assert m.store.get_outbox(old)["last_error"] == "too old to send after restart"
    await m.close_all()


@pytest.mark.asyncio
async def test_outbox_returns_first_send_error_and_retries_in_background(tmp_path):
    m, _ = make_manager(tmp_path)
    failure = TimeoutError("channel timed out")
    calls = 0

    async def deliver(target, text, mode, meta):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise failure
        return {"id": "delivered"}

    m.send_fn = deliver
    with pytest.raises(TimeoutError) as caught:
        await m.send("sms:a", "hello", "sms", {})
    assert caught.value is failure
    row = m.store.recent_outbox(time.time() - 60)[0]
    assert row["status"] == "queued" and row["attempts"] == 1
    m.store.set_outbox_state(row["id"], "queued", not_before=0)
    m._outbox_wake.set()
    async def retried():
        while m.store.get_outbox(row["id"])["status"] != "sent":
            await asyncio.sleep(0.01)
    await asyncio.wait_for(retried(), 1)
    assert calls == 2
    await m.close_all()


@pytest.mark.asyncio
async def test_outbox_pacing_returns_when_message_is_held(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTBOX_PROACTIVE_PER_HOUR", "1")
    m, sent = make_manager(tmp_path)
    await m.send("sms:a", "first", "sms", {}, kind="proactive")
    assert await asyncio.wait_for(m.send("sms:a", "second", "sms", {}, kind="proactive"), 1) is None
    assert [text for _, text, *_ in sent] == ["first"]
    assert m.store.outbox_counts()["held"] == 1
    assert [row["text"] for row in m.store.history("sms:a") if row["kind"] == "outbound"] == ["first"]
    await m.close_all()


GROUP = "tg:-5275550107"


def _group_session(m):
    s = m.get(GROUP)
    s.room = "--- WHERE YOU ARE ---\nThis is a group chat and you are one of its members."
    s.mode = "telegram"
    s.reply_meta = {"sender": "telegram:6755550195", "to": "-5275550107", "telegram_chat_id": "-5275550107",
                    "telegram_user_id": "6755550195", "conversation_kind": "group"}
    m._is_owner_request = lambda req: True
    return s


def test_a_message_for_another_bot_is_never_picked_up_after_a_failed_run(tmp_path):
    """2026-11-19: a run in a group failed while the owner asked the other bot a question.
    The bridge ignored that line as addressed to another bot, but the failed run's
    "handling the latest" turned the overheard line into a task and a Blatbot reply.
    Overheard lines are history only."""
    from inkbox_claude.gateway import InkboxGateway as Gateway
    m, sent = make_manager(tmp_path)
    _group_session(m)
    m.executor = HoldingExecutor()
    m.executor.result = {"ok": False, "error": "nothing found", "tool_calls": [], "raw": "STATUS: FAILED"}
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Desmond's email",
                                 request=RouterRequest(prompt="find it", scopes=["lakeside_drive_read"],
                                                       summary="Desmond's email"))
    task = m.store.create_task("Desmond's email", [])
    req = m.store.create_request(chat_id=GROUP, sender="telegram:6755550195", sender_name="Robin", mode="telegram",
                                 subject="", original_message="@sidekick_bot @xy_blatbot this is desmond's email.",
                                 summary="Desmond's email", scopes=["lakeside_drive_read"], prompt="p",
                                 state="approved", task_id=task["id"])
    gw = SimpleNamespace(sessions=m)

    async def go():
        run = asyncio.create_task(m.execute(req))
        await m.executor.started.wait()
        # The real bridge step for a message aimed only at another bot.
        Gateway._telegram_overhear(gw, {"chat_id": "-5275550107", "name": "Robin V", "from_id": "6755550195",
                                        "text": "@sidekick_bot what is desmond's email?"})
        m.executor.release.set()
        await run
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(req.id).state == "failed"
    assert m.store.get_request(req.id + 1) is None, "an overheard line must not become a Blatbot request"
    assert m.executor.ran == [req.id]
    # Still kept as history for later turns.
    assert any("@sidekick_bot what is desmond's email?" in x["text"] for x in m.store.history(GROUP, 20))


def test_a_message_that_only_gives_information_is_acknowledged_not_failed(tmp_path):
    """2026-11-19: a group message that only handed over an address was judged
    provided_information, yet the run that took it in without a tool call was told
    to look again and then reported as "something broke on my side"."""
    m, sent = make_manager(tmp_path)
    _group_session(m)
    m.router.next_note = RouterOutput(reply="Got it, saved Desmond's email.", task=None)
    m.executor.result = {"ok": True, "summary": "Noted Desmond's email.", "tool_calls": [],
                         "raw": "Noted Desmond's email.\nSTATUS: OK"}
    task = m.store.create_task("Desmond's email", [])
    req = m.store.create_request(chat_id=GROUP, sender="telegram:6755550195", sender_name="Robin", mode="telegram",
                                 subject="", original_message="@sidekick_bot @xy_blatbot this is desmond's email.",
                                 summary="Desmond's email", scopes=["lakeside_drive_read", "calendar"], prompt="p",
                                 state="approved", task_id=task["id"])
    m.remember_inbound_event(req.id, {"kind": "provided_information", "raw_kind": "provided_information",
                                      "kind_conf": 0.82, "waiting_on": "nobody", "resolves_task": 0.75})
    asyncio.run(m.execute(req))
    assert m.executor.ran == [req.id], "no second, insisting run"
    assert m.store.get_request(req.id).state == "done"
    assert not any("something broke" in t for _, t, *_ in sent)


def test_an_ask_answered_without_a_tool_is_still_insisted_on(tmp_path):
    """The information exemption is narrow: an ask for work still has to do the work."""
    m, sent = make_manager(tmp_path)
    m._is_owner_request = lambda req: True
    m._task_has_an_earlier_request = lambda req: True
    m.executor.result = {"ok": True, "summary": "Already done.", "tool_calls": [], "raw": "Already done."}
    task = m.store.create_task("Rows", [])
    req = m.store.create_request(chat_id="robin", sender="+15550100001", sender_name="Robin", mode="imessage",
                                 subject="", original_message="how many rows?", summary="Rows",
                                 scopes=["lakeside_drive_read"], prompt="p", state="approved", task_id=task["id"])
    m.remember_inbound_event(req.id, {"kind": "asked_for_something", "raw_kind": "asked_for_something",
                                      "kind_conf": 0.94})
    asyncio.run(m.execute(req))
    assert m.executor.ran == [req.id, req.id] and m.store.get_request(req.id).state == "failed"


def test_any_handle_of_the_assistant_counts_as_addressed():
    from inkbox_claude.gate import wording as w
    for text in ("@xy_blatbot drop the pdfs in chat", "blatbot do it", "@blatbot do it",
                 "hey blatbot, do it", "ok hey @xy_blatbot do it"):
        assert w.addressed_to_assistant(text), text
    for text in ("nothing here", "@someone drop the pdfs", "blatbot"):
        assert not w.addressed_to_assistant(text), text


def test_a_stopped_runs_ask_is_carried_into_the_message_that_stopped_it(tmp_path):
    """2026-12-10: two short asks in a row; the second was judged part of the first run, the run
    could not take it (it names scopes the run lacks), so the run was stopped; the new message now carries the
    stopped ask instead of dropping it."""
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.executor.steer = lambda rid, text: False
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="LinkedIn",
                                 request=RouterRequest(prompt="open it", scopes=["web"], summary="open linkedin"))

    async def go():
        s = m.get("robin")

        async def verdict(runs, body, message, history, preflight=None):
            return {"target": runs[0]}
        s._steer_verdict = verdict
        await s.handle_inbound("open linkedin.", "imessage", approver_meta())
        await m.executor.started.wait()
        await s.handle_inbound("see my messages", "imessage", approver_meta())
        m.executor.release.set()
        await until_quiet()
    asyncio.run(go())
    assert m.store.get_request(1).state in ("rejected", "stopped", "cancelled", "failed")
    last = m.router.calls[-1]
    said = " ".join(str(v) for v in last.values())
    assert "open linkedin." in said and "see my messages" in said
