"""The facts an inbox event carries, built once, where the event is made.

The owner, 2026-12-16, on how a new email becomes a suggestion (a watch timer put an event holding only a key, the
subject, the time and a preview in the inbox; later the deciding step went and built a fuller fact sheet): "everything
in the event inbox should already have metadata". So the facts about an event are built when it is written, travel
with it in the inbox (its payload, under KEY), and a deciding step reads them; it does not go and collect them.

Every event carries one common shape under KEY:

* origin: what made it (which timer, source, chat, session or goal);
* kind: what kind of event it is (message, feeds, webhook, a2a, a2a_update, schedule, followup, ready, wait, proof,
  goal_step, goal, session, answer);
* at: when it was made (epoch seconds);
* who: the person it is from or about ({} when none): name, handle, and who they are to the owner when the people
  records know them;
* what: its subject or first line;
* says: for kinds that have content, the opening of that content (never the whole of it).

Kind-specific facts sit beside these: for a watched-source batch, `items` holds each arriving item's full facts
(suggestions.item_facts, the mail body's opening included), keyed by the item's key, built by the watcher before it
writes the event (`arriving_items`).

`build` is called by the one store method that adds inbox events (Store.insert_inbox_event), so no producer can add an
event without facts. Facts a producer built itself (the watcher's item facts) are kept as given; `build` fills in what
is missing. It never raises: when a builder fails, the event still gets the common shape from what the row holds.

Privacy: facts carry no more than the deciding step was already given: the opening of content (FACT_SAYS_MAX
characters, scrubbed), never a whole body, never attachments. Two exceptions: an email a person he knows wrote to him
(suggestions.written_to_him) carries its own words whole and the names of its attachments, because what it asks may be
further down than its opening (they go to the one decision only, never to Jev); and an email the owner himself sent
(gate/outside.py) carries his words and the few messages he was answering, because the deciding step has to see all that
was asked of him; only when an open item is about that conversation.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import ownertext

logger = logging.getLogger(__name__)

KEY = "facts"
COMMON = ("origin", "kind", "at", "who", "what")
WHAT_MAX = 200
SAYS_MAX = 400          # = suggestions.FACT_SAYS_MAX (kept here so this module imports nothing heavy)


# -- small readers --------------------------------------------------------------------------------------------

def _line(text: Any, limit: int = WHAT_MAX) -> str:
    """The first non-empty line of a text, scrubbed of routing tags and raw ids, one line."""
    scrubbed = ownertext.scrub(str(text or ""))
    for ln in scrubbed.splitlines():
        if ln.strip():
            return ownertext.one_line(ln, limit)
    return ""


def _opening(text: Any, limit: int = SAYS_MAX) -> str:
    return ownertext.one_line(ownertext.scrub(str(text or "")), limit)


def _origin(meta: Dict[str, Any], fallback: Dict[str, Any]) -> Dict[str, Any]:
    raw = meta.get("origin")
    if isinstance(raw, dict) and raw:
        return {**fallback, **raw}
    if isinstance(raw, str) and raw.strip():
        return {**fallback, "kind": raw.strip()}
    return dict(fallback)


def person(store: Any, handles: List[str], name: str = "") -> Dict[str, Any]:
    """Who a handle is to the owner, from the people records (by email, phone or telegram contact, the way
    resolve_handles matches): their name, the handle, and who they are (the note kept on them, else their role).
    Only the name and handle given when they are not known."""
    out: Dict[str, Any] = {}
    shown = [str(h).strip() for h in handles if str(h or "").strip()]
    if name.strip():
        out["name"] = ownertext.one_line(name, 80)
    if shown:
        out["handle"] = shown[0]
    for h in shown:
        try:
            kind = store.guess_contact_kind(h)
            if kind not in ("email", "phone", "telegram"):
                continue
            c = store.find_contact(kind, h)
            p = store.get_person(c["person_id"]) if c and c.get("person_id") else None
        except Exception:  # noqa: BLE001 - unknown is fine
            continue
        if p:
            out["name"] = ownertext.one_line(p.get("display") or "", 80) or out.get("name", "")
            who = ownertext.one_line(p.get("note") or "", 160) or ownertext.one_line(p.get("role") or "", 60)
            if who:
                out["who_they_are"] = who
            break
    return {k: v for k, v in out.items() if v}


# -- per kind -------------------------------------------------------------------------------------------------

def kind_of(kind: str, meta: Dict[str, Any], store: Any = None) -> str:
    """The event's own kind, finer than the inbox column (a timer is a schedule, a follow-up, a cleared wait, a
    proof review or a goal's step; an external event is a feed batch, a webhook or an agent message)."""
    if kind == "external":
        return {"feed": "feeds", "webhook": "webhook", "a2a_inbound": "a2a",
                "a2a_sent_update": "a2a_update"}.get(str(meta.get("event_type") or ""), "external")
    if kind == "timer":
        if meta.get("schedule_id"):
            return "schedule"
        if meta.get("followup_id"):
            if meta.get("proof") or meta.get("proof_owed"):
                return "proof"
            row_kind = ""
            try:
                row = store.get_followup(int(meta["followup_id"])) if store is not None else None
                row_kind = str((row or {}).get("kind") or "")
            except Exception:  # noqa: BLE001
                row_kind = ""
            return row_kind if row_kind in ("ready", "wait", "proof") else "followup"
        if meta.get("goal_id"):
            return "goal_step"
        return "timer"
    return kind or "message"


