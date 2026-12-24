"""A run that dies without a result is tried again by itself before anybody hears of it (gate/carryon.py), and so is a
coding session that does not start (gate/devwork.py, gate/agentmux.py).

The miss (2026-12-23): a coding session did not start, twice, and its owner got the same failure sentence twice with
nothing tried in between. The session had stood on a question nobody answered: Claude Code asks about the repository a
worktree belongs to ("Trust this repository?"), and only "Trust this folder" was recognised."""
from __future__ import annotations

import asyncio
import json
import re
import time

import pytest

from inkbox_claude.gate import agentmux, carryon, devwork
from tests.test_carry_on import ANSWER, READ, WRITE, ask, restart, sessions, start, words  # noqa: F401

DEAD = {"ok": False, "died": True, "error": "Claude Code returned an error result (exit code: 1)", "tool_calls": [],
        "raw": "", "final_status": ""}


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    slept = []

    async def pause(seconds):
        slept.append(seconds)
    monkeypatch.setattr(carryon, "_pause", pause)
    monkeypatch.setattr(devwork, "_pause", pause)
    return slept


def run(tmp_path, results, status=None, **kw):
    """One request run to its end by a manager whose runs end with `results`, in order."""
    async def go():
        m, sent = start(tmp_path)
        rid = ask(m, "approved", status, **kw)
        left = [dict(r) for r in results]
        how = m.executor.how

        async def one(req, **k):
            how.append((k.get("resume_session") or "", k.get("continuation") or ""))
            return left.pop(0)
        m.executor.run = one
        await m.execute(m.store.get_request(rid))
        return m, sent, m.store.get_request(rid)
    return asyncio.run(go())


def test_a_run_that_dies_is_tried_again_and_nobody_hears_of_it(tmp_path, waits):
    m, sent, req = run(tmp_path, [DEAD, DEAD, ANSWER])
    assert req.state == "done" and len(m.executor.how) == 3
    assert waits == [20.0, 90.0]
    assert len(sent) == 1 and "free on Sunday" in sent[0][1]


def test_after_the_last_try_he_gets_one_message_with_try_again(tmp_path):
    m, sent, req = run(tmp_path, [DEAD] * 3)
    assert req.state == "failed" and len(m.executor.how) == 3
    assert len(sent) == 1 and "didn't go through after 3 tries" in sent[0][1]
    assert sent[0][3]["telegram_buttons"][0][0]["callback_data"] == f"follow:{req.id}:retry"


def test_the_next_run_goes_on_in_the_session_of_the_one_that_died(tmp_path, sessions):
    sid = sessions("died-1", {"type": "user"})
    m, _, req = run(tmp_path, [{**DEAD, "session_id": sid, "tool_calls": [WRITE]}, ANSWER])
    assert m.executor.how[1] == (sid, carryon.DIED) and req.state == "done"


def test_a_run_that_changed_something_and_left_no_session_is_not_run_twice(tmp_path):
    m, sent, req = run(tmp_path, [{**DEAD, "tool_calls": [WRITE]}])
    assert len(m.executor.how) == 1 and req.state == "failed" and len(sent) == 1


@pytest.mark.parametrize("result", [
    {"ok": False, "final_status": "I couldn't find that booking.", "tool_calls": [READ], "raw": "x"},
    {"ok": False, "error": "no such request", "tool_calls": []},
])
def test_a_run_that_ended_with_its_own_words_or_a_refusal_is_not_tried_again(tmp_path, result):
    m, _, req = run(tmp_path, [result])
    assert len(m.executor.how) == 1 and req.state == "failed"


def test_a_restart_between_two_tries_keeps_the_count(tmp_path):
    async def go():
        before, _ = start(tmp_path)
        rid = ask(before, "running", {carryon.TRIED: 3})
        m, sent = start(tmp_path, DEAD)
        await restart(m)
        return m, sent, m.store.get_request(rid)
    m, sent, req = asyncio.run(go())
    assert len(m.executor.ran) == 1 and req.state == "failed" and len(sent) == 1


def test_a_run_that_dies_after_its_live_wait_is_tried_again_too(tmp_path):
    async def go():
        m, sent = start(tmp_path, ANSWER)
        rid = ask(m, "running", {})
        await m.deliver_late_result(m.store.get_request(rid), dict(DEAD))
        for _ in range(100):
            if m.store.get_request(rid).state == "done":
                break
            await asyncio.sleep(0.02)
        return m, sent, m.store.get_request(rid)
    m, sent, req = asyncio.run(go())
    assert req.state == "done" and len(sent) == 1 and "free on Sunday" in sent[0][1]


