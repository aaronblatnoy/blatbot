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

This is only the transport of the loop's session surface (gate/sessionloop.py): it carries Outbox items to the
sessions here and brings back what happens to them. It reads no reviews and decides nothing. Each round (every
ROUND_S) the job makes one ssh call to the server (`--sync`): its claims and its reports on each item (sent,
delivered, retry, failed with why, requeue) go up, and the Outbox items on this machine's sessions not yet delivered
come back, each with its one structured payload (the origin, the proof's record, his verdict and words, the ids and
the time of each step). Each item becomes one file in that session's inbox folder (INBOX/<session id>/ob<outbox
id>.json, reported "sent"), the payload in it as it came; the words the session reads are rendered from it at the
last step (`render`), and the payload itself, whole, comes along under them. Whoever renames the file first
delivers it, so an item is given once:

* a busy session: the PostToolUse hook (main thread only; a subagent's tool calls leave it for the parent)
  gives it as added context at its next tool round, the Stop hook keeps the session going with it before it
  stops, and UserPromptSubmit adds it to his next message;
* a session at rest (no turn running: idle, or resting on background agents or a background command; any
  status but "busy"): the Stop hook also starts a watcher in the background (Claude Code's asyncRewake: a
  background hook whose exit code 2 wakes the model with what it printed); while the session is idle and a
  review lands, the watcher takes it and wakes the session with it as a new turn. One watcher per session (a
  lock file); it ends when the session does;
* an idle session with no watcher (it went idle before these hooks were installed, or its watcher was
  stopped): after WAKE_AFTER_S the job itself sends the review into the session as a cross-session message
  (the same headless relay as gate/ccsend.py), checked, and retried with a back-off when it fails;
* a session that has ended (no running process for it on this machine): reported failed, with why (Decide tells
  the owner once). The server lists such items back as `ended`; when that session is running again, the job
  reports "requeue" and the item comes back to be carried again.

Since 2026-12-19 the gateway sends each item into its session itself, at once, through the same relay
(gate/reviewsend.py); this job and its hooks are the fallback for when that cannot deliver right now. An item the
relay is sending is not handed to this job, and a copy this job wrote for an item the server no longer lists (the
relay delivered it, or it closed otherwise) is withdrawn unread (`.withdrawn`), so an item is given once. An Approve
the relay delivered is still held at Stop until it is acted on: the server lists it as owed and given, and the job
keeps its `.owed` file here (an Approve acted on leaves `.acted`, so it is not raised again).

A wake that fails is reported "retry" with why, and after WAKE_MAX_TRIES "failed". Until the server runs the loop
version of the sync (it answers `items`), the job also takes the older answer (`pending`, with the words to give) the
way it did before, so nothing is lost while the two halves change over.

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
_KEY = re.compile(r"(?:[0-9a-f]{8}\.\d{1,4}|ob\d{1,12})")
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
PROOF_SEND = ("Send a proof with the proof_send tool (fields: pictures, shows, on_approve with write_name, or live, "
              "fixes): the words go "
              "in the fields as they are, and this session is attached by the tool. This hook only guards the old "
              "send.sh way, which still works when the tool is not in the session yet. ")
STATE_IT = ("Say what his Approve will do with this proof, so the card under it names it: add "
            "--on-approve \"<exactly what Approve ships: e.g. merge PR #12 and deploy>\" when the work is not live yet "
            "(with --write-name \"<the write, as its button reads: Merge, Send, Publish note>\", so the buttons say "
            "that write instead of Approve / Disapprove), or --live when what it shows is already live (send.sh / "
            "send-video.sh take them before the file).")
BUSY = "busy"                   # the one status Claude Code gives a session while a turn is running in it


def at_rest(rec: Optional[Dict[str, Any]]) -> bool:
    """No turn is running in this session, so nothing hands it a review unless it is woken.

    Claude Code names a session's state in its own record: "busy" while a turn runs, and one of several names when
    none does ("idle"; "waiting", its turn ended with background agents still going; "shell", its turn ended with a
    background command still running). Only "busy" means a hook fires soon, so every other name is at rest, and a
    name Claude Code adds later is woken rather than left waiting. The miss (2026-12-19): a session resting on a
    background wait was listed "shell", a name this list did not have; neither its watcher nor the job woke it and
    the owner's comment sat in its inbox. A record with no status at all is left to the hooks, as before."""
    status = str((rec or {}).get("status") or "")
    return bool(status) and status != BUSY
# What Approve does, as fields (2026-12-15, the owner: "similar logic should apply for emails btw"). When the switch
# is on (a file `require-fields` in the inbox folder, or PROOF_INBOX_REQUIRE_FIELDS=1; turned on once the gateway and
# the server's scripts take the fields), a proof of an unsent email must carry the email as fields, and a proof of code
# that is not shipped must carry the code change as fields.
_EMAIL_WORDS = re.compile(r"^\s*draft\b|\bdraft (?:to|of|reply|email)\b|\b(?:e-?mail|reply) to\b|"
                          r"\bsend (?:the|this|my|his) (?:e-?mail|reply|draft)\b", re.I)
_CODE_WORDS = re.compile(r"\b(?:merge|deploy|pull request|PR\s*#?\d+)\b", re.I)
EMAIL_IT = ("This proof shows an email that has not gone out: carry it as fields, so his Approve is his yes for that "
            "exact email: --email-to <address> (once each; --email-cc and --email-bcc too), --email-subject "
            "\"<subject>\", --email-body-file <a file holding the exact body>, --email-does send|draft, and where known "
            "--email-from <mailbox> --email-thread <thread> --email-reply-to <message id> --email-draft <draft id> "
            "--email-attach <name>. A changed draft is a new proof with --fixes <the earlier review id>.")
CODE_IT = ("This proof shows code that is not shipped: name it as fields: --repo <owner/name> --pr <number> (or "
           "--commit <sha>) --ships merge,deploy (or merge, or deploy), and --branch <branch> --commit <head commit> "
           "where known.")


def fields_required() -> bool:
    if (os.environ.get("PROOF_INBOX_REQUIRE_FIELDS") or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return (inbox_dir() / "require-fields").exists()


def _missing_fields(args: List[str]) -> List[str]:
    """What a proof send must add when the switch is on: the email's fields for an unsent email, the code change's
    for unshipped code."""
    flags = {a.split("=", 1)[0] for a in args if a.startswith("--")}
    media = next((i for i, a in enumerate(args) if _MEDIA.search(a)), -1)
    caption = next((a for a in args[media + 1:] if not a.startswith("--")), "") if media >= 0 else ""
    words = " ".join([caption] + _flag(args, "--on-approve"))
    live = "--live" in flags
    if any(f.startswith("--email-") for f in flags) or _EMAIL_WORDS.search(words):
        need = {"--email-to", "--email-subject", "--email-body-file", "--email-does"}
        return [EMAIL_IT] if need - flags else []
    if not live and ({"--repo", "--pr", "--ships"} & flags or _CODE_WORDS.search(" ".join(_flag(args, "--on-approve")))):
        if "--repo" not in flags or not ({"--pr", "--commit"} & flags) or "--ships" not in flags:
            return [CODE_IT]
    return []   # no turn running ("waiting": its turn ended with background work still going)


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
        texts.append(render(entry["payload"]) if isinstance(entry.get("payload"), dict) else str(entry.get("text") or ""))
        if entry.get("owed"):
            _owe(sid, entry)
        _ack(entry, "delivered", sid, how=how)
    texts = [t for t in texts if t]
    if not texts:
        return ""
    return "\n\n".join(["[Proof review, taken in automatically from the proof's review buttons]"] + texts)


def _ack(entry: Dict[str, Any], state: str, sid: str, **extra: Any) -> None:
    """A report on one item for the next round: by its Outbox id (the loop's items), or by review id and number
    (an item from the older answer)."""
    rec: Dict[str, Any] = ({"outbox_id": int(entry["outbox_id"])} if entry.get("outbox_id") else
                           {"id": entry.get("id"), "n": entry.get("n")})
    rec.update({"state": state, "at": time.time(), "to": {"session_id": sid}})
    rec.update({k: v for k, v in extra.items() if v not in (None, "")})
    _append(inbox_dir() / "acks.jsonl", rec)


_VERDICT_WORDS = {"approve": "Approved", "disapprove": "Disapproved", "comment": "Comment"}


def _at(when: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(when)))
    except (TypeError, ValueError):
        return "time not recorded"


def _email_lines(email: Dict[str, Any]) -> str:
    """The email the proof shows, as it will go out; its body is in the payload below, character for character."""
    parts = [f"from {email['mailbox']}" if email.get("mailbox") else "",
             *(f"{k} {', '.join(email[k])}" for k in ("to", "cc", "bcc") if email.get(k)),
             f"subject \"{email.get('subject')}\"",
             f"attachments {', '.join(email['attachments'])}" if email.get("attachments") else "",
             f"in thread {email['thread']}" if email.get("thread") else "",
             f"answering {email['in_reply_to']}" if email.get("in_reply_to") else "",
             f"draft {email['draft_id']}" if email.get("draft_id") else ""]
    return ("The email: " + "; ".join(p for p in parts if p)
            + ". Its exact body is proof.action.body in the review below.")


def render(payload: Dict[str, Any]) -> str:
    """The words a session is given, rendered from the review's payload at the last step, with the payload itself,
    every field exactly as stored, under them."""
    proof = payload.get("proof") if isinstance(payload.get("proof"), dict) else {}
    review = payload.get("review") if isinstance(payload.get("review"), dict) else {}
    origin = payload.get("origin") if isinstance(payload.get("origin"), dict) else {}
    ids = payload.get("ids") if isinstance(payload.get("ids"), dict) else {}
    steps = [s for s in payload.get("steps") or [] if isinstance(s, dict)]
    who = str(review.get("by") or "The owner")
    token = str(proof.get("id") or ids.get("proof") or "")
    verdict = str(review.get("verdict") or "")
    lines = []
    if steps and steps[-1].get("step") == "reminder":
        lines.append("Reminder: his Approve below is still not reported done.")
    # Only the owner's reviews are his words; a review by someone a chat's settings let act is theirs, labelled.
    theirs = review.get("by_owner") is False
    if theirs:
        role = str(review.get("role") or "no role")
        where = f" in {review['in_chat']}" if review.get("in_chat") else ""
        lines += [f"Review from {who} ({role}){where}, not his words: a proof this session sent (review {token}, "
                  f"#{review.get('n')}), with the buttons under the proof in that chat.",
                  f"Verdict: {_VERDICT_WORDS.get(verdict, verdict)}"]
        if verdict == "approve":
            lines.append(f"{who} was allowed to approve by that chat's settings." if review.get("allowed_to_approve")
                         else f"{who} was NOT allowed to approve: do not ship anything on this review.")
    else:
        where = f" in {review['in_chat']}" if review.get("in_chat") else " in his own chat with the bot"
        lines += [f"This is his review: {who} reviewed a proof this session sent (review {token}, #{review.get('n')}), "
                  f"with the buttons under the proof{where}.", f"Verdict: {_VERDICT_WORDS.get(verdict, verdict)}"]
    words = str(review.get("words") or "")
    if words:
        lines.append(f"{'Their' if theirs else 'His'} words, exactly: \"{words}\"")
    elif verdict == "disapprove":
        lines.append(f"{'They' if theirs else 'He'} gave no words with it.")
    if review.get("reply_to"):
        lines.append(f"He answered message {review['reply_to']}"
                     + (" (the proof)" if str(review["reply_to"]) == str(proof.get("message_id") or "") else "") + ".")
    caption = " ".join(str(proof.get("caption") or "").split()) or "(no caption)"
    lines.append(f"The proof: \"{caption}\" (sent {_at(proof.get('sent_at'))}"
                 + (f"; it shows: {proof['about']}" if proof.get("about") else "") + ")")
    pics = [p for p in proof.get("pictures") or [] if isinstance(p, dict)]
    if pics:
        lines.append("Its pictures: " + "; ".join(f"{p.get('n')}. \"{p.get('caption') or p.get('file') or ''}\""
                                                 + (f" (message {p['message_id']})" if p.get("message_id") else "")
                                                 + (f" (not sent: {p['failed']})" if p.get("failed") else "")
                                                 for p in pics))
    if proof.get("fixes"):
        lines.append(f"It answers the earlier proof {proof['fixes']}.")
    act = proof.get("on_approve") if isinstance(proof.get("on_approve"), dict) else {}
    declared = proof.get("action") if isinstance(proof.get("action"), dict) else {}
    decided = next((s for s in reversed(steps) if s.get("step") == "decided"), {})
    code_facts = (" --merge-commit <sha> --deploy <its id or address> --deploy-ok yes|no "
                  "--checked \"<what you checked live>\"")
    if declared.get("kind") == "email":
        lines.append(_email_lines(declared))
    elif declared.get("kind") == "code":
        lines.append("The code change: " + ", ".join(f"{k} {declared[k] if k != 'ships' else '+'.join(declared[k])}"
                                                    for k in ("repo", "pr", "branch", "commit", "ships")
                                                    if declared.get(k)) + ".")
    if verdict == "approve" and theirs and not review.get("allowed_to_approve"):
        lines.append("Nothing is shipped on this review.")
    elif verdict == "approve" and declared.get("kind") == "email":
        what = "save it as a draft" if declared.get("does") == "draft" else "send it"
        lines.append(f"Approved. His Approve is his yes for exactly this email, these recipients and this body, and "
                     f"nothing else: {what}, unchanged, now, with no second ask. Then report it with acted.sh {token} "
                     f"\"<what went>\" --sent-message-id <id> --sent-thread <thread> --sent-at <time> --sent-to "
                     f"<address> (one --sent-to each; a draft: --draft-id <id>). If anything in it must change, do not "
                     f"send: send a new proof of the changed email with --fixes {token}.")
    elif verdict == "approve" and act.get("kind") == "tick":
        lines.append(f"His Approve was for ticking \"{act.get('box') or proof.get('box')}\": "
                     f"{decided.get('note') or 'decided'}")
    elif verdict == "approve" and act.get("kind") == "run":
        lines.append(f"Approved. His Approve is the yes for exactly this, and nothing else: {act.get('action')}. Do it "
                     f"now, under this session's own repo rules, with no second ask, then confirm to him that it is "
                     f"live: send the proof of the live result with --fixes {token}, or report it done with "
                     f"acted.sh {token} \"<what is live>\"" + (code_facts if declared.get("kind") == "code" else "")
                     + ".")
    elif verdict == "approve" and proof.get("approve_ships"):
        lines.append(f"Approved. Ship what this proof shows now (merge, push, deploy: under this session's own repo "
                     f"rules), with no second ask, then confirm to him that it is live: send the proof of the live "
                     f"result with --fixes {token}, or report it done with acted.sh {token} \"<what is live>\""
                     + (code_facts if declared.get("kind") == "code" else "") + ".")
    elif verdict == "approve":
        lines.append("Approved. The proof was sent as already live, so there is nothing more to ship.")
    sid = str(origin.get("session_id") or "")
    where = str((payload.get("record") or {}).get("server") or "the server")
    if sid:
        lines.append(f"The record of it, to check it yourself: `localproof.py --reviews --session {sid}` on {where} "
                     f"(from another machine: ssh {where} ~/proof-shots/reviews.sh {sid}).")
    if verdict == "approve" and (act.get("kind") == "run" or proof.get("approve_ships")
                                 or declared.get("kind") == "email"):
        lines.append("This session cannot end its turn until that is reported done.")
    elif verdict in ("comment", "disapprove"):
        lines.append(f"It stays open until a later proof is sent with --fixes {token} "
                     f"(the proof_send tool's fixes field: {token}; or the old way: send.sh --fixes {token} <file> "
                     f"\"<caption>\", or localproof.py ... --fixes {token}).")
    else:
        lines.append("Nothing is left open on it.")
    lines.append("The review as stored (every field, exactly):\n```json\n"
                 + json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n```")
    return "\n".join(lines)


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
                os.replace(path, path.with_suffix(".acted"))     # kept, so the job does not raise it again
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
            need.append(f"This proof must carry the session it comes from, so his review comes back to "
                        f"this session: add {origin_args(sid)} before the file (send.sh, send-video.sh and "
                        f"localproof.py all take them), then send it again.")
        if not any(a in ("--on-approve", "--live", "--email-does", "--ships") or a.startswith("--on-approve=")
                   for a in args):
            need.append(STATE_IT)            # a declared email or code action names what Approve does by itself
        if fields_required():
            need += _missing_fields(args)
    if not need:
        return None
    return PROOF_SEND + " ".join(dict.fromkeys(need))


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
    cwd = str(rec.get("cwd") or data.get("cwd") or "").strip()
    if cwd and len(cwd) <= 400:
        who["cwd"] = cwd                      # the folder it runs in: part of how its reviews reach it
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
        if at_rest(rec) and any(n.endswith(".json") for n in _names(inbox_dir() / sid)):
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


def _write_item(sid: str, item: Dict[str, Any]) -> bool:
    """One Outbox item into its session's inbox folder, its payload exactly as it came. False when already there."""
    key = f"ob{int(item['outbox_id'])}"
    folder = inbox_dir() / sid
    if any((folder / f"{key}.{ext}").exists() for ext in ("json", "taken", "waking", "failed")):
        return False
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    ids = payload.get("ids") if isinstance(payload.get("ids"), dict) else {}
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{key}.tmp"
    tmp.write_text(json.dumps({"outbox_id": int(item["outbox_id"]), "payload": payload, "owed": bool(item.get("owed")),
                               "id": ids.get("proof"), "n": ids.get("review"),
                               "caption": (payload.get("proof") or {}).get("caption") or "",
                               "session_id": sid, "written_at": time.time()}, ensure_ascii=False))
    os.replace(tmp, folder / f"{key}.json")
    return True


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
        if rec is None or not at_rest(rec):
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
            text = render(entry["payload"]) if isinstance(entry.get("payload"), dict) else str(entry.get("text") or "")
            out = _relay(sid, text)
            if out.get("ok"):
                os.rename(waking, folder / f"{key}.taken")
                wakes.pop(key, None)
                if entry.get("owed"):
                    _owe(sid, entry)
                _ack(entry, "delivered", sid, how="message")
                _log(f"wake {key}: delivered as a message")
            else:
                n = int(tries.get("n") or 0) + 1
                why = str(out.get("reason") or "the relay did not confirm")[:160]
                wakes[key] = {"n": n, "next": now + WAKE_BACKOFF_S * n}
                if n >= WAKE_MAX_TRIES and entry.get("outbox_id"):
                    os.rename(waking, folder / f"{key}.failed")
                    _ack(entry, "failed", sid, reason=f"the idle session could not be woken ({why})")
                else:
                    os.rename(waking, path)
                    if entry.get("outbox_id"):
                        _ack(entry, "retry", sid, reason=why)
                _log(f"wake {key}: failed ({why}); try {n} of {WAKE_MAX_TRIES}")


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
                if name.endswith((".taken", ".tmp", ".acted", ".withdrawn")) and path.stat().st_mtime < cutoff:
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
    acks = _drain("acks")
    payload = {"host": me, "claims": _drain("claims"), "reports": [a for a in acks if a.get("outbox_id")],
               "deliveries": [a for a in acks if not a.get("outbox_id")]}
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
    if answer.get("ok") and "items" in answer:
        _carry(answer, reg, me, gone, report)
    for review in answer.get("pending") or [] if answer.get("ok") and "items" not in answer else []:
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
        _owe_given(answer.get("given"), reg)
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


def _carry(answer: Dict[str, Any], reg: Dict[str, Dict[str, Any]], me: str, gone: Dict[str, Any],
           report: List[Dict[str, Any]]) -> None:
    """The loop's items for this machine's sessions: each into its session's inbox (reported sent), or reported failed
    when its session has ended; an item whose session had ended and runs again is reported for requeue."""
    for item in answer.get("items") or []:
        try:
            rid = int(item["outbox_id"])
            sid = str(item.get("session_id") or "")
        except (KeyError, TypeError, ValueError):
            continue
        key = f"ob{rid}"
        if not _SID.fullmatch(sid) or (item.get("host") and item["host"] != me):
            continue
        entry = {"outbox_id": rid}
        folder = inbox_dir() / sid
        taken = folder / f"{key}.taken"
        if taken.exists():
            # Delivered here, but the server has not recorded it yet (a report lost on the way): report it again.
            if time.time() - taken.stat().st_mtime > ROUND_S * 3:
                _ack(entry, "delivered", sid, how="again")
            continue
        if sid not in reg:
            if key not in gone:
                reason = f"the session has ended (no running Claude Code process for it on {me})"
                _ack(entry, "failed", sid, reason=reason)
                gone[key] = time.time()
                report.append({"outbox_id": rid, "failed": sid})
                _log(f"item {key}: failed, the session has ended")
            continue
        gone.pop(key, None)
        ids = (item.get("payload") or {}).get("ids") or {}
        legacy = folder / f"{ids.get('proof')}.{ids.get('review')}"
        if Path(f"{legacy}.taken").exists():
            _ack(entry, "delivered", sid, how="before the change-over")   # given here under the older answer
            continue
        if any(Path(f"{legacy}.{ext}").exists() for ext in ("json", "waking")):
            _ack(entry, "sent", sid, how="before the change-over")        # waiting here under the older answer
            continue
        if _write_item(sid, item):
            _ack(entry, "sent", sid)
            report.append({"outbox_id": rid, "inbox": sid, "status": reg[sid].get("status") or ""})
            _log(f"item {key}: into the inbox of a {reg[sid].get('status') or 'running'} session")
        elif item.get("status") == "queued" and (folder / f"{key}.json").exists():
            _ack(entry, "sent", sid, how="again")
    for item in answer.get("ended") or []:
        try:
            rid, sid = int(item["outbox_id"]), str(item.get("session_id") or "")
        except (KeyError, TypeError, ValueError):
            continue
        if sid in reg:
            _ack({"outbox_id": rid}, "requeue", sid, reason="the session is running again")
            gone.pop(f"ob{rid}", None)
            report.append({"outbox_id": rid, "requeue": sid})
    _withdraw(answer, report)


def _withdraw(answer: Dict[str, Any], report: List[Dict[str, Any]]) -> None:
    """A copy written here for an item the server no longer lists as waiting (the gateway's relay delivered it, or it
    closed otherwise): withdrawn unread, so a session is never given one item twice."""
    listed = set()
    for item in list(answer.get("items") or []) + list(answer.get("ended") or []):
        try:
            listed.add(int(item["outbox_id"]))
        except (KeyError, TypeError, ValueError):
            continue
    for folder in _dirs():
        for name in _names(folder):
            if not (name.startswith("ob") and name.endswith(".json") and name[2:-5].isdigit()):
                continue
            if int(name[2:-5]) in listed:
                continue
            try:
                os.replace(folder / name, folder / (name[:-5] + ".withdrawn"))
            except OSError:
                continue                  # a hook took it meanwhile: it was given here, and reported so
            report.append({"outbox_id": int(name[2:-5]), "withdrawn": folder.name})
            _log(f"item {name[:-5]}: withdrawn, the server no longer lists it (delivered another way)")


def _owe_given(owed: Any, reg: Dict[str, Dict[str, Any]]) -> None:
    """An Approve given to a session here by the gateway's relay is held at Stop like one the hooks gave: its `.owed`
    file, kept until it is acted on (never raised again once acted on)."""
    for o in owed if isinstance(owed, list) else []:
        if not isinstance(o, dict):
            continue
        sid = str(o.get("session_id") or "")
        try:
            key = f"{o['id']}.{int(o['n'])}"
        except (KeyError, TypeError, ValueError):
            continue
        if not _SID.fullmatch(sid) or sid not in reg or not _KEY.fullmatch(key):
            continue
        folder = inbox_dir() / sid
        if any((folder / f"{key}.{ext}").exists() for ext in ("owed", "acted")):
            continue
        folder.mkdir(parents=True, exist_ok=True)
        _owe(sid, {"id": o["id"], "n": int(o["n"]), "caption": o.get("caption") or ""})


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
