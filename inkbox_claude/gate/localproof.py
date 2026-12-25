"""Proof from a local build tool, sent THROUGH the gateway so it is kept in the Outbox.

2026-12-12: build workers posted two screenshots and a clip to the owner with the bot's token,
straight to Telegram's sendPhoto / sendVideo. The gateway never saw them, so nothing that read his
next message knew they existed (gate/sentcontext.py). Everything the bot's
account sends goes through the gateway now: a local tool hands the gateway a file, a caption and an
`about` line (what it shows and what work it belongs to), and the gateway sends it the way its own
proof path does (gate/proof.py: one photo or clip with its caption) and keeps the row.

How a local tool reaches it. The same way the console link does (CONSOLE_LINK_SOCKET): a Unix socket
the gateway opens with mode 600, so only the bot's own user on this machine can connect. Loopback TCP is
never used: the public tunnel arrives on 127.0.0.1, so a "loopback only" HTTP route would be reachable
from outside. No secret is added. The socket serves two routes (POST /proof, POST /reviews) on an app of its
own; the public app has no such route. A request that did not arrive on the socket is refused (404).

Where it goes. The owner's own private chat (Telegram, or his iMessage chat when he has no Telegram chat
with the bot), always first. A code review may also go to the group chats `to` names (2026-12-15), only when
each is turned on for proofs in the private allow-list, the proof carries his own words asking for it
(`owner_said`) and its work is not in a stealth workstream (gate/proofdest.py). Any other destination field
is refused.

    "to": ["me", "<chat name>"], "owner_said": "<his words>", "approvers": ["<name>"], "workstream": "<name>"

    socket   GATE_LOCAL_SOCKET, default $INKBOX_CLAUDE_HOME/local.sock ("off" turns it off)
    request  POST /proof  {"path": "/abs/file", "caption": "...", "about": "...", "kind": "photo|clip|file",
                           "tick": {"deliverable": "<title start>", "box": "<box start>"},
                           "on_approve": "<the one action his Approve consents to>"
                                         | {"action": "<words>", "call": {"tool": "<exact tool>", "args": {...}}},
                           "write_name": "<the first button's name for that action: a verb first, one to three
                                          words, letters only (Send, Publish note); its second is Don't ...>",
                           "from": {"request_id": 12} | {"task_id": 7}
                                   | {"session": "<session name>", "session_id": "<id>", "host": "<machine>"},
                           "fixes": "<review id of an earlier proof this one answers>"}
                           (everything after kind is optional; tick and on_approve do not go together)
    request  POST /proof  {"files": [{"path", "caption", "kind"}, ...], "name": "<the deliverable>", "about", ...}
                           several pictures or clips of ONE deliverable: one review item, an album, then one
                           message with the name and the one row of buttons (send_many); one file goes as above
    answer   {"ok": true, "message_id": "6690", "outbox_id": 1193} or {"ok": false, "error": "..."}
    request  POST /proof  with "dry_run": true   (2026-12-15) every check the real send makes (origin, the action,
                           the files, the owner's chat), then the exact texts it WOULD send and the request as it
                           arrived ("received"); nothing is sent, kept or stored
                           {"ok": true, "dry_run": true, "sent": false, "would_send": {...}, "received": {...}}
    request  POST /capabilities {}   {"ok": true, "json_entry": true, "dry_run": true}: what this running gateway
                           knows. A validate-only request is never posted to a gateway that does not answer it
                           (one that does not know "dry_run" would send the proof for real).
    request  POST /reviews {"session": "<name or session id>"}   every proof that carries the buttons (only
                           that sender's with a session), newest first, with their state, his comments, where
                           each of his reviews went and, for a session's proof, whether it reached the session
    request  POST /acted   {"id": "<review id>", "note": "..."}: the session did what his Approve asked
    request  POST /permission {"op": "ask|poll|close", ...}: a permission prompt on the owner's machine, its text
                           with Yes and No, and his answer (gate/permprompt.py)
    request  POST /sync    {"host": "<machine>", "claims": [{"message_id", "from": {"session_id", "session",
                           "host", "agent"}}], "deliveries": [{"id", "n", "state": "delivered|undelivered",
                           "to", "how", "reason", "at"}]}: a machine's review job (gate/proofinbox.py) names
                           the session that sent each proof, reports where each review went, and gets back
                           the reviews still waiting for its sessions (gate/proofreview.py)

Every photo or clip proof on Telegram goes with Approve, Disapprove and Comment under it; when Approve does one
specific write the first two are named by it (Send / Don't send, Merge / Don't merge, Tick / Don't tick, or the
`write_name` its sender stated: proofreview.labels), and the line under the caption names that button. Each tap goes on
the follow-up queue and from there into the event inbox (gate/proofreview.py). With a `tick` Approve ticks
that box of that deliverable in the checklist bot as the owner's own account; with an `on_approve` action
Approve is consent to that one action (named on the photo under the caption); with neither it only marks
the proof approved. A proof from a Blatbot request or task (`from`) gets his change or the approved action as
a new request of his on that task; a proof from outside Blatbot stays open for its sender, shown by
`--reviews`, and when it names that session's id and machine the machine's own job takes each review into the
session by itself (gate/proofinbox.py). A Blatbot code run gets its request in GATE_PROOF_REQUEST, which the
client sends as `from`; a Claude Code session's shell has CLAUDE_CODE_SESSION_ID, which the client sends as
`from` when nothing else is named.

From a shell (the replacement proof scripts call this):

    python localproof.py <file> "<caption>" [--about "<what it shows, and the work it belongs to>"] [--kind clip]
                         [--deliverable "<title start>" --box "<box start>"] [--on-approve "<action>"]
                         [--write-name "<the button's verb: Send, Publish note>"]
                         [--request N | --task N | --session "<name>"] [--fixes <review id>]
                         [--more <file2> "<caption2>" ...] [--name "<deliverable>"]
    python localproof.py --json - [--dry-run] [--socket PATH] < {the whole proof as one JSON object}
                         the proof as DATA (2026-12-15): the same object POST /proof takes, read from standard input
                         (or a file), so no word of it is ever part of a command line. Prints the answer as one JSON
                         line. --dry-run (or "dry_run": true in the object) validates and sends nothing.
    python localproof.py --reviews [--session "<name or session id>"]
    python localproof.py --sync [--host "<machine>"] < {"claims": [...], "deliveries": [...]}
    python localproof.py --acted <review id> [--note "<what is live now>"]   (his Approve on it is acted on)

A proof of work that is not live yet says what Approve will do (`--on-approve "<merge PR #12 and deploy>"`);
one whose work is already live says so (`--live`). His Approve on a session's proof that is not live is work the
session owes: it ships it and reports it done (a later proof with `--fixes <id>`, or `--acted <id>`).

The client half (send_local, main) is standard library only, so the file runs on its own as a script.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import uuid
from http.client import HTTPConnection
from pathlib import Path
from typing import Any, Dict, List, Optional

SOCKET_ENV = "GATE_LOCAL_SOCKET"
REQUEST_ENV = "GATE_PROOF_REQUEST"     # set by Blatbot for its own code runs: the request a proof belongs to
TASK_ENV = "GATE_PROOF_TASK"
SESSION_ENV = "GATE_PROOF_SESSION"     # a session outside Blatbot may name itself here
SESSION_ID_ENV = "CLAUDE_CODE_SESSION_ID"   # set by Claude Code in its sessions' shells
HOST_ENV = "GATE_PROOF_HOST"           # the machine a session runs on (default: this machine's short name)
ROUTE = "/proof"
REVIEWS_ROUTE = "/reviews"
SYNC_ROUTE = "/sync"
ACTED_ROUTE = "/acted"
CAPABILITIES_ROUTE = "/capabilities"
SYNC_MAX = 256 * 1024
JSON_MAX = 2 * 1024 * 1024           # the whole proof as one JSON object (an email body is at most 20000 characters)
OWNER = "owner"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
VIDEO_SUFFIXES = (".mp4",)
FILE_MAX = 10 * 1024 * 1024          # Telegram's document cap as the gateway sends it
KINDS = ("photo", "clip", "file")


class Refused(ValueError):
    """A request this route will not carry out (the reason is safe to show the caller)."""


def socket_path() -> str:
    """Where the socket is, or "" when it is off."""
    raw = (os.getenv(SOCKET_ENV) or "").strip()
    if raw.lower() in ("0", "off", "false", "no"):
        return ""
    if raw:
        return raw
    home = os.getenv("INKBOX_CLAUDE_HOME") or str(Path.home() / ".inkbox-claude")
    return str(Path(home) / "local.sock")


# --- the client (standard library only) ----------------------------------------------------------

class _UnixHTTP(HTTPConnection):
    def __init__(self, path: str, timeout: float = 120.0):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def sender_from_env() -> Dict[str, Any]:
    """Who is sending, from the environment Blatbot gives its own runs (or a session names itself with)."""
    out: Dict[str, Any] = {}
    for key, env in (("request_id", REQUEST_ENV), ("task_id", TASK_ENV), ("session", SESSION_ENV)):
        raw = (os.getenv(env) or "").strip()
        if raw:
            out[key] = raw
    sid = (os.getenv(SESSION_ID_ENV) or "").strip()
    if sid and not out.get("request_id") and not out.get("task_id"):
        out["session_id"] = sid
        out["host"] = (os.getenv(HOST_ENV) or "").strip() or socket.gethostname().split(".")[0]
    return out


def send_local(path: str, caption: str, *, about: str = "", kind: str = "", tick: Optional[Dict[str, str]] = None,
               on_approve: str = "", sender: Optional[Dict[str, Any]] = None, fixes: str = "",
               sock: Optional[str] = None, timeout: float = 120.0, live: bool = False,
               action: Optional[Dict[str, Any]] = None, ask: Optional[Dict[str, Any]] = None,
               dry_run: bool = False, write_name: str = "") -> Dict[str, Any]:
    """Ask the running gateway to send one proof file to the owner. Never raises: the answer says.
    With dry_run it only validates and says what it would send."""
    payload: Dict[str, Any] = {"path": str(Path(path).expanduser().resolve()), "caption": caption or "",
                               "about": about or "", "kind": kind or ""}
    if tick:
        payload["tick"] = dict(tick)
    if on_approve:
        payload["on_approve"] = on_approve
    if write_name:
        payload["write_name"] = write_name
    sender = sender if sender is not None else sender_from_env()
    if sender:
        payload["from"] = dict(sender)
    if fixes:
        payload["fixes"] = fixes
    if live:
        payload["live"] = True
    if dry_run:
        payload["dry_run"] = True
    _fields(payload, action, ask)
    return post_proof(payload, sock, timeout)


def _fields(payload: Dict[str, Any], action: Optional[Dict[str, Any]], ask: Optional[Dict[str, Any]]) -> None:
    if action:
        payload["action"] = dict(action)
    if ask:
        payload["ask"] = dict(ask)


def send_local_many(files: List[Dict[str, str]], *, name: str = "", about: str = "", tick: Optional[Dict[str, str]] = None,
                    on_approve: str = "", sender: Optional[Dict[str, Any]] = None, fixes: str = "",
                    sock: Optional[str] = None, timeout: float = 300.0, live: bool = False,
                    action: Optional[Dict[str, Any]] = None, ask: Optional[Dict[str, Any]] = None,
                    dry_run: bool = False, write_name: str = "") -> Dict[str, Any]:
    """Ask the gateway to send several pictures or clips of one deliverable as one review item: the pictures in
    order, each with its caption, then one message with the deliverable's name and the one Approve / Disapprove /
    Comment row. One file is sent exactly as send_local sends it. Never raises: the answer says."""
    files = [dict(f) for f in files or []]
    if len(files) == 1:
        one = files[0]
        return send_local(one.get("path", ""), one.get("caption", ""), about=about, kind=one.get("kind", ""),
                          tick=tick, on_approve=on_approve, sender=sender, fixes=fixes, sock=sock, timeout=timeout,
                          live=live, action=action, ask=ask, dry_run=dry_run, write_name=write_name)
    payload: Dict[str, Any] = {
        "files": [{"path": str(Path(f.get("path") or "").expanduser().resolve()) if f.get("path") else "",
                   "caption": f.get("caption") or "", "kind": f.get("kind") or ""} for f in files],
        "name": name or "", "about": about or ""}
    if tick:
        payload["tick"] = dict(tick)
    if on_approve:
        payload["on_approve"] = on_approve
    if write_name:
        payload["write_name"] = write_name
    sender = sender if sender is not None else sender_from_env()
    if sender:
        payload["from"] = dict(sender)
    if fixes:
        payload["fixes"] = fixes
    if live:
        payload["live"] = True
    if dry_run:
        payload["dry_run"] = True
    _fields(payload, action, ask)
    return post_proof(payload, sock, timeout)


def post_proof(payload: Dict[str, Any], sock: Optional[str] = None, timeout: float = 300.0) -> Dict[str, Any]:
    """POST one proof request exactly as given. A validate-only request ("dry_run": true) is first checked against
    what the running gateway says it knows: a gateway that does not know the flag would send the proof for real, so
    it is refused here and nothing is posted. Never raises: the answer says."""
    if payload.get("dry_run") is True:
        caps = capabilities_local(sock)
        if not (caps.get("ok") and caps.get("dry_run")):
            return {"ok": False, "dry_run": True, "sent": False,
                    "error": "the running gateway does not know the validate-only mode yet (it needs its next "
                             "deploy and restart); nothing was sent"}
    return _post(ROUTE, payload, sock, timeout)


def capabilities_local(sock: Optional[str] = None, timeout: float = 30.0) -> Dict[str, Any]:
    """What the running gateway knows (a gateway from before this route answers 404, so not ok). Never raises."""
    return _post(CAPABILITIES_ROUTE, {}, sock, timeout)


def reviews_local(sock: Optional[str] = None, timeout: float = 30.0, session: str = "") -> Dict[str, Any]:
    """The proofs that carry the review buttons, as the gateway keeps them (only `session`'s when given). Never raises."""
    return _post(REVIEWS_ROUTE, {"session": session} if session else {}, sock, timeout)


def acted_local(review_id: str, note: str = "", sock: Optional[str] = None, timeout: float = 30.0,
                facts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A session reports it did what his Approve asked (merged, pushed, deployed), with the facts it left (the merge
    commit, the deploy and whether it succeeded, what was checked live) beside its words. Never raises."""
    return _post(ACTED_ROUTE, {"id": review_id, "note": note, **({"facts": dict(facts)} if facts else {})}, sock,
                 timeout)


def sync_local(payload: Dict[str, Any], sock: Optional[str] = None, timeout: float = 30.0) -> Dict[str, Any]:
    """One round for a machine's review job: claims and delivery reports in, waiting reviews out. Never raises."""
    return _post(SYNC_ROUTE, payload, sock, timeout)


def _post(route: str, payload: Dict[str, Any], sock: Optional[str], timeout: float) -> Dict[str, Any]:
    where = sock or socket_path()
    if not where:
        return {"ok": False, "error": "the gateway's local socket is off"}
    body = json.dumps(payload).encode()
    try:
        conn = _UnixHTTP(where, timeout=timeout)
        conn.request("POST", route, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
    except OSError as exc:
        return {"ok": False, "error": f"could not reach the gateway ({type(exc).__name__})"}
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    if not isinstance(out, dict):
        out = {}
    out.setdefault("ok", False)
    if not out["ok"]:
        out.setdefault("error", f"the gateway answered {resp.status}")
    return out


def read_json_object(source: str) -> Optional[Dict[str, Any]]:
    """The one JSON object a proof is given as: from standard input ('-') or a file. None when it is not one
    (or is larger than JSON_MAX). Read as bytes and decoded as UTF-8, so no locale touches a word of it."""
    try:
        if source == "-":
            raw = sys.stdin.buffer.read(JSON_MAX + 1)
        else:
            with open(os.path.expanduser(source), "rb") as fh:
                raw = fh.read(JSON_MAX + 1)
        if len(raw) > JSON_MAX:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def main(argv: Optional[list] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Send one proof file to the owner through the gateway.")
    parser.add_argument("path", nargs="?")
    parser.add_argument("caption", nargs="?")
    parser.add_argument("--about", default="", help="what it shows, and the work it belongs to")
    parser.add_argument("--kind", default="", choices=("",) + KINDS)
    parser.add_argument("--deliverable", default="", help="start of the checklist deliverable's title")
    parser.add_argument("--box", default="", help="start of the box's text; with --deliverable, Approve ticks that box")
    parser.add_argument("--on-approve", default="", help="the one action his Approve consents to")
    parser.add_argument("--write-name", default="",
                        help="with --on-approve: the write's name the first button shows (a verb first, one to three "
                             "words, letters only: Send, Publish note); the second is that write refused")
    parser.add_argument("--request", default="", help="the Blatbot request this proof belongs to")
    parser.add_argument("--task", default="", help="the Blatbot task this proof belongs to")
    parser.add_argument("--session", default="", help="the session outside Blatbot that sends it (and reads its reviews)")
    parser.add_argument("--session-id", default="", help="that session's own id (the origin its reviews go back to)")
    parser.add_argument("--session-host", default="", help="the machine that session runs on")
    parser.add_argument("--session-agent", default="", help="the subagent inside that session that sends it")
    parser.add_argument("--session-cwd", default="", help="the folder that session runs in")
    parser.add_argument("--fixes", default="", help="the review id of an earlier proof this one answers")
    parser.add_argument("--live", action="store_true",
                        help="the work this proof shows is already live: his Approve leaves nothing to ship")
    parser.add_argument("--acted", default="", metavar="REVIEW_ID",
                        help="report that what his Approve asked on that proof is done (merged, pushed, live) and exit")
    parser.add_argument("--note", default="", help="with --acted: what is live now")
    parser.add_argument("--merge-commit", default="", help="with --acted: the merge commit")
    parser.add_argument("--deploy", default="", help="with --acted: the deploy (its id or address)")
    parser.add_argument("--deploy-ok", choices=("", "yes", "no"), default="", help="with --acted: whether it succeeded")
    parser.add_argument("--checked", default="", help="with --acted: what was checked live")
    parser.add_argument("--sent-message-id", default="", help="with --acted, an email: the sent message's id")
    parser.add_argument("--sent-thread", default="", help="with --acted, an email: its thread")
    parser.add_argument("--sent-at", default="", help="with --acted, an email: when it went")
    parser.add_argument("--sent-to", action="append", default=[], help="with --acted, an email: who it went to (repeat)")
    parser.add_argument("--draft-id", default="", help="with --acted, an email saved as a draft: the draft's id")
    parser.add_argument("--repo", default="", help="the code change this proof shows: its repository (owner/name)")
    parser.add_argument("--pr", default="", help="... its pull request number")
    parser.add_argument("--branch", default="", help="... its branch")
    parser.add_argument("--commit", default="", help="... its head commit")
    parser.add_argument("--ships", default="", help="what Approve does to it: merge, deploy, or merge,deploy")
    parser.add_argument("--email-from", default="", help="an email this proof shows: the mailbox it goes from")
    parser.add_argument("--email-thread", default="", help="... the thread it answers")
    parser.add_argument("--email-reply-to", default="", help="... the message it answers")
    parser.add_argument("--email-draft", default="", help="... the draft's id, where one exists")
    parser.add_argument("--email-to", action="append", default=[], help="... who it goes to (repeat)")
    parser.add_argument("--email-cc", action="append", default=[], help="... cc (repeat)")
    parser.add_argument("--email-bcc", action="append", default=[], help="... bcc (repeat)")
    parser.add_argument("--email-subject", default="", help="... its subject")
    parser.add_argument("--email-attach", action="append", default=[], help="... an attachment by name (repeat)")
    parser.add_argument("--email-body-file", default="", help="... a file holding the exact body that will go out")
    parser.add_argument("--email-does", default="", choices=("", "send", "draft"),
                        help="... what Approve does: send it, or save it as a draft")
    parser.add_argument("--ask", default="", help="the owner's words this work answers")
    parser.add_argument("--ask-where", default="", help="where he said them (the chat or channel)")
    parser.add_argument("--ask-at", default="", help="when he said them")
    parser.add_argument("--more", nargs=2, action="append", default=[], metavar=("FILE", "CAPTION"),
                        help="another picture or clip of the same deliverable, in order (repeat for each)")
    parser.add_argument("--name", default="", help="the deliverable's name, on the one message that carries the buttons")
    parser.add_argument("--reviews", action="store_true", help="print the proofs that carry the review buttons and exit")
    parser.add_argument("--sync", action="store_true",
                        help="a machine's review job: claims and delivery reports as JSON on stdin; prints the reviews waiting")
    parser.add_argument("--host", default="", help="with --sync: the machine whose sessions' reviews to return")
    parser.add_argument("--json", default="", metavar="FILE",
                        help="send the whole proof as ONE JSON object read from FILE ('-' is standard input), the "
                             "same object POST /proof takes; no word of the proof is then on the command line")
    parser.add_argument("--dry-run", action="store_true",
                        help="check everything the real send checks and print what it would send; send nothing")
    parser.add_argument("--socket", default="")
    args = parser.parse_args(argv)
    if args.json:
        if args.path is not None or args.caption is not None:
            parser.error("--json takes the whole proof as JSON: give no file or caption on the command line")
        payload = read_json_object(args.json)
        if payload is None:
            print(json.dumps({"ok": False, "error": "give the whole proof as one JSON object"}))
            return 1
        if args.dry_run:
            payload["dry_run"] = True
        out = post_proof(payload, sock=args.socket or None)
        # ASCII-escaped, so the line survives any locale on the way back; json.loads gives the exact text back.
        print(json.dumps(out, ensure_ascii=True))
        return 0 if out.get("ok") else 1
    if args.sync:
        raw = sys.stdin.read(SYNC_MAX + 1)
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or len(raw) > SYNC_MAX:
            print(json.dumps({"ok": False, "error": "give one JSON object on stdin"}))
            return 1
        if args.host:
            payload["host"] = args.host
        out = sync_local(payload, sock=args.socket or None)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if args.acted:
        facts = {k: v for k, v in (("merge_commit", args.merge_commit), ("deploy", args.deploy),
                                   ("deploy_ok", {"yes": True, "no": False}.get(args.deploy_ok)),
                                   ("checked_live", args.checked), ("sent_message_id", args.sent_message_id),
                                   ("sent_thread_id", args.sent_thread), ("sent_at", args.sent_at),
                                   ("sent_to", args.sent_to), ("draft_id", args.draft_id)) if v not in ("", None, [])}
        out = acted_local(args.acted, args.note, sock=args.socket or None, facts=facts or None)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if args.reviews:
        out = reviews_local(sock=args.socket or None, session=args.session or os.getenv(SESSION_ENV, ""))
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if args.path is None or args.caption is None:
        parser.error("give the file and its caption")
    if bool(args.deliverable.strip()) != bool(args.box.strip()):
        parser.error("--deliverable and --box go together")
    tick = {"deliverable": args.deliverable, "box": args.box} if args.deliverable.strip() else None
    sender = {k: v for k, v in (("request_id", args.request), ("task_id", args.task), ("session", args.session),
                                ("session_id", args.session_id), ("host", args.session_host),
                                ("agent", args.session_agent), ("cwd", args.session_cwd)) if v}
    if sender and set(sender) == {"session"}:
        # A session that names itself still carries its own id and machine, when its shell has them.
        sender.update({k: v for k, v in sender_from_env().items() if k in ("session_id", "host")})
    action = {k: v for k, v in (("repo", args.repo), ("pr", args.pr), ("branch", args.branch), ("commit", args.commit),
                                ("ships", [w for w in args.ships.replace(",", " ").split() if w])) if v}
    action = dict(action, kind="code") if action else {}
    if any((args.email_to, args.email_subject, args.email_body_file, args.email_does)):
        body = ""
        if args.email_body_file:
            try:
                body = Path(args.email_body_file).expanduser().read_text(encoding="utf-8")
            except OSError as exc:
                parser.error(f"the email body file could not be read ({type(exc).__name__})")
        action = {k: v for k, v in (("kind", "email"), ("mailbox", args.email_from), ("thread", args.email_thread),
                                    ("in_reply_to", args.email_reply_to), ("draft_id", args.email_draft),
                                    ("to", args.email_to), ("cc", args.email_cc), ("bcc", args.email_bcc),
                                    ("subject", args.email_subject), ("attachments", args.email_attach),
                                    ("body", body), ("does", args.email_does)) if v}
    ask = {k: v for k, v in (("words", args.ask), ("where", args.ask_where), ("at", args.ask_at)) if v}
    if args.more:
        files = [{"path": args.path, "caption": args.caption, "kind": args.kind}]
        files += [{"path": f, "caption": c, "kind": ""} for f, c in args.more]
        out = send_local_many(files, name=args.name, about=args.about, tick=tick, on_approve=args.on_approve,
                              sender=sender or None, fixes=args.fixes, sock=args.socket or None, live=args.live,
                              action=action or None, ask=ask or None, dry_run=args.dry_run,
                              write_name=args.write_name)
    else:
        out = send_local(args.path, args.caption, about=args.about, kind=args.kind, tick=tick,
                         on_approve=args.on_approve, sender=sender or None, fixes=args.fixes,
                         sock=args.socket or None, live=args.live, action=action or None, ask=ask or None,
                         dry_run=args.dry_run, write_name=args.write_name)
    if args.dry_run:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    # The same line the old scripts printed: ok, the message id, and the reason when it failed. Several pictures
    # print the id of the message with the buttons, and name any picture that did not go.
    lost = [p.get("file") for p in out.get("pictures") or [] if p.get("failed")]
    print(bool(out.get("ok")), out.get("message_id"), "" if out.get("ok") else out.get("error", ""),
          *(["not sent: " + ", ".join(str(x) for x in lost)] if lost else []))
    return 0 if out.get("ok") else 1


# --- the gateway side ----------------------------------------------------------------------------

def kind_for(path: Path, kind: str = "") -> str:
    kind = (kind or "").strip().lower()
    kind = {"video": "clip", "image": "photo", "screenshot": "photo", "document": "file"}.get(kind, kind)
    if kind and kind not in KINDS:
        raise Refused(f"kind must be one of {', '.join(KINDS)}")
    suffix = path.suffix.lower()
    if kind == "clip" or (not kind and suffix in VIDEO_SUFFIXES):
        return "clip"
    if kind == "photo" or (not kind and suffix in IMAGE_SUFFIXES):
        return "photo"
    return "file"


def _keep_file(source: Path, root: Path) -> str:
    """A copy of a plain file, kept where the gateway keeps its own media (the caller may delete theirs)."""
    if source.is_symlink() or not source.is_file() or source.stat().st_size > FILE_MAX:
        raise Refused("the file is missing, a link, or larger than 10 MB")
    root.mkdir(parents=True, exist_ok=True)
    dest = root / (uuid.uuid4().hex + source.suffix.lower())
    shutil.copyfile(source, dest)
    return str(dest)


def _owner_chat(manager: Any):
    """(target, mode, routing meta) of the owner's own private chat: his Telegram chat with the bot,
    else his iMessage chat. Nothing else is ever returned."""
    from . import ownerroute
    chats = ownerroute.targets(manager)
    for mode in ("telegram", "imessage"):
        if mode in chats:
            target, meta = chats[mode]
            return target, mode, dict(meta)
    raise Refused("there is no private chat with the owner to send to")


def _no_other_target(payload: Dict[str, Any]) -> None:
    """Only `to` names where a proof goes (gate/proofdest.py); any other destination field is refused."""
    for key in ("target", "chat", "chat_id", "destination", "recipient"):
        if key in payload and str(payload.get(key) or "").strip().lower() not in ("", OWNER):
            raise Refused("this route sends only to the owner's own private chat and the chats `to` names")


def _only_code_leaves(payload: Dict[str, Any]) -> None:
    """Before anything else: a proof that names a place other than his own chat and is not a code review is refused
    with the same answer as always (the full checks of a group posting come with the send, gate/proofdest.py)."""
    from . import proofdest
    try:
        names = proofdest.to_of(payload)
    except proofdest.Refused as exc:
        raise Refused(str(exc)) from exc
    action = payload.get("action") if isinstance(payload.get("action"), dict) else payload.get("change")
    is_code = isinstance(action, dict) and (action.get("kind") == "code" or "change" in payload)
    if len(names) > 1 and not is_code:
        raise Refused("this route sends only to the owner's own private chat")


def _destinations(manager: Any, payload: Dict[str, Any], sender: Dict[str, Any],
                  action: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Where the proof goes ({"postings", "approvers", "owner_said", "workstream"}), checked (gate/proofdest.py)."""
    from . import proofdest
    try:
        approvers = proofdest.approvers_of(manager.store, payload)
        dests = proofdest.resolve(manager.store, payload, source=sender, action=action, approvers=approvers)
        owner_said = proofdest.owner_said_of(payload) if len(dests) > 1 else ""
    except proofdest.Refused as exc:
        raise Refused(str(exc)) from exc
    return {"postings": dests, "approvers": approvers, "owner_said": owner_said,
            "workstream": " ".join(str(payload.get("workstream") or "").split())}


def _dry_destinations(manager: Any, where: Dict[str, Any]) -> Dict[str, Any]:
    from . import proofdest
    out: Dict[str, Any] = {"to": proofdest.describe(manager.store, where["postings"], where["approvers"])}
    if len(where["postings"]) > 1:
        out["owner_said"] = where["owner_said"]
    return out


def _item_where(where: Dict[str, Any]) -> Dict[str, Any]:
    """new_item's keywords for an item posted in several chats ({} for his own chat only)."""
    if len(where["postings"]) < 2:
        return {}
    return {"postings": where["postings"], "owner_said": where["owner_said"], "approvers": where["approvers"],
            "workstream": where["workstream"]}


async def _post_to_groups(manager: Any, token: str, where: Dict[str, Any], *, text: str, about: str, kind: str,
                          kept: str = "", pictures: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The same proof, posted in each group `to` named, after it went to his own chat: one photo or clip with its
    buttons, or the pictures as an album then the card with the buttons. Each through the Outbox. His words asking
    for it (owner_said) are never shown there. Returns each posting's outcome."""
    from . import proofreview
    out = []
    for p in where["postings"][1:]:
        n = where["postings"].index(p)
        chat = str(p["chat"])
        target, thread = f"tg:{chat}", f"tg:{chat}"
        base = {"telegram_chat_id": chat, "_build_proof": True, "_reply_shaped": True, "_prepared_exact": True,
                "proof_about": about, "proof_source": "local", "proof_tick": token, "proof_posting": n}
        keyboard = proofreview.open_buttons(manager.store, token)
        shot: List[str] = []
        try:
            if pictures is None:
                meta = dict(base, **{"generated_images" if kind == "photo" else "generated_videos": [kept],
                                     "photo_caption": True, "proof_kind": kind, "telegram_buttons": keyboard,
                                     "photo_buttons": True})
                media = True
            else:
                batch = [dict(pic) for pic in pictures]
                for start in range(0, len(batch), 10):
                    await _send_pictures(manager, target, "telegram", {"telegram_chat_id": chat}, token, about,
                                         batch[start:start + 10], thread=thread, posting=n)
                shot = [str(pic.get("message_id") or "") for pic in batch]
                meta = dict(base, telegram_buttons=keyboard, proof_kind="deliverable", proof_part="buttons")
                media = False
            result = await manager.send(target, text, "telegram", meta, chat_id=thread, kind="reply",
                                        hold_exempt=True)
            mid = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
            if not mid or (isinstance(result, dict) and result.get("suppressed")):
                raise RuntimeError("the gateway did not confirm the send")
            row = _outbox_row(manager, mid)
            short = mid.rsplit(":", 1)[-1]
            proofreview.posted(manager.store, token, n, message_id=short, outbox_id=(row or {}).get("id"),
                               text=text, media=media, pictures=shot)
            out.append({"to": p["to"], "message_id": short})
        except Exception as exc:  # noqa: BLE001 -- his own chat has it; one group that failed is said
            proofreview.posted(manager.store, token, n, message_id="", outbox_id=None, text=text,
                               media=pictures is None, failed=type(exc).__name__)
            out.append({"to": p["to"], "failed": f"not posted ({type(exc).__name__})"})
    return out


def dry_run_of(payload: Dict[str, Any]) -> bool:
    """Whether a request asks to be validated and not sent. Only true or false: any other value is refused, so a
    request that means to be a dry run is never sent for real because its flag was a word."""
    raw = payload.get("dry_run")
    if raw is None or raw is False:
        return False
    if raw is True:
        return True
    raise Refused("dry_run is true or false")


def _check_file(source: Path) -> None:
    """Every check _keep_file makes on a plain file, without copying it."""
    if source.is_symlink() or not source.is_file() or source.stat().st_size > FILE_MAX:
        raise Refused("the file is missing, a link, or larger than 10 MB")


def _dry_answer(manager: Any, received: Dict[str, Any], would: Dict[str, Any]) -> Dict[str, Any]:
    """What a validate-only request answers: the exact texts the real send would send and the request as it arrived.
    Nothing was sent, kept or stored. A `fixes` is looked up (a read), as the real send does after sending."""
    from . import proofreview
    fixes = str(received.get("fixes") or "").strip().lower()
    would["fixes"] = ({"id": fixes, "known": proofreview.record_of(manager.store, fixes) is not None}
                      if fixes else None)
    return {"ok": True, "dry_run": True, "sent": False, "would_send": would, "received": received}


async def send(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Send one proof to the owner's private chat through manager.send, so the Outbox keeps it with its
    caption and `about`. Raises Refused for anything it will not do. With "dry_run": true it makes every check and
    sends, keeps and stores nothing (it answers with what it would send)."""
    if not isinstance(payload, dict):
        raise Refused("the request must be a JSON object")
    received = payload
    dry = dry_run_of(payload)
    if payload.get("files") not in (None, []):
        files = payload.get("files")
        if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
            raise Refused("files must be a list of {path, caption, kind}")
        if len(files) > 1:
            return await send_many(manager, payload)
        payload = {**{k: v for k, v in payload.items() if k != "files"}, **{k: files[0].get(k) for k in
                                                                            ("path", "caption", "kind")}}
    _no_other_target(payload)
    raw = str(payload.get("path") or "").strip()
    if not raw or not os.path.isabs(raw):
        raise Refused("give the file's absolute path")
    source = Path(raw)
    if not source.exists():
        raise Refused("the file does not exist")
    kind = kind_for(source, str(payload.get("kind") or ""))
    caption = str(payload.get("caption") or "").strip()
    about = " ".join(str(payload.get("about") or "").split())
    from . import imagetool, proof, proofreview
    from .manager import OWNER_THREAD
    try:
        tick = proofreview.target_of(payload)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    try:
        action = proofreview.action_of_payload(payload)
        call = proofreview.call_of_payload(payload)
        sender = proofreview.source_of(manager.store, payload)
        extra = proofreview.fields_of(payload)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    if not action and extra.get("action"):
        action = proofreview.action_words(extra["action"])     # what Approve does, named from the declared action
    if tick is not None and action:
        raise Refused("a proof carries one on-approve action: a box to tick or an action in words, not both")
    live = bool(payload.get("live"))
    if live and action:
        raise Refused("a proof is either already live or names what Approve will do, not both")
    try:
        proofreview.check_write_name(extra.get("write_name", ""), action=action, live=live)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    named = proofreview.write_label({**(tick or {}), "on_approve": action, "live": live, **extra})
    if (tick is not None or action) and kind not in ("photo", "clip"):
        raise Refused("a tick target goes with a photo or a clip" if tick is not None
                      else "an on-approve action goes with a photo or a clip")
    where = _destinations(manager, payload, sender, extra.get("action"))
    root = imagetool.GENERATED_DIR / "proof"
    try:
        if dry and kind == "file":
            _check_file(source.resolve(strict=True))
            kept = ""
        elif dry:
            proof.check(str(source), video=kind == "clip")
            kept = ""
        elif kind == "photo":
            kept = proof.keep(str(source), root)
        elif kind == "clip":
            kept = proof.keep(str(source), root, video=True)
        else:
            kept = _keep_file(source.resolve(strict=True), root)
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 -- a bad file is the caller's to fix
        raise Refused(f"the file could not be used as a {kind} ({exc})") from exc
    target, mode, meta = _owner_chat(manager)
    if (tick is not None or action) and mode != "telegram":
        raise Refused("Approve and Disapprove need the owner's Telegram chat with the bot")
    # Every photo or clip carries Approve / Disapprove / Comment (Telegram only), with or without an action.
    review = tick is not None or bool(action) or (kind in ("photo", "clip") and mode == "telegram")
    line = proofreview.caption_line(action, call, named)
    shown = (f"{caption}\n\n{line}" if line and (call or action.lower() not in caption.lower())
             else caption)
    names = proofreview.button_names({**(tick or {}), "on_approve": action, "live": live, **extra})
    if dry:
        return _dry_answer(manager, received, {
            "channel": mode, "kind": kind, "text": shown if review else caption, "about": about,
            "buttons": names if review else [], "on_approve": action or None,
            "live": live, "from": sender, **_dry_destinations(manager, where)})
    meta.update({
        {"photo": "generated_images", "clip": "generated_videos", "file": "generated_files"}[kind]: [kept],
        "photo_caption": True, "_build_proof": True, "_reply_shaped": True, "_prepared_exact": True,
        "proof_about": about, "proof_source": "local", "proof_kind": kind,
    })
    token = ""
    if review:
        token = proofreview.new_item(manager.store, tick or {}, caption=caption, about=about, kind=kind,
                                     chat=str(meta.get("telegram_chat_id") or target.removeprefix("tg:")),
                                     source=sender, on_approve=action, on_approve_call=call, live=live, **extra,
                                     **_item_where(where))
        meta.update({"telegram_buttons": proofreview.open_buttons(manager.store, token), "photo_buttons": True,
                     "proof_tick": token})
    try:
        result = await manager.send(target, shown if review else caption, mode, meta, chat_id=OWNER_THREAD,
                                    kind="reply", hold_exempt=True)
    except Exception:
        if token:
            proofreview.failed_to_send(manager.store, token)
        raise
    if result is None or (isinstance(result, dict) and result.get("suppressed")):
        if token:
            proofreview.failed_to_send(manager.store, token)
        return {"ok": False, "error": "the gateway did not confirm the send"}
    message_id = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    row = None
    try:
        row = manager.store.sent_outbox_by_provider_id(message_id) if message_id else None
    except Exception:  # noqa: BLE001
        row = None
    short_id = message_id.rsplit(":", 1)[-1] if message_id else None
    if token:
        proofreview.sent(manager.store, token, short_id or "", (row or {}).get("id"))
        await _show_email(manager, token, extra.get("action"), short_id or "")
    out = {"ok": True, "message_id": short_id, "outbox_id": (row or {}).get("id")}
    if token and len(where["postings"]) > 1:
        proofreview.posted(manager.store, token, 0, message_id=short_id or "", outbox_id=(row or {}).get("id"),
                           text=shown, media=True)
        out["postings"] = await _post_to_groups(manager, token, where, text=shown, about=about, kind=kind, kept=kept)
    if token:
        out["buttons"] = names
        out["review_id"] = token
        fixed = await _entered_from_session(manager, token, str(payload.get("fixes") or ""))
        if fixed is not None:
            out["fixes"] = fixed
    return out


async def _show_email(manager: Any, token: str, action: Any, reply_to: str) -> None:
    """An email proof: the email as it will go out, whole (its recipients, its subject and the exact body), as a reply
    under the proof, so his Approve is his yes for that exact text and those exact recipients."""
    from . import proofreview
    from .manager import OWNER_THREAD
    if not isinstance(action, dict) or action.get("kind") != "email":
        return
    try:
        target, mode, meta = _owner_chat(manager)
        meta.update({"_prepared_exact": True, "_reply_shaped": True, "proof_email": token,
                     **({"telegram_reply_to": reply_to} if reply_to else {})})
        result = await manager.send(target, proofreview.email_text(action), mode, meta, chat_id=OWNER_THREAD,
                                    kind="reply", hold_exempt=True)
        mid = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
        proofreview.note_email_shown(manager.store, token, mid.rsplit(":", 1)[-1] if mid else "")
    except Exception as exc:  # noqa: BLE001 -- the proof went out; his Approve stays tied to the stored action
        import logging
        logging.getLogger(__name__).warning("[local-proof] the email text did not go under its proof: %s",
                                            type(exc).__name__)


async def _entered_from_session(manager: Any, token: str, fixes: str) -> Optional[bool]:
    """After a proof went out: a session's proof enters the event inbox as an inbound from that session, carrying
    its origin; what it fixes is decided there (gate/sessionloop.py). Any other sender's `fixes` is closed at once,
    as before. Returns whether the proof it fixes is known (None when it fixes nothing)."""
    from . import proofreview, sessionloop
    rec = proofreview.record_of(manager.store, token) or {}
    known = None
    if fixes:
        known = proofreview.record_of(manager.store, fixes.strip().lower()) is not None
    if not sessionloop.origin_of(rec.get("from")):
        return proofreview.answered_by(manager.store, fixes, token) if fixes else None
    if known:
        proofreview.note_fixes(manager.store, token, fixes.strip().lower())
    try:
        await sessionloop.proof_sent(manager, token, fixes=fixes.strip().lower() if known else "")
    except Exception as exc:  # noqa: BLE001 -- the proof went out; its event is recorded on the next try
        import logging
        logging.getLogger(__name__).warning("[local-proof] the proof's inbound event was not recorded: %s",
                                            type(exc).__name__)
    return known


async def accept(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """What the socket's /proof route does: a proof enters only with its origin (the Blatbot request or task it
    belongs to, or the session that sends it with its machine), then goes out (send)."""
    from . import proofreview, sessionloop
    if not isinstance(payload, dict):
        raise Refused("the request must be a JSON object")
    _no_other_target(payload)
    _only_code_leaves(payload)
    try:
        sessionloop.check_origin(proofreview.source_of(manager.store, payload))
    except (proofreview.Refused, sessionloop.Refused) as exc:
        raise Refused(str(exc)) from exc
    return await send(manager, payload)


async def sync(manager: Any, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from . import proofreview
    return await proofreview.sync(manager, payload or {})


DELIVERABLE_MAX = 40       # pictures and clips in one deliverable (Telegram albums of up to 10 each)


def _deliverable_name(payload: Dict[str, Any], tick: Optional[Dict[str, str]], files: List[Dict[str, Any]]) -> str:
    """The deliverable's name for the message that carries the buttons: given, else the checklist deliverable,
    else what the pictures show, else the first caption."""
    from . import proofreview
    for raw in (payload.get("name"), (tick or {}).get("deliverable"), payload.get("about"),
                *(f.get("caption") for f in files)):
        name = " ".join(str(raw or "").split())
        if name:
            return name
    return "Proof"


async def send_many(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Several pictures or clips of one deliverable as ONE review item (2026-12-15, the owner: "if it's three
    screenshots of one deliverable i don't need three different approve buttons"). The pictures go to his own
    private Telegram chat together and in order, each with its own caption, as an album (Telegram puts no
    buttons on an album); right after them one message with the deliverable's name (and "On Approve: ..." when
    there is one) carries the single Approve / Disapprove / Comment row, so one tap settles the whole item. The
    on-approve action, the box to tick, the sender and `fixes` belong to the item, once. Every message goes
    through manager.send, so the Outbox keeps each, linked to the item (meta `proof_tick`).

    A picture that cannot be used or does not go is recorded as failed and the rest still go; the row is sent
    only when at least one picture went. Raises Refused for anything it will not do."""
    _no_other_target(payload)
    dry = dry_run_of(payload)
    files = [dict(f) for f in payload.get("files") or []]
    if len(files) > DELIVERABLE_MAX:
        raise Refused(f"one deliverable has at most {DELIVERABLE_MAX} pictures or clips")
    from . import imagetool, ownertext, proof, proofreview, secretsend
    from .manager import OWNER_THREAD
    try:
        tick = proofreview.target_of(payload)
        action = proofreview.action_of_payload(payload)
        call = proofreview.call_of_payload(payload)
        sender = proofreview.source_of(manager.store, payload)
        extra = proofreview.fields_of(payload)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    if not action and extra.get("action"):
        action = proofreview.action_words(extra["action"])     # what Approve does, named from the declared action
    if tick is not None and action:
        raise Refused("a proof carries one on-approve action: a box to tick or an action in words, not both")
    live = bool(payload.get("live"))
    if live and action:
        raise Refused("a proof is either already live or names what Approve will do, not both")
    try:
        proofreview.check_write_name(extra.get("write_name", ""), action=action, live=live)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    named = proofreview.write_label({**(tick or {}), "on_approve": action, "live": live, **extra})
    names = proofreview.button_names({**(tick or {}), "on_approve": action, "live": live, **extra})
    target, mode, meta = _owner_chat(manager)
    if mode != "telegram":
        raise Refused("several pictures as one deliverable need the owner's Telegram chat with the bot")
    where = _destinations(manager, payload, sender, extra.get("action"))
    about = " ".join(str(payload.get("about") or "").split())
    name = _deliverable_name(payload, tick, files)
    root = imagetool.GENERATED_DIR / "proof"
    pictures: List[Dict[str, Any]] = []
    for n, f in enumerate(files, 1):
        raw = str(f.get("path") or "").strip()
        caption = str(f.get("caption") or "").strip()      # as written: a line break in it stays one (2026-12-15)
        if secretsend.found(caption):
            caption = secretsend.mask(caption)
        caption = ownertext.strip_ids(caption)
        pic: Dict[str, Any] = {"n": n, "file": Path(raw).name if raw else "", "caption": caption, "kind": "",
                               "message_id": "", "outbox_id": None, "failed": ""}
        pictures.append(pic)
        try:
            if not raw or not os.path.isabs(raw) or not Path(raw).exists():
                raise Refused("the file is missing or not an absolute path")
            kind = kind_for(Path(raw), str(f.get("kind") or ""))
            if kind not in ("photo", "clip"):
                raise Refused("a deliverable of several goes as photos and clips")
            if len(caption) > 1000:
                raise Refused("a caption in a deliverable of several is at most 1000 characters")
            pic["kind"] = kind
            if dry:
                proof.check(raw, video=kind == "clip")
            else:
                pic["kept"] = proof.keep(raw, root, video=kind == "clip")
        except Exception as exc:  # noqa: BLE001 -- recorded on the picture; the rest still go
            pic["failed"] = str(exc) if isinstance(exc, Refused) else f"the file could not be used ({type(exc).__name__})"
    if dry:
        went = [p for p in pictures if not p["failed"]]
        listed = [{"n": p["n"], "file": p["file"], "kind": p["kind"], "caption": p["caption"],
                   **({"failed": p["failed"]} if p["failed"] else {})} for p in pictures]
        if not went:
            return {"ok": False, "dry_run": True, "sent": False, "error": "no picture of the deliverable could be sent",
                    "pictures": listed}
        line = proofreview.caption_line(action, call, named)
        out = _dry_answer(manager, payload, {
            "channel": mode, "kind": "deliverable", "name": name, "about": about, "pictures": listed,
            "text": f"{name}\n\n{line}" if line else name, "buttons": names,
            "on_approve": action or None, "live": live, "from": sender, **_dry_destinations(manager, where)})
        return out
    chat = str(meta.get("telegram_chat_id") or target.removeprefix("tg:"))
    token = proofreview.new_item(manager.store, tick or {}, caption=name, about=about, kind="deliverable", chat=chat,
                                 source=sender, on_approve=action, on_approve_call=call, live=live, **extra,
                                 **_item_where(where))
    ready = [p for p in pictures if not p["failed"]]
    for start in range(0, len(ready), 10):
        await _send_pictures(manager, target, mode, meta, token, about, ready[start:start + 10])
    went = [p for p in pictures if not p["failed"]]
    proofreview.set_pictures(manager.store, token, pictures)
    listed = [{"n": p["n"], "file": p["file"], "caption": p["caption"], "message_id": p["message_id"] or None,
               **({"failed": p["failed"]} if p["failed"] else {})} for p in pictures]
    if not went:
        proofreview.failed_to_send(manager.store, token)
        return {"ok": False, "error": "no picture of the deliverable could be sent", "pictures": listed}
    line = proofreview.caption_line(action, call, named)
    text = f"{name}\n\n{line}" if line else name
    row_meta = dict(meta)
    row_meta.update({"telegram_buttons": proofreview.open_buttons(manager.store, token), "_build_proof": True,
                     "_prepared_exact": True, "_reply_shaped": True, "proof_about": about, "proof_source": "local",
                     "proof_kind": "deliverable", "proof_tick": token, "proof_part": "buttons"})
    try:
        result = await manager.send(target, text, mode, row_meta, chat_id=OWNER_THREAD, kind="reply",
                                    hold_exempt=True)
    except Exception:
        proofreview.failed_to_send(manager.store, token)
        raise
    if result is None or (isinstance(result, dict) and result.get("suppressed")):
        proofreview.failed_to_send(manager.store, token)
        return {"ok": False, "error": "the pictures went out but the gateway did not confirm the buttons",
                "pictures": listed}
    message_id = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    row = _outbox_row(manager, message_id)
    short_id = message_id.rsplit(":", 1)[-1] if message_id else None
    proofreview.sent(manager.store, token, short_id or "", (row or {}).get("id"))
    await _show_email(manager, token, extra.get("action"), short_id or "")
    out = {"ok": True, "message_id": short_id, "outbox_id": (row or {}).get("id"), "review_id": token,
           "buttons": names, "pictures": listed}
    if len(where["postings"]) > 1:
        proofreview.posted(manager.store, token, 0, message_id=short_id or "", outbox_id=(row or {}).get("id"),
                           text=text, media=False, pictures=[p["message_id"] for p in went])
        out["postings"] = await _post_to_groups(
            manager, token, where, text=text, about=about, kind="deliverable",
            pictures=[{k: p.get(k) for k in ("n", "file", "kind", "caption", "kept")} for p in went])
    fixed = await _entered_from_session(manager, token, str(payload.get("fixes") or ""))
    if fixed is not None:
        out["fixes"] = fixed
    return out


def _outbox_row(manager: Any, message_id: str) -> Optional[Dict[str, Any]]:
    try:
        return manager.store.sent_outbox_by_provider_id(message_id) if message_id else None
    except Exception:  # noqa: BLE001
        return None


async def _send_pictures(manager: Any, target: str, mode: str, meta: Dict[str, Any], token: str, about: str,
                         batch: List[Dict[str, Any]], *, thread: str = "", posting: int = 0) -> None:
    """Up to ten pictures of one deliverable, in order: an album, or one picture alone when it is the only one
    left. Each picture's message id (or why it failed) is written on it."""
    from .manager import OWNER_THREAD
    base = dict(meta)
    base.update({"_build_proof": True, "_reply_shaped": True, "_prepared_exact": True, "proof_about": about,
                 "proof_source": "local", "proof_tick": token, "proof_part": "pictures",
                 **({"proof_posting": posting} if posting else {})})
    text = "\n".join(p["caption"] or p["file"] for p in batch)
    if len(batch) == 1:
        p = batch[0]
        base.update({"generated_images" if p["kind"] == "photo" else "generated_videos": [p["kept"]],
                     "photo_caption": True, "proof_kind": p["kind"]})
        text = p["caption"]
    else:
        base.update({"proof_album": [{"path": p["kept"], "kind": p["kind"], "caption": p["caption"]} for p in batch],
                     "proof_kind": "album"})
    try:
        result = await manager.send(target, text, mode, base, chat_id=thread or OWNER_THREAD, kind="reply",
                                    hold_exempt=True)
    except Exception as exc:  # noqa: BLE001 -- these pictures did not go; the rest of the deliverable still does
        for p in batch:
            p["failed"] = f"not sent ({type(exc).__name__})"
        return
    if not isinstance(result, dict) or result.get("suppressed") or not result.get("id"):
        for p in batch:
            p["failed"] = "the gateway did not confirm the send"
        return
    row = _outbox_row(manager, str(result.get("id") or ""))
    ids = result.get("ids") if isinstance(result.get("ids"), list) else [result.get("id")]
    failed = result.get("failed") if isinstance(result.get("failed"), dict) else {}
    for n, p in enumerate(batch):
        p["outbox_id"] = (row or {}).get("id")
        if str(n) in failed:
            p["failed"] = f"not sent ({failed[str(n)]})"
            continue
        mid = str((ids[n] if n < len(ids) else "") or "")
        p["message_id"] = mid.rsplit(":", 1)[-1] if mid else ""


async def reviews(manager: Any, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from . import proofreview
    await proofreview.lapse(manager)
    session = str((payload or {}).get("session") or "") if isinstance(payload, dict) else ""
    return {"ok": True, "reviews": proofreview.summary(manager.store, session=session)}


def arrived_on(request: Any, path: str) -> bool:
    """Whether a request came in on the local socket itself (and not over TCP, the tunnel included)."""
    transport = getattr(request, "transport", None)
    if transport is None or not path:
        return False
    sock = transport.get_extra_info("sockname")
    return isinstance(sock, str) and sock == path


def app(manager: Any, path: str):
    """The socket's own app: the proof route and the read-back of proof reviews, nothing else."""
    from aiohttp import web

    async def handle(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "the request must be JSON"}, status=400)
        try:
            out = await accept(manager, payload)
        except Refused as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=403)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("[local-proof] send failed")
            return web.json_response({"ok": False, "error": f"the send failed ({type(exc).__name__})"}, status=500)
        return web.json_response(out, status=200 if out.get("ok") else 502)

    async def handle_reviews(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            payload = {}
        return web.json_response(await reviews(manager, payload))

    async def handle_capabilities(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        return web.json_response({"ok": True, "json_entry": True, "dry_run": True})

    async def handle_sync(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "the request must be JSON"}, status=400)
        try:
            return web.json_response(await sync(manager, payload))
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("[local-proof] sync failed")
            return web.json_response({"ok": False, "error": f"the sync failed ({type(exc).__name__})"}, status=500)

    application = web.Application(client_max_size=SYNC_MAX)
    application.router.add_post(ROUTE, handle)
    application.router.add_post(REVIEWS_ROUTE, handle_reviews)
    application.router.add_post(SYNC_ROUTE, handle_sync)
    application.router.add_post(CAPABILITIES_ROUTE, handle_capabilities)

    async def handle_acted(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "the request must be JSON"}, status=400)
        from . import sessionloop
        payload = payload if isinstance(payload, dict) else {}
        return web.json_response(await sessionloop.report_acted(manager, str(payload.get("id") or ""),
                                                                note=str(payload.get("note") or ""),
                                                                facts=payload.get("facts")))

    application.router.add_post(ACTED_ROUTE, handle_acted)

    async def handle_permission(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        from . import permprompt
        try:
            return web.json_response(await permprompt.handle(manager, await request.json()))
        except ValueError as exc:           # not JSON, or refused with its reason
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("[permission] failed")
            return web.json_response({"ok": False, "error": f"it failed ({type(exc).__name__})"}, status=500)

    application.router.add_post("/permission", handle_permission)
    return application


async def start(manager: Any) -> Any:
    """Open the socket (mode 600) and serve the route. Returns the runner to clean up, or None."""
    path = socket_path()
    if not path or manager is None or not hasattr(manager, "send"):
        return None
    from aiohttp import web
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    runner = web.AppRunner(app(manager, path))
    await runner.setup()
    old_umask = os.umask(0o077)
    try:
        await web.UnixSite(runner, path).start()
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    return runner


if __name__ == "__main__":
    sys.exit(main())
