"""Not wanted: one ignored item is enough to stop the rest of its family.

The owner, 2026-12-14: a mail thread brought one acceptance reply after another; a reply card was prepared
for the first, he left it, and a few minutes later the same kind of reply was prepared for the next person.
He wants the assistant to know from his silence on the first not to bother with the rest.

So when he skips, dismisses or lets lapse without acting a prepared action (prepare.record: declined or
lapsed) or a suggested task that came from an item (suggestions.decide no, suggestions.expire_old), its
task FAMILY is marked not wanted, and no further item of that family is prepared or carded (the filters of
the one decision on arriving items, arrive.screen; a direct ask still comes through). One ignored item is enough for its own family. This is narrower and
faster than the "kinds he waved off" rules (prepare.avoided: a source and kind left three times in 30
days; suggestions.avoided_kinds), which stay as they are.

A family is decided in code (family_of), no model:

* the conversation: the same mail thread, or the same normalized subject on the same account
  (prepare.conversation), or the same chat. An item code cannot place in a conversation is never marked
  and never held back.
* the kind of action (action_of): the prepared kind (reply, email, rsvp, ...) and, for a reply or email,
  whether it only acknowledges (thanks, confirms receipt, welcomes, congratulates) or confirms something.
  A suggestion, whose kind is decided after the item arrives, matches on the conversation alone.
* the counterpart group: everyone writing on that conversation. A reply on the thread ("Re:") comes from
  someone the thread already reached, so it is part of the group. A new message (no "Re:") on the same
  subject from an address whose domain the group has not seen is a new counterpart and still comes
  through.

Also still comes through, whatever its family: an item that asks him something directly (a question to
him in its words or its task), and one that carries a deadline or money.

His acting on any item of the family later clears the mark: his yes on a prepared action, its Draft or
Edit, his yes on a suggestion from it, or his own request that names it. The console lists the marks
with an undo (GET /console/api/suggestions, POST /console/api/suggestions/not-wanted/undo); an undo is
kept as cleared, never deleted.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS not_wanted (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  family TEXT NOT NULL,
  conversation TEXT NOT NULL,
  action TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  group_json TEXT NOT NULL DEFAULT '[]',
  origin TEXT NOT NULL DEFAULT '',
  request_id INTEGER,
  held INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  cleared_at REAL,
  cleared_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS not_wanted_family ON not_wanted(family, cleared_at);
"""
SCHEMA_PG = (SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
             .replace("request_id INTEGER", "request_id BIGINT").replace(" REAL", " DOUBLE PRECISION"))

ANY_ACTION = "*"            # a suggestion's mark: any action in the conversation
_ACK = re.compile(r"\b(?:thank|thanks|acknowledg\w*|receipt|congratulat\w*|welcome|glad|accept\w*|"
                  r"great to have|happy to have|noted)\b", re.I)
_CONFIRM = re.compile(r"\bconfirm\w*\b", re.I)
_ASKS = re.compile(r"\?|\b(?:can you|could you|would you|will you|do you|are you|please (?:let|send|reply|"
                   r"confirm|advise|tell)|let me know|your (?:thoughts|answer|decision|input|approval)|"
                   r"answer (?:her|his|their) question|asks? (?:you|him)|question)\b", re.I)
_DEADLINE_MONEY = re.compile(
    r"\$\s?\d|\b\d[\d,.]*\s?(?:usd|dollars|eur|gbp)\b|\b(?:invoice|payment|pay|paid|refund|fee|price|quote|"
    r"budget|deadline|due|overdue|expires?|by (?:mon|tues|wednes|thurs|fri|satur|sun)day|by tomorrow|by tonight|"
    r"by end of|by eod|by \d{1,2}(?::\d{2})?\s?(?:am|pm))\b", re.I)
_REPLY = re.compile(r"^\s*(?:re|aw|sv)\s*(?:\[\d+\])?\s*:", re.I)
_DOMAIN = re.compile(r"@([\w.-]+\.[a-z]{2,})", re.I)


