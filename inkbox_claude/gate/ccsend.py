"""Pass a message from the owner into one of his own live Claude Code sessions, on the server or on his Mac.

How a message gets in. Claude Code (2.1.3xx) has cross-session messaging: every live interactive
session registers a messaging socket in ~/.claude/sessions/<pid>.json (`messagingSocketPath`), and its
SendMessage tool delivers to another session addressed as `uds:<socket path>`. The receiving session
takes the message as its next user turn, wrapped in <cross-session-message>: an idle session starts
working on it, a busy one reads it at its next tool round. There is no CLI command that sends one, so this
file writes the same exchange the SendMessage tool writes, itself, with no model anywhere in the hand-off
(see "the hand-off" below for the wire, worked out from the installed CLI and live exchanges). Every check
is code: the session is live, the socket is that session's (the process on the other end is the session's
own process), the words go exactly as given, and the outcome is confirmed from the session's own transcript
(it records the message the moment it takes it) or reported as not known. A session that holds the message
for its user's approval, refuses it or drops it says so on a reply socket, and that is reported as such.

What it cannot reach: a session with no running process (closed, or a background job whose daemon has
exited), a session without a messaging socket (older Claude Code, Claude Desktop or cloud sessions that
do not register one), and anything on a machine that is not connected. It never resumes or forks a
session: the message lands in the live session named, or nowhere.

The Mac link. The server never reaches into the Mac. The Mac keeps one ssh connection open to the server
(deploy/mac/install_ccsend.sh, a launchd KeepAlive job) running `ccsend.py serve` there: serve hands
queued requests down the connection as JSON lines and writes back the results the Mac returns. The Mac
pings every few seconds; a heartbeat file that is fresh only while pings arrive tells the gateway the
Mac is connected right now.

Stdlib only, so the same file runs inside Blatbot, as `serve` on the server and as `client` on the Mac.
Every send is logged on the server in <state dir>/sends.jsonl (time, machine, session, text, outcome).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME
except ImportError:   # standalone on the Mac: the same values from the environment
    _OWNER_FIRST = ((os.getenv("OWNER_FIRST_NAME") or "").strip()
                    or ((os.getenv("OWNER_NAME") or "").split() or ["the owner"])[0])
    _SERVER_NAME = (os.getenv("SERVER_NAME") or "").strip() or "the server"

try:
    from . import ccsessions
except ImportError:   # run as a script (serve on the server, client on the Mac)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ccsessions  # type: ignore[no-redef]

PREFIX = f"Message from {_OWNER_FIRST}, passed on by Blatbot (he sent it to Blatbot; it was not typed in this session):"
MAX_CHARS = 4000
MAC_WAIT_S = 120              # how long the gateway waits for the Mac's answer
MAC_ALIVE_S = 20              # the Mac link counts as connected if a ping arrived within this
PING_EVERY_S = 5

# Permission modes as transcripts record them -> the CLI's --permission-mode choices.
_MODES = {"bypassPermissions": "bypassPermissions", "acceptEdits": "acceptEdits", "auto": "auto",
          "plan": "plan", "dontAsk": "dontAsk", "default": "manual", "manual": "manual"}
# Session markers a parent Claude Code puts in its children's environment. A headless `claude -p` started from
# here (ccwork continuing a session) must not inherit them (they turn off its identity); the OAuth token stays.
_DROP_ENV = re.compile(r"^(CLAUDECODE|CLAUDE_PID|CLAUDE_EFFORT|CLAUDE_PLUGIN_DATA|AI_AGENT|CLAUDE_CODE_(?!OAUTH_TOKEN$|USE_).*)$")
_LEAD_IN = re.compile(r"^\s*(?:please\s+)?(?:tell|let)\s+(?:the|that|my|this)\s+(?:\w+\s+){0,3}?(?:session|claude|instance)"
                      r"(?:\s+know)?(?:\s+that)?\s*[:,]?\s+", re.I)


def wrap(text: str) -> str:
    """The owner's words as he gave them, with only a leading 'tell the session that' dropped, under a
    first line that says where they came from. Nothing of the assistant's own is added."""
    body = _LEAD_IN.sub("", (text or "").strip(), count=1).strip()
    if body and body[0].islower() and body != (text or "").strip():
        body = body[0].upper() + body[1:]
    return f"{PREFIX}\n\n{body}"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# delivery on the machine where the session lives
# ---------------------------------------------------------------------------

def _live_record(session_id: str) -> Optional[Dict[str, Any]]:
    return ccsessions._registry().get(session_id)


def _transcript(session_id: str) -> Optional[Path]:
    for p in (ccsessions._claude_dir() / "projects").glob(f"*/{session_id}.jsonl"):
        return p
    return None


