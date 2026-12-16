"""The walls around one replayed turn: a clock set to the message's minute, and nothing reaching the world.

Three layers, from the outside in:

1. bubblewrap (runner.py): the worker sees the whole filesystem read-only, its home folder as a throw-away
   layer (whatever the gate writes there vanishes with the process) and only its own job folder writable.
2. an audit hook (Walls): a network connection is allowed only to a host on the allow list (the model APIs)
   or to a loopback port on it; a subprocess only for a tool-less Claude turn (allow_claude()). Anything
   else raises PermissionError inside the code that tried it and is recorded as a violation, which fails
   the case: a replay that tried to reach someone is not evidence of anything.
3. the recorder: the gate's own send function and the Telegram API call are replaced by functions that
   write down what would have gone out (text, buttons, where) and answer as a delivery would.

The clock: time.time() and friends and datetime.now() read the moment the message arrived plus the time
since the worker started, so every "in the last three hours" in the gate is measured from then.
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import itertools
import os
import socket
import sys
import time as _time
from typing import Any, Dict, Iterable, List, Optional, Set

VIOLATIONS: List[Dict[str, Any]] = []
LAST_ACTIVITY = [_time.monotonic()]   # the last model call, send or Telegram call (the turn's settle test)
# Seconds the replay clock has been moved past the real one while nothing was in flight (a whole exchange: his next
# message an hour later, a stand-in run that takes four minutes). Both the wall clock and the event loop read it.
SKEW = [0.0]
IN_FLIGHT = [0]         # model calls, Claude turns and worker threads under way: while any is, time runs real
SHIFT = [0.0]           # the replay clock minus the real one when the clock was set
SKEW_LOG: List[Any] = []   # (real time, SKEW from then on), to read a real timestamp on the replay clock


def touch() -> None:
    LAST_ACTIVITY[0] = _time.monotonic()
_CLAUDE_OPEN = [0]       # tool-less Claude turns in progress: while one is, the Claude command line may start
_real_time = _time.time


# ---- the clock ----------------------------------------------------------------------------------------

def set_clock(at: float) -> Any:
    """From now on the process's wall clock reads `at` plus the time since this call. Returns a function that
    puts the real clock back (the worker never calls it; tests do)."""
    shift = float(at) - _real_time()
    SKEW[0] = 0.0
    SHIFT[0] = shift
    del SKEW_LOG[:]
    saved = {name: getattr(_time, name) for name in ("time", "time_ns", "localtime", "gmtime", "ctime", "strftime")}
    saved_dt = (_dt.datetime, _dt.date)

    def fake_time() -> float:
        return _real_time() + shift + SKEW[0]

    real_localtime, real_gmtime, real_ctime, real_strftime = (_time.localtime, _time.gmtime, _time.ctime,
                                                               _time.strftime)
    _time.time = fake_time
    _time.time_ns = lambda: int(fake_time() * 1e9)
    _time.localtime = lambda secs=None: real_localtime(fake_time() if secs is None else secs)
    _time.gmtime = lambda secs=None: real_gmtime(fake_time() if secs is None else secs)
    _time.ctime = lambda secs=None: real_ctime(fake_time() if secs is None else secs)
    _time.strftime = lambda fmt, t=None: real_strftime(fmt, real_localtime(fake_time()) if t is None else t)

    base_datetime, base_date = _dt.datetime, _dt.date

    class ReplayDateTime(base_datetime):  # type: ignore[misc,valid-type]
        @classmethod
        def now(cls, tz=None):  # noqa: D401
            return cls.fromtimestamp(fake_time(), tz)

        @classmethod
        def utcnow(cls):
            return cls.fromtimestamp(fake_time(), _dt.timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.fromtimestamp(fake_time())

    class ReplayDate(base_date):  # type: ignore[misc,valid-type]
        @classmethod
        def today(cls):
            return cls.fromtimestamp(fake_time())

    _dt.datetime = ReplayDateTime  # type: ignore[misc]
    _dt.date = ReplayDate  # type: ignore[misc]

    def undo() -> None:
        SKEW[0], SHIFT[0] = 0.0, 0.0
        del SKEW_LOG[:]
        for name, fn in saved.items():
            setattr(_time, name, fn)
        _dt.datetime, _dt.date = saved_dt  # type: ignore[misc]
    return undo


def advance(seconds: float) -> None:
    """Move the replay clock (wall clock and event loop alike) forward without waiting."""
    SKEW[0] += max(0.0, float(seconds))
    SKEW_LOG.append((_real_time(), SKEW[0]))


def replay_time_of(real: float) -> float:
    """A real timestamp (one the database wrote) read on the replay clock."""
    skew = 0.0
    for when, value in SKEW_LOG:
        if when > real:
            break
        skew = value
    return float(real) + SHIFT[0] + skew


class in_flight:
    """Real work under way (a model call, a Claude turn, a worker thread): the clock is not moved past it."""

    def __enter__(self) -> "in_flight":
        IN_FLIGHT[0] += 1
        return self

    def __exit__(self, *exc: Any) -> None:
        IN_FLIGHT[0] = max(0, IN_FLIGHT[0] - 1)


def warp_loop() -> Any:
    """An event loop whose clock includes SKEW, so a timer set for "in 120 seconds" fires when the replay clock gets
    there, however that happened; work handed to threads counts as in flight until it is back."""
    import asyncio

    class WarpLoop(asyncio.SelectorEventLoop):  # type: ignore[misc,valid-type]
        def time(self) -> float:
            return super().time() + SKEW[0]

        def run_in_executor(self, executor: Any, func: Any, *args: Any) -> Any:
            IN_FLIGHT[0] += 1
            fut = super().run_in_executor(executor, func, *args)

            def done(_f: Any) -> None:
                IN_FLIGHT[0] = max(0, IN_FLIGHT[0] - 1)
            fut.add_done_callback(done)
            return fut

    return WarpLoop()


async def virtual_sleep(seconds: float, *, step: float = 1.0, real_pause: float = 0.003) -> None:
    """Let `seconds` pass on the replay clock. While nothing real is in flight the clock is moved forward a step at a
    time (each step lets every timer that falls due run, in order); while something is, the step is waited for real."""
    import asyncio
    loop = asyncio.get_running_loop()
    end = loop.time() + max(0.0, float(seconds))
    while True:
        left = end - loop.time()
        if left <= 0:
            return
        chunk = min(step, left)
        if IN_FLIGHT[0] == 0:
            advance(chunk)
            await asyncio.sleep(real_pause)
        else:
            await asyncio.sleep(min(chunk, 0.05))


# ---- the walls ----------------------------------------------------------------------------------------

# Reads of the machine's live state the gate makes in passing and copes without, refused like everything else
# but not counted as violations (the state they read is today's, not the message's): the frame that asked,
# and what it reads. Anything else refused is a violation.
KNOWN_READS = {
    ("chatfiles", "_account_window"): "the chat's messages through the owner's own account (the store is used)",
    ("profilehold", "_pane_sessions"): "the machine's live tmux panes",
    ("agentmux", "_tmux"): "the machine's live coding sessions",
}
REFUSED_READS: List[Dict[str, Any]] = []


def _caller_frames() -> List[str]:
    """module:function of the gate's own frames on the way to this point, innermost first."""
    import traceback
    out = []
    for f in reversed(traceback.extract_stack()):
        if "inkbox_claude" in f.filename and "/replay/" not in f.filename:
            mod = os.path.splitext(os.path.basename(f.filename))[0]
            out.append(f"{mod}:{f.name}")
    return out[:6]


