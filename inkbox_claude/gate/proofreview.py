"""Approve, Disapprove or Comment on a proof; every tap ends as an event in the event inbox.

Every photo or clip proof sent through the local route (gate/localproof.py) carries three buttons under it:
Approve, Disapprove and Comment (2026-12-14). Only the owner's own taps and words count; anyone else's tap
is refused and changes nothing (Telegram's own record of who tapped).

A proof may carry one on-approve action, declared by whoever sends it, so that his Approve is consent to
exactly that action and nothing else:

* a checklist box to tick (`tick`: the start of the deliverable's title and of the box's text; gate/tickbox.py
  ticks it as his own Telegram account, in the owner-account reader's virtualenv, one at a time);
* or a plain action in words (`on_approve`: "send the drafted follow-up Tue 8:00 AM", "merge the PR"), named
  on the photo itself under the caption ("On Approve: ...").

Every tap takes the same path (2026-12-14, the owner: "comment sends an event to the followup queue which
goes back to the event inbox and then the event has the comment attached for the runner", and "for some
approves, an additional action needs to be done, so it needs to get sent to the follow up queue and then back
into the event inbox"). The review is put on the gateway's own follow-up queue (the followups table, kind
"proof", the same queue that holds remind and check-back follow-ups), due at once; the queue releases it into
the event inbox as a timer event like any other follow-up, and that event carries the review attached (the
proof's caption and what it shows, its box, its on-approve action, who sent it, his words). When the inbox
reaches it, the Decide step for proof reviews (run_review, code) routes it:

* Approve with no on-approve action: recorded as done; no run starts.
* Approve with a box to tick: the tick (gate/tickbox.py), shown on the photo ("Ticked: <box>", or what went
  wrong with Try again). Zero or several matching boxes tick nothing; Approve on an item already ticked does
  nothing and says so.
* Approve with an action in words, Comment, and Disapprove with his answer: when the proof came from a
  Blatbot request or task, one new request of his on that task (its ledger is the run's context), carrying
  the review: do that one approved action, or make the change his words ask for. It runs through every rule
  of the gate as his own request. When the proof came from outside Blatbot (a local session, or no sender
  named), Blatbot does not attempt it: the event stays open in the inbox (status "open"), addressed to that
  session, and is shown with the proof in `localproof.py --reviews`; a later proof sent with `fixes: <id>`
  closes it. When that proof names the Claude Code session that sent it (its id and machine, given at the send
  or claimed right after it by that machine), the machine's own job takes each decided review into that session
  by itself and reports back; the review records whether it reached the session, and when (2026-12-15, the
  owner: "make sure that comments actually make it back to the session"). See "back to the session" below and
  gate/proofinbox.py.
* Disapprove with no answer in ANSWER_WINDOW_S: the same event, "disapproved, no detail", left open.

The taps. Approve: as above (the buttons become "Ticking", then the outcome, or "Approved"). Disapprove:
nothing is ticked, the buttons become "Disapproved", and one short question goes to him as a reply to the
photo: what should change. Comment: nothing changes on the proof; one short question goes to him as a reply
to the photo. His answer to either is taken from a reply on the photo or on the question always; from his
next message otherwise only when the question is the last thing said in the chat and it answers it (the
same answer judgment a run's question uses). An unrelated message is handled as a new message and the
question stays open. Any other reply on the photo is judged first (2026-12-15): only feedback on the work it
shows is kept as his comment; a question about it, where it came from or what it is, a new request, and an
undecided judgment are his normal message, answered by a run that has the proof's record in context
(context_lines, through gate/sentcontext.py) and can still keep his words as a comment (proof_comment). What is
kept is his words alone, and the line back says what happened to them (kept_line), never a bare "Noted.". One event per tap: a repeated tap on a settled proof says where it stands and enters
nothing, and a tick in progress is never started twice.

Storage. Telegram callback data holds 64 bytes, so a button carries only `tick:<id>:<action>` (a approve,
d disapprove, c comment, s status); the item (deliverable, box, checklist bot, on-approve action, sender, the
photo's message, its state, its reviews and his comments) is kept in the gateway's database (the settings
table, PROOF_TICK:<id>), never pruned, and readable beside the proof with `localproof.py --reviews`. The
outcome and comments are also written into the photo's own Outbox row (meta `proof_review`).

These buttons are not stalebuttons.ACTION buttons: this module settles them itself, on the photo (an
edit of its buttons only; its caption is never touched) and in the stored copy.

The checklist bot comes from the request (`tick.bot`) or the instance's private setup
(private/prooftick.yaml, key `bot`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import instance

logger = logging.getLogger(__name__)

PREFIX = "tick:"
STATE_KEY = "PROOF_TICK:"
_DATA_RE = re.compile(r"^tick:([0-9a-f]{8}):([adcs])$")
TEXT_MAX = 200
ACTION_MAX = 300
SESSION_MAX = 80
HOST_MAX = 40
_SESSION_ID_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{3,79}")
DELIVERY_DAYS = 7                  # a session's reviews older than this are no longer offered for delivery
DELIVERY_STATES = ("delivered", "undelivered")
ANSWER_WINDOW_S = 24 * 3600        # how long a Disapprove or Comment question waits for his words
TAP_WAIT_S = 10.0                  # how long a tap waits for the tick before it is answered
TICK_TIMEOUT_S = 60.0
FOLLOWUP_KIND = "proof"            # the follow-up queue's kind for a review (manager._run_followup)
VERDICTS = ("approve", "disapprove", "comment")

# The tick itself. Tests replace it; the default runs gate/tickbox.py through the reader's transport.
Runner = Callable[[Dict[str, Any]], Any]
_runner: Optional[Runner] = None
_locks: Dict[str, asyncio.Lock] = {}
_tasks: set = set()
_inflight: set = set()             # proofs whose tick was handed to the queue and has not ended yet
_settled: Dict[str, asyncio.Event] = {}

REASONS = {
    "no_deliverable": ("no such checklist", "no checklist starts with “{d}”"),
    "no_box": ("no such box", "no open box starts with “{b}”"),
    "several_boxes": ("several boxes match", "more than one box starts with “{b}”"),
    "unconfirmed": ("not confirmed", "the tap went in but the checklist does not show it ticked yet"),
    "error": ("could not reach it", "the Telegram account could not be reached"),
}


class Refused(ValueError):
    """A tick target that cannot go with this proof (the reason is safe to show the caller)."""


def set_runner(fn: Optional[Runner]) -> None:
    global _runner
    _runner = fn


async def _run_tick(args: Dict[str, Any]) -> Dict[str, Any]:
    if _runner is not None:
        out = _runner(args)
        return await out if asyncio.iscoroutine(out) else out
    from . import tgread
    transport = tgread._get_transport()
    if not hasattr(transport, "_run"):
        return {"result": "error", "detail": "the owner-account reader is not set up"}
    script = ("import runpy, sys; sys.argv = ['tickbox', sys.argv[1]]; "
              f"runpy.run_path({str(Path(__file__).with_name('tickbox.py'))!r}, run_name='__main__')")
    try:
        return await transport._run(script, args, timeout=TICK_TIMEOUT_S)
    except tgread.ReaderError as exc:
        return {"result": "error", "detail": str(exc)[:200]}


# --- the item -------------------------------------------------------------------------------------

def _load(store: Any, token: str) -> Optional[Dict[str, Any]]:
    try:
        raw = store.settings().get(STATE_KEY + token)
        item = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None
    return item if isinstance(item, dict) else None


def _save(store: Any, token: str, item: Dict[str, Any]) -> None:
    item = {k: v for k, v in item.items() if k != "id"}
    store.set_setting(STATE_KEY + token, json.dumps(item, default=str))
    # A comment, a Disapprove or a settled proof: the to-do log hears it at once (gate/todos.py).
    notify = getattr(store, "notify_change", None)
    if callable(notify):
        notify("proof", token)


def items(store: Any) -> List[Dict[str, Any]]:
    """Every proof that carries the buttons, newest first, each with its id."""
    out = []
    for name, raw in store.settings().items():
        if not name.startswith(STATE_KEY):
            continue
        try:
            item = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(item, dict):
            out.append(dict(item, id=name[len(STATE_KEY):]))
    return sorted(out, key=lambda i: float(i.get("at") or 0), reverse=True)


def target_of(payload: Any) -> Optional[Dict[str, str]]:
    """The tick target a proof request carries, checked, or None when it carries none."""
    raw = payload.get("tick") if isinstance(payload, dict) else None
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise Refused("tick must be an object with a deliverable and a box")
    deliverable = " ".join(str(raw.get("deliverable") or "").split())
    box = " ".join(str(raw.get("box") or "").split())
    if not deliverable or not box:
        raise Refused("tick needs both the deliverable's title start and the box's text start")
    if len(deliverable) > TEXT_MAX or len(box) > TEXT_MAX:
        raise Refused(f"the deliverable and the box are at most {TEXT_MAX} characters each")
    bot = str(raw.get("bot") or "").strip().lstrip("@") or str(instance.private("prooftick", "bot", "") or "").strip().lstrip("@")
    if not bot:
        raise Refused("no checklist bot is set up for ticking")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", bot):
        raise Refused("the checklist bot must be a Telegram username")
    return {"deliverable": deliverable, "box": box, "bot": bot}


def action_of_payload(payload: Any) -> str:
    """The on-approve action in words a proof request declares ("" when none), checked."""
    raw = payload.get("on_approve") if isinstance(payload, dict) else None
    if isinstance(raw, dict):
        raw = raw.get("action")
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        raise Refused("on_approve must be the action in words")
    action = " ".join(raw.split())
    if len(action) > ACTION_MAX:
        raise Refused(f"the on-approve action is at most {ACTION_MAX} characters")
    return action


def call_of_payload(payload: Any) -> Optional[Dict[str, Any]]:
    """The exact call an on-approve action declares (`on_approve: {"action": words, "call": {"tool", "args"}}`),
    checked, or None. His Approve is then the yes for that one call (gate/approvedcall.py)."""
    raw = payload.get("on_approve") if isinstance(payload, dict) else None
    if not isinstance(raw, dict) or raw.get("call") in (None, "", {}):
        return None
    from . import approvedcall
    try:
        call = approvedcall.check(raw.get("call"))
    except approvedcall.Refused as exc:
        raise Refused(str(exc)) from exc
    if call is not None and not " ".join(str(raw.get("action") or "").split()):
        raise Refused("an on-approve call needs the action in words too, for the card")
    return call


def source_of(store: Any, payload: Any) -> Dict[str, Any]:
    """Who sent the proof: a Blatbot request ({"request_id"}), a Blatbot task ({"task_id"}), or a session outside
    Blatbot ({"session"}); {} when it names none. A request or task that does not exist is refused."""
    raw = payload.get("from") if isinstance(payload, dict) else None
    raw = dict(raw) if isinstance(raw, dict) else {}
    for key in ("request_id", "task_id", "session"):
        if isinstance(payload, dict) and payload.get(key) not in (None, "") and key not in raw:
            raw[key] = payload[key]
    raw = {{"request": "request_id", "task": "task_id"}.get(k, k): v for k, v in raw.items()}
    out: Dict[str, Any] = {}
    for key in ("request_id", "task_id"):
        if raw.get(key) in (None, "", 0, "0"):
            continue
        try:
            n = int(raw[key])
        except (TypeError, ValueError):
            raise Refused(f"{key} must be a number")
        found = store.get_request(n) if key == "request_id" else store.get_task(n)
        if not found:
            raise Refused(f"there is no {'request' if key == 'request_id' else 'task'} {n}")
        out[key] = n
    session = " ".join(str(raw.get("session") or "").split())
    if session:
        if len(session) > SESSION_MAX:
            raise Refused(f"the session name is at most {SESSION_MAX} characters")
        out["session"] = session
    out.update(_session_ids(raw))
    return out


def _session_ids(raw: Dict[str, Any]) -> Dict[str, str]:
    """The session's own id, the machine it runs on and, for a proof a subagent sent, that subagent: checked."""
    out: Dict[str, str] = {}
    sid = str(raw.get("session_id") or "").strip()
    if sid:
        if not _SESSION_ID_RE.fullmatch(sid):
            raise Refused("the session id is 4 to 80 letters, digits, dots, dashes or underscores")
        out["session_id"] = sid
    for key, limit in (("host", HOST_MAX), ("agent", SESSION_MAX)):
        val = " ".join(str(raw.get(key) or "").split())
        if val:
            if len(val) > limit:
                raise Refused(f"the {key} is at most {limit} characters")
            out[key] = val
    return out