def _permission_mode(session_id: str) -> str:
    """The mode the session is in now: the last permissionMode its transcript recorded."""
    path = _transcript(session_id)
    if path is not None:
        for raw in reversed(ccsessions._lines(path, True, 400_000)):
            m = re.search(r'"permissionMode":\s*"([A-Za-z]+)"', raw)
            if m:
                return _MODES.get(m.group(1), "bypassPermissions")
    return "bypassPermissions"


def _claude_bin() -> Optional[str]:
    for cand in (os.environ.get("CCSEND_CLAUDE_BIN"), shutil.which("claude"), "/opt/homebrew/bin/claude",
                 "/usr/local/bin/claude", str(Path.home() / ".local/bin/claude"), str(Path.home() / ".claude/local/claude")):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _relay_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _DROP_ENV.match(k)}
    env["JEV_NO_DISPATCH"] = "1"
    return env


def _relay_dir() -> Path:
    d = Path(os.environ.get("CCSEND_RELAY_DIR") or (Path.home() / ".local/share/blatbot-ccsend/relay"))
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# the hand-off: Claude Code's own cross-session exchange, written by this code (no model)
# ---------------------------------------------------------------------------
# What SendMessage writes for `uds:<path>` in Claude Code 2.1.3xx (peerProtocol 1), worked out from the installed
# CLI's own code and checked against live exchanges with throwaway sessions:
#   1. connect to the session's socket;
#   2. if the session published a key for that socket (<claude dir>/sessions/<pid>.<sha256 of the socket path>.key,
#      JSON {"peerToken": 32 hex, ...}), first the line {"type":"auth","token":<peerToken>};
#   3. one JSON line {"msgV":1,"msg_id":<uuid>,"type":"user","message":{"role":"user","content":<envelope>},
#      "priority":"next","from":"uds:<reply socket>"}, then close. Nothing is answered on that connection.
# The envelope is <cross-session-message from="uds:.." from-name=".." from-mode="bypass|prompting">\n<body>\n
# </cross-session-message>, with every closing tag inside the body neutralised exactly as the CLI does it
# (escape_body). The session checks from-mode against its own permission mode: equal, it takes the message;
# different, it holds it for its user's approval. When it does not take a message at once it answers on the reply
# socket with a control line {"action":"peer_message_status","status":"held|refused|dropped|expired",
# "orig_msg_id":..}. A message it takes goes into its transcript at once, as a queue-operation "enqueue" carrying
# that exact envelope, and then as a user turn whose origin carries the msg_id. That record is the confirmation.

WIRE_VERSION = 1
SENDER_NAME = "blatbot"
CONNECT_TIMEOUT_S = 5
RECEIPT_GRACE_S = 0.5     # after the transcript shows it, how long a late receipt is still awaited
CONFIRM_WAIT_S = float(os.environ.get("CCSEND_CONFIRM_WAIT_S") or 10)
_SOCK_PATH_MAX = 103      # the longest unix socket path the CLI binds
_TAG = "cross-session-message"
_FROM_MODES = ("bypass", "prompting")
OK_REASON = "In that session's inbox; it takes it as its next message."

# The CLI's lookalike table for < > / (chunk "z9" less "nil", plus the three slashes), so a closing tag spelled
# with lookalikes is neutralised the same way.
_OPEN = "<˂ᐸᚲ‹≮≺⊀⋖〈❬❮❰⟨⦑⦓⧼⩹" \
        "⪦〈︿﹤＜\U0001d236≪⋘⪡⫷⟪︽"
_CLOSE = ">˃ᐳ›≯≻⊁⋗〉❭❯❱⟩⧽〉﹀﹥＞" \
         "\U00016f3f\U0001d237"
_SLASH = "/／∕⁄"
# [A-Za-z0-9_-] under JavaScript's /iu also takes the long s and the Kelvin sign.
_WORD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-ſK")
_INVISIBLE_RANGES = (   # what may sit between the tag's letters: format, combining and control characters
    (0x0600, 0x0605), (0x06DD, 0x06DD), (0x070F, 0x070F), (0x0890, 0x0891), (0x08E2, 0x08E2), (0x110BD, 0x110BD),
    (0x110CD, 0x110CD), (173, 173), (847, 847), (1564, 1564), (4447, 4448), (6068, 6069), (6155, 6159),
    (8203, 8207), (8234, 8238), (8288, 8303), (12644, 12644), (65024, 65039), (65279, 65279), (65440, 65440),
    (65520, 65531), (69759, 69759), (78896, 78911), (94180, 94180), (113824, 113827), (119155, 119162),
    (917504, 921599), (0x0300, 0x0344), (0x0346, 0x036F), (0x0483, 0x0489), (0x0591, 0x05BD), (0x05BF, 0x05BF),
    (0x05C1, 0x05C2), (0x05C4, 0x05C5), (0x05C7, 0x05C7), (0x0610, 0x061A), (0x064B, 0x065F), (0x0670, 0x0670),
    (0x06D6, 0x06DC), (0x06DF, 0x06E4), (0x06E7, 0x06E8), (0x06EA, 0x06ED), (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF),
    (0x20D0, 0x20FF), (0x3099, 0x309A), (0xFE20, 0xFE2F), (0x00, 0x08), (0x0B, 0x0C), (0x0E, 0x1F), (0x7F, 0x9F),
    (0x2028, 0x2029))
