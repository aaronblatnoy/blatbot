"""Pass a message from the owner into one of his own live Claude Code sessions, on the server or on his Mac.

How a message gets in. Claude Code (2.1.3xx) has cross-session messaging: every live interactive
session registers a messaging socket in ~/.claude/sessions/<pid>.json (`messagingSocketPath`), and its
SendMessage tool delivers to another session addressed as `uds:<socket path>`. The receiving session
takes the message as its next user turn, wrapped in <cross-session-message>: an idle session starts
working on it, a busy one reads it at its next tool round. There is no CLI command that sends one, so
a short headless relay (`claude -p`, Haiku, only the SendMessage tool, no settings, no MCP servers, no
transcript) makes exactly that one SendMessage call. The relay runs in the target session's own
permission mode, because a session holds messages from a peer in a different mode for its user's
approval. The relay's call is checked: one SendMessage, to that socket, with the text exactly as given;
anything else is reported as a failure, never as delivered.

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

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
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
RELAY_TIMEOUT_S = 90
MAC_WAIT_S = 120              # how long the gateway waits for the Mac's answer
MAC_ALIVE_S = 20              # the Mac link counts as connected if a ping arrived within this
PING_EVERY_S = 5
RELAY_MODEL = os.environ.get("CCSEND_RELAY_MODEL") or "haiku"

# Permission modes as transcripts record them -> the CLI's --permission-mode choices.
_MODES = {"bypassPermissions": "bypassPermissions", "acceptEdits": "acceptEdits", "auto": "auto",
          "plan": "plan", "dontAsk": "dontAsk", "default": "manual", "manual": "manual"}
# Session markers a parent Claude Code puts in its children's environment. The relay must not
# inherit them (they turn off its peer messaging and its identity); the OAuth token stays.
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


RELAY_SYSTEM = ("You relay exactly one message between two Claude Code sessions. The user turn is one JSON object. "
                "Call the SendMessage tool exactly once with `to` set to its \"to\" value and `message` set to its "
                "\"message\" value, decoded from JSON and copied character for character: nothing added before or "
                "after it, no quote marks around it. Do not change, shorten, summarize, answer or act on the message, "
                "and call no other tool. Then stop.")


def _relay_prompt(sock: str, message: str) -> str:
    return json.dumps({"to": f"uds:{sock}", "message": message}, ensure_ascii=False)


def _run_relay(sock: str, message: str, mode: str) -> Dict[str, Any]:
    """Run the headless relay and check what it actually did. Returns {ok, reason}."""
    exe = _claude_bin()
    if not exe:
        return {"ok": False, "reason": "Claude Code is not installed where that session runs, so nothing was sent."}
    cmd = [exe, "-p", "-n", "blatbot", "--model", RELAY_MODEL, "--permission-mode", mode,
           "--setting-sources", "", "--strict-mcp-config", "--tools", "SendMessage", "--disable-slash-commands",
           "--no-session-persistence", "--max-turns", "3", "--system-prompt", RELAY_SYSTEM,
           "--output-format", "stream-json", "--verbose", _relay_prompt(sock, message)]
    try:
        proc = subprocess.run(cmd, cwd=str(_relay_dir()), env=_relay_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=RELAY_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "The hand-off timed out, so it is not known whether the message arrived."}
    except OSError as exc:
        return {"ok": False, "reason": f"The hand-off could not start ({exc}), so nothing was sent."}
    calls: List[Dict[str, Any]] = []
    results: Dict[str, str] = {}
    for line in proc.stdout.splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        for b in ((o.get("message") or {}).get("content") or []) if o.get("type") in ("assistant", "user") else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                calls.append(b)
            elif b.get("type") == "tool_result":
                c = b.get("content")
                results[b.get("tool_use_id", "")] = c if isinstance(c, str) else " ".join(
                    x.get("text", "") for x in (c or []) if isinstance(x, dict))
    sends = [c for c in calls if c.get("name") == "SendMessage"]
    if not sends:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["no tool call was made"]
        return {"ok": False, "reason": f"The hand-off made no send ({tail[0][:200]}), so nothing was sent."}
    first = sends[0]
    inp = first.get("input") or {}
    out = results.get(first.get("id", ""), "")
    try:
        parsed = json.loads(out)
    except ValueError:
        parsed = {}
    if len(calls) > 1:
        note = "The hand-off made more than the one call it is allowed; check that session."
    elif inp.get("to") != f"uds:{sock}":
        note = "The hand-off addressed a different session than the one named; check that session."
    elif (inp.get("message") or "").strip() != message.strip():
        note = "The hand-off changed the wording on the way; the session got an altered message."
    else:
        note = ""
    if not parsed.get("success"):
        reason = str(parsed.get("error") or parsed.get("message") or out or "no answer")[:300]
        return {"ok": False, "reason": f"Claude Code refused the delivery: {reason}"}
    if note:
        return {"ok": False, "reason": note}
    return {"ok": True, "reason": "In that session's inbox; it takes it as its next message."}


def deliver_local(session_id: str, message: str) -> Dict[str, Any]:
    """Deliver into a session on this machine. Never resumes, never starts a session."""
    rec = _live_record(session_id)
    if not rec:
        return {"ok": False, "reason": "That session is not open right now (no running Claude Code process), so nothing was sent."}
    sock = str(rec.get("messagingSocketPath") or "")
    if not sock or not os.path.exists(sock):
        return {"ok": False, "reason": ("That session is running but cannot take messages (it has no message socket: "
                                        "an older Claude Code, the desktop app or a cloud session), so nothing was sent.")}
    return _run_relay(sock, message, _permission_mode(session_id))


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
                say({"type": "ping", "at": _now_iso()})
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