def new_item(store: Any, target: Dict[str, str], *, caption: str, about: str, kind: str, chat: str,
             source: Optional[Dict[str, Any]] = None, on_approve: str = "",
             on_approve_call: Optional[Dict[str, Any]] = None, live: bool = False) -> str:
    token = secrets.token_hex(4)
    while _load(store, token) is not None:
        token = secrets.token_hex(4)
    _save(store, token, {**target, "caption": caption, "about": about, "kind": kind, "chat": str(chat),
                         "message_id": "", "outbox_id": None, "status": "sending", "at": time.time(),
                         "comments": [], "history": [], "reviews": [], "from": dict(source or {}),
                         "on_approve": on_approve or "", "on_approve_call": on_approve_call or None,
                         **({"live": True} if live else {})})
    return token


def sent(store: Any, token: str, message_id: str, outbox_id: Any) -> None:
    """The photo went out: the item now waits for his tap."""
    item = _load(store, token)
    if item is None:
        return
    item.update(message_id=str(message_id or ""), outbox_id=outbox_id, status="open")
    _save(store, token, item)
    _to_outbox(store, item)


def failed_to_send(store: Any, token: str) -> None:
    item = _load(store, token)
    if item is not None:
        _save(store, token, dict(item, status="unsent"))


def set_pictures(store: Any, token: str, pictures: List[Dict[str, Any]]) -> None:
    """The pictures of a deliverable of several (localproof.send_many), in order: each with its caption, its own
    message (or why it failed) and its Outbox row. The item's buttons are on a message of their own."""
    item = _load(store, token)
    if item is None:
        return
    item["pictures"] = [{k: p.get(k) for k in ("n", "file", "caption", "kind", "message_id", "outbox_id", "failed")}
                        for p in pictures]
    _save(store, token, item)


def message_ids(item: Dict[str, Any]) -> List[str]:
    """Every message the item owns: the one with the buttons and, for a deliverable of several, each picture's.
    A reply to any of them is his comment on the item."""
    out = [str(item.get("message_id") or "")]
    out += [str(p.get("message_id") or "") for p in item.get("pictures") or [] if isinstance(p, dict)]
    return [m for m in out if m]


def _pictures_line(item: Dict[str, Any]) -> str:
    """For a deliverable of several: its pictures by caption, in order ("" for a single proof)."""
    pics = [p for p in item.get("pictures") or [] if isinstance(p, dict)]
    if not pics:
        return ""
    shown = "; ".join(" ".join(str(p.get("caption") or p.get("file") or "").split())[:80]
                      + (" (not sent)" if p.get("failed") else "") for p in pics)
    return f"{len(pics)} pictures: {shown}"


def caption_line(action: str, call: Optional[Dict[str, Any]] = None) -> str:
    """The line under the caption that names what Approve does, so his tap is consent to exactly that: the action,
    and for a declared call who it reaches and when."""
    if not action:
        return ""
    from . import approvedcall
    words = approvedcall.card_words(call) if call else ""
    return f"On Approve: {action}" + (f" · {words}" if words else "")


# --- the buttons ----------------------------------------------------------------------------------

def _b(label: str, token: str, action: str) -> Dict[str, str]:
    return {"text": label, "callback_data": f"{PREFIX}{token}:{action}"}


def _short(text: str, limit: int = 40) -> str:
    """A label that fits a button: whole words, never a cut mark."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    words, out = text.split(), ""
    for w in words:
        if len(out) + len(w) + 1 > limit:
            break
        out = f"{out} {w}".strip()
    return out or text[:limit]


def buttons(token: str, item: Dict[str, Any]) -> list:
    status = item.get("status")
    if status == "ticked":
        return [[_b(f"Ticked: {_short(item.get('box'))}", token, "s")]]
    if status == "approved":
        return [[_b("Approved", token, "s")]]
    if status == "ticking":
        return [[_b("Ticking", token, "s")]]
    if status == "disapproved":
        return [[_b("Disapproved", token, "s")]]
    if status == "failed":
        short = REASONS.get(str(item.get("result") or ""), REASONS["error"])[0]
        return [[_b(f"Not ticked: {short}", token, "s")],
                [_b("Try again", token, "a"), _b("Disapprove", token, "d"), _b("Comment", token, "c")]]
    return [[_b("Approve", token, "a"), _b("Disapprove", token, "d"), _b("Comment", token, "c")]]


def reason(item: Dict[str, Any]) -> str:
    long = REASONS.get(str(item.get("result") or ""), REASONS["error"])[1]
    return "Not ticked: " + long.format(d=item.get("deliverable") or "", b=item.get("box") or "") + "."


def has_target(item: Dict[str, Any]) -> bool:
    """Whether the proof names a checklist box to tick on Approve."""
    return bool(item.get("deliverable") and item.get("box"))


def on_approve(item: Dict[str, Any]) -> Dict[str, Any]:
    """The proof's on-approve action: {"kind": "tick"}, {"kind": "run", "action": words}, or {} for none."""
    if has_target(item):
        return {"kind": "tick", "deliverable": item.get("deliverable"), "box": item.get("box")}
    if item.get("on_approve"):
        act: Dict[str, Any] = {"kind": "run", "action": str(item["on_approve"])}
        if isinstance(item.get("on_approve_call"), dict):
            act["call"] = item["on_approve_call"]
        return act
    return {}


def _what(item: Dict[str, Any]) -> str:
    return str(item.get("box") or "") if has_target(item) else "this"


def question_for(item: Dict[str, Any], kind: str = "disapprove") -> str:
    if kind == "comment":
        return f"What is your comment on {item.get('box')}?" if has_target(item) else "What is your comment on this?"
    if has_target(item):
        return f"What should change in {item.get('box')} before it is ticked?"
    return "What should change in this?"


def status_line(item: Dict[str, Any]) -> str:
    status = item.get("status")
    if status == "approved":
        return "Approved."
    if status == "ticked":
        return f"Already ticked: {item.get('box')}."
    if status == "ticking":
        return f"Ticking {item.get('box')}."
    if status == "disapproved":
        return "Disapproved. Nothing was ticked."
    if status == "failed":
        return reason(item)
    return "Waiting for Approve or Disapprove."


