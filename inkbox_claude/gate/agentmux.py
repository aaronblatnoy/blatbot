"""Coding agents run inside their own tmux session, so the owner can attach to one while it works.

Every Claude Code session the assistant launches to write code (gate/devwork.py: change_code, an
approved start_agent with a repo, and the owner's "dev <repo>: ..." command) is started here, by
code, every time. There is no setting that skips it and no fallback to a hidden run: when tmux is
missing or the session does not come up, the launch fails with that reason.

* The session is the interactive `claude` itself, on tmux's default socket, named
  `<assistant>-<kind>-<key>` (for example blatbot-code-931 for request #931; a second session for
  the same request gets -2). Attach with `tmux attach -t <name>` on the machine it runs on; what
  you see is the live session and you can type into it.
* The task goes in as the session's first prompt (`claude "<prompt>"`). A hook (agenthook.py)
  records each turn's end with its last words and each prompt typed, so the result is read from
  what Claude Code itself reports, not from the screen. The run is done when a turn has ended, no
  newer prompt was typed, nobody is attached, and the words carry the RESULT/FAILED line. A turn
  that ended without that line is never over while the agent still has work of its own running
  (own_work: its background shells, read from the process table first and its screen second).
  Once it has gone quiet for QUIET_S with nothing of its own running, it is told once to finish
  (FINISH_PROMPT, typed and submitted); only a second such quiet end counts as over. Then the agent
  is stopped and the screen is kept. No time limit is added here.
* The same permission mode, settings and hooks apply as before (the user's own Claude Code settings
  on the server), plus a guard hook: in "pr" mode `gh pr merge` is refused, and pushing to the
  default branch, deploying, restarting services and sending through a connection are refused in
  every mode. Typing into an attached session therefore cannot get around the held merge.
* A session lives in its own systemd scope, so a gateway restart does not end it; its folder
  (<devwork>/sessions/<name>) holds meta.json, so a restart finds it again by name and its result
  still comes back (codework.resume).
* Finished sessions stay attachable for GATE_AGENT_TMUX_KEEP_H hours (default 24), then the
  session and its folder are removed. At most GATE_AGENT_TMUX_MAX sessions (default 8) are kept per
  assistant: the oldest finished ones go first, and a launch past the cap with all of them running
  is refused.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

START_TIMEOUT_S = 120.0
QUIET_S = 180.0          # a turn ended without the RESULT/FAILED line and nothing of its own runs: quiet after this long
SETTLE_S = 15.0          # a turn ended with the line: done after this long with nothing new
LIMIT_QUIET_S = 10.0     # a screen that shows the usage limit counts once nothing has moved for this long
_RESULT_RE = re.compile(r"^\s*`*\s*(?:RESULT|FAILED)\s*:", re.I | re.M)
_MARK = "@agentmux_dir"
# Typed into a session whose turn ended quiet without its result line and with nothing of its own running,
# once, before the run is given up on. One line: a newline would submit part of it.
FINISH_PROMPT = ("Finish this change now: build and test it, commit everything, push the branch, open the pull "
                 "request, then print the RESULT line. If it cannot be finished, print the FAILED line with the reason.")
SUBMIT_WAIT_S = 8.0      # how long a typed instruction has to show up as a submitted prompt before Enter is sent again
_SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh"}
# The agent CLI's own status line while background shells it started still run ("3 shells still running").
_SCREEN_WORK_RE = re.compile(r"\b(\d+)\s+(?:background\s+)?(?:shells?|bash(?:\s+shells?)?|tasks?)\s+(?:still\s+)?running\b",
                             re.I)


class AgentMuxError(RuntimeError):
    """A coding agent's tmux session could not be started; the message says why, plainly."""


class UsageLimit(AgentMuxError):
    """The agent CLI answered that the account has hit this model's usage limit (gate/agentmodel.py). `limit`
    is {"model", "reset", "raw"}; nothing ran."""

    def __init__(self, limit: Dict[str, str]):
        self.limit = dict(limit)
        super().__init__(str(limit.get("raw") or "the usage limit was reached"))


# ---------------------------------------------------------------------------
# names, folders, settings
# ---------------------------------------------------------------------------

def prefix() -> str:
    from inkbox_claude.instance import ASSISTANT
    return re.sub(r"[^a-z0-9]+", "-", ASSISTANT.lower()).strip("-") or "agent"


def root() -> Path:
    return Path(os.getenv("GATE_DEV_DIR") or (Path.home() / "devwork")) / "sessions"


def keep_s() -> float:
    try:
        return max(0.0, float(os.getenv("GATE_AGENT_TMUX_KEEP_H") or 24)) * 3600
    except ValueError:
        return 24 * 3600.0


def cap() -> int:
    try:
        return max(1, int(os.getenv("GATE_AGENT_TMUX_MAX") or 8))
    except ValueError:
        return 8


