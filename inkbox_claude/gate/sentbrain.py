"""Everything the assistant sends is kept in the brain, with its files (2026-12-15).

The owner: "photos and videos and files and everything that blatbot sends should be in context", and then "and everything
should be in brain." The rules before it still stand: the brain's episodes and files are legible and can be fetched, on the
console and by the bot (2026-12-12), and nothing is ever removed from the brain.

What was missing. A reply or notice written through the Outbox was a stored message and so an episode, but only when its
sender wrote the line itself and only when its words did not look like chatter. Not kept as episodes: an ask or approval card
(its words read as chatter), a picture, clip or file a run sent (the line was never written), the proof albums' pictures and
clips (the caption was kept, the files were not), and what he did with a proof afterwards. A file the assistant sent was never
indexed, so no episode could be tied to it.

The one place. The Outbox is the one way out, so this hooks the Outbox, not each sender: Store._outbox_changed tells this module
when a row was delivered or its record changed (an edit, a proof's review). That only queues the id; a thread of its own does
the work a few seconds later, after the send, so no send waits on the brain, and it calls no model. It reads the row and:

  * keeps each file it carried, once (filestore.keep_bytes: the same bytes in the same chat are one file), as sent by the
    assistant, under the chat it went to, and links the file to the episode. The caption and what the proof says it shows are
    the file's text, so it is found by them;
  * finds the line its sender wrote for it (the same words in the same chat, just after) or writes one (a stored message, role
    "sent" or "card"), so the words are the episode exactly as sent, and puts it in the graph if the sender's own write kept it
    out (a card's words read as chatter, graphmem.is_chatter); a card goes in framed as a question put to him, not a statement of
    fact;
  * writes what the thing was (kind, to whom and where, for what request, task, session or review) in the sent_episodes table
    next to the episode, and follows a proof (his review, his words) and a card (its outcome) as steps of the same thread.

Who reads it. An episode is a stored message in the chat the thing went to, so the rules that already apply to that chat's own
messages apply (gate/brainaccess.py): what was sent in his private chat is his alone, what went to a group or a person is read by
whoever may read that conversation. Nothing here makes anything readable that was not. The one exception only narrows: work that
belongs to a stealth workstream (todos.yaml `stealth: true`) is kept in his private chat whatever its destination, so only he
reads it, and its files are under his chat too. Any doubt about whether work is stealth means it is.

  SENT_BRAIN=0         turn this off (on by default; under pytest only with SENT_BRAIN_TESTS=1)
  SENT_BRAIN_DELAY_S   seconds after a send before it is read (default 6: its sender's own line is written by then)
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PART_MAIN = ""
KINDS = ("reply", "card", "proof", "file", "other", "email", "text")
DELAY_S = 6.0
SWEEP_S = 600.0
WINDOW_S = 3 * 86400.0
LINE_WINDOW_S = 600.0         # how far before a send its sender's own line of it may have been written
FILE_KEYS = ("generated_images", "generated_videos", "generated_files")
OWNER_CHATS = ("owner", "console:owner")
TERMINAL = {"approved": "he approved it", "rejected": "he declined it", "expired": "it expired with no answer",
            "failed": "it failed", "closed": "it was closed", "done": "it was done", "cancelled": "it was cancelled",
            "denied": "he declined it"}
VERDICT_WORDS = {"approve": "approved", "disapprove": "disapproved", "comment": "commented on"}


def enabled() -> bool:
    if os.getenv("PYTEST_CURRENT_TEST") and (os.getenv("SENT_BRAIN_TESTS") or "") != "1":
        return False
    return (os.getenv("SENT_BRAIN") or "1").strip().lower() not in ("0", "false", "no", "off")


def delay() -> float:
    try:
        return max(0.0, float(os.getenv("SENT_BRAIN_DELAY_S", str(DELAY_S))))
    except ValueError:
        return DELAY_S


# ---- what a row is: pure reading, no store ------------------------------------------------------------------------------
def meta_of(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def file_specs(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The files a send carried: [{path, kind, caption}] from the pictures, clips and files a run attached and a proof's album,
    and [{name, type, data, kind}] for an email's attachments (their bytes travel in the row)."""
    out: List[Dict[str, Any]] = []
    kind_of = {"generated_images": "photo", "generated_videos": "clip", "generated_files": "file"}
    for key in FILE_KEYS:
        for p in meta.get(key) or []:
            if str(p).strip():
                out.append({"path": str(p), "kind": kind_of[key], "caption": ""})
    for item in meta.get("proof_album") or []:
        if isinstance(item, dict) and str(item.get("path") or "").strip():
            out.append({"path": str(item["path"]), "kind": str(item.get("kind") or "photo"),
                        "caption": str(item.get("caption") or "")})
    for a in meta.get("attachments") or []:
        if isinstance(a, dict) and a.get("content_base64"):
            out.append({"name": str(a.get("filename") or ""), "type": str(a.get("content_type") or ""),
                        "data": str(a["content_base64"]), "kind": "file", "caption": ""})
    return out


