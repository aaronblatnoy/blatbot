"""What finished work produced: the one place a result is defined.

Work in the gateway does not end in a message. A request comes in, the decide step picks what to
do, a run does the work, an action that needs the owner's yes is held as an ask, and then the
action is performed through a tool and produces a RESULT: a pull request merged, a draft saved in
his mailbox, an email or a message sent for him, a calendar change, a file made, a record changed
in a connected system, an agent started, coursework submitted, or just an answer. The result is
recorded on the request (and so on its task) when the work finishes; only then is someone told,
through the outbox, which is the last step and not the work itself.

This module holds:

* KINDS: the fixed set of result kinds, in the order they are listed;
* of_request(): what one finished request produced (kind, the plain title, when, where it came
  from, whether it passed through an ask or was allowed outright, a safe link when there is one),
  read from what is stored, never from a model;
* record() and the @recorded decorator: the result written on the request when it finishes, under
  status["work_result"], so later readers take that and do not work it out again;
* window() and summary(): the results that finished since a time, and their counts per kind, for
  the console (console/api.py `results`).

A request finished before results were recorded has no status["work_result"]: of_request() works
it out from the stored fields with the same rules and says so (recorded False).

Which stored field decides each kind (first match wins, in this order):

  merged      the performed call is the merge tool (codework.MERGE_TOOL in status.tool_calls) and
              its summary or error starts "Merged"
  failed      request state "failed"
  draft       request state "drafted" or status["drafted"]; a draft tool that answered ok counts after
              calendar
  coursework  a quiz or assignment submit (schoolwork.SUBMIT_TOOL, *submit_assignment*) that
              answered ok
  agent       the held call performed is workactions.START_AGENT
  code        status["code"]["state"] == "done" (a code change finished outside a merge)
  email       a held email send performed, a mail-send tool that answered ok, or a status["sends"]
              row on the email surface to someone other than the requester
  message     a held message performed (outcomes.SEND_TOOL, telegram/imessage/sms sends,
              status["held_message"]), or a status["sends"] row to someone other than the requester
  calendar    a calendar event tool (create/update/manage/respond/delete event) that answered ok
  file        make_page, a document, sheet or file made, or status["files"]/["generated_files"]
  record      any other writing tool of a connected system that answered ok, or an approved
              settings change (status["admin_hold"])
  other       a held call performed whose tool says none of the above
  answer      a run that answered the person who asked (status["answered_requester"], a
              status["sends"] row to the requester, or a run from a chat surface that finished)
  nothing     a run that finished with nothing sent and nothing done (a watched source's item
              that needed nothing, status["outcome"] "quiet")

Only a pull request link is ever given as a link. A message body, an address, a phone number or
anything else from the stored call is never part of a result.
"""

from __future__ import annotations

import functools
import inspect
import logging
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .outcomes import ASK_TOOL_NAME

logger = logging.getLogger(__name__)

# key, name. The console draws one mark per kind and names it with these words.
KINDS: Tuple[Tuple[str, str], ...] = (
    ("merged", "Pull request merged"),
    ("code", "Code changed"),
    ("draft", "Draft saved"),
    ("email", "Email sent"),
    ("message", "Message sent"),
    ("calendar", "Calendar change"),
    ("file", "File made"),
    ("record", "Record changed"),
    ("agent", "Agent started"),
    ("coursework", "Coursework submitted"),
    ("other", "Other"),
    ("answer", "Answer"),
    ("nothing", "Nothing came of it"),
    ("failed", "Failed"),
)
KIND_KEYS = tuple(k for k, _ in KINDS)
KIND_NAMES = dict(KINDS)

# The request states a finished request is left in.
FINISHED = ("done", "failed", "drafted")
STATUS_KEY = "work_result"

MERGE_TOOL = "mcp__host__merge_pr"
START_AGENT = "mcp__host__start_agent"
SUBMIT_TOOL = "mcp__host__submit_quiz"
SEND_TOOL = "mcp__host__send_message"

