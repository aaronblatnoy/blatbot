"""What the assistant sent lately is read with every incoming message (gate/sentcontext.py), and a local
build tool's proof goes out through the gateway so it is part of that (gate/localproof.py).

The owner's rule (2026-12-12): what it sent him lately is part of the context. The fixture is invented: a clip of a shop console's diagram (boxes Cart, Pricing,
Courier, Receipts), then "what is courier?", "courier box", "that you had just sent". No network.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import stat
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from inkbox_claude.gate import dmfloor, imagetool, localproof, manager as gm, sentcontext, taskpick, wording
from inkbox_claude.gate.router import Router, RouterOutput, RouterRequest

from test_gate import APPROVER_CONV, FakeExecutor, FakeRouter, approver_meta, stranger_meta
from test_parallel_runs import Picker

CLIP_CAPTION = "Checkout flow"
CLIP_ABOUT = "the shop console's diagram: boxes Cart, Pricing, Courier, Receipts"
OWNER_TG = "777000111"


def make_manager(tmp_path, *, telegram_owner=True):
    sent = []
    ids = itertools.count(100)

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))
        tg = (meta or {}).get("telegram_chat_id")
        return {"id": f"tg:{tg}:{next(ids)}" if tg else f"msg-{next(ids)}"}

    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV, approver_phone="+15550100001")
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    if telegram_owner:
        m.approver_telegram_id = OWNER_TG
    m.router = FakeRouter()
    m.router.next = RouterOutput(reply="The Courier box hands paid orders to delivery.", request=None)
    m.executor = FakeExecutor()
    return m, sent


def sent_row(m, chat_id, target, text, *, ago=60.0, mode="telegram", kind="reply", meta=None, pid=None):
    """One delivered outbox row, sent `ago` seconds ago."""
    row = m.store.add_outbox(chat_id, target, mode, text, dict(meta or {}), kind)
    m.store.set_outbox_state(row, "sent", provider_message_id=pid or f"pid-{row}")
    m.store._db.execute("UPDATE outbox SET sent_at=? WHERE id=?", (time.time() - ago, row))
    m.store._db.commit()
    return row


def reader(m, *, record_id="owner", owner=True, chat_id="owner-chat", reply_to=""):
    """A session as sentcontext.for_session sees one."""
    return SimpleNamespace(m=m, record_id=record_id, chat_id=chat_id, reads_all_tasks=lambda: owner,
                           reply_meta={"reply_to_message_id": reply_to} if reply_to else {})


def clip_file(tmp_path) -> Path:
    p = tmp_path / "checkout.mp4"
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    return p


@pytest.fixture(autouse=True)
def _generated(tmp_path, monkeypatch):
    monkeypatch.setattr(imagetool, "GENERATED_DIR", tmp_path / "generated")
    monkeypatch.delenv(sentcontext.KNOB, raising=False)


# --- the window ----------------------------------------------------------------------------------

def test_the_window_keeps_what_is_inside_and_follows_the_setting(tmp_path, monkeypatch):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Inside: the board is live.", ago=3600)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Outside: the venue is booked.", ago=30 * 3600)
    block = sentcontext.for_session(reader(m))
    assert "Inside: the board is live." in block and "Outside" not in block
    assert block.startswith("--- WHAT YOU SENT IN THE PAST 24 HOURS")
    assert sentcontext.READ_FIRST in block
    monkeypatch.setenv(sentcontext.KNOB, "48")
    block = sentcontext.for_session(reader(m))
    assert "Inside" in block and "Outside: the venue is booked." in block and "PAST 48 HOURS" in block
    assert block.index("Outside") < block.index("Inside")          # newest last
    monkeypatch.setenv(sentcontext.KNOB, "0")
    assert sentcontext.for_session(reader(m)) == ""


def test_only_what_actually_went_out_counts(tmp_path):
    m, _ = make_manager(tmp_path)
    queued = m.store.add_outbox("owner", f"tg:{OWNER_TG}", "telegram", "Still queued.", {}, "reply")
    held = m.store.add_outbox("owner", f"tg:{OWNER_TG}", "telegram", "Held for a yes.", {}, "reply")
    m.store.hold_outbox(held)
    assert queued and sentcontext.for_session(reader(m)) == ""


# --- the budget ----------------------------------------------------------------------------------

def test_the_budget_drops_the_oldest_first_and_never_cuts_an_entry(tmp_path):
    m, _ = make_manager(tmp_path)
    bodies = [(f"Update {i:02d}: " + ("the export runs nightly and the reminder fires at nine. " * 6)).strip()
              for i in range(30)]
    for i, body in enumerate(bodies):
        sent_row(m, "owner", f"tg:{OWNER_TG}", body, ago=(30 - i) * 60)
    block = sentcontext.for_session(reader(m))
    entries = block.split("\n\n[sent ")
    assert len(block) <= sentcontext.BUDGET_CHARS + 600              # the entries' budget plus the header
    kept = [b for b in bodies if b in block]
    assert kept == bodies[-len(kept):] and 0 < len(kept) < len(bodies)   # the newest, whole
    assert all(b[:12] not in block for b in bodies[:-len(kept)])        # the oldest: gone entirely
    assert f"({len(bodies) - len(kept)} earlier sends in this window left out for length.)" in block
    assert len(entries) == len(kept) + 1


def test_an_entry_too_long_to_fit_is_shortened_whole_not_cut(tmp_path):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "An older short note.", ago=600)
    long = "Weekly report, first line.\n\n" + ("Row of figures that goes on. " * 400)
    sent_row(m, "owner", f"tg:{OWNER_TG}", long, ago=60, meta={"summary": "The weekly report: 12 rows."})
    block = sentcontext.for_session(reader(m))
    assert sentcontext.SHORTENED_MARK in block and "The weekly report: 12 rows." in block
    assert "Row of figures" not in block                             # nothing of it is cut in
    assert "An older short note." in block


# --- whose outbox --------------------------------------------------------------------------------

def _three_chats(m):
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Owner: your draft is saved.", ago=300)
    sent_row(m, "tg:-1009", "tg:-1009", "Group: the room is booked for Friday.", ago=200,
             meta={"group_title": "Book Club", "conversation_kind": "group", "telegram_chat_id": "-1009"})
    sent_row(m, "tg:5550", "tg:5550", "Dana: your login works now.", ago=100,
             meta={"contact": {"name": "Dana Whitfield"}, "telegram_chat_id": "5550"})


def test_the_owners_own_chat_sees_every_send_with_where_it_went(tmp_path):
    m, _ = make_manager(tmp_path)
    _three_chats(m)
    block = sentcontext.for_session(reader(m))
    assert "Owner: your draft is saved." in block and "Group: the room is booked" in block and "Dana: your login" in block
    assert "reply · to this chat on Telegram]" in block
    assert "message to someone · to the group Book Club on Telegram]" in block
    assert "message to someone · to Dana Whitfield on Telegram]" in block


def test_a_group_sees_only_what_was_sent_to_it(tmp_path):
    m, _ = make_manager(tmp_path)
    _three_chats(m)
    block = sentcontext.for_session(reader(m, record_id="tg:-1009", owner=False, chat_id="tg:-1009"))
    assert "Group: the room is booked for Friday." in block
    assert "Owner:" not in block and "Dana:" not in block
    assert "to this chat on Telegram" in block


def test_one_person_never_sees_another_persons_exchange(tmp_path):
    m, _ = make_manager(tmp_path)
    _three_chats(m)
    block = sentcontext.for_session(reader(m, record_id="tg:5550", owner=False, chat_id="tg:5550"))
    assert "Dana: your login works now." in block
    assert "Owner:" not in block and "Group:" not in block
    stranger = sentcontext.for_session(reader(m, record_id="tg:8888", owner=False, chat_id="tg:8888"))
    assert stranger == ""
    # Pointing a reply at someone else's message does not bring it in either.
    row = m.store.sent_outbox_since(0)[0]
    other = sentcontext.for_session(reader(m, record_id="tg:8888", owner=False, chat_id="tg:8888",
                                           reply_to=row["provider_message_id"]))
    assert other == ""


def test_a_real_strangers_turn_reads_only_its_own_sends(tmp_path):
    m, _ = make_manager(tmp_path, telegram_owner=False)
    seen = []

    async def route(**kw):
        seen.append(sentcontext.current())
        return RouterOutput(reply="Noted, thanks.", request=None)
    m.router.route = route
    _three_chats(m)

    async def go():
        await m.get("c1").handle_inbound("hello there", "email", stranger_meta())
        await m.get("c1").handle_inbound("one more thing", "email", stranger_meta())
    asyncio.run(go())
    assert seen[0] == ""                                   # nothing was sent to this person yet
    assert "Noted, thanks." in seen[-1]                     # its own earlier reply
    assert all("Owner:" not in s and "Dana:" not in s and "Group:" not in s for s in seen)


# --- a reply to a specific message ---------------------------------------------------------------

def test_the_message_being_replied_to_comes_first_even_outside_the_window(tmp_path):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Three days ago: the Pricing rules doc.", ago=3 * 86400,
             pid=f"tg:{OWNER_TG}:42")
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Just now: the board is live.", ago=60)
    block = sentcontext.for_session(reader(m, reply_to=f"tg:{OWNER_TG}:42"))
    first = block.split("\n\n")[2]
    assert first.startswith(f"[{sentcontext.REPLIED_MARK} · sent ")
    assert "Three days ago: the Pricing rules doc." in first
    assert block.index("Three days ago") < block.index("Just now")


def test_a_replied_to_message_inside_the_window_is_not_listed_twice(tmp_path):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "The Cart box keeps the basket.", ago=120, pid=f"tg:{OWNER_TG}:7")
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Anything else?", ago=60)
    block = sentcontext.for_session(reader(m, reply_to=f"tg:{OWNER_TG}:7"))
    assert block.count("The Cart box keeps the basket.") == 1
    assert block.index(sentcontext.REPLIED_MARK) < block.index("Anything else?")


def test_today_telegram_already_puts_its_copy_of_the_replied_message_in_the_body():
    """What existed before this change: Telegram's own copy (words, caption, files) in the message body.
    sentcontext adds the outbox's record of it (kind, where it went, the whole words and what it shows)."""
    from inkbox_claude import chatfiles
    block = chatfiles.reply_block({"name": "Shopbot", "username": "shopbot", "is_bot": True,
                                   "text": CLIP_CAPTION, "date": 0}, "")
    assert "THE MESSAGE THIS REPLIES TO" in block and CLIP_CAPTION in block and "Courier" not in block