def _to_outbox(store: Any, item: Dict[str, Any], keyboard: Optional[list] = None) -> None:
    """The photo's stored copy: its buttons as shown, and the review beside the proof."""
    rid = item.get("outbox_id")
    if not rid or not hasattr(store, "get_outbox"):
        return
    try:
        row = store.get_outbox(int(rid))
        if not row:
            return
        meta = json.loads(row.get("meta_json") or "{}")
        if keyboard is not None:
            meta["telegram_buttons"] = keyboard
        meta["proof_review"] = {"deliverable": item.get("deliverable"), "box": item.get("box"),
                                "status": item.get("status"), "result": item.get("result") or "",
                                "on_approve": item.get("on_approve") or "",
                                "comments": [c.get("text") for c in item.get("comments") or []]}
        if _session_sent(item):
            # A session outside Blatbot sent it: who, and where each of his reviews went (sentcontext shows it).
            meta["proof_review"]["from"] = {k: v for k, v in (item.get("from") or {}).items()
                                            if k in ("session", "session_id", "host")}
            meta["proof_review"]["reviews"] = [{"verdict": r.get("verdict"), "comment": r.get("words") or "",
                                                "state": r.get("state"), "delivery": delivery_of(item, r),
                                                **({"acted": r["acted"]} if r.get("acted") else
                                                   {"owed": True} if owed(item, r) else {})}
                                               for r in item.get("reviews") or []]
        store.set_outbox_meta(int(rid), meta)
    except Exception as exc:  # noqa: BLE001 -- the review itself is kept in its own row
        logger.warning("[proofreview] stored copy not updated: %s", type(exc).__name__)


async def _show(manager: Any, token: str, item: Dict[str, Any]) -> None:
    """The photo's buttons become the item's state (on Telegram and in the stored copy)."""
    from .. import telegram
    keyboard = buttons(token, item)
    _to_outbox(manager.store, item, keyboard)
    try:
        await telegram.edit_buttons(item.get("chat"), item.get("message_id"), keyboard)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] could not change the buttons on a proof: %s", type(exc).__name__)


def _record(item: Dict[str, Any], what: str, **extra: Any) -> None:
    item.setdefault("history", []).append({"at": time.time(), "what": what, **extra})


# --- a review into the follow-up queue, and from there into the event inbox -----------------------

def _review_of(item: Dict[str, Any], n: int) -> Optional[Dict[str, Any]]:
    return next((r for r in item.get("reviews") or [] if int(r.get("n") or 0) == int(n)), None)


def _body(item: Dict[str, Any], review: Dict[str, Any]) -> str:
    """The inbox row's text: the verdict, the proof and his words."""
    caption = " ".join(str(item.get("caption") or "the proof").split())[:120]
    if _pictures_line(item):
        caption = f"{caption} ({_pictures_line(item)[:300]})"
    verdict = review.get("verdict")
    if verdict == "approve":
        act = on_approve(item)
        then = (f" Tick: {item.get('box')}." if act.get("kind") == "tick"
                else f" On Approve: {act['action']}." if act.get("kind") == "run" else "")
        return f"Approved: {caption}.{then}"
    head = "Disapproved" if verdict == "disapprove" else "Comment"
    words = review.get("words") or ("No detail." if verdict == "disapprove" else "")
    return f"{head}: {caption}. {words}".strip()


def event_meta(store: Any, row: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """What a proof review's follow-up carries into the event inbox: the review attached for the runner (the
    proof, its box, its on-approve action, who sent it, his words), and the inbox row's text."""
    found = _find(store, int(row.get("id") or 0))
    if found is None:
        return {}, ""
    token, item, review = found
    proof = {"id": token, "n": review["n"], "verdict": review["verdict"], "comment": review.get("words") or "",
             "caption": item.get("caption") or "", "about": item.get("about") or "",
             "deliverable": item.get("deliverable") or "", "box": item.get("box") or "",
             "on_approve": on_approve(item), "from": dict(item.get("from") or {})}
    if item.get("pictures"):
        proof["pictures"] = _pictures_of(item)
    return {"proof": proof}, _body(item, review)


def _find(store: Any, followup_id: int) -> Optional[Tuple[str, Dict[str, Any], Dict[str, Any]]]:
    if not followup_id:
        return None
    for item in items(store):
        for review in item.get("reviews") or []:
            if int(review.get("followup_id") or 0) == followup_id:
                token = item.pop("id")
                return token, item, review
    return None


async def _enter(manager: Any, token: str, verdict: str, words: str = "") -> Optional[Dict[str, Any]]:
    """One review (one tap, or his words after one) onto the follow-up queue, due at once, and released from
    there into the event inbox. With the follow-up queue off it is decided here at once. Returns the review."""
    store = manager.store
    item = _load(store, token)
    if item is None:
        return None
    reviews = item.setdefault("reviews", [])
    review = {"n": len(reviews) + 1, "verdict": verdict, "words": words, "at": time.time(), "state": "queued"}
    reviews.append(review)
    if verdict == "approve" and has_target(item):
        item["ticking_review"] = review["n"]
    _save(store, token, item)
    from .manager import OWNER_THREAD
    row: Optional[Dict[str, Any]] = None
    if getattr(store, "followups_available", False):
        source = item.get("from") or {}
        rid = int(source.get("request_id") or 0)
        tid = int(source.get("task_id") or 0) or int((store.task_id_for_request(rid) if rid else 0) or 0)
        try:
            from . import goals
            fid = goals._insert(store, "INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,"
                                       "note,status,created_at,kind) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (tid, rid, OWNER_THREAD, instance.OWNER_FIRST, "[]", time.time(),
                                 _body(item, review)[:500], "pending", time.time(), FOLLOWUP_KIND))
            item = _load(store, token) or item
            got = _review_of(item, review["n"])
            if got is not None:
                got["followup_id"] = fid
                review = got
            _save(store, token, item)
            row = store.get_followup(fid)
        except Exception as exc:  # noqa: BLE001 -- decided at once instead
            logger.warning("[proofreview] a review could not go on the follow-up queue: %s", type(exc).__name__)
            row = None
    if row is not None and store.mark_followup_fired(int(row["id"])):
        release = getattr(manager, "release_followup", None)
        if callable(release) and release(row):
            logger.info("[proofreview] a %s went on the follow-up queue and into the event inbox", verdict)
            return review
        await manager._run_followup(row)
        return review
    await decide(manager, token, int(review["n"]))
    return review


def _source(store: Any, item: Dict[str, Any]) -> Tuple[int, Any]:
    """(task id, request) of the Blatbot work that sent the proof; (0, None) when it came from outside."""
    source = item.get("from") or {}
    req = None
    if source.get("request_id"):
        req = store.get_request(int(source["request_id"]))
        tid = store.task_id_for_request(req.id) if req is not None else None
        if tid:
            return int(tid), req
    if source.get("task_id"):
        task = store.get_task(int(source["task_id"]))
        if task:
            return int(task["id"]), req
    return 0, None


def _sender_of(item: Dict[str, Any]) -> str:
    source = item.get("from") or {}
    if source.get("session"):
        return str(source["session"])
    if source.get("session_id"):
        return f"session {str(source['session_id'])[:8]}"
    return "a local session"


def _prompt(item: Dict[str, Any], review: Dict[str, Any]) -> str:
    who = instance.OWNER_FIRST
    caption = " ".join(str(item.get("caption") or "").split())
    proof = f"The proof: {caption}" + (f" ({item.get('about')})" if item.get("about") else "") + "."
    if _pictures_line(item):
        proof += f" It is one deliverable of {_pictures_line(item)}."
    if has_target(item):
        proof += f" Checklist: {item.get('deliverable')}, box {item.get('box')}."
    if review["verdict"] == "approve":
        call = on_approve(item).get("call")
        exact = ("" if not call else
                 f"\n\nIt is this one call, exactly as written (his Approve is the yes for this call only; any other "
                 f"call, or this one with other arguments, is asked as usual): tool {call['tool']} with arguments "
                 f"{json.dumps(call.get('args') or {}, ensure_ascii=False, default=str)}")
        return (f"{who} approved the proof sent for this task. On Approve, exactly this was to be done: "
                f"{on_approve(item).get('action')}{exact}\n\n{proof}\n\n"
                "Do that one action and nothing else, as it is stated. If it cannot be done exactly as stated, do "
                "nothing and say why.")
    what = "disapproved it" if review["verdict"] == "disapprove" else "commented on it"
    return (f"{who} reviewed the proof sent for this task and {what}. His words: \"{review.get('words')}\"\n\n"
            f"{proof}\n\nMake the change his words ask for on this task, then send a new proof of the result.")


def _start(manager: Any, token: str, item: Dict[str, Any], review: Dict[str, Any], task_id: int, base: Any) -> Any:
    """One request of his on the task the proof came from, carrying the review; started in the background."""
    from .scopes import DEFAULT_SCOPES
    store = manager.store
    chat = str(item.get("chat") or "")
    scopes = list(base.scopes) if base is not None and base.scopes else (store.scopes_for_task(task_id)
                                                                         or list(DEFAULT_SCOPES))
    prompt = _prompt(item, review)
    said = (review.get("words") if review["verdict"] != "approve"
            else f"Approve: {on_approve(item).get('action')}")
    req, _created = store.create_request_once(
        chat_id=f"tg:{chat}", sender=f"telegram:{chat}", sender_name=instance.OWNER_FIRST, mode="telegram",
        subject="", original_message=str(said or ""),
        summary=_short(f"{'Proof approved' if review['verdict'] == 'approve' else 'Change after review'}: "
                       f"{item.get('caption') or ''}", 80),
        scopes=scopes, prompt=prompt, state="approved", task_id=task_id, bypass_dedupe=True)
    store.set_state(req.id, "approved", status={"proof_review": {"id": token, "n": review["n"],
                                                                "verdict": review["verdict"]}})
    call = on_approve(item).get("call") if review["verdict"] == "approve" else None
    if call:
        # His Approve is the yes for this one call on this one request (gate/approvedcall.py).
        from . import approvedcall
        approvedcall.bind(store, req.id, call, proof=token, review=int(review["n"]))
    req = store.get_request(req.id) or req
    store.task_event(task_id, "request", f"{_body(item, review)} [scopes: {', '.join(scopes)}]",
                     chat_id=req.chat_id, request_id=req.id, state="running")
    work = asyncio.get_running_loop().create_task(manager.execute(req), name="proof-review")
    _tasks.add(work)
    work.add_done_callback(_tasks.discard)
    return req