def tmux_bin() -> str:
    for cand in ("/usr/bin/tmux", "/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"):
        if os.access(cand, os.X_OK):
            return cand
    return shutil.which("tmux") or ""


def _tmux_env() -> Dict[str, str]:
    """What a tmux client needs to find the default server and systemd-run the user manager."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(Path.home()),
           "LANG": os.getenv("LANG") or "C.UTF-8"}
    for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "TMUX_TMPDIR", "USER", "LOGNAME"):
        if os.getenv(key):
            env[key] = os.environ[key]
    return env


def _tmux(*args: str, timeout: float = 10.0) -> "subprocess.CompletedProcess[str]":
    binary = tmux_bin()
    if not binary:
        raise AgentMuxError("tmux is not installed on this server")
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=timeout, env=_tmux_env())


def live_sessions() -> Dict[str, str]:
    """Every tmux session on the default server: name -> the agent folder it was marked with ("" when
    it is not one of ours)."""
    try:
        res = _tmux("list-sessions", "-F", "#{session_name}\t#{" + _MARK + "}")
    except (AgentMuxError, OSError, subprocess.SubprocessError):
        return {}
    if res.returncode != 0:
        return {}
    out: Dict[str, str] = {}
    for line in res.stdout.splitlines():
        name, _, mark = line.partition("\t")
        if name:
            out[name] = mark.strip()
    return out


def _clients(name: str) -> int:
    try:
        res = _tmux("list-clients", "-t", f"={name}")
    except (AgentMuxError, OSError, subprocess.SubprocessError):
        return 0
    return len([x for x in res.stdout.splitlines() if x.strip()]) if res.returncode == 0 else 0


def _pane(name: str) -> Dict[str, str]:
    """pane_dead / pane_pid of the session's one pane, or {} when the session is gone."""
    try:
        res = _tmux("display-message", "-p", "-t", f"={name}:", "#{pane_dead}\t#{pane_pid}")
    except (AgentMuxError, OSError, subprocess.SubprocessError):
        return {}
    if res.returncode != 0 or "\t" not in res.stdout:
        return {}
    dead, _, pid = res.stdout.strip().partition("\t")
    return {"dead": dead.strip(), "pid": pid.strip()}


def capture(name: str, lines: int = 60) -> str:
    try:
        res = _tmux("capture-pane", "-p", "-t", f"={name}:", "-S", f"-{int(lines)}")
    except (AgentMuxError, OSError, subprocess.SubprocessError):
        return ""
    return res.stdout if res.returncode == 0 else ""


def _folder(name: str) -> Path:
    return root() / name


def load(name: str) -> Optional[Dict[str, Any]]:
    if not name or "/" in name:
        return None
    try:
        meta = json.loads((_folder(name) / "meta.json").read_text())
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _save(meta: Dict[str, Any]) -> None:
    folder = _folder(meta["name"])
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, indent=1))
    os.replace(tmp, folder / "meta.json")


def reserve(kind: str, key: Any) -> str:
    """A free session name for this launch, claimed by making its folder (so two launches never
    share one). blatbot-code-931, then blatbot-code-931-2, ..."""
    base = f"{prefix()}-{re.sub(r'[^a-z0-9]+', '-', str(kind).lower()).strip('-') or 'agent'}-" \
           f"{re.sub(r'[^A-Za-z0-9]+', '-', str(key)).strip('-') or int(time.time())}"
    root().mkdir(parents=True, exist_ok=True)
    live = live_sessions()
    for n in range(1, 1000):
        name = base if n == 1 else f"{base}-{n}"
        if name in live:
            continue
        try:
            _folder(name).mkdir()
        except FileExistsError:
            continue
        return name
    raise AgentMuxError("no free session name")


def _claude_home() -> Path:
    return Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home())


# What Claude Code asks before it starts in a folder it has not been told to trust: about the folder it starts in (for a
# worktree, about its repository: "Trust this repository?", which nothing here recognised, so no session ever started in
# a repo used for the first time, 2026-12-23), and about each folder added with --add-dir. "No, exit" comes first and the
# yes on the second line.
TRUST_QUESTION = r"\btrust this \w+\?|\btrust this folder|adding a new directory"
ANSWER_AGAIN_S = 3.0        # a question still on the screen this long after its answer is answered again


def ensure_trusted(folder: Path) -> None:
    """Claude Code asks whether to trust a new folder before it starts; the agents' worktrees all
    sit under one parent, which is marked trusted once (Claude Code honours a trusted parent).
    If the mark is ever lost, start() answers the question on the screen instead."""
    trust(Path(folder).resolve().parent)