_PR_LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
_SURFACES = ("telegram", "imessage", "whatsapp", "sms", "email", "voice", "phone", "console")


def _tail(tool: str) -> str:
    """mcp__server__tool -> tool, lowercased."""
    return str(tool or "").rsplit("__", 1)[-1].lower()


# What a tool that answered ok produced, by its name. Order matters: the first pattern that
# matches the tool's own name (the part after the server) decides.
_TOOL_KINDS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("merged", re.compile(r"^(merge_pr|merge_pull_request)$")),
    ("coursework", re.compile(r"(^|_)submit_(quiz|assignment|work)$|^bs_submit")),
    ("agent", re.compile(r"^start_agent$")),
    ("draft", re.compile(r"^(?!delete_|list_|get_|read_|search_)\w*draft")),
    ("email", re.compile(r"^(send_gmail_message|send_e?mail|gmail_send|send_reply_email|reply_to_email|forward_e?mail)$")),
    ("message", re.compile(r"^(telegram_send|tg_send|imessage_send|send_sms|sms_send|whatsapp_send|react_message|"
                           r"post_message|chat_postmessage|send_chat_message|reply)$")),
    ("calendar", re.compile(r"^(create|update|manage|delete|move|respond_to|rsvp)_?\w*event|^rsvp|calendar_event")),
    ("file", re.compile(r"^(make_page|create_(doc|file|drive_file|drive_folder|spreadsheet|sheet|form|presentation)|"
                        r"export_\w*pdf|import_to_google_\w+|upload_\w+|put_file|write_file|generate_(image|video))$")),
    ("record", re.compile(r"^(create|update|add|delete|remove|set|save|log|manage|move|edit|modify|append|patch|"
                          r"post|upsert|archive|label|trash|apply|insert|batch_update|batch_modify|publish|"
                          r"invite|assign|approve|dismiss|close|reopen)_")),
)
# The gateway's own bookkeeping tools: never a result by themselves.
_HOUSEKEEPING = re.compile(r"^mcp__host__(set_followup|change_schedule|wait_for|nothing_to_send|where_to_reach|" + re.escape(ASK_TOOL_NAME)
                           + r"|state_why|deliver_result|"
                           r"request_access|memory_\w+|vault_\w+|code_\w+|claude_sessions|send_message|"
                           r"telegram_read_chat|mac_messages|search_stored_files|read_stored_file|change_code)$")


def tool_kind(tool: str) -> str:
    """The kind of result a tool produces when it answers ok, or "" when it produces none
    (a read, a search, the gateway's own bookkeeping)."""
    if not tool or _HOUSEKEEPING.match(str(tool)):
        return ""
    tail = _tail(tool)
    for kind, pattern in _TOOL_KINDS:
        if pattern.search(tail):
            return kind
    return ""


def _ok_tools(status: Dict[str, Any]) -> List[str]:
    """The tools of a run that answered ok, in order (status["tool_results"]); a performed held call
    has no tool_results: its one call and the status's own ok."""
    rows = status.get("tool_results")
    if isinstance(rows, list) and rows:
        return [str(r.get("tool") or "") for r in rows if isinstance(r, dict) and r.get("ok")]
    calls = status.get("tool_calls")
    if isinstance(calls, list) and len(calls) == 1 and status.get("ok") and not _is_run(status):
        return [str(calls[0] or "")]
    return []


def _is_run(status: Dict[str, Any]) -> bool:
    """A run of the executor (it has a start and an engine); a performed held call has neither."""
    return bool(status.get("started_at") or status.get("engine") or status.get("steps") is not None)


def _held_tool(status: Dict[str, Any], before: Optional[Dict[str, Any]]) -> str:
    """The held call this request performed, when it was one."""
    for st in (status, before or {}):
        c = st.get("confirm") if isinstance(st, dict) else None
        if isinstance(c, dict) and c.get("tool"):
            return str(c["tool"])
    calls = status.get("tool_calls")
    if isinstance(calls, list) and len(calls) == 1 and not _is_run(status):
        return str(calls[0] or "")
    return ""