async def decide(manager: Any, token: str, n: int) -> str:
    """The Decide step for a proof review (code): "done" or "open". Never runs anything twice for one review."""
    store = manager.store
    item = _load(store, token)
    review = _review_of(item or {}, n)
    if item is None or review is None:
        return "done"
    if review.get("state") not in ("queued", None):
        return "open" if review.get("state") == "open" else "done"
    verdict, act = review["verdict"], on_approve(item)
    task_id, base = _source(store, item)
    note = ""
    if verdict == "approve" and act.get("kind") == "tick":
        end = await _do_tick(manager, token, n)
        state, note = "done", _answer(end)
    elif verdict == "approve" and not act:
        state, note = "done", "Approved; nothing more to do."
    elif verdict == "disapprove" and not review.get("words"):
        state, note = "open", "Disapproved, no detail."
    elif task_id:
        req = _start(manager, token, item, review, task_id, base)
        item = _load(store, token) or item
        review = _review_of(item, n) or review
        review.update(request_id=req.id, task_id=task_id)
        state, note = "started", f"Started on its task (#{req.id})."
    else:
        state, note = "open", f"Open for {_sender_of(item)}."
    item = _load(store, token) or item
    got = _review_of(item, n) or review
    got.update(state=state, note=note, decided_at=time.time())
    if state == "open":
        got["for"] = _sender_of(item)
    if review.get("request_id"):
        got.update(request_id=review["request_id"], task_id=review.get("task_id"))
    _save(store, token, item)
    _to_outbox(store, item)
    if task_id and state != "started":
        try:
            store.task_event(task_id, "note", _body(item, got), chat_id=f"tg:{item.get('chat')}", state=None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[proofreview] the review was not noted on its task: %s", type(exc).__name__)
    logger.info("[proofreview] a %s review: %s", verdict, state)
    return "open" if state == "open" else "done"


async def run_review(manager: Any, row: Dict[str, Any], *, raise_errors: bool = False) -> str:
    """The follow-up queue's handler for a proof review (manager._run_followup for kind "proof"), reached through
    the event inbox: decide it, then close the follow-up. Returns "open" when the work stays open."""
    store = manager.store
    found = _find(store, int(row.get("id") or 0))
    if found is None:
        store.finish_followup(int(row["id"]), "The proof is gone.")
        return "done"
    token, _item, review = found
    try:
        outcome = await decide(manager, token, int(review["n"]))
    except Exception as exc:
        logger.warning("[proofreview] a review could not be decided: %s", type(exc).__name__)
        store.finish_followup(int(row["id"]), f"Could not be decided ({type(exc).__name__}).", failed=True)
        if raise_errors:
            raise
        return "done"
    item = _load(store, token) or {}
    got = _review_of(item, int(review["n"])) or {}
    store.finish_followup(int(row["id"]), str(got.get("note") or outcome))
    return outcome


def _close_open(store: Any, token: str, by: str) -> None:
    """An open review answered by a later proof (`fixes`): the review and its inbox event are done."""
    item = _load(store, token)
    if item is None:
        return
    ids = []
    for review in item.get("reviews") or []:
        if review.get("state") == "open":
            review.update(state="answered", by=by, answered_at=time.time())
            if review.get("followup_id"):
                ids.append(f"followup:{int(review['followup_id'])}")
        if owed(item, review):
            review["acted"] = {"at": time.time(), "how": "fixes", "by": by}
    _save(store, token, item)
    _to_outbox(store, item)
    for sid in ids:
        try:
            from . import goals
            goals._write(store, "UPDATE inbox_events SET status='done', finished_at=? "
                                "WHERE source='timer' AND source_event_id=? AND status='open'", (time.time(), sid))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[proofreview] an open inbox event was not closed: %s", type(exc).__name__)


def answered_by(store: Any, old: str, new: str) -> bool:
    """A new proof that fixes an earlier one: the earlier one's open reviews are answered. False when unknown."""
    old = str(old or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", old) or _load(store, old) is None:
        return False
    _close_open(store, old, new)
    later = _load(store, str(new or ""))
    if later is not None:
        # What the new proof answers, kept on it: the run that reads it can say so (context_lines).
        _save(store, str(new), dict(later, fixes=old))
    return True


# --- a tap ----------------------------------------------------------------------------------------

def _lock(token: str) -> asyncio.Lock:
    held = _locks.get(token)
    if held is None:
        held = _locks[token] = asyncio.Lock()
    return held


async def _do_tick(manager: Any, token: str, n: int) -> Dict[str, Any]:
    """Tick the box once for review n (the Decide step for an Approve with a box), then show the outcome."""
    store = manager.store
    try:
        async with _lock(token):
            item = _load(store, token) or {}
            if item.get("status") != "ticking" or int(item.get("ticking_review") or 0) != int(n):
                return item           # a later tap took over, or a restart settled it: never ticked twice
            try:
                out = await _run_tick({"bot": item.get("bot"), "deliverable": item.get("deliverable"),
                                       "box": item.get("box"), "mode": "tap"})
            except Exception as exc:  # noqa: BLE001 -- shown as a failure with Try again, never lost
                logger.warning("[proofreview] tick failed: %s", type(exc).__name__)
                out = {"result": "error", "detail": type(exc).__name__}
            out = out if isinstance(out, dict) else {"result": "error"}
            result = str(out.get("result") or "error")
            item = _load(store, token) or item
            if result == "no_box" and item.get("result") == "unconfirmed":
                # The earlier tap went in and the box has since left the open boxes: it is ticked.
                result = "ticked"
                out = dict(out, detail="the box left the open boxes after the earlier tap")
            if result in ("ticked", "already_ticked"):
                item.update(status="ticked", result=result, ticked_at=time.time(), tapped=str(out.get("box") or ""))
            else:
                item.update(status="failed", result=result if result in REASONS else "error")
            _record(item, "approve", result=result, detail=str(out.get("detail") or "")[:200],
                    boxes=[str(b) for b in (out.get("boxes") or [])][:20])
            _save(store, token, item)
            logger.info("[proofreview] approve on a proof: %s", result)
            await _show(manager, token, item)
            return item
    finally:
        _inflight.discard(token)
        done = _settled.get(token)
        if done is not None:
            done.set()


async def _approve(manager: Any, token: str) -> Dict[str, Any]:
    """His Approve: onto the follow-up queue and into the event inbox. A box is ticked when the inbox reaches it
    (waited for here, so the tap can say how it went). Returns the item as it ends."""
    store = manager.store
    async with _lock(token):
        item = _load(store, token) or {}
        if item.get("status") in ("ticked", "disapproved", "approved", "ticking"):
            return item
        if not has_target(item):
            item.update(status="approved", approved_at=time.time())
            _record(item, "approve")
            _save(store, token, item)
            logger.info("[proofreview] approve on a proof with no box to tick")
            await _show(manager, token, item)
        else:
            item["status"] = "ticking"
            _save(store, token, item)
            _inflight.add(token)
            _settled[token] = asyncio.Event()
            await _show(manager, token, item)
    try:
        await _enter(manager, token, "approve")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] the Approve did not enter the inbox: %s", type(exc).__name__)
        _inflight.discard(token)
        item = _load(store, token) or {}
        if item.get("status") == "ticking":
            item.update(status="failed", result="error")
            _save(store, token, item)
            await _show(manager, token, item)
        return item
    item = _load(store, token) or {}
    if item.get("status") == "ticking" and token in _settled:
        try:
            await asyncio.wait_for(_settled[token].wait(), TICK_TIMEOUT_S + 30)
        except asyncio.TimeoutError:
            pass
        item = _load(store, token) or item
    return item


def _answer(item: Dict[str, Any]) -> str:
    if item.get("status") == "approved":
        return "Approved"
    if item.get("status") == "ticked":
        return f"Ticked: {item.get('box')}"
    if item.get("status") == "failed":
        return reason(item)
    return status_line(item)


async def _ask(manager: Any, token: str, item: Dict[str, Any], kind: str) -> None:
    """The one short question after Disapprove or Comment, as a reply to the photo."""
    store = manager.store
    item["asking"] = {"kind": kind, "at": time.time()}
    _save(store, token, item)
    question = question_for(item, kind)
    from . import localproof
    from .manager import OWNER_THREAD
    try:
        target, mode, meta = localproof._owner_chat(manager)
    except Exception:  # noqa: BLE001
        return
    meta.update({"_prepared_exact": True, "telegram_reply_to": item.get("message_id"),
                 "proof_tick_question": token})
    try:
        result = await manager.send(target, question, mode, meta, chat_id=OWNER_THREAD, kind="reply",
                                    hold_exempt=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] the question after %s did not go: %s", kind, type(exc).__name__)
        return
    mid = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    item = _load(store, token) or item
    short = mid.rsplit(":", 1)[-1] if mid else ""
    item.update(question_message_id=short, question_at=time.time())
    if isinstance(item.get("asking"), dict):
        item["asking"].update(question_message_id=short)
    _save(store, token, item)


async def _disapprove(manager: Any, token: str, item: Dict[str, Any]) -> None:
    store = manager.store
    item.update(status="disapproved", disapproved_at=time.time())
    _record(item, "disapprove")
    _save(store, token, item)
    await _show(manager, token, item)
    await _ask(manager, token, item, "disapprove")


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A tap on Approve, Disapprove, Comment, Try again or the outcome. Only the owner, in his own chat, on that photo."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[proofreview] could not answer a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if (not owner or str(t.get("from_id") or "") != owner or t.get("is_bot")
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner):
        logger.info("[proofreview] a tap from someone other than the owner was refused")
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    m = _DATA_RE.match(str(t.get("data") or ""))
    token, action = m.groups() if m else ("", "")
    item = _load(manager.store, token) if m else None
    if item is None or str(item.get("message_id") or "") != str(t.get("message_id") or ""):
        await say("This is no longer available.")
        return {"result": "unknown"}
    status = item.get("status")
    if status == "ticking" and not _lock(token).locked() and token not in _inflight:
        # A tick that was cut off (a restart while it ran): it may or may not have gone in.
        item.update(status="failed", result="unconfirmed")
        _record(item, "interrupted")
        _save(manager.store, token, item)
        status = "failed"
    if action == "s":
        await say(status_line(item))
        if status != "ticking":
            await _show(manager, token, item)          # the screen matches the item again
        return {"result": "status"}
    if action == "c":
        await say("")
        _record(item, "comment asked")
        await _ask(manager, token, item, "comment")
        return {"result": "comment"}
    if status == "approved":
        await say("Already approved. Nothing changed." if action == "a" else "Already approved; it stays approved.")
        await _show(manager, token, item)
        return {"result": "already"}
    if status == "ticked":
        await say("Already ticked. Nothing changed." if action == "a" else "Already ticked; it stays ticked.")
        await _show(manager, token, item)
        return {"result": "already"}
    if status == "ticking" or _lock(token).locked() or token in _inflight:
        await say(f"Ticking {item.get('box')}.")
        return {"result": "busy"}
    if status == "disapproved":
        await say("Already disapproved. Nothing was ticked.")
        await _show(manager, token, item)
        return {"result": "already"}
    if action == "d":
        await say("Disapproved. Nothing was ticked.")
        await _disapprove(manager, token, item)
        return {"result": "disapproved"}
    work = asyncio.create_task(_approve(manager, token), name="proof-tick")
    _tasks.add(work)
    work.add_done_callback(_tasks.discard)
    done, _ = await asyncio.wait({work}, timeout=TAP_WAIT_S)
    if not done:
        # The answer cannot wait longer; the buttons show the outcome when the tick is done.
        await say(f"Ticking {item.get('box')}.")
        return {"result": "ticking"}
    end = work.result()
    await say(_answer(end))
    return {"result": end.get("status") if end.get("status") in ("ticked", "approved") else "failed"}