def trust(folder: Path) -> None:
    """Mark exactly this folder trusted for Claude Code. A worktree is asked about as the repository it belongs to, so
    that repository is marked too (_start_sync)."""
    parent = str(Path(folder).resolve())
    path = _claude_home() / ".claude.json"
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        return
    projects = data.setdefault("projects", {})
    if (projects.get(parent) or {}).get("hasTrustDialogAccepted"):
        return
    projects.setdefault(parent, {})["hasTrustDialogAccepted"] = True
    tmp = path.with_name(path.name + ".agentmux")
    try:
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("[agentmux] could not mark %s trusted (%s)", parent, type(exc).__name__)


def _settings(folder: Path, mode: str, default: str) -> Dict[str, Any]:
    hook = Path(__file__).with_name("agenthook.py")
    base = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(hook))} {shlex.quote(str(folder))}"
    tail = f"{shlex.quote(mode)} {shlex.quote(default or 'main')}"

    def cmd(event: str) -> List[Dict[str, Any]]:
        return [{"hooks": [{"type": "command", "command": f"{base} {event} {tail}"}]}]

    return {"hooks": {
        "Stop": cmd("stop"),
        "UserPromptSubmit": cmd("prompt"),
        "PreToolUse": [{"matcher": "Bash|mcp__.*", "hooks": cmd("guard")[0]["hooks"]}],
    }}


_PASS_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "SSH_AUTH_SOCK")


def _script(meta: Dict[str, Any], env: Dict[str, str], model: str) -> str:
    """run.sh: the session's one command. The environment is set here from scratch (no variable of
    the gateway reaches the agent); a credential the agent needs comes in through the session's
    tmux environment, never written into this file."""
    folder = Path(meta["dir"])
    keep = {k: v for k, v in env.items() if k not in _PASS_ENV}
    keep.update({"TERM": "xterm-256color", "COLORTERM": "truecolor"})
    assigns = " ".join(f"{k}={shlex.quote(v)}" for k, v in sorted(keep.items()))
    passed = " ".join(f'{k}="${k}"' for k in _PASS_ENV if env.get(k))
    from . import devwork
    argv = [devwork._bin("claude"), "--session-id", meta["session_id"]]
    if meta.get("proof_dir"):
        # The one folder outside its worktree the session writes to: its proof (devwork.proof_dir). --add-dir takes
        # several values, so it is never the last option: put last, it took the prompt for one more folder and the
        # session started with nothing to do (2026-12-19: no coding session started). An option always follows it.
        argv += ["--add-dir", str(meta["proof_dir"])]
    argv += ["--settings", str(folder / "settings.json"),
             # Only the connections this task needs (profilehold.connections_for); none of the others load.
             # --mcp-config takes several values: the flag after it ends the list, so the prompt stays a prompt.
             "--mcp-config", str(folder / "mcp.json"), "--strict-mcp-config"]
    if model:
        argv += ["--model", model]
    if meta.get("effort"):
        argv += ["--effort", str(meta["effort"])]
    return ("#!/bin/sh\n"
            f"# {meta['name']}: {meta.get('title', '')[:120]!r}\n"
            f"cd {shlex.quote(meta['cwd'])} || exit 1\n"
            f"exec env -i {assigns} {passed} {' '.join(shlex.quote(a) for a in argv)} "
            f"\"$(cat {shlex.quote(str(folder / 'prompt.txt'))})\"\n")


# ---------------------------------------------------------------------------
# events and read-back
# ---------------------------------------------------------------------------