def violation(what: str, **detail: Any) -> None:
    VIOLATIONS.append({"what": what, **detail})


class allow_claude:
    """Inside this block (one Claude turn started through the replay's own query) the Claude command line
    may be started; any other process may not."""

    def __enter__(self) -> "allow_claude":
        _CLAUDE_OPEN[0] += 1
        return self

    def __exit__(self, *exc: Any) -> None:
        _CLAUDE_OPEN[0] = max(0, _CLAUDE_OPEN[0] - 1)


class Walls:
    """The audit hook. hosts: names a connection may resolve and reach; ports: loopback ports it may reach."""

    def __init__(self, hosts: Iterable[str], ports: Iterable[int], *, observe: bool = False):
        self.hosts = {h.strip().lower() for h in hosts if h and h.strip()}
        self.ports = {int(p) for p in ports}
        self.ips: Set[str] = set()
        self.observe = observe
        self.seen: List[str] = []
        self._real_getaddrinfo = socket.getaddrinfo
        self._busy = False

    def install(self) -> None:
        """For the rest of the process: names resolve only through resolver(), and the audit hook watches
        every connection and process start. An audit hook cannot be removed: only the worker calls this."""
        socket.getaddrinfo = self.resolver()  # type: ignore[assignment]
        sys.addaudithook(self._hook)

    def resolver(self) -> Any:
        """socket.getaddrinfo that refuses a name off the allow list and remembers the addresses it gave."""
        walls = self

        def getaddrinfo(host: Any, port: Any, *args: Any, **kw: Any) -> Any:
            name = (host.decode() if isinstance(host, bytes) else str(host or "")).strip().lower()
            if not walls._allowed_name(name, port):
                walls._refuse("network", f"{name}:{port}")
            got = walls._real_getaddrinfo(host, port, *args, **kw)
            for item in got:
                try:
                    walls.ips.add(str(item[4][0]))
                except (IndexError, TypeError):
                    pass
            return got

        return getaddrinfo

    def _allowed_name(self, name: str, port: Any) -> bool:
        if not name or name in self.hosts:
            return True
        try:
            ip = ipaddress.ip_address(name)
        except ValueError:
            return name in ("localhost",) and self._port_ok(port)
        return (ip.is_loopback and self._port_ok(port)) or str(ip) in self.ips

    def _port_ok(self, port: Any) -> bool:
        try:
            return int(port) in self.ports
        except (TypeError, ValueError):
            return False

    def _refuse(self, kind: str, what: str) -> None:
        frames = _caller_frames()
        self.seen.append(f"{kind} {what} from {' < '.join(frames[:3])}")
        if self.observe:
            return
        known = next((KNOWN_READS[(m, f)] for m, f in (x.split(":", 1) for x in frames) if (m, f) in KNOWN_READS), None)
        if known:
            REFUSED_READS.append({"what": f"{kind} to {what}", "reads": known})
        else:
            violation(f"{kind} to {what}", frames=frames)
        raise PermissionError(f"replay: {kind} to {what} is not allowed")

    def _hook(self, event: str, args: Any) -> None:
        if self._busy:
            return
        if event == "socket.connect":
            addr = args[1] if len(args) > 1 else None
            if isinstance(addr, tuple) and len(addr) >= 2:
                host, port = str(addr[0]), addr[1]
                try:
                    ip = ipaddress.ip_address(host)
                except ValueError:
                    return
                if (ip.is_loopback and self._port_ok(port)) or host in self.ips:
                    return
                self._busy = True
                try:
                    self._refuse("network", f"{host}:{port}")
                finally:
                    self._busy = False
            elif isinstance(addr, (str, bytes)):
                self._refuse("socket", str(addr))
        elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec", "os.system", "os.spawn"):
            words = program_words(event, args)
            if _CLAUDE_OPEN[0] and any("claude" in os.path.basename(w) for w in words[:2]):
                return
            self._refuse("subprocess", (os.path.basename(words[0]) if words else event)[:80])


