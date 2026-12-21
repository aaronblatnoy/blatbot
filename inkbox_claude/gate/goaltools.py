"""A goal's network through tools: read it, shape it, start a ready step (the owner, 2026-12-21: "also steps and
dependencies and all that shit should be addable via mcp").

The tools (host tools, `mcp__host__goal_*`; hosttools registers them, jevagent carries them out):

* goal_plan (read): a goal's steps as they stand, each with what it waits on, its state, whether it is ready, its
  duration and, when every open step has a real duration, the finish, the critical path and each step's slack
  (goalplan.view, the same the page draws). With no goal named, the open goals by title.
* goal_step_add, goal_step_change, goal_step_remove (remove or skip), goal_link_add, goal_link_remove: changes to
  the plan. Hard writes (the owner, 2026-12-21: configuration tools are hard writes): each is held for his yes
  through the held-call path every hard write takes (permhook holds it, its card is built from the call's own
  arguments by `describe`, his press carries out exactly that call once through perform_confirmed). The card
  names the goal, the step, the steps it waits on, its duration and kind, before and after for a change, and what
  it does to the finish and the critical path when the durations are real; never an id.
* goal_rhythm, goal_create, goal_change: the goal itself (how often it is worked on and whether it is paused; a new
  goal; its name or outcome), the same hard writes on the same path, through the console's own goals.update and the
  goals.create every goal comes from.
* goal_step_start (work, like his Run): a ready step's run now, through the same press his Run makes
  (goaldrive.press: one inbox event, carried out once, refused by the one gate goals.may_start).

Every change goes through the same function the console's Save does (goals.update with the whole plan), so the
same rules hold: a loop, a step waiting on one that is not there or on itself is refused (goalplan.check_edit)
and nothing changes. A duration on an approved card is his (it was on the card he approved), so it is real
(hours_set), as one he types on the page is. Nothing here calls a model.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from . import goalplan, goals, ownertext

logger = logging.getLogger(__name__)

PREFIX = "mcp__host__"
READ_TOOL = PREFIX + "goal_plan"
ADD_TOOL = PREFIX + "goal_step_add"
CHANGE_TOOL = PREFIX + "goal_step_change"
REMOVE_TOOL = PREFIX + "goal_step_remove"
LINK_TOOL = PREFIX + "goal_link_add"
UNLINK_TOOL = PREFIX + "goal_link_remove"
START_TOOL = PREFIX + "goal_step_start"
RHYTHM_TOOL = PREFIX + "goal_rhythm"
CREATE_TOOL = PREFIX + "goal_create"
GOAL_CHANGE_TOOL = PREFIX + "goal_change"
PLAN_TOOLS = frozenset({ADD_TOOL, CHANGE_TOOL, REMOVE_TOOL, LINK_TOOL, UNLINK_TOOL})
GOAL_TOOLS = frozenset({RHYTHM_TOOL, CREATE_TOOL, GOAL_CHANGE_TOOL})
CONFIG_TOOLS = frozenset(PLAN_TOOLS | GOAL_TOOLS)
TOOLS = frozenset(CONFIG_TOOLS | {READ_TOOL, START_TOOL})

# The card kind of each change (cardtemplates.TEMPLATES).
CARD_KIND = {ADD_TOOL: "goal step add", CHANGE_TOOL: "goal step change", REMOVE_TOOL: "goal step remove",
             LINK_TOOL: "goal link add", UNLINK_TOOL: "goal link remove", RHYTHM_TOOL: "goal rhythm",
             CREATE_TOOL: "goal create", GOAL_CHANGE_TOOL: "goal change"}
SKIP_KIND = "goal step skip"
CARD_KINDS = tuple(CARD_KIND.values()) + (SKIP_KIND,)

# What each kind of step is, in a few words (goalplan.KINDS).
KIND_WORDS = {"read": "I look into it", "action": "I do it, with your yes", "build": "a coding run, with your yes",
              "reply": "someone else's reply", "goal": "its own goal"}
_WORDS_KIND = {v: k for k, v in KIND_WORDS.items()}

_GOAL = {"type": "string", "description": "The goal: its title as the Goals page shows it, or its number."}
_STEP = {"type": "string", "description": "The step: its name as goal_plan shows it."}
_AFTER = {"type": "array", "items": {"type": "string"},
          "description": "The steps it waits on, by name: only the ones that truly must finish first."}
_HOURS = {"type": "number", "description": "How many hours it takes, when that is known (else leave it out)."}
_KIND = {"type": "string", "enum": list(goalplan.KINDS[:-1]),
         "description": "read (I look into it), action (I do it, with his yes), build (a coding run, with his yes), "
                        "reply (someone else's reply)."}

READ_DESCRIPTION = (
    "READ A GOAL'S PLAN: its steps, what each waits on, its state, whether it can start now, its duration and, "
    "when every open step has a real duration, the finish, the critical path and each step's slack. With no goal "
    "named, the open goals by title. Read only.")
READ_SCHEMA = {"type": "object", "properties": {"goal": _GOAL}}
ADD_DESCRIPTION = (
    "ADD A STEP TO A GOAL'S PLAN, with the steps it waits on and, when known, its duration. Held for the owner's "
    "yes on a card that shows exactly this change; nothing changes before he says yes. A loop is refused.")
ADD_SCHEMA = {"type": "object", "required": ["goal", "step"],
              "properties": {"goal": _GOAL, "step": {"type": "string", "description": "The new step's name, a few words."},
                             "after": _AFTER, "hours": _HOURS, "kind": _KIND}}
CHANGE_DESCRIPTION = (
    "CHANGE ONE STEP OF A GOAL'S PLAN: its name, what it waits on (the whole list), its duration or its kind. Held "
    "for the owner's yes on a card that shows before and after. A loop is refused.")
CHANGE_SCHEMA = {"type": "object", "required": ["goal", "step"],
                 "properties": {"goal": _GOAL, "step": _STEP,
                                "name": {"type": "string", "description": "Its new name, when it changes."},
                                "after": _AFTER, "hours": _HOURS, "kind": _KIND}}
REMOVE_DESCRIPTION = (
    "REMOVE A STEP FROM A GOAL'S PLAN, or SKIP it (how: skip; it then counts as done with nothing done). Steps that "
    "waited on a removed step wait on what it waited on. Held for the owner's yes.")
REMOVE_SCHEMA = {"type": "object", "required": ["goal", "step"],
                 "properties": {"goal": _GOAL, "step": _STEP,
                                "how": {"type": "string", "enum": ["remove", "skip"]}}}
LINK_DESCRIPTION = (
    "MAKE ONE STEP OF A GOAL WAIT ON ANOTHER (a dependency). Held for the owner's yes. A loop is refused.")
LINK_SCHEMA = {"type": "object", "required": ["goal", "step", "waits_on"],
               "properties": {"goal": _GOAL, "step": _STEP,
                              "waits_on": {"type": "string", "description": "The step it is to wait on, by name."}}}
UNLINK_DESCRIPTION = "STOP ONE STEP OF A GOAL WAITING ON ANOTHER (removes a dependency). Held for the owner's yes."
UNLINK_SCHEMA = LINK_SCHEMA
START_DESCRIPTION = (
    "START A READY STEP OF A GOAL NOW, as the owner's Run on its card does. Refused when the step waits on another "
    "that is not done, is done, is already under way or the goal is not being worked on.")
START_SCHEMA = {"type": "object", "required": ["goal", "step"], "properties": {"goal": _GOAL, "step": _STEP}}

RHYTHM_DESCRIPTION = (
    "CHANGE A GOAL'S RHYTHM: how often it is worked on (every_hours) and whether it is paused (paused true) or worked "
    "on again (paused false). Held for the owner's yes on a card that shows before and after.")
RHYTHM_SCHEMA = {"type": "object", "required": ["goal"],
                 "properties": {"goal": _GOAL,
                                "every_hours": {"type": "number", "description": "Hours between looks at the goal."},
                                "paused": {"type": "boolean", "description": "true to pause it, false to resume it."}}}
CREATE_DESCRIPTION = (
    "CREATE A GOAL: its name, the outcome that must come true, and how often it is worked on. Held for the owner's "
    "yes on a card that shows it. Steps are added after, with goal_step_add.")
CREATE_SCHEMA = {"type": "object", "required": ["title", "outcome"],
                 "properties": {"title": {"type": "string", "description": "The goal's name, a few words."},
                                "outcome": {"type": "string", "description": "One sentence: what must come true."},
                                "every_hours": {"type": "number", "description": "Hours between looks (default six)."}}}
GOAL_CHANGE_DESCRIPTION = (
    "CHANGE A GOAL: its name or its outcome. Held for the owner's yes on a card that shows before and after.")
GOAL_CHANGE_SCHEMA = {"type": "object", "required": ["goal"],
                      "properties": {"goal": _GOAL,
                                     "title": {"type": "string", "description": "Its new name, when it changes."},
                                     "outcome": {"type": "string", "description": "Its new outcome, when it changes."}}}

SCHEMAS = {READ_TOOL: (READ_DESCRIPTION, READ_SCHEMA), ADD_TOOL: (ADD_DESCRIPTION, ADD_SCHEMA),
           CHANGE_TOOL: (CHANGE_DESCRIPTION, CHANGE_SCHEMA), REMOVE_TOOL: (REMOVE_DESCRIPTION, REMOVE_SCHEMA),
           LINK_TOOL: (LINK_DESCRIPTION, LINK_SCHEMA), UNLINK_TOOL: (UNLINK_DESCRIPTION, UNLINK_SCHEMA),
           START_TOOL: (START_DESCRIPTION, START_SCHEMA), RHYTHM_TOOL: (RHYTHM_DESCRIPTION, RHYTHM_SCHEMA),
           CREATE_TOOL: (CREATE_DESCRIPTION, CREATE_SCHEMA),
           GOAL_CHANGE_TOOL: (GOAL_CHANGE_DESCRIPTION, GOAL_CHANGE_SCHEMA)}

# One line per tool for the run's tool list (scopes.TOOL_PURPOSE).
PURPOSE = {READ_TOOL: "read a goal's plan: its steps, what each waits on, the finish and the critical path",
           ADD_TOOL: "add a step to a goal's plan (held for his yes)",
           CHANGE_TOOL: "change a step of a goal's plan (held for his yes)",
           REMOVE_TOOL: "remove or skip a step of a goal's plan (held for his yes)",
           LINK_TOOL: "make a step of a goal wait on another (held for his yes)",
           UNLINK_TOOL: "stop a step of a goal waiting on another (held for his yes)",
           RHYTHM_TOOL: "change how often a goal is worked on, or pause or resume it (held for his yes)",
           CREATE_TOOL: "create a goal (held for his yes)",
           GOAL_CHANGE_TOOL: "change a goal's name or outcome (held for his yes)",
           START_TOOL: "start a ready step of a goal now, as his Run does"}

# Who may use the tools at all: the owner's own request (permhook), never a schedule, a goal's own run, a timer, a
# feed, prepared work or anyone else's request.
REFUSAL = ("A goal's plan, rhythm or outcome is changed only on the owner's own request, never from a schedule, a "
           "goal's own run, a timer, a feed or anyone else's request. Do not try another route.")


class Refused(ValueError):
    """A change the plan cannot take, in plain words."""


# -- finding things by name ---------------------------------------------------------------------------------------

def _same(a: Any, b: Any) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


WORKABLE = tuple(goals.OPEN) + ("paused",)


def goal_of(store: Any, ref: Any, statuses: Tuple[str, ...] = tuple(goals.OPEN)) -> Dict[str, Any]:
    """The goal a tool names, by its number or its title (whole, else the one title that holds the words), among
    the goals in `statuses` (the open ones unless said)."""
    text = str(ref if ref is not None else "").strip()
    if text.lstrip("#").isdigit():
        g = goals.get(store, int(text.lstrip("#")))
        if g is not None and g.get("status") in statuses:
            return g
    pool = [g for g in goals.listing(store) if g.get("status") in statuses]
    exact = [g for g in pool if _same(g.get("title"), text)]
    if len(exact) == 1:
        return exact[0]
    near = [g for g in pool if text and text.casefold() in str(g.get("title") or "").casefold()]
    if len(near) == 1:
        return near[0]
    if not text:
        raise Refused("name the goal")
    raise Refused("there is no open goal by that name" if not near else "more than one goal has that name")


def _every(value: Any) -> Optional[float]:
    """Hours between looks, as the console's rhythm takes them (goals.update clamps them)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        h = float(value)
    except (TypeError, ValueError):
        raise Refused("how often is a number of hours") from None
    if not 0 < h <= 24 * 90:
        raise Refused("how often is a number of hours above zero")
    return h


