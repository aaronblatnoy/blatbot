"""A goal's look on the heartbeat: where everything stands, gathered in code, and one decision.

The owner's rule (2026-12-12): on each heartbeat a goal gets the context of where everything stands, and
it either waits on pending tasks (something scheduled, or a response awaited), creates a new event from
new information, or finishes; goals go a step beyond single runs.

One look at a goal that has a plan (goalplan.py) is, in this order:

* Gather (gather(), code only, no model): the fixed check's reading; every activity with its state read
  from the real system (goals.plan_of); every piece of work the goal started and its state (running,
  waiting on his yes, waiting on his answer, finished with its recorded result from results.py, failed,
  declined); every timer tied to it (a reply's expected time, a set time, and the goal's own timer rows
  in the follow-ups table); and what is new since the last look (a request of it that finished or was
  held, failed or was declined; his yes; his answer to its question; a reply on one of its tasks; a feed
  item the triage tied to it; a timer that fired; the check's number that moved). A fingerprint of that
  snapshot tells "nothing changed" from "something changed".
* Decide. FINISH when the fixed check reads true (goalbeat.check_goal, as before: no run can declare a
  goal met). WAIT when nothing is new, no activity is ready to start, and every open activity waits on
  something that will wake the goal (his yes, a reply with its expected time, a task still running, a set
  time, a subgoal): no model run, no message, one line in the goal's log saying what it waits on and until
  when, and the next look at the earliest of those times, capped by the goal's cadence. ACT otherwise:
  start what is ready, and only when the plan itself must change (new information, a no, a failure, a late
  reply, nothing left that is ready, or his "look now") one planning run that rewrites the plan under
  goalplan.check_plan.
* Guard against looping (stalled()): a goal that has acted STALL_ACTS times in a row with neither its
  check nor its plan moving stops acting and asks him its one question (goalbeat.ask_once), never loops.

What the look found and decided is kept on the goal (goals.look_json) and served in the console's goal
data (goals.project_view: "snapshot"). He reads one line per look in the goal's log (kind "look").
A goal with an old flat checklist is not looked at this way: it moves exactly as before.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import hashlib
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from . import goalplan, goals, ownertext

# Acts in a row with neither the check nor the plan moving, before the goal stops and asks him once.
STALL_ACTS = 4
# A look is never set sooner than this after the last one (a reply expected "now" still waits a minute).
MIN_LOOK_S = 60.0
# The work a goal started: its planning runs ("check"), its activity runs ("activity"), its events
# ("event", goalwork.py) and its one question ("ask"). A feed item tied to it is "signal".
WORK_ROLES = ("activity", "check", "event", "ask")
# What is new and means the plan itself may have to change: one planning run.
PLAN_NEWS = ("signal", "answered", "reply", "found", "moved", "memory")
# Goal log kinds that are news when they were written after the last look.
NEWS_EVENTS = ("signal", "reply", "found", "timer")
_KEEP_WORK = 30


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def state_of(g: Dict[str, Any]) -> Dict[str, Any]:
    """What the last look kept on the goal."""
    look = g.get("look")
    return dict(look) if isinstance(look, dict) else {}


def when(ts: Optional[float]) -> str:
    """A time in his words ("Tue 3:00 PM")."""
    if not ts:
        return ""
    try:
        from datetime import datetime
        from .hosttools import _EASTERN
        return datetime.fromtimestamp(float(ts), _EASTERN).strftime("%a %-I:%M %p")
    except Exception:
        return time.strftime("%a %H:%M", time.localtime(float(ts)))


# -- gather -------------------------------------------------------------------------------------

def req_label(req: Any) -> str:
    """A request's state in a few plain words."""
    return label(str(getattr(req, "state", "") or ""))


def label(state: str) -> str:
    """A request state in a few plain words (approved and running are both "running")."""
    if state in ("approved", "running"):
        return "running"
    if state in ("pending", "waiting"):
        return "waiting on your yes"
    if state == goals.ASKED_STATE:
        return "waiting on your answer"
    if state in ("done", "drafted"):
        return "finished"
    if state == "failed":
        return "failed"
    if state in ("rejected", "expired"):
        return "declined"
    if state in ("cancelled", "stopped"):
        return "stopped"
    if state == "held":
        return "held by the usage limit"
    return state


