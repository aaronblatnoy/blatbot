"""Each ongoing task keeps a progress note: what is done and what is left. Every run reads it first and writes it last.

The owner, 2026-12-29, quoting the practice he wants followed: "For each ongoing task, the agent should keep a
progress file that covers what's been done and what's left. Any new run can then read that file and pick up where
the previous run left off. Similar to user notes, only an index is loaded at the start of each run, but the agent
can pull the individual files into context when it needs more details." And of tasks: "the agent should know to
update them every time."

The note lives on the task itself (its metadata, task.PROGRESS), in the database beside the graph memory and never
inside it: {"done": [...], "left": [...], "at", "by", "request", "unchecked", "last"}.

* Read at the start of every run of his own (`section`, put in the run's prompt by GateSession.build_task_prompt):
  this task's note whole, then an index of the other ongoing tasks, one line each with its reference. task_read
  opens any of them whole.
* Written by the run (`write`, through task_update's `done` and `left`): `done` adds what this run finished; `left`
  is everything still left on the task now and replaces the list (an empty list: nothing is left).
* Kept by code when the run did not (`after_run`, called wherever a run's end is written on its task): the run's own
  result line is kept beside the note as its last run (never as a line of what is done: only a run says that), and
  what was left is marked as not checked by that run. The note is then never older than the task's last run, and a
  run that skipped it is counted by one log line.

Nothing here sends anything, asks anybody or changes a task's state.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

MAX_LINES = 12                  # of each list; the oldest done lines go first
MAX_CHARS = 240                 # of one line
SHOWN_DONE = 6                  # done lines a run's prompt shows (task_read shows them all)
INDEX_MAX = 10                  # other ongoing tasks named at the start of a run
BY_RUN, BY_CODE, BY_OWNER, BY_SIGNAL = "run", "code", "owner", "signal"
_KEPT = {BY_RUN: "kept by its last run", BY_OWNER: "kept by the owner",
         BY_SIGNAL: "kept from what came in"}       # gate/tasksignals.py

EVERY_RUN = ("Before you finish, every time: call task_update (leave ref out) with `done`, what this run finished on "
             "this task, and `left`, everything still left on it ([] when nothing is). The next run starts from that note.")


def lines(value: Any) -> List[str]:
    """What a run gave as a list of lines: one line each, no bullets, none empty or repeated, clipped."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    out: List[str] = []
    for item in value if isinstance(value, (list, tuple)) else [value]:
        line = " ".join(str(item or "").split()).lstrip("-•* ").strip()
        if line and line[:MAX_CHARS] not in out:
            out.append(line[:MAX_CHARS])
    return out


def of(task: Any) -> Dict[str, Any]:
    """A task's note as stored, or {}."""
    from . import task as taskmod
    try:
        meta = getattr(task, "meta", None)
        if meta is None:
            meta = taskmod.parse_meta((task or {}).get("meta_json"))
        got = (meta or {}).get(taskmod.PROGRESS)
    except Exception:  # noqa: BLE001
        return {}
    return got if isinstance(got, dict) else {}


