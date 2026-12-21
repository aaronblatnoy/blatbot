"""A goal as a project: its steps are activities with dependencies, scheduled by the critical path method.

The owner's rule (2026-12-12): goals are long running, need follow-ups and several runs, and work like
project management, with dependencies and paths. So a
goal's steps are no longer one flat list worked one at a time:

* An activity is one step: a short phrase, the activities it depends on (its immediate
  predecessors), its kind, an expected time in hours, and its state. Kinds:
  ``read`` (look something up or check it; no yes needed), ``action`` (a change that needs the
  owner's yes), ``reply`` (waiting on someone's answer), ``build`` (an agent's build, which also
  starts only on his yes) and ``goal`` (a subgoal: a smaller piece of the work broken out as a goal
  of its own, with its own outcome, fixed check and activities; done when its own check reads true,
  and its own longest remaining path counts as its expected time).
* The activities and their dependencies form a network with no loops. A path runs from an activity
  with no predecessor to one nothing depends on; its length is the sum of its expected times.
* The critical path is the longest path through the unfinished activities: it decides the soonest
  the goal can be finished. Found by a forward pass (earliest start and finish of each activity) and
  a backward pass (latest start and finish); an activity's slack is its latest start minus its
  earliest start, and the activities with zero slack are critical. There can be more than one
  critical path; the first in plan order is the one named to the owner as holding the goal up.
* Every activity whose predecessors are done is ready. Ready activities that do not depend on each
  other go at the same time; one waiting on the owner's yes, or on someone's reply, holds up only
  the activities that depend on it.

The plan is the run's, the rules are code's: a heartbeat run reports activities and their
dependencies; ``check_plan`` refuses a report with an unknown dependency, a loop, or too many
activities, and then the previous plan stands. Nothing here decides that a goal is met: only its
fixed check does (goals.py).

A goal with an old flat checklist keeps working unchanged: its items are read as activities in
sequence, each depending on the one before (``activities``), and the heartbeat moves it exactly as
before; it becomes a plan only when a run writes one. Plans are kept in the goal's existing
``checklist_json`` (each activity keeps ``text`` and ``done``, so every reader of a checklist still
works); no table change is needed on SQLite or Postgres.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import ownertext

KINDS = ("read", "action", "reply", "build", "goal")
NEEDS_YES = ("action", "build")
# What code sets; a run only says done or not done.
STATES = ("todo", "running", "yes", "waiting", "done", "declined", "failed")
OPEN_STATES = ("running", "yes", "waiting")
MAX_ACTIVITIES = 20
# An activity's words: a few, at most this many characters. A longer one is refused, never cut, so
# every place that shows an activity shows it whole (the owner's rule, 2026-12-12: never truncate, only summarize).
TEXT_MAX = 60
# A subgoal's outcome: the limit a goal's outcome already has (goals.create); refused past it.
OUTCOME_MAX = 300
# A declined or failed activity is never tried again as it is: the run drops it or replaces it
# with a different activity under a new id and points what depended on it at the replacement.
STOPPED = ("declined", "failed")
MAX_HOURS = 60 * 24.0           # sixty days for one activity
DEFAULT_HOURS = 1.0
# At most this many activities of one goal are held for the owner's yes at once, each as its own card.
MAX_OPEN_ASKS = 3
# A subgoal is an activity that is itself a goal (its own outcome, fixed check and plan). Kept
# shallow: a goal may hold subgoals, a subgoal may not (two levels in all), at most this many each.
MAX_SUBGOALS = 5
MAX_DEPTH = 2
_ID = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
# What code keeps on an activity besides what a run reports (a run's word never sets these):
# request_id, started_at and goal_id as before; timer_id (the goal timer of a wait, goalwork.py);
# at (the set time of a timed activity, or when a wait is expected to end); followups (how many
# follow-ups a late reply has had); attempts (how many times its work was started).
NUMBER_KEYS = ("request_id", "started_at", "goal_id", "timer_id", "at", "followups", "attempts")
# replanned: its no or failure was given to a planning run once; late_seen: its lateness was acted on
# once; added: code added it (the follow-up of a late reply); timer_due: its goal timer fired; skipped: the owner
# skipped it from the console (it counts as done, with nothing done; goaldrive.py); hours_set: its expected time is a
# real value (the planning run gave it, or the owner set it), not the default an activity without one is drawn with.
FLAG_KEYS = ("replanned", "late_seen", "added", "timer_due", "skipped", "hours_set")


def words(text: Any) -> str:
    """Single spaced, never cut."""
    return ownertext.one_line(text)
_EPS = 1e-6


# -- shape ------------------------------------------------------------------------------------

def is_plan(items: Any) -> bool:
    """A checklist that a run wrote as a plan: its items carry activity ids."""
    return isinstance(items, list) and any(isinstance(i, dict) and i.get("id") for i in items)


def _hours(value: Any) -> Optional[float]:
    if value in (None, ""):
        return DEFAULT_HOURS
    if isinstance(value, bool):
        return None
    try:
        h = float(value)
    except (TypeError, ValueError):
        return None
    if h != h or h < 0 or h > MAX_HOURS:
        return None
    return h


def normalize(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A stored plan, tidied without judging it (check_plan judges a run's report)."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for it in items[:MAX_ACTIVITIES]:
        if not isinstance(it, dict):
            continue
        aid = str(it.get("id") or "").strip()
        text = words(it.get("text") or "")
        if not _ID.match(aid) or aid in seen or not text:
            continue
        seen.add(aid)
        state = it.get("state") if it.get("state") in STATES else ("done" if it.get("done") else "todo")
        act: Dict[str, Any] = {
            "id": aid, "text": text, "done": state == "done",
            "after": [str(a) for a in (it.get("after") or []) if isinstance(a, (str, int))][:MAX_ACTIVITIES],
            "kind": it.get("kind") if it.get("kind") in KINDS else "read",
            "hours": _hours(it.get("hours")) if _hours(it.get("hours")) is not None else DEFAULT_HOURS,
            "state": state,
        }
        for key in NUMBER_KEYS:
            if isinstance(it.get(key), (int, float)) and not isinstance(it.get(key), bool):
                act[key] = it[key]
        for key in FLAG_KEYS:
            if it.get(key) is True:
                act[key] = True
        if isinstance(it.get("follows"), str) and _ID.match(it["follows"]):
            act["follows"] = it["follows"]
        if act["kind"] == "goal" and "goal_id" not in act and isinstance(it.get("goal"), dict):
            # A subgoal not created yet: what it is to be (goalbeat creates it, then keeps only its id).
            act["goal"] = {"outcome": words(it["goal"].get("outcome") or ""),
                           "done_when": it["goal"].get("done_when") or {}}
        out.append(act)
    ids = {a["id"] for a in out}
    for a in out:
        a["after"] = [d for d in dict.fromkeys(a["after"]) if d in ids and d != a["id"]]
    return out


def activities(items: Any) -> List[Dict[str, Any]]:
    """A goal's steps as activities. An old flat checklist reads as a chain: each item depends on the
    one before, of unknown kind ("step"), one hour each."""
    if is_plan(items):
        return normalize(items)
    out: List[Dict[str, Any]] = []
    for n, it in enumerate(items if isinstance(items, list) else [], 1):
        if not isinstance(it, dict) or not str(it.get("text") or "").strip():
            continue
        prev = out[-1]["id"] if out else None
        out.append({"id": f"s{n}", "text": it["text"], "done": bool(it.get("done")),
                    "after": [prev] if prev else [], "kind": "step", "hours": DEFAULT_HOURS,
                    "state": "done" if it.get("done") else "todo"})
    return out


# -- a run's report -----------------------------------------------------------------------------

def _cycle(acts: List[Dict[str, Any]]) -> bool:
    """True when the dependencies loop back on themselves (no order puts every predecessor first)."""
    return len(topo_order(acts)) != len(acts)


def topo_order(acts: List[Dict[str, Any]]) -> List[str]:
    """Activity ids with every predecessor before the activity, ties kept in plan order."""
    indeg = {a["id"]: 0 for a in acts}
    succ: Dict[str, List[str]] = {a["id"]: [] for a in acts}
    for a in acts:
        for d in a["after"]:
            if d in indeg:
                indeg[a["id"]] += 1
                succ[d].append(a["id"])
    order: List[str] = []
    queue = [a["id"] for a in acts if indeg[a["id"]] == 0]
    while queue:
        aid = queue.pop(0)
        order.append(aid)
        for s in succ[aid]:
            indeg[s] -= 1
            if indeg[s] == 0:
                queue.append(s)
    return order


def check_edit(items: List[Dict[str, Any]]) -> str:
    """Why an edited plan cannot be kept ("" when it can): a dependency on a step that is not there, a step that
    waits on itself, or a loop (a network of activities has none)."""
    ids = [str(it.get("id") or "") for it in items if isinstance(it, dict)]
    known = set(ids)
    for it in items:
        for d in it.get("after") or []:
            if str(d) not in known:
                return "that step waits on a step that is not there"
            if str(d) == str(it.get("id")):
                return "a step cannot wait on itself"
    if _cycle(normalize(items)):
        return "that would make a loop"
    return ""


def check_plan(report: Any, previous: Any = None, *, valid_check: Any = None,
               may_have_subgoals: bool = True) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """(the plan to keep, "") or (None, why it is refused). A refused report changes nothing.

    The run says what the activities are, what each depends on, its kind, its hours and whether it
    is done. Code keeps what only code knows: an activity held for the owner's yes, running, or
    waiting on a reply keeps that state, its request and its start, whatever the run says; and one
    the run left out while it is open is kept, so an open ask is never dropped silently."""
    if not isinstance(report, list) or not report:
        return None, "no activities"
    if len(report) > MAX_ACTIVITIES:
        return None, f"more than {MAX_ACTIVITIES} activities"
    ids: List[str] = []
    for it in report:
        if not isinstance(it, dict):
            return None, "an activity that is not an object"
        aid = str(it.get("id") or "").strip()
        if not _ID.match(aid):
            return None, "an activity without a short id"
        if aid in ids:
            return None, f"two activities named {aid}"
        text = words(it.get("text") or "")
        if not text:
            return None, f"{aid} says nothing"
        if len(text) > TEXT_MAX:
            return None, f"{aid} is longer than {TEXT_MAX} characters"
        if it.get("kind") not in (None, "") and it.get("kind") not in KINDS:
            return None, f"{aid} has an unknown kind"
        if _hours(it.get("hours")) is None:
            return None, f"{aid} has no usable expected time"
        after = it.get("after") or []
        if not isinstance(after, list) or len(after) > MAX_ACTIVITIES:
            return None, f"{aid} has unusable dependencies"
        ids.append(aid)
    before_ids = {str(a.get("id")): a for a in (previous or []) if isinstance(a, dict)} if is_plan(previous) else {}
    subs = [it for it in report if it.get("kind") == "goal"]
    if subs and not may_have_subgoals:
        return None, "a subgoal cannot have subgoals of its own"
    if len(subs) > MAX_SUBGOALS:
        return None, f"more than {MAX_SUBGOALS} subgoals"
    for it in subs:
        old = before_ids.get(str(it["id"]))
        if old and old.get("goal_id"):
            continue                       # already a goal: its outcome and check are fixed
        spec = it.get("goal") if isinstance(it.get("goal"), dict) else {}
        outcome = words(spec.get("outcome") or "")
        if not outcome:
            return None, f"subgoal {it['id']} has no outcome"
        if len(outcome) > OUTCOME_MAX:
            return None, f"subgoal {it['id']} has an outcome longer than {OUTCOME_MAX} characters"
        if valid_check is None or not valid_check(spec.get("done_when")):
            return None, f"subgoal {it['id']} has no check that can be read"
    known = set(ids)
    for it in report:
        for d in it.get("after") or []:
            if str(d) not in known:
                return None, f"{it['id']} depends on {d}, which is not an activity"
            if str(d) == str(it["id"]):
                return None, f"{it['id']} depends on itself"
    # Only code sets what code keeps (its request, its timer, its start...): a run's report never does.
    # A run may give a set time ("at": epoch seconds or an ISO time) for an activity done at that time.
    owned = set(NUMBER_KEYS + FLAG_KEYS) | {"follows"}
    cleaned = []
    for it in report:
        row = {k: v for k, v in it.items() if k not in owned}
        at = set_time(it.get("at"))
        if it.get("at") not in (None, "") and at is None:
            return None, f"{it['id']} has a set time that cannot be read"
        if at is not None:
            row["at"] = at
        cleaned.append({**row, "state": "done" if it.get("done") is True else "todo"})
    plan = normalize(cleaned)
    given = {str(it["id"]) for it in report if it.get("hours") not in (None, "")}
    for a in plan:
        if a["id"] in given:
            a["hours_set"] = True
    if len(plan) != len(report):
        return None, "an activity could not be read"
    if _cycle(plan):
        return None, "the dependencies go round in a loop"
    before = {a["id"]: a for a in normalize(previous) if isinstance(a, dict)} if is_plan(previous) else {}
    for a in plan:
        old = before.get(a["id"])
        if not old:
            continue
        for key in NUMBER_KEYS + FLAG_KEYS + ("follows",):
            if key in old and not (key == "at" and "at" in a and old["state"] == "todo"):
                a[key] = old[key]
        if a.get("goal_id"):
            a.pop("goal", None)
            a["kind"] = "goal"
        if old["state"] == "done":
            # Finished work stays finished: a run that wants it again adds a new activity under a new id.
            a["state"], a["done"] = "done", True
        elif old["state"] in ("yes", "running", "declined", "failed"):
            # Only code moves these (the yes, the run's end, his no); the run's word does not. A
            # declined or failed one stays so, and what still depends on it is never ready.
            a["state"], a["done"] = old["state"], False
        elif old["state"] == "waiting" and not a["done"]:
            a["state"] = "waiting"
    kept = [a for a in before.values() if a["state"] in OPEN_STATES and a["id"] not in known]
    if len(plan) + len(kept) > MAX_ACTIVITIES:
        return None, f"more than {MAX_ACTIVITIES} activities with the open ones kept"
    for a in kept:
        plan.append({**a, "after": [d for d in a["after"] if d in known]})
    return plan, ""


def set_time(value: Any) -> Optional[float]:
    """A set time a run gave: epoch seconds, or an ISO 8601 time (UTC when it names no zone)."""
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if 946684800 <= float(value) <= 4102444800 else None
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return None


# -- scheduling -------------------------------------------------------------------------------

OPEN_GOAL = ("active", "waiting", "blocked")


def may_start(goal_status: str, acts: List[Dict[str, Any]], aid: str) -> Tuple[bool, str]:
    """THE gate for starting work on one activity (the owner, 2026-12-21: "this needs to be enforced in code wrt how
    it actually operates"): the goal is being worked on (not paused, dropped, met or only proposed), the activity is
    there and not done, and every activity it depends on, directly or through others, is done (the owner,
    2026-12-21: his older goals are flat lists ticked out of order, so a late step whose one predecessor is ticked
    must still wait for an earlier step that is open). A skipped activity counts as done; a failed or declined one
    is not done, so it holds up what follows it until it is retried or skipped. Every way goal work starts passes
    here (goals.may_start; goalwork.start_event and goalbeat.start_run call it)."""
    if goal_status not in OPEN_GOAL:
        return False, "the goal is not being worked on"
    by = {a["id"]: a for a in acts}
    a = by.get(aid)
    if a is None:
        return False, "there is no such step"
    if a["state"] == "done":
        return False, "it is done"
    if any((by.get(d) or {}).get("state") != "done" for d in ancestors(acts, aid)):
        return False, "it waits on another step"
    return True, ""


def ancestors(acts: List[Dict[str, Any]], aid: str) -> List[str]:
    """Every activity one activity depends on, directly or through others (nearest first; a loop is not followed)."""
    by = {a["id"]: a for a in acts}
    seen: List[str] = []
    queue = list((by.get(aid) or {}).get("after") or [])
    while queue:
        d = queue.pop(0)
        if d in seen or d == aid or d not in by:
            continue
        seen.append(d)
        queue.extend(by[d].get("after") or [])
    return seen


def ready(acts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Activities not started whose ancestors (direct and through others) are all done."""
    done = {a["id"] for a in acts if a["state"] == "done"}
    return [a for a in acts if a["state"] == "todo" and all(d in done for d in ancestors(acts, a["id"]))]


def remaining(a: Dict[str, Any], now: float) -> float:
    """Hours still expected: all of it before it starts, what is left of it once it has started."""
    if a["state"] == "done":
        return 0.0
    if a.get("at") and a["kind"] != "reply" and a["state"] in ("todo", "waiting"):
        # Done at a set time: nothing happens before it.
        return max(0.0, (float(a["at"]) - now) / 3600.0) + float(a["hours"])
    started = a.get("started_at")
    if a["state"] in OPEN_STATES and isinstance(started, (int, float)):
        return max(0.0, float(a["hours"]) - (now - float(started)) / 3600.0)
    return float(a["hours"])


def late(a: Dict[str, Any], now: float) -> bool:
    """Started and past its expected time (a reply that has not come: the follow-up is next)."""
    started = a.get("started_at")
    if a.get("at") and a["kind"] != "reply":
        return False                    # waiting for its set time is not being late
    return (a["state"] in OPEN_STATES and isinstance(started, (int, float))
            and (now - float(started)) / 3600.0 > float(a["hours"]) + _EPS)


def cpm(nodes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The critical path method over a network of activities, each {"id", "after": [ids], "hours"}, in any order
    (the owner's course, Operations Management session 9). Forward pass: early start = the latest early finish of
    its predecessors (0 with none), early finish = early start + duration. Backward pass: late finish = the
    earliest late start of its successors (the project's finish with none), late start = late finish - duration.
    Slack = late start - early start; an activity with no slack is critical, and the critical path is the longest
    path, the one that sets the finish. A predecessor not among the nodes is taken as done. Pure: no clock."""
    by = {str(n["id"]): n for n in nodes}
    order = [i for i in topo_order([{"id": i, "after": [str(d) for d in by[i].get("after") or []]} for i in by]) if i in by]
    dur = {i: max(0.0, float(by[i].get("hours") or 0.0)) for i in order}
    preds = {i: [str(d) for d in by[i].get("after") or [] if str(d) in by] for i in order}
    succs: Dict[str, List[str]] = {i: [] for i in order}
    for i in order:
        for d in preds[i]:
            succs[d].append(i)
    es: Dict[str, float] = {}
    ef: Dict[str, float] = {}
    for i in order:
        es[i] = max((ef[d] for d in preds[i]), default=0.0)
        ef[i] = es[i] + dur[i]
    finish = max(ef.values(), default=0.0)
    ls: Dict[str, float] = {}
    lf: Dict[str, float] = {}
    for i in reversed(order):
        lf[i] = min((ls[s] for s in succs[i]), default=finish)
        ls[i] = lf[i] - dur[i]
    rows = {i: {"es": _r(es[i]), "ef": _r(ef[i]), "ls": _r(ls[i]), "lf": _r(lf[i]),
                "slack": _r(max(0.0, ls[i] - es[i])), "critical": ls[i] - es[i] <= _EPS} for i in order}
    # The critical path: from a critical activity with no predecessor, through critical successors that start
    # the moment it finishes, in the nodes' own order, to the end.
    pos = {str(n["id"]): k for k, n in enumerate(nodes)}
    path: List[str] = []
    starts = sorted((i for i in order if rows[i]["critical"] and not preds[i]), key=pos.get)
    cur: Optional[str] = starts[0] if starts else None
    while cur is not None:
        path.append(cur)
        nxt = sorted((x for x in succs[cur] if rows[x]["critical"] and abs(es[x] - ef[cur]) <= _EPS), key=pos.get)
        cur = nxt[0] if nxt else None
    return {"finish": _r(finish), "rows": rows, "path": path, "order": order}


def schedule(acts: List[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, Any]:
    """The critical path method (cpm) over the unfinished activities, each with the hours it still needs from now:
    as activities finish, start or change, the passes run again and the critical path may move. Hours from now.
    The holding path is the critical path from an activity that can start now."""
    now = time.time() if now is None else now
    open_ = [a for a in acts if a["state"] != "done"]
    out = cpm([{"id": a["id"], "after": a["after"], "hours": remaining(a, now)} for a in open_])
    return {"finish_hours": out["finish"], "rows": out["rows"], "path": out["path"]}


def _r(x: float) -> float:
    return round(float(x), 4)


# -- words ------------------------------------------------------------------------------------

def span(hours: float) -> str:
    """An expected time in plain words."""
    if hours < 1:
        return f"{max(1, round(hours * 60))} min"
    if hours < 36:
        h = round(hours)
        return f"{h} hour" + ("s" if h != 1 else "")
    d = round(hours / 24)
    return f"{d} day" + ("s" if d != 1 else "")


def waiting_on(a: Dict[str, Any], acts: List[Dict[str, Any]], now: float) -> str:
    """What one activity waits on, in a few words ("" when it is done or can start now)."""
    state = a["state"]
    if state == "done":
        return ""
    if state == "yes":
        return "your yes"
    if state == "waiting" and a["kind"] != "reply" and a.get("at"):
        return "its set time"
    if state == "waiting":
        return "a reply, late" if late(a, now) else "a reply"
    if state == "running":
        return "a run in progress"
    if state == "declined":
        return "you said no to it"
    if state == "failed":
        return "it did not go through"
    names = {x["id"]: x["text"] for x in acts}
    done = {x["id"] for x in acts if x["state"] == "done"}
    before = [names[d] for d in a["after"] if d not in done and d in names]
    if not before:
        # Its own predecessors are done but one further back is open (a flat list ticked out of order).
        before = [names[d] for d in ancestors(acts, a["id"]) if d not in done and d in names][:1]
    return ("after " + ", ".join(words(b) for b in before)) if before else ""


def holding_line(acts: List[Dict[str, Any]], now: Optional[float] = None, *, with_time: bool = True) -> str:
    """The path holding the goal up and what it waits on, for the status line. "" when nothing is left.
    Without the time left (with_time=False) it changes only when the path or the wait does."""
    now = time.time() if now is None else now
    sched = schedule(acts, now)
    if not sched["path"]:
        return ""
    by = {a["id"]: a for a in acts}
    steps = " → ".join(words(by[i]["text"]) for i in sched["path"])
    head = by[sched["path"][0]]
    what = waiting_on(head, acts, now) or "ready to start"
    left = f" ({span(sched['finish_hours'])} left)" if with_time else ""
    return f"Held up by: {steps}{left}; {what}"


def view(items: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """The plan as the console draws it: every activity with what it depends on, its state, whether it
    is ready or on the holding path, its slack and what it waits on; the path; and the line."""
    now = time.time() if now is None else now
    acts = activities(items)
    sched = schedule(acts, now)
    on_path = set(sched["path"])
    ready_ids = {a["id"] for a in ready(acts)}
    rows = []
    for a in acts:
        s = sched["rows"].get(a["id"]) or {}
        rows.append({"id": a["id"], "text": a["text"], "kind": a["kind"], "state": a["state"], "done": a["done"],
                     "after": list(a["after"]), "hours": a["hours"], "hours_set": bool(a.get("hours_set")),
                     "skipped": bool(a.get("skipped")), "early_finish": s.get("ef"), "late_finish": s.get("lf"),
                     "request_id": a.get("request_id"),
                     "ready": a["id"] in ready_ids, "on_path": a["id"] in on_path,
                     "critical": bool(s.get("critical")), "slack_hours": s.get("slack"),
                     "earliest_start": s.get("es"), "latest_start": s.get("ls"), "late": late(a, now),
                     "waiting_on": waiting_on(a, acts, now)})
    # Times are shown only when they are real: every activity still to finish has an expected time that was given
    # (a plan's run gave it, or the owner set it); a plan without them draws from its dependencies alone.
    timed = is_plan(items) and all(a.get("hours_set") for a in acts if a["state"] != "done")
    return {"planned": is_plan(items), "activities": rows, "path": sched["path"], "timed": timed,
            "finish_hours": sched["finish_hours"], "holding": holding_line(acts, now)}
