"""The replay tool (gate/replay/): cases, checks, winding a store back, the walls, and one turn played through
the real gate with fakes for the models. Every exchange here is invented: an owner, Robin, a stranger writing
about a booking, a proof photo of a made-up page. No network, no model, no Postgres.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import sentcontext
from inkbox_claude.gate.replay import cases, checks, rewind, runner, sandbox, worker
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.gate.store import Store

from test_gate import APPROVER_CONV, FakeRouter, approver_meta, stranger_meta


# ---- cases --------------------------------------------------------------------------------------------

def test_case_defaults_and_checks_parsed():
    c = cases.validate({"id": "a", "event": 12, "expect": [{"says": "no card", "check": "no_card"},
                                                            {"says": "name", "check": {"name_matches": "venue"}}]})
    assert c["events"] == [12] and c["group"] == "works" and c["run_reads"] == 0
    assert c["expect"][0] == {"says": "no card", "check": "no_card", "arg": True}
    assert c["expect"][1]["check"] == "name_matches" and c["expect"][1]["arg"] == "venue"


@pytest.mark.parametrize("bad", [
    {"id": "a", "expect": [{"check": "no_card"}]},                                   # no event
    {"id": "a", "events": [1], "expect": []},                                       # no expectation
    {"id": "a", "events": [1], "expect": [{"check": "made_up_check"}]},              # unknown check
    {"id": "a", "events": [1], "group": "other", "expect": [{"check": "no_card"}]},  # unknown group
])
def test_case_refused(bad):
    with pytest.raises(cases.CaseError):
        cases.validate(bad)


def test_case_folder_ids_unique(tmp_path):
    for name in ("one.yaml", "two.yaml"):
        (tmp_path / name).write_text("id: same\nevents: [1]\nexpect:\n  - check: no_card\n")
    with pytest.raises(cases.CaseError):
        cases.load_dir(str(tmp_path))
    (tmp_path / "two.yaml").write_text("id: other\nevents: [2]\nexpect:\n  - check: no_card\n")
    assert [c["id"] for c in cases.load_dir(str(tmp_path), ["other"])] == ["other"]


# ---- checks -------------------------------------------------------------------------------------------

def outcome(**kw):
    base = {"message": {"body": "book the hall for friday"}, "path": {"answered": [], "comment": [], "steered": []},
            "requests": [], "sent": [], "runs": [], "task": None, "replied_to": None, "sent_context": "",
            "violations": [], "errors": []}
    base.update(kw)
    return base


def card(text, buttons):
    return {"to_owner": True, "card": True, "text": text, "buttons": [buttons]}


def test_card_checks():
    plain = outcome(sent=[card("Is this done\n\n↩ book the hall for friday · 3:57 PM", ["Run", "Skip", "Edit"])],
                    requests=[{"id": 4, "name": "Is this done", "scopes": ["web"], "new": True}])
    assert not checks.no_card(plain, True)[0]
    assert not checks.card_question_with_options(plain, True)[0]
    assert not checks.no_card_repeating(plain, True)[0]
    asking = outcome(sent=[card("Which hall, the east one or the north one?", ["East hall", "North hall", "Skip"])])
    assert checks.card_question_with_options(asking, True)[0]
    assert checks.no_card_repeating(asking, True)[0]
    assert checks.no_card(outcome(sent=[{"to_owner": True, "card": False, "text": "Booked."}]), True)[0]


def test_name_and_scope_checks():
    o = outcome(requests=[{"id": 4, "name": "Has the hall been booked?", "scopes": ["calendar", "web", "vault:home"],
                           "new": True}])
    assert not checks.name_not_question(o, True)[0]
    assert checks.name_matches(o, "hall")[0] and not checks.name_matches(o, "venue")[0]
    assert checks.scopes_include(o, ["calendar"])[0] and not checks.scopes_include(o, ["mail_read"])[0]
    assert checks.scopes_only(o, ["calendar"])[0]          # web and notes folders are read past
    assert not checks.scopes_exclude(o, ["calendar"])[0]
    assert checks.scopes_any_of(o, ["mail_read", "calendar"])[0]
    assert not checks.scopes_include(outcome(), ["calendar"])[0]    # no request: fails and says so


def test_path_checks():
    o = outcome(path={"answered": [{"request": 9, "question": "Which hall?", "task_id": 3}],
                      "comment": [{"caption": "Hall page: map pinned"}], "steered": [7]},
                task={"id": 3, "title": "book the hall"})
    assert checks.answer_to(o, 9)[0] and not checks.not_answer(o, True)[0]
    assert not checks.not_comment(o, True)[0] and checks.comment(o, True)[0]
    assert checks.steered(o, 7)[0] and not checks.no_steer(o, True)[0]
    assert checks.tied_to_task(o, 3)[0] and not checks.not_tied_to_task(o, 3)[0]
    assert checks.feedback_on(o, "map pinned")[0]


def test_text_and_context_checks():
    o = outcome(sent=[{"to_owner": True, "text": "Sign in to the hall's site and I will book it."}],
                runs=[{"request_id": 4, "system": "You are running ONE approved task", "prompt": "book it",
                       "tool_calls": [{"tool": "mcp__hall__search", "args": {"day": "friday"}, "read": True}]}],
                replied_to={"id": 31, "words": "Hall page: map pinned"})
    assert not checks.nothing_matches(o, "sign(ed)?[ -]?in")[0]
    assert checks.sent_matches(o, "book it")[0] and checks.replied(o, True)[0]
    assert checks.context_has(o, "ONE approved task")[0] and checks.context_has(o, "map pinned")[0]
    assert checks.tied_to_sent(o, 31)[0] and not checks.tied_to_sent(o, 32)[0]
    assert checks.tool_args_match(o, "friday")[0] and checks.only_reads(o, True)[0]
    assert checks.run_started(o, True)[0] and not checks.no_run(o, True)[0]


def test_answered_or_working():
    assert checks.answered_or_working(outcome(sent=[{"to_owner": True, "text": "It came from the deck run."}]), True)[0]
    assert checks.answered_or_working(outcome(runs=[{"request_id": 3, "summary": "Where the task came from"}]), True)[0]
    assert not checks.answered_or_working(outcome(), True)[0]


def test_violation_fails_every_check():
    case = cases.validate({"id": "a", "events": [1], "expect": [{"says": "no card", "check": "no_card"}]})
    got = checks.evaluate(case, outcome(violations=[{"what": "network to example.org:443"}]))
    assert got[0]["passed"] is False and "blocked" in got[0]["why"]


# ---- winding a store back -----------------------------------------------------------------------------

def _at(store, table, row_id, ts, col="created_at"):
    store._db.execute(f"UPDATE {table} SET {col}=? WHERE id=?", (ts, row_id))
    store._db.commit()


def test_rewind_removes_later_rows_and_restores_a_waiting_question(tmp_path):
    path = str(tmp_path / "g.db")
    s = Store(path)
    t0 = 1_800_000_000.0
    task = s.create_task("book the hall")
    _at(s, "tasks", task["id"], t0 - 600)
    req = s.create_request(chat_id="c1", sender="robin", sender_name="Robin", mode="telegram", subject="",
                           original_message="book the hall", summary="Book the hall", scopes=["calendar"],
                           prompt="book the hall", state="failed", task_id=task["id"])
    s._db.execute("UPDATE requests SET created_at=?, updated_at=? WHERE id=?", (t0 - 500, t0 + 60, req.id))
    s.task_event(task["id"], "request", "Book the hall [scopes: calendar]", request_id=req.id)
    s.task_event(task["id"], "request", "Asked Robin: Which hall, east or north?", request_id=req.id)
    s.task_event(task["id"], "approved", "Robin answered: east", request_id=req.id)
    s.task_event(task["id"], "failed", "Book the hall -> could not reach the site", request_id=req.id)
    ids = [r[0] for r in s._db.execute("SELECT id FROM task_events ORDER BY id").fetchall()]
    for i, ts in zip(ids, (t0 - 500, t0 - 400, t0 + 1, t0 + 50)):
        _at(s, "task_events", i, ts)
    early = s.add_message("owner", "inbound", "book the hall", "telegram")
    late = s.add_message("owner", "outbound", "Could not reach the site.", "telegram")
    _at(s, "messages", early, t0 - 500)
    _at(s, "messages", late, t0 + 55)
    ev = s.insert_inbox_event("tg:1", "telegram", "m1", "telegram", "east", {"sender": "telegram:1"})
    later = s.insert_inbox_event("tg:1", "telegram", "m2", "telegram", "thanks", {"sender": "telegram:1"})
    _at(s, "inbox_events", ev, t0)
    _at(s, "inbox_events", later, t0 + 90)
    item = {"caption": "Hall page: map pinned", "at": t0 - 300, "status": "approved", "approved_at": t0 + 5,
            "history": [{"at": t0 + 5, "what": "approve"}], "reviews": [{"at": t0 + 6, "verdict": "approve"}],
            "comments": []}
    s.set_setting("PROOF_TICK:abcd1234", json.dumps(item))
    s._db.execute("UPDATE settings SET updated_at=? WHERE name='PROOF_TICK:abcd1234'", (t0 + 6,))
    s._db.commit()

    db = rewind.Db(sqlite3.connect(path), "sqlite")
    got = rewind.rewind(db, t0, keep_events=[ev])

    row = db.q("SELECT state, status_json FROM requests WHERE id=?", (req.id,))[0]
    status = json.loads(row["status_json"])
    assert row["state"] == "pending"
    assert status["deferred"]["kind"] == "ask" and status["ask"]["question"] == "Which hall, east or north?"
    assert [r["id"] for r in db.q("SELECT id FROM messages")] == [early]
    assert {r["id"]: r["status"] for r in db.q("SELECT id, status FROM inbox_events")} == {ev: "started"}
    assert len(db.q("SELECT id FROM task_events")) == 2
    proof = json.loads(db.q("SELECT value FROM settings WHERE name='PROOF_TICK:abcd1234'")[0]["value"])
    assert proof["status"] == "open" and proof["history"] == [] and "approved_at" not in proof
    assert task["id"] in got["reindex"]
    assert any(f"request #{req.id}" in n and "pending" in n for n in got["notes"])


def test_rewind_keeps_a_request_running_at_the_moment(tmp_path):
    path = str(tmp_path / "g.db")
    s = Store(path)
    t0 = 1_800_000_000.0
    task = s.create_task("count the chairs")
    req = s.create_request(chat_id="c1", sender="robin", sender_name="Robin", mode="telegram", subject="",
                           original_message="count the chairs", summary="Count the chairs", scopes=["web"],
                           prompt="count the chairs", state="done", task_id=task["id"])
    s._db.execute("UPDATE requests SET created_at=?, updated_at=? WHERE id=?", (t0 - 30, t0 + 30, req.id))
    s.task_event(task["id"], "request", "Count the chairs [scopes: web]", request_id=req.id)
    s.task_event(task["id"], "done", "Count the chairs -> 40", request_id=req.id)
    ids = [r[0] for r in s._db.execute("SELECT id FROM task_events ORDER BY id").fetchall()]
    _at(s, "task_events", ids[0], t0 - 30)
    _at(s, "task_events", ids[1], t0 + 30)
    db = rewind.Db(sqlite3.connect(path), "sqlite")
    got = rewind.rewind(db, t0)
    assert db.q("SELECT state FROM requests WHERE id=?", (req.id,))[0]["state"] == "running"
    assert req.id in got["running"]


# ---- the walls and the clock --------------------------------------------------------------------------

def test_clock_reads_the_moment_and_can_be_put_back():
    at = 1_800_000_000.0
    undo = sandbox.set_clock(at)
    try:
        assert abs(time.time() - at) < 5
        assert abs(datetime.datetime.now().timestamp() - at) < 5
        assert time.strftime("%Y", time.localtime()) == time.strftime("%Y", time.localtime(at))
    finally:
        undo()
    assert abs(time.time() - at) > 3600


def test_walls_refuse_and_record(monkeypatch):
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])
    walls = sandbox.Walls(["models.example.com"], [8888])
    assert walls._allowed_name("models.example.com", 443)
    assert walls._allowed_name("127.0.0.1", 8888) and not walls._allowed_name("127.0.0.1", 5000)
    assert not walls._allowed_name("chat.example.org", 443)
    with pytest.raises(PermissionError):
        walls._hook("socket.connect", (None, ("203.0.113.7", 443)))
    with pytest.raises(PermissionError):
        walls._hook("subprocess.Popen", (None, ["ssh", "laptop", "osascript"], None, None))
    with sandbox.allow_claude():
        walls._hook("subprocess.Popen", (None, ["/opt/tools/claude", "--print"], None, None))
    with pytest.raises(PermissionError):
        walls._hook("subprocess.Popen", (None, ["/opt/tools/claude", "--print"], None, None))
    walls._hook("socket.connect", (None, ("127.0.0.1", 8888)))
    assert [v["what"] for v in sandbox.VIOLATIONS] == ["network to 203.0.113.7:443", "subprocess to ssh",
                                                       "subprocess to claude"]


def test_known_reads_are_refused_but_not_violations(monkeypatch):
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])
    monkeypatch.setattr(sandbox, "REFUSED_READS", [])
    monkeypatch.setattr(sandbox, "_caller_frames", lambda: ["profilehold:_pane_sessions", "profilehold:holders"])
    walls = sandbox.Walls([], [])
    with pytest.raises(PermissionError):
        walls._hook("subprocess.Popen", ("/usr/bin/tmux", ["tmux", "list-panes"], None, None))
    assert sandbox.VIOLATIONS == [] and sandbox.REFUSED_READS[0]["what"] == "subprocess to tmux"


def test_resolver_refuses_names_off_the_list(monkeypatch):
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])
    walls = sandbox.Walls(["localhost"], [])
    walls._real_getaddrinfo = lambda host, port, *a, **kw: [(2, 1, 6, "", ("127.0.0.1", port))]
    resolve = walls.resolver()
    assert resolve("localhost", 443)[0][4][0] == "127.0.0.1" and "127.0.0.1" in walls.ips
    with pytest.raises(PermissionError):
        resolve("chat.example.org", 443)


def test_recorder_keeps_text_and_buttons():
    rec = sandbox.Recorder(owner_target=lambda target, meta: target == "tg:1")
    got = asyncio.run(rec.send_fn("tg:1", "Which hall?", "telegram",
                                  {"telegram_chat_id": "1", "telegram_buttons": [[{"text": "East"}, {"text": "North"}]]}))
    assert got["message_id"].startswith("tg:1:")
    assert rec.sent[0]["buttons"] == [["East", "North"]] and rec.sent[0]["card"] and rec.sent[0]["to_owner"]
    asyncio.run(rec.telegram_call("editMessageReplyMarkup", {"chat_id": "1", "reply_markup": {"inline_keyboard": []}}))
    assert rec.telegram[0]["method"] == "editMessageReplyMarkup"


# ---- one turn through the real gate -------------------------------------------------------------------

class ParkingExecutor:
    """Stands where Claude Code would start: asks the SDK's query for a run with tools, as the real one does."""

    async def run(self, req, context="", **kw):
        import claude_agent_sdk as sdk
        from claude_agent_sdk import ClaudeAgentOptions
        options = ClaudeAgentOptions(system_prompt={"type": "preset", "preset": "claude_code",
                                                    "append": "You are running ONE approved task."},
                                     allowed_tools=["mcp__hall__book"], model="sonnet")
        async for _ in sdk.query(prompt=f"--- THEIR MESSAGE ---\n{req.original_message}", options=options):
            pass
        return {"ok": True, "summary": "booked", "raw": "booked", "tool_calls": []}