# -- storage ------------------------------------------------------------------------------------

def _ensure(store: Any) -> bool:
    if getattr(store, "_not_wanted_ready", False):
        return True
    try:
        with store._lock:
            store._db.executescript(SCHEMA_PG if store._is_pg else SCHEMA)
            store._db.commit()
        store._not_wanted_ready = True
        return True
    except Exception as exc:
        try:
            store._db.rollback()
        except Exception:
            pass
        logger.warning("[not wanted] storage unavailable: %s", exc)
        return False


def _rows(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, params).fetchall()]


def _write(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> int:
    with store._lock:
        cur = store._db.execute(sql, params)
        store._db.commit()
        return int(getattr(cur, "rowcount", 0) or 0)


def _insert(store: Any, sql: str, params: Tuple[Any, ...]) -> int:
    with store._lock:
        try:
            if store._is_pg:
                new_id = int(store._db.execute(sql + " RETURNING id", params).fetchone()["id"])
            else:
                new_id = int(store._db.execute(sql, params).lastrowid)
            store._db.commit()
            return new_id
        except Exception:
            store._db.rollback()
            raise


# -- what a family is ----------------------------------------------------------------------------

def _text(item: Dict[str, Any]) -> str:
    parts = [str(item.get(k) or "") for k in ("title", "subject", "gist", "text", "body", "snippet")]
    for m in item.get("messages") or []:
        if isinstance(m, dict):
            parts.append(str(m.get("text") or ""))
    return " ".join(p for p in parts if p)


def conversation_of(source: str, item: Dict[str, Any]) -> str:
    """The conversation an item belongs to, or "" when code cannot place it in one."""
    from . import prepare
    conv = prepare.conversation(source, item)
    return "" if not conv or conv == str(item.get("key") or "") else f"{source}|{conv}"


def action_of(kind: str, task: str = "") -> str:
    """The kind of action: the prepared kind, and for a reply or email whether it only acknowledges or
    confirms. "" when there is no kind (a suggestion, decided after the item arrived)."""
    kind = str(kind or "").strip().lower()
    if not kind:
        return ""
    if kind in ("reply", "email"):
        if _ACK.search(task or ""):
            return f"{kind}:acknowledge"
        if _CONFIRM.search(task or ""):
            return f"{kind}:confirm"
    return kind


def counterpart(item: Dict[str, Any]) -> str:
    """Who the item is from, as the domain of their address (else their name, lowercased)."""
    who = " ".join(str(item.get(k) or "") for k in ("detail", "from", "sender", "who"))
    m = _DOMAIN.search(who)
    if m:
        return m.group(1).lower()
    return " ".join(re.sub(r"<[^>]*>", " ", who).split()).casefold()[:80]


def family_of(source: str, item: Dict[str, Any], kind: str = "", task: str = "") -> Dict[str, str]:
    conv = conversation_of(source, item)
    action = action_of(kind, task)
    return {"conversation": conv, "action": action, "family": f"{conv}#{action or ANY_ACTION}" if conv else "",
            "counterpart": counterpart(item)}


def exception(source: str, item: Dict[str, Any], task: str = "") -> str:
    """Why an item still comes through whatever its family, or "": it asks him something directly, or it
    carries a deadline or money."""
    said = f"{_text(item)} {task or ''}"
    if _ASKS.search(said):
        return "it asks you something directly"
    if _DEADLINE_MONEY.search(said):
        return "it carries a deadline or money"
    return ""


def _label(source: str, item: Dict[str, Any]) -> str:
    from . import ownertext, prepare
    title = str(item.get("subject") or item.get("title") or "")
    title = prepare._SUBJECT_PREFIX.sub("", title).strip()
    return ownertext.one_line(title or prepare.item_words(item, source), 120)


# -- marking and clearing --------------------------------------------------------------------------

def active(store: Any) -> List[Dict[str, Any]]:
    if not _ensure(store):
        return []
    rows = _rows(store, "SELECT * FROM not_wanted WHERE cleared_at IS NULL ORDER BY created_at DESC")
    for r in rows:
        try:
            r["group"] = json.loads(r.pop("group_json") or "[]")
        except ValueError:
            r["group"] = []
    return rows


def mark(store: Any, *, source: str, item: Dict[str, Any], kind: str = "", task: str = "", origin: str = "",
         request_id: Optional[int] = None, now: Optional[float] = None) -> Optional[int]:
    """His silence on this item: its family is not wanted. Returns the mark's id, or None when code cannot
    place the item in a conversation. A family already marked gets this item's counterpart in its group."""
    if not _ensure(store) or not isinstance(item, dict):
        return None
    fam = family_of(source, item, kind, task)
    if not fam["family"]:
        return None
    now = time.time() if now is None else now
    old = _rows(store, "SELECT id, group_json FROM not_wanted WHERE family=? AND cleared_at IS NULL", (fam["family"],))
    if old:
        group = set(json.loads(old[0]["group_json"] or "[]"))
        if fam["counterpart"] and fam["counterpart"] not in group:
            group.add(fam["counterpart"])
            _write(store, "UPDATE not_wanted SET group_json=? WHERE id=?", (json.dumps(sorted(group)), old[0]["id"]))
        return int(old[0]["id"])
    mid = _insert(store, "INSERT INTO not_wanted(family, conversation, action, source, label, group_json, origin, "
                         "request_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (fam["family"], fam["conversation"], fam["action"] or ANY_ACTION, source, _label(source, item),
                   json.dumps([fam["counterpart"]] if fam["counterpart"] else []), origin,
                   int(request_id) if request_id else None, now))
    logger.info("[not wanted] %s left without acting: its family is not wanted (%s)", origin or "an item",
                fam["family"])
    return mid


