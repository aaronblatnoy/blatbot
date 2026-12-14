"""The runner terminal: a live shell on a bot's own machine, in the bot's own environment, opened
from the Agent tile on the dashboard's bot card.

Typing `claude` there starts the same Claude Code the bot's runs use (the agent SDK's bundled CLI,
under the bot's own HOME, so the same config directory and sign-in), so the owner can sign it in,
pick a model with /model, add connections with `claude mcp add` or change its settings. Other
agent CLIs can be installed and signed in there too; they are never offered as the runner,
because a bot only runs on an agent that can hold a write for the owner's yes (agents.DRIVERS).

How it reaches the bot. The bot's own gateway serves the terminal on its own console API port:
  POST /console/api/terminal/ticket   origin-checked; a one-time ticket, 30 s, bound to this bot
  GET  /console/api/terminal/ws       the WebSocket; its first message presents the ticket
The shell runs under tmux when tmux is present (one named session per bot, on its own tmux
socket, in its own systemd scope so a bot restart does not end it); closing the page detaches
the tmux client and reopening reattaches. Without tmux, closing ends the shell's process group.

Read-back. When the agent that ran in the terminal exits, or the terminal closes, what changed in
the bot's agent setup since the terminal opened is applied through the existing paths:
  - the model Claude Code is now set to becomes the bot's model (as a click on the model chip);
  - servers newly added to Claude Code's config (any scope) are imported into the bot's own
    connection registry, never a patient-data one;
  - a new sign-in (signed in where it was not, or to another account) becomes the sign-in the
    bot's runs use: the env-file token that would override it is set aside, kept under another
    name so it can be restored;
and the bot restarts only if something changed.

Security, in code: tailnet only (access.tailnet_gate) and off unless CONSOLE_TERMINAL=1 for this
bot; the Host header must be one of the bot's own host names or tailnet address (DNS
rebinding); the WebSocket's Origin must be an allowed console origin; a request that came
through a proxy must carry only tailnet client addresses; one session per bot; 15 minutes with
no input and no output closes it. Nothing typed or shown is ever logged, stored or sent
anywhere: the only lines written are the audit lines (opened, closed, duration, refusals). The
shell starts from a minimal environment and never inherits the bot's secrets.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import secrets
import shutil
import signal
import struct
import subprocess
import termios
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from . import access

logger = logging.getLogger(__name__)

TICKET_TTL_S = 30.0
FIRST_MESSAGE_S = 5.0
IDLE_S = float(os.getenv("CONSOLE_TERMINAL_IDLE_S") or 15 * 60)
WATCH_S = 2.0
MAX_COLS, MAX_ROWS = 400, 200
TOKEN_KEY = "CLAUDE_CODE_OAUTH_TOKEN"
TOKEN_ASIDE = "CLAUDE_CODE_OAUTH_TOKEN_BEFORE_TERMINAL"
AGENT_COMMANDS = ("claude",)

# ticket -> (slug, expires_at). Per process: a bot's gateway only ever opens its own terminal.
_TICKETS: Dict[str, Tuple[str, float]] = {}
# slug -> the live session
_ACTIVE: Dict[str, "Session"] = {}


# ---------------------------------------------------------------------------
# settings and identity
# ---------------------------------------------------------------------------


def enabled() -> bool:
    return (os.getenv("CONSOLE_TERMINAL") or "").strip().lower() in ("1", "true", "yes", "on")


def self_instance() -> Optional[Dict[str, Any]]:
    """The bot this process is: the instance whose folder is this process's INKBOX_CLAUDE_HOME
    (or, failing that, whose port is this process's console port)."""
    from .. import instances
    try:
        everyone = instances.everyone()
    except Exception:  # noqa: BLE001
        return None
    home = os.path.realpath(os.path.expanduser(os.getenv("INKBOX_CLAUDE_HOME") or ""))
    for inst in everyone:
        if home and os.path.realpath(str(inst.get("folder") or "")) == home:
            return inst
    port = int(os.getenv("INKBOX_BRIDGE_PORT") or 0)
    return next((i for i in everyone if port and int(i.get("port") or 0) == port), None)


def allowed_hosts() -> List[str]:
    """Host names this bot answers the terminal on: the console origins' host names, this
    server's tailnet address, and any listed in CONSOLE_TERMINAL_HOSTS."""
    hosts = set()
    for origin in access.allowed_origins():
        h = urlsplit(origin).hostname
        if h:
            hosts.add(h.lower())
    for h in (os.getenv("CONSOLE_TERMINAL_HOSTS") or "").split(","):
        if h.strip():
            hosts.add(h.strip().lower())
    return sorted(hosts)


def host_allowed(request: web.Request) -> bool:
    raw = (request.headers.get("Host") or "").strip().lower()
    if not raw:
        return False
    host = urlsplit("//" + raw).hostname or ""
    return host in allowed_hosts()


def origin_ok(request: web.Request) -> bool:
    origin = request.headers.get("Origin", "")
    return bool(origin) and access.origin_allowed(origin)


def forwarded_ok(request: web.Request) -> bool:
    """A request a local proxy passed on carries the real client in X-Forwarded-For (the proxy
    replaces whatever the client sent). Every address there must be on the tailnet too."""
    xff = request.headers.get("X-Forwarded-For", "")
    if not xff:
        return True
    hops = [h.strip() for h in xff.split(",") if h.strip()]
    return bool(hops) and all(access.is_tailnet_peer(h) for h in hops)


def _refuse(why: str, status: int = 403) -> web.Response:
    logger.info("[terminal] refused: %s", why)
    return web.json_response({"error": "refused"}, status=status)


def _checks(request: web.Request) -> Optional[web.Response]:
    if not enabled():
        return _refuse("terminal off for this bot", 404)
    if not host_allowed(request):
        return _refuse("host not allowed")
    if not forwarded_ok(request):
        return _refuse("forwarded client not on the tailnet")
    return None


# ---------------------------------------------------------------------------
# tickets
# ---------------------------------------------------------------------------


def _purge(now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    for t in [t for t, (_, exp) in _TICKETS.items() if exp <= now]:
        _TICKETS.pop(t, None)


def issue(slug: str, now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    _purge(now)
    ticket = secrets.token_urlsafe(32)
    _TICKETS[ticket] = (slug, now + TICKET_TTL_S)
    return ticket


def redeem(ticket: Any, slug: str, now: Optional[float] = None) -> bool:
    """Single use: a ticket is gone after the first try, valid or not."""
    if not isinstance(ticket, str) or not ticket:
        return False
    now = time.time() if now is None else now
    got = _TICKETS.pop(ticket, None)
    _purge(now)
    return bool(got) and got[0] == slug and got[1] > now


# ---------------------------------------------------------------------------
# the bot's environment
# ---------------------------------------------------------------------------


def bot_home() -> Path:
    return Path(os.path.expanduser("~"))


def config_dir() -> Path:
    explicit = (os.getenv("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(explicit) if explicit else bot_home() / ".claude"


def claude_json() -> Path:
    explicit = (os.getenv("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(explicit) / ".claude.json" if explicit else bot_home() / ".claude.json"


def work_dir() -> Path:
    """The folder the bot's runs work in (the executor's cwd)."""
    from ..config import state_dir
    return Path(os.path.expanduser(os.getenv("GATE_EXEC_DIR") or str(state_dir() / "exec")))


def term_dir(inst: Dict[str, Any]) -> Path:
    d = Path(str(inst["folder"])) / "terminal"
    d.mkdir(parents=True, exist_ok=True)
    return d


def claude_binary() -> str:
    from .. import instances
    return instances.claude_cli()


def _prepare_files(inst: Dict[str, Any]) -> Dict[str, str]:
    """The bin folder (with `claude` pointing at the runs' own CLI), bash rc and tmux config."""
    d = term_dir(inst)
    bin_dir = d / "bin"
    bin_dir.mkdir(exist_ok=True)
    link = bin_dir / "claude"
    target = claude_binary()
    try:
        if link.is_symlink() or link.exists():
            if os.readlink(link) != target:
                link.unlink()
        if not link.exists():
            os.symlink(target, link)
    except OSError as exc:
        logger.warning("[terminal] could not link the agent CLI (%s)", type(exc).__name__)
    rc = d / "bashrc"
    rc.write_text(
        "# The runner terminal's shell: no profile, no inherited secrets.\n"
        f"export PATH={bin_dir}:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin\n"
        f"PS1='\\[\\e[38;5;111m\\]{inst['slug']}\\[\\e[0m\\]:\\[\\e[38;5;246m\\]\\w\\[\\e[0m\\]\\$ '\n"
        "HISTFILE=/dev/null\n", encoding="utf-8")
    conf = d / "tmux.conf"
    conf.write_text(
        "set -g escape-time 0\n"
        "set -g status off\n"
        "set -g history-limit 20000\n"
        "set -g mouse off\n"
        "set -g focus-events on\n"
        "set -g window-size latest\n"
        "set -g default-terminal tmux-256color\n"
        "set -ga terminal-overrides ',xterm-256color:RGB'\n"
        "set -as terminal-features ',xterm-256color:hyperlinks'\n"
        # Copy keys in the shell (a sign-in screen's "c to copy") reach the page as OSC 52.
        "set -g set-clipboard on\n"
        "set -as terminal-features ',xterm-256color:clipboard'\n"
        "set -g allow-passthrough off\n"
        "set -g update-environment ''\n", encoding="utf-8")
    return {"bin": str(bin_dir), "rc": str(rc), "conf": str(conf)}


def shell_env(inst: Dict[str, Any], files: Dict[str, str]) -> Dict[str, str]:
    """Minimal: who, where, the terminal type, and what the agent CLI needs to find its own
    config. Never a token, key or any other variable the bot carries."""
    home = str(bot_home())
    env = {
        "HOME": home,
        "PATH": f"{files['bin']}:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": os.getenv("LANG") or "C.UTF-8",
        "SHELL": "/bin/bash",
        "PWD": str(work_dir()),
    }
    user = os.getenv("USER") or os.getenv("LOGNAME") or ""
    if user:
        env["USER"] = env["LOGNAME"] = user
    if os.getenv("CLAUDE_CONFIG_DIR"):
        env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
    return env


def _systemd_env() -> Dict[str, str]:
    """What systemd-run needs to reach the user manager; not secrets."""
    return {k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS") if os.environ.get(k)}


def tmux_path() -> str:
    if (os.getenv("CONSOLE_TERMINAL_TMUX") or "1").strip().lower() in ("0", "off", "false", "no"):
        return ""
    return shutil.which("tmux") or ""


def tmux_socket(slug: str) -> str:
    return f"blatbot-term-{slug}"


def _tmux(slug: str, *args: str, env: Optional[Dict[str, str]] = None, conf: str = "") -> "subprocess.CompletedProcess[str]":
    cmd = [tmux_path(), "-L", tmux_socket(slug)] + (["-f", conf] if conf else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10, env=env or {"PATH": "/usr/bin:/bin"})


def ensure_tmux_session(inst: Dict[str, Any], files: Dict[str, str], env: Dict[str, str], cols: int, rows: int) -> None:
    slug = inst["slug"]
    base = {**env, **_systemd_env()}
    if _tmux(slug, "has-session", "-t", slug, env=base).returncode == 0:
        return
    work = work_dir()
    work.mkdir(parents=True, exist_ok=True)
    cmd = [tmux_path(), "-L", tmux_socket(slug), "-f", files["conf"], "new-session", "-d", "-s", slug,
           "-c", str(work), "-x", str(cols), "-y", str(rows),
           f"/bin/bash --noprofile --rcfile {files['rc']} -i"]
    # Its own systemd scope, so restarting the bot's unit does not end the session.
    if shutil.which("systemd-run") and base.get("XDG_RUNTIME_DIR"):
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
               f"--unit=blatbot-term-{slug}-{int(time.time())}"] + cmd
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15, env=base, cwd=str(work))
    if res.returncode != 0:
        raise RuntimeError("the terminal session could not start")


def pane_command(slug: str) -> str:
    try:
        res = _tmux(slug, "display-message", "-p", "-t", slug, "#{pane_current_command}")
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# read-back
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:20]


def claude_servers() -> Dict[str, Dict[str, Any]]:
    """Every server Claude Code would load in the bot's working folder: user scope, local scope
    (the working folder's project entry) and project scope (.mcp.json there)."""
    data = _read_json(claude_json())
    out: Dict[str, Dict[str, Any]] = {}
    work = str(work_dir())
    for src in ((_read_json(work_dir() / ".mcp.json").get("mcpServers") or {}),
                (data.get("mcpServers") or {}),
                (((data.get("projects") or {}).get(work) or {}).get("mcpServers") or {})):
        if isinstance(src, dict):
            out.update({str(k): v for k, v in src.items() if isinstance(v, dict)})
    return out


def current_model() -> str:
    return str(_read_json(config_dir() / "settings.json").get("model") or "").strip()


def auth_state(run: Optional[Any] = None) -> Dict[str, Any]:
    """Whether the bot's own CLI is signed in through its config directory, and to which account
    (as a short hash: no address or id is kept). Asked with no token in the environment."""
    env = shell_env({"slug": "", "folder": "/"}, {"bin": os.path.dirname(claude_binary())})
    try:
        res = (run or subprocess.run)([claude_binary(), "auth", "status", "--json"], capture_output=True,
                                      text=True, timeout=25, env=env, cwd=str(bot_home()))
        data = json.loads(res.stdout or "{}")
    except Exception:  # noqa: BLE001
        return {"known": False}
    account = "|".join(str(data.get(k) or "") for k in ("email", "orgId"))
    return {"known": True, "logged_in": bool(data.get("loggedIn")), "method": str(data.get("authMethod") or ""),
            "account": hashlib.sha256(account.encode()).hexdigest()[:16] if account.strip("|") else ""}


def snapshot(run: Optional[Any] = None) -> Dict[str, Any]:
    return {"at": time.time(), "model": current_model(),
            "servers": {k: _digest(v) for k, v in claude_servers().items()},
            "auth": auth_state(run)}


def baseline_path(inst: Dict[str, Any]) -> Path:
    return term_dir(inst) / "baseline.json"


def load_or_take_baseline(inst: Dict[str, Any], run: Optional[Any] = None) -> Dict[str, Any]:
    """The setup as it was when the terminal first opened. Kept on disk (hashes and names only)
    until a closing read-back, so a bot restart mid-session still compares against it."""
    path = baseline_path(inst)
    got = _read_json(path)
    if got.get("at"):
        return got
    snap = snapshot(run)
    from ..instances import _write_private
    _write_private(path, json.dumps(snap))
    return snap


def runner_model(raw: str, agent: str) -> str:
    """Claude Code's model setting ("opus", "claude-opus-5-5", "fable[1m]") as one of the models
    the bot's agent offers, or "" when it is none of them."""
    from .. import agents
    d = agents.get(agent) or {}
    low = (raw or "").lower().split("[", 1)[0].strip()
    if not low:
        return ""
    for m in d.get("models") or []:
        if low == m or m in low:
            return m
    return ""


def _env_files(inst: Dict[str, Any]) -> List[Path]:
    """Every env file the bot's process loads, where a sign-in token could live."""
    from .. import instances
    files = [instances.builtin_env_path(inst["slug"])] if inst.get("builtin") else []
    files.append(Path(str(inst["folder"])) / ".env")
    profile = None
    if inst.get("builtin"):
        cand = instances.app_dir() / "deploy" / "instances" / f"{inst['slug']}.yaml"
        profile = cand if cand.exists() else None
    elif inst.get("profile"):
        profile = Path(str(inst["profile"]))
    if profile is not None:
        try:
            from ..profile import read
            doc = read(str(profile))
            for key in ("env_files", "overrides"):
                for p in doc.get(key) or []:
                    p = str(p)
                    files.append(Path(str(instances.user_home()) + p[1:] if p.startswith("~") else p))
        except Exception:  # noqa: BLE001
            pass
    out: List[Path] = []
    for f in files:
        if f not in out:
            out.append(f)
    return out


def set_token_aside(inst: Dict[str, Any]) -> bool:
    """Rename the token key (value kept, file stays 600) so the CLI's own sign-in is used."""
    from .. import instances
    moved = False
    for path in _env_files(inst):
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        has_token = any(line.startswith(TOKEN_KEY + "=") for line in lines)
        out = []
        for line in lines:
            if line.startswith(TOKEN_KEY + "="):
                out.append(TOKEN_ASIDE + line[len(TOKEN_KEY):])
                moved = True
            elif line.startswith(TOKEN_ASIDE + "=") and has_token:
                continue            # an older set-aside token gives way to the newer one
            else:
                out.append(line)
        if out != lines:
            instances._write_private(path, "\n".join(out) + "\n")
    return moved


def apply_changes(inst: Dict[str, Any], before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What changed between two snapshots, applied through the existing paths. Returns one row
    per applied (or refused) change; names and values only, never a secret."""
    from .. import instances
    changes: List[Dict[str, Any]] = []
    # Model: the bot's model, as a click on its chip would set it.
    if after.get("model") and after.get("model") != before.get("model") and \
            str(inst.get("agent") or "claude_code") == "claude_code":
        model = runner_model(after["model"], "claude_code")
        if model and model != inst.get("model"):
            if inst.get("builtin"):
                updates = instances._builtin_updates(inst, "", "", model, "")
                if updates:
                    path = instances.builtin_env_path(inst["slug"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    instances._set_env_lines(path, updates)
                    changes.append({"kind": "model", "value": model, "restart": True})
            else:
                instances.configure(inst["slug"], model=model)
                changes.append({"kind": "model", "value": model, "restart": False})
        elif not model:
            changes.append({"kind": "model", "value": after["model"], "applied": False})
    # Connections: servers newly added to Claude Code's config go into the bot's registry.
    new = sorted(set(after.get("servers") or {}) - set(before.get("servers") or {}))
    if new:
        from ..gate import registry
        summary = registry.import_servers(claude_servers(), new)
        for name in summary.get("imported") or []:
            changes.append({"kind": "connection", "value": name, "restart": True})
        for name in summary.get("refused") or []:
            changes.append({"kind": "connection", "value": name, "applied": False, "refused": True})
    # Sign-in: a new sign-in in the bot's config directory becomes the one its runs use.
    a, b = after.get("auth") or {}, before.get("auth") or {}
    if a.get("known") and a.get("logged_in") and b.get("known") and \
            (not b.get("logged_in") or (a.get("account") and a.get("account") != b.get("account"))):
        if set_token_aside(inst):
            changes.append({"kind": "signin", "value": a.get("method") or "claude.ai", "restart": True})
        else:
            changes.append({"kind": "signin", "value": a.get("method") or "claude.ai", "restart": False})
    return changes


def readback(inst: Dict[str, Any], *, restart: bool, final: bool, run: Optional[Any] = None) -> List[Dict[str, Any]]:
    path = baseline_path(inst)
    before = _read_json(path) or {}
    if not before.get("at"):
        return []
    after = snapshot(run)
    changes = apply_changes(inst, before, after)
    pending = bool(before.get("restart_pending")) or any(c.get("restart") for c in changes)
    from ..instances import _write_private
    if final:
        try:
            path.unlink()
        except OSError:
            pass
    else:
        _write_private(path, json.dumps({**after, "restart_pending": pending}))
    if restart and pending and inst.get("builtin"):
        from .. import instances
        instances._restart_soon(inst, instances._run)
    if changes:
        logger.info("[terminal] %s read-back applied: %s", inst["slug"],
                    ", ".join(f"{c['kind']}{'' if c.get('applied', True) else ' (not applied)'}" for c in changes))
    return changes


# ---------------------------------------------------------------------------
# the session
# ---------------------------------------------------------------------------


def _set_size(fd: int, cols: int, rows: int) -> None:
    cols = max(10, min(MAX_COLS, int(cols or 80)))
    rows = max(4, min(MAX_ROWS, int(rows or 24)))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _make_ctty() -> None:  # runs in the child, after setsid
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


class Session:
    def __init__(self, inst: Dict[str, Any], ws: web.WebSocketResponse):
        self.inst = inst
        self.slug = inst["slug"]
        self.ws = ws
        self.fd = -1
        self.proc: Optional[subprocess.Popen] = None
        self.tmux = bool(tmux_path())
        self.opened = time.time()
        self.last = time.monotonic()
        self.closed = False
        self.reason = ""
        self.first_output = asyncio.Event()

    async def start(self, cols: int, rows: int) -> None:
        files = await asyncio.to_thread(_prepare_files, self.inst)
        env = shell_env(self.inst, files)
        cols = max(10, min(MAX_COLS, int(cols or 80)))
        rows = max(4, min(MAX_ROWS, int(rows or 24)))
        if self.tmux:
            await asyncio.to_thread(ensure_tmux_session, self.inst, files, env, cols, rows)
            argv = [tmux_path(), "-L", tmux_socket(self.slug), "attach-session", "-t", self.slug]
        else:
            argv = ["/bin/bash", "--noprofile", "--rcfile", files["rc"], "-i"]
        master, slave = os.openpty()
        _set_size(slave, cols, rows)
        work = work_dir()
        work.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=str(work),
                                     start_new_session=True, preexec_fn=_make_ctty, close_fds=True)
        os.close(slave)
        os.set_blocking(master, False)
        self.fd = master

    def resize(self, cols: int, rows: int) -> None:
        if self.fd >= 0:
            try:
                _set_size(self.fd, cols, rows)
            except OSError:
                pass

    async def write(self, data: bytes) -> None:
        self.last = time.monotonic()
        view = memoryview(data)
        while view and self.fd >= 0:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                await asyncio.sleep(0.01)
            except OSError:
                return

    async def pump(self) -> None:
        """The shell's output to the page, as bytes; nothing is kept."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        fd = self.fd
        self._loop = loop

        def readable() -> None:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            if not chunk:
                loop.remove_reader(fd)
            queue.put_nowait(chunk)

        loop.add_reader(fd, readable)
        try:
            while True:
                chunk = await queue.get()
                if not chunk:
                    self.reason = self.reason or "ended"
                    return
                self.last = time.monotonic()
                self.first_output.set()
                await self.ws.send_bytes(chunk)
        finally:
            try:
                loop.remove_reader(fd)
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        """Ends the attached client only, when tmux holds the session; otherwise the whole
        process group."""
        if self.closed:
            return
        self.closed = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGHUP)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        if self.fd >= 0:
            # Unregister before closing: the fd number is reused by the next session's pty.
            loop = getattr(self, "_loop", None)
            if loop is not None:
                try:
                    loop.remove_reader(self.fd)
                except Exception:  # noqa: BLE001
                    pass
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1


async def _send_event(ws: web.WebSocketResponse, data: Dict[str, Any]) -> None:
    try:
        await ws.send_str(json.dumps(data))
    except Exception:  # noqa: BLE001
        pass


async def _watch(session: Session) -> None:
    """Idle timeout, and the agent exiting inside tmux (its read-back, restart deferred to close)."""
    was_agent = False
    while not session.closed:
        await asyncio.sleep(WATCH_S)
        if time.monotonic() - session.last > IDLE_S:
            session.reason = "idle"
            await session.ws.close(code=4000, message=b"idle")
            return
        if session.tmux:
            cmd = await asyncio.to_thread(pane_command, session.slug)
            is_agent = cmd in AGENT_COMMANDS
            if was_agent and not is_agent:
                try:
                    changes = await asyncio.to_thread(readback, session.inst, restart=False, final=False)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[terminal] read-back failed (%s)", type(exc).__name__)
                    changes = []
                await _send_event(session.ws, {"type": "readback", "changes": changes})
            was_agent = is_agent


async def post_ticket(request: web.Request) -> web.StreamResponse:
    bad = _checks(request)
    if bad is not None:
        return bad
    if not origin_ok(request):
        return _refuse("origin not allowed")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    me = await asyncio.to_thread(self_instance)
    slug = str((body or {}).get("slug") or "")
    if me is None or slug != me["slug"]:
        return _refuse("ticket for another bot")
    return web.json_response({"ticket": issue(slug), "expires_in": int(TICKET_TTL_S)},
                             headers={"Cache-Control": "no-store"})


async def get_ws(request: web.Request) -> web.StreamResponse:
    bad = _checks(request)
    if bad is not None:
        return bad
    if not origin_ok(request):
        return _refuse("origin not allowed")
    me = await asyncio.to_thread(self_instance)
    if me is None:
        return _refuse("unknown bot", 404)
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1024 * 1024)
    await ws.prepare(request)
    try:
        first = await ws.receive(timeout=FIRST_MESSAGE_S)
    except asyncio.TimeoutError:
        logger.info("[terminal] refused: no ticket")
        await ws.close(code=4401, message=b"ticket")
        return ws
    try:
        hello = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
    except ValueError:
        hello = {}
    if not redeem(hello.get("ticket"), me["slug"]):
        logger.info("[terminal] refused: bad ticket")
        await ws.close(code=4401, message=b"ticket")
        return ws
    if me["slug"] in _ACTIVE:
        logger.info("[terminal] refused: %s already has a session", me["slug"])
        await ws.close(code=4409, message=b"busy")
        return ws
    session = Session(me, ws)
    _ACTIVE[me["slug"]] = session
    pump = watch = None
    try:
        await asyncio.to_thread(load_or_take_baseline, me)
        await session.start(int(hello.get("cols") or 80), int(hello.get("rows") or 24))
        logger.info("[terminal] opened %s (%s)", me["slug"], "tmux" if session.tmux else "shell")
        pump = asyncio.create_task(session.pump())
        # "ready" once the shell (or tmux, redrawing) has drawn something, so the first keys
        # are not lost while the client is still starting.
        try:
            await asyncio.wait_for(session.first_output.wait(), timeout=3)
        except asyncio.TimeoutError:
            pass
        await _send_event(ws, {"type": "ready", "tmux": session.tmux})
        watch = asyncio.create_task(_watch(session))
        reader = asyncio.create_task(_read_input(session))
        done, _ = await asyncio.wait({pump, reader}, return_when=asyncio.FIRST_COMPLETED)
        reader.cancel()
    except Exception as exc:  # noqa: BLE001
        session.reason = session.reason or f"error {type(exc).__name__}"
    finally:
        for t in (pump, watch):
            if t is not None:
                t.cancel()
        session.close()
        _ACTIVE.pop(me["slug"], None)
        if not ws.closed:
            await ws.close(code=1000, message=(session.reason or "closed").encode()[:100])
        logger.info("[terminal] closed %s after %ds (%s)", me["slug"], int(time.time() - session.opened),
                    session.reason or "closed")
        asyncio.create_task(_final_readback(me))
    return ws


async def _final_readback(inst: Dict[str, Any]) -> None:
    try:
        await asyncio.to_thread(readback, inst, restart=True, final=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[terminal] read-back failed (%s)", type(exc).__name__)


async def _read_input(session: Session) -> None:
    ws = session.ws
    async for msg in ws:
        if msg.type == WSMsgType.BINARY:
            await session.write(msg.data)
        elif msg.type == WSMsgType.TEXT:
            try:
                ctl = json.loads(msg.data)
            except ValueError:
                continue
            if ctl.get("type") == "resize":
                session.resize(int(ctl.get("cols") or 80), int(ctl.get("rows") or 24))
            elif ctl.get("type") == "input" and isinstance(ctl.get("data"), str):
                await session.write(ctl["data"].encode("utf-8"))
        elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
            break
    session.reason = session.reason or "page closed"


def register(app: web.Application) -> None:
    app.router.add_post("/console/api/terminal/ticket", post_ticket)
    app.router.add_get("/console/api/terminal/ws", get_ws)
