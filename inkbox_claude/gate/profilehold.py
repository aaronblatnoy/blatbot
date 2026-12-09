"""Connections that drive a browser with one profile, and who is holding that profile.

A server like the LMS one keeps a single browser profile and locks it while it runs. A Claude
Code session that loads it holds the profile for its whole life, so the assistant's own reads
of the same server fail with profile_in_use while that session runs. Two things follow:

- coding sessions start with only the connections their task needs (connections_for), never a
  browser-profile connection unless the task names it;
- when the assistant's own read meets a held profile it waits a while for it (wait_free), and
  if it gives up it names the session that holds it (holder_text).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Connections that drive a browser profile. More can be named in GATE_PROFILE_SERVERS
# (comma separated); a server whose environment names a profile directory counts too.
PROFILE_SERVERS = frozenset({"brightspace", "quickbooks", "playwright", "browser-use"})
# Source control: a coding session always gets these.
SOURCE_CONTROL = re.compile(r"^(github|gitlab|bitbucket)([-_].*)?$", re.I)
# Words too common in a task to count as naming a connection.
_GENERIC = {"mcp", "admin", "google", "drive", "mail", "server", "app", "api", "data", "code", "read", "write"}
# Never loaded into a coding session, whatever the task says.
_NEVER = re.compile(r"advancedmd|availity|google-workspace|patient|\bphi\b", re.I)

PROFILE_IN_USE = "profile_in_use"


def profile_servers(defs: Optional[Dict[str, Any]] = None) -> set:
    names = set(PROFILE_SERVERS)
    names |= {n.strip() for n in (os.getenv("GATE_PROFILE_SERVERS") or "").split(",") if n.strip()}
    for name, spec in (defs or {}).items():
        env = (spec or {}).get("env") or {}
        if any(re.search(r"PROFILE_DIR|USER_DATA_DIR", str(k)) for k in env):
            names.add(name)
    return names


def user_servers() -> Dict[str, Any]:
    """The connection definitions an interactive Claude Code session on this box would load."""
    home = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home())
    try:
        return dict(json.loads((home / ".claude.json").read_text()).get("mcpServers") or {})
    except (OSError, ValueError):
        return {}


def _named(name: str, text: str) -> bool:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    flat = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
    full = " ".join(re.findall(r"[a-z0-9]+", name.lower()))
    if full and re.search(r"\b" + re.escape(full) + r"\b", flat):
        return True
    first = re.findall(r"[a-z0-9]+", name.lower())[:1]
    return bool(first) and len(first[0]) >= 4 and first[0] not in _GENERIC and first[0] in words


def connections_for(task: str, defs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The connections a coding session starts with: source control, plus any connection the task
    names. A browser-profile connection only when the task names it; patient-data ones never."""
    defs = user_servers() if defs is None else defs
    out: Dict[str, Any] = {}
    for name, spec in sorted(defs.items()):
        if _NEVER.search(name):
            continue
        if SOURCE_CONTROL.match(name) or _named(name, task or ""):
            out[name] = spec
    return out


# ---------------------------------------------------------------------------------------------
# who holds a profile
# ---------------------------------------------------------------------------------------------

def _signature(spec: Dict[str, Any]) -> str:
    """The part of a server's command line that identifies its process."""
    args = [str(a) for a in (spec or {}).get("args") or []]
    for a in reversed(args):
        if a and not a.startswith("-"):
            return a
    return str((spec or {}).get("command") or "")


def _procs() -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    for d in Path("/proc").iterdir() if Path("/proc").exists() else []:
        if not d.name.isdigit():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
            stat = (d / "stat").read_text()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        out[int(d.name)] = {"cmd": cmd, "ppid": ppid}
    return out


def _pane_sessions() -> Dict[int, str]:
    from . import agentmux
    binary = agentmux.tmux_bin()
    if not binary:
        return {}
    try:
        res = subprocess.run([binary, "list-panes", "-a", "-F", "#{session_name} #{pane_pid}"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    out: Dict[int, str] = {}
    for line in (res.stdout or "").splitlines():
        parts = line.rsplit(" ", 1)
        if len(parts) == 2 and parts[1].isdigit():
            out[int(parts[1])] = parts[0]
    return out


def holders(server: str, spec: Optional[Dict[str, Any]] = None, *, procs: Optional[Dict[int, Dict[str, Any]]] = None,
            panes: Optional[Dict[int, str]] = None) -> List[str]:
    """The tmux sessions running a process of this server (each holds its profile while it lives)."""
    spec = spec if spec is not None else user_servers().get(server) or {}
    sig = _signature(spec)
    if not sig:
        return []
    procs = _procs() if procs is None else procs
    panes = _pane_sessions() if panes is None else panes
    found: List[str] = []
    for pid, p in procs.items():
        if sig not in p["cmd"]:
            continue
        cur, seen = pid, 0
        while cur and cur in procs and seen < 64:
            if cur in panes:
                if panes[cur] not in found:
                    found.append(panes[cur])
                break
            cur, seen = procs[cur]["ppid"], seen + 1
    return found


def held_by(servers: Iterable[str], defs: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    defs = user_servers() if defs is None else defs
    wanted = [s for s in servers if s in profile_servers(defs)]
    if not wanted:
        return {}
    procs, panes = _procs(), _pane_sessions()
    out = {}
    for s in wanted:
        h = holders(s, defs.get(s) or {}, procs=procs, panes=panes)
        if h:
            out[s] = h
    return out


async def wait_free(servers: Iterable[str], *, timeout: Optional[float] = None, every: float = 5.0,
                    defs: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    """Wait (GATE_PROFILE_WAIT_S, default 60 s) while a session holds one of these profiles.
    Returns what is still held when it gives up ({} when free)."""
    servers = list(servers)
    if timeout is None:
        try:
            timeout = float(os.getenv("GATE_PROFILE_WAIT_S") or 60)
        except ValueError:
            timeout = 60.0
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        held = await asyncio.to_thread(held_by, servers, defs)
        if not held or time.monotonic() >= deadline:
            return held
        logger.info("[profile] waiting for %s", "; ".join(f"{s} held by {', '.join(h)}" for s, h in held.items()))
        await asyncio.sleep(every)


def holder_text(held: Dict[str, List[str]]) -> str:
    return "; ".join(f"the {s} browser profile is held by tmux session {', '.join(h)}" for s, h in held.items())