def classify(row: Dict[str, Any], meta: Dict[str, Any], *, owner_chat: bool) -> str:
    """The kind of thing a row is: proof, card, file (a picture, clip or document a run sent), email, text (SMS, iMessage or
    WhatsApp to someone else), other (anything else to another person or a group) or reply (to him)."""
    if meta.get("proof_tick") or meta.get("proof_source") or meta.get("proof_kind"):
        return "proof"
    if str(row.get("kind") or "") == "approval" or meta.get("ask_request_id"):
        return "card"
    if any(k for k in FILE_KEYS if meta.get(k)):
        return "file"
    mode = str(row.get("mode") or "")
    if mode == "email":
        return "email"
    if owner_chat:
        return "reply"
    if mode in ("sms", "imessage", "whatsapp"):
        return "text"
    return "other"


def _plain(text: Any) -> str:
    """Words as compared between an Outbox row and the line its sender wrote: spacing, case and the marks the gateway adds or
    removes at a send (bullets, bold, quotes) left out."""
    return re.sub(r"[\s\W_]+", " ", str(text or "")).strip().lower()


def pick_line(lines: List[Dict[str, Any]], chat: str, text: str, taken: set, masked: str = "") -> Optional[Dict[str, Any]]:
    """The stored line that is a send's own record: the same words in the same chat, else the same words in another chat the
    sender recorded it under, else the same words once spacing and marks are ignored (same chat). The nearest in time wins ties;
    a line already matched to another send (`taken`) is not used twice. None when the sender wrote none."""
    free = [m for m in lines if m["id"] not in taken]
    want = {text, masked} - {""}
    for test in (lambda m: m["chat_id"] == chat and m["text"] in want,
                 lambda m: m["text"] in want,
                 lambda m: m["chat_id"] == chat and _plain(m["text"]) == _plain(text) and _plain(text)):
        hit = [m for m in free if test(m)]
        if hit:
            return hit[-1]
    return None


def is_edit(meta: Dict[str, Any]) -> bool:
    """A row that edits a message already sent (a proof's card): not a new send."""
    return bool(meta.get("proof_card_edit"))


def file_name(spec: Dict[str, Any], n: int) -> str:
    """A file's name as a person reads it: its own when it has one, else what it is (picture, clip, file) and its number, never
    the random name the gateway kept it under."""
    if spec.get("name"):
        return os.path.basename(spec["name"])
    base = os.path.basename(spec.get("path") or "")
    if base and not re.fullmatch(r"[0-9a-f]{32}(\.[A-Za-z0-9]{1,8})?", base):
        return base
    ext = os.path.splitext(base)[1] or {"photo": ".png", "clip": ".mp4"}.get(spec.get("kind") or "", "")
    word = {"photo": "picture", "clip": "clip"}.get(spec.get("kind") or "", "file")
    return f"{word}-{n}{ext}"


# ---- the worker -------------------------------------------------------------------------------------------------------------
_lock = threading.Lock()
_pending: Dict[Tuple[int, int], Tuple[Any, float]] = {}
_stores: Dict[int, Any] = {}
_thread: Optional[threading.Thread] = None
_wake = threading.Event()
_last_sweep: Dict[int, float] = {}