def _sends(status: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = status.get("sends")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def kind_of(state: str, status: Optional[Dict[str, Any]], *, mode: str = "",
            before: Optional[Dict[str, Any]] = None) -> str:
    """The kind of result of a finished request, from its state and stored status alone (the rules
    in the module docstring). `before` is the request's status as it was when the work began (a
    held call's record, which a performed call's own status replaces)."""
    status = status if isinstance(status, dict) else {}
    held = _held_tool(status, before)
    said = " ".join(str(status.get("summary") or status.get("error") or "").split())
    calls = [str(t) for t in (status.get("tool_calls") or []) if isinstance(t, str)]
    if (held == MERGE_TOOL or MERGE_TOOL in calls) and said.startswith("Merged"):
        return "merged"
    if state == "failed":
        return "failed"
    if state == "drafted" or status.get("drafted"):
        return "draft"
    ok_tools = _ok_tools(status)
    if held and status.get("ok") and held not in ok_tools:
        # A finished request that still holds its call performed it (a held call that is not
        # performed leaves the request pending, rejected or expired, never finished).
        ok_tools = ok_tools + [held]
    found = [k for k in (tool_kind(t) for t in ok_tools) if k]
    if held == SEND_TOOL and status.get("ok"):
        found.append("message")
    code = status.get("code") if isinstance(status.get("code"), dict) else {}
    if code.get("state") == "done":
        found.append("code")
    for send in _sends(status):
        if not send.get("requester"):
            found.append("email" if send.get("surface") == "email" else "message")
    if status.get("held_message"):
        found.append("message")
    if status.get("admin_hold"):
        found.append("record")
    if status.get("files") or status.get("generated_files"):
        found.append("file")
    for kind in ("coursework", "agent", "code", "email", "message", "calendar", "draft", "file", "record"):
        if kind in found:
            return kind
    if held and status.get("ok"):
        return "other"
    if status.get("answered_requester") or any(s.get("requester") for s in _sends(status)):
        return "answer"
    if status.get("feed_source") or status.get("outcome") == "quiet" or status.get("quiet_reason"):
        return "nothing"
    if str(mode or "").lower() in _SURFACES and (status.get("summary") or status.get("final_status")
                                                 or status.get("result_line") or status.get("result")):
        return "answer"
    return "nothing"


def link_of(status: Optional[Dict[str, Any]], before: Optional[Dict[str, Any]] = None) -> str:
    """A link safe to show: a pull request's, never anything else."""
    status = status if isinstance(status, dict) else {}
    for st in (status, before or {}):
        code = st.get("code") if isinstance(st.get("code"), dict) else {}
        if _PR_LINK.fullmatch(str(code.get("pr") or "")):
            return str(code["pr"])
        args = ((st.get("confirm") or {}).get("args") or {}) if isinstance(st.get("confirm"), dict) else {}
        if _PR_LINK.fullmatch(str(args.get("pr") or "")):
            return str(args["pr"])
    calls = [str(t) for t in (status.get("tool_calls") or []) if isinstance(t, str)]
    if MERGE_TOOL in calls:
        m = _PR_LINK.search(str(status.get("summary") or status.get("error") or ""))
        if m:
            return m.group(0)
    return ""


def approved_of(state: str, status: Optional[Dict[str, Any]], before: Optional[Dict[str, Any]] = None,
                *, asked: bool = False) -> bool:
    """True when the work passed through an ask (his yes performed it); False when it was allowed
    outright. `asked` is what the task ledger says (an "approved" event for this request)."""
    status = status if isinstance(status, dict) else {}
    if asked or status.get("held_message") or status.get("admin_hold") or status.get("sent_by"):
        return True
    decision = status.get("deferred_decision")
    if isinstance(decision, dict) and decision:
        return bool(decision.get("allow"))
    if isinstance(before, dict) and before.get("confirm"):
        return True
    return bool(status.get("confirm")) and state in FINISHED and not _is_run(status)


def source_of(req: Any) -> Dict[str, str]:
    """Where the work came from: a watched source (its key), a timer, or the surface it was asked on."""
    status = getattr(req, "status", None) or {}
    feed = str(status.get("feed_source") or "")
    if feed:
        return {"kind": "source", "key": feed}
    if getattr(req, "schedule_id", None) or str(getattr(req, "mode", "") or "") == "schedule":
        return {"kind": "timer", "key": "schedule"}
    if status.get("followup_id"):
        return {"kind": "timer", "key": "followup"}
    return {"kind": "surface", "key": str(getattr(req, "mode", "") or "") or "console"}


def _title(store: Any, req: Any) -> str:
    from . import cleantext, wording
    try:
        return wording.plain_title(store, req) or "Run"
    except Exception:  # noqa: BLE001 - a title never hides a result
        return cleantext.clean_title(getattr(req, "summary", "")) or "Run"


def worked_out(req: Any, *, before: Optional[Dict[str, Any]] = None, asked: bool = False) -> Dict[str, Any]:
    """The result of a finished request as its stored fields say, without the stored record."""
    status = req.status if isinstance(req.status, dict) else {}
    at = status.get("finished_at") if isinstance(status.get("finished_at"), (int, float)) else None
    return {"kind": kind_of(req.state, status, mode=req.mode, before=before),
            "link": link_of(status, before),
            "at": float(at or req.updated_at or time.time()),
            "approved": approved_of(req.state, status, before, asked=asked)}


def of_request(store: Any, req: Any, *, asked: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """What one finished request produced, or None while it is not finished. The stored record when
    there is one (recorded True); otherwise worked out from the stored fields (recorded False)."""
    if req is None or req.state not in FINISHED:
        return None
    status = req.status if isinstance(req.status, dict) else {}
    kept = status.get(STATUS_KEY)
    if isinstance(kept, dict) and kept.get("kind") in KIND_NAMES:
        base = {"kind": kept["kind"], "link": str(kept.get("link") or ""),
                "at": float(kept.get("at") or req.updated_at), "approved": bool(kept.get("approved"))}
        recorded = True
    else:
        if asked is None:
            asked = req.id in approved_ids(store, [req.id])
        base = worked_out(req, asked=asked)
        recorded = False
    return {"id": int(req.id), "kind": base["kind"], "name": KIND_NAMES[base["kind"]], "title": _title(store, req),
            "at": base["at"], "source": source_of(req), "approved": base["approved"], "link": base["link"],
            "recorded": recorded}


def record(store: Any, request_id: Any, *, before: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Write the result on a request that has finished (status["work_result"]), leaving its state and
    every other key as they are. Does nothing while it is not finished. Never raises."""
    try:
        req = store.get_request(int(request_id))
        if req is None or req.state not in FINISHED:
            return None
        asked = req.id in approved_ids(store, [req.id])
        kept = worked_out(req, before=before, asked=asked)
        store.put_status(req.id, STATUS_KEY, kept)
        return kept
    except Exception:  # noqa: BLE001 - recording a result never changes what the work did
        logger.debug("[results] could not record the result of #%s", request_id, exc_info=True)
        return None


def _store_of(obj: Any) -> Any:
    for holder in (obj, getattr(obj, "m", None), getattr(obj, "manager", None)):
        store = getattr(holder, "store", None)
        if store is not None and hasattr(store, "put_status"):
            return store
    return None


def _request_in(args: Iterable[Any], kwargs: Dict[str, Any]) -> Tuple[Any, Optional[int]]:
    for value in list(args) + list(kwargs.values()):
        if hasattr(value, "prompt_sha256") and hasattr(value, "status"):
            return value, int(value.id)
    for name in ("request_id", "req_id"):
        if isinstance(kwargs.get(name), int):
            return None, kwargs[name]
    for value in args:
        if isinstance(value, int) and not isinstance(value, bool):
            return None, value
    return None, None


def recorded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Decorate a function a request finishes in: once it returns, the request's result is recorded
    (record above) if it has finished. What the function does and returns is unchanged."""
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            req, rid = _request_in(args[1:], kwargs)
            before = dict(req.status) if req is not None and isinstance(req.status, dict) else None
            try:
                return await fn(*args, **kwargs)
            finally:
                store = _store_of(args[0]) if args else None
                if store is not None and rid is not None:
                    record(store, rid, before=before)
        return wrapper

    @functools.wraps(fn)
    def plain(*args: Any, **kwargs: Any) -> Any:
        req, rid = _request_in(args[1:], kwargs)
        before = dict(req.status) if req is not None and isinstance(req.status, dict) else None
        try:
            return fn(*args, **kwargs)
        finally:
            store = _store_of(args[0]) if args else None
            if store is not None and rid is not None:
                record(store, rid, before=before)
    return plain


# ---- reads ----------------------------------------------------------------------------------
def approved_ids(store: Any, ids: List[int]) -> set:
    """The requests among `ids` the task ledger says he approved (an "approved" event)."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return set()
    out: set = set()
    try:
        with store._lock:
            for k in range(0, len(ids), 500):
                chunk = ids[k:k + 500]
                rows = store._db.execute(
                    "SELECT DISTINCT request_id FROM task_events WHERE kind='approved' AND request_id IN (%s)"
                    % ",".join("?" * len(chunk)), tuple(chunk)).fetchall()
                out.update(int(r["request_id"]) for r in rows if r["request_id"])
    except Exception:  # noqa: BLE001 - without the ledger, the stored status alone decides
        logger.debug("[results] the ledger could not be read", exc_info=True)
    return out


def finished_since(store: Any, since: float, limit: int = 2000) -> List[Any]:
    """Requests that finished at or after `since`, newest first."""
    from .store import Request
    with store._lock:
        rows = store._db.execute(
            "SELECT * FROM requests WHERE state IN ('done','failed','drafted') AND updated_at>=? "
            "ORDER BY updated_at DESC, id DESC LIMIT ?", (float(since), int(limit))).fetchall()
    return [Request.from_row(r) for r in rows]


def window(store: Any, since: float, limit: int = 2000) -> List[Dict[str, Any]]:
    """Every result that finished at or after `since`, newest first."""
    reqs = finished_since(store, since, limit)
    asked = approved_ids(store, [r.id for r in reqs])
    out = []
    for req in reqs:
        row = of_request(store, req, asked=req.id in asked)
        if row is not None:
            out.append(row)
    return out


def counts(rows: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """How many results of each kind, every kind present (0 when none)."""
    out = {k: 0 for k in KIND_KEYS}
    for row in rows:
        out[row["kind"]] = out.get(row["kind"], 0) + 1
    return out


def day_start(now: Optional[float] = None, tz: str = "") -> float:
    """Midnight today in the gateway's timezone."""
    import datetime
    from zoneinfo import ZoneInfo
    from .schedules import DEFAULT_TIMEZONE
    zone = ZoneInfo(tz or DEFAULT_TIMEZONE)
    at = datetime.datetime.fromtimestamp(now if now is not None else time.time(), zone)
    return at.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def summary(store: Any, now: Optional[float] = None, *, limit: int = 300) -> Dict[str, Any]:
    """Today's results and the last 7 days', counted per kind, with the rows of the 7 days."""
    now = time.time() if now is None else float(now)
    today_from, week_from = day_start(now), now - 7 * 86400
    rows = window(store, min(today_from, week_from))
    week = rows
    today = [r for r in rows if r["at"] >= today_from]
    by_today, by_week = counts(today), counts(week)
    return {
        "kinds": [{"key": k, "name": n, "today": by_today[k], "week": by_week[k]} for k, n in KINDS],
        "today": {"from": today_from, "total": len(today), "approved": sum(1 for r in today if r["approved"]),
                  "by_kind": by_today},
        "week": {"from": week_from, "total": len(week), "approved": sum(1 for r in week if r["approved"]),
                 "by_kind": by_week},
        "results": week[:limit],
    }
