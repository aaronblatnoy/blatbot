"""Coding agents run inside their own tmux session (gate/agentmux.py), by code, every time.

No tmux session means no run: a coding launch without tmux fails with that reason and never
starts a hidden Claude Code process. The session's guard hook keeps the held merge held even for
someone typing into an attached session. Nothing here starts tmux or Claude Code; tmux and the
processes are faked, and every folder is a throwaway one."""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from inkbox_claude.gate import admincmd, agenthook, agentmux, devwork


@pytest.fixture(autouse=True)
def dev_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "devwork"))
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})
    # No real process table or screen: nothing of the session's own is running unless a test says so.
    monkeypatch.setattr(agentmux, "own_work", lambda meta: [])
    return tmp_path / "devwork"


ASK = devwork.DevAsk(owner="club-org", name="tail-api", task="Add Dana Lee to the member list.", text="")


def _fake_prepare(tmp_path):
    async def prepare(ask, run_id, existing=""):
        wt = tmp_path / "devwork" / "wt" / run_id
        wt.mkdir(parents=True, exist_ok=True)
        return tmp_path / "mirror", wt, existing or f"blatbot/dev-{run_id}", "main"
    return prepare


def _no_processes(monkeypatch):
    """Records every process anyone tries to start; the test then checks none was Claude Code."""
    started = []

    async def exec_(*cmd, **kwargs):
        started.append(list(cmd))
        raise AssertionError(f"no process may start here: {cmd}")

    def popen(cmd, *a, **k):
        started.append(list(cmd))
        raise AssertionError(f"no process may start here: {cmd}")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setattr(subprocess, "Popen", popen)
    return started


def test_a_coding_launch_without_tmux_cannot_happen(monkeypatch, tmp_path):
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: "")
    monkeypatch.setattr(devwork, "_prepare", _fake_prepare(tmp_path))
    cleaned = []

    async def cleanup(mirror, wt):
        cleaned.append(wt)
    monkeypatch.setattr(devwork, "_cleanup", cleanup)

    async def no_wait(seconds):
        return None
    monkeypatch.setattr(devwork, "_pause", no_wait)
    started = _no_processes(monkeypatch)

    for mode in ("pr", "merge"):
        result = asyncio.run(devwork.run(ASK, run_id=f"t-{mode}", mode=mode, req_id=931))
        assert not result.ok
        assert "tmux" in result.error and "nothing ran" in result.error
    assert started == []                 # no hidden headless run, no fallback
    assert len(cleaned) == 2             # its worktree is removed again


def test_a_session_that_does_not_come_up_is_a_failure_not_a_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr(devwork, "_prepare", _fake_prepare(tmp_path))

    async def cleanup(mirror, wt):
        pass
    monkeypatch.setattr(devwork, "_cleanup", cleanup)

    def broken(meta, prompt, env, model):
        raise agentmux.AgentMuxError("tmux could not start the session: server exited")
    monkeypatch.setattr(agentmux, "_start_sync", broken)

    async def no_wait(seconds):
        return None
    monkeypatch.setattr(devwork, "_pause", no_wait)
    started = _no_processes(monkeypatch)
    result = asyncio.run(devwork.run(ASK, run_id="t-broken", mode="pr", req_id=932))
    # Tried again by itself, each start under a name of its own; after the last one it is a failure.
    assert not result.ok and "server exited" in result.error and result.session == "blatbot-code-932-3"
    assert started == []


def test_the_session_is_the_interactive_agent_in_a_named_detached_tmux_session(monkeypatch, tmp_path):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(agentmux.subprocess, "run", run)
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0", "pid": "4242"})
    monkeypatch.setattr(agentmux, "ensure_trusted", lambda folder: None)
    monkeypatch.setattr(agentmux.shutil, "which", lambda name: None)       # no systemd-run here
    name = agentmux.reserve("code", 931)
    assert name == "blatbot-code-931"
    meta = {"name": name, "dir": str(agentmux._folder(name)), "cwd": str(tmp_path), "mode": "pr", "default": "main",
            "session_id": "00000000-0000-0000-0000-000000000001", "title": "Add Dana Lee"}
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "CLAUDE_CODE_OAUTH_TOKEN": "secret-token-value"}
    agentmux._start_sync(meta, "the whole task", env, "")
    new = next(c for c in calls if "new-session" in c)
    assert new[new.index("-s") + 1] == name and "-d" in new
    assert "CLAUDE_CODE_OAUTH_TOKEN=secret-token-value" in new          # through tmux, in memory only
    script = (agentmux._folder(name) / "run.sh").read_text()
    assert "exec env -i" in script and "--session-id" in script and "--settings" in script
    assert " -p " not in script and "secret-token-value" not in script
    settings = json.loads((agentmux._folder(name) / "settings.json").read_text())
    assert set(settings["hooks"]) == {"Stop", "UserPromptSubmit", "PreToolUse"}
    assert (agentmux._folder(name) / "prompt.txt").read_text() == "the whole task"