def clear(store: Any, *, source: str = "", item: Optional[Dict[str, Any]] = None, by: str = "",
          mark_id: Optional[int] = None, now: Optional[float] = None) -> int:
    """He acted on an item of the family (or undid the mark on the console): every open mark on its
    conversation is cleared, kept as cleared."""
    if not _ensure(store):
        return 0
    now = time.time() if now is None else now
    if mark_id:
        return _write(store, "UPDATE not_wanted SET cleared_at=?, cleared_by=? WHERE id=? AND cleared_at IS NULL",
                      (now, by or "undo", int(mark_id)))
    conv = conversation_of(source, item or {}) if item else ""
    if not conv:
        return 0
    n = _write(store, "UPDATE not_wanted SET cleared_at=?, cleared_by=? WHERE conversation=? AND cleared_at IS NULL",
               (now, by or "acted", conv))
    if n:
        logger.info("[not wanted] %s: marks on %s cleared", by or "acted", conv)
    return n


def holds(store: Any, source: str, item: Dict[str, Any], kind: str = "", task: str = "") -> Optional[Dict[str, Any]]:
    """The open mark that keeps this item from being prepared or suggested, or None. A mark from a
    suggestion holds any action in its conversation; a prepared action's mark holds its own action. The
    exceptions (a direct question, a deadline or money, a new counterpart) always come through."""
    if not _ensure(store) or not isinstance(item, dict):
        return None
    fam = family_of(source, item, kind, task)
    if not fam["conversation"]:
        return None
    rows = [r for r in active(store) if r["conversation"] == fam["conversation"]
            and (r["action"] == ANY_ACTION or not fam["action"] or r["action"] == fam["action"])]
    if not rows:
        return None
    if exception(source, item, task):
        return None
    m = rows[0]
    title = str(item.get("subject") or item.get("title") or "")
    if fam["counterpart"] and fam["counterpart"] not in m["group"] and not _REPLY.match(title) \
            and "@" in " ".join(str(item.get(k) or "") for k in ("detail", "from", "sender")):
        return None             # a new message from someone the thread had not reached: a new counterpart
    _write(store, "UPDATE not_wanted SET held=held+1 WHERE id=?", (m["id"],))
    if fam["counterpart"] and fam["counterpart"] not in m["group"]:
        _write(store, "UPDATE not_wanted SET group_json=? WHERE id=?",
               (json.dumps(sorted(set(m["group"]) | {fam["counterpart"]})), m["id"]))
    return m