def goal_change(store: Any, tool: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    """(goal or {} for a new one, the changes goals.update / goals.create take, the card's fields) for one call on a
    goal itself. Writes nothing; raises Refused in plain words."""
    args = dict(args or {})
    if tool == CREATE_TOOL:
        title = " ".join(str(args.get("title") or "").split())
        outcome = " ".join(str(args.get("outcome") or "").split())
        if not title or not outcome:
            raise Refused("a goal needs its name and its outcome")
        if len(title) > 80 or len(outcome) > 300:
            raise Refused("a goal's name is at most 80 characters and its outcome at most 300")
        if any(_same(g.get("title"), title) for g in goals.listing(store) if g.get("status") in WORKABLE):
            raise Refused("a goal by that name is there already")
        h = _every(args.get("every_hours"))
        every = h if h is not None else goals.DEFAULT_CADENCE_S / 3600
        return {}, {"title": title, "outcome": outcome, "cadence_s": every * 3600}, [
            f"Goal: {title}", f"Outcome: {outcome}", f"Every: {goalplan.span(every)}"]
    g = goal_of(store, args.get("goal"), WORKABLE)
    fields = [f"Goal: {g['title']}"]
    changes: Dict[str, Any] = {}
    if tool == RHYTHM_TOOL:
        h = _every(args.get("every_hours"))
        was_h = float(g.get("cadence_s") or goals.DEFAULT_CADENCE_S) / 3600
        if h is not None and abs(h - was_h) > 1e-9:
            changes["cadence_hours"] = h
            fields.append(f"Every: {goalplan.span(was_h)} → {goalplan.span(h)}")
        paused = args.get("paused")
        if isinstance(paused, bool):
            if paused and g["status"] != "paused":
                changes["status"] = "paused"
                fields.append("Working: on → paused")
            elif not paused and g["status"] == "paused":
                changes["status"] = "active"
                fields.append("Working: paused → on")
    elif tool == GOAL_CHANGE_TOOL:
        title = " ".join(str(args.get("title") or "").split())
        outcome = " ".join(str(args.get("outcome") or "").split())
        if len(title) > 80 or len(outcome) > 300:
            raise Refused("a goal's name is at most 80 characters and its outcome at most 300")
        if title and not _same(title, g["title"]):
            if any(_same(x.get("title"), title) and x["id"] != g["id"] for x in goals.listing(store)
                   if x.get("status") in WORKABLE):
                raise Refused("a goal by that name is there already")
            changes["title"] = title
            fields[0] = f"Goal: {g['title']} → {title}"
        if outcome and outcome != g.get("outcome"):
            changes["outcome"] = outcome
            fields.append(f"Outcome: {g.get('outcome') or 'not given'} → {outcome}")
    else:
        raise Refused("that is not a change to a goal")
    if not changes:
        raise Refused("that changes nothing")
    return g, changes, fields


def _acts(g: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The goal's plan as it is stored, as activities (a flat checklist reads as the chain it is)."""
    return goalplan.activities(g.get("checklist") or [])


def _step(acts: List[Dict[str, Any]], ref: Any) -> Dict[str, Any]:
    text = str(ref or "").strip()
    hit = [a for a in acts if a["id"] == text] or [a for a in acts if _same(a["text"], text)]
    if not hit:
        hit = [a for a in acts if text and text.casefold() in a["text"].casefold()]
    if len(hit) == 1:
        return hit[0]
    raise Refused("there is no step by that name" if not hit else "more than one step has that name")


def _new_id(acts: List[Dict[str, Any]]) -> str:
    used = {a["id"] for a in acts}
    n = len(acts) + 1
    while f"n{n}" in used:
        n += 1
    return f"n{n}"


def _hours(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        h = float(value)
    except (TypeError, ValueError):
        raise Refused("a duration is a number of hours") from None
    if not 0 < h <= 24 * 365:
        raise Refused("a duration is a number of hours above zero")
    return h


def _kind(value: Any, default: str) -> str:
    if value in (None, ""):
        return default
    k = str(value).strip().lower()
    k = _WORDS_KIND.get(k, k)
    if k not in goalplan.KINDS or k == "goal":
        raise Refused("that is not a kind of step")
    return k


# -- the change a call makes ---------------------------------------------------------------------------------------

def proposed(store: Any, tool: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]],
                                                                    List[Dict[str, Any]], Dict[str, Any]]:
    """(goal, plan before, plan after, what changed) for one configuration call. Pure over the store: nothing is
    written. Raises Refused with the reason in plain words when the plan cannot take it."""
    args = dict(args or {})
    g = goal_of(store, args.get("goal"))
    before = _acts(g)
    after = [dict(a, after=list(a["after"])) for a in before]
    changed: Dict[str, Any] = {}
    by_id = {a["id"]: a for a in after}

    def names(refs: Any) -> List[str]:
        if refs in (None, ""):
            return []
        if isinstance(refs, str):
            refs = [refs]
        return [_step(after, r)["id"] for r in refs]

    if tool == ADD_TOOL:
        text = goalplan.words(args.get("step") or "")
        if not text:
            raise Refused("name the step")
        if any(_same(a["text"], text) for a in after):
            raise Refused("a step by that name is there already")
        if len(after) >= goalplan.MAX_ACTIVITIES:
            raise Refused("the plan holds as many steps as it can")
        act: Dict[str, Any] = {"id": _new_id(after), "text": text, "done": False, "state": "todo",
                               "after": names(args.get("after")), "kind": _kind(args.get("kind"), "read"),
                               "hours": goalplan.DEFAULT_HOURS}
        h = _hours(args.get("hours"))
        if h is not None:
            act.update(hours=h, hours_set=True)
        after.append(act)
        changed = {"step": act}
    elif tool == CHANGE_TOOL:
        a = by_id[_step(after, args.get("step"))["id"]]
        was = dict(a, after=list(a["after"]))
        if args.get("name") not in (None, ""):
            text = goalplan.words(args["name"])
            if any(_same(x["text"], text) and x["id"] != a["id"] for x in after):
                raise Refused("a step by that name is there already")
            a["text"] = text
        if "after" in args and args["after"] is not None:
            a["after"] = names(args["after"])
        h = _hours(args.get("hours"))
        if h is not None:
            a.update(hours=h, hours_set=True)
        a["kind"] = _kind(args.get("kind"), a["kind"])
        if (a["text"], a["after"], a["hours"], a["kind"]) == (was["text"], was["after"], was["hours"], was["kind"]):
            raise Refused("that changes nothing")
        changed = {"step": a, "was": was}
    elif tool == REMOVE_TOOL:
        a = by_id[_step(after, args.get("step"))["id"]]
        if a["state"] == "done":
            raise Refused("it is done already")
        if str(args.get("how") or "remove") == "skip":
            a.update(state="done", done=True, skipped=True)
            changed = {"step": a, "skip": True}
        else:
            after = [x for x in after if x["id"] != a["id"]]
            for x in after:
                if a["id"] in x["after"]:
                    x["after"] = [d for d in x["after"] if d != a["id"]] + [d for d in a["after"] if d not in x["after"]]
            changed = {"step": a, "skip": False}
    elif tool in (LINK_TOOL, UNLINK_TOOL):
        a = by_id[_step(after, args.get("step"))["id"]]
        other = _step(after, args.get("waits_on"))
        if tool == LINK_TOOL:
            if other["id"] in a["after"]:
                raise Refused("it waits on that step already")
            a["after"] = a["after"] + [other["id"]]
        else:
            if other["id"] not in a["after"]:
                raise Refused("it does not wait on that step")
            a["after"] = [d for d in a["after"] if d != other["id"]]
        changed = {"step": a, "other": other}
    else:
        raise Refused("that is not a change to a goal's plan")
    why = goalplan.check_edit(after)
    if why:
        raise Refused(why)
    return g, before, after, changed


def _span(h: Any) -> str:
    return goalplan.span(float(h)) if isinstance(h, (int, float)) else ""


def _names(ids: List[str], acts: List[Dict[str, Any]]) -> str:
    by = {a["id"]: a["text"] for a in acts}
    return ", ".join(by[i] for i in ids if i in by) or "nothing"


def effect(before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> Dict[str, str]:
    """What the change does to the finish and the critical path, only when every open step has a real duration
    before and after (goalplan.view's `timed`); {} otherwise, never an invented number."""
    vb, va = goalplan.view(before), goalplan.view(after)
    if not (vb["timed"] and va["timed"]):
        return {}
    path = lambda v, acts: " → ".join(_names([i], acts) for i in v["path"]) or "nothing left"  # noqa: E731
    return {"finish": f"{_span(vb['finish_hours'])} → {_span(va['finish_hours'])}",
            "path": f"{path(vb, before)} → now {path(va, after)}" if vb["path"] != va["path"] else path(va, after)}


def _goal_kind(tool: str, args: Dict[str, Any]) -> str:
    """The card kind of a call on a goal itself, from its own arguments: a rhythm call that only pauses or only resumes
    is a pause or a resume."""
    if tool == RHYTHM_TOOL and args.get("every_hours") is None and isinstance(args.get("paused"), bool):
        return "goal pause" if args["paused"] else "goal resume"
    return CARD_KIND[tool]


def card(store: Any, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The card's named slots and fields for one held configuration call, from its own arguments: {"kind", "goal",
    "step", "other", "fields", "content"}; a call the plan cannot take says why in "content". Never an id."""
    a0 = dict(args or {})
    if store is None:
        # Only the kind is wanted (the button's verb, read without a store): from the call's own arguments.
        kind = (_goal_kind(tool, a0) if tool in GOAL_TOOLS else
                SKIP_KIND if tool == REMOVE_TOOL and str(a0.get("how")) == "skip" else CARD_KIND.get(tool, ""))
        return {"kind": kind, "goal": ownertext.one_line(str(a0.get("goal") or a0.get("title") or "")),
                "step": ownertext.one_line(str(a0.get("step") or "")), "other": "", "fields": [], "content": ""}
    if tool in GOAL_TOOLS:
        a = dict(args or {})
        try:
            g, changes, fields = goal_change(store, tool, a)
        except Refused as exc:
            return {"kind": _goal_kind(tool, a), "goal": ownertext.one_line(str(a.get("goal") or a.get("title") or "")),
                    "step": "", "other": "", "fields": [], "content": f"This cannot be done: {exc}."}
        return {"kind": _goal_kind(tool, a), "goal": g.get("title") or changes.get("title", ""), "step": "", "other": "",
                "fields": fields, "content": ""}
    try:
        g, before, after, ch = proposed(store, tool, args)
    except Refused as exc:
        kind = SKIP_KIND if tool == REMOVE_TOOL and str((args or {}).get("how")) == "skip" else CARD_KIND.get(tool, "")
        return {"kind": kind, "goal": ownertext.one_line(str((args or {}).get("goal") or "")),
                "step": ownertext.one_line(str((args or {}).get("step") or "")), "other": "",
                "fields": [], "content": f"This cannot be done: {exc}."}
    a = ch["step"]
    kind = SKIP_KIND if ch.get("skip") else CARD_KIND[tool]
    fields = [f"Goal: {g['title']}", f"Step: {a['text']}"]
    if tool == ADD_TOOL:
        fields += [f"Waits on: {_names(a['after'], after)}",
                   f"Takes: {_span(a['hours']) if a.get('hours_set') else 'not given'}",
                   f"Who: {KIND_WORDS.get(a['kind'], a['kind'])}"]
    elif tool == CHANGE_TOOL:
        w = ch["was"]
        if w["text"] != a["text"]:
            fields[1] = f"Step: {w['text']} → {a['text']}"
        if w["after"] != a["after"]:
            fields.append(f"Waits on: {_names(w['after'], before)} → {_names(a['after'], after)}")
        if w["hours"] != a["hours"]:
            was_h = _span(w["hours"]) if w.get("hours_set") else "not given"
            fields.append(f"Takes: {was_h} → {_span(a['hours'])}")
        if w["kind"] != a["kind"]:
            fields.append(f"Who: {KIND_WORDS.get(w['kind'], w['kind'])} → {KIND_WORDS.get(a['kind'], a['kind'])}")
    elif tool == REMOVE_TOOL:
        waiting = [x["text"] for x in after if a["id"] in [d for d in next(
            (b for b in before if b["id"] == x["id"]), {"after": []})["after"]]]
        if waiting and not ch.get("skip"):
            fields.append(f"Then waiting on what it waited on: {', '.join(waiting)}")
    else:
        fields.append(f"Waits on: {_names(next(b for b in before if b['id'] == a['id'])['after'], before)} → "
                      f"{_names(a['after'], after)}")
    fx = effect(before, after)
    if fx:
        fields += [f"Finish: {fx['finish']}", f"Critical path: {fx['path']}"]
    return {"kind": kind, "goal": g["title"], "step": a["text"], "other": (ch.get("other") or {}).get("text", ""),
            "fields": fields, "content": ""}


# -- carrying a call out ------------------------------------------------------------------------------------------

def _by(owner_approved: bool) -> str:
    from inkbox_claude.instance import OWNER_FIRST
    return OWNER_FIRST.lower() if owner_approved else "a run"


def apply(store: Any, tool: str, args: Dict[str, Any], *, approved: bool = True) -> str:
    """Carry out one configuration call (reached only as the held call his press approved; permhook holds every one)
    through the console's own function, goals.update with the whole plan. Returns what was done, in a line."""
    if tool in GOAL_TOOLS:
        try:
            g, changes, _fields = goal_change(store, tool, args)
            if tool == CREATE_TOOL:
                g = goals.create(store, title=changes["title"], outcome=changes["outcome"],
                                 cadence_s=changes["cadence_s"], set_by=_by(approved), origin="goal tool")
                return f"Created {g.get('title') or changes['title']}."
            goals.update(store, int(g["id"]), changes, by=_by(approved))
        except (Refused, ValueError) as exc:
            return f"Not changed: {exc}."
        fresh = goals.get(store, int(g["id"])) or g
        if tool == RHYTHM_TOOL:
            if changes.get("status") == "paused":
                return f"Paused {fresh['title']}."
            every = goalplan.span(float(fresh.get("cadence_s") or 0) / 3600)
            return f"{fresh['title']}: worked on every {every}{'; resumed' if changes.get('status') else ''}."
        return f"Changed {fresh['title']}."
    try:
        g, _before, after, ch = proposed(store, tool, args)
        goals.update(store, int(g["id"]), {"checklist": after}, by=_by(approved))
    except (Refused, ValueError) as exc:
        return f"Not changed: {exc}."
    a = ch["step"]
    line = {ADD_TOOL: f"Added {a['text']}", CHANGE_TOOL: f"Changed {a['text']}",
            REMOVE_TOOL: f"{'Skipped' if ch.get('skip') else 'Removed'} {a['text']}",
            LINK_TOOL: f"{a['text']} now waits on {(ch.get('other') or {}).get('text', '')}",
            UNLINK_TOOL: f"{a['text']} no longer waits on {(ch.get('other') or {}).get('text', '')}"}[tool]
    goals.add_event(store, int(g["id"]), "note", f"{line} (your yes)"[:400])
    fresh = goals.get(store, int(g["id"])) or g
    v = goalplan.view(fresh.get("checklist") or [])
    tail = f"; finish {goalplan.span(v['finish_hours'])}" if v["timed"] else ""
    return f"{line} in {g['title']}{tail}."


def read(store: Any, args: Dict[str, Any]) -> str:
    """goal_plan: the plan as JSON text (names only for what a step waits on; ids only as the steps' own keys)."""
    args = dict(args or {})
    if not str(args.get("goal") or "").strip():
        rows = [{"goal": g["title"], "status": g["status"]} for g in goals.listing(store)
                if g.get("status") in goals.OPEN]
        return json.dumps({"goals": rows}, ensure_ascii=False)
    try:
        g = goal_of(store, args.get("goal"))
    except Refused as exc:
        return f"Not found: {exc}."
    acts = goals.plan_of(store, g)
    v = goalplan.view(g.get("checklist") or [])
    names = {a["id"]: a["text"] for a in acts}
    rows = []
    for a, r in zip(acts, v["activities"]):
        row = {"step": a["text"], "waits_on": [names[d] for d in a["after"] if d in names], "state": a["state"],
               "ready": bool(r.get("ready")), "kind": a["kind"],
               "hours": a["hours"] if a.get("hours_set") else None}
        if v["timed"] and a["state"] != "done":
            row.update(slack_hours=r.get("slack_hours"), critical=bool(r.get("critical")),
                       earliest_start=r.get("earliest_start"), latest_start=r.get("latest_start"))
        rows.append(row)
    out: Dict[str, Any] = {"goal": g["title"], "status": g["status"], "steps": rows}
    if v["timed"]:
        out.update(finish_hours=v["finish_hours"], critical_path=[names.get(i, i) for i in v["path"]])
    return json.dumps(out, ensure_ascii=False)


async def start(manager: Any, args: Dict[str, Any]) -> str:
    """goal_step_start: the press his Run makes (goaldrive.take: one inbox event, carried out once there), as "a run",
    refused by the one gate before anything is queued. Returns what happened, in a line."""
    from . import goaldrive
    store = manager.store
    try:
        g = goal_of(store, (args or {}).get("goal"))
        a = _step(goals.plan_of(store, g), (args or {}).get("step"))
    except Refused as exc:
        return f"Not started: {exc}."
    ok, why = goals.may_start(store, g, a["id"])
    if not ok:
        return f"Not started: {why}."
    try:
        out = goaldrive.press(manager, {"goal_id": int(g["id"]), "step": a["id"], "text": a["text"],
                                        "press": uuid.uuid4().hex, "action": "run"}, by="a run")
        if not out["queued"]:
            await goaldrive.fired(manager, out["meta"])
    except goaldrive.PressError as exc:
        return f"Not started: {exc}."
    return f"Starting {a['text']} in {g['title']}."


def approved_call(request: Any, tool: str, args: Dict[str, Any]) -> bool:
    """The call is the one his press approved on this request: the native hold's decision allows it, and its name and
    arguments are exactly the held call's (the resumed run's call; toolchat.approved_call is the same check)."""
    status = getattr(request, "status", None) or {}
    deferred = status.get("deferred") or {}
    decision = status.get("deferred_decision") or {}
    return bool(decision.get("allow") and decision.get("id") and decision.get("id") == deferred.get("id")
                and deferred.get("name") == tool and deferred.get("input") == dict(args or {}))


def hold_reason(tool: str) -> str:
    """The permission hook's reason when it holds a change (the run reads it; the card is built by code)."""
    return (f"Ask {_owner()} first: a change to a goal waits for his yes on its card. Stop and say you are waiting.")


def _owner() -> str:
    from inkbox_claude.instance import OWNER_FIRST
    return OWNER_FIRST


async def call(manager: Any, tool: str, args: Dict[str, Any], *, approved: bool) -> str:
    """One goal tool call, by name (hosttools and jevagent both come here). A change runs only as the held call his
    press approved (`approved`); permhook holds every one before it gets here."""
    import asyncio
    store = getattr(manager, "store", None)
    if store is None:
        return "Goals are not available here."
    if tool == START_TOOL:
        return await start(manager, args)
    if tool == READ_TOOL:
        return await asyncio.to_thread(read, store, args)
    if tool in CONFIG_TOOLS:
        if not approved:
            # Beneath the hook: a change runs only as the held call his press approved.
            return "Not changed: a change to a goal needs the owner's yes on its card."
        return await asyncio.to_thread(apply, store, tool, args)
    return "That is not a goal tool."