def program_words(event: str, args: Any) -> List[str]:
    """The program a process-starting audit event names, then its first argument."""
    try:
        if event == "subprocess.Popen":
            exe, argv = args[0], args[1]
            argv = [argv] if isinstance(argv, (str, bytes)) else list(argv or [])
            words = [str(exe)] if exe else []
            return words + [str(a) for a in argv[:2]]
        if event == "os.system":
            return str(args[0]).split()[:2]
        return [str(args[0])] + [str(a) for a in list(args[1] or [])[:2]]
    except Exception:  # noqa: BLE001
        return [repr(args)[:80]]


# ---- the recorder -------------------------------------------------------------------------------------

def _button_labels(buttons: Any) -> List[List[str]]:
    rows = []
    for row in buttons or []:
        if isinstance(row, dict):
            row = [row]
        rows.append([str((b or {}).get("text") if isinstance(b, dict) else b) for b in row or []])
    return rows


def _button_data(buttons: Any) -> List[List[Dict[str, str]]]:
    """Each button's label and what a tap on it hands back (callback_data), for a replayed tap."""
    rows = []
    for row in buttons or []:
        if isinstance(row, dict):
            row = [row]
        rows.append([{"text": str((b or {}).get("text") or ""), "data": str((b or {}).get("callback_data") or "")}
                     if isinstance(b, dict) else {"text": str(b), "data": ""} for b in row or []])
    return rows