# --- his words after Disapprove or Comment --------------------------------------------------------

def _asking(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The question waiting for his words on this proof ({"kind", "at", ...}), or None. A proof disapproved
    before the Comment button existed waits the way it did then."""
    asking = item.get("asking")
    if isinstance(asking, dict) and asking.get("kind") in ("disapprove", "comment"):
        return asking
    if (asking is None and item.get("status") == "disapproved" and not item.get("comments")
            and not item.get("reviews")):
        return {"kind": "disapprove", "at": item.get("disapproved_at") or item.get("at"),
                "question_message_id": item.get("question_message_id") or ""}
    return None


def _waiting(store: Any) -> List[Dict[str, Any]]:
    now = time.time()
    out = []
    for i in items(store):
        asking = _asking(i)
        if asking and now - float(asking.get("at") or 0) <= ANSWER_WINDOW_S:
            out.append(i)
    return out


def _replyable(store: Any) -> List[Dict[str, Any]]:
    """Proofs a reply on the photo itself is taken as his comment on: sent within the answer window."""
    now = time.time()
    return [i for i in items(store) if i.get("message_id") and i.get("status") not in ("sending", "unsent")
            and now - float(i.get("at") or 0) <= ANSWER_WINDOW_S]


async def _answers(manager: Any, item: Dict[str, Any], words: str, question: str) -> bool:
    """Whether a message that is not a reply answers the question (the answer judgment, as for a run's
    question): clearly not is a new message; unclear or no judgment, it is taken, as it is the next thing
    he said after the question."""
    from . import taskpick
    picker = getattr(manager, "answer_judge", None)
    if picker is None or not hasattr(picker, "judge_answers"):
        return True
    asking = _asking(item) or {}
    asked = max(0.0, time.time() - float(item.get("question_at") or asking.get("at") or time.time()))
    try:
        scores = await asyncio.wait_for(picker.judge_answers(message=words, questions=[{
            "key": "Q1", "question": question, "about": f"{_what(item)} (proof: {item.get('caption') or ''})",
            "options": [], "asked_seconds_ago": asked}]), taskpick.ANSWER_TIMEOUT_S + 2)
        p = float((scores or {}).get("Q1"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] answer judgment unavailable (%s); his message is taken as the comment",
                       type(exc).__name__)
        return True
    if p < taskpick.ANSWER_NOT_MAX:
        logger.info("[proofreview] a message is not the answer to a proof's question (p=%.2f)", p)
        return False
    return True


def own_words(text: Any) -> str:
    """His words alone: never the block quoting the message he replied to (it carries the photo's file path on
    the server), nor any other routing note the gateway puts around a message."""
    from . import ownertext
    return " ".join(ownertext.strip_routing(str(text or "")).split())


JUST_SENT_S = 600                  # how recent the last proof sent must be for an unthreaded message to go with it


def just_sent(store: Any, row: Optional[Dict[str, Any]], now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The proof item (with its id) when this outbox row, the last thing sent in his chat, is a proof with the
    review buttons sent within JUST_SENT_S; None otherwise."""
    if not row:
        return None
    try:
        meta = row.get("meta_json")
        meta = meta if isinstance(meta, dict) else json.loads(meta or "{}")
    except (TypeError, ValueError):
        return None
    token = str((meta or {}).get("proof_tick") or "")
    now = time.time() if now is None else now
    if not token or now - float(row.get("sent_at") or 0) > JUST_SENT_S:
        return None
    item = _load(store, token)
    if item is None or not item.get("message_id") or item.get("status") in ("sending", "unsent"):
        return None
    return dict(item, id=token)


async def _is_feedback(manager: Any, item: Dict[str, Any], words: str, *, threaded: bool = True) -> bool:
    """Whether a reply on the photo itself, with no Disapprove or Comment question waiting, is feedback on the work
    it shows (kept as his comment). Only a clear yes is: a question about the proof, where it came from or what it
    is, a new request, an unclear judgment and no judgment at all are his normal message, answered by a run that
    has the proof's record in context (sentcontext) and can still keep his words as a comment (proof_comment)."""
    from . import taskpick
    judge = getattr(getattr(manager, "answer_judge", None), "judge_proof_feedback", None)
    if not callable(judge):
        logger.info("[proofreview] no judgment for a reply on a proof; it is his normal message")
        return False
    try:
        kw = {} if threaded else {"threaded": False}
        p = await asyncio.wait_for(judge(message=words, caption=str(item.get("caption") or ""),
                                         shows=str(item.get("about") or ""), **kw), taskpick.ANSWER_TIMEOUT_S + 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] the reply judgment failed (%s); it is his normal message", type(exc).__name__)
        return False
    if p is None:
        logger.info("[proofreview] the reply judgment could not decide; it is his normal message")
        return False
    feedback = float(p) >= taskpick.PROOF_FEEDBACK_MIN
    logger.info("[proofreview] %s a proof: p(feedback)=%.2f, %s", "a reply on" if threaded else "a message just after",
                float(p),
                "kept as his comment" if feedback else "his normal message")
    return feedback


def _sender_words(store: Any, item: Dict[str, Any]) -> str:
    """Who the proof came from, in words: the Blatbot request or task, the named session, or "" for nobody."""
    source = item.get("from") or {}
    if source.get("request_id") or source.get("task_id"):
        return "its task"
    if source.get("session") or source.get("session_id"):
        return _sender_of(item)
    return ""


def kept_line(store: Any, token: str, kind: str = "comment") -> str:
    """The one line after his comment is kept: what happened to his words, never a bare "Noted."."""
    item = _load(store, token) or {}
    review = next((r for r in reversed(item.get("reviews") or []) if r.get("verdict") == kind), {}) or {}
    who = _sender_words(store, item)
    state = review.get("state")
    if state == "started":
        line = "Kept with the proof and passed to its task."
    elif who == "its task":
        line = "Kept with the proof; it goes to its task."
    elif _session_sent(item):
        line = f"Kept with the proof and on its way to {who}; not delivered yet."
    elif who:
        line = f"Kept with the proof for {who}; not delivered to it yet."
    else:
        line = "Kept with the proof; no sender is on record, so it is not delivered anywhere yet."
    if kind == "disapprove" and has_target(item):
        line += f" {item.get('box')} stays unticked."
    return line


async def keep_comment(manager: Any, token: str, words: str, kind: str = "comment") -> str:
    """His words kept with the proof and sent on as a review (the follow-up queue into the event inbox). Returns
    the line that says what happened to them."""
    store = manager.store
    item = _load(store, token)
    if item is None:
        return ""
    asking = _asking(item)
    item.setdefault("comments", []).append({"at": time.time(), "text": words, "kind": kind})
    item["asking"] = False if asking else item.get("asking")
    _record(item, "comment")
    _save(store, token, item)
    _to_outbox(store, item)
    logger.info("[proofreview] his words on a proof were kept (%s)", kind)
    await _enter(manager, token, kind, words)
    return kept_line(store, token, kind)


async def comment(manager: Any, session: Any, text: str) -> bool:
    """His words after Disapprove or Comment, or a reply on the photo that is feedback on its work, kept with
    that item and sent on as a review. True when this message was taken as one.

    After a Disapprove or Comment tap his next reply (on the photo or on the question) is his answer, whatever
    its form. Any other reply on the photo is judged first (_is_feedback): only feedback on the work is a
    comment; a question about the proof, where it came from or what it is, or a new request, is his normal
    message and gets an answer. What is kept is his words alone (own_words)."""
    try:
        if session.in_group() or not session.is_approver() or getattr(session, "mode", "") != "telegram":
            return False
    except Exception:  # noqa: BLE001
        return False
    words = own_words(text)
    store = manager.store
    if not words:
        return False
    meta = getattr(session, "reply_meta", None) or {}
    if meta.get("reaction"):
        return False
    replied = str(meta.get("reply_to_message_id") or "").strip()
    chosen: Optional[Dict[str, Any]] = None
    if replied:
        mid = replied.rsplit(":", 1)[-1]
        waiting = _waiting(store)
        chosen = next((i for i in waiting if mid and mid in (*message_ids(i),
                                                              str((_asking(i) or {}).get("question_message_id") or ""),
                                                              str(i.get("question_message_id") or ""))), None)
        if chosen is None:
            on_photo = next((i for i in _replyable(store) if mid and mid in message_ids(i)), None)
            if on_photo is None:
                return False                  # a reply on some other message is about that message
            if not await _is_feedback(manager, on_photo, words):
                return False                  # his normal message, with the proof in context
            chosen = on_photo
    else:
        try:
            last = store.recent_sent_outbox(f"tg:{session.chat_id.removeprefix('tg:')}", 1)
        except Exception:  # noqa: BLE001
            last = []
        last_meta = json.loads((last[0].get("meta_json") or "{}")) if last else {}
        fresh = [i for i in _waiting(store) if (_asking(i) or {}).get("question_message_id")
                 or i.get("question_message_id")]
        chosen = next((i for i in fresh if last_meta.get("proof_tick_question") == i["id"]), None)
        if chosen is not None:
            question = question_for(chosen, (_asking(chosen) or {}).get("kind") or "disapprove")
            if not await _answers(manager, chosen, words, question):
                return False
        else:
            # Not a reply, and no question of ours is the last thing said: the last thing sent, when it is a proof
            # sent minutes ago, is the first candidate for what he means (2026-12-15: feedback typed right after a
            # proof was linked to an older task because a word matched).
            chosen = just_sent(store, last[0] if last else None)
            if chosen is None or not await _is_feedback(manager, chosen, words, threaded=False):
                return False                  # his normal message, with the proof first in context
    token = chosen.pop("id")
    item = _load(store, token) or chosen
    kind = (_asking(item) or {}).get("kind") or "comment"
    line = await keep_comment(manager, token, words, kind)
    await session.send_to_sender(line, role="answer", extra_meta={"_prepared_exact": True})
    return True


async def lapse(manager: Any) -> int:
    """A Disapprove whose question waited ANSWER_WINDOW_S with no answer enters as "disapproved, no detail"; a
    Comment question that waited as long simply closes. Returns how many entered. Never raises."""
    store = manager.store
    entered = 0
    now = time.time()
    try:
        for item in items(store):
            # Only a question asked since reviews entered the inbox: a proof disapproved before then is left as it was.
            asking = item.get("asking") if isinstance(item.get("asking"), dict) else None
            if not asking or now - float(asking.get("at") or 0) <= ANSWER_WINDOW_S:
                continue
            token = item.pop("id")
            item["asking"] = False
            _save(store, token, item)
            if asking.get("kind") == "disapprove":
                await _enter(manager, token, "disapprove", "")
                entered += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] the lapse check failed: %s", type(exc).__name__)
    return entered


