"""`proof_send`: a Claude Code session sends the owner a proof as DATA, through an MCP tool.

2026-12-15. A session sent a proof by running `ssh <server> '~/proof-shots/send.sh <file> "<caption>" ...'`, so every
word of the proof passed through two command lines (the session's shell, then the server's), and an apostrophe came
out as `\\x27`. The cause is that free text was part of a command line at all. This tool server takes the words as
typed fields; nothing a session writes in a field is ever part of a command line:

    pictures    [{"path": "<file on this machine>", "caption": "<its caption>"}, ...]   (several = one deliverable)
    shows       what the pictures show (plain words)
    on_approve  the one action his Approve will do        } exactly one of the two
    live        true when what the pictures show is live  }
    write_name  with on_approve: the write's name its button shows ("Send", "Publish note"); the second button is
                that write refused ("Don't send") (optional; without it the buttons stay Approve / Disapprove)
    name        the deliverable's name (optional)
    fixes       the review id of the earlier proof this one answers (optional)
    dry_run     check everything the real send checks and say what would go; nothing is sent (optional)
    to          where it goes: "me" (his own chat, the default) and, for a code review only, a group chat turned on
                for proofs, when he explicitly asked for this work to be posted there (optional)
    owner_said  his own words asking for the group posting, quoted exactly (needed with a group in `to`)
    approvers   people who may approve in a chat whose rule is "named" (optional)
    workstream  the workstream the work belongs to (optional; a stealth one never leaves his chat)

What the server does with them, on the machine the session runs on:
  1. one ssh with fixed words: make a fresh folder under the server's proof inbox (and see that the server's gateway
     takes a proof as data; when it does not yet, say so, and that the old send.sh way still works);
  2. scp each picture into that folder, under a name made of its position and its own file name's plain characters;
  3. one ssh with fixed words that runs `localproof.py --json -`, the whole proof as ONE JSON object on standard
     input: the captions, `shows`, the action, `fixes` and the sender. The ssh command line holds no text a session
     wrote;
  4. one ssh with fixed words that removes the folder (the gateway keeps its own copies).
The sender is attached here, not typed: how to reach the session (its reach): the session's own id, its name and the
folder it runs in from Claude Code's own record of its sessions (~/.claude/sessions/<pid>.json of the process that
started this server, or CLAUDE_CODE_SESSION_ID), the machine's name, and the agent inside it when Claude Code names
the subagent that called the tool. His review is sent back into that session by that reach (gate/reviewsend.py); a
session that cannot say who it is sends nothing. Its messaging socket is never attached: it changes when the session
restarts, so the gateway looks it up from the session id at delivery time.

Standard library only; it runs as a plain script (`python proofmcp.py`, or `python -m inkbox_claude.proofmcp`).

    PROOF_SSH_HOST        the server, as ssh knows it (default: server)
    PROOF_SSH_OPTS        extra ssh/scp options, e.g. "-i ~/.ssh/key" (split like a shell would)
    PROOF_REMOTE_APP      the gateway's code folder on the server   (default $HOME/blatbot/app)
    PROOF_REMOTE_SOCKET   the gateway's local socket                (default $HOME/blatbot/local.sock)
    PROOF_REMOTE_INBOX    where pictures are put for the send       (default $HOME/proof-shots/inbox)
    PROOF_INBOX_HOST      the name of this machine as the review job knows it (default: the one in
                          ~/.claude/proof-inbox/host, else "Mac" on a Mac, else the short host name)
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SERVER_NAME = "blatbot-proof"
SERVER_VERSION = "1.0.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TOOL = "proof_send"
MAX_PICTURES = 40
SHOWS_MIN = 25                      # the same floor send.sh has: say what it shows and the work it answers
SESSION_NAME_MAX = 80
CWD_MAX = 400
_AGENT_KEYS = ("agentId", "agent_id", "agent", "subagentId", "subagent_id")
_call_meta: Dict[str, Any] = {}     # the `_meta` of the tools/call being answered (who inside the session called it)
FIELD_MAX = 20000

def old_way(host: str) -> str:
    return (f"The old way still works: ssh {host} '~/proof-shots/send.sh <file> \"<caption>\" \"<what it shows>\" "
            "--on-approve \"<what Approve does>\" --write-name \"<its button: Send, Merge>\" (or --live) --session-id <id> --session-host <machine> "
            "--session \"<name>\"' (send.sh's own usage line has the rest).")


DESCRIPTION = (
    "Send the owner a proof of your work: pictures (or clips) with Approve / Disapprove / Comment under them. "
    "Put every word in its field as it is; nothing needs escaping. Several pictures of one change are ONE "
    "deliverable: send them in one call. `shows` says what the pictures show and the work they belong to (it never "
    "quotes his message back). Give exactly one of `on_approve` (the one action his Approve will do, e.g. merge a pull "
    "request and deploy) or `live` true (what the pictures show is already live). Whenever you give `on_approve`, "
    "also give `write_name`: the write it does, as its button should read (a verb first, one to three words, letters "
    "only: Send, Merge, Submit, Publish note); the buttons then read that write and that write refused (Send / "
    "Don't send) instead of Approve / Disapprove. `fixes` is the review id of the "
    "earlier proof this one answers. Your own session is attached by the tool. `dry_run` checks everything and "
    "returns the texts that would go, sending nothing.")

INPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "pictures": {
            "type": "array", "minItems": 1, "maxItems": MAX_PICTURES,
            "description": "The pictures or clips, in order. Each is a file on this machine and its caption.",
            "items": {"type": "object",
                      "properties": {"path": {"type": "string", "description": "A file on this machine (png, jpg, "
                                                                               "webp, gif or mp4)."},
                                     "caption": {"type": "string", "description": "Its caption, exactly as it "
                                                                                  "should read."}},
                      "required": ["path", "caption"], "additionalProperties": False}},
        "shows": {"type": "string", "description": "What the pictures show and the work they belong to, in plain "
                                                   f"words (at least {SHOWS_MIN} characters)."},
        "on_approve": {"type": "string", "description": "The one action his Approve will do, in words."},
        "live": {"type": "boolean", "description": "true when what the pictures show is already live."},
        "write_name": {"type": "string", "description": "With on_approve: the write it does, as its button reads "
                                                        "(a verb first, one to three words, letters only: Send, "
                                                        "Merge, Publish note). Give it whenever you give on_approve."},
        "name": {"type": "string", "description": "The deliverable's name (optional)."},
        "fixes": {"type": "string", "description": "The review id of the earlier proof this one answers (optional)."},
        "dry_run": {"type": "boolean", "description": "Check everything and return what would be sent; send nothing."},
        "to": {"type": "array", "items": {"type": "string"},
               "description": "Where it goes: \"me\" (his own chat; the default). Add a group chat by its name only "
                              "when he explicitly asked for this piece of work to be posted there, and put his words "
                              "in owner_said; never add one on your own judgment. Only a code review (on_approve "
                              "names merging a pull request) may go to a group."},
        "owner_said": {"type": "string", "description": "His own words asking for this work to be posted in the "
                                                        "group, quoted exactly. Needed with a group in `to`; never "
                                                        "shown in the group."},
        "approvers": {"type": "array", "items": {"type": "string"},
                      "description": "People who may approve, for a chat where only named people may (optional)."},
        "workstream": {"type": "string", "description": "The workstream this work belongs to (optional)."},
        "code": {"type": "object", "description": "The code change Approve ships (needed for a group posting): "
                                                  "repo, and pr or commit; branch optional.",
                 "properties": {"repo": {"type": "string"}, "pr": {"type": "string"}, "branch": {"type": "string"},
                                "commit": {"type": "string"}}, "additionalProperties": False},
    },
    "required": ["pictures", "shows"],
    "additionalProperties": False,
}


class ToolError(Exception):
    """A refusal or failure whose words go back to the session as the tool's answer."""