def test_names_are_short_predictable_and_never_shared():
    assert agentmux.reserve("code", 931) == "blatbot-code-931"
    assert agentmux.reserve("code", 931) == "blatbot-code-931-2"
    assert agentmux.reserve("dev", "1209-1305") == "blatbot-dev-1209-1305"


@pytest.mark.parametrize("command,mode,refused", [
    ("gh pr merge 12 --squash", "pr", True),
    ("cd repo && gh pr merge https://github.com/o/r/pull/1", "pr", True),
    ("gh api -X PUT repos/o/r/pulls/3/merge", "pr", True),
    ("gh pr merge 12 --squash --delete-branch", "merge", False),     # the owner's own "dev" command
    ("git push origin main", "merge", True),
    ("git push origin HEAD:main", "pr", True),
    ("git push -u origin blatbot/dev-1", "pr", False),
    ("git push -u origin feature/main-fix", "pr", False),
    ("npx vercel@latest deploy --prod --yes", "pr", True),
    ("systemctl --user restart blatbot", "pr", True),
    ("gh pr create --fill", "pr", False),
    ("pytest -q", "pr", False),
])
def test_the_guard_keeps_held_writes_held_even_when_typed_by_hand(command, mode, refused):
    why = agenthook.blocked({"tool_name": "Bash", "tool_input": {"command": command}}, mode, "main")
    assert bool(why) is refused


def test_the_guard_refuses_sending_through_a_connection(tmp_path):
    assert agenthook.blocked({"tool_name": "mcp__mail__send_message", "tool_input": {}}, "pr", "main")
    assert not agenthook.blocked({"tool_name": "mcp__github__get_file_contents", "tool_input": {}}, "pr", "main")
    folder = tmp_path / "s"
    code = agenthook.main(["hook", str(folder), "guard", "pr", "main"],
                          stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 1"}}))
    assert code == 2
    assert json.loads((folder / "events.jsonl").read_text().splitlines()[0])["event"] == "blocked"


def _session(name="blatbot-code-7", **extra):
    folder = agentmux._folder(name)
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "dir": str(folder), "cwd": str(folder), "session_id": "s", "state": "running",
            "started_at": time.time() - 60, **extra}
    agentmux._save(meta)
    return meta


def _hook(meta, event, at, last=""):
    entry = {"event": event, "at": at, "transcript": "/nonexistent"}
    if event == "stop":
        entry["last"] = last
    agenthook.record(Path(meta["dir"]), entry)


def test_the_run_is_over_when_the_agent_answered_and_nobody_is_typing(monkeypatch):
    meta = _session()
    attached = {"n": 0}
    alive = {"dead": "0"}
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": alive["dead"], "pid": "1"})
    monkeypatch.setattr(agentmux, "_clients", lambda name: attached["n"])
    t = time.time()
    _hook(meta, "prompt", t - 50)
    assert agentmux.done(meta, now=t) is None                         # working
    _hook(meta, "stop", t - 30, "Opened it.\nRESULT: https://github.com/o/r/pull/1 | adding Dana")
    assert agentmux.done(meta, now=t) == "answered"
    attached["n"] = 1
    assert agentmux.done(meta, now=t) is None                         # someone is attached: wait
    attached["n"] = 0
    _hook(meta, "prompt", t - 10)                                     # he typed more
    assert agentmux.done(meta, now=t) is None
    _hook(meta, "stop", t - 5, "Done with that too.")
    assert agentmux.done(meta, now=t) is None                         # no result line yet: give it time
    assert agentmux.done(meta, now=t + agentmux.QUIET_S + 1) == "quiet"
    assert agentmux.final_words(meta) == "Done with that too."
    alive["dead"] = "1"
    assert agentmux.done(meta, now=t) == "exited"


