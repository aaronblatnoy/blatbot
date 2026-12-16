"""A replay case: one real message and the plain checks a person expects of what follows.

A case is a YAML file in the private folder (private/replays/cases/<id>.yaml):

    id: short-name                 # unique; the file's own name when left out
    title: what this exchange is   # shown in the table
    group: failure | works | earlier-miss
    events: [1234]                 # event-inbox ids taken together in one turn (usually one)
    # or, for a whole exchange (exchange.py), instead of events:
    steps:                         # his messages and taps in order, each at its own time
      - event: 1234
      - tap: Comment               # the newest card with that button (outbox: id for one sent before the replay)
        after: 5                   # seconds after the card is there
    runs:                          # stand-ins for the runs it starts: work, calls through the run's own checks, an end
      - match: draft
        steps: [{work: 40}, {call: mcp__mail__draft, args: {to: x}, result: drafted}, {text: Drafted.}]
    shape: tap-then-type           # which kind of exchange this is, for the report
    watch: 900                     # seconds (replay clock) to keep watching after his last step
    at: 1797370000.0               # optional: the moment to wind the store back to (default: the first
                                   # event's arrival)
    run_reads: 0                   # optional: let a started run make its first N read calls (0: park it)
    expect:
      - says: no card              # the sentence printed with pass or fail
        check: no_card             # a check from checks.CHECKS, bare or with its argument:
      - says: the name is about the filters
        check: {name_matches: filter}

Only this module and checks.py read the file; the worker and runner pass the parsed case around as a dict.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import checks

GROUPS = ("failure", "works", "earlier-miss")


class CaseError(ValueError):
    """A case file that cannot be run as written."""


def parse_check(raw: Any) -> Tuple[str, Any]:
    """A check as (name, argument): "no_card" -> ("no_card", True); {"name_matches": "x"} -> ("name_matches", "x")."""
    if isinstance(raw, str):
        return raw.strip(), True
    if isinstance(raw, dict) and len(raw) == 1:
        (name, arg), = raw.items()
        return str(name).strip(), arg
    raise CaseError(f"a check is a name or a one-key mapping, not {raw!r}")


def validate(case: Dict[str, Any], *, source: str = "") -> Dict[str, Any]:
    """The case with defaults filled in; CaseError naming what is wrong."""
    where = f" in {source}" if source else ""
    if not isinstance(case, dict):
        raise CaseError(f"a case is a mapping{where}")
    out = dict(case)
    out["id"] = str(out.get("id") or (Path(source).stem if source else "")).strip()
    if not out["id"]:
        raise CaseError(f"a case needs an id{where}")
    if out.get("steps") is not None:
        out["steps"] = _steps(out["id"], out["steps"], where)
        out["events"] = [s["event"] for s in out["steps"] if "event" in s]
        if "event" not in out["steps"][0] and out.get("at") is None:
            raise CaseError(f"case {out['id']}: an exchange that does not start with his message needs `at`{where}")
        out["runs"] = _runs(out["id"], out.get("runs") or [], where)
        out["shape"] = str(out.get("shape") or "")
        if out.get("watch") is not None:
            out["watch"] = float(out["watch"])
    events = out.get("events", out.get("event"))
    if isinstance(events, (int, str)):
        events = [events]
    try:
        out["events"] = [int(e) for e in (events or [])]
    except (TypeError, ValueError):
        raise CaseError(f"events must be event-inbox ids{where}") from None
    if not out["events"]:
        raise CaseError(f"case {out['id']} names no event{where}" + (" (an exchange needs one message of his)"
                                                                     if out.get("steps") else ""))
    out.pop("event", None)
    out["title"] = str(out.get("title") or out["id"])
    out["group"] = str(out.get("group") or "works")
    if out["group"] not in GROUPS:
        raise CaseError(f"case {out['id']}: group must be one of {', '.join(GROUPS)}")
    if out.get("at") is not None:
        out["at"] = float(out["at"])
    out["run_reads"] = max(0, int(out.get("run_reads") or 0))
    expect = out.get("expect") or []
    if not isinstance(expect, list) or not expect:
        raise CaseError(f"case {out['id']} has no expectations{where}")
    parsed: List[Dict[str, Any]] = []
    for i, item in enumerate(expect, 1):
        if not isinstance(item, dict) or "check" not in item:
            raise CaseError(f"case {out['id']}, expectation {i}: needs `says` and `check`")
        name, arg = parse_check(item["check"])
        if name not in checks.CHECKS:
            raise CaseError(f"case {out['id']}, expectation {i}: unknown check {name!r} "
                            f"(known: {', '.join(sorted(checks.CHECKS))})")
        parsed.append({"says": str(item.get("says") or name), "check": name, "arg": arg})
    out["expect"] = parsed
    return out


STEP_KINDS = ("event", "tap", "wait")
RUN_STEP_KINDS = ("work", "say", "call", "text", "fail", "hang")


def _steps(cid: str, raw: Any, where: str) -> List[Dict[str, Any]]:
    """A whole exchange's steps (exchange.py): {event: id} his message from the inbox, {tap: button} a tap on the
    newest card with that button (or on a stored card: outbox: id; on: a pattern over the card), {wait: seconds}.
    `after` on any of them: seconds after the step before (a tap: after the card is there)."""
    if not isinstance(raw, list) or not raw:
        raise CaseError(f"case {cid}: steps is a non-empty list{where}")
    out = []
    for i, step in enumerate(raw, 1):
        if not isinstance(step, dict):
            raise CaseError(f"case {cid}, step {i}: a step is a mapping{where}")
        kinds = [k for k in STEP_KINDS if k in step]
        if len(kinds) != 1:
            raise CaseError(f"case {cid}, step {i}: exactly one of {', '.join(STEP_KINDS)}{where}")
        s = dict(step)
        try:
            if "event" in s:
                s["event"] = int(s["event"])
            elif "wait" in s:
                s["wait"] = float(s["wait"])
            else:
                s["tap"] = str(s["tap"])
                if s.get("outbox") is not None:
                    s["outbox"] = int(s["outbox"])
            if s.get("after") is not None:
                s["after"] = float(s["after"])
        except (TypeError, ValueError):
            raise CaseError(f"case {cid}, step {i}: {kinds[0]} or after has the wrong type{where}") from None
        out.append(s)
    return out


def _runs(cid: str, raw: Any, where: str) -> List[Dict[str, Any]]:
    """Scripts for the runs the exchange starts (exchange.StandIn)."""
    if not isinstance(raw, list):
        raise CaseError(f"case {cid}: runs is a list{where}")
    out = []
    for i, run in enumerate(raw, 1):
        if not isinstance(run, dict) or not isinstance(run.get("steps"), list):
            raise CaseError(f"case {cid}, run {i}: a run is a mapping with a list of steps{where}")
        for j, step in enumerate(run["steps"], 1):
            kinds = [k for k in RUN_STEP_KINDS if isinstance(step, dict) and k in step]
            if len(kinds) != 1:
                raise CaseError(f"case {cid}, run {i}, step {j}: exactly one of {', '.join(RUN_STEP_KINDS)}{where}")
            if "work" in step and not isinstance(step["work"], (int, float)):
                raise CaseError(f"case {cid}, run {i}, step {j}: work is seconds{where}")
            if "call" in step and not isinstance(step.get("args", {}), dict):
                raise CaseError(f"case {cid}, run {i}, step {j}: args is a mapping{where}")
        out.append(dict(run))
    return out


def load_file(path: str) -> Dict[str, Any]:
    import yaml
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return validate(raw, source=path)


def load_dir(folder: str, only: List[str] = ()) -> List[Dict[str, Any]]:
    """Every case in a folder (sorted by file name), or only the ids named; CaseError on duplicates or
    an id asked for that is not there."""
    cases: List[Dict[str, Any]] = []
    seen: Dict[str, str] = {}
    for name in sorted(os.listdir(folder)):
        if not name.endswith((".yaml", ".yml")) or name.startswith("."):
            continue
        path = os.path.join(folder, name)
        case = load_file(path)
        if case["id"] in seen:
            raise CaseError(f"case id {case['id']} is in both {seen[case['id']]} and {name}")
        seen[case["id"]] = name
        cases.append(case)
    if only:
        wanted = set(only)
        missing = wanted - set(seen)
        if missing:
            raise CaseError(f"no case named {', '.join(sorted(missing))}")
        cases = [c for c in cases if c["id"] in wanted]
    return cases