_DASHES = frozenset("_‗ˍߺـ−⁻₋˗➖⁃ーｰ")


def _invisible(ch: str) -> bool:
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _INVISIBLE_RANGES)


def _dash(ch: str) -> bool:
    return ch in _DASHES or unicodedata.category(ch) in ("Pd", "Pc")


def _letter(ch: str, want: str) -> bool:
    return ch == want or ch == want.upper() or (want == "s" and ch == "ſ")


def _closes_tag(text: str, i: int, tag: str = _TAG) -> bool:
    """Whether text[i] (a < or a lookalike) starts a closing tag of `tag` as the CLI's pattern reads it."""
    n, j = len(text), i + 1
    if j < n and text[j] == "\\":
        return False
    while j < n and text[j] not in _WORD and text[j] not in _OPEN and text[j] not in _CLOSE and text[j] not in _SLASH:
        j += 1
    if j >= n or text[j] not in _SLASH:
        return False
    j += 1
    while j < n and text[j] not in _WORD and text[j] not in _OPEN and text[j] not in _CLOSE:
        j += 1
    for k, want in enumerate(tag):
        if k:
            while j < n and _invisible(text[j]):
                j += 1
        if j >= n or not (_dash(text[j]) if want == "-" else _letter(text[j], want)):
            return False
        j += 1
    return j >= n or text[j] not in _WORD


def escape_body(text: str) -> str:
    """The body as Claude Code's SendMessage puts it inside the envelope: each opening bracket of a closing
    <cross-session-message> tag (lookalikes included) becomes '<\\', so the words cannot end the envelope early.
    Nothing else changes."""
    return "".join("<\\" if ch in _OPEN and _closes_tag(text, i) else ch for i, ch in enumerate(text))


def _address(path: str) -> str:
    return "uds:" + re.sub(r"[^A-Za-z0-9:_/.\\-]", lambda m: "".join(f"%{b:02X}" for b in m.group(0).encode()), path)


def envelope(body: str, mode: str, reply: Optional[str] = None, name: str = SENDER_NAME) -> str:
    """The message content exactly as Claude Code's SendMessage builds it."""
    attrs = []
    if reply:
        attrs.append(f'from="{_address(reply)}"')
    clean = re.sub(r"[\x00-\x1f\x7f-\x9f  ]", "", name.replace('"', "").replace("<", "").replace(">", "")).strip()
    if clean:
        attrs.append(f'from-name="{clean[:64]}"')
    if mode in _FROM_MODES:
        attrs.append(f'from-mode="{mode}"')
    head = f"<{_TAG}" + (" " + " ".join(attrs) if attrs else "") + ">"
    return f"{head}\n{escape_body(body)}\n</{_TAG}>"


def frame(content: str, msg_id: str, reply: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"msgV": WIRE_VERSION, "msg_id": msg_id, "type": "user",
                           "message": {"role": "user", "content": content}, "priority": "next"}
    if reply:
        out["from"] = _address(reply)
    return out


def _line(obj: Dict[str, Any]) -> bytes:
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode("ascii")


def peer_token(pid: Any, sock: str) -> Optional[str]:
    """The key the session published for its socket, which the CLI sends first ('auth'); None when there is none."""
    path = ccsessions._claude_dir() / "sessions" / f"{pid}.{hashlib.sha256(sock.encode()).hexdigest()}.key"
    try:
        tok = json.loads(path.read_text()).get("peerToken")
    except (OSError, ValueError, AttributeError):
        return None
    return tok if isinstance(tok, str) and re.fullmatch(r"[0-9a-f]{32}", tok) else None


def _peer_pid(conn: socket.socket) -> Optional[int]:
    """The pid of the process on the other end of a connected unix socket, from the kernel."""
    try:
        if sys.platform == "darwin":
            return int(conn.getsockopt(0, 2))     # SOL_LOCAL, LOCAL_PEERPID
        if hasattr(socket, "SO_PEERCRED"):
            pid, _uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                  struct.calcsize("3i")))
            return int(pid)
    except (OSError, struct.error, ValueError):
        return None
    return None