# --- back to the session that sent it --------------------------------------------------------------
#
# A proof sent from a Claude Code session outside Blatbot carries that session (its id, its name and the machine
# it runs on). The machine's own job (gate/proofinbox.py) claims each proof its sessions send, reads the reviews
# waiting for them (`pending`), puts each into that session and reports back here when it did (`mark_delivered`).
# Blatbot never hands a review into a session itself: the record below is what it reads to say whether a
# session has its review.

def _session_sent(item: Dict[str, Any]) -> bool:
    source = item.get("from") or {}
    return bool(source.get("session_id")) and not source.get("request_id") and not source.get("task_id")


def delivery_of(item: Dict[str, Any], review: Dict[str, Any]) -> Dict[str, Any]:
    """Where one review stands on its way to the session: {"state": "pending" | "delivered" | "undelivered", ...}."""
    got = review.get("delivery")
    if isinstance(got, dict) and got.get("state") in DELIVERY_STATES:
        return dict(got)
    return {"state": "pending"} if _session_sent(item) else {}


def _delivery_shown(d: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in d.items() if k != "at"}
    if d.get("at"):
        out["at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(d["at"])))
    return out


def claim(store: Any, message_id: Any, sender: Any) -> Dict[str, Any]:
    """The session that sent the proof with this Telegram message id, named after the send by the machine it
    runs on. Only a proof that names no Blatbot request or task, and no other session, takes it."""
    mid = str(message_id or "").strip().rsplit(":", 1)[-1]
    if not re.fullmatch(r"\d{1,20}", mid):
        return {"message_id": mid, "ok": False, "error": "a claim names the proof's message id"}
    try:
        who = source_of(store, {"from": sender if isinstance(sender, dict) else {}})
    except Refused as exc:
        return {"message_id": mid, "ok": False, "error": str(exc)}
    if not who.get("session_id") or who.get("request_id") or who.get("task_id"):
        return {"message_id": mid, "ok": False, "error": "a claim names a session id and nothing else"}
    now = time.time()
    for item in items(store):
        if str(item.get("message_id") or "") != mid or now - float(item.get("at") or 0) > DELIVERY_DAYS * 86400:
            continue
        token = item.pop("id")
        source = dict(item.get("from") or {})
        if source.get("request_id") or source.get("task_id"):
            return {"message_id": mid, "ok": False, "id": token, "error": "that proof belongs to a Blatbot run"}
        if source.get("session_id") and source["session_id"] != who["session_id"]:
            return {"message_id": mid, "ok": False, "id": token, "error": "another session sent that proof"}
        changed = {k: v for k, v in who.items() if not source.get(k)}
        if changed:
            source.update(changed)
            item["from"] = source
            for review in item.get("reviews") or []:
                if review.get("state") == "open":
                    review["for"] = _sender_of(item)
            _record(item, "claimed", by=who["session_id"])
            _save(store, token, item)
            _to_outbox(store, item)
            logger.info("[proofreview] a proof was claimed by the session that sent it")
        return {"message_id": mid, "ok": True, "id": token, "changed": bool(changed)}
    return {"message_id": mid, "ok": False, "error": "no recent proof has that message id"}


def mark_delivered(store: Any, token: str, n: Any, state: str, *, to: Any = None, how: str = "", reason: str = "",
                   at: Any = None) -> Dict[str, Any]:
    """Record where one review went: "delivered" (into the session, and when) or "undelivered" (with why). Set once:
    a delivered review stays delivered, and the same report twice changes nothing."""
    token = str(token or "").strip().lower()
    item = _load(store, token) if re.fullmatch(r"[0-9a-f]{8}", token) else None
    try:
        review = _review_of(item or {}, int(n))
    except (TypeError, ValueError):
        review = None
    if item is None or review is None:
        return {"id": token, "n": n, "ok": False, "error": "no such review"}
    if state not in DELIVERY_STATES:
        return {"id": token, "n": n, "ok": False, "error": "the state is delivered or undelivered"}
    if not _session_sent(item):
        return {"id": token, "n": n, "ok": False, "error": "that proof was not sent by a session"}
    try:
        dest = _session_ids(to if isinstance(to, dict) else {})
    except Refused as exc:
        return {"id": token, "n": n, "ok": False, "error": str(exc)}
    source = item.get("from") or {}
    if dest.get("session_id") and dest["session_id"] != source.get("session_id"):
        return {"id": token, "n": n, "ok": False, "error": "that review belongs to another session"}
    current = delivery_of(item, review)
    if current.get("state") == "delivered":
        return {"id": token, "n": int(n), "ok": True, "changed": False, "delivery": current}
    reason = " ".join(str(reason or "").split())[:200]
    if state == "undelivered" and current.get("state") == "undelivered" and current.get("reason") == reason:
        return {"id": token, "n": int(n), "ok": True, "changed": False, "delivery": current}
    try:
        when = float(at) if at not in (None, "") else time.time()
    except (TypeError, ValueError):
        when = time.time()
    when = min(when, time.time())
    record = {"state": state, "to": {k: source[k] for k in ("session_id", "session", "host") if source.get(k)},
              "at": when}
    named = " ".join(str((to or {}).get("session") or "").split())[:SESSION_MAX] if isinstance(to, dict) else ""
    if named and not record["to"].get("session"):
        record["to"]["session"] = named
    if how:
        record["how"] = " ".join(str(how).split())[:20]
    if reason:
        record["reason"] = reason
    review["delivery"] = record
    _record(item, state, review=int(n))
    _save(store, token, item)
    _to_outbox(store, item)
    logger.info("[proofreview] a review was %s", state)
    return {"id": token, "n": int(n), "ok": True, "changed": True, "delivery": record}


_VERDICT_WORDS = {"approve": "Approved", "disapprove": "Disapproved", "comment": "Comment"}


def delivery_text(token: str, item: Dict[str, Any], review: Dict[str, Any]) -> str:
    """What the session is given: what the proof was, his exact words, and how a later proof closes it."""
    who = instance.OWNER_FIRST
    verdict = str(review.get("verdict") or "")
    caption = " ".join(str(item.get("caption") or "").split()) or "(no caption)"
    sent = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(item.get("at") or 0)))
    lines = [f"{who} reviewed a proof this session sent (review {token}, #{review.get('n')}), with the buttons under "
             f"the proof in his own chat with the bot.",
             f"Verdict: {_VERDICT_WORDS.get(verdict, verdict)}"]
    words = str(review.get("words") or "")
    if words:
        lines.append(f"His words, exactly: \"{words}\"")
    elif verdict == "disapprove":
        lines.append("He gave no words with it.")
    lines.append(f"The proof: \"{caption}\" (sent {sent}" + (f"; it shows: {item['about']}" if item.get("about") else "")
                 + ")")
    act = on_approve(item)
    if verdict == "approve" and act.get("kind") == "tick":
        lines.append(f"His Approve was for ticking \"{item.get('box')}\": {_answer(item)}.")
    elif verdict == "approve" and act.get("kind") == "run":
        lines.append(f"Approved. His Approve is the yes for exactly this, and nothing else: {act['action']}. Do it "
                     f"now, under this session's own repo rules, with no second ask, then confirm to him that it is "
                     f"live: send the proof of the live result with --fixes {token}, or report it done with "
                     f"acted.sh {token} \"<what is live>\".")
    elif verdict == "approve" and owed(item, review):
        lines.append(f"Approved. Ship what this proof shows now (merge, push, deploy: under this session's own repo "
                     f"rules), with no second ask, then confirm to him that it is live: send the proof of the live "
                     f"result with --fixes {token}, or report it done with acted.sh {token} \"<what is live>\".")
    elif verdict == "approve":
        lines.append("Approved. The proof was sent as already live, so there is nothing more to ship.")
    sid = str((item.get("from") or {}).get("session_id") or "")
    if sid:
        where = instance.SERVER_NAME
        lines.append(f"The record of it, to check it yourself: `localproof.py --reviews --session {sid}` on {where} "
                     f"(from another machine: ssh {where} ~/proof-shots/reviews.sh {sid}).")
    if owed(item, review):
        lines.append("This session cannot end its turn until that is reported done.")
    elif review.get("state") == "open":
        lines.append(f"It stays open until a later proof is sent with --fixes {token} "
                     f"(send.sh --fixes {token} <file> \"<caption>\", or localproof.py ... --fixes {token}).")
    else:
        lines.append("Nothing is left open on it.")
    return "\n".join(lines)