# --- proof from a local tool ---------------------------------------------------------------------

def test_a_local_proof_is_kept_with_its_caption_and_about_and_read_with_the_next_message(tmp_path):
    m, sent = make_manager(tmp_path)
    out = asyncio.run(localproof.send(m, {"path": str(clip_file(tmp_path)), "caption": CLIP_CAPTION,
                                          "about": CLIP_ABOUT}))
    assert out["ok"] and out["outbox_id"]
    target, text, mode, meta = sent[-1]
    assert (target, text, mode) == (f"tg:{OWNER_TG}", CLIP_CAPTION, "telegram")
    assert meta["generated_videos"] and meta["proof_about"] == CLIP_ABOUT and meta["photo_caption"]
    row = m.store.get_outbox(out["outbox_id"])
    assert row["status"] == "sent" and row["chat_id"] == "owner" and row["text"] == CLIP_CAPTION
    assert json.loads(row["meta_json"])["proof_about"] == CLIP_ABOUT
    seen = []

    async def route(**kw):
        seen.append(sentcontext.current())
        return RouterOutput(reply="The Courier box hands paid orders to delivery.", request=None)
    m.router.route = route
    asyncio.run(m.get("robin").handle_inbound("what is courier?", "imessage", approver_meta()))
    assert "proof clip · to this chat on Telegram]" in seen[-1]
    assert f"caption: {CLIP_CAPTION}" in seen[-1] and f"shows: {CLIP_ABOUT}" in seen[-1]


