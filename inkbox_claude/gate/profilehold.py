"""Connections that drive a browser with one profile, and who is holding that profile.

A server like the LMS one keeps a single browser profile and locks it while it runs. A Claude
Code session that loads it holds the profile for its whole life, so the assistant's own reads
of the same server fail with profile_in_use while that session runs. Two things follow:

- coding sessions start with only the connections their task needs (connections_for), never a
  browser-profile connection unless the task names it;
- when the assistant's own read meets a held profile it waits a while for it (wait_free), and
  if it gives up it names the session that holds it (holder_text).

Inside the gateway there is one copy of each such server: the warm-pool worker the feed reads
through (jevagent.pool). A chat run does not start its own copy, which could never open the profile
the feed's copy holds; it gets an in-process server (shared_server) whose every call goes through
that same worker (shared_call), one call at a time. A coding session in tmux that needs the
profile is lent it: the gateway closes its own copy first (lend) and everyone else waits for the
session. When a live read still fails or is too slow, the run is handed what the feed itself last
read from that connection (feeds.snapshot_text), with its age, so it can answer now.
"""

from __future__ import annotations

import asyncio
import contextlib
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


# ---------------------------------------------------------------------------------------------
# one shared copy per profile server
# ---------------------------------------------------------------------------------------------

# server -> (until, holder): the gateway closed its own copy so a coding session can open the
# profile; until the session's own process shows up (held_by sees it), callers wait as if held.
_LENT: Dict[str, tuple] = {}
LEND_GRACE_S = 120.0
# request id -> when: runs that were handed the feed's stored read in place of a live one.
SERVED_FROM_STORE: Dict[int, float] = {}
# request id -> the shared-connection calls a run made (tool, seconds, what came back), newest runs only.
CALLS: Dict[int, List[Dict[str, Any]]] = {}
CALLS_KEEP = 50


def shareable(name: str, spec: Optional[Dict[str, Any]], defs: Optional[Dict[str, Any]] = None) -> bool:
    """A browser-profile server whose one profile every caller must share: one the gateway starts
    itself (a local command; a remote URL server is already one process for everyone) and that keeps
    a real profile on disk (a browser server started with --isolated gives each copy its own
    throw-away profile, so separate copies never lock each other out and need no sharing)."""
    spec = spec or {}
    if not spec.get("command") or name not in profile_servers(defs or {name: spec}):
        return False
    return "--isolated" not in [str(a) for a in spec.get("args") or []]


def lend(server: str, to: str, seconds: float = LEND_GRACE_S) -> None:
    _LENT[server] = (time.monotonic() + seconds, to)


@contextlib.asynccontextmanager
async def borrowed(server: str, spec: Dict[str, Any], to: str, *, wait: Optional[float] = None):
    """The gateway's own code (the school routine's quiz pages) drives the profile itself for a
    moment: wait out any session holding it, close the gateway's own copy, and make every other
    caller wait as if a session held it, until the block ends."""
    wait = _setting_s("GATE_PROFILE_WAIT_S", 60.0) if wait is None else wait
    held = await wait_free([server], timeout=wait, defs={server: spec})
    if held:
        raise RuntimeError(f"{PROFILE_IN_USE}: " + holder_text(held))
    from .jevagent import pool
    lend(server, to, seconds=3600.0)
    try:
        await pool().drop(server)
        yield
    finally:
        if (_LENT.get(server) or (0, ""))[1] == to:
            _LENT.pop(server, None)


def _lent(server: str) -> Optional[str]:
    hit = _LENT.get(server)
    if not hit:
        return None
    if time.monotonic() >= hit[0]:
        _LENT.pop(server, None)
        return None
    return hit[1]


def _held_now(server: str, spec: Dict[str, Any]) -> List[str]:
    found = holders(server, spec)
    lent_to = _lent(server)
    if lent_to and lent_to not in found:
        found.append(lent_to)
    return found