def owed(item: Dict[str, Any], review: Dict[str, Any]) -> bool:
    """An Approve the sending session still has to act on: his Approve of a session's proof whose work is not
    live yet (it was not sent with `live`, and no box is ticked for it), not yet reported done (2026-12-15, the
    owner: "whenever i click approve and merge and whatever it needs to actually work")."""
    return (review.get("verdict") == "approve" and _session_sent(item) and not item.get("live")
            and on_approve(item).get("kind") != "tick" and not review.get("acted"))


def mark_acted(store: Any, token: str, *, how: str = "mark", note: str = "") -> Dict[str, Any]:
    """The session reports it did what his Approve asked (merged, pushed, deployed, live). Set once."""
    token = str(token or "").strip().lower()
    item = _load(store, token) if re.fullmatch(r"[0-9a-f]{8}", token) else None
    if item is None:
        return {"id": token, "ok": False, "error": "no such proof"}
    done = []
    for review in item.get("reviews") or []:
        if owed(item, review):
            review["acted"] = {"at": time.time(), "how": " ".join(str(how).split())[:20] or "mark",
                               **({"note": " ".join(str(note).split())[:300]} if note else {})}
            done.append(int(review.get("n") or 0))
    if not done:
        already = [int(r.get("n") or 0) for r in item.get("reviews") or [] if r.get("acted")]
        return {"id": token, "ok": True, "changed": False, "acted": already,
                **({} if already else {"note": "no Approve on that proof is waiting to be acted on"})}
    _record(item, "acted", reviews=done)
    _save(store, token, item)
    _to_outbox(store, item)
    logger.info("[proofreview] an approved proof was reported acted on")
    return {"id": token, "ok": True, "changed": True, "acted": done}


def owed_list(store: Any, host: str = "") -> List[Dict[str, Any]]:
    """Approves on a machine's sessions' proofs not reported acted on yet (the Stop check lets go of the rest)."""
    host = " ".join(str(host or "").split())
    now = time.time()
    out = []
    for item in items(store):
        source = item.get("from") or {}
        if not _session_sent(item) or now - float(item.get("at") or 0) > DELIVERY_DAYS * 86400:
            continue
        if host and source.get("host") and source["host"] != host:
            continue
        for review in item.get("reviews") or []:
            if owed(item, review):
                out.append({"id": item["id"], "n": int(review.get("n") or 0), "session_id": source.get("session_id")})
    return out


def pending(store: Any, host: str = "") -> List[Dict[str, Any]]:
    """The reviews a machine's sessions have not been given yet, oldest first: every decided review of a proof a
    session sent (on `host`, when given) within DELIVERY_DAYS, unless it is already delivered."""
    host = " ".join(str(host or "").split())
    now = time.time()
    out = []
    for item in items(store):
        if not _session_sent(item) or now - float(item.get("at") or 0) > DELIVERY_DAYS * 86400:
            continue
        source = item.get("from") or {}
        if host and source.get("host") and source["host"] != host:
            continue
        token = item["id"]
        for review in item.get("reviews") or []:
            if review.get("state") not in ("open", "done"):
                continue
            d = delivery_of(item, review)
            if d.get("state") == "delivered":
                continue
            out.append({"id": token, "n": int(review.get("n") or 0), "verdict": review.get("verdict"),
                        "words": review.get("words") or "", "state": review.get("state"),
                        "session_id": source.get("session_id"), "session": source.get("session") or "",
                        "host": source.get("host") or "", "agent": source.get("agent") or "",
                        "at": float(review.get("at") or 0), "delivery": d, "owed": owed(item, review),
                        "caption": " ".join(str(item.get("caption") or "").split())[:120],
                        "text": delivery_text(token, item, review)})
    return sorted(out, key=lambda r: r["at"])


async def sync(manager: Any, payload: Any) -> Dict[str, Any]:
    """One round with a machine's review job: its claims and delivery reports in, the reviews waiting for its
    sessions out."""
    payload = payload if isinstance(payload, dict) else {}
    store = manager.store
    await lapse(manager)
    claims = [claim(store, c.get("message_id"), c.get("from")) for c in (payload.get("claims") or [])[:200]
              if isinstance(c, dict)]
    recorded = [mark_delivered(store, d.get("id"), d.get("n"), str(d.get("state") or ""), to=d.get("to"),
                               how=str(d.get("how") or ""), reason=str(d.get("reason") or ""), at=d.get("at"))
                for d in (payload.get("deliveries") or [])[:200] if isinstance(d, dict)]
    host = " ".join(str(payload.get("host") or "").split())[:HOST_MAX]
    acted = [mark_acted(store, a.get("id"), how="mark", note=str(a.get("note") or ""))
             for a in (payload.get("acted") or [])[:50] if isinstance(a, dict)]
    return {"ok": True, "claimed": claims, "recorded": recorded, "acted": acted, "pending": pending(store, host),
            "owed": owed_list(store, host)}


# --- what a proof is, for the run that reads his message ------------------------------------------
#
# A proof's own record goes into the context of every message he sends while it is recent (gate/sentcontext.py):
# who sent it, what it answers, where its review stands and what Approve does. When his message replies to the
# proof, the whole record is there, with the proof's id for proof_comment. The record is read from the item
# itself, so a proof is in context the moment it is sent.

_STATUS_WORDS = {"open": "waiting for his Approve, Disapprove or Comment", "approved": "approved",
                 "disapproved": "disapproved", "sending": "being sent", "unsent": "it never went out"}
_REVIEW_STATE_WORDS = {"queued": "on its way to the event inbox", "started": "started on its task",
                       "done": "done", "answered": "answered by a later proof"}
_RECORD_VERDICTS = {"approve": "approved", "disapprove": "disapproved", "comment": "comment"}


def _quoted(text: Any, limit: int = 300) -> str:
    words = own_words(text)
    return f"“{words[:limit]}”" if words else ""