def _process_args(pid: Any) -> str:
    try:
        return subprocess.run(["ps", "-o", "args=", "-p", str(int(pid))], capture_output=True, text=True,
                              timeout=5).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def _recorded_mode(session_id: str) -> Optional[str]:
    path = _transcript(session_id)
    if path is not None:
        for raw in reversed(ccsessions._lines(path, True, 400_000)):
            m = re.search(r'"permissionMode":\s*"([A-Za-z]+)"', raw)
            if m:
                return m.group(1)
    return None


def _default_mode() -> str:
    """The mode a session starts in when nothing on its command line says: the user settings' defaultMode."""
    try:
        got = json.loads((ccsessions._claude_dir() / "settings.json").read_text()).get("permissions", {}).get("defaultMode")
    except (OSError, ValueError, AttributeError):
        got = None
    return got if isinstance(got, str) and got else "default"


def mode_class(session_id: str, pid: Any) -> str:
    """The class of the session's permission mode as the session itself reckons it ("bypass" or "prompting"): the
    message is sent in that class, because a session holds a message sent in the other class for its user."""
    mode = _recorded_mode(session_id)
    args = ""
    if mode is None or mode == "plan":
        args = _process_args(pid)
    bypass_ok = bool(re.search(r"--(?:allow-)?dangerously-skip-permissions\b|--permission-mode[ =]bypassPermissions\b",
                               args))
    if mode is None:
        m = re.search(r"--permission-mode[ =](\w+)", args)
        mode = (m.group(1) if m else "bypassPermissions" if "--dangerously-skip-permissions" in args
                else _default_mode())
    if mode == "bypassPermissions" or (mode == "plan" and bypass_ok):
        return "bypass"
    return "prompting"


class _Receipts:
    """The reply socket: the session's answers about one message (held, refused, dropped, expired)."""

    def __init__(self, directory: str) -> None:
        self.path: Optional[str] = None
        self.lines: List[Dict[str, Any]] = []
        self._srv: Optional[socket.socket] = None
        path = os.path.join(directory, f"{os.getpid()}-{uuid.uuid4().hex[:8]}.sock")
        if len(path.encode()) > _SOCK_PATH_MAX:
            return
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            srv.bind(path)
            os.chmod(path, 0o600)
            srv.listen(8)
        except OSError:
            srv.close()
            return
        srv.settimeout(0.1)
        self._srv, self.path = srv, path
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()   # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                return
            buf = b""
            conn.settimeout(2)
            try:
                while len(buf) < 1 << 20:
                    got = conn.recv(65536)
                    if not got:
                        break
                    buf += got
            except OSError:
                pass
            finally:
                conn.close()
            for raw in buf.decode("utf-8", "replace").splitlines():
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    self.lines.append(obj)

    def status(self, msg_id: str) -> Optional[Dict[str, Any]]:
        for obj in list(self.lines):
            if obj.get("action") == "peer_message_status" and obj.get("orig_msg_id") == msg_id:
                return obj
            if obj.get("action") == "peer_message_status" and msg_id in (obj.get("dropped_msg_ids") or []):
                return obj
        return None

    def close(self) -> None:
        if self._srv is None:
            return
        self._stop.set()
        self._thread.join(1)
        self._srv.close()
        try:
            os.unlink(self.path)   # type: ignore[arg-type]
        except OSError:
            pass


def _recorded(path: Optional[Path], start: int, content: str, msg_id: str) -> str:
    """"taken" when the transcript (from byte `start` on) shows the session took this exact message, else ""."""
    if path is None:
        return ""
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read()
    except OSError:
        return ""
    for raw in data.decode("utf-8", "replace").splitlines():
        if msg_id not in raw and '"queue-operation"' not in raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        if o.get("type") == "queue-operation" and o.get("operation") == "enqueue" and o.get("content") == content:
            return "taken"
        origin = o.get("origin") if isinstance(o.get("origin"), dict) else {}
        if o.get("type") == "user" and origin.get("msg_id") == msg_id:
            return "taken"
    return ""


_ANSWERS = {
    "held": "That session holds the message for its user's approval (it was sent in a different permission mode "
            "than the session is in now), so it has not reached Claude there; it arrives if he approves it there.",
    "refused": "That session refuses cross-session messages (a setting or policy there), so nothing was delivered.",
    "denied": "That session's user declined the message, so nothing was delivered.",
    "expired": "That session let the message expire without taking it, so nothing was delivered.",
}