def install(store: Any) -> None:
    """Start reading what this store's Outbox sends. Called once by the gate manager."""
    if not enabled():
        return
    with _lock:
        _stores[id(store)] = store
    store.sent_hook = notify
    _ensure_thread()


def notify(store: Any, row_id: int, what: str = "") -> None:
    """The Outbox told us a row changed. Only queues it: never reads, writes or waits."""
    if not enabled():
        return
    with _lock:
        _stores[id(store)] = store
        _pending.setdefault((id(store), int(row_id)), (store, time.time() + delay()))
    _ensure_thread()
    _wake.set()


def _ensure_thread() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_run, name="sent-brain", daemon=True)
        _thread.start()


def _run() -> None:
    while True:
        _wake.wait(timeout=2.0)
        _wake.clear()
        now = time.time()
        with _lock:
            due = [(k, v) for k, v in _pending.items() if v[1] <= now]
            for k, _ in due:
                _pending.pop(k, None)
            stores = list(_stores.values())
        for (_sid, rid), (store, _at) in due:
            try:
                process(store, rid)
            except Exception:  # noqa: BLE001 - the brain never takes the gateway down
                logger.warning("[sentbrain] could not keep outbox row %s", rid, exc_info=True)
        for store in stores:
            if now - _last_sweep.get(id(store), 0.0) >= SWEEP_S:
                _last_sweep[id(store)] = now
                try:
                    sweep(store)
                except Exception:  # noqa: BLE001
                    logger.warning("[sentbrain] sweep failed", exc_info=True)


def sweep(store: Any, *, since: Optional[float] = None) -> Dict[str, int]:
    """Read every delivered row since then the record does not hold yet, then the steps that follow a card. The catch-up for
    what a restart cut off, and the check that nothing was missed."""
    since = time.time() - WINDOW_S if since is None else since
    done = {"kept": 0, "outcomes": 0}
    for rid in store.sent_unkept(since):
        try:
            if process(store, rid):
                done["kept"] += 1
        except Exception:  # noqa: BLE001
            logger.warning("[sentbrain] could not keep outbox row %s", rid, exc_info=True)
    for item in store.sent_open_outcomes(since):
        try:
            if outcome(store, int(item["outbox_id"])):
                done["outcomes"] += 1
        except Exception:  # noqa: BLE001
            logger.warning("[sentbrain] outcome failed", exc_info=True)
    return done


# ---- reading one row --------------------------------------------------------------------------------------------------------
def _names(store: Any) -> Any:
    from . import episodes
    return episodes.Names(store)


def owner_chat(names: Any, chat: str) -> bool:
    if chat in OWNER_CHATS:
        return True
    try:
        return (not names.is_group(chat)) and bool(names.meta(chat).get("owner"))
    except Exception:  # noqa: BLE001
        return False


def where_to(names: Any, chat: str, meta: Dict[str, Any]) -> str:
    """Who or what chat a send went to, by name; an address only when no name is known at all."""
    contact = meta.get("contact") if isinstance(meta.get("contact"), dict) else {}
    name = str(meta.get("group_title") or meta.get("name") or contact.get("name") or "").strip()
    if not name:
        try:
            name = names.label(chat) or names.person(chat)
        except Exception:  # noqa: BLE001
            name = ""
    if not name:
        addr = str(meta.get("to") or "").strip()
        name = addr if "@" in addr else ""
    return " ".join(name.split()) or "someone"


def is_stealth(store: Any, meta: Dict[str, Any], item: Optional[Dict[str, Any]] = None) -> bool:
    """True when the work behind this send belongs to a stealth workstream, or when that cannot be told. The work is read from
    what the gateway already holds: the request the send was made for, the ask a card is, a proof's own sender and workstream."""
    try:
        from . import proofdest
        sources: List[Tuple[Dict[str, Any], str]] = []
        for key in ("_request_id", "ask_request_id", "action_request_id"):
            if meta.get(key):
                sources.append(({"request_id": int(meta[key])}, ""))
        if item:
            frm = dict(item.get("from") or {})
            if frm.get("request_id") or frm.get("task_id"):
                sources.append(({k: frm[k] for k in ("request_id", "task_id") if frm.get(k)}, ""))
            ws = " ".join(str(item.get("workstream") or "").split())
            if ws:
                sources.append(({}, ws))
        for src, ws in sources:
            try:
                if proofdest._stealth_stream(store, src, ws) is not None:
                    return True
            except proofdest.Refused:
                continue
        return False
    except Exception:  # noqa: BLE001 - any doubt is stealth: only he reads it
        logger.info("[sentbrain] could not tell whether this work is stealth; kept private", exc_info=True)
        return True


