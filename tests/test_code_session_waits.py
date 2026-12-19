"""A code session waiting on its own work is not over, and its work is never thrown away (gate/agentmux.py,
gate/devwork.py).

The miss this replays: a session's turn ended with "Waiting for the build to finish." while three background
shells it had started still ran; after three quiet minutes the run was taken as over, its worktree with every
uncommitted change was removed, and the change started again from nothing. Here tmux, the process table, the
clock and git are all faked; the repo and people are made up."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from inkbox_claude.gate import agenthook, agentmux, devwork

ASK = devwork.DevAsk(owner="sample-org", name="sample-web", task="Make the header sticky on the sample page.", text="")
SID = "00000000-0000-0000-0000-00000000abcd"


class Story(Exception):
    """Raised by a fake to end a scenario that would otherwise go on (the run is still being waited on)."""


class Clock:
    def __init__(self, now: float):
        self.now = now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def dev_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "devwork"))
    monkeypatch.delenv("GATE_DEV_TIMEOUT_S", raising=False)
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})
    return tmp_path / "devwork"


def _session(name="blatbot-code-501"):
    folder = agentmux._folder(name)
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "dir": str(folder), "cwd": str(folder), "session_id": SID, "state": "running",
            "started_at": 1_000_000.0, "mode": "pr"}
    agentmux._save(meta)
    return meta


def _hook(meta, event, at, last=""):
    entry = {"event": event, "at": at, "transcript": "/nonexistent"}
    if event == "stop":
        entry["last"] = last
    agenthook.record(Path(meta["dir"]), entry)


# ---------------------------------------------------------------------------------------------
# what counts as work of its own
# ---------------------------------------------------------------------------------------------

def _table(*extra):
    return [{"pid": 100, "ppid": 1, "args": "sh /srv/devwork/sessions/blatbot-code-501/run.sh"},
            {"pid": 101, "ppid": 100, "args": f"/usr/bin/claude --session-id {SID} --settings /x/settings.json"},
            {"pid": 102, "ppid": 101, "args": "node /opt/servers/sample-mcp/index.js --stdio"},
            {"pid": 103, "ppid": 101, "args": "/usr/bin/python3 -I /x/agenthook.py /x stop pr main"},
            {"pid": 200, "ppid": 1, "args": "/bin/bash -c npm run build"},          # not the agent's
            *extra]


def test_its_own_background_shells_count_and_its_helpers_do_not():
    helpers = [["node", "/opt/servers/sample-mcp/index.js"]]
    assert agentmux.processes_of_work(_table(), 100, SID, helpers) == []
    shell = {"pid": 104, "ppid": 101, "args": "/bin/bash -c -l source /tmp/snap.sh && eval 'npm run build'"}
    found = agentmux.processes_of_work(_table(shell), 100, SID, helpers)
    assert [r["pid"] for r in found] == [104]


def test_the_screen_counts_only_when_its_live_status_line_says_shells_still_run():
    assert agentmux.screen_shows_work("> \n  done 11:39 PM · 3 shells still running\n")
    assert agentmux.screen_shows_work("  1 shell still running")
    assert not agentmux.screen_shows_work("> \n  done 11:39 PM\n")
    assert not agentmux.screen_shows_work("  0 shells still running")


def test_own_work_reads_the_process_table_first_and_the_screen_second(monkeypatch):
    meta = _session()
    (Path(meta["dir"]) / "mcp.json").write_text('{"mcpServers": {"sample": {"command": "node", '
                                                 '"args": ["/opt/servers/sample-mcp/index.js"]}}}')
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0", "pid": "100"})
    screen = {"text": "done"}
    monkeypatch.setattr(agentmux, "capture_visible", lambda name: screen["text"])
    shell = {"pid": 104, "ppid": 101, "args": "/bin/bash -c -l eval 'npm run build'"}
    table = {"rows": _table(shell)}
    monkeypatch.setattr(agentmux, "process_table", lambda: table["rows"])
    assert agentmux.own_work(meta) and "104" in agentmux.own_work(meta)[0]
    table["rows"] = _table()
    assert agentmux.own_work(meta) == []
    screen["text"] = "done 11:39 PM · 3 shells still running"
    assert agentmux.own_work(meta)                    # the screen still says so
    table["rows"] = None                              # no process table: the screen alone decides
    assert agentmux.own_work(meta)
    screen["text"] = "done"
    assert agentmux.own_work(meta) == []


# ---------------------------------------------------------------------------------------------
# the live sequence through wait()
# ---------------------------------------------------------------------------------------------

def _live(monkeypatch, meta, *, step=60.0, register_on_enter=1):
    """A fake session: its clock moves `step` seconds per check; Enter number `register_on_enter` (and later
    ones) shows up as a submitted prompt (the hook's prompt event)."""
    clock = Clock(1_000_000.0 + 3600)
    monkeypatch.setattr(agentmux, "time", clock)
    keys, enters = [], {"n": 0}

    def pane(name):
        clock.now += step
        return {"dead": "0", "pid": "100"}
    monkeypatch.setattr(agentmux, "_pane", pane)
    monkeypatch.setattr(agentmux, "_clients", lambda name: 0)
    monkeypatch.setattr(agentmux, "capture", lambda name, lines=60: "")

    def tmux(*args, timeout=10.0):
        keys.append(args)
        if args[0] == "send-keys" and args[-1] == "Enter":
            enters["n"] += 1
            if enters["n"] >= register_on_enter:
                _hook(meta, "prompt", clock.now)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(agentmux, "_tmux", tmux)
    return clock, keys


def test_waiting_on_its_own_shells_is_not_over_then_it_is_told_once_to_finish(monkeypatch):
    meta = _session()
    t0 = 1_000_000.0
    _hook(meta, "prompt", t0)
    _hook(meta, "stop", t0 + 60, "Waiting for the build to finish.")
    clock, keys = _live(monkeypatch, meta)
    checks = {"n": 0}
    seen = {}

    def own_work(m):
        checks["n"] += 1
        if checks["n"] <= 40:                      # 40 minutes and more of quiet while its shells run
            seen["quiet_while_running"] = clock.now - (t0 + 60)
            assert keys == []                      # nothing is typed while its own work runs
            return ["process 104: /bin/bash -c npm run build"]
        if checks["n"] == 41:
            return []                              # the shells ended; still no result line
        # Told to finish: its next turn ends, again without the result line.
        return []
    monkeypatch.setattr(agentmux, "own_work", own_work)
    real_prompt_since = agentmux._prompt_since

    def after_nudge(name, at):
        if real_prompt_since(name, at) and not any(e.get("last") == "Still building." for e in agentmux.events(name)):
            _hook(meta, "stop", clock.now + 1, "Still building.")
        return real_prompt_since(name, at)
    monkeypatch.setattr(agentmux, "_prompt_since", after_nudge)
    out = asyncio.run(agentmux.wait(meta, timeout=float("inf"), poll=0))
    assert seen["quiet_while_running"] > 30 * 60
    typed = [k for k in keys if k[0] == "send-keys" and "-l" in k]
    assert len(typed) == 1 and typed[0][-1] == agentmux.FINISH_PROMPT and "\n" not in agentmux.FINISH_PROMPT
    assert [k[-1] for k in keys if k[0] == "send-keys" and "-l" not in k] == ["Enter"]
    assert agentmux.load(meta["name"])["nudged_at"]          # saved: a restart never types it again
    assert out["how"] == "quiet" and out["final"] == "Still building." and not out["timed_out"]


def test_the_instruction_is_submitted_not_left_in_the_prompt_box(monkeypatch):
    meta = _session()
    _hook(meta, "prompt", 1_000_000.0)
    _hook(meta, "stop", 1_000_060.0, "Done for now.")
    clock, keys = _live(monkeypatch, meta, register_on_enter=2)
    assert agentmux.nudge(meta, sleep=clock.sleep) is True
    assert [k[-1] for k in keys if k[0] == "send-keys"] == [agentmux.FINISH_PROMPT, "Enter", "Enter"]
    keys.clear()
    assert agentmux.nudge(meta, sleep=clock.sleep) is False and keys == []          # once only
    assert agentmux.nudge(agentmux.load(meta["name"]), sleep=clock.sleep) is False and keys == []


def test_no_time_limit_a_quiet_session_with_work_running_is_still_waited_on(monkeypatch):
    assert devwork._timeout() == float("inf")
    meta = _session()
    _hook(meta, "prompt", 1_000_000.0)
    _hook(meta, "stop", 1_000_060.0, "Waiting for the build to finish.")
    clock, keys = _live(monkeypatch, meta, step=3600.0)
    checks = {"n": 0}

    def own_work(m):
        checks["n"] += 1
        if checks["n"] > 24 * 30:                  # thirty simulated days later
            raise Story("still waiting")
        return ["process 104: /bin/bash -c npm run build"]
    monkeypatch.setattr(agentmux, "own_work", own_work)
    with pytest.raises(Story):
        asyncio.run(agentmux.wait(meta, timeout=devwork._timeout(), poll=0))
    assert keys == []


def test_a_run_that_prints_its_result_line_is_over_as_before(monkeypatch):
    meta = _session()
    _hook(meta, "prompt", 1_000_000.0)
    _hook(meta, "stop", 1_000_060.0, "RESULT: https://github.com/sample-org/sample-web/pull/7 | making it sticky")
    clock, keys = _live(monkeypatch, meta)
    monkeypatch.setattr(agentmux, "own_work", lambda m: (_ for _ in ()).throw(AssertionError("not asked")))
    out = asyncio.run(agentmux.wait(meta, timeout=float("inf"), poll=0))
    assert out["how"] == "answered" and keys == []


# ---------------------------------------------------------------------------------------------
# what happens to the worktree
# ---------------------------------------------------------------------------------------------

class Git:
    """A fake git: answers the commands keep_work and _cleanup run, and records them in order."""

    def __init__(self, *, dirty=True, push_ok=True, ahead="0"):
        self.calls, self.dirty, self.push_ok, self.ahead = [], dirty, push_ok, ahead

    async def __call__(self, cmd, cwd=None, timeout=300.0, extra_env=None):
        self.calls.append(list(cmd))
        args = cmd[1:]
        if args[:2] == ["status", "--porcelain"]:
            return 0, (" M src/header.css\n?? src/sticky.js\n" if self.dirty else ""), ""
        if args[:1] == ["rev-list"]:
            return 0, self.ahead + "\n", ""
        if args[:1] == ["push"]:
            return (0, "", "") if self.push_ok else (128, "", "remote rejected")
        return 0, "", ""

    def index(self, *words):
        for i, call in enumerate(self.calls):
            if all(w in call for w in words):
                return i
        return -1


def _fake_run(monkeypatch, tmp_path, final, pr=None):
    wt = tmp_path / "devwork" / "wt" / "r1"
    wt.mkdir(parents=True, exist_ok=True)
    (wt / ".git").write_text("gitdir: /x\n")
    started = {}

    async def prepare(ask, run_id, existing="", kept="", kept_path=""):
        started.update(existing=existing, kept=kept)
        return tmp_path / "mirror", wt, kept or existing or "blatbot/dev-r1", "main"
    monkeypatch.setattr(devwork, "_prepare", prepare)

    async def start(**kw):
        started["prompt"] = kw["prompt"]
        return {"name": kw["name"], "dir": str(agentmux._folder(kw["name"])), "model": ""}
    monkeypatch.setattr(agentmux, "start", start)

    async def wait(meta, timeout):
        assert timeout == float("inf")
        return {"final": final, "how": "quiet", "timed_out": False, "limit": None}
    monkeypatch.setattr(agentmux, "wait", wait)
    finished = []

    async def finish(meta, line):
        finished.append(line)
    monkeypatch.setattr(agentmux, "finish", finish)

    async def pr_state(ask, branch):
        return pr or {}
    monkeypatch.setattr(devwork, "_pr_state", pr_state)
    monkeypatch.setattr(agentmux, "capture", lambda name, lines=60: "")
    return wt, started, finished


def test_a_session_that_ends_without_a_pr_keeps_its_work_on_its_branch(monkeypatch, tmp_path):
    wt, _, finished = _fake_run(monkeypatch, tmp_path, "Still building.")
    git = Git()
    monkeypatch.setattr(devwork, "_run", git)
    result = asyncio.run(devwork.run(ASK, run_id="r1", mode="pr", req_id=501))
    assert not result.ok and result.kept == "blatbot/dev-r1" and not result.kept_path
    commit, push, remove = git.index("commit"), git.index("push"), git.index("worktree", "remove")
    assert -1 < git.index("add", "-A") < commit < push < remove           # committed and pushed before it goes
    assert "HEAD:refs/heads/blatbot/dev-r1" in git.calls[push]
    assert not any("main" in c for c in git.calls[push])
    assert "blatbot/dev-r1" in result.line() and "lost" not in result.line()
    assert "blatbot/dev-r1" in finished[-1]


def test_when_the_push_fails_the_worktree_is_kept(monkeypatch, tmp_path):
    wt, _, _ = _fake_run(monkeypatch, tmp_path, "FAILED: the build does not pass yet")
    git = Git(push_ok=False)
    monkeypatch.setattr(devwork, "_run", git)
    result = asyncio.run(devwork.run(ASK, run_id="r1", mode="pr", req_id=502))
    assert result.kept_path == str(wt) and git.index("worktree", "remove") == -1
    assert str(wt) in result.line()


def test_unpushed_commits_alone_are_kept_too(monkeypatch, tmp_path):
    _fake_run(monkeypatch, tmp_path, "Still building.")
    git = Git(dirty=False, ahead="2")
    monkeypatch.setattr(devwork, "_run", git)
    result = asyncio.run(devwork.run(ASK, run_id="r1", mode="pr", req_id=503))
    assert result.kept == "blatbot/dev-r1" and git.index("commit") == -1
    assert -1 < git.index("push") < git.index("worktree", "remove")


def test_a_normal_run_with_its_pr_is_unchanged(monkeypatch, tmp_path):
    _fake_run(monkeypatch, tmp_path, "DEPLOY: none\nRESULT: https://github.com/sample-org/sample-web/pull/7 | making it sticky",
              pr={"url": "https://github.com/sample-org/sample-web/pull/7", "state": "OPEN", "title": "Sticky header"})
    git = Git()
    monkeypatch.setattr(devwork, "_run", git)
    result = asyncio.run(devwork.run(ASK, run_id="r1", mode="pr", req_id=504))
    assert result.ok and result.pr_url.endswith("/pull/7") and not result.kept
    assert git.index("commit") == -1 and git.index("push") == -1 and git.index("worktree", "remove") > -1


def test_a_retry_starts_from_the_kept_branch_and_is_told_what_is_done(monkeypatch, tmp_path):
    _, started, _ = _fake_run(monkeypatch, tmp_path, "Still building.")
    git = Git(dirty=False)

    async def run(cmd, cwd=None, timeout=300.0, extra_env=None):
        if cmd[1:2] == ["log"]:
            return 0, "abc1234 Unfinished work kept from a session that ended early\n", ""
        return await git(cmd, cwd, timeout, extra_env)
    monkeypatch.setattr(devwork, "_run", run)
    result = asyncio.run(devwork.run(ASK, run_id="r2", mode="pr", req_id=505, kept="blatbot/dev-r1"))
    assert started["kept"] == "blatbot/dev-r1" and not started["existing"]
    assert "Unfinished work kept" in started["prompt"] and "finish the change" in started["prompt"]
    assert result.kept == "blatbot/dev-r1"                 # it added nothing new: the work is still there


def test_prepare_on_a_kept_branch_checks_it_out_not_the_default(monkeypatch, tmp_path):
    from inkbox_claude.gate import reporesolve
    calls = []

    async def exists(slug):
        return True
    monkeypatch.setattr(reporesolve, "exists", exists)

    async def run(cmd, cwd=None, timeout=300.0, extra_env=None):
        calls.append(list(cmd))
        if cmd[1:3] == ["symbolic-ref", "--short"]:
            return 0, "origin/main\n", ""
        return 0, "", ""
    monkeypatch.setattr(devwork, "_run", run)
    (tmp_path / "devwork" / "repos" / "sample-org__sample-web" / ".git").mkdir(parents=True)
    mirror, wt, branch, default = asyncio.run(devwork._prepare(ASK, "r3", kept="blatbot/dev-r1"))
    add = next(c for c in calls if c[1:3] == ["worktree", "add"])
    assert branch == "blatbot/dev-r1" and add[-1] == "origin/blatbot/dev-r1" and "-B" in add