def test_the_local_way_sends_only_to_the_owners_private_chat(tmp_path):
    m, sent = make_manager(tmp_path)
    clip = str(clip_file(tmp_path))
    for to in ("tg:-1009", "dana@example.org", "imessage:someone-else"):
        for key in ("to", "chat_id", "target"):
            with pytest.raises(localproof.Refused):
                asyncio.run(localproof.send(m, {"path": clip, "caption": "x", key: to}))
    assert sent == []
    out = asyncio.run(localproof.send(m, {"path": clip, "caption": "x", "to": "owner"}))
    assert out["ok"] and sent[-1][0] == f"tg:{OWNER_TG}"
    # With no Telegram chat with him, his own iMessage chat; never anyone else's.
    m2, sent2 = make_manager(tmp_path / "b", telegram_owner=False)
    asyncio.run(localproof.send(m2, {"path": clip, "caption": "x"}))
    assert sent2[-1][0] == f"imessage:{APPROVER_CONV}"


def test_the_route_answers_only_on_its_own_socket(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    clip = str(clip_file(tmp_path))
    sock_dir = tempfile.mkdtemp(prefix="lp", dir="/tmp")
    sock = os.path.join(sock_dir, "local.sock")
    monkeypatch.setenv(localproof.SOCKET_ENV, sock)

    async def go():
        from aiohttp import web
        runner = await localproof.start(m)
        assert stat.S_IMODE(os.stat(sock).st_mode) == 0o600
        # Every proof names where it came from (its origin); one with none is refused (tests/test_session_loop.py).
        ok = await asyncio.to_thread(localproof.send_local, clip, CLIP_CAPTION, about=CLIP_ABOUT, sock=sock,
                                     sender={"session_id": "0f0e0d0c-1111-4222-8333-944455556666", "host": "laptop"})
        refused = await asyncio.to_thread(
            lambda: json.loads(_post_unix(sock, {"path": clip, "caption": "x", "to": "tg:-1009"})))
        # The same app reached over TCP on loopback (where the public tunnel arrives) answers nothing.
        tcp = web.AppRunner(localproof.app(m, sock))
        await tcp.setup()
        site = web.TCPSite(tcp, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as client:
            r = await client.post(f"http://127.0.0.1:{port}/proof", json={"path": clip, "caption": "x"})
        await tcp.cleanup()
        await runner.cleanup()
        return ok, refused, r.status_code
    ok, refused, tcp_status = asyncio.run(go())
    assert ok["ok"] and ok["message_id"]
    assert refused == {"ok": False, "error": "this route sends only to the owner's own private chat"}
    assert tcp_status == 404
    assert len(sent) == 1 and sent[0][1] == CLIP_CAPTION


def _post_unix(path, payload):
    conn = localproof._UnixHTTP(path)
    conn.request("POST", localproof.ROUTE, body=json.dumps(payload).encode(),
                 headers={"Content-Type": "application/json"})
    return conn.getresponse().read()


def test_the_client_prints_what_the_old_scripts_printed(tmp_path, capsys):
    code = localproof.main([str(tmp_path / "missing.png"), "x", "--socket", str(tmp_path / "none.sock")])
    assert code == 1 and capsys.readouterr().out.startswith("False None could not reach the gateway")


# --- every step that reads the message gets it -----------------------------------------------------

BLOCK = "--- WHAT YOU SENT IN THE PAST 24 HOURS ---\nREAD-FIRST\n\n[sent Sat 19:02 · proof clip · to this chat]"


@pytest.fixture
def typesafe(monkeypatch):
    """Every TypeSafe call's state, answered with nothing (each judgment then returns its default)."""
    states = []

    async def post(self, url, *, json=None, **kw):
        states.append((json or {}).get("state"))
        return httpx.Response(200, json={"answers": {}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return states


JUDGE_VIEW = "--- WHAT YOU SENT IN THE PAST HOUR ---\n[sent Sat 19:02 · proof clip]"


def _judge(states, call):
    picker = taskpick.TaskPicker(api_key="k")
    with sentcontext.turn(BLOCK, JUDGE_VIEW):
        try:
            asyncio.run(call(picker))
        except Exception:  # noqa: BLE001 -- an empty answer; the state sent is what is checked
            pass
    inside = states[-1]
    states.clear()
    try:
        asyncio.run(call(picker))
    except Exception:  # noqa: BLE001
        pass
    return inside, states[-1]


TASK = {"id": 1, "title": "Checkout diagram", "summary": "", "state": "open", "updated_at": time.time(),
        "events": [], "participants": []}


@pytest.mark.parametrize("name,call", [
    ("pick", lambda p: p.pick(message="what is courier?", history=[], candidates=[TASK], sender_label="Owner",
                              router_hint=None, proposed_title="")),
    ("judge_action", lambda p: p.judge_action(message="what is courier?", sender_label="Owner", history=[],
                                              task=None)),
    ("judge_actionable", lambda p: p.judge_actionable(message="what is courier?", history=[])),
    ("judge_event", lambda p: p.judge_event(message="what is courier?", sender_label="Owner", task=TASK,
                                            history=[])),
    ("judge_steer_or_parallel", lambda p: p.judge_steer_or_parallel(
        message="courier box", sender_label="Owner", history=[], in_group=False, addressed=False,
        runs=[{"id": 4, "asked": "what is courier?", "summary": "what is courier?", "asked_by": "Owner",
               "started": True, "asked_seconds_ago": 30, "seconds_since_last_message": 20,
               "burst_eligible": False, "doing_now": "looking"}])),
    ("plan_lookup", lambda p: p.plan_lookup(message="what is courier?", history=[], sender_label="Owner",
                                            in_view_titles=["Checkout diagram"], candidates=["courier"])),
    ("judge_ledger_tree", lambda p: p.judge_ledger_tree(message="what is courier?", history=[],
                                                        entries=[{"id": 1, "title": "Checkout diagram",
                                                                  "categories": ["work"], "line": "T1"}])),
])
def test_each_judgment_of_the_message_gets_what_was_sent(typesafe, name, call):
    inside, outside = _judge(typesafe, call)
    assert inside["what_you_sent_recently"] == JUDGE_VIEW, name
    assert "what_you_sent_recently" not in outside, name          # unchanged outside a turn


@pytest.fixture
def writer(monkeypatch):
    prompts = []
    r = Router(api_key="k", model="m")

    async def chat(messages, json_mode=True):
        prompts.append(messages[1]["content"])          # the step's own prompt (a retry appends after it)
        return json.dumps({"reply": "ok", "needs_action": False, "query": None, "reason": "r"})
    monkeypatch.setattr(r, "_chat", chat)
    return r, prompts


JUDGE = "--- WHAT YOU SENT IN THE PAST HOUR ---\nREAD-FIRST\n\n[sent Sat 19:02 · proof clip]"


@pytest.mark.parametrize("name,call,view", [
    ("route", lambda r: r.route(history=[], message="what is courier?", mode="telegram", sender="owner",
                                contact_notes="", is_approver=True, action=False), "whole"),
    ("plan_query", lambda r: r.plan_query(history=[], message="what is courier?", in_view="", is_approver=True), "judge"),
    ("judge_needs_action", lambda r: r.judge_needs_action(history=[], message="what is courier?"), "judge"),
    ("plain_talk", lambda r: r.plain_talk(room="A group.", history=[], message="what is courier?"), "whole"),
])
def test_the_reply_writer_and_its_task_query_get_what_was_sent(writer, name, call, view):
    """The writer's reply gets the whole block; its own decisions (the task query, its action flag) get the
    judgments' tighter view."""
    r, prompts = writer
    with sentcontext.turn(BLOCK, JUDGE):
        asyncio.run(call(r))
    want, other = (BLOCK, JUDGE) if view == "whole" else (JUDGE, BLOCK)
    assert want in prompts[-1] and other not in prompts[-1], name
    asyncio.run(call(r))
    assert BLOCK not in prompts[-1] and "WHAT YOU SENT" not in prompts[-1], name


def test_the_runs_prompt_carries_what_was_sent(tmp_path):
    m, _ = make_manager(tmp_path)
    s = m.get("robin")
    s.reply_meta = approver_meta()
    task = m.store.create_task("Checkout diagram")
    with sentcontext.turn(BLOCK):
        prompt = s.build_task_prompt("what is courier?", [], task)
    assert BLOCK in prompt and prompt.index("THEIR MESSAGE") < prompt.index(BLOCK) < prompt.index("RECENT CONVERSATION")
    assert BLOCK not in s.build_task_prompt("what is courier?", [], task)


class RecordingPicker(Picker):
    """Jev's stand-in: records what each judgment of the message was given."""
    def __init__(self):
        super().__init__()
        self.action = True
        self.seen = {}

    def _see(self, name):
        self.seen.setdefault(name, []).append(sentcontext.judgment())

    async def pick(self, **kw):
        self._see("pick")
        return await super().pick(**kw)

    async def judge_action(self, **kw):
        self._see("judge_action")
        return await super().judge_action(**kw)

    async def judge_actionable(self, **kw):
        self._see("judge_actionable")
        return await super().judge_actionable(**kw)

    async def judge_event(self, **kw):
        self._see("judge_event")
        return await super().judge_event(**kw)

    async def plan_lookup(self, **kw):
        self._see("plan_lookup")
        return {"lookup": None, "text": "", "confidence": 0.0, "reason": "none"}


def test_a_turn_hands_every_step_the_same_view(tmp_path, monkeypatch):
    """Through a real turn: the judgments, the writer and the run all read the sent clip."""
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, _ = make_manager(tmp_path)
    m.task_picker = RecordingPicker()
    m.router_defines_requests = False
    writes = []

    async def route(**kw):
        if kw.get("message") == "what is courier?":
            writes.append(sentcontext.current())
        return RouterOutput(reply="Looking at the Courier box.", task_title="Courier box")
    m.router.route = route

    async def plan_query(**kw):
        writes.append(sentcontext.judgment())
    m.router.plan_query = plan_query
    asyncio.run(localproof.send(m, {"path": str(clip_file(tmp_path)), "caption": CLIP_CAPTION,
                                    "about": CLIP_ABOUT}))
    asyncio.run(m.get("robin").handle_inbound("what is courier?", "imessage", approver_meta()))
    seen = m.task_picker.seen
    assert set(seen) >= {"pick", "judge_action", "judge_actionable", "plan_lookup"}
    for name, views in seen.items():
        assert all(CLIP_ABOUT in v for v in views), name
    assert writes and all(CLIP_ABOUT in v for v in writes)
    req = m.store.get_request(1)
    assert req is not None and CLIP_ABOUT in req.prompt and "caption: Checkout flow" in req.prompt
    assert sentcontext.current() == ""                      # nothing is left behind after the turn


# --- the fixture: a clip, "what is courier?", "courier box", "that you had just sent" --------------

class AskingExecutor:
    """The run asks one question, then (answered) works until released, taking steers."""
    def __init__(self, question="Which courier do you mean?"):
        self.question = question
        self.calls = []
        self.steers = []
        self.release = asyncio.Event()

    async def run(self, req, **kw):
        self.calls.append((req.id, kw))
        if len(self.calls) == 1:
            return {"ok": False, "summary": "", "raw": "", "tool_calls": [],
                    "ask": {"question": self.question, "kind": "input"},
                    "deferred": {"kind": "ask", "id": "call-1", "session_id": "s-1"}}
        await self.release.wait()
        return {"ok": True, "summary": "The Courier box hands paid orders to delivery.",
                "raw": "The Courier box hands paid orders to delivery.", "tool_calls": ["WebSearch"]}

    def steer(self, rid, text):
        self.steers.append((rid, text))
        return True


FIXTURE_MESSAGES = ("what is courier?", "courier box", "that you had just sent")


def _fixture_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, sent = make_manager(tmp_path)
    m.task_picker = RecordingPicker()
    m.router_defines_requests = False
    writes = []

    async def route(**kw):
        if kw.get("message") in FIXTURE_MESSAGES:            # not a result coming back: his message
            writes.append(sentcontext.current())
        if kw.get("action") is False:
            return RouterOutput(reply="The Courier box hands paid orders to delivery.")
        return RouterOutput(reply="Looking at the Courier box.", task_title="Courier box")
    m.router.route = route
    return m, sent, writes


def test_fixture_every_step_reads_the_clip_with_what_is_courier(tmp_path, monkeypatch):
    m, sent, writes = _fixture_manager(tmp_path, monkeypatch)
    out = asyncio.run(localproof.send(m, {"path": str(clip_file(tmp_path)), "caption": CLIP_CAPTION,
                                          "about": CLIP_ABOUT}))
    m.store._db.execute("UPDATE outbox SET sent_at=? WHERE id=?", (time.time() - 120, out["outbox_id"]))
    m.store._db.commit()

    async def go():
        for text in FIXTURE_MESSAGES:
            await m.get("robin").handle_inbound(text, "imessage", approver_meta())
            await asyncio.sleep(0.02)
    asyncio.run(go())
    views = [v for vs in m.task_picker.seen.values() for v in vs] + writes
    assert views and all(f"caption: {CLIP_CAPTION}" in v and f"shows: {CLIP_ABOUT}" in v for v in views)
    assert all("2 min ago" in v or "3 min ago" in v for v in m.task_picker.seen["judge_action"][:1])
    said = [t for _, t, *_ in sent]
    assert wording.STEER_ACK not in said
    assert not any("adding" in t.lower() for t in said)


def test_fixture_the_rest_of_an_answer_to_a_runs_question_is_taken_in_without_a_promise(tmp_path, monkeypatch):
    """A second message seconds after the answer to a run's question is the rest of that answer: it goes
    in silently, never acknowledged as something new."""
    m, sent, _ = _fixture_manager(tmp_path, monkeypatch)
    m.executor = AskingExecutor()

    async def go():
        await m.get("robin").handle_inbound("what is courier?", "imessage", approver_meta())
        for _ in range(100):
            req = m.store.get_request(1)
            if req is not None and req.state == "pending":
                break
            await asyncio.sleep(0.01)
        assert m.store.get_request(1).state == "pending"            # the run asked its question
        await m.get("robin").handle_inbound("courier box", "imessage", approver_meta())
        for _ in range(100):
            if len(m.executor.calls) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(m.executor.calls) == 2                            # his answer resumed the run
        await m.get("robin").handle_inbound("that you had just sent", "imessage", approver_meta())
        await asyncio.sleep(0.05)
        steers = list(m.executor.steers)
        m.executor.release.set()
        await asyncio.sleep(0.1)
        return steers
    steers = asyncio.run(go())
    assert steers and steers[-1][0] == 1 and "that you had just sent" in steers[-1][1]
    said = [t for _, t, *_ in sent]
    assert "Which courier do you mean?" in " ".join(said)
    assert wording.STEER_ACK not in said
    assert m.store.get_request(2) is None                           # nothing new was started


# --- the judgments' tighter view, and one read per turn ----------------------------------------------

def test_the_judgments_see_the_last_minutes_and_the_replied_message_the_writer_sees_the_day(tmp_path):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Old card: the Pricing rules doc.", ago=5 * 3600, pid=f"tg:{OWNER_TG}:9")
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Twenty minutes ago: the gym renewal.", ago=20 * 60)
    for i in range(7):
        sent_row(m, "owner", f"tg:{OWNER_TG}", f"Recent note {i}.", ago=(9 - i) * 60)
    full, judge = sentcontext.views_for_session(reader(m, reply_to=f"tg:{OWNER_TG}:9"))
    assert "Twenty minutes ago" in full and all(f"Recent note {i}." in full for i in range(7))
    assert judge.startswith("--- WHAT YOU SENT IN THE PAST 10 MINUTES")
    assert "Twenty minutes ago" not in judge                              # outside the judgments' window
    assert [i for i in range(7) if f"Recent note {i}." in judge] == [2, 3, 4, 5, 6]   # the newest five
    assert "Old card: the Pricing rules doc." in judge.split("\n\n")[2]   # replied-to, first, any age
    assert len(judge) <= sentcontext.JUDGE_BUDGET_CHARS + 600


def test_nothing_in_the_last_minutes_means_no_view_for_the_judgments(tmp_path):
    m, _ = make_manager(tmp_path)
    sent_row(m, "owner", f"tg:{OWNER_TG}", "Earlier: the photo backup finished.", ago=30 * 60)
    full, judge = sentcontext.views_for_session(reader(m))
    assert "photo backup" in full and judge == ""


def test_a_turn_reads_the_outbox_once(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DECIDE_GRAPH", "1")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, _ = make_manager(tmp_path)
    m.task_picker = RecordingPicker()
    m.router_defines_requests = False
    sent_row(m, "owner", f"tg:{OWNER_TG}", "The board is live.", ago=60)
    reads = []
    real = m.store.sent_outbox_since
    monkeypatch.setattr(m.store, "sent_outbox_since", lambda *a, **k: reads.append(1) or real(*a, **k))
    m.router.next = RouterOutput(reply="Sure.", request=None)

    async def quiet(*a, **k):       # the floor under the work this turn starts is a send of its own, after the turn
        return ""
    monkeypatch.setattr(dmfloor, "after_request", quiet)
    asyncio.run(m.get("robin").handle_inbound("what is live?", "imessage", approver_meta()))
    assert len(reads) == 1
    assert sum(len(v) for v in m.task_picker.seen.values()) >= 4          # several judgments, one read
