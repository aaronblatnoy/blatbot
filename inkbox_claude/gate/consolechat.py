"""The owner typing in the console.

The owner's message typed in the console's composer is one more surface of his own conversation with the
assistant, not a second way in. It is submitted to the same inbox his Telegram messages use
(gateway._inbox_or_direct), as a message from him with surface "Console" (mode "console"), and from
there the same session, router, run, role checks and approval holds apply: typing here gives no more
power than typing on Telegram does. Only the way a reply is delivered differs: a console turn's reply
is written to the outbox (kind "reply") and the console reads it into the thread; it is not mirrored
to Telegram. An ask for his yes still goes to his asks channel (Telegram by default), exactly as for
any message, and shows in the console's Approvals too.

Where it was typed sets its context, read once when the turn's task is chosen (manager.resolve_task):
in a session's view the message continues that session's task; in a workstream's view a new task is
created in that workstream; from Everything it is routed as any new message. From a goal's message box in the Goals
page (body "goal", 2026-12-21) it continues the goal's own conversation task (goaldrive.talk_task), and the record
it is read with carries the goal as it stands (convrecord, meta "console_goal"), so it is his message about that goal.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict

from .manager import CONSOLE_CHAT

MAX_CHARS = 8000


def _event_id(store: Any, source_event_id: str) -> Any:
    with store._lock:
        row = store._db.execute("SELECT id, status FROM inbox_events WHERE source = ? AND source_event_id = ?",
                                ("console", source_event_id)).fetchone()
    return (int(row["id"]), str(row["status"])) if row else (None, "")


async def submit(gateway: Any, manager: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    text = str(body.get("text") or "").strip()
    if not text:
        raise ValueError("a message is required")
    if len(text) > MAX_CHARS:
        raise ValueError("the message is too long")
    client_id = "".join(c for c in str(body.get("client_id") or "") if c.isalnum() or c in "-_")[:64] or uuid.uuid4().hex
    meta: Dict[str, Any] = {"sender": CONSOLE_CHAT, "_console_owner": True}
    task_id = body.get("task")
    workstream = str(body.get("workstream") or "").strip()
    goal_id = body.get("goal")
    if goal_id not in (None, ""):
        from . import goaldrive
        if isinstance(goal_id, bool) or not str(goal_id).isdigit():
            raise ValueError("that goal does not exist")
        meta["console_task"] = goaldrive.talk_task(manager.store, int(goal_id))
        meta["console_goal"] = int(goal_id)
    elif task_id not in (None, ""):
        try:
            task = manager.store.get_task(int(task_id))
        except (TypeError, ValueError):
            task = None
        if not task:
            raise ValueError("that session does not exist")
        meta["console_task"] = int(task["id"])
    elif workstream:
        from . import workstreams
        if not workstreams.ensure(manager.store) or not workstreams.by_name(manager.store, workstream):
            raise ValueError("that workstream does not exist")
        meta["console_workstream"] = workstream
    intake = getattr(gateway, "_inbox_or_direct", None)
    if intake is None:
        raise ValueError("the gateway is not ready")
    source_event_id = f"console:{client_id}"
    status = await intake(CONSOLE_CHAT, "console", source_event_id, "console", text, meta)
    event, event_state = _event_id(manager.store, source_event_id)
    return {"ok": True, "client_id": client_id, "intake": status, "event": event, "state": event_state}