# --- who is sending --------------------------------------------------------------------------------------------

def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))


def machine_name() -> str:
    """This machine's name as the review job on it knows it (the same rule gate/proofinbox.py uses)."""
    raw = (os.environ.get("PROOF_INBOX_HOST") or "").strip()
    if not raw:
        inbox = Path(os.environ.get("PROOF_INBOX_DIR") or (Path.home() / ".claude" / "proof-inbox"))
        try:
            raw = (inbox / "host").read_text().strip()
        except OSError:
            raw = ""
    if not raw:
        import socket
        raw = "Mac" if sys.platform == "darwin" else socket.gethostname().split(".")[0]
    return " ".join(raw.split())[:40]


def _session_records() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    folder = claude_dir() / "sessions"
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            rec = json.loads((folder / name).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("sessionId"):
            out.append(rec)
    return out


def parent_of(pid: int) -> int:
    try:
        text = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                              timeout=5).stdout.strip()
        return int(text)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def identify_session(start_pid: Optional[int] = None) -> Dict[str, str]:
    """The Claude Code session this server runs under: {"session_id", "session", "host"}, or {} when it cannot be
    told. The process that started this server is the session, so its pid names Claude Code's own record
    (~/.claude/sessions/<pid>.json: sessionId, name); up the parent chain a few steps in case a wrapper stands in
    between. CLAUDE_CODE_SESSION_ID, when Claude Code gives it to its tool servers, is the fallback."""
    records = _session_records()
    by_pid = {int(r["pid"]): r for r in records if str(r.get("pid") or "").isdigit()}
    rec: Optional[Dict[str, Any]] = None
    pid = start_pid if start_pid is not None else os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        if pid in by_pid:
            rec = by_pid[pid]
            break
        pid = parent_of(pid)
    sid = str((rec or {}).get("sessionId") or "").strip() or (os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not sid:
        return {}
    if rec is None:
        rec = next((r for r in records if r.get("sessionId") == sid), None)
    out = {"session_id": sid, "host": machine_name()}
    name = " ".join(str((rec or {}).get("name") or "").split())[:SESSION_NAME_MAX]
    if name:
        out["session"] = name
    cwd = str((rec or {}).get("cwd") or "").strip()
    if cwd and len(cwd) <= CWD_MAX:
        out["cwd"] = cwd                # the folder it runs in, from the session's own record
    return out


def calling_agent(meta: Any) -> str:
    """The subagent that called the tool, when Claude Code names it in the call's `_meta` ("" otherwise)."""
    if not isinstance(meta, dict):
        return ""
    for key, val in meta.items():
        leaf = str(key).rsplit("/", 1)[-1]
        if leaf in _AGENT_KEYS and isinstance(val, str) and val.strip():
            return " ".join(val.split())[:SESSION_NAME_MAX]
    return ""


# --- the fields ------------------------------------------------------------------------------------------------

def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ToolError(f"{field} must be text")
    if len(value) > FIELD_MAX:
        raise ToolError(f"{field} is at most {FIELD_MAX} characters")
    return value


def read_fields(args: Any) -> Dict[str, Any]:
    """The tool's arguments, checked. Words are never changed: what comes in goes out as it is."""
    if not isinstance(args, dict):
        raise ToolError("give the fields: pictures, shows, and on_approve or live")
    extra = set(args) - set(INPUT_SCHEMA["properties"])
    if extra:
        raise ToolError("unknown field: " + ", ".join(sorted(extra)))
    pics = args.get("pictures")
    if not isinstance(pics, list) or not pics:
        raise ToolError("pictures is a list of {path, caption}, at least one")
    if len(pics) > MAX_PICTURES:
        raise ToolError(f"one deliverable has at most {MAX_PICTURES} pictures")
    pictures: List[Dict[str, str]] = []
    for n, pic in enumerate(pics, 1):
        if not isinstance(pic, dict) or set(pic) - {"path", "caption"} or "path" not in pic or "caption" not in pic:
            raise ToolError(f"picture {n} is {{path, caption}}")
        path = Path(_text(pic["path"], f"picture {n} path")).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.is_file():
            raise ToolError(f"picture {n}: there is no file at {path}")
        pictures.append({"path": str(path), "caption": _text(pic["caption"], f"picture {n} caption")})
    shows = _text(args.get("shows"), "shows") if "shows" in args else ""
    if len(shows.strip()) < SHOWS_MIN:
        raise ToolError(f"shows: say what the pictures show and the work they answer ({SHOWS_MIN}+ characters)")
    on_approve = _text(args["on_approve"], "on_approve") if args.get("on_approve") not in (None, "") else ""
    live = args.get("live")
    if live is not None and not isinstance(live, bool):
        raise ToolError("live is true or false")
    if bool(on_approve.strip()) == bool(live):
        raise ToolError("give exactly one of on_approve (the one action his Approve will do) or live: true "
                        "(what the pictures show is already live)")
    dry = args.get("dry_run")
    if dry is not None and not isinstance(dry, bool):
        raise ToolError("dry_run is true or false")
    out: Dict[str, Any] = {"pictures": pictures, "shows": shows, "dry_run": bool(dry)}
    if on_approve.strip():
        out["on_approve"] = on_approve
    else:
        out["live"] = True
    for key in ("name", "fixes", "owner_said", "workstream", "write_name"):
        if args.get(key) not in (None, ""):
            out[key] = _text(args[key], key)
    if out.get("write_name") and "live" in out:
        raise ToolError("write_name goes with on_approve; a proof sent as live names no write")
    for key in ("to", "approvers"):
        val = args.get(key)
        if val in (None, []):
            continue
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise ToolError(f"{key} is a list of names")
        out[key] = [_text(x, key) for x in val]
    code = args.get("code")
    if code not in (None, {}):
        if not isinstance(code, dict) or set(code) - {"repo", "pr", "branch", "commit"}:
            raise ToolError("code is {repo, pr, branch, commit}")
        out["code"] = {k: _text(str(v), f"code.{k}") for k, v in code.items() if v not in (None, "")}
    return out


def build_proof(fields: Dict[str, Any], remote_paths: List[str], sender: Dict[str, str]) -> Dict[str, Any]:
    """The whole proof as one object, the shape POST /proof takes (gate/localproof.py)."""
    proof: Dict[str, Any] = {
        "files": [{"path": remote, "caption": pic["caption"]} for pic, remote in zip(fields["pictures"], remote_paths)],
        "about": fields["shows"],
        "from": dict(sender),
    }
    if "on_approve" in fields:
        proof["on_approve"] = fields["on_approve"]
    if fields.get("live"):
        proof["live"] = True
    for key in ("name", "fixes", "to", "owner_said", "approvers", "workstream", "write_name"):
        if key in fields:
            proof[key] = fields[key]
    if fields.get("code"):
        proof["action"] = {"kind": "code", **fields["code"]}
    if fields.get("dry_run"):
        proof["dry_run"] = True
    return proof


# --- the transport: fixed words only ---------------------------------------------------------------------------

_SAFE_REMOTE = re.compile(r"^(?:\$HOME|~)?/[A-Za-z0-9_./+-]*$")
_SAFE_HOST = re.compile(r"^[A-Za-z0-9_.@:-]+$")


def _remote_path(env: str, default: str) -> str:
    raw = (os.environ.get(env) or default).strip()
    if not _SAFE_REMOTE.match(raw) or ".." in raw:
        raise ToolError(f"{env} must be a plain path")
    return "$HOME" + raw[1:] if raw.startswith("~") else raw


def settings() -> Dict[str, str]:
    host = (os.environ.get("PROOF_SSH_HOST") or "server").strip()
    if not _SAFE_HOST.match(host) or host.startswith("-"):
        raise ToolError("PROOF_SSH_HOST must be a host name")
    return {"host": host,
            "app": _remote_path("PROOF_REMOTE_APP", "$HOME/blatbot/app"),
            "socket": _remote_path("PROOF_REMOTE_SOCKET", "$HOME/blatbot/local.sock"),
            "inbox": _remote_path("PROOF_REMOTE_INBOX", "$HOME/proof-shots/inbox")}


def _opts() -> List[str]:
    return shlex.split(os.environ.get("PROOF_SSH_OPTS") or "")


def run_remote(host: str, command: str, stdin: Optional[bytes], timeout: float) -> Tuple[int, bytes, bytes]:
    """One ssh with a fixed command line; `stdin` carries the data."""
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *_opts(), host, command]
    try:
        done = subprocess.run(argv, input=stdin if stdin is not None else b"", capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("the server did not answer in time (ssh timed out); nothing more was done")
    except OSError as exc:
        raise ToolError(f"ssh could not start ({type(exc).__name__})")
    return done.returncode, done.stdout, done.stderr


def run_scp(host: str, local: str, remote: str, timeout: float) -> Tuple[int, bytes]:
    argv = ["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *_opts(), "--", local, f"{host}:{remote}"]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("copying a picture to the server timed out")
    except OSError as exc:
        raise ToolError(f"scp could not start ({type(exc).__name__})")
    return done.returncode, done.stderr


def _tail(raw: bytes) -> str:
    return " ".join(raw.decode("utf-8", "replace").split())[-300:]


def prepare_command(cfg: Dict[str, str], folder: str) -> str:
    """Fixed words: is the gateway's code there, does it take a proof as data, and a fresh folder for the pictures."""
    app, inbox = cfg["app"], cfg["inbox"]
    return (f'APP="{app}"; PY="$APP/inkbox_claude/gate/localproof.py"; D="{inbox}/{folder}"; '
            '[ -f "$PY" ] || { echo NO_APP; exit 0; }; '
            "grep -q -- '\"--json\"' \"$PY\" || { echo NO_JSON_ENTRY; exit 0; }; "
            'mkdir -p -m 700 "$D" || { echo NO_INBOX; exit 0; }; echo "READY $D"')


def send_command(cfg: Dict[str, str]) -> str:
    app, sock = cfg["app"], cfg["socket"]
    return (f'APP="{app}"; exec "$APP/.venv/bin/python" -I "$APP/inkbox_claude/gate/localproof.py" '
            f'--json - --socket "{sock}"')


_FOLDER_ANSWER = re.compile(r"^READY (/[A-Za-z0-9_./+-]+/[0-9a-f]{16})$", re.M)


def remote_name(n: int, path: str) -> str:
    """A file name made of its position and plain characters only: never a character a shell could read."""
    stem, suffix = Path(path).stem, Path(path).suffix.lstrip(".")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")[:40] or "picture"
    suffix = re.sub(r"[^A-Za-z0-9]", "", suffix).lower()[:5]
    return f"{n:02d}-{stem}" + (f".{suffix}" if suffix else "")


def deliver(fields: Dict[str, Any], sender: Dict[str, str]) -> Dict[str, Any]:
    """Copy the pictures over, send the proof as one JSON object, clear the copies. Returns the gateway's answer, or
    {"ok": False, "error": ..., "not_ready": True} when the server's gateway does not take a proof as data yet."""
    cfg = settings()
    host = cfg["host"]
    folder = uuid.uuid4().hex[:16]
    rc, out, err = run_remote(host, prepare_command(cfg, folder), None, 60)
    text = out.decode("utf-8", "replace")
    if rc != 0:
        raise ToolError(f"could not reach the server ({_tail(err) or 'ssh failed'}); nothing was sent")
    if "NO_JSON_ENTRY" in text or "NO_APP" in text:
        return {"ok": False, "not_ready": True,
                "error": "the live gateway does not take a proof as data yet (it comes with the gateway's next "
                         "deploy), so nothing was sent. " + old_way(host)}
    found = _FOLDER_ANSWER.search(text)
    if "NO_INBOX" in text or not found:
        raise ToolError("the server could not make a folder for the pictures; nothing was sent")
    directory = found.group(1)
    try:
        remote_paths: List[str] = []
        for n, pic in enumerate(fields["pictures"], 1):
            remote = f"{directory}/{remote_name(n, pic['path'])}"
            code, serr = run_scp(host, pic["path"], remote, 300)
            if code != 0:
                raise ToolError(f"picture {n} could not be copied to the server ({_tail(serr) or 'scp failed'}); "
                                "nothing was sent")
            remote_paths.append(remote)
        body = json.dumps(build_proof(fields, remote_paths, sender), ensure_ascii=False).encode("utf-8")
        code, sout, serr = run_remote(host, send_command(cfg), body, 600)
    finally:
        try:
            run_remote(host, f'rm -rf -- "{directory}"', None, 60)
        except ToolError:
            pass
    answer = _last_json(sout)
    if answer is None:
        if code != 0 and (b"unrecognized arguments" in serr or b"--json" in serr):
            return {"ok": False, "not_ready": True,
                    "error": "the live gateway does not take a proof as data yet, so nothing was sent. " + old_way(host)}
        raise ToolError(f"the server's answer could not be read (exit {code}: {_tail(serr) or _tail(sout) or 'none'})")
    return answer


def _last_json(raw: bytes) -> Optional[Dict[str, Any]]:
    for line in reversed(raw.decode("utf-8", "replace").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return None


# --- the answer a session reads --------------------------------------------------------------------------------

def render(answer: Dict[str, Any], fields: Dict[str, Any], sender: Dict[str, str]) -> Tuple[str, bool]:
    """(text, is_error) for the session: the review id, or the gateway's refusal in its own words."""
    lines: List[str] = []
    if answer.get("not_ready"):
        return str(answer.get("error") or ""), True
    if not answer.get("ok"):
        lines.append("Not sent. The gateway said: " + str(answer.get("error") or "no reason given"))
        for pic in answer.get("pictures") or []:
            if isinstance(pic, dict) and pic.get("failed"):
                lines.append(f"  picture {pic.get('n')} ({pic.get('file')}): {pic.get('failed')}")
        return "\n".join(lines), True
    if answer.get("dry_run"):
        would = answer.get("would_send") or {}
        lines.append("Dry run: everything checked, nothing was sent or stored. This is what would go.")
        lines.append(f"to: the owner's {would.get('channel')} chat; as: {would.get('kind')}; from: "
                     + json.dumps(would.get("from") or {}, ensure_ascii=False))
        for pic in would.get("pictures") or []:
            mark = f" [FAILED: {pic['failed']}]" if pic.get("failed") else ""
            lines.append(f"picture {pic.get('n')} ({pic.get('file')}): {json.dumps(pic.get('caption'), ensure_ascii=False)}{mark}")
        lines.append("message: " + json.dumps(would.get("text"), ensure_ascii=False))
        lines.append("shows: " + json.dumps(would.get("about"), ensure_ascii=False))
        if would.get("on_approve"):
            lines.append("on approve: " + json.dumps(would.get("on_approve"), ensure_ascii=False))
        if would.get("live"):
            lines.append("live: true")
        if would.get("fixes"):
            lines.append("fixes: " + json.dumps(would.get("fixes"), ensure_ascii=False))
        for dest in would.get("to") or []:
            lines.append("posting: " + json.dumps(dest, ensure_ascii=False))
        if would.get("owner_said"):
            lines.append("his ask for the group posting: " + json.dumps(would["owner_said"], ensure_ascii=False))
        return "\n".join(lines), False
    rid = answer.get("review_id")
    lines.append(f"Sent. Review id: {rid}." if rid else "Sent (no review buttons on this one).")
    if answer.get("message_id"):
        lines.append(f"Telegram message: {answer['message_id']}.")
    lost = [p for p in answer.get("pictures") or [] if isinstance(p, dict) and p.get("failed")]
    for pic in lost:
        lines.append(f"Not sent: picture {pic.get('n')} ({pic.get('file')}): {pic.get('failed')}")
    for post in answer.get("postings") or []:
        if isinstance(post, dict):
            lines.append(f"Also posted in {post.get('to')}." if not post.get("failed")
                         else f"Not posted in {post.get('to')}: {post.get('failed')}")
    if "fixes" in answer:
        lines.append("It answers the earlier proof." if answer["fixes"] else
                     "The review id it answers is not one the gateway knows.")
    if sender.get("session"):
        lines.append(f"From this session ({sender['session']}); his review comes back to it by itself.")
    return "\n".join(lines), bool(lost and len(lost) == len(answer.get("pictures") or []))


def proof_send(args: Any) -> Tuple[str, bool]:
    """The tool: (text, is_error)."""
    try:
        fields = read_fields(args)
        sender = identify_session()
        agent = calling_agent(_call_meta)
        if agent and sender.get("session_id"):
            sender["agent"] = agent
        if not sender.get("session_id") or not sender.get("host"):
            raise ToolError("this session could not be identified (no record of it in Claude Code's session "
                            "folder, no CLAUDE_CODE_SESSION_ID), so his review could not come back to it; nothing "
                            "was sent")
        answer = deliver(fields, sender)
        return render(answer, fields, sender)
    except ToolError as exc:
        return str(exc), True


# --- MCP over stdio (newline-delimited JSON-RPC 2.0) -----------------------------------------------------------

def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(message: Any, call: Optional[Callable[[Any], Tuple[str, bool]]] = None) -> Optional[Dict[str, Any]]:
    """One JSON-RPC message in, the response out (None for a notification)."""
    call = call or proof_send
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "not a JSON-RPC 2.0 message")
    method, msg_id, params = message.get("method"), message.get("id"), message.get("params") or {}
    if method is None:
        return None                       # a response to something we never asked
    if "id" not in message:
        return None                       # a notification (notifications/initialized, cancelled, ...)
    if method == "initialize":
        asked = str((params or {}).get("protocolVersion") or "")
        return _result(msg_id, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[1],
                                "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}})
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": [{"name": TOOL, "description": DESCRIPTION, "inputSchema": INPUT_SCHEMA}]})
    if method == "tools/call":
        if not isinstance(params, dict) or params.get("name") != TOOL:
            return _error(msg_id, -32602, f"unknown tool: {params.get('name') if isinstance(params, dict) else ''}")
        _call_meta.clear()
        _call_meta.update(params.get("_meta") if isinstance(params.get("_meta"), dict) else {})
        try:
            text, is_error = call(params.get("arguments") or {})
        finally:
            _call_meta.clear()
        return _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    return _error(msg_id, -32601, f"method not found: {method}")


def serve(stdin: Any = None, stdout: Any = None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    for raw in iter(stdin.readline, b""):
        raw = raw.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw.decode("utf-8"))
        except ValueError:
            reply: Optional[Dict[str, Any]] = _error(None, -32700, "parse error")
        else:
            reply = handle(message)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            stdout.flush()
    return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    sys.exit(main())