class Recorder:
    """What would have gone out. send_fn stands in for the gateway's send; telegram_call for Bot API calls."""

    def __init__(self, owner_target: Any = None):
        self.sent: List[Dict[str, Any]] = []
        self.telegram: List[Dict[str, Any]] = []
        self.frozen = False
        self._ids = itertools.count(1)
        self.owner_target = owner_target or (lambda target, meta: False)

    async def send_fn(self, target: str, text: str, mode: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        touch()
        meta = dict(meta or {})
        n = next(self._ids)
        buttons = meta.get("telegram_buttons") or meta.get("buttons")
        try:
            to_owner = bool(self.owner_target(target, meta))
        except Exception:  # noqa: BLE001
            to_owner = False
        self.sent.append({"n": n, "target": str(target), "mode": mode, "text": str(text or ""),
                          "buttons": _button_labels(buttons), "card": bool(buttons) or bool(meta.get("ask_request_id")),
                          "button_data": _button_data(buttons), "message_id": str(900000000 + n),
                          "ask_request_id": meta.get("ask_request_id"), "kind": meta.get("_kind") or meta.get("kind"),
                          "photo": bool(meta.get("photo") or meta.get("media")), "to_owner": to_owner,
                          "reply_to": str(meta.get("telegram_reply_to") or ""),
                          "after_freeze": self.frozen, "at": _time.time()})
        chat = str(meta.get("telegram_chat_id") or (str(target)[3:] if str(target).startswith("tg:") else ""))
        return {"message_id": f"tg:{chat}:{900000000 + n}" if chat else f"replay-{n}", "id": f"replay-{n}"}

    async def telegram_call(self, method: str, payload: Dict[str, Any], timeout: float = 20.0) -> Dict[str, Any]:
        touch()
        payload = dict(payload or {})
        n = next(self._ids)
        markup = payload.get("reply_markup") or {}
        if isinstance(markup, str):
            try:
                import json as _json
                markup = _json.loads(markup)
            except ValueError:
                markup = {}
        self.telegram.append({"n": n, "method": method, "chat_id": str(payload.get("chat_id") or ""),
                              "text": str(payload.get("text") or payload.get("caption") or ""),
                              "buttons": _button_labels((markup or {}).get("inline_keyboard")),
                              "button_data": _button_data((markup or {}).get("inline_keyboard")),
                              "message_id": str(payload.get("message_id") or (900000000 + n)),
                              "after_freeze": self.frozen, "at": _time.time()})
        if method.startswith("get"):
            return {}
        return {"message_id": 900000000 + n, "ok": True}