def events(name: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        with open(_folder(name) / "events.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    out.append(entry)
    except OSError:
        pass
    return out


def _transcript_last(path: str) -> str:
    """The last assistant words in a Claude Code transcript (when the hook's own copy is missing)."""
    last = ""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") != "assistant":
                    continue
                content = (row.get("message") or {}).get("content")
                texts = [b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"] \
                    if isinstance(content, list) else [str(content or "")]
                text = "\n".join(t for t in texts if t.strip())
                if text.strip():
                    last = text
    except OSError:
        pass
    return last


def transcript_path(meta: Dict[str, Any]) -> str:
    for entry in reversed(events(meta["name"])):
        if entry.get("transcript"):
            return str(entry["transcript"])
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path(meta["cwd"]).resolve()))
    config = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.getenv("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"
    return str(config / "projects" / slug / f"{meta['session_id']}.jsonl")


def final_words(meta: Dict[str, Any]) -> str:
    stops = [e for e in events(meta["name"]) if e.get("event") == "stop"]
    if stops and str(stops[-1].get("last") or "").strip():
        return str(stops[-1]["last"])
    return _transcript_last(transcript_path(meta))


def process_table() -> Optional[List[Dict[str, Any]]]:
    """Every process on the machine as {"pid", "ppid", "args"}; None when it cannot be read."""
    try:
        res = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True, text=True, timeout=10,
                             env={"PATH": "/usr/bin:/bin:/usr/local/bin", "LANG": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    rows: List[Dict[str, Any]] = []
    for line in res.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            rows.append({"pid": int(parts[0]), "ppid": int(parts[1]), "args": parts[2] if len(parts) > 2 else ""})
    return rows


def _helpers(meta: Dict[str, Any]) -> List[List[str]]:
    """The command lines of the agent CLI's own helpers in this session: its connection servers (mcp.json)."""
    try:
        servers = json.loads((Path(meta["dir"]) / "mcp.json").read_text()).get("mcpServers") or {}
    except (OSError, ValueError, KeyError, AttributeError):
        servers = {}
    out = []
    for spec in servers.values() if isinstance(servers, dict) else []:
        if isinstance(spec, dict) and spec.get("command"):
            out.append([str(spec["command"]), *[str(a) for a in spec.get("args") or []]])
    return out


def _is_helper(args: str, helpers: List[List[str]]) -> bool:
    words = args.split()
    if not words:
        return True
    if "agenthook.py" in args:          # this module's own hook, run by the CLI at a turn's end or a prompt
        return True
    for cmd in helpers:
        if os.path.basename(words[0]) == os.path.basename(cmd[0]) and all(a in args for a in cmd[1:]):
            return True
    return False


def processes_of_work(table: List[Dict[str, Any]], pane_pid: int, session_id: str,
                      helpers: List[List[str]]) -> List[Dict[str, Any]]:
    """The processes the agent started for its own work: the live children of the agent CLI (the process under
    the pane whose command line carries this session's --session-id, else the pane's own process) that are not
    its own helpers (its connection servers, the hook). A background shell it started is one of these."""
    children: Dict[int, List[Dict[str, Any]]] = {}
    for row in table:
        children.setdefault(int(row["ppid"]), []).append(row)
    agent, todo, seen = pane_pid, [pane_pid], set()
    while todo:
        pid = todo.pop()
        if pid in seen:
            continue
        seen.add(pid)
        for row in children.get(pid, []):
            if session_id and f"--session-id {session_id}" in row["args"]:
                agent = int(row["pid"])
            todo.append(int(row["pid"]))
    return [row for row in children.get(agent, []) if not _is_helper(row["args"], helpers)]


def screen_shows_work(screen: str) -> bool:
    """The CLI's live status line (the last lines of the visible screen) says shells it started still run."""
    tail = "\n".join([line for line in (screen or "").splitlines() if line.strip()][-6:])
    return any(int(m.group(1)) > 0 for m in _SCREEN_WORK_RE.finditer(tail))


def own_work(meta: Dict[str, Any]) -> List[str]:
    """What the session's agent still has running of its own, in plain words; [] when nothing.
    First the process table: the agent CLI's live child processes other than its own helpers (processes_of_work).
    Then the screen: its status line saying shells are still running (the visible screen only, no scrollback)."""
    pane = _pane(meta["name"])
    found: List[str] = []
    table = process_table() if pane.get("pid", "").isdigit() else None
    if table is not None:
        for row in processes_of_work(table, int(pane["pid"]), str(meta.get("session_id") or ""), _helpers(meta)):
            found.append(f"process {row['pid']}: {' '.join(str(row['args']).split())[:120]}")
    if not found and pane and screen_shows_work(capture_visible(meta["name"])):
        found.append("its screen says shells it started are still running")
    return found


def capture_visible(name: str) -> str:
    """The visible screen only (no scrollback), where the CLI's live status line is."""
    try:
        res = _tmux("capture-pane", "-p", "-t", f"={name}:")
    except (AgentMuxError, OSError, subprocess.SubprocessError):
        return ""
    return res.stdout if res.returncode == 0 else ""


def state_of(meta: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """Where the session is, from its hook events, its pane and its transcript (pure reads)."""
    now = time.time() if now is None else now
    evs = events(meta["name"])
    stops = [e for e in evs if e.get("event") == "stop"]
    prompts = [e for e in evs if e.get("event") == "prompt"]
    pane = _pane(meta["name"])
    last_stop = float(stops[-1].get("at") or 0) if stops else 0.0
    last_prompt = float(prompts[-1].get("at") or 0) if prompts else 0.0
    try:
        touched = os.path.getmtime(transcript_path(meta))
    except OSError:
        touched = 0.0
    # The finish instruction, once typed, starts the quiet clock again even if its prompt never registered.
    quiet_since = max(last_stop, touched, float(meta.get("nudged_at") or 0))
    return {"alive": bool(pane) and pane.get("dead") != "1", "exists": bool(pane), "started": bool(prompts),
            "stopped": bool(stops) and last_stop >= last_prompt, "quiet": now - quiet_since if quiet_since else 0.0,
            "has_result": bool(stops) and bool(_RESULT_RE.search(str(stops[-1].get("last") or ""))),
            "clients": _clients(meta["name"]) if pane else 0, "pid": pane.get("pid", "")}


def done(meta: Dict[str, Any], now: Optional[float] = None) -> Optional[str]:
    """Why the run is over ("exited", "answered", "quiet"), or None while it goes on. "quiet" means its turn
    ended without the result line, nothing of its own is running (own_work) and it has been quiet QUIET_S;
    wait() tells such a session once to finish before it takes "quiet" as the end."""
    s = state_of(meta, now)
    if not s["exists"] or not s["alive"]:
        return "exited"
    if not s["stopped"] or s["clients"]:
        return None      # still working, or someone is attached and may type more
    if s["has_result"] and s["quiet"] >= SETTLE_S:
        return "answered"
    if s["quiet"] >= QUIET_S:
        work = own_work(meta)
        if work:
            # Waiting on its own background work is not finished (2026-12: a turn ended "Waiting for the build
            # to finish." with three shells of its own running, and the run was taken as over).
            if meta.get("_work_seen") != work:
                meta["_work_seen"] = work
                logger.info("[agentmux] %s is quiet but still has work of its own running: %s", meta["name"],
                            "; ".join(work)[:300])
            return None
        return "quiet"
    return None


def _prompt_since(name: str, at: float) -> bool:
    return any(e.get("event") == "prompt" and float(e.get("at") or 0) >= at for e in events(name))


def nudge(meta: Dict[str, Any], *, sleep: Any = None) -> bool:
    """Type FINISH_PROMPT into the session and submit it, once per session (meta["nudged_at"] is saved before
    anything is typed, so a restart never types it twice). Submitted means the hook recorded a new prompt;
    Enter is sent again (up to three times) while it has not. True when the submission was seen."""
    if meta.get("nudged_at"):
        return False
    sleep = sleep or time.sleep
    at = time.time()
    meta["nudged_at"] = at
    _save({k: v for k, v in meta.items() if not k.startswith("_")})
    target = f"={meta['name']}:"
    _tmux("send-keys", "-t", target, "-l", FINISH_PROMPT)
    for _ in range(3):
        sleep(0.5)
        _tmux("send-keys", "-t", target, "Enter")
        end = time.time() + SUBMIT_WAIT_S
        while time.time() < end:
            if _prompt_since(meta["name"], at):
                logger.info("[agentmux] %s was told to finish (its turn ended without the result line)", meta["name"])
                return True
            sleep(0.5)
    logger.warning("[agentmux] %s: the finish instruction was typed but no submitted prompt was seen", meta["name"])
    return False


# ---------------------------------------------------------------------------
# start, wait, finish
# ---------------------------------------------------------------------------

def _start_sync(meta: Dict[str, Any], prompt: str, env: Dict[str, str], model: str) -> None:
    folder = Path(meta["dir"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "prompt.txt").write_text(prompt)
    (folder / "settings.json").write_text(json.dumps(_settings(folder, meta["mode"], meta.get("default") or "main")))
    # The connection definitions carry their keys: readable by this user only.
    fd = os.open(folder / "mcp.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"mcpServers": meta.pop("_connections", {})}, fh)
    (folder / "run.sh").write_text(_script(meta, env, model))
    ensure_trusted(Path(meta["cwd"]))
    if meta.get("mirror"):
        trust(Path(str(meta["mirror"])))
    if meta.get("proof_dir"):
        # A folder given with --add-dir is asked about as well ("Adding a new directory"), with "No, exit" first.
        ensure_trusted(Path(str(meta["proof_dir"])))
    _save(meta)
    binary = tmux_bin()
    if not binary:
        raise AgentMuxError("tmux is not installed on this server")
    cmd = [binary, "new-session", "-d", "-s", meta["name"], "-x", "200", "-y", "50", "-c", meta["cwd"]]
    for key in _PASS_ENV:
        if env.get(key):
            cmd += ["-e", f"{key}={env[key]}"]
    cmd += ["sh", str(folder / "run.sh")]
    tenv = _tmux_env()
    if shutil.which("systemd-run") and tenv.get("XDG_RUNTIME_DIR"):
        # Its own scope: a gateway restart (systemd stops the unit's whole cgroup) leaves it running.
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
               f"--unit={meta['name']}-{int(time.time())}"] + cmd
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=tenv, cwd=meta["cwd"])
    if res.returncode != 0 or not _pane(meta["name"]):
        raise AgentMuxError(f"tmux could not start the session: {' '.join((res.stderr or '').split())[:200] or 'no reason given'}")
    # set-option takes the plain name (tmux 3.7 refuses "=name" here; the exact name wins anyway).
    mark = _tmux("set-option", "-t", meta["name"], _MARK, meta["dir"])
    if mark.returncode != 0:
        _tmux("kill-session", "-t", f"={meta['name']}")
        raise AgentMuxError(f"tmux could not mark the session: {' '.join((mark.stderr or '').split())[:160]}")
    _tmux("set-option", "-w", "-t", f"={meta['name']}:", "remain-on-exit", "on")


async def start(*, name: str, cwd: str, prompt: str, env: Dict[str, str], model: str = "", effort: str = "", mode: str = "pr",
                default: str = "main", info: Optional[Dict[str, Any]] = None,
                connections: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Start the agent in tmux session `name` (from reserve()) and return once its first prompt is
    in. Raises AgentMuxError with a plain reason otherwise; nothing runs without its session."""
    if not tmux_bin():
        raise AgentMuxError("tmux is not installed on this server")
    await asyncio.to_thread(sweep)
    ours = [n for n, mark in live_sessions().items() if mark]
    if len(ours) >= cap():
        raise AgentMuxError(f"{len(ours)} agent sessions are already running (the cap is {cap()})")
    meta = {**(info or {}), "name": name, "dir": str(_folder(name)), "cwd": str(cwd), "mode": mode, "default": default,
            "session_id": str(uuid.uuid4()), "started_at": time.time(), "state": "starting", "kind": "code"}
    if model:
        meta["model"] = model
    if effort:
        meta["effort"] = effort
    from . import profilehold
    if connections is None:
        connections = profilehold.connections_for(" ".join([str((info or {}).get("title") or ""),
                                                            str((info or {}).get("repo") or "")]))
    meta["connections"] = sorted(connections)
    meta["_connections"] = dict(connections)
    lent = [n for n, spec in connections.items() if profilehold.shareable(n, spec, connections)]
    if lent:
        # The session opens this browser profile itself: the gateway closes its own copy first and
        # its feed reads and runs wait for the session (gate/profilehold.py).
        from .jevagent import pool
        for server in lent:
            profilehold.lend(server, name)
            await pool().drop(server)
        logger.info("[agentmux] %s gets the %s profile; the gateway's copy is closed", name, ", ".join(lent))
    try:
        await asyncio.to_thread(_start_sync, meta, prompt, env, model)
    except AgentMuxError:
        _mark(meta, "failed")
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        _mark(meta, "failed")
        raise AgentMuxError(f"tmux could not start the session ({type(exc).__name__})") from exc
    deadline = time.time() + START_TIMEOUT_S
    answered = 0.0
    screen = ""
    while time.time() < deadline:
        if any(e.get("event") == "prompt" for e in events(name)):
            meta["state"] = "running"
            _save(meta)
            logger.info("[agentmux] %s started in %s", name, cwd)
            return meta
        pane = await asyncio.to_thread(_pane, name)
        if not pane or pane.get("dead") == "1":
            tail = " ".join(capture(name, 20).split())[-200:]
            await asyncio.to_thread(kill, name)
            _mark(meta, "failed")
            raise AgentMuxError(f"the agent exited before it started{': ' + tail if tail else ''}")
        screen = await asyncio.to_thread(capture, name, 40)
        from . import agentmodel
        limit = agentmodel.limit_in(screen, str(meta.get("model") or ""), screen=True)
        if limit:
            await asyncio.to_thread(kill, name)
            _mark(meta, "failed")
            raise UsageLimit(limit)
        if re.search(TRUST_QUESTION, screen, re.I) and time.time() - answered > ANSWER_AGAIN_S:
            # A folder's trust mark is missing: the same answer a person would give, to each question asked, and again
            # when a key was lost.
            if not re.search(r"❯\s*Yes", screen):
                await asyncio.to_thread(_tmux, "send-keys", "-t", f"={name}:", "Down")
                await asyncio.sleep(0.4)
            await asyncio.to_thread(_tmux, "send-keys", "-t", f"={name}:", "Enter")
            answered = time.time()
        await asyncio.sleep(1.0)
    # What it was showing, kept: without it nobody could tell why it never started.
    logger.warning("[agentmux] %s never took its prompt; its screen: %s", name, " / ".join(
        line.strip() for line in screen.splitlines() if line.strip())[-600:])
    await asyncio.to_thread(kill, name)
    _mark(meta, "failed")
    raise AgentMuxError(f"the agent did not start inside its tmux session within {int(START_TIMEOUT_S)} seconds")


def _mark(meta: Dict[str, Any], state: str, **extra: Any) -> None:
    meta.update(state=state, **extra)
    if state in ("finished", "failed"):
        meta.setdefault("finished_at", time.time())
    try:
        _save(meta)
    except OSError:
        pass


def resumable(meta: Optional[Dict[str, Any]]) -> bool:
    """A session a restart can pick up again: it started, and is still there or left its words."""
    if not meta or meta.get("state") not in ("running", "starting"):
        return False
    if not Path(str(meta.get("cwd") or "/nonexistent")).is_dir():
        return False
    return bool(_pane(meta["name"])) or any(e.get("event") == "stop" for e in events(meta["name"]))


def running_for(req_id: Any) -> str:
    """The newest session of this request that a restart can pick up again (resumable), by name, or ""."""
    found = []
    for path in root().iterdir() if root().is_dir() else []:
        meta = load(path.name) if path.is_dir() else None
        if meta and str(meta.get("req_id") or "") == str(req_id) and resumable(meta):
            found.append((float(meta.get("started_at") or 0), str(meta["name"])))
    return max(found)[1] if found else ""


def _limit_stop(meta: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The usage limit the session's own screen shows, only once it has gone quiet: the CLI answers with the
    limit and waits, while anything an agent prints along its work keeps the transcript moving."""
    from . import agentmodel
    if state_of(meta)["quiet"] < LIMIT_QUIET_S:
        return None
    return agentmodel.limit_in(capture(meta["name"], 14), str(meta.get("model") or ""), screen=True)


async def wait(meta: Dict[str, Any], *, timeout: float, poll: float = 3.0) -> Dict[str, Any]:
    """Until the run is over or past its limit (counted from the session's start, so a restart does
    not extend it; no limit unless the caller gives one). Returns {"final": its last words, "how": ..., "timed_out": bool, "limit": the usage
    limit it stopped on, when it did}."""
    from . import agentmodel
    deadline = float(meta.get("started_at") or time.time()) + timeout
    limit: Optional[Dict[str, str]] = None
    while True:
        how = await asyncio.to_thread(done, meta)
        if how == "quiet" and not meta.get("nudged_at"):
            # Its turn ended without the result line and nothing of its own runs: told once to finish, then the
            # same rules again. Only a second quiet end like this is the end.
            await asyncio.to_thread(nudge, meta)
            await asyncio.sleep(poll)
            continue
        if how:
            break
        limit = await asyncio.to_thread(_limit_stop, meta)
        if limit:
            how = "limit"
            break
        if time.time() >= deadline:
            how = "timeout"
            break
        await asyncio.sleep(poll)
    final = await asyncio.to_thread(final_words, meta)
    if (not limit and len(final.strip()) <= 400 and how != "timeout" and not _RESULT_RE.search(final)
            and agentmodel.limit_in(final, screen=True) and final.strip().lower().startswith(("you've hit", "you\u2019ve hit"))):
        # The CLI's own answer is the whole of what it said (a report that finished with a RESULT line, or
        # that quotes the words, is not one).
        limit = agentmodel.limit_in(final, str(meta.get("model") or ""), screen=True)
    if not limit and how == "exited":
        limit = agentmodel.limit_in(await asyncio.to_thread(capture, meta["name"], 14), str(meta.get("model") or ""), screen=True)
    return {"final": final, "how": how, "timed_out": how == "timeout", "limit": limit}


def _stop_agent(name: str) -> None:
    pane = _pane(name)
    if not pane or pane.get("dead") == "1" or not pane.get("pid", "").isdigit():
        return
    pid = int(pane["pid"])
    for sig, pause in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            try:
                os.kill(pid, sig)
            except OSError:
                return
        end = time.time() + pause
        while time.time() < end:
            if (_pane(name) or {}).get("dead", "1") == "1":
                return
            time.sleep(0.2)


async def finish(meta: Dict[str, Any], result: str) -> None:
    """The run is over: the agent stops, its screen stays attachable for keep_s(), the result is
    noted on the session."""
    await asyncio.to_thread(_stop_agent, meta["name"])
    _mark(meta, "finished", result=" ".join(str(result or "").split())[:300], finished_at=time.time())
    logger.info("[agentmux] %s finished: %s", meta["name"], meta.get("result", ""))


def note_result(name: str, result: str) -> bool:
    """What became of a finished session's work since it ended (its pull request merged after his yes): the record
    line says what is true now. False when there is no such session."""
    meta = load(name) if name else None
    if not meta:
        return False
    meta["result"] = " ".join(str(result or "").split())[:300]
    _save(meta)
    logger.info("[agentmux] %s now: %s", name, meta["result"])
    return True


def kill(name: str) -> None:
    """Remove one of our sessions (only one marked as ours)."""
    mark = live_sessions().get(name)
    if mark:
        try:
            _tmux("kill-session", "-t", f"={name}")
        except (AgentMuxError, OSError, subprocess.SubprocessError):
            pass


def _forget_folder(meta: Dict[str, Any]) -> None:
    wt, mirror = str(meta.get("wt") or ""), str(meta.get("mirror") or "")
    if meta.get("kept_path"):
        wt = ""          # unfinished work that could not be pushed stays where it is (devwork.keep_work)
    if wt and mirror and Path(wt).is_dir() and Path(mirror).is_dir():
        try:
            subprocess.run(["git", "worktree", "remove", "--force", wt], cwd=mirror, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    shutil.rmtree(_folder(meta["name"]), ignore_errors=True)
    if meta.get("proof_dir"):
        shutil.rmtree(str(meta["proof_dir"]), ignore_errors=True)    # its proof goes with it (devwork.proof_dir)


def sweep(now: Optional[float] = None, timeout: Optional[float] = None) -> List[str]:
    """Clean-up, run before every launch and by the gateway's timer: finished sessions older than
    keep_s() go; a session nobody is waiting on is stopped at its limit; past the cap the oldest
    finished ones go first. Returns the names removed."""
    now = time.time() if now is None else now
    if timeout is None:
        from . import devwork
        timeout = devwork._timeout()
    gone: List[str] = []
    if not root().is_dir():
        return gone
    metas = []
    for path in root().iterdir():
        meta = load(path.name) if path.is_dir() else None
        if meta:
            metas.append(meta)
        elif path.is_dir() and now - path.stat().st_mtime > keep_s() + 3600:
            shutil.rmtree(path, ignore_errors=True)     # a name reserved for a launch that never started
    live = live_sessions()
    for meta in metas:
        name = meta["name"]
        if meta.get("state") in ("running", "starting") and now > float(meta.get("started_at") or now) + timeout + 600:
            _stop_agent(name)
            _mark(meta, "finished", result="stopped at its time limit (nobody was waiting on it)")
        finished = float(meta.get("finished_at") or 0)
        if meta.get("state") in ("finished", "failed") and finished and now - finished > keep_s():
            kill(name)
            _forget_folder(meta)
            gone.append(name)
    kept = sorted((m for m in metas if m["name"] not in gone and m.get("state") in ("finished", "failed")
                   and m["name"] in live), key=lambda m: float(m.get("finished_at") or 0))
    ours = [n for n, mark in live.items() if mark and n not in gone]
    while len(ours) >= cap() and kept:
        meta = kept.pop(0)
        kill(meta["name"])
        _forget_folder(meta)
        if meta["name"] in ours:
            ours.remove(meta["name"])
        gone.append(meta["name"])
    if gone:
        logger.info("[agentmux] removed %s", ", ".join(gone))
    return gone


async def sweeper(interval: float = 600.0) -> None:
    """The gateway's clean-up timer."""
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(sweep)
        except Exception:  # noqa: BLE001
            logger.exception("[agentmux] sweep failed")


# ---------------------------------------------------------------------------
# what is open, for chat and the console
# ---------------------------------------------------------------------------

def sessions() -> List[Dict[str, Any]]:
    """Every session still attachable, newest first: name, state, request, repo, title, times."""
    if not root().is_dir():
        return []
    live = live_sessions()
    rows = []
    for path in root().iterdir():
        meta = load(path.name) if path.is_dir() else None
        if not meta or meta["name"] not in live:
            continue
        pane = _pane(meta["name"])
        running = meta.get("state") in ("running", "starting") and pane.get("dead") != "1"
        rows.append({"name": meta["name"], "state": "running" if running else "finished",
                     "req_id": meta.get("req_id"), "repo": meta.get("repo", ""), "title": meta.get("title", ""),
                     "started_at": meta.get("started_at"), "finished_at": meta.get("finished_at"),
                     "result": meta.get("result", ""), "attached": _clients(meta["name"])})
    return sorted(rows, key=lambda r: -float(r.get("started_at") or 0))


_FOR_REQUESTS: Dict[str, Any] = {"at": 0.0, "map": {}}


def for_requests(max_age: float = 5.0) -> Dict[int, str]:
    """request id -> its newest session's name, for the Runs page (read at most every few seconds)."""
    if time.time() - _FOR_REQUESTS["at"] < max_age:
        return dict(_FOR_REQUESTS["map"])
    out: Dict[int, str] = {}
    for row in reversed(sessions()):
        if row.get("req_id") is not None:
            try:
                out[int(row["req_id"])] = row["name"]
            except (TypeError, ValueError):
                continue
    _FOR_REQUESTS.update(at=time.time(), map=dict(out))
    return out


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d"


def attach_line(name: str) -> str:
    from inkbox_claude.instance import SERVER_NAME
    return f"tmux attach -t {name} (on {SERVER_NAME})"


def list_text(now: Optional[float] = None) -> str:
    """The chat answer to "what sessions are running": one line per session."""
    now = time.time() if now is None else now
    rows = sessions()
    if not rows:
        return "No agent sessions are open."
    from inkbox_claude.instance import SERVER_NAME
    lines = []
    for r in rows:
        what = " ".join(str(r.get("title") or "").split())
        what = (what[:70] + "...") if len(what) > 70 else what
        where = f"#{r['req_id']} " if r.get("req_id") else ""
        if r["state"] == "running":
            when = f"running {_age(now - float(r.get('started_at') or now))}"
        else:
            when = f"finished {_age(now - float(r.get('finished_at') or now))} ago"
        seen = ", attached" if r.get("attached") else ""
        lines.append(f"{r['name']}: {when}{seen}, {where}{r.get('repo') or ''} {what}".rstrip())
    lines.append(f"Attach on {SERVER_NAME}: tmux attach -t <name>")
    return "\n".join(lines)