def _sent_by(store: Any, item: Dict[str, Any], full: bool = True) -> str:
    source = item.get("from") or {}
    if source.get("request_id"):
        req = None
        try:
            req = store.get_request(int(source["request_id"]))
        except Exception:  # noqa: BLE001
            req = None
        summary = " ".join(str(getattr(req, "summary", "") or "").split())
        state = str(getattr(req, "state", "") or "")
        out = f"a Blatbot run: the request “{summary}”" if summary else "a Blatbot request"
        out += f" ({state})" if state else ""
        try:
            tid = store.task_id_for_request(int(source["request_id"])) if req is not None else None
            task = store.get_task(int(tid)) if tid else None
        except Exception:  # noqa: BLE001
            task = None
        title = " ".join(str((task or {}).get("title") or "").split())
        return out + (f", on the task “{title}”" if title else "")
    if source.get("task_id"):
        try:
            task = store.get_task(int(source["task_id"]))
        except Exception:  # noqa: BLE001
            task = None
        title = " ".join(str((task or {}).get("title") or "").split())
        return f"a Blatbot task: “{title}”" if title else "a Blatbot task"
    if source.get("session") or source.get("session_id"):
        name = str(source.get("session") or "")
        sid = str(source.get("session_id") or "")
        out = f"the Claude Code session “{name}”" if name else f"a Claude Code session ({sid[:8]})"
        out += f" on {source['host']}" if source.get("host") else ""
        if source.get("agent"):
            out += f", its subagent “{source['agent']}”"
        if not full:
            return out
        return out + f"; read that session with claude_session_read (session: {name or sid[:8]}) to say what it was doing"
    if not full:
        return "nobody on record (no Blatbot request, task or session named)"
    return ("nobody on record: the proof names no Blatbot request, task or session, so where it came from is not "
            "known here; say exactly that and what its caption and about line show, and never guess a sender")


def _answers_line(store: Any, item: Dict[str, Any], token: str) -> str:
    old_id = str(item.get("fixes") or "")
    if not old_id:
        return ""
    old = _load(store, old_id)
    if old is None:
        return "answers: an earlier proof that is no longer on record"
    caption = " ".join(str(old.get("caption") or "").split())[:160]
    said = [r for r in old.get("reviews") or [] if r.get("by") == token] or list(old.get("reviews") or [])[-1:]
    review = "; ".join(f"{_RECORD_VERDICTS.get(str(r.get('verdict')), r.get('verdict'))}"
                       + (f" {_quoted(r.get('words'))}" if own_words(r.get("words")) else "") for r in said)
    return f"answers: the earlier proof “{caption}”" + (f", his review of it: {review}" if review else "")


def _review_line(item: Dict[str, Any]) -> str:
    status = str(item.get("status") or "")
    if status in ("ticked", "failed", "ticking"):
        state = _answer(item) if status != "ticking" else status_line(item)
    else:
        state = _STATUS_WORDS.get(status, status or "unknown")
    asking = _asking(item)
    if asking:
        state += f"; a {'Disapprove' if asking.get('kind') == 'disapprove' else 'Comment'} question waits for his words"
    parts = [f"review: {state.rstrip('.')}"]
    if _session_sent(item):
        # Each review of a session's proof, with whether it reached that session, is its own line (sentcontext).
        return " · ".join(parts)
    comments = [q for q in (_quoted(c.get("text")) for c in item.get("comments") or []) if q]
    if comments:
        parts.append("his comments on it: " + "; ".join(comments[-3:]))
    reviews = item.get("reviews") or []
    if reviews:
        last = reviews[-1]
        where = (f"open for {last['for']}" if last.get("state") == "open" and last.get("for")
                 else _REVIEW_STATE_WORDS.get(str(last.get("state")), str(last.get("state") or "")))
        parts.append(f"his last review: {_RECORD_VERDICTS.get(str(last.get('verdict')), last.get('verdict'))}"
                     + (f", {where}" if where else ""))
    return " · ".join(parts)


def _on_approve_line(item: Dict[str, Any]) -> str:
    act = on_approve(item)
    if act.get("kind") == "tick":
        return f"on Approve: ticks the box “{item.get('box')}” of the checklist “{item.get('deliverable')}”"
    if act.get("kind") == "run":
        return f"on Approve: {act.get('action')}" + (" (one exact call)" if act.get("call") else "")
    if _session_sent(item) and not item.get("live"):
        return "on Approve: the session that sent it ships what it shows (merge, deploy) and reports it live"
    return "on Approve: nothing more; it only marks the proof approved"


def context_lines(store: Any, token: str, *, full: bool = True, item: Optional[Dict[str, Any]] = None) -> List[str]:
    """The proof's record as lines for the context of his message (gate/sentcontext.py). `full`: everything (the
    message he replies to); otherwise who sent it, what it answers and where its review stands. [] when unknown."""
    item = item if item is not None else _load(store, token)
    if not isinstance(item, dict):
        return []
    lines = [f"sent by: {_sent_by(store, item, full)}"]
    answers = _answers_line(store, item, token)
    if answers:
        lines.append(answers)
    lines.append(_review_line(item))
    if full:
        lines.append(_on_approve_line(item))
        lines.append(f"proof id (internal, for proof_comment only; never show it to him): {token}")
    return lines


def records(store: Any) -> Dict[str, Dict[str, Any]]:
    """Every proof item by its id, from one read of the settings (a turn reads them once)."""
    out = {}
    for item in items(store):
        out[str(item.pop("id"))] = item
    return out


# --- a comment the run keeps itself -----------------------------------------------------------------

COMMENT_TOOL = "mcp__host__proof_comment"
COMMENT_DESCRIPTION = (
    "KEEP HIS MESSAGE AS HIS COMMENT ON A PROOF. Use it only when his message replies to a proof photo (its record "
    "is in your context with a proof id) and, read in full, it turns out to be feedback on the work that proof "
    "shows (what to change, what is wrong, what he wants instead), not a question about it. His own words are "
    "kept exactly as he wrote them (you pass none) and go to whoever sent the proof, the same as his Comment "
    "button. Then tell him in one short line what happened to his words, as this tool's answer says.")
COMMENT_SCHEMA = {"type": "object", "required": ["proof"], "properties": {
    "proof": {"type": "string", "description": "the proof id from the proof's record in your context"}}}
COMMENT_WINDOW_S = 7 * 86400


async def run_comment(args: Dict[str, Any], manager: Any, request: Any) -> str:
    """proof_comment: the owner's own message on this request kept as his comment on the proof it replies to."""
    token = str((args or {}).get("proof") or "").strip().lower()
    if manager is None or request is None:
        return "ERROR: no request to take his words from."
    from . import hosttools
    if not hosttools.owner_asked_request(manager, request):
        return "ERROR: only the owner's own message can be kept as his comment on a proof."
    item = _load(manager.store, token) if re.fullmatch(r"[0-9a-f]{8}", token) else None
    if item is None or item.get("status") in ("sending", "unsent") or \
            time.time() - float(item.get("at") or 0) > COMMENT_WINDOW_S:
        return "ERROR: there is no recent proof with that id."
    words = own_words(getattr(request, "original_message", "") or "")
    if not words:
        return "ERROR: his message has no words to keep."
    if any(own_words(c.get("text")) == words for c in item.get("comments") or []):
        return "Already kept with the proof. Nothing changed."
    return await keep_comment(manager, token, words, "comment")


# --- reading them back ----------------------------------------------------------------------------

def _origin(item: Dict[str, Any]) -> str:
    """Where the proof came from, as the record shows it: "at the send" (it named its sender when it went out), "claimed
    after the send" (its machine named it afterwards), or "missing" (nothing names it, so its reviews reach no one)."""
    source = item.get("from") or {}
    if not any(source.get(k) for k in ("request_id", "task_id", "session", "session_id")):
        return "missing"
    if any(h.get("what") == "claimed" for h in item.get("history") or []):
        return "claimed after the send"
    return "at the send"


def summary(store: Any, limit: int = 20, session: str = "") -> List[Dict[str, Any]]:
    """What `localproof.py --reviews` prints: each proof with its box (if any), its on-approve action, who sent
    it, its state, his comments and every review with where it went; for a session's proof, whether each review
    reached that session and when. With `session` (a name or a session id), only that sender's."""
    session = " ".join(str(session or "").split())
    out = []
    for item in items(store):
        source = item.get("from") or {}
        if session and session not in (str(source.get("session") or ""), str(source.get("session_id") or "")):
            continue
        reviews = [{"verdict": r.get("verdict"), "comment": r.get("words") or "", "state": r.get("state"),
                    **({"for": r["for"]} if r.get("for") else {}),
                    **({"request_id": r["request_id"]} if r.get("request_id") else {}),
                    **({"delivery": _delivery_shown(delivery_of(item, r))} if _session_sent(item) else {}),
                    **({"acted": _delivery_shown(r["acted"])} if r.get("acted") else
                       {"acted": "not yet"} if owed(item, r) else {})}
                   for r in item.get("reviews") or []]
        out.append({"id": item["id"], "sent": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(item.get("at") or 0))),
                    "caption": item.get("caption") or "", "deliverable": item.get("deliverable"),
                    "box": item.get("box"), "on_approve": item.get("on_approve") or "",
                    "from": dict(item.get("from") or {}), "origin": _origin(item), "status": item.get("status"),
                    "outcome": _answer(item) if item.get("status") in ("ticked", "failed", "approved") else status_line(item),
                    "comments": [c.get("text") for c in item.get("comments") or []],
                    "reviews": reviews, "open": any(r["state"] == "open" for r in reviews),
                    **({"pictures": _pictures_of(item)} if item.get("pictures") else {})})
        if len(out) >= limit:
            break
    return out


def _pictures_of(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A deliverable's pictures as `--reviews`, the console and the inbox event show them."""
    return [{"n": p.get("n"), "caption": p.get("caption") or "", "file": p.get("file") or "",
             "kind": p.get("kind") or "", "sent": not p.get("failed"),
             **({"failed": p["failed"]} if p.get("failed") else {})}
            for p in item.get("pictures") or [] if isinstance(p, dict)]
