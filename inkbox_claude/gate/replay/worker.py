"""One replayed turn: rebuild the store as it was, feed the message through the real gate, record what follows.

Run by the runner inside the sandbox, one process per case:

    python -m <package>.worker --case CASE.yaml --out OUT.json [--code DIR] [--observe]

with GATE_DB_PATH pointing at a temporary copy of the store (never the live one: the worker refuses any
database whose name does not start with blatbot_replay_). The order matters and is fixed:

1. read the case's events from the copy and wind the copy back to the moment they arrived (rewind.py);
2. set the clock to that moment and put up the walls (sandbox.py), before any gate code is imported;
3. build the gate (GateSessionManager) outside a running event loop, so none of its background loops
   (schedules, feeds, suggestions, goals, dreaming) start: only the turn runs;
4. hand the message to the session exactly as the event inbox does, wait until every task the turn started
   has finished or is parked at the start of a Claude Code run, then stop everything;
5. write the outcome (what took the message, the requests, every message out, every run, what the store
   gained) as JSON.

play() is the part the unit tests drive with an invented exchange and a gate built from fakes.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import logging
import os
import sys
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple

from . import rewind as rw
from . import sandbox

logger = logging.getLogger("replay")

DB_PREFIX = "blatbot_replay_"
CURRENT_REQUEST: contextvars.ContextVar = contextvars.ContextVar("replay_request", default=None)
PARKED: set = set()
_PARK = None            # asyncio.Event a parked run waits on; never set
POST_ARRIVAL_KEYS = ("added_to", "request_id")
PARKED_IDLE_S = 15.0     # a run is parked and nothing else has happened for this long: the turn is over
QUIET_IDLE_S = 90.0      # nothing at all has happened for this long: the turn is over
READ_BUILTINS = {"Read", "Glob", "Grep", "LS", "WebSearch", "WebFetch", "TodoWrite"}
# Rough list prices, USD per million tokens, for the spend estimate (update when a provider changes them).
PRICES = {"deepseek": {"in": 0.28, "in_cached": 0.028, "out": 0.42}}


# ---- the store before and after ------------------------------------------------------------------------

def _max_id(db: rw.Db, table: str) -> int:
    try:
        return int((db.q(f"SELECT MAX(id) AS m FROM {table}") or [{"m": 0}])[0]["m"] or 0)
    except Exception:  # noqa: BLE001 - a table this version does not have
        return 0


def snapshot(db: rw.Db) -> Dict[str, Any]:
    """What the turn will be compared against."""
    reqs = {int(r["id"]): r for r in db.q("SELECT id, state, summary, scopes_json, task_id, status_json FROM requests")}
    proofs = {r["name"]: r["value"] for r in db.q("SELECT name, value FROM settings WHERE name LIKE ?",
                                                    (rw.PROOF_KEY + "%",))}
    return {"max": {t: _max_id(db, t) for t in ("messages", "task_events", "outbox", "requests", "followups")},
            "requests": reqs, "proofs": proofs}


def _loads(raw: Any, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def diff(db: rw.Db, before: Dict[str, Any], body: str) -> Dict[str, Any]:
    """What the turn added or changed in the store."""
    mx = before["max"]
    events = db.q("SELECT id, task_id, kind, request_id, text FROM task_events WHERE id > ? ORDER BY id",
                  (mx["task_events"],))
    requests: List[Dict[str, Any]] = []
    for r in db.q("SELECT id, state, summary, scopes_json, task_id, status_json FROM requests ORDER BY id"):
        rid = int(r["id"])
        was = before["requests"].get(rid)
        if was is not None and (was["state"], was["scopes_json"], was["summary"]) == (r["state"], r["scopes_json"], r["summary"]):
            continue
        status = _loads(r["status_json"], {}) or {}
        requests.append({"id": rid, "name": r["summary"], "scopes": _loads(r["scopes_json"], []),
                         "state": r["state"], "task_id": r["task_id"], "new": was is None,
                         "was_state": was["state"] if was is not None else None,
                         "question": ((status.get("ask") or {}).get("question")
                                      or ((status.get("deferred") or {}).get("input") or {}).get("question") or "")})
    proofs: List[Dict[str, Any]] = []
    for r in db.q("SELECT name, value FROM settings WHERE name LIKE ?", (rw.PROOF_KEY + "%",)):
        old = _loads(before["proofs"].get(r["name"]), {}) or {}
        new = _loads(r["value"], {}) or {}
        added = {k: [x for x in (new.get(k) or []) if x not in (old.get(k) or [])]
                 for k in ("history", "reviews", "comments")}
        if any(added.values()) or old.get("status") != new.get("status"):
            proofs.append({"token": r["name"][len(rw.PROOF_KEY):], "caption": new.get("caption") or "",
                           "about": new.get("about") or "", "status": [old.get("status"), new.get("status")],
                           "added": added})
    followups = db.q("SELECT id, kind, request_id, task_id, note FROM followups WHERE id > ?", (mx["followups"],))
    inbound = [e for e in events if e["kind"] == "inbound"]
    task = {"id": inbound[0]["task_id"]} if inbound else None
    if task is not None:
        row = db.q("SELECT title, state FROM tasks WHERE id=?", (task["id"],))
        if row:
            task.update(title=row[0]["title"], state=row[0]["state"])
    return {"task_events": [{k: e[k] for k in ("task_id", "kind", "request_id", "text")} for e in events],
            "requests": requests, "proofs": proofs, "followups": followups, "task": task,
            "messages_added": len(db.q("SELECT id FROM messages WHERE id > ?", (mx["messages"],)))}


# ---- recording what the gate decides -------------------------------------------------------------------

class Turn:
    """Everything recorded while one message is decided."""

    def __init__(self) -> None:
        self.runs: List[Dict[str, Any]] = []
        self.answered: List[Dict[str, Any]] = []
        self.steered: List[int] = []
        self.comments: List[bool] = []
        self.calls: List[Dict[str, Any]] = []      # which handler took the message, in order
        self.sent_context = ""
        self.replied: Optional[Dict[str, Any]] = None
        self.errors: List[str] = []
        self.notes: List[str] = []
        self.spend: Dict[str, Any] = {"usd": 0.0, "calls": {}, "claude_usd": 0.0, "tokens": {}}
        self.max_calls = 150
        self.reads = 0
        self.running_at_start: set = set()
        self.started_at = 0.0                      # the replay clock when the message was handed to the gate
        self.understanding: List[Dict[str, Any]] = []   # each decision of the one-step reading (gate/understand.py)
        self.standin: Any = None                   # exchange.StandIn when the case scripts its runs
        self.ended_at = 0.0
        self.exchange = False                      # a case with steps: runs play out, the real steer is used


def _wrap(obj: Any, name: str, after: Any) -> None:
    """Replace obj.name with a wrapper that calls `after(result, *args)` and returns the result unchanged."""
    orig = getattr(obj, name, None)
    if orig is None:
        return
    if asyncio.iscoroutinefunction(orig):
        async def wrapper(*a: Any, **kw: Any) -> Any:
            res = await orig(*a, **kw)
            try:
                after(res, *a, **kw)
            except Exception:  # noqa: BLE001 - recording never changes the turn
                logger.exception("[replay] recording %s failed", name)
            return res
    else:
        def wrapper(*a: Any, **kw: Any) -> Any:  # type: ignore[misc]
            res = orig(*a, **kw)
            try:
                after(res, *a, **kw)
            except Exception:  # noqa: BLE001
                logger.exception("[replay] recording %s failed", name)
            return res
    wrapper.__wrapped__ = orig  # type: ignore[attr-defined]
    setattr(obj, name, wrapper)


def _system_text(options: Any) -> str:
    sp = getattr(options, "system_prompt", None)
    if isinstance(sp, dict):
        return str(sp.get("append") or sp.get("text") or json.dumps(sp, default=str))
    return str(sp or "")


def _toolless(options: Any) -> bool:
    """A single model turn with no tools and no servers (the gate's own short judgments and phrasings)."""
    if options is None:
        return True
    tools = getattr(options, "tools", None)
    allowed = getattr(options, "allowed_tools", None) or []
    servers = getattr(options, "mcp_servers", None) or {}
    return tools == [] and not allowed and not servers


def is_read_call(name: str, args: Dict[str, Any]) -> bool:
    """A call a replay may let a run make: a read by the gate's own write/send test, never a shell."""
    if name in READ_BUILTINS:
        return True
    if not name.startswith("mcp__"):
        return False
    try:
        from inkbox_claude.gate.jevagent import is_outbound_message, is_write_tool
        return not is_write_tool(name) and not is_outbound_message(name, args or {})
    except Exception:  # noqa: BLE001 - when the code cannot say, it is not a read
        return False


def install_query(turn: Turn) -> None:
    """Claude through the SDK: a tool-less turn runs for real (it is a model call); a run is recorded and
    parked, or with run_reads let make that many read calls first."""
    import claude_agent_sdk as sdk
    real = getattr(sdk.query, "__wrapped__", sdk.query)

    async def counted(prompt: Any, options: Any, kw: Dict[str, Any]) -> Any:
        _count(turn, "claude")
        with sandbox.allow_claude(), sandbox.in_flight():
            async for msg in real(prompt=prompt, options=options, **kw):
                sandbox.touch()
                cost = getattr(msg, "total_cost_usd", None)
                if cost:
                    turn.spend["claude_usd"] += float(cost)
                yield msg

    async def first_text(prompt: Any) -> Tuple[str, Any]:
        if isinstance(prompt, str):
            return prompt, prompt
        it = prompt.__aiter__()
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            return "", prompt
        content = (first or {}).get("message", {}).get("content") if isinstance(first, dict) else first
        if isinstance(content, list):
            text = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        else:
            text = str(content or "")

        async def rest() -> Any:
            yield first
            async for x in it:
                yield x
        return text, rest()

    async def run_query(prompt: Any, options: Any, kw: Dict[str, Any]) -> Any:
        req = CURRENT_REQUEST.get()
        text, prompt = await first_text(prompt)
        rec = next((r for r in reversed(turn.runs) if req is not None and r["request_id"] == getattr(req, "id", None)
                    and "system" not in r), None)
        if rec is None:
            rec = {"request_id": getattr(req, "id", None), "summary": getattr(req, "summary", ""),
                   "scopes": list(getattr(req, "scopes", []) or []), "task_id": None}
            turn.runs.append(rec)
        rec.update(system=_system_text(options), prompt=text, model=getattr(options, "model", None),
                   allowed_tools=list(getattr(options, "allowed_tools", None) or []),
                   servers=sorted((getattr(options, "mcp_servers", None) or {}).keys()),
                   resume=getattr(options, "resume", None), tool_calls=[], query_at=time.time())
        standin = turn.standin
        if standin is not None and req is not None and standin.script_for(
                int(getattr(req, "id", 0) or 0), f"{getattr(req, 'summary', '')}\n{text}") is not None:
            async for msg in standin.run(rec, req, prompt, options):
                yield msg
            return
        if turn.reads > 0:
            async for msg in reads_only(rec, prompt, options, kw):
                yield msg
        await park()

    async def reads_only(rec: Dict[str, Any], prompt: Any, options: Any, kw: Dict[str, Any]) -> Any:
        """The real run, every call refused unless it is a read; stops after turn.reads recorded calls."""
        from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny
        options.allowed_tools = []          # nothing pre-approved: every call reaches the check below
        servers = dict(getattr(options, "mcp_servers", None) or {})
        # In-process servers with nothing behind them here (the replay's stand-in for the gateway's own) are left
        # out: the run reads through the servers it would launch, never through the gateway.
        options.mcp_servers = {k: v for k, v in servers.items()
                               if not (isinstance(v, dict) and v.get("type") == "sdk" and not v.get("instance"))}
        options.permission_mode = "default"
        options.setting_sources = []        # no allow rule from a settings file pre-approves anything
        options.disallowed_tools = sorted(set(list(getattr(options, "disallowed_tools", None) or []) + [
            "Bash", "BashOutput", "KillShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "Task"]))
        orig_can_use = getattr(options, "can_use_tool", None)

        async def can_use(name: str, args: Dict[str, Any], context: Any) -> Any:
            read = is_read_call(name, args or {})
            rec["tool_calls"].append({"tool": name, "args": args, "read": read})
            if not read or len(rec["tool_calls"]) > turn.reads:
                return PermissionResultDeny(message="replay: only reads run here", interrupt=True)
            if orig_can_use is not None:
                got = await orig_can_use(name, args, context)
                if not isinstance(got, PermissionResultAllow):
                    return got
            return PermissionResultAllow()

        options.can_use_tool = can_use
        hooks = dict(getattr(options, "hooks", None) or {})
        hooks.pop("PreToolUse", None)       # the gate's own hook allows writes it was told to; not here
        options.hooks = hooks
        try:
            async for msg in counted(prompt, options, kw):
                yield msg
                if len(rec["tool_calls"]) >= turn.reads:
                    break
        except Exception as exc:  # noqa: BLE001 - what the run did so far is the record
            rec["reads_error"] = f"{type(exc).__name__}: {exc}"

    def query(*, prompt: Any, options: Any = None, **kw: Any) -> Any:
        if _toolless(options):
            return counted(prompt, options, kw)
        return run_query(prompt, options, kw)

    query.__wrapped__ = real  # type: ignore[attr-defined]
    sdk.query = query
    try:
        from inkbox_claude.gate import executor as _ex
        _ex.query = query
    except Exception:  # noqa: BLE001
        pass


async def park() -> None:
    global _PARK
    if _PARK is None:
        _PARK = asyncio.Event()
    task = asyncio.current_task()
    PARKED.add(task)
    sandbox.touch()
    try:
        await _PARK.wait()
    finally:
        PARKED.discard(task)


def _count(turn: Turn, host: str) -> None:
    sandbox.touch()
    turn.spend["calls"][host] = turn.spend["calls"].get(host, 0) + 1
    if sum(turn.spend["calls"].values()) > turn.max_calls:
        sandbox.violation(f"more than {turn.max_calls} model calls in one turn")
        raise PermissionError("replay: model call cap reached")


def install_meter(turn: Turn) -> None:
    """Count every HTTP call the turn makes, and price the ones that report tokens."""
    import httpx

    def note(host: str, resp: Any, stream: bool) -> None:
        if stream:
            return
        try:
            usage = resp.json().get("usage") or {}
        except Exception:  # noqa: BLE001
            return
        if not isinstance(usage, dict):
            return
        tok = turn.spend["tokens"].setdefault(host, {"in": 0, "in_cached": 0, "out": 0})
        cached = int(usage.get("prompt_cache_hit_tokens") or 0)
        tok["in"] += int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0) - cached
        tok["in_cached"] += cached
        tok["out"] += int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)

    orig_async = httpx.AsyncClient.send

    async def send(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        host = str(request.url.host)
        _count(turn, host)
        sandbox.IN_FLIGHT[0] += 1
        try:
            resp = await orig_async(self, request, *a, **kw)
        except BaseException:
            sandbox.IN_FLIGHT[0] = max(0, sandbox.IN_FLIGHT[0] - 1)
            raise
        if kw.get("stream"):
            # A streamed answer is in flight until it is read to the end and closed.
            real_close = resp.aclose

            async def aclose() -> None:
                try:
                    await real_close()
                finally:
                    if not getattr(resp, "_replay_closed", False):
                        resp._replay_closed = True
                        sandbox.IN_FLIGHT[0] = max(0, sandbox.IN_FLIGHT[0] - 1)
            resp.aclose = aclose
        else:
            sandbox.IN_FLIGHT[0] = max(0, sandbox.IN_FLIGHT[0] - 1)
        sandbox.touch()
        note(host, resp, bool(kw.get("stream")))
        return resp

    orig_sync = httpx.Client.send

    def send_sync(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        host = str(request.url.host)
        _count(turn, host)
        resp = orig_sync(self, request, *a, **kw)
        note(host, resp, bool(kw.get("stream")))
        return resp

    httpx.AsyncClient.send = send  # type: ignore[assignment]
    httpx.Client.send = send_sync  # type: ignore[assignment]


def price(turn: Turn) -> float:
    usd = float(turn.spend.get("claude_usd") or 0.0)
    for host, tok in (turn.spend.get("tokens") or {}).items():
        p = PRICES["deepseek"] if "deepseek" in host else None
        if p:
            usd += (tok["in"] * p["in"] + tok["in_cached"] * p["in_cached"] + tok["out"] * p["out"]) / 1e6
    turn.spend["usd"] = round(usd, 4)
    return usd


def instrument(manager: Any, turn: Turn) -> None:
    """Record which handler takes the message and every run the turn starts; nothing here changes a decision."""
    from inkbox_claude.gate import manager as gm
    from inkbox_claude.gate import sentcontext

    real_read = sentcontext.read_for_session

    def read_for_session(session: Any, *a: Any, **kw: Any) -> Any:
        got = real_read(session, *a, **kw)
        try:
            turn.sent_context = str(got[0] or "")
            turn.replied = got[3] if isinstance(got[3], dict) else None
        except Exception:  # noqa: BLE001
            pass
        return got

    sentcontext.read_for_session = read_for_session

    def took(name: str) -> Any:
        def after(res: Any, *a: Any, **kw: Any) -> None:
            turn.calls.append({"handler": name, "took": bool(res)})
        return after

    for name in ("handle_approver_command", "handle_followup_phrase"):
        _wrap(manager, name, took(name))

    def answered(res: Any, *a: Any, **kw: Any) -> None:
        if res is not None:
            turn.answered.append({"request": int(res.id), "how": "question", "task_id": None,
                                  "question": ((res.status or {}).get("ask") or {}).get("question") or ""})
    _wrap(manager, "_waiting_question_answered", answered)

    def decided(res: Any, request_id: Any = None, decision: Any = None, *a: Any, **kw: Any) -> None:
        if request_id is not None and not any(x["request"] == int(request_id) for x in turn.answered):
            turn.answered.append({"request": int(request_id), "how": f"decision: {decision}", "task_id": None,
                                  "question": ""})
    _wrap(manager, "decide_request", decided)

    def steered(res: Any, session: Any = None, running: Any = None, *a: Any, **kw: Any) -> None:
        if res and running is not None:
            turn.steered.append(int(running.id))
    _wrap(gm.GateSession, "_steer_into_run", steered)

    try:
        from inkbox_claude.gate import proofreview
        _wrap(proofreview, "comment", lambda res, *a, **kw: turn.comments.append(bool(res)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from inkbox_claude.gate import runstatus
        _wrap(runstatus, "answer", took("run_status"))
    except Exception:  # noqa: BLE001
        pass

    try:
        from inkbox_claude.gate import understand

        def seen(event: Dict[str, Any]) -> None:
            turn.understanding.append({k: event.get(k) for k in (
                "mode", "decision", "error", "seconds", "usd", "model", "facts", "record", "guard", "action", "rendered")})
        understand.observers.append(seen)
    except Exception:  # noqa: BLE001 - a version without the one-step reading
        pass

    ex = manager.executor
    real_run = ex.run

    async def run(req: Any, *a: Any, **kw: Any) -> Any:
        turn.runs.append({"request_id": int(req.id), "summary": req.summary, "scopes": list(req.scopes or []),
                          "task_id": None, "context": str(kw.get("context") or (a[0] if a else "") or ""),
                          "continuation": str(kw.get("continuation") or ""),
                          "prior_work": bool(kw.get("prior_work")), "at": time.time()})
        token = CURRENT_REQUEST.set(req)
        try:
            return await real_run(req, *a, **kw)
        finally:
            CURRENT_REQUEST.reset(token)

    ex.run = run

    real_steer = getattr(ex, "steer", None)

    def steer(request_id: int, text: str) -> bool:
        # A run that was running when the message arrived had its input open; in a whole exchange a run the replay
        # itself started (a stand-in) takes his words through the real steer.
        if int(request_id) in turn.running_at_start and not (turn.standin and int(request_id) in turn.standin.state):
            turn.calls.append({"handler": "steer", "took": True, "request": int(request_id)})
            return True
        if turn.exchange and real_steer is not None:
            took = bool(real_steer(request_id, text))
            turn.calls.append({"handler": "steer", "took": took, "request": int(request_id)})
            return took
        return False

    if hasattr(ex, "steer"):
        ex.steer = steer


# ---- the turn ------------------------------------------------------------------------------------------

def _set_room(session: Any, meta: Dict[str, Any], mode: str) -> None:
    """What the gateway tells a session about the room it is in (gateway._set_room), from the event's meta."""
    if meta.get("conversation_kind") != "group":
        session.room = ""
        return
    try:
        from inkbox_claude.gate import rooms
        from inkbox_claude.instance import OWNER_FIRST
        session.room = rooms.room_note(channel={"telegram": "Telegram", "imessage": "iMessage",
                                                "whatsapp": "WhatsApp"}.get(mode, mode),
                                       title=meta.get("group_title") or "",
                                       me=os.getenv("TELEGRAM_BOT_NAME") or "Blatbot",
                                       members=[m for m in meta.get("_inbox_members") or [] if m],
                                       principal=OWNER_FIRST)
    except Exception:  # noqa: BLE001
        logger.exception("[replay] could not set the room")


async def play(manager: Any, events: List[Dict[str, Any]], turn: Turn, recorder: sandbox.Recorder, *,
               settle_s: float = 300.0, parked_idle_s: float = PARKED_IDLE_S,
               quiet_idle_s: float = QUIET_IDLE_S) -> None:
    """Hand the events to their session as the event inbox does, then wait for the turn to come to rest."""
    newest = events[-1]
    meta = json.loads(newest["meta_json"]) if isinstance(newest.get("meta_json"), str) else dict(newest.get("meta") or {})
    for key in POST_ARRIVAL_KEYS:          # written onto the event by the gate after it arrived
        meta.pop(key, None)
    meta["_inbox_arrived_at"] = float(newest["created_at"])
    meta["_inbox_event_ids"] = [int(e["id"]) for e in events]
    body = "\n\n".join(str(e["body"]) for e in events)
    session = manager.get(newest["chat_id"])
    _set_room(session, meta, newest["mode"])
    me = asyncio.current_task()
    started = set(asyncio.all_tasks())
    turn.started_at = time.time()
    try:
        await session.handle_inbound(body, newest["mode"], meta, raise_errors=True)
    except Exception as exc:  # noqa: BLE001 - the error is the outcome
        turn.errors.append(f"the turn raised {type(exc).__name__}: {exc}")
        logger.error("[replay] turn raised:\n%s", traceback.format_exc())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settle_s
    rested = False
    while loop.time() < deadline:
        busy = [t for t in asyncio.all_tasks() if t is not me and t not in started and not t.done()
                and t not in PARKED and t is not getattr(manager, "_outbox_task", None)]
        idle = time.monotonic() - sandbox.LAST_ACTIVITY[0]
        # At rest: nothing left to do, or every run it started is parked and nothing has happened for a
        # while (the tasks still open are the ones waiting on those runs), or nothing at all for long.
        if not busy or (PARKED and idle >= parked_idle_s):
            rested = True
            break
        if idle >= quiet_idle_s:
            rested = True
            turn.notes.append(f"{len(busy)} task(s) still open after {quiet_idle_s:.0f} s with nothing happening")
            for t in busy:
                frames = t.get_stack(limit=8)
                logger.info("[replay] still open: %s at %s", t.get_name(),
                            " <- ".join(f"{f.f_code.co_name}:{f.f_lineno}" for f in frames))
            break
        await asyncio.sleep(0.25)
    if not rested:
        turn.errors.append(f"the turn did not come to rest within {settle_s:.0f} s")
    logger.info("[replay] the turn %s; stopping %d task(s)", "came to rest" if rested else "did not come to rest",
                len([t for t in asyncio.all_tasks() if not t.done()]) - 1)
    recorder.frozen = True
    left = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
    for t in left:
        t.cancel()
    if left:
        await asyncio.wait(left, timeout=10)


async def play_exchange(manager: Any, ex: Any, turn: Turn, recorder: sandbox.Recorder, *, watch_s: float = 900.0,
                        settle_s: float = 600.0, parked_idle_s: float = PARKED_IDLE_S,
                        quiet_idle_s: float = QUIET_IDLE_S) -> None:
    """Play every step of a whole exchange (exchange.Exchange), then let the replay clock run on until the gate
    comes to rest or `watch_s` seconds have passed on it, whichever is first."""
    me = asyncio.current_task()
    started = set(asyncio.all_tasks())
    turn.started_at = time.time()
    ex.build_inbox()
    try:
        await ex.play()
    except Exception as exc:  # noqa: BLE001 - the error is the outcome
        turn.errors.append(f"the exchange raised {type(exc).__name__}: {exc}")
        logger.error("[replay] exchange raised:\n%s", traceback.format_exc())
    loop = asyncio.get_running_loop()
    last = loop.time()
    real_start = time.monotonic()
    rested = False
    while True:
        busy = [t for t in asyncio.all_tasks() if t is not me and t not in started and not t.done()
                and t not in PARKED and t is not getattr(manager, "_outbox_task", None)]
        idle = time.monotonic() - sandbox.LAST_ACTIVITY[0]
        if not busy or (PARKED and idle >= parked_idle_s and not sandbox.IN_FLIGHT[0]):
            rested = True
            break
        if loop.time() - last >= watch_s:
            rested = True
            turn.notes.append(f"{len(busy)} task(s) still open {watch_s:.0f} s (replay clock) after his last step")
            break
        if idle >= quiet_idle_s and not sandbox.IN_FLIGHT[0]:
            rested = True
            turn.notes.append(f"{len(busy)} task(s) still open after {quiet_idle_s:.0f} s with nothing happening")
            break
        if time.monotonic() - real_start >= settle_s:
            break
        await sandbox.virtual_sleep(1.0)
    if not rested:
        turn.errors.append(f"the exchange did not come to rest within {settle_s:.0f} s")
    turn.ended_at = time.time()
    recorder.frozen = True
    left = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
    for t in left:
        t.cancel()
    if left:
        await asyncio.wait(left, timeout=10)


def seen_by_him(manager: Any, recorder: sandbox.Recorder) -> List[Dict[str, Any]]:
    """Everything that showed up in his chat, in order: messages the gate sent him and Telegram messages it posted
    there directly (a tap's question), each with its time on the replay clock. Edits are not new messages."""
    owner = str(getattr(manager, "approver_telegram_id", "") or "")
    out = [{"at": float(s["at"]), "text": s["text"], "card": bool(s.get("card")), "buttons": s.get("buttons") or [],
            "message_id": s.get("message_id"), "ask_request_id": s.get("ask_request_id"), "via": "send"}
           for s in recorder.sent if s.get("to_owner") and not s.get("after_freeze") and str(s.get("text") or "").strip()]
    out += [{"at": float(t.get("at") or 0), "text": t["text"], "card": bool(t.get("buttons")), "buttons": t.get("buttons") or [],
             "message_id": t.get("message_id"), "ask_request_id": None, "via": t["method"]}
            for t in recorder.telegram if t["method"].startswith("send") and owner and t.get("chat_id") == owner
            and not t.get("after_freeze") and str(t.get("text") or "").strip()]
    return sorted(out, key=lambda x: x["at"])


def exchange_record(manager: Any, ex: Any, turn: Turn, recorder: sandbox.Recorder,
                    states: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What a whole exchange adds to the outcome: its steps, what he saw and when, the stand-ins, the states."""
    t0 = float(turn.started_at or 0)
    rel = (lambda t: None if t is None else round(float(t) - t0, 1))
    seen = seen_by_him(manager, recorder)
    for x in seen:
        x["t"] = rel(x["at"])
    steps = [dict(s, t=rel(s.get("at"))) for s in ex.steps]
    standins = turn.standin.summary() if turn.standin is not None else []
    for st in standins:
        st["t_start"], st["t_end"] = rel(st.get("started_at")), rel(st.get("ended_at"))
        for c in st["calls"]:
            c["t"] = rel(c.get("at"))
    for s in states:
        s["t"] = rel(s["at"])
    # A message posted to his chat straight through Telegram (a tap's question) is something he saw: the checks on
    # what was said read it too.
    direct = [{"to_owner": True, "here": True, "card": x["card"], "text": x["text"], "buttons": x["buttons"],
               "at": x["at"], "via": x["via"]} for x in seen if x["via"] != "send"]
    return {"exchange": True, "steps": steps, "seen": seen, "standins": standins, "states": states,
            "ended_t": rel(turn.ended_at or None), "sent": list(recorder.sent) + direct}


def timing(turn: Turn, sent: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Seconds from the message reaching the gate to the first thing he would see: the first message to him (an
    answer, a question, a card, an acknowledgement) or, when none came first, the moment a run began (its result is
    what he sees next). Both on the replay's clock."""
    t0 = float(turn.started_at or 0)
    first_sent = min((float(s["at"]) for s in sent if (s.get("to_owner") or s.get("here")) and not s.get("after_freeze")
                      and str(s.get("text") or "").strip()), default=None)
    first_run = min((float(r["at"]) for r in turn.runs if r.get("at")), default=None)
    seen = [x for x in (first_sent, first_run) if x is not None]
    first = min(seen) if seen else None
    return {"started": t0, "first_sent_s": None if first_sent is None or not t0 else round(first_sent - t0, 2),
            "run_began_s": None if first_run is None or not t0 else round(first_run - t0, 2),
            "first_seen_s": None if first is None or not t0 else round(first - t0, 2),
            "first_seen": None if first is None else ("message" if first == first_sent else "run")}


def outcome(case: Dict[str, Any], events: List[Dict[str, Any]], turn: Turn, recorder: sandbox.Recorder,
            changes: Dict[str, Any], fidelity: Dict[str, Any]) -> Dict[str, Any]:
    newest = events[-1]
    chat = str(newest["chat_id"])
    for s in recorder.sent:
        s["here"] = s["target"] == chat or s["target"] == chat.split(":", 1)[-1]
    answered = list(turn.answered)
    for e in changes["task_events"]:
        text = str(e.get("text") or "")
        if e["kind"] == "approved" and " answered: " in text and e.get("request_id") is not None:
            if not any(a["request"] == int(e["request_id"]) for a in answered):
                answered.append({"request": int(e["request_id"]), "how": "answered", "question": ""})
    by_req = {r["id"]: r for r in changes["requests"]}
    for a in answered:
        r = by_req.get(a["request"])
        if r is not None:
            a["task_id"] = r.get("task_id")
            a["question"] = a.get("question") or r.get("question") or ""
    for run in turn.runs:
        r = by_req.get(run["request_id"])
        if r is not None:
            run["task_id"] = r.get("task_id")
    comments = [p for p in changes["proofs"] if p["added"].get("comments") or any(
        (x or {}).get("verdict") == "comment" or (x or {}).get("words") for x in p["added"].get("reviews") or [])]
    if any(turn.comments) and not comments:
        comments = [{"token": "", "caption": "(a proof)", "added": {}}]
    price(turn)
    return {
        "timing": timing(turn, recorder.sent), "understanding": turn.understanding,
        "case": case["id"], "message": {"chat_id": chat, "mode": newest["mode"], "message_id": str(json.loads(newest["meta_json"]).get("message_id") or "") if isinstance(newest.get("meta_json"), str) else "",
                                        "body": "\n\n".join(str(e["body"]) for e in events),
                                        "events": [int(e["id"]) for e in events], "at": float(fidelity["at"])},
        "path": {"answered": answered, "comment": comments, "steered": sorted(set(turn.steered)),
                 "handlers": turn.calls},
        "replied_to": turn.replied, "sent_context": turn.sent_context, "task": changes["task"],
        "requests": changes["requests"], "sent": recorder.sent, "telegram": recorder.telegram, "runs": turn.runs,
        "task_events": changes["task_events"], "proofs": changes["proofs"], "followups": changes["followups"],
        "violations": list(sandbox.VIOLATIONS), "refused_reads": list(sandbox.REFUSED_READS),
        "errors": turn.errors, "notes": turn.notes,
        "fidelity": fidelity["notes"],
        "rewound": fidelity["deleted"], "spend": turn.spend,
    }


# ---- the process ---------------------------------------------------------------------------------------

def _db_name(url: str) -> str:
    from urllib.parse import urlparse
    return urlparse(url).path.lstrip("/")


def _connect(url: str) -> rw.Db:
    import psycopg
    return rw.Db(psycopg.connect(url, autocommit=False), "pg")


def _hosts() -> Tuple[List[str], List[int]]:
    from urllib.parse import urlparse
    hosts = ["api.deepseek.com", "api.typesafe.ai", "api.openai.com", "api.anthropic.com"]
    ports: List[int] = []
    memory = ("GRAPHITI_URL",) if (os.getenv("MEMORY_BACKEND") or "graphiti").strip().lower() == "graphiti" else ()
    for var in ("DEEPSEEK_BASE_URL", "GATE_SEARCH_URL", "OPENAI_BASE_URL") + memory:
        u = urlparse(os.getenv(var) or "")
        if u.hostname:
            if u.hostname in ("127.0.0.1", "localhost", "::1"):
                ports.append(int(u.port or 80))
            else:
                hosts.append(u.hostname)
    hosts += [h for h in (os.getenv("REPLAY_ALLOW_HOSTS") or "").split(",") if h.strip()]
    return hosts, ports


def _when(value: Any) -> Optional[float]:
    """An ISO time from the graph as epoch seconds; None when absent or unreadable."""
    if not value:
        return None
    try:
        from datetime import datetime, timezone
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def as_of(fact: Dict[str, Any], at: float) -> Optional[Dict[str, Any]]:
    """One fact as the graph held it at `at`: None when it was learned later (created_at) or was no longer
    believed by then (expired_at); a fact that stopped being true or believed only later reads as still current."""
    created = _when(fact.get("created_at"))
    if created is None or created > at:
        return None
    expired = _when(fact.get("expired_at"))
    if expired is not None and expired <= at:
        return None
    out = dict(fact)
    if expired is not None:
        out["expired_at"] = None
    invalid = _when(out.get("invalid_at"))
    if invalid is not None and invalid > at:
        out["invalid_at"] = None
    return out


def bound_brain(at: float) -> None:
    """Long-term memory as it was when the message arrived, read-only: the graph's own search only (no write, no
    other route), asked as of that moment, and of what comes back only facts learned before it (as_of). Nothing a
    later message taught the graph reaches the turn; facts learned earlier but since retired by the owner stay out
    as they do live (the retired list is today's)."""
    from datetime import datetime, timezone
    from inkbox_claude.gate import graphmem
    iso = datetime.fromtimestamp(at, timezone.utc).isoformat()
    real_search, real_post = graphmem.search, graphmem._post

    def search(query: str, chat_id: str, is_approver: bool, max_facts: int = graphmem.MAX_FACTS,
               timeout: float = graphmem.RECALL_TIMEOUT, groups: Any = graphmem._ALL, as_of_: str = "",
               **kw: Any) -> List[Dict[str, Any]]:
        got = real_search(query, chat_id, is_approver, max_facts * 3, timeout, groups, iso)
        kept = [f for f in (as_of(x, at) for x in got) if f is not None]
        return kept[:max_facts]

    def post(path: str, payload: Dict[str, Any], timeout: float) -> Any:
        if path != "/search":
            sandbox.violation(f"a write to long-term memory ({path})")
            raise PermissionError("replay: long-term memory is read-only here")
        return real_post(path, payload, timeout)

    def refused(*a: Any, **kw: Any) -> Any:
        raise PermissionError("replay: only the graph's search is read here")

    graphmem.search = search
    graphmem._post = post
    graphmem._get = refused
    graphmem.record = lambda *a, **kw: None          # what the turn says is not taught to the graph
    graphmem.write_now = lambda *a, **kw: False


def guard_database(name: str) -> None:
    """The gate may open the temporary copy and nothing else."""
    from inkbox_claude.gate import pgdb
    real_init = pgdb.PGConnection.__init__

    def init(self: Any, dsn: str, *a: Any, **kw: Any) -> None:
        if _db_name(str(dsn)) != name:
            sandbox.violation("a database other than the replay's copy")
            raise PermissionError("replay: only the temporary copy of the store may be opened")
        real_init(self, dsn, *a, **kw)

    pgdb.PGConnection.__init__ = init  # type: ignore[assignment]


def build_manager(recorder: sandbox.Recorder) -> Any:
    from inkbox_claude import telegram
    from inkbox_claude.config import read_config
    from inkbox_claude.gate.manager import GateSessionManager
    telegram._call = recorder.telegram_call  # every Bot API call is recorded, none is made
    try:
        # The coding-agent sessions live now are not the ones live then: none are, in a replay.
        from inkbox_claude.gate import agentmux

        def no_tmux(*a: Any, **kw: Any) -> Any:
            raise agentmux.AgentMuxError("a replay sees no live coding sessions")
        agentmux._tmux = no_tmux
    except Exception:  # noqa: BLE001 - a version without coding sessions
        pass
    cfg = read_config()
    manager = GateSessionManager(cfg=cfg, send_fn=recorder.send_fn, mcp_server={"type": "sdk", "name": "inkbox"},
                                 identity_info={}, store_path=cfg.gate_db_path, exec_cwd=cfg.gate_exec_dir,
                                 standing_path=getattr(cfg, "gate_standing_path", None))
    manager.directory_client = None
    manager.gateway = None
    recorder.owner_target = manager._is_owner_target
    return manager


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="replay-worker")
    p.add_argument("--case", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--code", default="")
    p.add_argument("--observe", action="store_true", help="record connections instead of refusing them")
    p.add_argument("--settle", type=float, default=300.0)
    p.add_argument("--max-calls", type=int, default=150)
    p.add_argument("--understand", default="", choices=["", "off", "shadow", "on"],
                   help="the one-step reading (gate/understand.py) for this turn; empty: as the store has it")
    p.add_argument("--no-brain", action="store_true", help="long-term memory off (it is read as of the message)")
    args = p.parse_args(argv)
    from . import cases
    case = cases.load_file(args.case)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    logging.basicConfig(filename=os.path.splitext(os.path.abspath(args.out))[0] + ".log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    url = os.getenv("GATE_DB_PATH") or ""
    name = _db_name(url)
    if not name.startswith(DB_PREFIX):
        print("refusing: GATE_DB_PATH is not a replay copy", file=sys.stderr)
        return 2
    for var in ("GATE_PG_URL", "GATE_PG_CONTAINER", "TELEGRAM_SHADOW"):
        os.environ.pop(var, None)
    if args.no_brain or (os.getenv("MEMORY_BACKEND") or "graphiti").strip().lower() != "graphiti":
        os.environ["MEMORY_BACKEND"] = "none"
    os.environ["GATE_LOCAL_SOCKET"] = "off"

    db = _connect(url)
    marks = ",".join("?" * len(case["events"]))
    events = db.q(f"SELECT * FROM inbox_events WHERE id IN ({marks}) ORDER BY id", case["events"])
    if len(events) != len(case["events"]):
        print(f"the copy lacks event(s) {case['events']}", file=sys.stderr)
        return 3
    at = float(case.get("at") or min(float(e["created_at"]) for e in events))
    fidelity = rw.rewind(db, at, keep_events=case["events"])
    fidelity["at"] = at
    steps = bool(case.get("steps"))
    if steps:
        from . import exchange as exm
        exm.install_state_log(db)
        exm.Exchange(None, db, case, None).hold_events(case["events"])
        fidelity["notes"].append("a whole exchange: his messages arrive through the event inbox at their own times; "
                                 "his taps go to the card handlers; scheduled timers and feeds do not run")
    if args.understand:
        # The copy's own setting would win over the environment (settings.raw): the switch is the run's choice.
        db.x("DELETE FROM settings WHERE name=?", ("GATE_UNDERSTAND",))
        os.environ["GATE_UNDERSTAND"] = args.understand
        fidelity["notes"].append(f"the one-step reading was {args.understand} for this run")
    before = snapshot(db)
    db.conn.commit()

    sandbox.set_clock(at)
    hosts, ports = _hosts()
    walls = sandbox.Walls(hosts, ports, observe=args.observe)
    walls.install()

    import inkbox_claude
    where = os.path.dirname(os.path.dirname(os.path.abspath(inkbox_claude.__file__)))
    if args.code and os.path.realpath(where) != os.path.realpath(args.code):
        print(f"refusing: the gate code came from {where}, not {args.code}", file=sys.stderr)
        return 4
    guard_database(name)
    if (os.getenv("MEMORY_BACKEND") or "graphiti").strip().lower() == "graphiti":
        bound_brain(at)
        fidelity["notes"].append("long-term memory read as of the message: only facts learned before it, searches only")
    turn = Turn()
    turn.max_calls = args.max_calls
    turn.reads = int(case.get("run_reads") or 0)
    turn.running_at_start = set(fidelity["running"])
    if steps:
        turn.exchange = True
        turn.standin = exm.StandIn(case.get("runs") or [])
    recorder = sandbox.Recorder()
    install_meter(turn)
    install_query(turn)
    manager = build_manager(recorder)
    for tid in fidelity["reindex"]:
        try:
            manager.store.reindex_task(int(tid))
        except Exception:  # noqa: BLE001
            logger.exception("[replay] could not reindex T%s", tid)
    instrument(manager, turn)
    # Our own loop, never closed: a gate task that swallows its cancellation must not hold the process,
    # which ends with os._exit once the outcome is written (main's caller).
    if steps:
        loop = sandbox.warp_loop()
        asyncio.set_event_loop(loop)
        ex = exm.Exchange(manager, db, case, recorder, set_room=_set_room, post_arrival_keys=POST_ARRIVAL_KEYS)
        loop.run_until_complete(play_exchange(manager, ex, turn, recorder, watch_s=float(case.get("watch") or 900),
                                              settle_s=max(args.settle, 600.0)))
    else:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(play(manager, events, turn, recorder, settle_s=args.settle))
    db.conn.rollback()
    changes = diff(db, before, "\n\n".join(str(e["body"]) for e in events))
    result = outcome(case, events, turn, recorder, changes, fidelity)
    if steps:
        result.update(exchange_record(manager, ex, turn, recorder, exm.read_state_log(db)))
    result["code"] = where
    result["observed"] = walls.seen
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, default=str, indent=1)
    logger.info("[replay] outcome written")
    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    finally:
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
