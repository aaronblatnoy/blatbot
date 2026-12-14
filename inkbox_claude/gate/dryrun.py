"""A chat-style run made in the open, for checking the real run path without anyone hearing it.

The owner's console (POST /console/api/run/dry) hands it a prompt and scopes; it runs through the
same executor a chat message would use, inside the live gateway (so a browser-profile connection is
the gateway's shared copy, gate/profilehold.py), against a throw-away store, with every way of
sending replaced by a refusal. It returns what the run called, the text each shared-connection call
returned and how long it took. Nothing is recorded in the real store and nothing is sent."""
from __future__ import annotations

import copy
import time
from typing import Any, Dict, List


async def chat_run(manager: Any, prompt: str, scopes: List[str], *, model: str = "") -> Dict[str, Any]:
    from . import profilehold, suggestions
    from .store import Store
    prompt = " ".join(str(prompt or "").split())
    if not prompt:
        raise ValueError("a prompt is required")
    volatile = Store(":memory:")
    dry = copy.copy(manager)
    dry.store = volatile
    dry._complexity_results = {}
    dry.executor = copy.copy(manager.executor)
    dry.executor.manager = dry
    dry.executor._sessions = {}
    dry.executor._steers = {}
    dry.executor._steers_closed = set()
    dry.executor._held = {}

    async def no_delivery(*a: Any, **kw: Any) -> None:
        raise RuntimeError("a dry run cannot send")
    dry.send = dry.send_to_approver = no_delivery
    try:
        tid = volatile.create_task("Dry run", [])["id"]
        req = volatile.create_request(chat_id="dry:run", sender="dry", sender_name="Dry run", mode="console",
                                      subject="", original_message=prompt, summary="Dry run", scopes=list(scopes),
                                      prompt=prompt, state="approved", task_id=tid)
        old_id, req.id = req.id, -time.time_ns()     # never a live request id
        suggestions._write(volatile, "UPDATE requests SET id=? WHERE id=?", (req.id, old_id))
        volatile.set_state(req.id, "running", status={})
        req = volatile.get_request(req.id)
        profilehold.CALLS.pop(req.id, None)
        started = time.monotonic()
        run = await dry.executor.run(req, model=model or None, from_owner=True, resume_session="")
        seconds = round(time.monotonic() - started, 1)
        return {"seconds": seconds,
                "run": {k: (run or {}).get(k) for k in ("ok", "error", "tool_calls", "denied", "timed_out")},
                "said": str((run or {}).get("final_status") or (run or {}).get("raw") or "")[-2000:],
                "shared_calls": profilehold.CALLS.pop(req.id, [])}
    finally:
        volatile._db.close()