def write(store: Any, task_id: int, *, done: Any = None, left: Any = None, request: Any = None, by: str = BY_RUN,
          now: Optional[float] = None, unchecked: bool = False, last: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Keep the note. `done` is added; `left`, when given, replaces what was left. Returns the note as kept."""
    task = store.get_task(int(task_id))
    if task is None:
        return {}
    was = of(task)
    kept_done = [x for x in was.get("done") or [] if isinstance(x, str)]
    for line in lines(done):
        if line not in kept_done:
            kept_done.append(line)
    kept_left = lines(left) if left is not None else [x for x in was.get("left") or [] if isinstance(x, str)]
    kept_left = [x for x in kept_left if x not in kept_done]
    note = {"done": kept_done[-MAX_LINES:], "left": kept_left[:MAX_LINES], "by": by,
            "at": time.time() if now is None else float(now)}
    if request is not None:
        note["request"] = int(request)
    if unchecked and note["left"]:
        note["unchecked"] = True
    if last:
        note["last"] = last
    store.set_task_progress(int(task_id), note)
    return note


def after_run(manager: Any, req: Any, line: Any, ok: bool) -> None:
    """A run's end as it is written on its task: when the run did not keep the note itself, code keeps what it can
    from the run's own result. Never raises."""
    try:
        from . import outside
        store = manager.store
        tid = store.task_id_for_request(int(req.id))
        if tid is None or outside._shared_task(store, int(tid)):
            return
        task = store.get_task(int(tid))
        if task is None:
            return
        was = of(task)
        if was.get("by") == BY_RUN and int(was.get("request") or 0) == int(req.id):
            return                                   # the run kept it
        said = " ".join(str(line or "").split())[:MAX_CHARS]
        write(store, int(tid), request=req.id, by=BY_CODE, unchecked=True, last={"ok": bool(ok), "line": said})
        logger.info("[progress] T%s: the run of #%s ended without keeping its progress note; kept from its result",
                    tid, req.id)
    except Exception:  # noqa: BLE001 - bookkeeping never breaks the end of a run
        logger.debug("[progress] the note could not be kept after a run", exc_info=True)


def _when(at: Any) -> str:
    from . import outside
    try:
        return outside._clock(float(at)) if at else ""
    except Exception:  # noqa: BLE001
        return ""


def lines_of(task: Any, *, shown_done: int = MAX_LINES) -> List[str]:
    """A task's note as lines to read: who kept it and when, what is done, what is left. [] when it has none."""
    note = of(task)
    if not note:
        return []
    done = [x for x in note.get("done") or [] if isinstance(x, str)]
    left = [x for x in note.get("left") or [] if isinstance(x, str)]
    who = _KEPT.get(str(note.get("by") or ""), "not kept by its last run")
    out = [f"progress note ({who}, {_when(note.get('at'))}):"]
    if done:
        more = len(done) - shown_done
        out += ([f"  done earlier: {more} more lines (task_read shows them)"] if more > 0 else [])
        out += [f"  done: {x}" for x in done[-shown_done:]]
    out += [f"  left: {x}" for x in left] if left else (["  left: nothing"] if note.get("by") in _KEPT else [])
    if note.get("unchecked"):
        out.append("  (what is left was not checked by the last run)")
    last = note.get("last") if isinstance(note.get("last"), dict) else {}
    if note.get("by") == BY_CODE and last:
        out.append("  its last run " + ("ended" if last.get("ok") else "did not finish")
                   + (f": {last['line']}" if last.get("line") else ""))
    return out


def index(store: Any, but: Optional[int] = None) -> List[str]:
    """The other ongoing tasks, one line each with its reference: newest touched first, never a shared system task."""
    from . import outside, ownertext
    out: List[str] = []
    try:
        rows = store.open_tasks(limit=40)
    except Exception:  # noqa: BLE001
        return out
    for t in rows:
        tid = int(t["id"])
        if tid == but or outside._shared_task(store, tid):
            continue
        note = of(t)
        left = [x for x in note.get("left") or [] if isinstance(x, str)]
        line = f"T{tid} · {ownertext.one_line(t.get('title') or '', 80)} · {t.get('state')}"
        out.append(line + (f" · left: {left[0][:100]}" + (f" (+{len(left) - 1})" if len(left) > 1 else "") if left else ""))
        if len(out) >= INDEX_MAX:
            break
    return out


def section(store: Any, task_id: int) -> str:
    """What a run of his own reads first about its task and the others. "" when the task cannot be read."""
    try:
        task = store.get_task(int(task_id))
        if task is None:
            return ""
        from . import ownertext
        out = [f"--- THIS TASK'S PROGRESS NOTE (T{int(task_id)} · {ownertext.one_line(task.get('title') or '', 80)}) ---"]
        out += lines_of(task, shown_done=SHOWN_DONE) or ["No progress has been noted on it yet."]
        others = index(store, int(task_id))
        if others:
            out.append(f"--- {_OWNER_FIRST.upper()}'S OTHER ONGOING TASKS (an index: task_read T34 opens one whole) ---")
            out += others
        out.append(EVERY_RUN)
        return "\n".join(out)
    except Exception:  # noqa: BLE001 - a run starts without the note rather than not at all
        logger.debug("[progress] the note could not be read for a run", exc_info=True)
        return ""
