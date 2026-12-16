"""The owner's reviews of a proof, taken back into the Claude Code session that sent it, on the machine it runs on.

2026-12-15, the owner, about a comment on a proof that never reached the session: "make sure that comments
actually make it back to the session". A proof from a session outside Blatbot was kept open "for its sender"
(gate/proofreview.py), and nothing took it there: the session got it only if it happened to ask. This file is
the machine's half that does. Standard library only: it runs on its own on the machine the sessions run on
(deploy/mac/install_proofinbox.sh), as Claude Code hooks and as one small background job.

Who sent a proof: its origin, carried by the send itself. A session sends a proof by running the proof script
(send.sh / send-video.sh, or localproof.py) in its shell, usually over ssh to the server, so the server cannot see
which session asked. The PreToolUse hook reads the command the way the shell does (quotes, `;`, `&&`, pipes, a
quoted remote command) and refuses any proof send that does not name this session (`--session-id <id>
--session-host <machine> --session "<name>"`, the exact words in its reason), so the gateway stores the origin at
the moment it sends; a subagent's hook carries its parent's session id, so a subagent's proof belongs to the session
that started it. A proof from a session with no origin does not go out.

2026-12-15: reading the origin back from the send's output only after the fact missed five proofs of six: the
shell had run each send in the background, so the tool's output was "running in background" and never the
`True <message id>` line. That claim stays as a second net (a proof sent in the background is followed to its output
file) and as the check that fails loudly: a proof that the gateway had to have named after the send, or could not
name at all, is an error in job.log, and `localproof.py --reviews` shows its origin as missing.

Taking a review in. Each round (every ROUND_S) the job makes one ssh call to the server (`--sync`): its claims
and delivery reports go up, and the decided reviews still waiting for this machine's sessions come back with
the words to give the session (proofreview.pending, delivery_text). Each review becomes one file in that
session's inbox folder (INBOX/<session id>/<review>.json). Whoever renames the file first delivers it, so a
review is given once:

* a busy session: the PostToolUse hook (main thread only; a subagent's tool calls leave it for the parent)
  gives it as added context at its next tool round, the Stop hook keeps the session going with it before it
  stops, and UserPromptSubmit adds it to his next message;
* an idle session: the Stop hook also starts a watcher in the background (Claude Code's asyncRewake: a
  background hook whose exit code 2 wakes the model with what it printed); while the session is idle and a
  review lands, the watcher takes it and wakes the session with it as a new turn. One watcher per session (a
  lock file); it ends when the session does;
* an idle session with no watcher (it went idle before these hooks were installed, or its watcher was
  stopped): after WAKE_AFTER_S the job itself sends the review into the session as a cross-session message
  (the same headless relay as gate/ccsend.py), checked, and retried with a back-off when it fails;
* a session that has ended (no running process for it on this machine): reported undelivered, with why. The
  review stays open, and is taken in if that session is running again later.

His Approve (2026-12-15, the owner: "whenever i click approve and merge and whatever it needs to actually work").
An Approve is given to the session like a comment. Unless the proof was sent as already live, it tells the session
to ship what the proof shows now (merge, push, deploy under its own repo rules) with no second ask and to report it
live; until it does (a later proof sent with --fixes <id>, or acted.sh <id>), the Stop hook keeps the session
from ending its turn (at most OWED_BLOCKS times for one proof). So that the card under the photo names what Approve
does, a PreToolUse hook refuses a proof send that states neither --on-approve "<what Approve ships>" nor --live,
with the reason saying how; the session adds it and sends again.

Each delivery is reported up with how and when (proofreview.mark_delivered), so `localproof.py --reviews` and
Blatbot's own record say whether the session has it. Hooks fail open and fast: any error, a missing folder or a
server that cannot be reached adds nothing and blocks nothing, and no hook makes a network call.

    python proofinbox.py hook pre|post|stop|prompt|watch (the hooks; Claude Code's hook input on stdin)
    python proofinbox.py run                             (the job, forever)
    python proofinbox.py once [--feed FILE] [--out FILE] [--no-relay]   (one round; with a test feed instead
                                                          of the server, and the reports written to a file)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROUND_S = 10                    # how often the job asks the server
ROUND_FAIL_S = 30               # after a failed round
WAKE_AFTER_S = 20               # an idle session's review waits this long for its watcher before the job wakes it
WATCHER_GRACE_S = 60            # ... and this long when a watcher holds the lock (a watcher that did not act)
WAKE_BACKOFF_S = 120            # between failed wakes (times the attempts so far)
WAKE_MAX_TRIES = 6
WATCH_POLL_S = 2.0
WATCH_MAX_S = 12 * 3600         # a watcher ends after this (the next Stop starts another)
KEEP_TAKEN_DAYS = 8
SSH_TIMEOUT_S = 45
_SID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{3,79}")
_KEY = re.compile(r"[0-9a-f]{8}\.\d{1,4}")
_PROOF_CMD = re.compile(r"send(?:-video)?\.sh|localproof")
# A command that sends a proof file (not one that reads, edits or copies the scripts).
_SEND_CMD = re.compile(r"(?:send(?:-video)?\.sh|localproof\.py)\s(?:[^;&|]*\s)?['\"]?[^\s'\"]+\.(?:png|jpe?g|webp|gif|mp4|pdf)\b",
                       re.I)
_STATED = re.compile(r"--on-approve\b|--live\b")
_MEDIA = re.compile(r"\.(?:png|jpe?g|webp|gif|mp4|pdf)$", re.I)
_SCRIPT = re.compile(r"(?:^|/)(?:send(?:-video)?\.sh|localproof\.py)$")
_BACKGROUND = re.compile(r"Output is being written to: (\S+?\.output)")
SEND_WAIT_S = 30 * 60           # how long a proof sent in the background is waited for before it is given up
_FIXES = re.compile(r"--fixes[=\s]+['\"]?([0-9a-f]{8})")
_ACTED = re.compile(r"(?:acted\.sh|--acted)[=\s]+['\"]?([0-9a-f]{8})")
OWED_BLOCKS = 3                 # a Stop is held at most this many times for one approved proof not acted on
_SENT_LINE = re.compile(r"(?m)^True (\d{1,20})\b")
EVENTS = {"post": "PostToolUse", "prompt": "UserPromptSubmit", "stop": "Stop"}
STATE_IT = ("Say what his Approve will do with this proof, so the card under it names it: add "
            "--on-approve \"<exactly what Approve ships: e.g. merge PR #12 and deploy>\" when the work is not live yet, "
            "or --live when what it shows is already live (send.sh / send-video.sh take both before the file).")
AT_REST = ("idle", "waiting")   # no turn running ("waiting": its turn ended with background work still going)


def inbox_dir() -> Path:
    return Path(os.environ.get("PROOF_INBOX_DIR") or (Path.home() / ".claude" / "proof-inbox"))


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))


def host() -> str:
    raw = (os.environ.get("PROOF_INBOX_HOST") or "").strip()
    if not raw:
        try:
            raw = (inbox_dir() / "host").read_text().strip()
        except OSError:
            raw = ""
    if not raw:
        import socket
        raw = "Mac" if sys.platform == "darwin" else socket.gethostname().split(".")[0]
    return " ".join(raw.split())[:40]


def _append(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def registry() -> Dict[str, Dict[str, Any]]:
    """The sessions running on this machine now, by session id (Claude Code's own ~/.claude/sessions/<pid>.json)."""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        names = os.listdir(claude_dir() / "sessions")
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            rec = json.loads((claude_dir() / "sessions" / name).read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not rec.get("sessionId") or not _alive(rec.get("pid")):
            continue
        old = out.get(rec["sessionId"])
        if old is None or float(rec.get("updatedAt") or 0) > float(old.get("updatedAt") or 0):
            out[str(rec["sessionId"])] = rec
    return out


# --- the hooks --------------------------------------------------------------------------------------

def take(sid: str, how: str) -> str:
    """Every review waiting in this session's inbox, taken (renamed, so never twice) and reported delivered."""
    folder = inbox_dir() / sid
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return ""
    texts = []
    for name in names:
        if not name.endswith(".json"):
            continue
        src = folder / name
        dst = folder / (name[:-5] + ".taken")
        try:
            os.rename(src, dst)
        except OSError:
            continue                      # someone else took it
        try:
            entry = json.loads(dst.read_text())
        except (OSError, ValueError):
            continue
        texts.append(str(entry.get("text") or ""))
        if entry.get("owed"):
            _owe(sid, entry)
        _append(inbox_dir() / "acks.jsonl", {"id": entry.get("id"), "n": entry.get("n"), "state": "delivered",
                                            "how": how, "at": time.time(), "to": {"session_id": sid}})
    texts = [t for t in texts if t]
    if not texts:
        return ""
    return "\n\n".join(["[Proof review, taken in automatically from the proof's review buttons]"] + texts)


def _owe(sid: str, entry: Dict[str, Any]) -> None:
    """An Approve this session was given and has to act on: kept until it reports it done."""
    path = inbox_dir() / sid / f"{entry.get('id')}.{int(entry.get('n') or 0)}.owed"
    if not path.exists():
        path.write_text(json.dumps({"id": entry.get("id"), "n": entry.get("n"), "caption": entry.get("caption") or "",
                                    "at": time.time(), "blocks": 0}, ensure_ascii=False))


def _owed(sid: str) -> List[Path]:
    return sorted((inbox_dir() / sid) / n for n in _names(inbox_dir() / sid) if n.endswith(".owed"))


def _settle_owed(sid: str, review_id: str) -> None:
    for path in _owed(sid):
        if path.name.startswith(review_id + "."):
            try:
                path.unlink()
            except OSError:
                pass


def _reported(data: Dict[str, Any], sid: str) -> None:
    """A later proof with --fixes <id>, or acted.sh <id>, that went through: that Approve is acted on."""
    if data.get("tool_name") != "Bash":
        return
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    resp = data.get("tool_response")
    out = str(resp.get("stdout") or "") if isinstance(resp, dict) else str(resp or "")
    ids = _FIXES.findall(cmd) if _SENT_LINE.search(out) else []
    if _ACTED.search(cmd) and '"ok": true' in out:
        ids += _ACTED.findall(cmd)
    for rid in ids:
        _settle_owed(sid, rid)


def _held_stop(sid: str) -> str:
    """The reason to keep a session from ending its turn: an approved proof it has not reported acted on."""
    lines = []
    for path in _owed(sid):
        try:
            owe = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if int(owe.get("blocks") or 0) >= OWED_BLOCKS:
            continue
        owe["blocks"] = int(owe.get("blocks") or 0) + 1
        path.write_text(json.dumps(owe, ensure_ascii=False))
        rid = str(owe.get("id") or "")
        lines.append(f"- review {rid}" + (f" (\"{owe['caption']}\")" if owe.get("caption") else "")
                     + f": ship it, then report it live with a proof sent with --fixes {rid}, or acted.sh {rid} "
                       f"\"<what is live>\".")
    if not lines:
        return ""
    return "\n".join(["[Proof review] He approved proofs this session sent, and that work is not reported done yet. "
                      "His Approve is the go-ahead; no second ask:"] + lines)


def proof_sends(cmd: str) -> List[List[str]]:
    """Each proof send in a shell command, as its arguments: `send.sh`, `send-video.sh` or `localproof.py` with a
    picture or clip among them. The command is read the way the shell reads it (quotes, `;`, `&&`, pipes), and a
    quoted remote command (ssh host '...', bash -c '...') is read the same way inside. Reading or copying the scripts
    is not a send."""
    import shlex
    out: List[List[str]] = []

    def walk(text: str, depth: int) -> None:
        try:
            lex = shlex.shlex(text, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            tokens = list(lex)
        except ValueError:
            tokens = text.split()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if depth < 3 and any(c.isspace() for c in tok) and _PROOF_CMD.search(tok):
                walk(tok, depth + 1)
            elif _SCRIPT.search(tok) and _runs(next((t for t in reversed(tokens[:i]) if not t.startswith("-")), "")):
                args = []
                j = i + 1
                while j < len(tokens) and not set(tokens[j]) <= set(";&|()<>"):
                    args.append(tokens[j])
                    j += 1
                if any(_MEDIA.search(a) for a in args) and not any(a in ("--reviews", "--sync", "--acted") for a in args):
                    out.append(args)
                i = j
                continue
            i += 1
    walk(cmd, 0)
    return out


_RUNNERS = ("bash", "sh", "zsh", "exec", "env", "nohup", "time", "command", "sudo")


def _runs(before: str) -> bool:
    """Whether the word before a script name puts it in command position (it runs; `cat send.sh` does not)."""
    if not before or set(before) <= set(";&|()"):
        return True
    base = before.rsplit("/", 1)[-1]
    return base in _RUNNERS or base.startswith("python") or "=" in before


def _flag(args: List[str], name: str) -> List[str]:
    """The values a flag takes in one send's arguments (`--name value` or `--name=value`)."""
    vals = []
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            vals.append(args[i + 1])
        elif a.startswith(name + "="):
            vals.append(a[len(name) + 1:])
    return vals


def origin_args(sid: str) -> str:
    """The exact words a proof from this session carries so its reviews come back to it."""
    rec = registry().get(sid) or {}
    name = " ".join(str(rec.get("name") or "").split())[:80]
    words = f"--session-id {sid} --session-host {host()}"
    return words + (f' --session "{name}"' if name and '"' not in name else "")


def _pre(data: Dict[str, Any], sid: str = "") -> Optional[str]:
    """Before a proof is sent: it carries the session it comes from (its origin, so his review comes back here), and
    says what Approve will do (or that the work is already live). A send without its origin does not go out."""
    if data.get("tool_name") != "Bash":
        return None
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    need = []
    for args in proof_sends(cmd):
        ids = _flag(args, "--session-id")
        hosts = _flag(args, "--session-host")
        if not ids or any(i != sid for i in ids) or not hosts or any(h != host() for h in hosts):
            need.append(f"This proof must carry the session it comes from, so his review comes back to this session: "
                        f"add {origin_args(sid)} before the file (send.sh, send-video.sh and localproof.py all take "
                        f"them), then send it again.")
        if not any(a in ("--on-approve", "--live") or a.startswith("--on-approve=") for a in args):
            need.append(STATE_IT)
    if not need:
        return None
    return " ".join(dict.fromkeys(need))


def _claim(data: Dict[str, Any], sid: str) -> None:
    """After a proof send in a shell: who sent it (this session; for a subagent, the session that started it)."""
    if data.get("tool_name") != "Bash":
        return
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    if not _PROOF_CMD.search(cmd) or not proof_sends(cmd):
        return
    resp = data.get("tool_response")
    out = str(resp.get("stdout") or "") if isinstance(resp, dict) else str(resp or "")
    ids = _SENT_LINE.findall(out)
    later = _BACKGROUND.findall(out) if not ids else []
    if not ids and not later:
        return
    rec = registry().get(sid) or {}
    who = {"session_id": sid, "host": host()}
    if rec.get("name"):
        who["session"] = " ".join(str(rec["name"]).split())[:80]
    if data.get("agent_id"):
        who["agent"] = str(data["agent_id"])[:80]
    for mid in ids:
        _append(inbox_dir() / "claims.jsonl", {"message_id": mid, "from": who, "at": time.time()})
    for path in later:
        # Sent in the background (the shell ran it detached): its `True <id>` line lands in that output file,
        # which the job reads (_resolve_sends).
        _append(inbox_dir() / "sends.jsonl", {"output": path, "from": who, "at": time.time()})


def _watch(sid: str) -> int:
    """The idle session's watcher (Stop, asyncRewake): exit 2 with the review wakes the session with it."""
    import fcntl
    inbox_dir().mkdir(parents=True, exist_ok=True)
    held = open(inbox_dir() / f"{sid}.watch", "a")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0                          # this session already has a watcher
    deadline = time.time() + WATCH_MAX_S
    while time.time() < deadline:
        rec = registry().get(sid)
        if rec is None:
            return 0                      # the session ended
        if rec.get("status") in AT_REST and any(n.endswith(".json") for n in _names(inbox_dir() / sid)):
            text = take(sid, "wake")
            if text:
                sys.stderr.write(text + "\n")
                sys.stderr.flush()
                return 2
        time.sleep(WATCH_POLL_S)
    return 0


def _names(folder: Path) -> List[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


def hook(mode: str) -> int:
    """One hook call. Never raises and never blocks on an error: it adds nothing instead."""
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            return 0
        sid = str(data.get("session_id") or "")
        if not _SID.fullmatch(sid):
            return 0
        if mode == "pre":
            reason = _pre(data, sid)
            if reason:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": reason}}))
            return 0
        if mode == "post":
            try:
                _claim(data, sid)
                _reported(data, sid)
            except Exception:  # noqa: BLE001 -- a claim that fails is a proof with no sender, as before
                pass
        if mode == "watch":
            return _watch(sid)
        if data.get("agent_id") or mode not in EVENTS:
            return 0                      # a subagent's tool round: the review is for the session that started it
        text = take(sid, {"post": "tool round", "prompt": "next message", "stop": "before stopping"}[mode])
        if not text and mode == "stop":
            text = _held_stop(sid)
        if not text:
            return 0
        if mode == "stop":
            print(json.dumps({"decision": "block", "reason": text}))
        else:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": EVENTS[mode], "additionalContext": text}}))
        return 0
    except Exception:  # noqa: BLE001
        return 0


# --- the job ----------------------------------------------------------------------------------------

def _log(line: str) -> None:
    path = inbox_dir() / "job.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            os.replace(path, path.with_suffix(".log.1"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + line + "\n")
    except OSError:
        pass


def _drain(kind: str) -> List[Dict[str, Any]]:
    """The records the hooks appended (claims or acks), moved aside so new ones go to a fresh file. They stay
    in the `.sending` file until the server has taken them (_settle)."""
    live = inbox_dir() / f"{kind}.jsonl"
    sending = inbox_dir() / f"{kind}.sending"
    if live.exists():
        try:
            with open(live, "r", encoding="utf-8") as fh:
                chunk = fh.read()
            os.unlink(live)
            with open(sending, "a", encoding="utf-8") as fh:
                fh.write(chunk)
        except OSError:
            pass
    out = []
    try:
        for line in sending.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except OSError:
        pass
    return out


def _settle() -> None:
    for kind in ("claims", "acks"):
        try:
            os.unlink(inbox_dir() / f"{kind}.sending")
        except OSError:
            pass


def _load_state() -> Dict[str, Any]:
    try:
        state = json.loads((inbox_dir() / "state.json").read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    path = inbox_dir() / "state.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


def _server(payload: Dict[str, Any]) -> Dict[str, Any]:
    """One ssh call to the server's sync script. Returns its answer, or {"ok": False, "error": ...}."""
    target = os.environ.get("PROOF_INBOX_SSH_HOST") or "server"
    remote = os.environ.get("PROOF_INBOX_REMOTE") or "~/proof-shots/reviews-sync.sh"
    ctl = str(inbox_dir() / ".ssh-%C")
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=5",
           "-o", "ControlMaster=auto", "-o", f"ControlPath={ctl}", "-o", "ControlPersist=120", target, remote]
    try:
        proc = subprocess.run(cmd, input=json.dumps(payload), capture_output=True, text=True, timeout=SSH_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"ok": False, "error": f"the server could not be reached ({type(exc).__name__})"}
    for line in reversed(proc.stdout.strip().splitlines()):
        try:
            out = json.loads(line)
        except ValueError:
            continue
        if isinstance(out, dict):
            return out
    tail = (proc.stderr.strip().splitlines() or ["no answer"])[-1][:200]
    return {"ok": False, "error": f"the server's sync did not answer ({tail})"}


def _write_entry(sid: str, review: Dict[str, Any]) -> bool:
    key = f"{review['id']}.{int(review['n'])}"
    folder = inbox_dir() / sid
    if (folder / f"{key}.json").exists() or (folder / f"{key}.taken").exists() or (folder / f"{key}.waking").exists():
        return False
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{key}.tmp"
    tmp.write_text(json.dumps({"id": review["id"], "n": int(review["n"]), "text": review.get("text") or "",
                               "owed": bool(review.get("owed")), "caption": review.get("caption") or "",
                               "session_id": sid, "written_at": time.time()}, ensure_ascii=False))
    os.replace(tmp, folder / f"{key}.json")
    return True


def _watcher_alive(sid: str) -> bool:
    import fcntl
    path = inbox_dir() / f"{sid}.watch"
    if not path.exists():
        return False
    try:
        with open(path, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def _relay(sid: str, text: str) -> Dict[str, Any]:
    """Wake an idle session with the review as a cross-session message (gate/ccsend.py's checked relay)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import ccsend  # type: ignore
    except ImportError:
        try:
            from . import ccsend  # type: ignore
        except ImportError:
            return {"ok": False, "reason": "the relay is not installed beside this job"}
    return ccsend.deliver_local(sid, text)


def _wake_idle(reg: Dict[str, Dict[str, Any]], state: Dict[str, Any], relay: bool, report: List[Dict[str, Any]]) -> None:
    """An idle session whose review nobody took: wake it with a cross-session message."""
    wakes = state.setdefault("wakes", {})
    now = time.time()
    for folder in _dirs():
        sid = folder.name
        rec = reg.get(sid)
        if rec is None or rec.get("status") not in AT_REST:
            continue
        for name in sorted(_names(folder)):
            if not name.endswith(".json") or not _KEY.fullmatch(name[:-5]):
                continue
            key = name[:-5]
            path = folder / name
            try:
                entry = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            age = now - float(entry.get("written_at") or now)
            if age < (WATCHER_GRACE_S if _watcher_alive(sid) else WAKE_AFTER_S):
                continue
            tries = wakes.get(key) or {}
            if int(tries.get("n") or 0) >= WAKE_MAX_TRIES or now < float(tries.get("next") or 0):
                continue
            waking = folder / f"{key}.waking"
            try:
                os.rename(path, waking)
            except OSError:
                continue                  # a hook took it meanwhile
            if not relay:
                _log(f"wake {key}: dry run, would send it to the idle session")
                os.rename(waking, path)
                report.append({"id": entry.get("id"), "n": entry.get("n"), "dry_wake": sid})
                continue
            out = _relay(sid, str(entry.get("text") or ""))
            if out.get("ok"):
                os.rename(waking, folder / f"{key}.taken")
                wakes.pop(key, None)
                _append(inbox_dir() / "acks.jsonl", {"id": entry.get("id"), "n": entry.get("n"), "state": "delivered",
                                                    "how": "message", "at": time.time(), "to": {"session_id": sid}})
                _log(f"wake {key}: delivered as a message")
            else:
                os.rename(waking, path)
                n = int(tries.get("n") or 0) + 1
                wakes[key] = {"n": n, "next": now + WAKE_BACKOFF_S * n}
                _log(f"wake {key}: failed ({str(out.get('reason') or '')[:160]}); try {n} of {WAKE_MAX_TRIES}")


def _dirs() -> List[Path]:
    try:
        return [p for p in inbox_dir().iterdir() if p.is_dir() and _SID.fullmatch(p.name)]
    except OSError:
        return []


def _tidy() -> None:
    cutoff = time.time() - KEEP_TAKEN_DAYS * 86400
    for folder in _dirs():
        for name in _names(folder):
            path = folder / name
            try:
                if name.endswith((".taken", ".tmp")) and path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
        try:
            folder.rmdir()                # only when empty
        except OSError:
            pass


def _resolve_sends() -> None:
    """Proofs sent in the background: once their output file has the `True <id>` line, that is a claim."""
    work = inbox_dir() / "sends.work"
    records = _drain_to(inbox_dir() / "sends.jsonl", work)
    keep = []
    for rec in records:
        try:
            text = Path(str(rec.get("output") or "")).read_text(errors="replace")
        except OSError:
            text = ""
        ids = _SENT_LINE.findall(text)
        for mid in ids:
            _append(inbox_dir() / "claims.jsonl", {"message_id": mid, "from": rec.get("from") or {}, "at": time.time()})
        if ids:
            continue
        if "[exited with code" in text or re.search(r"(?m)^False None", text):
            continue                      # it ended without a proof going out
        if time.time() - float(rec.get("at") or 0) < SEND_WAIT_S:
            keep.append(rec)
        else:
            _log(f"error: a proof sent in the background never showed its message id ({rec.get('output')})")
    tmp = work.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep))
    os.replace(tmp, work)


def _drain_to(live: Path, work: Path) -> List[Dict[str, Any]]:
    if live.exists():
        try:
            with open(live, "r", encoding="utf-8") as fh:
                chunk = fh.read()
            os.unlink(live)
            with open(work, "a", encoding="utf-8") as fh:
                fh.write(chunk)
        except OSError:
            pass
    out = []
    try:
        for line in work.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except OSError:
        pass
    return out


def _check_origins(claimed: Any) -> List[str]:
    """Fail loudly: a proof that went out from this machine with no origin is an error in the log."""
    errors = []
    for c in claimed if isinstance(claimed, list) else []:
        if not isinstance(c, dict):
            continue
        mid = c.get("message_id")
        if c.get("ok") and c.get("changed"):
            errors.append(f"error: proof message {mid} (review {c.get('id')}) went out with no origin; "
                          f"its session was named only after the send")
        elif not c.get("ok") and "another session" not in str(c.get("error") or "") \
                and "Blatbot run" not in str(c.get("error") or ""):
            errors.append(f"error: proof message {mid} went out from this machine and its origin is not "
                          f"recorded ({c.get('error')})")
    for line in errors:
        _log(line)
    return errors


def cycle(*, feed: Optional[Path] = None, out: Optional[Path] = None, relay: bool = True) -> Dict[str, Any]:
    """One round: claims and reports up, waiting reviews down into the sessions' inboxes, idle sessions woken."""
    inbox_dir().mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(inbox_dir(), 0o700)
    except OSError:
        pass
    state = _load_state()
    me = host()
    try:
        _resolve_sends()
    except Exception as exc:  # noqa: BLE001
        _log(f"error: background sends could not be read ({type(exc).__name__})")
    payload = {"host": me, "claims": _drain("claims"), "deliveries": _drain("acks")}
    if feed is not None:
        try:
            answer = json.loads(Path(feed).read_text())
        except (OSError, ValueError) as exc:
            answer = {"ok": False, "error": f"the test feed could not be read ({type(exc).__name__})"}
        answer.setdefault("ok", True)
        if out is not None:
            _append(Path(out), {"sent": payload})
    else:
        answer = _server(payload)
    if answer.get("ok"):
        _settle()
        _check_origins(answer.get("claimed"))
    else:
        _log(f"round: {str(answer.get('error') or 'no answer')[:200]}")
    reg = registry()
    report: List[Dict[str, Any]] = []
    gone = state.setdefault("gone", {})
    for review in answer.get("pending") or [] if answer.get("ok") else []:
        try:
            sid = str(review.get("session_id") or "")
            key = f"{review['id']}.{int(review['n'])}"
        except (KeyError, TypeError, ValueError):
            continue
        if not _SID.fullmatch(sid) or not _KEY.fullmatch(key) or (review.get("host") and review["host"] != me):
            continue
        taken = inbox_dir() / sid / f"{key}.taken"
        if taken.exists():
            # Delivered here, but the server has not recorded it yet (a report lost on the way): report it again.
            if time.time() - taken.stat().st_mtime > ROUND_S * 3:
                _append(inbox_dir() / "acks.jsonl", {"id": review["id"], "n": int(review["n"]), "state": "delivered",
                                                    "how": "again", "at": taken.stat().st_mtime,
                                                    "to": {"session_id": sid}})
            continue
        if sid not in reg:
            if (review.get("delivery") or {}).get("state") != "undelivered" and key not in gone:
                reason = f"the session has ended (no running Claude Code process for it on {me})"
                _append(inbox_dir() / "acks.jsonl", {"id": review["id"], "n": int(review["n"]), "state": "undelivered",
                                                    "reason": reason, "at": time.time(), "to": {"session_id": sid}})
                gone[key] = time.time()
                report.append({"id": review["id"], "n": int(review["n"]), "undelivered": sid})
                _log(f"review {key}: undelivered, the session has ended")
            continue
        gone.pop(key, None)
        if _write_entry(sid, review):
            report.append({"id": review["id"], "n": int(review["n"]), "inbox": sid,
                           "status": reg[sid].get("status") or ""})
            _log(f"review {key}: into the inbox of a {reg[sid].get('status') or 'running'} session")
    if answer.get("ok") and isinstance(answer.get("owed"), list):
        # An approved proof the server no longer lists as owed was acted on (or is too old): the Stop check lets go.
        still = {(str(o.get("session_id")), f"{o.get('id')}.{o.get('n')}") for o in answer["owed"] if isinstance(o, dict)}
        for folder in _dirs():
            for path in _owed(folder.name):
                if (folder.name, path.name[:-5]) not in still:
                    try:
                        path.unlink()
                    except OSError:
                        pass
    _wake_idle(reg, state, relay, report)
    _tidy()
    keep = time.time() - KEEP_TAKEN_DAYS * 86400
    state["gone"] = {k: v for k, v in gone.items() if float(v or 0) > keep}
    state["wakes"] = {k: v for k, v in (state.get("wakes") or {}).items()
                      if float((v or {}).get("next") or 0) > keep}
    _save_state(state)
    if feed is not None and out is not None:
        # In a dry run the reports this round made are shown at once, as the next round would send them.
        _append(Path(out), {"reports": _drain("acks"), "claims": _drain("claims"), "local": report})
        _settle()
    return {"ok": bool(answer.get("ok")), "local": report, "error": answer.get("error") or ""}


def run() -> int:
    _log("job started")
    while True:
        try:
            ok = cycle().get("ok")
        except Exception as exc:  # noqa: BLE001 -- the job keeps going; launchd restarts it if it dies anyway
            _log(f"round failed: {type(exc).__name__}: {str(exc)[:200]}")
            ok = False
        time.sleep(ROUND_S if ok else ROUND_FAIL_S)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 2 and argv[0] == "hook":
        return hook(argv[1])
    import argparse
    parser = argparse.ArgumentParser(description="Take the owner's proof reviews into the sessions that sent the proofs.")
    parser.add_argument("what", choices=("run", "once"))
    parser.add_argument("--feed", default="", help="once: a test feed (the server's answer) instead of the server")
    parser.add_argument("--out", default="", help="once with --feed: where the reports this round makes are written")
    parser.add_argument("--no-relay", action="store_true", help="once: say which idle session would be woken, wake none")
    args = parser.parse_args(argv)
    if args.what == "run":
        return run()
    print(json.dumps(cycle(feed=Path(args.feed) if args.feed else None, out=Path(args.out) if args.out else None,
                           relay=not args.no_relay), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