def hand_off(rec: Dict[str, Any], session_id: str, message: str, mode: str,
             confirm_s: Optional[float] = None) -> Dict[str, Any]:
    """Write the message into the session's socket the way SendMessage does, and confirm it from the session's
    own record. {ok, reason, msg_id?, how, uncertain?}."""
    confirm_s = CONFIRM_WAIT_S if confirm_s is None else confirm_s
    sock = str(rec.get("messagingSocketPath") or "")
    pid = rec.get("pid")
    try:
        st = os.lstat(sock)
    except OSError:
        return {"ok": False, "reason": "That session's message socket is gone (it may have just restarted), so nothing was sent."}
    if not stat.S_ISSOCK(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        return {"ok": False, "reason": "That session's message socket is not a socket of this user's, so nothing was sent."}
    path = _transcript(session_id)
    try:
        start = path.stat().st_size if path is not None else 0
    except OSError:
        start = 0
    receipts = _Receipts(os.path.dirname(sock))
    msg_id = str(uuid.uuid4())
    content = envelope(message, mode, receipts.path)
    token = peer_token(pid, sock)
    data = (_line({"type": "auth", "token": token}) if token else b"") + _line(frame(content, msg_id, receipts.path))
    try:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(CONNECT_TIMEOUT_S)
        try:
            conn.connect(sock)
        except OSError as exc:
            conn.close()
            return {"ok": False, "reason": f"That session's message socket did not answer ({exc.strerror or exc}), so nothing was sent."}
        try:
            other = _peer_pid(conn)
            if other is not None and pid is not None and other != int(pid):
                return {"ok": False, "reason": "The socket at that session's address belongs to another process, so nothing was sent."}
            try:
                conn.sendall(data)
                time.sleep(0.15)               # as the CLI does on macOS: let the line be read before closing
                conn.shutdown(socket.SHUT_WR)
                conn.settimeout(2)
                while conn.recv(4096):
                    pass
            except socket.timeout:
                pass
            except OSError as exc:
                return {"ok": False, "uncertain": True, "msg_id": msg_id,
                        "reason": f"The hand-off was cut off while writing ({exc.strerror or exc}); it may or may not have arrived."}
        finally:
            conn.close()
        deadline = time.time() + confirm_s
        taken_at = None
        while True:
            got = receipts.status(msg_id)
            if got is not None:
                status = str(got.get("status") or "")
                if status == "dropped":
                    why = str(got.get("drop_reason") or got.get("reason") or "rate limit, duplicate or a full queue")
                    return {"ok": False, "msg_id": msg_id, "reason": f"That session dropped the message at its inbox ({why[:120]}), so nothing was delivered."}
                reason = _ANSWERS.get(status, f"That session did not take the message ({status or 'no reason given'}).")
                return {"ok": False, "msg_id": msg_id, "uncertain": status == "held", "status": status, "reason": reason}
            if path is None:                   # a session that had written nothing yet starts its transcript now
                path = _transcript(session_id)
            if taken_at is None and _recorded(path, start, content, msg_id):
                taken_at = time.time()
            if taken_at is not None and time.time() - taken_at >= RECEIPT_GRACE_S:
                return {"ok": True, "msg_id": msg_id, "how": "direct", "reason": OK_REASON}
            if time.time() > deadline:
                return {"ok": False, "uncertain": True, "msg_id": msg_id,
                        "reason": (f"The message was written to that session's socket, but the session had not "
                                   f"recorded it after {int(confirm_s)} seconds; it may or may not have arrived.")}
            time.sleep(0.1)
    finally:
        receipts.close()


def deliver_local(session_id: str, message: str) -> Dict[str, Any]:
    """Deliver into a session on this machine. Never resumes, never starts a session, never runs a model."""
    rec = _live_record(session_id)
    if not rec:
        return {"ok": False, "reason": "That session is not open right now (no running Claude Code process), so nothing was sent."}
    sock = str(rec.get("messagingSocketPath") or "")
    if not sock or not os.path.exists(sock):
        return {"ok": False, "reason": ("That session is running but cannot take messages (it has no message socket: "
                                        "an older Claude Code, the desktop app or a cloud session), so nothing was sent.")}
    try:
        return hand_off(rec, session_id, message, mode_class(session_id, rec.get("pid")))
    except Exception as exc:   # report, never swallow
        return {"ok": False, "uncertain": True,
                "reason": f"The hand-off failed ({type(exc).__name__}); it may or may not have arrived."}


# ---------------------------------------------------------------------------
# the queue between the gateway and the Mac (files on the server)
# ---------------------------------------------------------------------------

def _qdir(name: str) -> Path:
    d = ccsessions.state_dir() / "sendq" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def heartbeat_file() -> Path:
    return ccsessions.state_dir() / "sendq" / "mac.alive"


def mac_connected(now: Optional[float] = None) -> bool:
    try:
        return (now or time.time()) - heartbeat_file().stat().st_mtime < MAC_ALIVE_S
    except OSError:
        return False


def mac_says() -> Dict[str, Any]:
    """What the connected Mac last said about itself with its heartbeat ({} when it is not connected or says nothing)."""
    if not mac_connected():
        return {}
    try:
        data = json.loads(heartbeat_file().read_text() or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def deliver_mac(session_id: str, message: str, wait_s: float = MAC_WAIT_S) -> Dict[str, Any]:
    if not mac_connected():
        return {"ok": False, "reason": "The Mac is not connected right now (asleep, offline or its link is not running), so nothing was sent."}
    rid = uuid.uuid4().hex
    pending = _qdir("pending") / f"{rid}.json"
    _write_json(pending, {"id": rid, "session_id": session_id, "message": message, "queued_at": _now_iso()})
    result = _qdir("results") / f"{rid}.json"
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if result.exists():
            try:
                data = json.loads(result.read_text())
                result.unlink()
                return {"ok": bool(data.get("ok")), "reason": str(data.get("reason") or "")}
            except (OSError, ValueError):
                pass
        time.sleep(0.25)
    try:
        pending.unlink()   # never picked up: withdraw it, so it cannot arrive late
        return {"ok": False, "reason": "The Mac did not pick the message up in time, so it was withdrawn and nothing was sent."}
    except OSError:
        return {"ok": False, "reason": "The Mac took the message but did not confirm delivery in time; it may or may not have arrived."}


# ---------------------------------------------------------------------------
# finding the session the owner named, and the send itself (runs in the gateway)
# ---------------------------------------------------------------------------

def _pool(now: float) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    mac = ccsessions.load_mac(now)
    if mac.get("present"):
        for s in mac.get("sessions", []):
            rows.append({"machine": "Mac", "s": s})
    try:
        for s in ccsessions.snapshot(f"{_SERVER_NAME}", hours=24, turns=2, now=now)["sessions"]:
            rows.append({"machine": f"{_SERVER_NAME}", "s": s})
    except Exception:
        pass
    return [r for r in rows if not r["s"].get("automated")]


def _describe(r: Dict[str, Any]) -> str:
    s = r["s"]
    what = s.get("title") or s.get("latest_ask") or s.get("name") or "untitled"
    return f"[{r['machine']}] {s.get('project') or ''} | {what[:80]} (session={s['id'][:8]})"


def resolve(want: str, machine: str = "all", now: Optional[float] = None) -> Dict[str, Any]:
    """{'row': one live session} or {'error': plain words}. An id prefix wins; otherwise the words
    must pick out exactly one open session by its name, title, latest ask or folder."""
    now = now or time.time()
    want = (want or "").strip().lower()
    if not want:
        return {"error": "Say which session: an id prefix from claude_sessions, or its name or folder."}
    pool = _pool(now)
    if machine in ("mac", f"{_SERVER_NAME}"):
        pool = [r for r in pool if r["machine"].lower() == machine]
    by_id = [r for r in pool if r["s"]["id"].lower().startswith(want)] if re.fullmatch(r"[0-9a-f-]{4,36}", want) else []
    hits = by_id or [r for r in pool if (r["s"].get("name") or "").lower() == want]
    if not hits:
        words = [w for w in re.split(r"\s+", want) if w]
        hits = [r for r in pool if all(w in " ".join(str(r["s"].get(k) or "") for k in
                ("name", "title", "latest_ask", "project", "cwd", "first_ask")).lower() for w in words)]
    if not hits:
        return {"error": f"No session matches '{want}', so nothing was sent."}
    live = [r for r in hits if r["s"].get("process_alive")]
    if not live:
        return {"error": "That session is not open right now (no running Claude Code process), so nothing was sent. "
                         "Matches: " + "; ".join(_describe(r) for r in hits[:4])}
    if len(live) > 1:
        return {"error": "More than one open session matches, so nothing was sent. Call again with session= one of: "
                         + "; ".join(_describe(r) for r in live[:6])}
    return {"row": live[0]}


def _log(entry: Dict[str, Any]) -> None:
    try:
        path = ccsessions.state_dir() / "sends.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def send(args: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """The whole send: resolve, deliver, log. Returns {ok, reason, machine, session, title}."""
    text = str(args.get("message") or "").strip()
    target = str(args.get("session") or "").strip()
    machine = str(args.get("machine") or "all").lower().replace("_", "-")
    base = {"at": _now_iso(), "session_asked": target, "text": text}
    if not text:
        out = {"ok": False, "reason": "There is no message to pass on."}
    elif len(text) > MAX_CHARS:
        out = {"ok": False, "reason": f"The message is longer than {MAX_CHARS} characters; nothing was sent."}
    else:
        found = resolve(target, machine, now)
        if "error" in found:
            out = {"ok": False, "reason": found["error"]}
        else:
            r = found["row"]
            s = r["s"]
            wrapped = wrap(text)
            res = deliver_mac(s["id"], wrapped) if r["machine"] == "Mac" else deliver_local(s["id"], wrapped)
            out = {**res, "machine": r["machine"], "session": s["id"], "title": s.get("title") or s.get("name") or "",
                   "project": s.get("project") or "", "delivered_text": wrapped}
    _log({**base, **{k: v for k, v in out.items() if k != "delivered_text"}, "delivered_text": out.get("delivered_text", "")})
    return out


def report(args: Dict[str, Any]) -> str:
    out = send(args)
    where = f"the {out.get('machine')} session in {out.get('project')}" if out.get("machine") else "the session"
    if out.get("title"):
        where += f" ({out['title'][:80]})"
    if out.get("ok"):
        return f"Delivered to {where}. {out['reason']}"
    return f"Not delivered to {where}. {out['reason']}"


# ---------------------------------------------------------------------------
# serve (the server end of the Mac link) and client (the Mac end)
# ---------------------------------------------------------------------------

def serve() -> int:
    """Run by the Mac over ssh. Hands queued requests down stdout; reads pings and results from stdin."""
    out_lock = threading.Lock()
    stop = threading.Event()
    hb = heartbeat_file()
    hb.parent.mkdir(parents=True, exist_ok=True)

    def reader() -> None:
        for line in sys.stdin:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "ping":
                # What the Mac says about itself is written with each beat, so a copy that says nothing (an older one)
                # leaves nothing of what another said before it.
                try:
                    _write_json(hb, {"control": o.get("control") if isinstance(o.get("control"), dict) else {}})
                except OSError:
                    hb.touch()
            elif o.get("type") == "result" and re.fullmatch(r"[0-9a-f]{32}", str(o.get("id") or "")):
                # The whole answer: a file or Messages request (macfiles.py, macmessages.py) carries its text back too.
                res = {k: v for k, v in o.items() if k not in ("type", "id")}
                res["ok"], res["reason"] = bool(o.get("ok")), str(o.get("reason") or "")
                _write_json(_qdir("results") / f"{o['id']}.json", res)
                try:
                    (_qdir("claimed") / f"{o['id']}.json").unlink()
                except OSError:
                    pass
        stop.set()

    threading.Thread(target=reader, daemon=True).start()
    pending, claimed = _qdir("pending"), _qdir("claimed")
    while not stop.is_set():
        for p in sorted(pending.glob("*.json")):
            dest = claimed / p.name
            try:
                os.replace(p, dest)     # the claim: only one serve can win it
                data = json.loads(dest.read_text())
            except (OSError, ValueError):
                continue
            try:
                with out_lock:
                    sys.stdout.write(json.dumps({"type": "deliver", **data}, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
            except (BrokenPipeError, OSError):
                return 0
        stop.wait(0.3)
    return 0


def _control_known() -> Dict[str, Any]:
    """What this Mac's copy of macctl.py knows (macctl.knows); {} for a copy that cannot say."""
    try:
        try:
            from . import macctl   # type: ignore[attr-defined]
        except ImportError:
            import macctl  # type: ignore[no-redef]
        return dict(macctl.knows())
    except Exception:   # an older copy, or one that does not load: it says nothing
        return {}


def client(host: str = f"{_SERVER_NAME}") -> int:
    """The Mac's side: keep one ssh connection to the server, deliver what arrives, answer each one."""
    remote = "cd ~/blatbot/app && exec python3 inkbox_claude/gate/ccsend.py serve"
    while True:
        try:
            proc = subprocess.Popen(
                ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5",
                 "-o", "ServerAliveCountMax=3", host, remote],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        except OSError as exc:
            print(f"{_now_iso()} ssh failed to start: {exc}", file=sys.stderr, flush=True)
            time.sleep(10)
            continue
        print(f"{_now_iso()} connected", file=sys.stderr, flush=True)
        lock = threading.Lock()
        done = threading.Event()

        def say(obj: Dict[str, Any]) -> None:
            with lock:
                try:
                    proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")   # type: ignore[union-attr]
                    proc.stdin.flush()                                              # type: ignore[union-attr]
                except (BrokenPipeError, OSError, ValueError):
                    done.set()

        def pinger() -> None:
            while not done.is_set():
                say({"type": "ping", "at": _now_iso(), "control": _control_known()})
                done.wait(PING_EVERY_S)

        def handle(req: Dict[str, Any]) -> None:
            if req.get("kind") == "files":
                # A read of the Mac's own files (macfiles.py): read-only, secrets and patient data refused there.
                try:
                    try:
                        from . import macfiles   # type: ignore[attr-defined]
                    except ImportError:
                        import macfiles  # type: ignore[no-redef]
                    res = macfiles.handle(req)
                except Exception as exc:   # report, never swallow
                    res = {"ok": False, "reason": f"The Mac could not read files ({exc})."}
                print(f"{_now_iso()} {req.get('id')} files {req.get('op')} {str((req.get('args') or {}).get('path') or (req.get('args') or {}).get('query') or '')[:60]} "
                      f"ok={res.get('ok')}", file=sys.stderr, flush=True)
                say({"type": "result", "id": req.get("id"), **res})
                return
            if req.get("kind") == "control":
                # A change on this Mac (macctl.py): files, a sandboxed command, opening something in the background.
                # Refused unless this Mac switched it on (control.on). Logged by operation and outcome only.
                try:
                    try:
                        from . import macctl   # type: ignore[attr-defined]
                    except ImportError:
                        import macctl  # type: ignore[no-redef]
                    res = macctl.handle(req)
                except Exception as exc:   # report, never swallow
                    res = {"ok": False, "reason": f"The Mac could not do that ({type(exc).__name__})."}
                print(f"{_now_iso()} {req.get('id')} control {str(req.get('op') or '')[:12]} ok={res.get('ok')}",
                      file=sys.stderr, flush=True)
                say({"type": "result", "id": req.get("id"), **res})
                return
            if req.get("kind") == "work":
                # A Claude session's turns, a file it made, or continuing it (ccwork.py). Logged by operation
                # and outcome only: never a path's contents, a turn or any words.
                try:
                    try:
                        from . import ccwork   # type: ignore[attr-defined]
                    except ImportError:
                        import ccwork  # type: ignore[no-redef]
                    res = ccwork.handle(req)
                except Exception as exc:   # report, never swallow
                    res = {"ok": False, "reason": f"The Mac could not do that ({type(exc).__name__})."}
                print(f"{_now_iso()} {req.get('id')} work {str(req.get('op') or '')[:12]} ok={res.get('ok')}",
                      file=sys.stderr, flush=True)
                say({"type": "result", "id": req.get("id"), **res})
                return
            if req.get("kind") == "apple":
                # Messages on this Mac (macmessages.py): read-only reads, and one send only with confirmed=True.
                # Logged by operation and outcome only: never a chat, a name or any words.
                try:
                    try:
                        from . import macmessages   # type: ignore[attr-defined]
                    except ImportError:
                        import macmessages  # type: ignore[no-redef]
                    res = macmessages.handle(req)
                except Exception as exc:   # report, never swallow
                    res = {"ok": False, "reason": f"The Mac could not reach Messages ({type(exc).__name__})."}
                print(f"{_now_iso()} {req.get('id')} apple {str(req.get('op') or '')[:12]} ok={res.get('ok')}",
                      file=sys.stderr, flush=True)
                say({"type": "result", "id": req.get("id"), **res})
                return
            try:
                res = deliver_local(str(req.get("session_id") or ""), str(req.get("message") or ""))
            except Exception as exc:   # report, never swallow
                res = {"ok": False, "reason": f"The Mac could not deliver it ({exc})."}
            print(f"{_now_iso()} {req.get('id')} {req.get('session_id', '')[:8]} ok={res['ok']} {res['reason']}",
                  file=sys.stderr, flush=True)
            say({"type": "result", "id": req.get("id"), **res})

        threading.Thread(target=pinger, daemon=True).start()
        for line in proc.stdout:   # type: ignore[union-attr]
            try:
                req = json.loads(line)
            except ValueError:
                continue
            if req.get("type") == "deliver":
                threading.Thread(target=handle, args=(req,), daemon=True).start()
        done.set()
        proc.wait()
        print(f"{_now_iso()} disconnected (exit {proc.returncode})", file=sys.stderr, flush=True)
        time.sleep(3)


def _main(argv: List[str]) -> int:
    if len(argv) >= 2 and argv[1] == "serve":
        return serve()
    if len(argv) >= 2 and argv[1] == "client":
        return client(argv[2] if len(argv) > 2 else f"{_SERVER_NAME}")
    if len(argv) >= 4 and argv[1] == "deliver-local":   # for checks: deliver into a session on this machine
        print(json.dumps(deliver_local(argv[2], argv[3])))
        return 0
    print("usage: ccsend.py serve | client [host] | deliver-local SESSION_ID MESSAGE", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
