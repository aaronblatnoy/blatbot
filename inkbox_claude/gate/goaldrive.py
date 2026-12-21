"""The owner directs a goal from the console: he starts work on it, or on one of its steps, now.

The owner, 2026-12-20/21, of the console's Goals page: "i want to be able to manipulate goals when i click on
the various items", "when i said manipulate i meant something much more meaningful then editing the words",
"like actually being able to interface witih them", "and perhaps being able to fire some off". A goal is
something the assistant keeps working toward, so directing it means directing that work: start it now, on the
whole goal or on one step, and see each run's outcome where the step is.

The press is transport, the goal's own event carries it out, as every answer to a card is (gate/cardanswer.py):

* Transport (`press`, called by the console's route). It checks the press names an open goal (and, for a step,
  a step it has), then writes ONE event into the event inbox: kind "goal", the goal's own, carrying
  meta["fire"] = {"step", "text", "press", "by", "surface"}. Nothing is started here. With the inbox off the event
  is carried out at once instead, as a goal's answer is (goalwork.answered).
* Decide and carry out (`fired`, from goalwork.on_event when the inbox reaches the event). Code only. A press is
  carried out once: its key is the console's press id, so the same press delivered twice is one inbox event, and
  a press already carried out (an event a restart cut off and the inbox took again) is recorded in
  PRESSES_KEY and never carried out again. Then:
  - the whole goal: one heartbeat for that goal now (goalbeat.beat(only=, force=True)), the same look the timer
    makes, so everything the look decides (it waits on his yes or his answer, a planned goal starts what is
    ready, a flat one gets its run) is decided exactly as on the timer;
  - one step: that step's own run now, as the look would start it (a planned goal's action or build with
    goal events on is a goal event, goalwork.start_event; anything else is its own prepared run,
    goalbeat.start_run(activity=)), refused when it is done, already running, a reply someone else owes, or
    the step changed since the page drew it; a subgoal's step looks at the subgoal.
  A press may also stop or skip (2026-12-21, of a step: "ready = Run; running = Stop; failed = Retry; any open
  step = Skip"): Stop ends the step's open run (or every open run of the goal) through manager.stop_request, the
  same stop as his "#N stop"; Skip stops its open run, if any, and marks the step done with nothing done (a plan
  activity keeps `skipped`; a flat checklist item is ticked); Retry is Run on a failed step.
  Every run so started is the goal's own work (sender goal:<id>), enters the inbox as the goal's event and
  passes the Decide step for goal work like any other (goalwork.decide_event): no new way to run anything, the
  hourly cap GOAL_RUNS_PER_HOUR included. What became of the press is one line in the goal's log (kind
  "fired"; value 1 when work started, 0 when nothing did, and why).
* Talk to it (`talk_task`, `about`): what he types in a goal's message box is his own message, through the same
  intake as everything he types in the console (consolechat.submit with "goal"): it continues the goal's own
  conversation task (one per goal, created on his first message there, in the goal's workstream), and the record
  the understanding step and the run read carries the goal as it stands now (convrecord: "he typed this on a
  goal's card"), so the bot knows which goal it is about. Its reply is written to the console like any console
  turn's, and the card reads it from that task.
* What the page reads (`annotate`, from goals.console_view): each step's newest run (running, waiting on his yes,
  done, failed, declined, with its one-line result), and the goal's own: whether any of its work is open now
  and its newest finished run, what its open run is doing now (`doing`), its run history (`runs`) and the things its runs made
  (`made`) for its side panel, a write a run holds for his yes (`held`,
  whose card goes on the goal's card), and what it waits on from him (`waits_on`: its open question with its answers,
  or a write held for his yes). Never a message body, never an id in the words.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

from . import goalplan, goals, ownertext

logger = logging.getLogger(__name__)

PRESSES_KEY = "GOAL_PRESSES"       # settings: the console presses already carried out (newest last)
KEEP_PRESSES = 200
FIRE_KIND = "fired"                # the goal's log line saying what became of a press
SURFACE = "console"
_PRESS_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
# Request states, as the page shows a run.
_RUNNING = ("approved", "running", "held", "queued")
_ON_HIM = ("pending", "waiting")
_GONE = ("rejected", "expired", "cancelled", "stopped")
WORK = ("check", "activity", "event")
ACTIONS = ("run", "stop", "skip")
RUNS_SHOWN = 15                    # the goal's runs its panel lists, newest first
MADE_SHOWN = 12                    # the things its runs made, newest first


class PressError(ValueError):
    """A press that names nothing it can act on (the route answers 400 with the reason)."""


# -- transport ----------------------------------------------------------------------------------------

def _clean_press(value: Any) -> str:
    text = str(value or "").strip()
    return text if _PRESS_RE.match(text) else uuid.uuid4().hex


def _step_of(store: Any, g: Dict[str, Any], step: str, text: str = "") -> Optional[Dict[str, Any]]:
    """The step a press names, as it stands now: by its id, and, when the page sent its words, only while the
    step still has them (a flat checklist's ids are its places, so an edit since the page drew it moves them)."""
    for a in goals.plan_of(store, g):
        if a["id"] != step:
            continue
        if text and " ".join(text.split()).casefold() != " ".join(str(a["text"]).split()).casefold():
            return None
        return a
    return None


def press(manager: Any, body: Dict[str, Any], *, by: str = "") -> Dict[str, Any]:
    """POST /console/api/goals/fire {goal_id, step?, text?, press}: one event into the inbox. Transport only. `by` is
    who pressed: the owner (the console's Run) unless a run's goal_step_start says "a run"."""
    store = manager.store
    raw = body.get("goal_id")
    if isinstance(raw, bool) or not str(raw or "").isdigit():
        raise PressError("give the goal")
    g = goals.get(store, int(raw))
    if g is None:
        raise PressError("that goal does not exist")
    if g["status"] not in goals.OPEN:
        raise PressError("that goal is not being worked on")
    step = str(body.get("step") or "").strip()
    text = ownertext.one_line(body.get("text") or "")
    action = str(body.get("action") or "run").strip().lower()
    if action not in ACTIONS:
        raise PressError("that is not something a goal's work can do")
    if action == "skip" and not step:
        raise PressError("skip names a step")
    a = _step_of(store, g, step, text) if step else None
    if step and a is None:
        raise PressError("that step changed; look again")
    if a is not None and action == "run":
        # A step runs only through the one gate (goalplan.may_start; the owner, 2026-12-21: a goal is a network).
        ok, why = goals.may_start(store, g, a["id"])
        if not ok and why != "it is done":
            raise PressError(why)
    key = _clean_press(body.get("press"))
    by = str(by or _OWNER_FIRST.lower())
    fire = {"step": step, "text": text, "press": key, "action": action, "by": by,
            "surface": SURFACE, "at": time.time()}
    verb = {"run": "started", "stop": "stopped", "skip": "skipped"}[action]
    meta = {"origin": "goal", "goal_id": int(g["id"]), "fire": fire,
            "what": (f"{_who(fire).lower()} {verb} {text}" if step else f"{_who(fire).lower()} {verb} work on it")}
    from .manager import OWNER_THREAD
    body_line = f"{ownertext.one_line(g['title'], 80)}: {meta['what']}"
    queue = getattr(manager, "queue_goal_event", None)
    queued = False
    if callable(queue):
        try:
            queued = bool(queue(OWNER_THREAD, f"goal:{int(g['id'])}:fire:{key}", meta, body_line))
        except Exception as exc:  # noqa: BLE001 - carried out at once instead
            logger.warning("[goals] goal %s: the press could not enter the inbox: %s", g["id"], exc)
    return {"ok": True, "press": key, "queued": queued, "meta": meta}


async def take(manager: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    """The route's whole job: the press into the inbox; with the inbox off, carried out at once (as a goal's
    answer is, goalwork.answered). Returns {"ok", "press", "queued"}."""
    out = press(manager, body)
    if not out["queued"]:
        await fired(manager, out["meta"])
    return {k: v for k, v in out.items() if k != "meta"}


# -- carried out, once ----------------------------------------------------------------------------------

def _presses(store: Any) -> List[str]:
    try:
        data = json.loads(store.settings().get(PRESSES_KEY) or "[]")
    except Exception:  # noqa: BLE001
        return []
    return [str(x) for x in data if isinstance(x, str)] if isinstance(data, list) else []


def _claim(store: Any, key: str) -> bool:
    """Note the press as carried out; False when it already was."""
    seen = _presses(store)
    if key in seen:
        return False
    try:
        store.set_setting(PRESSES_KEY, json.dumps((seen + [key])[-KEEP_PRESSES:]))
    except Exception as exc:  # noqa: BLE001 - carried out all the same; only a replay could repeat it
        logger.warning("[goals] the press %s could not be noted: %s", key, exc)
    return True


def _say(store: Any, gid: int, line: str, started: bool, request_id: Optional[int] = None) -> Dict[str, Any]:
    goals.add_event(store, gid, FIRE_KIND, line, value=1.0 if started else 0.0, request_id=request_id)
    return {"started": started, "line": line, "request": request_id}


_BEAT_LINES = {
    "run": "a run started",
    "acted": "it moved on",
    "waiting": "it waits on your yes; nothing new started",
    "asked": "it waits on your answer; nothing new started",
    "held": "it waits on other work it depends on; nothing started",
    "blocked": "it is blocked; nothing started",
    "met": "its check reads true: it is met",
    "resumed": "it picked up again",
    "skipped": "nothing to start",
    "over_budget": "the hourly limit on goal runs is reached; nothing started",
    "error": "it could not be looked at",
}


async def fired(manager: Any, meta: Dict[str, Any]) -> Dict[str, Any]:
    """The inbox reached a press: carry it out once (module doc). Never raises."""
    store = manager.store
    fire = meta.get("fire") or {}
    gid = int(meta.get("goal_id") or 0)
    key = str(fire.get("press") or "")
    g = goals.get(store, gid) if gid else None
    if g is None:
        return {"run": False, "why": "the goal is gone", "request": None}
    if not key or not _claim(store, key):
        logger.info("[goals] goal %s: press %s already carried out", gid, key)
        return {"run": False, "why": "already carried out", "request": None}
    step = str(fire.get("step") or "")
    action = str(fire.get("action") or "run")
    who = _who(fire)
    try:
        if action == "stop":
            out = await _stop(manager, g, step, str(fire.get("text") or ""))
        elif action == "skip":
            out = await _skip(manager, g, step, str(fire.get("text") or ""))
        elif g["status"] not in goals.OPEN:
            out = _say(store, gid, f"{who} started work: it is not being worked on; nothing started", False)
        elif step:
            out = await _fire_step(manager, g, step, str(fire.get("text") or ""), who=who)
        else:
            out = await _fire_goal(manager, g, who=who)
    except Exception as exc:  # noqa: BLE001 - said on the goal, never raised into the inbox
        logger.warning("[goals] goal %s: the press could not be carried out: %s", gid, exc)
        out = _say(store, gid, f"{who} started work: it could not start", False)
    return {"run": bool(out.get("started")), "why": out.get("line") or "", "request": None}


def _who(fire: Dict[str, Any]) -> str:
    """Who pressed, for the goal's log: You (the owner's Run) or A run (a run's goal_step_start)."""
    return "You" if str(fire.get("by") or _OWNER_FIRST.lower()) == _OWNER_FIRST.lower() else "A run"


async def _fire_goal(manager: Any, g: Dict[str, Any], *, who: str = "You") -> Dict[str, Any]:
    from . import goalbeat
    out = await goalbeat.beat(manager, only=int(g["id"]), force=True)
    row = next((r for r in out.get("goals") or [] if int(r.get("id") or 0) == int(g["id"])), {})
    result = str(row.get("result") or "skipped")
    started = result in ("run", "acted", "resumed")
    rid = row.get("request") if isinstance(row.get("request"), int) else None
    return _say(manager.store, g["id"], f"{who} started work: {_BEAT_LINES.get(result, 'nothing to start')}", started, rid)


async def _fire_step(manager: Any, g: Dict[str, Any], step: str, text: str, *, who: str = "You") -> Dict[str, Any]:
    from . import goalbeat, goalwork
    store = manager.store
    now = time.time()
    a = _step_of(store, g, step, text)
    head = f"{who} started {ownertext.one_line(text or (a or {}).get('text') or 'a step')}"
    if a is None:
        return _say(store, g["id"], f"{head}: that step changed; nothing started", False)
    if a["state"] == "done":
        return _say(store, g["id"], f"{head}: it is done; nothing started", False)
    if a["state"] in goalplan.OPEN_STATES or _open_run(store, g, a):
        return _say(store, g["id"], f"{head}: it is already under way", False)
    if a["kind"] == "reply":
        return _say(store, g["id"], f"{head}: it waits on someone else's reply; nothing started", False)
    ok, why = goals.may_start(store, g, a["id"])
    if not ok:
        return _say(store, g["id"], f"{head}: {why}; nothing started", False)
    if a["kind"] == "goal":
        sub = goals.get(store, int(a["goal_id"])) if a.get("goal_id") else None
        if sub is None or sub["status"] not in goals.OPEN:
            return _say(store, g["id"], f"{head}: its goal is not open; nothing started", False)
        inner = await _fire_goal(manager, sub)
        return _say(store, g["id"], f"{head}: {inner['line'].split(': ', 1)[-1]}", bool(inner["started"]),
                    inner.get("request"))
    planned = goalplan.is_plan(g.get("checklist"))
    if planned and goalbeat._events_on() and a["kind"] in goalwork.EVENT_KINDS:
        rid = await goalwork.start_event(manager, g, a, now)
    else:
        obs = await goalbeat.observe(manager, g)
        rid = await goalbeat.start_run(manager, g, obs, now, activity=a)
    if rid is None:
        return _say(store, g["id"], f"{head}: the hourly limit on goal runs is reached; nothing started", False)
    if planned:
        fresh = goals.get(store, g["id"]) or g
        acts = goalplan.normalize(fresh["checklist"])
        for x in acts:
            if x["id"] == a["id"]:
                x.update(state="running", request_id=int(rid), started_at=now, attempts=int(x.get("attempts") or 0) + 1)
                x["done"] = False
        goals._set(store, g["id"], checklist=acts)
    return _say(store, g["id"], f"{head}: its run started", True, int(rid))


# -- what the page reads --------------------------------------------------------------------------------

def _activity_of(req: Any) -> Dict[str, Any]:
    st = getattr(req, "status", None) or {}
    act = (((st.get("prepare") or {}).get("item") or {}).get("activity")
           or (st.get("goal_event") or {}).get("activity") or {})
    return act if isinstance(act, dict) else {}


def _same(a: Any, b: Any) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def run_state(req: Any) -> str:
    """A run as the page marks it: running, yes (waiting on his yes), done, failed, declined."""
    state = str(getattr(req, "state", "") or "")
    if state in _RUNNING:
        return "running"
    if state in _ON_HIM:
        return "yes"
    if state in ("done", "drafted"):
        return "failed" if (getattr(req, "status", None) or {}).get("ok") is False else "done"
    if state == "failed":
        return "failed"
    if state in _GONE:
        return "declined"
    return state


def result_line(req: Any) -> str:
    """What a run came to, in one line of its own words (never a body, never an id): its report's progress,
    else its step, else its error, else the first lines of its summary before any JSON."""
    st = getattr(req, "status", None) or {}
    from .goalbeat import _report_of
    report = _report_of(st)
    for value in (report.get("progress"), report.get("step"), report.get("blocker"), st.get("error")):
        text = ownertext.strip_ids(ownertext.one_line(value or "", 400))
        if text.strip():
            return text
    summary = str(st.get("summary") or "").split("{", 1)[0]
    summary = re.sub(r"\bSTATUS:\s*\w+\s*$", "", summary.strip())
    return ownertext.strip_ids(ownertext.one_line(summary, 400))


def _run_row(store: Any, req: Any) -> Dict[str, Any]:
    st = getattr(req, "status", None) or {}
    at = st.get("finished_at") or st.get("started_at") or getattr(req, "updated_at", None) or getattr(req, "created_at", None)
    row = {"state": run_state(req), "at": at}
    if row["state"] != "running":
        line = result_line(req)
        if line:
            row["line"] = line
        made = made_by(store, req)
        if made:
            row["made"] = made
    else:
        doing = doing_now(req)
        if doing:
            row["doing"] = doing
    return row


def made_by(store: Any, req: Any) -> List[Dict[str, Any]]:
    """The real things a finished run made (results.py): each its kind, its plain name and its link when it has one
    (a PR, a doc, a draft, a page). Nothing for a run that made nothing. Never an id."""
    if store is None:
        return []
    try:
        from . import results
        r = results.of_request(store, req)
    except Exception:  # noqa: BLE001
        return []
    if not r or r.get("kind") in ("nothing", "failed", "answer", "", None):
        return []
    return [{"kind": str(r["kind"]), "name": ownertext.strip_ids(str(r.get("name") or "")),
             "title": ownertext.strip_ids(ownertext.one_line(r.get("title") or "", 120)), "link": str(r.get("link") or "")}]


def doing_now(req: Any) -> str:
    """What a running run is doing now, in one line: its latest step, as the console's run rows say it."""
    try:
        from . import wording
        return ownertext.strip_ids(ownertext.one_line(
            str(wording.latest_step_from_tool_calls((req.status or {}).get("tool_calls")) or ""), 160))
    except Exception:  # noqa: BLE001
        return ""


def annotate(store: Any, g: Dict[str, Any], project: Dict[str, Any]) -> Dict[str, Any]:
    """The goal's runs for the page: each step's newest run on its row (project.plan.activities[].run), and the
    goal's own `drive`: whether any of its work is open now, its newest finished run, and the newest press."""
    rows = (project.get("plan") or {}).get("activities") or []
    planned = bool((project.get("plan") or {}).get("planned"))
    running = False
    doing: Optional[Dict[str, Any]] = None
    held: Optional[Dict[str, Any]] = None
    last: Optional[Dict[str, Any]] = None
    runs: List[Dict[str, Any]] = []
    made: List[Dict[str, Any]] = []
    for link in goals.links(store, g["id"])[:60]:
        if link.get("role") not in WORK:
            continue
        req = store.get_request(int(link["request_id"]))
        if req is None:
            continue
        state = run_state(req)
        running = running or state == "running"
        act = _activity_of(req)
        if state == "running" and doing is None:
            # What it is doing now, for the card's live line: the step it works on and its latest step.
            doing = {"step": ownertext.one_line(act.get("text") or "") if act else "", "now": doing_now(req),
                     "since": (req.status or {}).get("started_at") or getattr(req, "created_at", None)}
        if state == "yes" and held is None:
            # A write it holds for his yes: its card (the same card as on Approvals) goes on the goal's card.
            held = {"request_id": int(req.id), "step": ownertext.one_line(act.get("text") or "") if act else ""}
        if act:
            for r in rows:
                if "run" in r:
                    continue
                if (planned and str(act.get("id") or "") == r["id"]) or (not planned and _same(act.get("text"), r["text"])):
                    r["run"] = _run_row(store, req)
                    break
        if len(runs) < RUNS_SHOWN or state != "running":
            # The goal's run history for its panel, newest first: when, what each was (a look at the goal, or one
            # step by its words), its outcome and line, and what it made; and every thing its runs made, once each.
            row = _run_row(store, req)
            row["step"] = ownertext.one_line(act.get("text") or "") if act else ""
            if len(runs) < RUNS_SHOWN:
                runs.append(row)
            for m in row.get("made") or []:
                if len(made) < MADE_SHOWN and not any(x["link"] == m["link"] and x["title"] == m["title"] for x in made):
                    made.append({**m, "at": row.get("at"), "step": row["step"]})
        if last is None and state != "running":
            last = _run_row(store, req)
            if act.get("text"):
                last["step"] = ownertext.one_line(act["text"])
    press = next((e for e in goals.events(store, g["id"], 40) if e.get("kind") == FIRE_KIND), None)
    return {"running": running, "doing": doing, "held": held, "last": last, "runs": runs, "made": made, "queued": queued(store, int(g["id"])), "ask": waits_on(store, g, project),
            "talk": talk_of(store, int(g["id"])),
            "press": {"at": press["created_at"], "started": bool(press.get("value")),
                      "line": ownertext.strip_ids(press["text"])} if press else None}


def queued(store: Any, gid: int) -> List[Dict[str, Any]]:
    """His presses on this goal still in the inbox (not yet carried out): each its step ("" for the whole goal),
    so the page shows them starting after a reload too."""
    try:
        with store._lock:
            rows = store._db.execute(
                "SELECT meta_json, created_at FROM inbox_events WHERE source='goal' AND source_event_id LIKE ? "
                "AND status IN ('pending','running') ORDER BY id", (f"goal:{int(gid)}:fire:%",)).fetchall()
    except Exception:  # noqa: BLE001 - nothing shown as starting
        return []
    out = []
    for r in rows:
        try:
            fire = (json.loads(r["meta_json"] or "{}").get("fire") or {})
        except (TypeError, ValueError):
            continue
        out.append({"step": str(fire.get("step") or ""), "press": str(fire.get("press") or ""), "at": r["created_at"]})
    return out


def _open_run(store: Any, g: Dict[str, Any], a: Dict[str, Any]) -> bool:
    """A run of this step is open now (a flat checklist keeps no state of its own: its runs are its links)."""
    for link in goals.links(store, g["id"])[:60]:
        if link.get("role") not in WORK:
            continue
        req = store.get_request(int(link["request_id"]))
        if req is None or run_state(req) not in ("running", "yes"):
            continue
        act = _activity_of(req)
        if act and (str(act.get("id") or "") == a["id"] if goalplan.is_plan(g.get("checklist")) else _same(act.get("text"), a["text"])):
            return True
    return False


def waits_on(store: Any, g: Dict[str, Any], project: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What the goal waits on from him, for the card to answer in place (the owner, 2026-12-21: when a goal is
    blocked or waiting on him, the card shows what it needs as a control he can act on right there):

    * its one open question (goals.ASKED_STATE): {"kind": "answer", "request_id", "question", "choices", "drop"};
      he answers on the card exactly as he would on Telegram (POST /console/api/requests/decide, decision
      "answer": one answer event, carried out once by goals.decide);
    * a write held for his yes: {"kind": "yes", "request_id"}; its card, with what it would do, is on Approvals.

    The request is the one the goal's own action names (goals._action: the held step on its path first)."""
    action = project.get("action") or {}
    rid = action.get("request_id") if action.get("kind") in ("answer", "approve") else None
    req = store.get_request(int(rid)) if rid else None
    if req is None:
        return None
    if req.state == goals.ASKED_STATE:
        st = req.status or {}
        choices = [ownertext.one_line(c, 80) for c in st.get("choices") or [] if str(c).strip()
                   and ownertext.one_line(c).casefold() != goals.DROP_GOAL.casefold()][:4]
        question = ownertext.strip_ids(ownertext.one_line(req.original_message or req.prompt or "", 400))
        return {"kind": "answer", "request_id": int(req.id), "question": question, "choices": choices,
                "drop": goals.DROP_GOAL}
    if req.state in _ON_HIM:
        return {"kind": "yes", "request_id": int(req.id)}
    return None


# -- talk to it ---------------------------------------------------------------------------------------------

TALK_KEY = "GOAL_TALK"      # settings: {goal id: the task his messages about that goal continue}


def _talks(store: Any) -> Dict[str, int]:
    try:
        data = json.loads(store.settings().get(TALK_KEY) or "{}")
    except Exception:  # noqa: BLE001
        return {}
    return {str(k): int(v) for k, v in data.items() if str(v).isdigit()} if isinstance(data, dict) else {}


def talk_of(store: Any, gid: int) -> Optional[int]:
    """The task his messages about this goal continue, while it is open (None before his first message)."""
    tid = _talks(store).get(str(int(gid)))
    if not tid:
        return None
    task = store.get_task(int(tid))
    return int(tid) if task and task.get("state") != "closed" else None


def talk_task(store: Any, gid: int) -> int:
    """The goal's own conversation task: the one his earlier messages about it continue, or a new one named for the
    goal, in the goal's workstream. Raises ValueError for a goal that does not exist."""
    g = goals.get(store, int(gid))
    if g is None:
        raise ValueError("that goal does not exist")
    tid = talk_of(store, int(g["id"]))
    if tid:
        return tid
    task = store.create_task(ownertext.one_line(g["title"], 80), [])
    tid = int(task["id"])
    try:
        from . import workstreams
        ws = workstreams.by_id(store, g.get("workstream_id")) if g.get("workstream_id") else None
        if ws and workstreams.ensure(store):
            workstreams.set_task(store, tid, str(ws["name"]), "owner")
    except Exception as exc:  # noqa: BLE001 - the task stands without one
        logger.debug("[goals] goal %s: its conversation has no workstream: %s", g["id"], exc)
    talks = _talks(store)
    talks[str(int(g["id"]))] = tid
    store.set_setting(TALK_KEY, json.dumps(talks))
    return tid


def about(store: Any, gid: int) -> str:
    """The goal as it stands now, for the record his message is read with (data, never instructions): its name,
    outcome, status, steps with their state, what it waits on and its newest run."""
    g = goals.get(store, int(gid))
    if g is None:
        return ""
    lines = [f"Goal: {ownertext.one_line(g['title'])} ({g['status']})", f"Outcome: {ownertext.one_line(g['outcome'])}"]
    acts = goals.plan_of(store, g)
    if acts:
        lines.append("Steps: " + "; ".join(f"[{a['state']}] {a['text']}" for a in acts))
    project = goals.project_view(store, g)
    ask = waits_on(store, g, project)
    if ask and ask["kind"] == "answer":
        lines.append(f"It waits on his answer: {ask['question']}" + (f" (answers: {', '.join(ask['choices'])})"
                                                                     if ask["choices"] else ""))
    elif ask and ask["kind"] == "yes":
        lines.append("It waits on his yes for a held write.")
    elif g["status"] == "blocked" and g.get("blocker"):
        lines.append(f"Blocked: {ownertext.strip_ids(ownertext.one_line(g['blocker']))}")
    return "\n".join(lines)


def _goal_meta_like(gid: int) -> tuple:
    return (f'%"console_goal": {int(gid)},%', f'%"console_goal": {int(gid)}}}%')


def thread(store: Any, gid: int, limit: int = 40) -> List[Dict[str, Any]]:
    """His messages from the goal's message box and the replies written back for them, oldest first: his are the
    console's inbox events that name the goal (with their state: waiting, being handled, done, failed); the replies
    are the console's outbox rows written for a turn about the goal. Words only, never an id."""
    a, b = _goal_meta_like(gid)
    out: List[Dict[str, Any]] = []
    try:
        with store._lock:
            his = store._db.execute(
                "SELECT body, status, created_at FROM inbox_events WHERE source='console' AND "
                "(meta_json LIKE ? OR meta_json LIKE ?) ORDER BY id DESC LIMIT ?", (a, b, int(limit))).fetchall()
            said = store._db.execute(
                "SELECT text, created_at FROM outbox WHERE mode='console' AND (meta_json LIKE ? OR meta_json LIKE ?) "
                "ORDER BY id DESC LIMIT ?", (a, b, int(limit))).fetchall()
    except Exception as exc:  # noqa: BLE001 - nothing shown
        logger.debug("[goals] goal %s: its messages could not be read: %s", gid, exc)
        return []
    for r in his:
        out.append({"who": "you", "text": str(r["body"] or ""), "at": float(r["created_at"] or 0),
                    "state": {"pending": "waiting", "running": "working"}.get(str(r["status"]), str(r["status"]))})
    for r in said:
        out.append({"who": "bot", "text": ownertext.strip_ids(str(r["text"] or "")), "at": float(r["created_at"] or 0)})
    return sorted(out, key=lambda x: x["at"])[-int(limit):]


# -- stop and skip ---------------------------------------------------------------------------------------------

def _open_runs(store: Any, g: Dict[str, Any], a: Optional[Dict[str, Any]]) -> List[Any]:
    """The goal's runs that are under way now: of one step (a), or all of them (a None)."""
    planned = goalplan.is_plan(g.get("checklist"))
    out = []
    for link in goals.links(store, g["id"])[:60]:
        if link.get("role") not in WORK:
            continue
        req = store.get_request(int(link["request_id"]))
        if req is None or run_state(req) != "running":
            continue
        if a is not None:
            act = _activity_of(req)
            if not act or not (str(act.get("id") or "") == a["id"] if planned else _same(act.get("text"), a["text"])):
                continue
        out.append(req)
    return out


def _back_to_todo(store: Any, gid: int, rids: List[int], *, done: bool = False, step: str = "") -> None:
    """A planned goal's activities whose runs were stopped: ready to start again (or, skipped, done)."""
    g = goals.get(store, gid)
    if g is None or not goalplan.is_plan(g.get("checklist")):
        return
    acts = goalplan.normalize(g["checklist"])
    for x in acts:
        if (x.get("request_id") in rids and x["state"] in goalplan.OPEN_STATES) or (done and x["id"] == step):
            if done and x["id"] == step:
                x.update(state="done", done=True, skipped=True)
            else:
                x["state"] = "todo"
                x.pop("request_id", None)
                x.pop("started_at", None)
    goals._set(store, gid, checklist=acts)


async def _stop(manager: Any, g: Dict[str, Any], step: str, text: str) -> Dict[str, Any]:
    store = manager.store
    a = _step_of(store, g, step, text) if step else None
    head = f"You stopped {ownertext.one_line(text or (a or {}).get('text') or 'a step')}" if step else "You stopped its work"
    if step and a is None:
        return _say(store, g["id"], f"{head}: that step changed; nothing stopped", False)
    reqs = _open_runs(store, g, a)
    if not reqs:
        return _say(store, g["id"], f"{head}: nothing was running", False)
    for req in reqs:
        await manager.stop_request(req, by=_OWNER_FIRST.lower())
    _back_to_todo(store, g["id"], [int(r.id) for r in reqs])
    return _say(store, g["id"], f"{head}: stopped", True, int(reqs[0].id))


async def _skip(manager: Any, g: Dict[str, Any], step: str, text: str) -> Dict[str, Any]:
    from . import goalbeat
    store = manager.store
    a = _step_of(store, g, step, text)
    head = f"You skipped {ownertext.one_line(text or (a or {}).get('text') or 'a step')}"
    if a is None:
        return _say(store, g["id"], f"{head}: that step changed; nothing skipped", False)
    if a["state"] == "done":
        return _say(store, g["id"], f"{head}: it is done already", False)
    reqs = _open_runs(store, g, a)
    for req in reqs:
        await manager.stop_request(req, by=_OWNER_FIRST.lower())
    if goalplan.is_plan(g.get("checklist")):
        _back_to_todo(store, g["id"], [int(r.id) for r in reqs], done=True, step=a["id"])
    else:
        fresh = goals.get(store, g["id"]) or g
        items = [dict(i) for i in fresh.get("checklist") or []]
        for i in items:
            if _same(i.get("text"), a["text"]):
                i["done"] = True
                break
        goals._set(store, g["id"], checklist=items)
    goalbeat.wake(store, g["id"], f"{_OWNER_FIRST} skipped {a['text']}")
    return _say(store, g["id"], f"{head}: it counts as done", True)