@pytest.fixture
def restore_patches(monkeypatch):
    """What instrument() and install_query() replace, put back after the test."""
    import claude_agent_sdk as sdk
    from inkbox_claude.gate import executor, outside, profilehold, proofreview, runstatus, understand
    monkeypatch.setattr(outside, "check", outside.check)
    monkeypatch.setattr(profilehold, "shared_list", profilehold.shared_list)
    monkeypatch.setattr(profilehold, "shared_call", profilehold.shared_call)
    monkeypatch.setattr(understand, "observers", list(understand.observers))
    monkeypatch.setattr(sdk, "query", sdk.query)
    monkeypatch.setattr(executor, "query", executor.query)
    monkeypatch.setattr(sentcontext, "read_for_session", sentcontext.read_for_session)
    monkeypatch.setattr(gm.GateSession, "_steer_into_run", gm.GateSession._steer_into_run)
    monkeypatch.setattr(proofreview, "comment", proofreview.comment)
    monkeypatch.setattr(runstatus, "answer", runstatus.answer)
    monkeypatch.setattr(worker, "PARKED", set())
    monkeypatch.setattr(worker, "_PARK", None)
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])


def make_gate(tmp_path, recorder):
    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV)
    m = gm.GateSessionManager(cfg=cfg, send_fn=recorder.send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.router = FakeRouter()
    m.executor = ParkingExecutor()
    recorder.owner_target = m._is_owner_target
    return m


def event(n, chat_id, mode, body, meta):
    return {"id": n, "chat_id": chat_id, "mode": mode, "body": body, "meta_json": json.dumps(meta),
            "created_at": time.time()}


@pytest.mark.slow
def test_a_stranger_ask_becomes_a_card_and_his_own_ask_a_parked_run(tmp_path, restore_patches):
    recorder = sandbox.Recorder()
    m = make_gate(tmp_path, recorder)
    db = rewind.Db(sqlite3.connect(str(tmp_path / "gate.db")), "sqlite")
    fidelity = {"at": time.time(), "notes": [], "deleted": {}}
    m.router.next = RouterOutput(reply=None, request=RouterRequest(prompt="Book the north hall for Friday",
                                                                    scopes=["calendar"], summary="Book the north hall"))
    got = {}

    async def turn_of(name, events, recorder):
        turn = worker.Turn()
        worker.install_query(turn)
        worker.instrument(m, turn)
        m.send_fn = recorder.send_fn
        before = worker.snapshot(db)
        await worker.play(m, events, turn, recorder, settle_s=10, parked_idle_s=0.2, quiet_idle_s=2)
        got[name] = json.loads(json.dumps(worker.outcome({"id": name}, events, turn, recorder,
                                                         worker.diff(db, before, events[0]["body"]), fidelity),
                                          default=str))

    async def both():          # one event loop, as in the worker: the gate's locks belong to it
        await turn_of("ask", [event(1, "c1", "email", "can you book the north hall for friday?", stranger_meta())],
                      recorder)
        m.router.next = RouterOutput(reply="On it.", request=RouterRequest(
            prompt="Book the east hall for Saturday", scopes=["calendar"], summary="Book the east hall"))
        await turn_of("own", [event(2, "robin", "imessage", "book the east hall for saturday", approver_meta())],
                      sandbox.Recorder(owner_target=m._is_owner_target))

    asyncio.run(both())
    o = got["ask"]
    assert [(r["name"], r["state"], r["new"]) for r in o["requests"]] == [("Book the north hall", "pending", True)]
    assert any(s["to_owner"] and s["card"] for s in o["sent"])
    assert o["runs"] == [] and o["violations"] == []
    assert o["requests"][0]["id"] not in [r["id"] for r in got["own"]["requests"]]
    o2 = got["own"]
    assert o2["runs"], (o2["errors"], o2["notes"], o2["path"], [s["text"] for s in o2["sent"]], o2["requests"])
    run = o2["runs"][0]
    rid = run["request_id"]
    assert run["system"] == "You are running ONE approved task."
    assert "book the east hall" in run["prompt"] and run["allowed_tools"] == ["mcp__hall__book"]
    assert m.store.get_request(rid).state == "running"         # parked where Claude Code would begin
    assert any(s["to_owner"] and s["text"] == "On it." for s in o2["sent"])
    case = cases.validate({"id": "own", "events": [2], "expect": [
        {"says": "the work starts", "check": "run_started"},
        {"says": "no card", "check": "no_card"},
        {"says": "the name is about the hall", "check": {"name_matches": "east hall"}},
        {"says": "reads the calendar", "check": {"scopes_include": ["calendar"]}}]})
    assert all(r["passed"] for r in checks.evaluate(case, o2)), checks.evaluate(case, o2)


# ---- the runner ---------------------------------------------------------------------------------------

def test_runner_names_only_replay_databases():
    assert runner._ident("blatbot_replay_c_1_2") == '"blatbot_replay_c_1_2"'
    for bad in ("blatbot", "blatbot_replay_x; DROP", "postgres"):
        with pytest.raises(RuntimeError):
            runner._ident(bad)


def test_sandbox_command_is_read_only_with_a_throwaway_home(tmp_path):
    cmd = runner._bwrap(str(tmp_path), "/opt/code", ["python", "-m", "blatbot_replay.worker"])
    assert cmd[:4] == ["bwrap", "--ro-bind", "/", "/"]
    assert "--tmp-overlay" in cmd and ["--bind", str(tmp_path), str(tmp_path)] == cmd[cmd.index("--bind"):cmd.index("--bind") + 3]
    assert cmd[-3:] == ["python", "-m", "blatbot_replay.worker"]


def test_table_counts_and_spend():
    rows = [{"id": "a", "status": "PASS", "why": "all checks pass", "checks": [{"passed": True}], "usd": 0.02, "calls": 9},
            {"id": "b", "status": "FAIL", "why": "no card: a card was sent", "checks": [{"passed": False}], "usd": 0.03,
             "calls": 11}]
    text = runner.table(rows, {"a": {"group": "works"}, "b": {"group": "failure"}})
    assert "1 passed, 1 failed, 0 could not run" in text and "$0.05" in text and "(20 model calls)" in text


# ---- the one-step reading, timing, repeated runs, memory as of the message -------------------------------------

def test_memory_is_read_as_it_was_when_the_message_arrived():
    at = datetime.datetime(2026, 3, 2, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
    before, after = "2026-03-01T09:00:00Z", "2026-03-03T09:00:00Z"
    assert worker.as_of({"fact": "Robin works at the lakeside club", "created_at": after}, at) is None
    assert worker.as_of({"fact": "x", "created_at": before, "expired_at": "2026-03-01T10:00:00Z"}, at) is None
    kept = worker.as_of({"fact": "Sam is a work contact", "created_at": before, "invalid_at": after,
                         "expired_at": after}, at)
    assert kept["fact"] == "Sam is a work contact" and kept["invalid_at"] is None and kept["expired_at"] is None
    assert worker.as_of({"fact": "no date"}, at) is None


def test_memory_in_a_replay_is_searched_only_and_bounded(monkeypatch):
    from inkbox_claude.gate import graphmem
    at = datetime.datetime(2026, 3, 2, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
    asked = []

    def real_search(query, chat_id, is_approver, max_facts=12, timeout=4.0, groups=None, as_of=""):
        asked.append(as_of)
        return [{"fact": "old", "created_at": "2026-03-01T09:00:00Z"}, {"fact": "new", "created_at": "2026-03-05T09:00:00Z"}]
    for name in ("search", "_post", "_get", "record", "write_now"):
        monkeypatch.setattr(graphmem, name, getattr(graphmem, name))
    monkeypatch.setattr(graphmem, "search", real_search)
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])
    worker.bound_brain(at)
    assert [f["fact"] for f in graphmem.search("q", "owner", True)] == ["old"]
    assert asked and asked[0].startswith("2026-03-02T12:00")
    with pytest.raises(PermissionError):
        graphmem._post("/messages", {}, 1.0)
    assert sandbox.VIOLATIONS and "write to long-term memory" in sandbox.VIOLATIONS[0]["what"]
    assert graphmem.record("owner", "inbound", "x") is None


def test_the_reads_that_confirm_a_facts_items_are_reads_in_a_replay_and_bounded(monkeypatch):
    """The memory service's reads by id and by name are asked with POST; a replay lets them through as reads (a turn
    whose recall confirms its facts' items could not run otherwise) and leaves out what was learned later."""
    from inkbox_claude.gate import graphmem
    at = datetime.datetime(2026, 3, 2, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
    before, after = "2026-03-01T09:00:00Z", "2026-03-05T09:00:00Z"
    asked = []

    def real_post(path, payload, timeout):
        asked.append(path)
        if path == "/entity-edges/by-uuid":
            return {"facts": [{"uuid": "f-old", "fact": "old", "created_at": before},
                              {"uuid": "f-new", "fact": "new", "created_at": after}]}
        return {"episodes": [{"uuid": "e-old", "name": "msg-1", "created_at": before},
                             {"uuid": "e-new", "name": "msg-1", "created_at": after},
                             {"uuid": "e-undated", "name": "msg-2"}]}
    for name in ("search", "_post", "_get", "record", "write_now"):
        monkeypatch.setattr(graphmem, name, getattr(graphmem, name))
    monkeypatch.setattr(graphmem, "_post", real_post)
    monkeypatch.setattr(sandbox, "VIOLATIONS", [])
    worker.bound_brain(at)
    for path in ("/episodes/by-uuid", "/episodes/by-name"):
        assert [e["uuid"] for e in graphmem._post(path, {"uuids": ["e-old", "e-new"]}, 1.0)["episodes"]] == ["e-old"]
    assert [f["uuid"] for f in graphmem._post("/entity-edges/by-uuid", {"uuids": ["f-old", "f-new"]}, 1.0)["facts"]] == ["f-old"]
    assert sandbox.VIOLATIONS == [] and asked == ["/episodes/by-uuid", "/episodes/by-name", "/entity-edges/by-uuid"]
    # Anything else asked with POST is still a write, refused and recorded, and never reaches the service.
    for path in ("/messages", "/episodes/by-uuid/x", "/entity-edge/f-old"):
        with pytest.raises(PermissionError):
            graphmem._post(path, {}, 1.0)
    assert len(sandbox.VIOLATIONS) == 3 and len(asked) == 3


def test_timing_is_the_first_message_or_the_run_whichever_came_first():
    turn = worker.Turn()
    turn.started_at = 100.0
    turn.runs = [{"request_id": 1, "at": 107.5}]
    sent = [{"at": 103.0, "to_owner": True, "text": "Which one?"}, {"at": 101.0, "to_owner": False, "text": "x"}]
    t = worker.timing(turn, sent)
    assert t["first_seen_s"] == 3.0 and t["first_seen"] == "message" and t["run_began_s"] == 7.5
    t = worker.timing(turn, [])
    assert t["first_seen_s"] == 7.5 and t["first_seen"] == "run"


def test_the_decision_check_reads_what_the_step_named():
    o = {"understanding": [{"decision": {"people": [{"name": "Sam Ortiz"}], "place": "the Cobalt mailbox"}}]}
    ok, why = checks.decision_matches(o, {"people": "Sam", "place": "(?i)cobalt"})
    assert ok, why
    ok, why = checks.decision_matches(o, {"place": "home"})
    assert not ok and "place" in why
    ok, why = checks.decision_matches({"understanding": []}, {"people": "Sam"})
    assert not ok and "chain decided" in why
    c = cases.validate({"id": "a", "events": [1], "expect": [
        {"says": "names Sam", "check": {"decision_matches": {"people": "Sam"}}}]})
    assert c["expect"][0]["arg"] == {"people": "Sam"}


def test_repeated_runs_are_tallied_per_case():
    rows = [{"id": "a", "status": "PASS", "why": "", "usd": 0.02, "first_seen_s": 6.0},
            {"id": "a", "status": "FAIL", "why": "no card: a card was sent", "usd": 0.04, "first_seen_s": 8.0},
            {"id": "a", "status": "PASS", "why": "", "usd": 0.03, "first_seen_s": 7.0},
            {"id": "b", "status": "PASS", "why": "", "usd": 0.01, "first_seen_s": None}]
    text = runner.tally(rows, {"a": {"group": "works"}, "b": {"group": "works"}}, 3)
    line_a = next(ln for ln in text.splitlines() if ln.startswith("a "))
    assert "2/3" in line_a and "7.0 s" in line_a and "$0.030" in line_a and "no card" in line_a
    assert "3/4 case runs passed" in text


def test_the_worker_takes_the_step_switch_and_the_memory_switch():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--understand", default="", choices=["", "off", "shadow", "on"])
    p.add_argument("--no-brain", action="store_true")
    from inkbox_claude.gate.replay import __main__ as cli
    import inspect
    src = inspect.getsource(cli.main)
    assert "--runs" in src and "--understand" in src and "--no-brain" in src
    src = inspect.getsource(worker.main)
    assert '"--understand"' in src and '"--no-brain"' in src and "bound_brain(at)" in src


# ---- the worker starts from the copy of the tool that runs alone --------------------------------------------

def _as_the_worker(tmp_path, *argv):
    """A process started as runner.run_case starts a worker: the replay folder copied alone as `blatbot_replay`, beside
    the code under test, and nothing else of this checkout in reach."""
    tool, code = runner._tool_copy(str(tmp_path)), str(Path(__file__).resolve().parents[1])
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": os.pathsep.join([code, tool]), "GATE_DB_PATH": "postgresql://127.0.0.1:1/not_a_replay_copy"}
    return subprocess.run([sys.executable, *argv], env=env, cwd=str(tmp_path), capture_output=True, text=True, timeout=120)


def test_the_worker_starts_and_reads_its_case_from_the_copied_tool(tmp_path):
    case = tmp_path / "probe.yaml"
    case.write_text("id: probe\nevents: [1]\nexpect:\n  - check: {card_layout: {parts: 4}}\n")
    r = _as_the_worker(tmp_path, "-m", "blatbot_replay.worker", "--case", str(case), "--out", str(tmp_path / "out.json"))
    # It got past its imports and its case, to its own refusal of a database that is no replay copy.
    assert r.returncode == 2 and "refusing: GATE_DB_PATH is not a replay copy" in r.stderr, r.stderr[-600:]


def test_every_module_of_the_copied_tool_loads_with_none_of_the_bots_code(tmp_path):
    names = sorted(p.stem for p in Path(runner.__file__).parent.glob("*.py") if not p.stem.startswith("__"))
    assert {"cases", "checks", "rewind", "runner", "sandbox", "worker"} <= set(names)
    # Gate code is imported only after the clock and the walls are up (worker.main).
    r = _as_the_worker(tmp_path, "-c", "import importlib, sys\n"
                       f"for n in {names!r}: importlib.import_module('blatbot_replay.' + n)\n"
                       "print([m for m in sys.modules if m.split('.')[0] == 'inkbox_claude'])")
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stderr[-600:] or r.stdout


# ---- the machine's Claude login is never refreshed inside the sandbox ----------------------------------------

def _login(tmp_path, expires_in_s):
    d = tmp_path / ".claude"
    d.mkdir(exist_ok=True)
    (d / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"expiresAt": int((time.time() + expires_in_s) * 1000)}}))