# -- from a prepared action or a suggestion ---------------------------------------------------------

def _prepared(req: Any) -> Tuple[str, Dict[str, Any], str, str]:
    st = (getattr(req, "status", None) or {}) if req is not None else {}
    p = st.get("prepare") or {}
    return str(st.get("feed_source") or ""), dict(p.get("item") or {}), str(p.get("kind") or ""), str(p.get("task") or "")


def prepared_outcome(store: Any, rid: int, outcome: str) -> None:
    """A prepared action ended (prepare.record): skipped or lapsed marks its family; taken or drafted (his
    yes, or Draft) clears it. Never raises."""
    try:
        req = store.get_request(int(rid))
        source, item, kind, task = _prepared(req)
        if not source or not item or (getattr(req, "status", None) or {}).get("origin") == "goal":
            return
        if outcome in ("declined", "lapsed"):
            mark(store, source=source, item=item, kind=kind, task=task, origin=f"prepared {outcome}", request_id=rid)
        elif outcome in ("taken", "drafted"):
            clear(store, source=source, item=item, by=f"{outcome} #{rid}")
    except Exception as exc:  # noqa: BLE001 - learning from an outcome never breaks the outcome
        logger.warning("[not wanted] #%s: %s not learned from: %s", rid, outcome, exc)


def prepared_edited(store: Any, req: Any) -> None:
    """He edited a prepared action: he wants that work, so its family's marks are cleared."""
    try:
        source, item, _, _ = _prepared(req)
        if source and item:
            clear(store, source=source, item=item, by=f"edited #{getattr(req, 'id', '')}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[not wanted] an edit was not learned from: %s", exc)


def offer_outcome(store: Any, sid: int, outcome: str) -> None:
    """A suggestion that came from arriving items ended: dismissed or lapsed marks each item's family
    (any action in its conversation); accepted clears them. Never raises."""
    try:
        req = store.get_request(int(sid))
        items = ((getattr(req, "status", None) or {}) if req is not None else {}).get("from_items") or []
        for entry in items:
            if not isinstance(entry, dict) or not isinstance(entry.get("item"), dict):
                continue
            if outcome in ("dismissed", "expired"):
                mark(store, source=str(entry.get("source") or ""), item=entry["item"],
                     origin=f"suggestion {outcome}", request_id=sid)
            elif outcome == "accepted":
                clear(store, source=str(entry.get("source") or ""), item=entry["item"], by=f"yes on #{sid}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[not wanted] suggestion #%s: %s not learned from: %s", sid, outcome, exc)


_STOP = {"the", "a", "an", "to", "for", "of", "and", "or", "on", "in", "re", "fw", "fwd", "with", "about", "from",
         "your", "my", "is", "at", "by"}


def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if w not in _STOP and len(w) > 1}


def owner_asked(store: Any, text: str, *, by: str = "your request") -> int:
    """His own request names a marked family (most of its subject's words are in what he asked): he wants
    work on it after all, so its marks are cleared."""
    if not _ensure(store):
        return 0
    said = _words(text)
    if not said:
        return 0
    n = 0
    for m in active(store):
        label = _words(m.get("label") or "")
        if len(label) >= 2 and len(label & said) / len(label) >= 0.6:
            n += clear(store, mark_id=int(m["id"]), by=by)
    return n


def console_view(store: Any) -> List[Dict[str, Any]]:
    """The open marks for the console: what it is, the kind of action, who, how many items it held back."""
    return [{"id": r["id"], "label": r["label"], "action": r["action"], "source": r["source"],
             "group": r["group"], "held": r["held"], "origin": r["origin"], "created_at": r["created_at"]}
            for r in active(store)]