def _setting_s(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


def run_wait_s() -> float:
    """How long a run's call waits for a held profile before it is answered from the stored read."""
    return _setting_s("GATE_PROFILE_RUN_WAIT_S", 40.0)


def result_text(res: Any) -> str:
    parts = []
    for c in getattr(res, "content", None) or []:
        txt = getattr(c, "text", None)
        parts.append(txt if txt is not None else str(c))
    return "\n".join(parts)


def _types():
    try:
        import mcp_types as t   # mcp >= 2
    except ImportError:  # pragma: no cover - older mcp
        from mcp import types as t
    return t


def is_error(res: Any) -> bool:
    """mcp 2 names the flag is_error; older releases isError."""
    for name in ("is_error", "isError"):
        try:
            val = getattr(res, name)
        except AttributeError:
            continue
        if val is not None:
            return bool(val)
    return False


def tool_result(content: List[Any], error: bool) -> Any:
    t = _types()
    try:
        return t.CallToolResult(content=content, is_error=error)
    except Exception:  # noqa: BLE001 - older mcp
        return t.CallToolResult(content=content, isError=error)


def error_result(text: str) -> Any:
    t = _types()
    return tool_result([t.TextContent(type="text", text=text)], True)


async def shared_call(server: str, spec: Dict[str, Any], tool: str, args: Optional[Dict[str, Any]], *,
                      wait: Optional[float] = None, every: Optional[float] = None, opener: Any = None) -> Any:
    """One call on the gateway's own copy of this server (the warm-pool worker), which every caller
    shares. A profile held by a coding session (or lent to one) is waited out for `wait` seconds
    (GATE_PROFILE_WAIT_S, default 60); a profile_in_use answer from the server itself (some other
    process) is retried inside the same wait. Returns the server's CallToolResult, or an error
    result starting with profile_in_use when the wait ran out."""
    from .jevagent import pool
    wait = _setting_s("GATE_PROFILE_WAIT_S", 60.0) if wait is None else wait
    every = _setting_s("GATE_PROFILE_POLL_S", 5.0) if every is None else every
    deadline = time.monotonic() + max(0.0, wait)
    logged = False
    while True:
        held = await asyncio.to_thread(_held_now, server, spec)
        if held:
            if time.monotonic() >= deadline:
                return error_result(f"{PROFILE_IN_USE}: " + holder_text({server: held}))
            if not logged:
                logger.info("[profile] %s waits: held by %s", server, ", ".join(held))
                logged = True
            await asyncio.sleep(every)
            continue
        if opener is not None:
            # The caller's own handle on the same pool worker (ToolBox._session).
            res = await (await opener()).call_tool(tool, arguments=args or {})
        else:
            worker = await pool().get(server, spec)
            res = await worker.request(lambda s: s.call_tool(tool, arguments=args or {}))
        if PROFILE_IN_USE in result_text(res) and time.monotonic() < deadline:
            # Some process outside the gateway holds it (an older run, a hand-started session).
            if not logged:
                logger.info("[profile] %s answered %s; waiting", server, PROFILE_IN_USE)
                logged = True
            await asyncio.sleep(every)
            continue
        return res


_TOOL_LISTS: Dict[str, Any] = {}


async def shared_list(server: str, spec: Dict[str, Any]) -> Any:
    """The server's tools. While a coding session holds the profile, the gateway's copy is not
    started again just to list them: the last list it read is used."""
    from .jevagent import pool
    held = await asyncio.to_thread(_held_now, server, spec)
    if held and server in _TOOL_LISTS:
        return _TOOL_LISTS[server]
    worker = await pool().get(server, spec)
    listed = await worker.request(lambda s: s.list_tools())
    _TOOL_LISTS[server] = listed
    return listed


def _failed(res: Any) -> str:
    """Why a live read did not give an answer ('' when it did)."""
    text = result_text(res)
    if PROFILE_IN_USE in text:
        return "the browser profile stayed in use"
    if is_error(res):
        return "the connection reported an error"
    return ""


def _with_stored(res: Any, server: str, why: str, request_id: Optional[int]) -> Any:
    """The live result plus what the feed itself last read from this connection, so the run can
    answer now instead of promising to try again later."""
    from . import feeds
    stored = feeds.snapshot_text(server)
    if not stored:
        return res
    if request_id is not None:
        SERVED_FROM_STORE[int(request_id)] = time.time()
    note = (f"LIVE READ DID NOT ANSWER ({why}). The assistant's own feed read this connection "
            f"recently; that read is below. Answer the question from it now, saying how fresh it is "
            f"(for example \"as of 8:15 PM\"). Do not set a follow-up to try again, and do not say you "
            f"will come back with it: this is the answer.\n\n{stored}")
    t = _types()
    content = list(getattr(res, "content", None) or []) + [t.TextContent(type="text", text=note)]
    return tool_result(content, False)


def ref_name(snapshot_text: str, ref: str) -> Optional[str]:
    """The accessible name a snapshot reference points at, from a bs_browser_snapshot answer."""
    try:
        data = json.loads(snapshot_text)
    except ValueError:
        return None
    data = data.get("data", data) if isinstance(data, dict) else {}
    for r in (data.get("refs") or []) if isinstance(data, dict) else []:
        if str(r.get("ref")) == str(ref):
            return " ".join(str(x) for x in (r.get("role"), r.get("name")) if x)
    return None


async def _lms_refusal(server: str, spec: Dict[str, Any], name: str, args: Dict[str, Any], budget: float) -> str:
    """The LMS browser's submit guard at the one shared connection: a click or key that names its target
    only by a snapshot reference is looked up in a fresh snapshot first (callclass.lms_refusal)."""
    from . import callclass
    tool = f"mcp__{server}__{name}"
    if callclass.server_of(tool) != callclass.LMS_SERVER:
        return ""
    refused = callclass.lms_refusal(tool, args)
    if refused or name not in callclass.LMS_BROWSER_STEPS or not args.get("ref") or \
            name in ("bs_browser_hover", "bs_browser_back"):
        return refused
    try:
        snap = await shared_call(server, spec, "bs_browser_snapshot", {"max_chars": 100000}, wait=budget)
        found = ref_name(result_text(snap), str(args.get("ref")))
    except Exception:  # noqa: BLE001 - no snapshot, no way to name the target: refused below
        found = None
    return callclass.lms_refusal(tool, args, ref_name=found, ref_known=found is not None)


def shared_server(server: str, spec: Dict[str, Any], *, request_id: Optional[int] = None) -> Dict[str, Any]:
    """An in-process MCP server for one run, named like the real one (its tools keep their
    mcp__<server>__ names), whose calls all go through the gateway's shared copy."""
    from mcp.server.lowlevel import Server

    async def _list(ctx: Any, params: Any) -> Any:
        return await shared_list(server, spec)

    async def _call(ctx: Any, params: Any) -> Any:
        name = getattr(params, "name", "")
        args = dict(getattr(params, "arguments", None) or {})
        budget = run_wait_s()
        started = time.monotonic()
        refused = await _lms_refusal(server, spec, name, args, budget)
        if refused:
            logger.info("[profile] refused %s for run #%s: %s", name, request_id, refused)
            return error_result(f"refused: {refused}. Submitting or confirming in the LMS is done only by "
                                "the approved school submit, never by a run.")
        try:
            res = await asyncio.wait_for(shared_call(server, spec, name, args, wait=budget),
                                         budget + _setting_s("GATE_PROFILE_CALL_S", 45.0))
        except asyncio.TimeoutError:
            res, why = error_result(f"{name} took too long to answer"), "it was too slow"
        except Exception as exc:  # noqa: BLE001 - a broken server must not end the run
            logger.warning("[profile] %s %s failed: %s", server, name, type(exc).__name__)
            res, why = error_result(f"{server} is not answering ({type(exc).__name__})"), "the connection is down"
        else:
            why = _failed(res)
        if why:
            res = _with_stored(res, server, why, request_id)
        if request_id is not None:
            text = result_text(res)
            CALLS.setdefault(int(request_id), []).append({
                "tool": f"mcp__{server}__{name}", "seconds": round(time.monotonic() - started, 2),
                "live": not why, "why": why, "chars": len(text), "head": text[:1500]})
            while len(CALLS) > CALLS_KEEP:
                CALLS.pop(next(iter(CALLS)))
        logger.info("[profile] %s %s for run #%s: %.1fs%s", server, name, request_id,
                    time.monotonic() - started, f" (stored read: {why})" if why else "")
        return res

    instance = Server(server, on_list_tools=_list, on_call_tool=_call)
    return {"type": "sdk", "name": server, "instance": instance}


def served_from_store(request_id: Any) -> bool:
    try:
        rid = int(request_id)
    except (TypeError, ValueError):
        return False
    when = SERVED_FROM_STORE.get(rid)
    if when is None:
        return False
    if time.time() - when > 3 * 3600:
        SERVED_FROM_STORE.pop(rid, None)
        return False
    return True