def test_a_restart_picks_the_session_up_again_instead_of_running_twice(monkeypatch, tmp_path):
    meta = _session("blatbot-code-931", req_id=931, wt=str(tmp_path), mirror=str(tmp_path), branch="blatbot/dev-x",
                    default="main", mode="pr")
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0", "pid": "1"})

    async def never(*a, **k):
        raise AssertionError("a picked-up session is not prepared or started again")
    monkeypatch.setattr(devwork, "_prepare", never)
    monkeypatch.setattr(agentmux, "start", never)

    async def wait(m, timeout):
        return {"final": "RESULT: https://github.com/club-org/tail-api/pull/9 | adding Dana Lee", "how": "answered",
                "timed_out": False}
    monkeypatch.setattr(agentmux, "wait", wait)
    finished = []

    async def finish(m, line):
        finished.append((m["name"], line))
    monkeypatch.setattr(agentmux, "finish", finish)

    async def pr_state(ask, branch):
        return {"url": "https://github.com/club-org/tail-api/pull/9", "state": "OPEN"}
    monkeypatch.setattr(devwork, "_pr_state", pr_state)

    async def cleanup(mirror, wt):
        pass
    monkeypatch.setattr(devwork, "_cleanup", cleanup)
    monkeypatch.setattr(agentmux, "capture", lambda name, lines=60: "")
    result = asyncio.run(devwork.run(ASK, run_id="again", mode="pr", session="blatbot-code-931", req_id=931))
    assert result.ok and result.pr_url.endswith("/pull/9") and result.session == "blatbot-code-931"
    assert finished and finished[0][0] == "blatbot-code-931"


def test_finished_sessions_are_kept_a_while_then_removed_and_capped(monkeypatch):
    now = time.time()
    old = _session("blatbot-code-1", state="finished", finished_at=now - agentmux.keep_s() - 10)
    fresh = _session("blatbot-code-2", state="finished", finished_at=now - 60)
    running = _session("blatbot-code-3", state="running", started_at=now - 30)
    live = {m["name"]: m["dir"] for m in (old, fresh, running)}
    monkeypatch.setattr(agentmux, "live_sessions", lambda: dict(live))
    killed = []
    monkeypatch.setattr(agentmux, "kill", lambda name: (killed.append(name), live.pop(name, None)))
    monkeypatch.setattr(agentmux, "_stop_agent", lambda name: None)
    gone = agentmux.sweep(now=now, timeout=2700)
    assert gone == ["blatbot-code-1"] and not agentmux._folder("blatbot-code-1").exists()
    assert agentmux.load("blatbot-code-2") and agentmux.load("blatbot-code-3")["state"] == "running"
    monkeypatch.setenv("GATE_AGENT_TMUX_MAX", "2")
    gone = agentmux.sweep(now=now, timeout=2700)
    assert gone == ["blatbot-code-2"]                                 # the finished one goes, never the running one
    assert killed == ["blatbot-code-1", "blatbot-code-2"]


def test_he_can_ask_in_chat_which_sessions_are_running(monkeypatch):
    for text in ("what sessions are running", "which agent sessions are open?", "tmux ls", "show coding sessions"):
        assert (admincmd.match(text, None) or {}).get("action") == "sessions_show", text
    meta = _session("blatbot-code-931", req_id=931, repo="club-org/tail-api", title="Add Dana Lee to the member list.")
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {meta["name"]: meta["dir"]})
    monkeypatch.setattr(agentmux, "_pane", lambda name: {"dead": "0", "pid": "1"})
    monkeypatch.setattr(agentmux, "_clients", lambda name: 0)
    text = agentmux.list_text()
    assert "#931 club-org/tail-api Add Dana Lee to the member list.: running" in text
    assert "tmux" not in text and "blatbot-code-931" not in text      # never in his chat (2026-12-24)
    assert agentmux.for_requests(max_age=0) == {931: "blatbot-code-931"}


def test_the_proof_folders_parent_is_marked_trusted_and_both_start_questions_are_known(tmp_path, monkeypatch):
    """The miss (2026-12-20): a folder added with --add-dir is asked about at start ("Adding a new directory", "No,
    exit" first); only the question about the starting folder was known, so every coding session was given up on."""
    import json
    import re
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    agentmux.ensure_trusted(tmp_path / "wt" / "r1")
    agentmux.ensure_trusted(tmp_path / "proof" / "r1")
    projects = json.loads((tmp_path / ".claude.json").read_text())["projects"]
    assert projects[str((tmp_path / "wt").resolve())]["hasTrustDialogAccepted"] is True
    assert projects[str((tmp_path / "proof").resolve())]["hasTrustDialogAccepted"] is True
    for screen in ("Trust this folder?\n No, exit\n Yes, I trust this folder",
                   "Adding a new directory:\n /x/proof/r1\n No, exit\n Yes, add it"):
        assert re.search(agentmux.TRUST_QUESTION, screen, re.I)
    assert not re.search(agentmux.TRUST_QUESTION, "bypass permissions on", re.I)