def activity_of(req: Any) -> str:
    """The plan activity a request of the goal works on ("" for a planning run or a question)."""
    st = getattr(req, "status", None) or {}
    act = (((st.get("prepare") or {}).get("item") or {}).get("activity")
           or (st.get("goal_event") or {}).get("activity") or {})
    return str(act.get("id") or "") if isinstance(act, dict) else ""


def work(store: Any, g: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every piece of work the goal started, newest first, each with its state and, once finished, its
    recorded result (results.py: kind and name only, never a message body)."""
    from . import results
    rows: List[Dict[str, Any]] = []
    for link in goals.links(store, g["id"]):
        role = str(link.get("role") or "")
        if role not in WORK_ROLES + ("signal",):
            continue
        req = store.get_request(int(link["request_id"]))
        if req is None:
            continue
        row: Dict[str, Any] = {"request_id": int(req.id), "role": role, "state": req.state, "label": req_label(req),
                               "activity": activity_of(req), "title": ownertext.one_line(req.summary or "", 160)}
        if req.state in results.FINISHED:
            try:
                r = results.of_request(store, req)
            except Exception:
                r = None
            if r:
                row["result"] = {"kind": r["kind"], "name": r["name"]}
        rows.append(row)
    return rows


def timers(store: Any, acts: List[Dict[str, Any]], now: float) -> List[Dict[str, Any]]:
    """Every timer tied to the goal: a reply's expected time, a set time, and the goal timer row behind
    each (goalwork.py keeps them in the follow-ups table, so they are on the console's Timers page)."""
    out: List[Dict[str, Any]] = []
    for a in acts:
        if a["state"] != "waiting" and not (a["state"] == "todo" and a.get("at")):
            continue
        row: Dict[str, Any] = {"activity": a["id"], "text": a["text"]}
        if a["kind"] == "reply" and isinstance(a.get("started_at"), (int, float)):
            row.update(what="a reply expected", at=float(a["started_at"]) + float(a["hours"]) * 3600.0)
        elif a.get("at"):
            row.update(what="set for", at=float(a["at"]))
        else:
            continue
        if a.get("timer_id"):
            row["timer_id"] = int(a["timer_id"])
            try:
                t = store.get_followup(int(a["timer_id"]))
            except Exception:
                t = None
            if t:
                row["status"] = t.get("status")
                row["at"] = float(t.get("due_at") or row["at"])
        row["late"] = goalplan.late(a, now) if a["kind"] == "reply" else False
        out.append(row)
    return out


def _transition(prev: str, row: Dict[str, Any]) -> str:
    label = row["label"]
    if label == "finished":
        return "answered" if row["role"] == "ask" else "finished"
    if label in ("failed", "declined", "stopped"):
        return label if label != "stopped" else "declined"
    if label == "waiting on your yes":
        return "held"
    if label == "running" and prev in ("pending", "waiting"):
        return "yes"
    return "changed"


def news(store: Any, g: Dict[str, Any], look: Dict[str, Any], rows: List[Dict[str, Any]],
         check: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What is new since the last look and belongs to this goal."""
    seen = look.get("seen") if isinstance(look.get("seen"), dict) else {}
    out: List[Dict[str, Any]] = []
    for r in rows:
        prev = seen.get(str(r["request_id"]))
        if prev is None or label(str(prev)) == r["label"]:
            # Work the goal itself just started is not news; nor is what has not moved.
            continue
        kind = _transition(str(prev), r)
        if kind == "answered":
            continue                    # his answer is read from the goal's log below, with his words
        out.append({"kind": kind, "request_id": r["request_id"], "activity": r["activity"],
                    "text": f"#{r['request_id']} {r['label']}" + (f": {r['result']['name']}" if r.get("result") else "")})
    since = float(look.get("at") or 0)
    if since:
        for e in goals.events(store, g["id"], 40, since=since):
            if float(e["created_at"]) <= since:
                continue
            if e["kind"] in NEWS_EVENTS:
                out.append({"kind": e["kind"], "request_id": e.get("request_id"), "text": e["text"]})
            elif e["kind"] == "note" and str(e["text"]).startswith(f"{_OWNER_FIRST} answered"):
                # His answer to the goal's one question (goals.decide).
                out.append({"kind": "answered", "request_id": e.get("request_id"), "text": e["text"]})
    before = look.get("check") if isinstance(look.get("check"), dict) else None
    if before is not None and (before.get("ok"), before.get("value")) != (check.get("ok"), check.get("value")):
        out.append({"kind": "moved", "text": f"the check read {check.get('value') if check.get('value') is not None else check.get('ok')}"})
    for w in look.get("wakes") or []:
        if isinstance(w, dict) and w.get("why"):
            out.append({"kind": str(w.get("kind") or "wake"), "text": str(w["why"])})
    return out


def check_of(obs: Dict[str, Any]) -> Dict[str, Any]:
    """The fixed check's reading (and the standing metric's), without the evidence words."""
    d = obs.get("done") or {}
    m = obs.get("metric") or {}
    return {"ok": d.get("ok"), "value": m.get("value") if m else d.get("value")}


def waits(acts: List[Dict[str, Any]], tmrs: List[Dict[str, Any]], now: float) -> List[Dict[str, Any]]:
    """What each open activity waits on, and until when when that is known. Each is something that
    wakes the goal by itself: his yes, his answer, a task finishing, a reply, a timer, a subgoal."""
    at = {t["activity"]: t.get("at") for t in tmrs}
    out: List[Dict[str, Any]] = []
    for a in acts:
        state = a["state"]
        until = None
        if state == "yes":
            on = f"your yes on {a['text']}"
        elif state == "running" and a["kind"] == "goal":
            on = f"the subgoal {a['text']}"
        elif state == "running":
            on = f"{a['text']} to finish"
        elif state == "waiting" and a["kind"] == "reply":
            on = f"a reply for {a['text']}"
            due = at.get(a["id"])
            if due and float(due) > now and not a.get("late_seen"):
                until = float(due)
        elif state == "waiting" or (state == "todo" and a.get("at") and float(a["at"]) > now):
            on = f"{a['text']} at its set time"
            due = at.get(a["id"]) or a.get("at")
            until = float(due) if due else None
        else:
            continue
        out.append({"activity": a["id"], "on": on, "until": until})
    return out


def gather(store: Any, g: Dict[str, Any], obs: Dict[str, Any], acts: List[Dict[str, Any]],
           now: float) -> Dict[str, Any]:
    """One snapshot of where the goal stands. Code only: nothing here calls a model."""
    look = state_of(g)
    rows = work(store, g)
    check = check_of(obs)
    tmrs = timers(store, acts, now)
    return {"at": now, "check": check,
            "activities": [{k: a.get(k) for k in ("id", "text", "kind", "state", "after", "request_id")}
                           for a in acts],
            "ready": [a["id"] for a in goalplan.ready(acts)],
            "work": rows, "timers": tmrs, "waits": waits(acts, tmrs, now),
            "new": news(store, g, look, rows, check)}


def fingerprint(snap: Dict[str, Any]) -> str:
    """Two snapshots with the same fingerprint stand in the same place."""
    return _digest([snap["check"], [(a["id"], a["state"], a["after"]) for a in snap["activities"]],
                    sorted((w["request_id"], w["state"]) for w in snap["work"]),
                    sorted((t["activity"], t.get("at"), t.get("status")) for t in snap["timers"])])


def marker(snap: Dict[str, Any]) -> str:
    """Whether the check or the plan moved: a run that started and ended without finishing its
    activity moves neither (running counts as not started)."""
    settled = [(a["id"], "todo" if a["state"] == "running" else a["state"], tuple(a["after"]))
               for a in snap["activities"]]
    return _digest([snap["check"], settled])


# -- decide -------------------------------------------------------------------------------------

def plan_reasons(acts: List[Dict[str, Any]], snap: Dict[str, Any], now: float, *, force: bool,
                 looked: bool, reads_in_plan_run: bool, late_by_code: bool) -> List[str]:
    """Why the plan itself must change now, one plain phrase each; [] when it need not."""
    out: List[str] = []
    if force:
        out.append("you asked for a look")
    for n in snap["new"]:
        if n["kind"] in PLAN_NEWS:
            out.append({"signal": "new information", "answered": "your answer", "reply": "a reply came",
                        "found": "a task found something new", "moved": "the check's number moved",
                        "memory": "something new in memory"}[n["kind"]]
                       + (f": {n['text']}" if n.get("text") else ""))
    for a in acts:
        if a["state"] in goalplan.STOPPED and not a.get("replanned"):
            out.append(("a no on " if a["state"] == "declined" else "it did not go through: ") + a["text"])
        if (a["kind"] == "reply" and a["state"] == "waiting" and goalplan.late(a, now)
                and not a.get("late_seen") and not late_by_code):
            out.append(f"the reply is late: {a['text']}")
    ready = goalplan.ready(acts)
    if reads_in_plan_run and any(a["kind"] in ("read", "step") for a in ready):
        out.append("ready to read: " + ", ".join(a["text"] for a in ready if a["kind"] in ("read", "step")))
    open_ = [a for a in acts if a["state"] in goalplan.OPEN_STATES]
    if looked and not ready and not open_ and acts:
        # Everything is done, declined or stuck behind a no, and the check is not met yet.
        out.append("nothing left that is ready")
    return out


def stalled(look: Dict[str, Any], mark: str) -> int:
    """How many acts in a row moved neither the check nor the plan, counting from the stored marker."""
    if look.get("marker") != mark:
        return 0
    return int(look.get("acts_since_move") or 0)


def next_look(wait_rows: List[Dict[str, Any]], now: float, cadence: float) -> Tuple[float, str]:
    """The earliest wake that has a time, capped by the goal's cadence; and why."""
    timed = [(float(w["until"]), w["on"]) for w in wait_rows if w.get("until") and float(w["until"]) > now]
    cap = now + float(cadence)
    if timed:
        at, why = min(timed)
        if at < cap:
            return max(at, now + MIN_LOOK_S), why
    return cap, "its regular look"


# -- what he reads ------------------------------------------------------------------------------

def wait_line(wait_rows: List[Dict[str, Any]], nxt: Tuple[float, str]) -> str:
    parts = [w["on"] + (f" until {when(w['until'])}" if w.get("until") else "") for w in wait_rows]
    head = "Waited on " + "; ".join(parts) if parts else "Waited"
    return f"{head}. Next look {when(nxt[0])}."


def act_line(started: List[str], planned: List[str], nxt: Tuple[float, str], extra: str = "") -> str:
    parts = []
    if started:
        parts.append("started " + "; ".join(started))
    if planned:
        parts.append("a planning run (" + "; ".join(planned) + ")")
    if extra:
        parts.append(extra)
    return "Acted: " + (", ".join(parts) if parts else "nothing could start") + f". Next look {when(nxt[0])}."


def keep(snap: Dict[str, Any], decision: str, line: str, nxt: Tuple[float, str], mark: str,
         acts_since_move: int) -> Dict[str, Any]:
    """What is kept on the goal after a look: the snapshot for the console, what was seen (to tell what
    is new next time), the decision and the stall count."""
    rows = snap["work"][:_KEEP_WORK]
    return {"at": snap["at"], "decision": decision, "line": line, "check": snap["check"],
            "seen": {str(w["request_id"]): w["state"] for w in snap["work"]},
            "work": rows, "timers": snap["timers"], "waits": snap["waits"], "new": snap["new"][:20],
            "next": {"at": nxt[0], "why": nxt[1]}, "marker": mark, "acts_since_move": acts_since_move,
            "fingerprint": fingerprint(snap), "wakes": []}


def log(store: Any, g: Dict[str, Any], line: str, now: float) -> None:
    """One line per look in the goal's log, whole."""
    goals._insert(store, "INSERT INTO goal_events(goal_id,kind,text,value,request_id,created_at) "
                         "VALUES(?,?,?,?,?,?)", (int(g["id"]), "look", ownertext.one_line(line), None, None, now))


def view(g: Dict[str, Any]) -> Dict[str, Any]:
    """The console's snapshot of a goal: each open piece of work with its state and its request, each
    timer with its time, when the goal wakes next and why, and the last look's line."""
    look = state_of(g)
    if not look:
        return {}
    open_work = [w for w in look.get("work") or [] if w.get("label") not in ("finished", "failed", "declined", "stopped")]
    return {"at": look.get("at"), "decision": look.get("decision"), "line": look.get("line") or "",
            "work": open_work, "recent": [w for w in look.get("work") or [] if w not in open_work][:10],
            "timers": look.get("timers") or [], "waits": look.get("waits") or [],
            "next": look.get("next") or {}, "new": look.get("new") or [],
            "acts_since_move": int(look.get("acts_since_move") or 0)}