def test_a_second_failure_after_his_try_again_is_never_the_same_sentence(tmp_path):
    async def go():
        m, sent = start(tmp_path, DEAD)
        rid = ask(m, "approved")
        for _ in range(3):
            await m.execute(m.store.get_request(rid))
            failed = m.store.get_request(rid)
            rid = m.retry_request(failed, approved=True).id
        return [row[1] for row in sent]
    said = asyncio.run(go())
    assert len(said) == 3 == len(set(said)) and "again" in said[1] and "3 times" in said[2]


# -- a coding session --------------------------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "dev"))
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})

    async def prepare(asked, run_id, *a, **kw):
        return tmp_path, tmp_path, "work", "main"

    async def nothing(*a, **kw):
        return {}
    monkeypatch.setattr(devwork, "_prepare", prepare)
    monkeypatch.setattr(devwork, "_keep", nothing)
    monkeypatch.setattr(devwork, "_pr_state", nothing)
    monkeypatch.setattr(devwork, "_cleanup", nothing)
    monkeypatch.setattr(agentmux, "finish", nothing)
    return devwork.DevAsk(owner="example", name="picnic", task="Add the page", text="")


def test_a_session_that_does_not_start_is_started_again_under_its_own_name(repo, monkeypatch, waits):
    names, moved = [], []

    async def begin(*, name, **kw):
        names.append(name)
        if len(names) < 3:
            raise agentmux.AgentMuxError("the agent did not start inside its tmux session within 120 seconds")
        return {"name": name}

    async def wait(meta, **kw):
        return {"final": "FAILED: no page there", "how": "stop", "timed_out": False, "limit": None}
    monkeypatch.setattr(agentmux, "start", begin)
    monkeypatch.setattr(agentmux, "wait", wait)
    monkeypatch.setattr(agentmux, "capture", lambda *a: "")
    result = asyncio.run(devwork.run(repo, mode="pr", req_id=7, on_session=moved.append))
    assert len(set(names)) == 3 and moved == names[1:] and waits == [15.0, 60.0]
    assert "did not start" not in result.error


def test_only_after_the_last_start_is_it_a_failure(repo, monkeypatch):
    names = []

    async def begin(*, name, **kw):
        names.append(name)
        raise agentmux.AgentMuxError("no reason given")
    monkeypatch.setattr(agentmux, "start", begin)
    result = asyncio.run(devwork.run(repo, mode="pr", req_id=7))
    assert len(names) == devwork.START_TRIES and "tried 3 times" in result.error


@pytest.mark.parametrize("asked", ["Trust this repository?", "Trust this folder?", "Do you trust this folder",
                                   "Adding a new directory"])
def test_every_question_before_the_start_is_recognised(asked):
    assert re.search(agentmux.TRUST_QUESTION, asked, re.I)


def test_each_question_on_the_screen_is_answered_until_the_session_starts(tmp_path, monkeypatch):
    """Two questions, one after the other, and a first answer that is lost."""
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path))
    monkeypatch.setattr(agentmux, "ANSWER_AGAIN_S", 0.0)
    asked = ["Trust this repository?", "Trust this repository?", "Adding a new directory"]
    keys = []

    def tmux(*args, **kw):
        keys.append(args[-1])
        if args[-1] == "Enter":
            asked.pop(0)

    async def instant(seconds):
        return None
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: "tmux")
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})
    monkeypatch.setattr(agentmux, "_start_sync", lambda *a: None)
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0"})
    monkeypatch.setattr(agentmux, "capture", lambda name, lines=60: f"{asked[0]}\n❯ No, exit\n  Yes" if asked else "")
    monkeypatch.setattr(agentmux, "events", lambda name: [] if asked else [{"event": "prompt"}])
    monkeypatch.setattr(agentmux, "_tmux", tmux)
    monkeypatch.setattr(agentmux.asyncio, "sleep", instant)
    name = agentmux.reserve("code", 7)
    meta = asyncio.run(agentmux.start(name=name, cwd=str(tmp_path), prompt="x", env={}, connections={}))
    assert meta["state"] == "running" and keys == ["Down", "Enter"] * 3


def test_the_repository_a_worktree_belongs_to_is_marked_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    agentmux.trust(tmp_path / "repos" / "example__picnic")
    marked = json.loads((tmp_path / ".claude.json").read_text())["projects"]
    assert marked[str((tmp_path / "repos" / "example__picnic").resolve())]["hasTrustDialogAccepted"] is True