def purpose(store: Any, meta: Dict[str, Any], item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What a send was for: the request and task behind it, the session that sent a proof, and its review id."""
    out: Dict[str, Any] = {}
    frm = dict((item or {}).get("from") or {})
    rid = meta.get("_request_id") or meta.get("ask_request_id") or frm.get("request_id")
    try:
        if rid:
            req = store.get_request(int(rid))
            out["request"] = {"id": int(rid)}
            if req is not None:
                out["request"]["about"] = " ".join(str(req.subject or req.summary or "").split())[:160]
            tid = store.task_id_for_request(int(rid))
            if tid:
                out["task"] = int(tid)
    except Exception:  # noqa: BLE001
        pass
    if frm.get("task_id") and "task" not in out:
        out["task"] = int(frm["task_id"])
    if frm.get("session") or frm.get("session_id"):
        out["session"] = {k: frm[k] for k in ("session", "session_id", "host", "agent") if frm.get(k)}
    token = str(meta.get("proof_tick") or "")
    if token:
        out["review"] = token
        for key in ("about", "on_approve", "fixes"):
            if (item or {}).get(key):
                out[key] = " ".join(str(item[key]).split())[:300]
    if "about" not in out and meta.get("proof_about"):
        out["about"] = " ".join(str(meta["proof_about"]).split())[:300]
    return out


def note_of(kind: str, label: str, mode: str, why: Dict[str, Any], asks: bool) -> str:
    """What the graph is told about a thing sent: what it was, who got it, how, and what for."""
    bits = {"card": "an approval or question card the assistant put to him, waiting on his answer",
            "proof": "a proof (picture or clip) the assistant sent him for his review",
            "file": "a file, picture or clip the assistant sent",
            "email": "an email the assistant sent"}.get(kind, "a message the assistant sent")
    out = f"{bits}, to {label} over {mode}"
    if (why.get("request") or {}).get("about"):
        out += f", for the request: {why['request']['about']}"
    if why.get("about"):
        out += f", about: {why['about']}"
    if why.get("review"):
        out += f", review {why['review']}"
    if asks or kind == "card":
        out += "; it asks or offers something and states no fact"
    return out


def _keep_files(specs: List[Dict[str, Any]], *, chat: str, label: str, row: Dict[str, Any], mode: str, words: str,
                about: str) -> List[str]:
    """Keep each file once, under the chat, as sent by the assistant; its caption and what it shows are its text, so it is
    found by them with no model reading it. Returns the stored names."""
    from .. import filestore
    from . import episodes
    if not filestore.enabled():
        return []
    out: List[str] = []
    at = row.get("sent_at") or row.get("created_at")
    provider = str(row.get("provider_message_id") or "")
    for n, spec in enumerate(specs, 1):
        try:
            if spec.get("data"):
                data = base64.b64decode(spec["data"])
                ctype = spec.get("type") or ""
            else:
                with open(spec["path"], "rb") as f:
                    data = f.read()
                ctype = mimetypes.guess_type(spec["path"])[0] or ""
            stored = filestore.keep_bytes(
                data, original_name=file_name(spec, n), channel=mode, chat_id=chat, chat=label,
                sender=episodes._assistant(), sender_id="assistant", at=at, message_id=provider.rsplit(":", 1)[-1],
                content_type=ctype)
            if not stored:
                continue
            text = "\n".join(x for x in (spec.get("caption") or (words if len(specs) == 1 else ""), about) if x).strip()
            if text and filestore.cached_text(stored) is None:
                filestore.save_text(stored, text)
            out.append(stored)
        except Exception as exc:  # noqa: BLE001 - one file that cannot be kept never stops the rest
            filestore.record_missed(channel=mode, chat_id=chat, chat=label, sender="assistant",
                                    original_name=str(spec.get("path") or spec.get("name") or ""),
                                    message_id=provider, at=at, reason=f"sent file not kept ({type(exc).__name__})")
    return list(dict.fromkeys(out))


def process(store: Any, outbox_id: int, *, in_graph: Optional[Callable[[int], bool]] = None) -> bool:
    """Keep one delivered Outbox row in the brain, whole: its episode, its files, its record. Idempotent: a row already kept is
    left as it is (a proof's later steps are still read). True when it was kept now. `in_graph` (the back-fill's, for rows sent
    long ago): says whether the graph already holds a stored line; without it a line is taken to be in the graph when its sender's
    own write would have put it there."""
    row = store.get_outbox(int(outbox_id))
    if not row or str(row.get("status")) not in ("sent", "delivered") or row.get("mode") == "session":
        return False
    if str(row.get("last_error") or "") == "duplicate suppressed" or not str(row.get("text") or "").strip():
        return False
    meta = meta_of(row)
    if is_edit(meta):
        return False
    kept_now = False
    if store.sent_get(int(outbox_id), PART_MAIN) is None:
        kept_now = _keep_main(store, row, meta, in_graph)
    if meta.get("proof_tick"):
        try:
            follow_proof(store, row, meta)
        except Exception:  # noqa: BLE001
            logger.warning("[sentbrain] could not follow the proof's review", exc_info=True)
    return kept_now


def _keep_main(store: Any, row: Dict[str, Any], meta: Dict[str, Any],
               in_graph_of: Optional[Callable[[int], bool]] = None) -> bool:
    from .. import filestore
    from ..logredact import mask_credentials
    from . import graphmem
    names = _names(store)
    dest = str(row.get("chat_id") or "")
    mode = str(row.get("mode") or "")
    token = str(meta.get("proof_tick") or "")
    item = None
    if token:
        try:
            from . import proofreview
            item = proofreview._load(store, token)
        except Exception:  # noqa: BLE001
            item = None
    to_owner = owner_chat(names, dest)
    kind = classify(row, meta, owner_chat=to_owner)
    label = where_to(names, dest, meta)
    stealth = (not to_owner) and is_stealth(store, meta, item)
    # A stealth thing is kept in his own private chat whatever its destination: only he reads it, and its files go under that chat.
    chat = "owner" if stealth else dest
    why = purpose(store, meta, item)
    text = str(row.get("text") or "")
    at = float(row.get("sent_at") or row.get("created_at") or time.time())
    asks = graphmem.is_chatter(text)
    specs = file_specs(meta)
    stored = _keep_files(specs, chat=chat, label=label, row=row, mode=mode, words=text,
                         about=why.get("about", "")) if specs else []
    lo, hi = float(row.get("created_at") or at) - LINE_WINDOW_S, max(at, time.time()) + 5.0   # a sender may write its line before or after the send
    lines = store.outbound_lines_between(lo, hi)
    if stealth:
        lines = [m for m in lines if m["chat_id"] == "owner"]     # never the line its sender wrote in the chat it went to
    existing = pick_line(lines, chat, text, set(), mask_credentials(text))
    note = note_of(kind, label, mode, why, asks)
    if existing is not None and str(existing.get("role") or "") == "ack" and kind == "reply":
        # A progress ack ("on it"): kept in the conversation as it always was, never an episode of the brain. Noted as seen.
        store.sent_put(int(row["id"]), PART_MAIN, episode=f"msg-{int(existing['id'])}", message_id=int(existing["id"]),
                       kind="ack", thread="", stealth=False, graph=False, info={"to": label, "mode": mode}, at=at)
        return False
    if existing is not None:
        mid = int(existing["id"])
        role = str(existing.get("role") or "")
        known = in_graph_of(mid) if in_graph_of is not None else None
        if role == "ack":
            in_graph = False
        elif known is None:
            if asks:
                in_graph = graphmem.record(chat, "outbound", text, mode, created_at=existing["created_at"], message_id=mid,
                                           role="card", note=note)
            else:
                in_graph = graphmem.enabled() and not graphmem.is_chatter(existing.get("text"), role)
        elif known:
            in_graph = True
        else:
            in_graph = graphmem.record(chat, "outbound", text, mode, created_at=existing["created_at"], message_id=mid,
                                       role="card" if asks else role, note=note)
    else:
        mid = store.add_message(chat, "outbound", text, mode, role="card" if (kind == "card" or asks) else "sent", note=note)
        in_graph = graphmem.enabled()
        with store._lock:   # the line is dated when it was sent, not when this ran
            store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (at, mid))
            store._db.commit()
    episode = f"msg-{mid}"
    for name in stored:
        filestore.link(name, episode)
    info = {"to": label, "mode": mode, "for": why, "files": stored, "provider": str(row.get("provider_message_id") or ""),
            **({"subject": str(meta.get("subject") or "")} if meta.get("subject") else {})}
    thread = token or (f"card:{int(row['id'])}" if kind == "card" else "")
    store.sent_put(int(row["id"]), PART_MAIN, episode=episode, message_id=mid, kind=kind, thread=thread, stealth=stealth,
                   graph=in_graph, info=info, at=at)
    return True


def keep_message(store: Any, message_id: int, *, in_graph: Optional[Callable[[int], bool]] = None) -> str:
    """A line the assistant sent that has no Outbox row (sent before the Outbox, or written by hand): kept if the graph does not
    hold it, and noted as a sent thing. "kept", "already" (nothing to add: it is an episode already), or "skip" (a progress ack, or
    not an outbound line). The record's row for it is keyed by the negative of its message id."""
    from . import graphmem
    with store._lock:
        row = store._db.execute("SELECT id,chat_id,kind,mode,text,created_at,role FROM messages WHERE id=?",
                                (int(message_id),)).fetchone()
    if row is None or row["kind"] != "outbound" or str(row["role"] or "") == "ack" or not str(row["text"] or "").strip():
        return "skip"
    if store.sent_for_message(int(message_id)) is not None:
        return "already"       # kept already, as an Outbox row's line or as one without
    asks = graphmem.is_chatter(row["text"], row["role"])
    known = in_graph(int(message_id)) if in_graph is not None else None
    if known or (known is None and not asks):
        return "already"
    names = _names(store)
    kind = "card" if asks else "reply"
    label = where_to(names, str(row["chat_id"]), {})
    note = note_of(kind, label, str(row["mode"] or ""), {}, asks)
    ok = graphmem.record(str(row["chat_id"]), "outbound", row["text"], str(row["mode"] or ""), created_at=row["created_at"],
                         message_id=int(message_id), role="card" if asks else str(row["role"] or ""), note=note)
    store.sent_put(-int(message_id), PART_MAIN, episode=f"msg-{int(message_id)}", message_id=int(message_id), kind=kind,
                   graph=ok, info={"to": label, "mode": str(row["mode"] or ""), "for": {}}, at=float(row["created_at"]))
    return "kept"


# ---- what follows a proof and a card ---------------------------------------------------------------------------------------------
def follow_proof(store: Any, row: Dict[str, Any], meta: Dict[str, Any]) -> int:
    """His review of a proof and his words on it, each as one step of the proof's thread: a bookkeeping line in the chat the
    proof is in, tied to the proof by its review id. Read from the proof's record. Returns how many were added."""
    token = str(meta.get("proof_tick") or "")
    main = store.sent_get(int(row["id"]), PART_MAIN)
    if not token or main is None:
        return 0
    from . import proofreview
    item = proofreview._load(store, token)
    if not item or str(item.get("outbox_id") or "") != str(row["id"]):
        return 0      # only the proof's own message carries the thread; its album pictures and group postings do not
    chat = "owner" if main["stealth"] else str(row.get("chat_id") or "")
    steps: List[Tuple[str, float, str]] = []
    for n, review in enumerate(item.get("reviews") or []):
        if not isinstance(review, dict):
            continue
        verb = VERDICT_WORDS.get(str(review.get("verdict") or ""), str(review.get("verdict") or "reviewed"))
        words = " ".join(str(review.get("words") or "").split())
        line = f"He {verb} the proof (review {token})" + (f": {words}" if words else ".")
        if str(review.get("verdict")) == "approve" and item.get("on_approve"):
            from . import proofreview
            line += f" On {proofreview.labels(item)[0]}: {' '.join(str(item['on_approve']).split())}"
        steps.append((f"review:{n}", float(review.get("at") or time.time()), line))
    for n, c in enumerate(item.get("comments") or []):
        if isinstance(c, dict) and str(c.get("text") or "").strip():
            steps.append((f"comment:{n}", float(c.get("at") or time.time()),
                          f"His comment on the proof (review {token}): {' '.join(str(c['text']).split())}"))
    if str(item.get("status") or "") in ("ticked", "failed") and (item.get("result") or item.get("reason")):
        steps.append((f"status:{item['status']}", float(item.get("at") or time.time()),
                      f"The proof's on-approve step {item['status']} (review {token}): "
                      f"{' '.join(str(item.get('result') or item.get('reason') or '').split())}"))
    added = 0
    for part, at, line in steps:
        if store.sent_get(int(row["id"]), part) is not None:
            continue
        mid = store.add_message(chat, "system", line, "")
        with store._lock:
            store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (at, mid))
            store._db.commit()
        store.sent_put(int(row["id"]), part, episode=f"msg-{mid}", message_id=mid, kind="proof_step", thread=token,
                       stealth=bool(main["stealth"]), graph=True, info={"step": part.split(":")[0]}, at=at)
        added += 1
    return added