def _message(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    meta, body = a["meta"], a["body"]
    contact = meta.get("contact") if isinstance(meta.get("contact"), dict) else {}
    handles = [str(meta.get("sender") or "")]
    if meta.get("telegram_user_id"):
        handles.append(f"telegram:{meta['telegram_user_id']}")
    who = person(store, handles, str((contact or {}).get("name") or ""))
    subject = ownertext.one_line(ownertext.scrub(str(meta.get("subject") or "")), WHAT_MAX)
    out = {"origin": _origin(meta, {"kind": "chat", "channel": a["source"], "chat_id": a["chat_id"],
                                    "event": a["source_event_id"]}),
           "who": who, "what": subject or _line(body), "says": _opening(body), "channel": a["source"]}
    if meta.get("group_title") or meta.get("conversation_kind") == "group":
        out["group"] = ownertext.one_line(str(meta.get("group_title") or "group"), 120)
    return out


def _feeds(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    meta = a["meta"]
    source = str(meta.get("source") or "")
    items = [it for it in meta.get("items") or [] if isinstance(it, dict)]
    out: Dict[str, Any] = {"origin": _origin(meta, {"kind": "feed", "source": source}), "source": source,
                           "count": len(items), "more_count": int(meta.get("more_count") or 0),
                           "who": {}, "what": _line(a["body"]) or f"New {source} items"}
    if len(items) == 1:
        it = items[0]
        out["what"] = ownertext.one_line(ownertext.scrub(str(it.get("subject") or it.get("title") or "")),
                                         WHAT_MAX) or out["what"]
    return out


def _external(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    meta = a["meta"]
    sub = str(meta.get("event_type") or "external")
    out = {"origin": _origin(meta, {"kind": sub, "chat_id": a["chat_id"], "event": a["source_event_id"]}),
           "who": {}, "what": _line(a["body"]) or sub.replace("_", " ")}
    if a["body"]:
        out["says"] = _opening(a["body"])
    return out


def _timer(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    meta, body = a["meta"], a["body"]
    k = a["fine_kind"]
    what = _line(body)
    fallback: Dict[str, Any] = {"kind": "timer", "chat_id": a["chat_id"]}
    who: Dict[str, Any] = {}
    if k == "schedule":
        fallback = {"kind": "timer", "schedule_id": meta.get("schedule_id"), "run_id": meta.get("run_id")}
        try:
            req = store.get_request(int(meta["request_id"])) if meta.get("request_id") else None
            what = what or ownertext.one_line(getattr(req, "summary", "") or "", WHAT_MAX)
        except Exception:  # noqa: BLE001
            pass
    elif meta.get("followup_id"):
        fallback = {"kind": "followup", "followup_id": meta.get("followup_id")}
        if not what:
            try:
                row = store.get_followup(int(meta["followup_id"])) or {}
                what = ownertext.one_line(str(row.get("note") or row.get("kind") or ""), WHAT_MAX)
            except Exception:  # noqa: BLE001
                pass
        proof = meta.get("proof") if isinstance(meta.get("proof"), dict) else {}
        if proof:
            sent_by = proof.get("from") if isinstance(proof.get("from"), dict) else {}
            name = str(sent_by.get("name") or sent_by.get("session") or sent_by.get("session_id") or "")
            who = {"name": ownertext.one_line(name, 80)} if name else {}
            what = what or ownertext.one_line(str(proof.get("caption") or proof.get("about") or ""), WHAT_MAX)
    elif meta.get("goal_id"):
        fallback = {"kind": "goal", "goal_id": meta.get("goal_id")}
    out = {"origin": _origin(meta, fallback), "who": who, "what": what}
    if body:
        out["says"] = _opening(body)
    return out


def _goal(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    meta = a["meta"]
    fallback: Dict[str, Any] = {"kind": "goal", "goal_id": meta.get("goal_id"), "request_id": meta.get("request_id")}
    if isinstance(meta.get("timer"), dict):
        fallback["timer"] = dict(meta["timer"])
    out = {"origin": _origin(meta, fallback), "who": {},
           "what": ownertext.one_line(str(meta.get("what") or ""), WHAT_MAX) or _line(a["body"])}
    if meta.get("answer"):
        out["says"] = _opening(meta["answer"])
    return out


def _session(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    ev = a["meta"].get("session_event") if isinstance(a["meta"].get("session_event"), dict) else {}
    origin = ev.get("origin") if isinstance(ev.get("origin"), dict) else {}
    name = str(origin.get("name") or origin.get("session") or origin.get("session_id") or "")
    out = {"origin": {"kind": "session", **origin}, "who": {"name": ownertext.one_line(name, 80)} if name else {},
           "what": ownertext.one_line(str(ev.get("what") or ""), WHAT_MAX) or _line(a["body"])}
    if a["body"]:
        out["says"] = _opening(a["body"])
    return out


def _answer(store: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    """His answer to a request's card (gate/cardanswer.py): where he pressed, who, which option, whether he approved
    or asked to ignore it with the directions that follow, and for an edit or an answer the opening of his words."""
    ev = a["meta"].get("answer") if isinstance(a["meta"].get("answer"), dict) else {}
    origin = ev.get("origin") if isinstance(ev.get("origin"), dict) else {}
    summary = ""
    try:
        req = store.get_request(int(ev.get("request_id") or 0)) if store is not None else None
        summary = ownertext.one_line(getattr(req, "summary", "") or "", WHAT_MAX)
    except Exception:  # noqa: BLE001
        summary = ""
    option = str(ev.get("option") or ev.get("choice") or "")
    out = {"origin": {"kind": "answer", **origin}, "who": {"name": ownertext.one_line(str(origin.get("by") or ""), 80)}
           if origin.get("by") else {}, "what": ownertext.one_line(f"{option}: {summary}" if summary else option,
                                                                   WHAT_MAX),
           "request_id": ev.get("request_id"), "option": option}
    # What he decided, as the event says it (gate/ignoretask.py): code-chosen, never rebuilt here.
    for name in ("approved", "ignored"):
        if isinstance(ev.get(name), bool):
            out[name] = ev[name]
    if ev.get("directions"):
        out["directions"] = str(ev["directions"])
    if ev.get("text"):
        out["says"] = _opening(ev["text"])
    return out


BUILDERS: Dict[str, Callable[[Any, Dict[str, Any]], Dict[str, Any]]] = {
    "message": _message,
    "feeds": _feeds,
    "webhook": _external, "a2a": _external, "a2a_update": _external, "external": _external,
    "schedule": _timer, "followup": _timer, "ready": _timer, "wait": _timer, "proof": _timer,
    "goal_step": _timer, "timer": _timer,
    "goal": _goal,
    "session": _session,
    "answer": _answer,
}


def build(store: Any, *, kind: str, chat_id: str, source: str, source_event_id: str, mode: str, body: str,
          meta: Dict[str, Any], at: Optional[float] = None) -> Dict[str, Any]:
    """The facts of one event about to be written: the common shape, the kind's own facts, and whatever the producer
    already built (kept as given). Never raises."""
    meta = meta if isinstance(meta, dict) else {}
    at = time.time() if at is None else float(at)
    given = meta.get(KEY) if isinstance(meta.get(KEY), dict) else {}
    fine = "message"
    built: Dict[str, Any] = {}
    try:
        fine = kind_of(kind, meta, store)
        builder = BUILDERS.get(fine, _external)
        built = builder(store, {"chat_id": chat_id, "source": source, "source_event_id": source_event_id,
                                "mode": mode, "body": body or "", "meta": meta, "fine_kind": fine})
    except Exception as exc:  # noqa: BLE001 - the event is still written, with the common shape
        logger.warning("[eventfacts] %s event %s: its facts could not be built (%s); the common shape only",
                       kind, source_event_id, type(exc).__name__)
        built = {}
    base = {"origin": {"kind": fine or kind, "chat_id": chat_id}, "kind": fine or kind, "at": at, "who": {},
            "what": ""}
    facts = {**base, **built, **given}
    if not facts.get("what"):
        try:
            facts["what"] = _line(body)
        except Exception:  # noqa: BLE001
            facts["what"] = ""
    return facts


def attach(store: Any, *, kind: str, chat_id: str, source: str, source_event_id: str, mode: str, body: str,
           meta: Dict[str, Any], at: Optional[float] = None) -> Dict[str, Any]:
    """A copy of meta with the event's facts under KEY (the caller's dict is left as it was)."""
    out = dict(meta or {})
    out[KEY] = build(store, kind=kind, chat_id=chat_id, source=source, source_event_id=source_event_id, mode=mode,
                     body=body, meta=out, at=at)
    return out


def of(meta: Any) -> Dict[str, Any]:
    """The facts an event carries ({} for an event written before events carried them)."""
    return meta.get(KEY) if isinstance(meta, dict) and isinstance(meta.get(KEY), dict) else {}


# -- a watched source's arriving items --------------------------------------------------------------------------

def _claimed_before(store: Any, refs: List[str]) -> set:
    """Of these record keys, the ones an earlier batch already claimed (read only: claiming stays with the deciding
    step, gate/arrive.py _claim)."""
    if not refs:
        return set()
    try:
        from . import suggestions
        if not suggestions._ensure(store):
            return set()
        marks = ",".join("?" for _ in refs)
        return {r["key"] for r in suggestions._rows(store, f"SELECT key FROM suggestion_items WHERE key IN ({marks})",
                                                    tuple(r[:500] for r in refs))}
    except Exception as exc:  # noqa: BLE001
        logger.info("[eventfacts] could not see which items were decided before (%s)", type(exc).__name__)
        return set()


async def arriving_items(store: Any, source: str, items: List[Dict[str, Any]], *,
                         content: Optional[Callable[[str, Dict[str, Any]], Awaitable[str]]] = None
                         ) -> Dict[str, Dict[str, Any]]:
    """Each arriving item's full facts (suggestions.item_facts), keyed by the item's key, as the deciding step reads
    them: items of one conversation taken as one (prepare.bursts, as the deciding step takes them), the opening of the
    body read for the first MAX_CONTENT_READS items not decided before, each read within CONTENT_TIMEOUT_S and failing
    soft to no content. Built by the watcher before it writes the event."""
    from . import prepare, suggestions
    read = content or suggestions.read_content
    merged = prepare.bursts(source, [dict(it) for it in items if isinstance(it, dict) and it.get("key") is not None])
    refs = {str(it.get("key")): suggestions.item_key(source, it) for it in merged}
    before = _claimed_before(store, list(refs.values()))
    try:
        counts = await suggestions.memory_counts(store, source, [it for it in merged if refs[str(it.get("key"))] not in before])
    except Exception as exc:  # noqa: BLE001 - the graph is optional
        logger.info("[eventfacts] %s: no memory counts (%s)", source, type(exc).__name__)
        counts = {}
    out: Dict[str, Dict[str, Any]] = {}
    reads = 0
    for it in merged:
        key = str(it.get("key"))
        ref = refs[key]
        body = ""
        if ref not in before and reads < suggestions.MAX_CONTENT_READS:
            reads += 1
            try:
                body = await asyncio.wait_for(read(source, it), suggestions.CONTENT_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 - the facts still hold what the item carries
                logger.info("[eventfacts] %s: its content could not be read (%s)", source, type(exc).__name__)
                body = ""
        try:
            out[key] = suggestions.item_facts(store, source, it, ref=ref, content=body or "",
                                              memory_facts=counts.get(key))
        except Exception as exc:  # noqa: BLE001 - the deciding step builds this one on pickup
            logger.warning("[eventfacts] %s: the facts of %s could not be built (%s)", source, ref,
                           type(exc).__name__)
    return out
