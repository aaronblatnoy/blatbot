"""What the console's event inbox says about each event beyond its words: a short subject and what became of it.

The owner (2026-12-21) likes an inbox whose rows read: who, a short subject naming the thing in a few words, then a
muted preview; and an opened row that shows what came of it. An inbox event carries neither: its body is the message
and its facts' "what" is that message's first line. Both are worked out here from the stored records, in code, when
the inbox is read; never by a model and never by cutting the message short.

* subject: the name of what the event belongs to or starts. The request it became (its title), else the task it
  belongs to (the session's name); a schedule run, the schedule's title; a follow-up, its task's name (as the
  Upcoming page names it); a goal's event, the goal's name; a proof review, the proof's caption; an answer to a card,
  the request it answers; a mail, its own subject line; a watched source's single item, that item's subject. Empty
  when no record gives one: the page then shows only the preview.
* outcome: the request the event became and where it stands: its stored state (the page words it through its own
  per-kind status table, so it reads as every other page reads a request), its one-line result where one is stored,
  the real things it made (the same entries the Goals page shows for a run: kind, name, title, a link when there is
  one), and the task it belongs to for the page's link to it. Absent when the event became no request.

Which request an event became, from what is stored:
* the event's own `request_id` (a schedule run's reserved request, a goal's work, a message folded into a running
  request: Store.mark_steered_message), or an answer's `answer.request_id`;
* a follow-up's run: the request its firing started (Store.followup_runs, as the Upcoming page finds it);
* a message that started a request: the inbound message kept for its turn (it carries the newest event's arrival
  time, Store.record_inbound_arrival) is the request's `inbound_id`; the turn's other events (earlier messages of the
  same turn, later ones folded into it) are the ones of the same chat whose time overlaps it.

Reads are batched: a handful of queries for the whole list, never one per row (tests/test_console_reads_fast.py).
No raw ids in any words: titles and result lines pass through ownertext.strip_ids.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SUBJECT_MAX = 80
RESULT_MAX = 200
_CHUNK = 500


def _rows(store: Any, sql: str, ids: Iterable[Any]) -> List[Dict[str, Any]]:
    """One SELECT ... IN (...) over ids, chunked; [] when the table is not there."""
    ids = sorted({x for x in ids if x is not None})
    out: List[Dict[str, Any]] = []
    if not ids:
        return out
    try:
        with store._lock:
            for k in range(0, len(ids), _CHUNK):
                chunk = ids[k:k + _CHUNK]
                out.extend(dict(r) for r in store._db.execute(sql % ",".join("?" * len(chunk)), tuple(chunk)).fetchall())
    except Exception:  # noqa: BLE001 - a missing table (goals off) or an older store: nothing from it
        logger.debug("[inboxfacts] read failed: %s", sql.split(" WHERE")[0], exc_info=True)
        if getattr(store, "_is_pg", False):
            try:
                store._db.rollback()        # Postgres keeps a failed statement's transaction aborted
            except Exception:  # noqa: BLE001
                pass
        return []
    return out


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _name(text: Any) -> str:
    from ..gate import ownertext
    return ownertext.strip_ids(ownertext.one_line(ownertext.scrub(str(text or "")), SUBJECT_MAX)).strip()


def _task_title(row: Dict[str, Any]) -> str:
    from ..gate import cleantext
    return _name(row.get("display_title") or cleantext.clean_title(row.get("title"), row.get("summary")))


def _request_title(req: Any) -> str:
    from ..gate import cleantext
    return _name(cleantext.clean_title(getattr(req, "summary", "") or ""))


def _message_requests(store: Any, items: List[Dict[str, Any]]) -> Dict[int, int]:
    """event id -> the request a message event started, through the inbound message kept for its turn."""
    msgs = [it for it in items if it["kind"] == "message" and not it["rid"]
            and str(it["row"].get("status") or "") in ("running", "done", "failed", "open")]
    if not msgs:
        return {}
    times = {float(it["row"]["created_at"]) for it in msgs if it["row"].get("created_at") is not None}
    found = _rows(store, "SELECT id,created_at FROM messages WHERE kind='inbound' AND created_at IN (%s)", times)
    mid_at: Dict[float, int] = {}
    for m in sorted(found, key=lambda m: int(m["id"])):
        mid_at.setdefault(float(m["created_at"]), int(m["id"]))
    by_mid: Dict[int, int] = {}
    for r in sorted(_rows(store, "SELECT id,inbound_id FROM requests WHERE inbound_id IN (%s)", mid_at.values()),
                    key=lambda r: int(r["id"])):
        by_mid.setdefault(int(r["inbound_id"]), int(r["id"]))
    out: Dict[int, int] = {}
    turns: List[Tuple[Dict[str, Any], int]] = []
    for it in msgs:
        mid = mid_at.get(float(it["row"].get("created_at") or 0))
        if mid and mid in by_mid:
            out[int(it["row"]["id"])] = by_mid[mid]
            turns.append((it["row"], by_mid[mid]))
    # The turn's other events: same chat, arrived while that turn was open or still open when it arrived.
    for it in msgs:
        row = it["row"]
        if int(row["id"]) in out:
            continue
        at, end = float(row.get("created_at") or 0), float(row.get("finished_at") or 0)
        for lead, rid in turns:
            if str(lead.get("chat_id")) != str(row.get("chat_id")):
                continue
            lead_at, lead_end = float(lead.get("created_at") or 0), float(lead.get("finished_at") or 0)
            if (at <= lead_at <= (end or at)) or (lead_at <= at <= (lead_end or lead_at)):
                out[int(row["id"])] = rid
                break
    return out


def _outcome(store: Any, req: Any, task_id: int, asked: bool) -> Dict[str, Any]:
    """Where a request stands for the opened row: its stored state, its one-line result, what it made."""
    from ..gate import ownertext, results
    from ..gate.goaldrive import result_line
    from .api import run_outcome
    line = ""
    try:
        line = result_line(req)
    except Exception:  # noqa: BLE001
        line = ""
    if not line:
        line = ownertext.strip_ids(str((run_outcome(req) or {}).get("text") or ""))
    made: List[Dict[str, Any]] = []
    try:
        r = results.of_request(store, req, asked=asked)
    except Exception:  # noqa: BLE001
        r = None
    # The same entries the Goals page lists for a run (gate/goaldrive.made_by), read with the ledger batched.
    if r and r.get("kind") not in ("nothing", "failed", "answer", "", None):
        made.append({"kind": str(r["kind"]), "name": ownertext.strip_ids(str(r.get("name") or "")),
                     "title": ownertext.strip_ids(ownertext.one_line(r.get("title") or "", 120)),
                     "link": str(r.get("link") or "")})
    st = req.status if isinstance(req.status, dict) else {}
    out: Dict[str, Any] = {"state": str(req.state or ""), "title": _request_title(req),
                           "result": ownertext.one_line(line, RESULT_MAX), "made": made,
                           "at": st.get("finished_at") or req.updated_at or req.created_at}
    if task_id:
        out["task_id"] = task_id      # for the page's link to the run's session; never shown
    return out


def fill(store: Any, items: List[Dict[str, Any]]) -> None:
    """Give each event its `subject` and, when it became a request, its `outcome`. `items` are
    {"row": the inbox row, "meta": its decoded meta, "kind": the console's kind, "event": the dict being returned}.
    Never raises: an event the records say nothing about keeps an empty subject and no outcome."""
    try:
        _fill(store, items)
    except Exception:  # noqa: BLE001 - the inbox is listed whatever happens here
        logger.warning("[inboxfacts] subjects and outcomes not worked out", exc_info=True)
        for it in items:
            it["event"].setdefault("subject", "")


def _fill(store: Any, items: List[Dict[str, Any]]) -> None:
    from ..gate.store import Request
    for it in items:
        meta = it["meta"]
        answer = meta.get("answer") if isinstance(meta.get("answer"), dict) else {}
        it["rid"] = _int(meta.get("request_id")) or (_int(answer.get("request_id")) if it["kind"] == "answer" else 0)
    started = _message_requests(store, items)
    for it in items:
        it["rid"] = it["rid"] or started.get(int(it["row"]["id"]), 0)

    # Follow-ups: their run and their task's name, read the way the Upcoming page reads them.
    fids = {_int(it["meta"].get("followup_id")) for it in items if it["row"].get("kind") == "timer"} - {0}
    followups = {int(f["id"]): f for f in _rows(store, "SELECT * FROM followups WHERE id IN (%s)", fids)}
    runs: Dict[int, Dict[str, Any]] = {}
    ctx: Dict[str, Dict[int, Any]] = {"tasks": {}}
    if followups:
        try:
            runs = store.followup_runs(list(followups.values()))
            ctx = store.followup_context(list(followups.values()))
        except Exception:  # noqa: BLE001
            logger.debug("[inboxfacts] follow-up runs not read", exc_info=True)
    for it in items:
        fid = _int(it["meta"].get("followup_id"))
        if fid and not it["rid"] and fid in runs:
            it["rid"] = _int(runs[fid].get("id"))

    reqs: Dict[int, Tuple[Any, int]] = {}
    for row in _rows(store, "SELECT * FROM requests WHERE id IN (%s)", {it["rid"] for it in items} - {0}):
        try:
            reqs[int(row["id"])] = (Request.from_row(row), _int(row.get("task_id")))
        except Exception:  # noqa: BLE001
            continue
    tids = {t for _, t in reqs.values() if t}
    tasks = {int(t["id"]): t for t in _rows(store, "SELECT id,title,summary,display_title FROM tasks WHERE id IN (%s)", tids)}
    sids = {_int(it["meta"].get("schedule_id")) for it in items} - {0}
    schedules = {int(s["id"]): str(s["title"] or "") for s in _rows(store, "SELECT id,title FROM schedules WHERE id IN (%s)", sids)}
    gids = {_int(it["meta"].get("goal_id")) for it in items} - {0}
    goals = {int(g["id"]): str(g["title"] or "") for g in _rows(store, "SELECT id,title FROM goals WHERE id IN (%s)", gids)}
    from ..gate import results
    finished = [rid for rid, (req, _) in reqs.items() if req.state in results.FINISHED]
    asked = results.approved_ids(store, finished) if finished else set()

    for it in items:
        meta, ev, kind = it["meta"], it["event"], it["kind"]
        found = reqs.get(it["rid"])
        req, task_id = found if found else (None, 0)
        task_name = _task_title(tasks[task_id]) if task_id in tasks else ""
        proof = meta.get("proof") if isinstance(meta.get("proof"), dict) else {}
        fid = _int(meta.get("followup_id"))
        subject = ""
        if kind == "proof" or proof:
            subject = _name(proof.get("caption"))
        elif _int(meta.get("schedule_id")):
            subject = _name(schedules.get(_int(meta.get("schedule_id")), ""))
        elif _int(meta.get("goal_id")):
            subject = _name(goals.get(_int(meta.get("goal_id")), ""))
        elif fid:
            subject = _name(ctx.get("tasks", {}).get(_int((followups.get(fid) or {}).get("task_id")), ""))
        if not subject and req is not None:
            subject = _request_title(req) or task_name
        if not subject and kind == "message" and str(it["row"].get("mode") or "") == "email":
            subject = _name(meta.get("subject"))
        if not subject and it["row"].get("kind") == "external":
            items_ = [x for x in meta.get("items") or [] if isinstance(x, dict)]
            if len(items_) == 1:
                subject = _name(items_[0].get("subject") or items_[0].get("title"))
        ev["subject"] = subject
        if req is not None:
            ev["outcome"] = _outcome(store, req, task_id, req.id in asked)