def outcome(store: Any, outbox_id: int) -> bool:
    """A card's outcome, once it has one: what became of the ask it put to him, as one step after the card."""
    main = store.sent_get(int(outbox_id), PART_MAIN)
    if main is None or main["kind"] != "card" or store.sent_get(int(outbox_id), "outcome") is not None:
        return False
    rid = ((main["info"].get("for") or {}).get("request") or {}).get("id")
    if not rid:
        return False
    req = store.get_request(int(rid))
    if req is None or str(req.state) not in TERMINAL:
        return False
    row = store.get_outbox(int(outbox_id)) or {}
    chat = "owner" if main["stealth"] else str(row.get("chat_id") or "")
    at = float(getattr(req, "updated_at", 0) or time.time())
    line = f"What became of the card sent to {main['info'].get('to') or 'him'}: {TERMINAL[str(req.state)]}."
    mid = store.add_message(chat, "system", line, "")
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (at, mid))
        store._db.commit()
    store.sent_put(int(outbox_id), "outcome", episode=f"msg-{mid}", message_id=mid, kind="card_outcome",
                   thread=main["thread"], stealth=main["stealth"], graph=True, info={"state": str(req.state)}, at=at)
    return True


# ---- reading it back ---------------------------------------------------------------------------------------------------------------
def public_info(store: Any, message_id: int) -> Optional[Dict[str, Any]]:
    """What the record says about one stored message that was sent, for the episode that shows it: what kind of thing, to whom,
    for what, and the thread it belongs to (a proof's steps). None for a message that is not a sent thing."""
    try:
        got = store.sent_for_message(int(message_id))
    except Exception:  # noqa: BLE001
        return None
    if got is None:
        return None
    info = dict(got.get("info") or {})
    out: Dict[str, Any] = {"kind": got["kind"], "private": bool(got["stealth"])}
    if got["part"] == PART_MAIN:
        out.update({k: info[k] for k in ("to", "mode", "for", "subject") if k in info})
    else:
        out["step"] = info.get("step") or info.get("state") or got["part"]
    if got["thread"]:
        if not got["thread"].startswith("card:"):
            out["review"] = got["thread"]
        out["steps"] = [{"part": t["part"], "at": t["at"], "episode": f"m-{t['message_id']}" if t["message_id"] else ""}
                        for t in store.sent_thread(got["thread"]) if t["part"] != PART_MAIN]
    return out