def test_a_login_good_for_the_run_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _login(tmp_path, 4 * 3600)
    calls = []
    ok, why = runner.ensure_login(home=str(tmp_path), refresh=lambda: calls.append(1))
    assert ok and calls == [] and "more minutes" in why


def test_a_login_about_to_expire_is_refreshed_outside_the_sandbox_first(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _login(tmp_path, 10 * 60)
    ok, why = runner.ensure_login(home=str(tmp_path), refresh=lambda: _login(tmp_path, 8 * 3600))
    assert ok and "refreshed" in why


def test_a_login_that_cannot_be_refreshed_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _login(tmp_path, 60)
    ok, why = runner.ensure_login(home=str(tmp_path), refresh=lambda: None)
    assert not ok and "sign in again" in why
    assert runner.login_expires_at(str(tmp_path / "nowhere")) is None
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "x")
    assert runner.ensure_login(home=str(tmp_path), refresh=lambda: None)[0]


# ---------------------------------------------------------------------------------------------
# a run's note on its own task is not a call out
# ---------------------------------------------------------------------------------------------

def test_a_runs_note_on_its_own_task_neither_ends_the_run_nor_counts_as_a_write(monkeypatch):
    # 2026-12-29: every run keeps a note on its task. A replayed run that kept it before it had finished reading was
    # ended there, and the case's "only reads" check failed on a call that reaches no one.
    from inkbox_claude.gate.replay import checks, worker
    monkeypatch.setattr(worker, "is_read_call", lambda name, args: name.endswith("_search"))
    rec = {"tool_calls": []}
    assert worker.call_met(rec, "mcp__acme__mail_search", {"q": "latest"}, 2) == "read"
    assert worker.call_met(rec, "mcp__host__task_update", {"done": ["read the email"]}, 2) == "own"
    assert worker.counted_calls(rec) == 1                       # the note took none of the reads the turn may make
    assert worker.call_met(rec, "mcp__acme__mail_search", {"q": "thread"}, 2) == "read"
    assert checks.only_reads({"runs": [rec]}, None) == (True, "2 read call(s)")
    assert worker.call_met(rec, "mcp__acme__send_mail", {"to": "x"}, 5) == "stop"      # a real write still ends it
    said = checks.only_reads({"runs": [rec]}, None)
    assert said[0] is False and "send_mail" in said[1]
    assert worker.call_met({"tool_calls": []}, "mcp__acme__mail_search", {}, 0) == "stop"   # past the reads recorded

