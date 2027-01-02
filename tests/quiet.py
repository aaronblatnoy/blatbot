"""Wait until the work a test started has ended, in place of a fixed sleep."""
from __future__ import annotations

import asyncio
import time


def _keeps_running(task: asyncio.Task) -> bool:
    """Not work a test waits for: a loop of the gate (each is named so) and the typing pulse never end, and a second
    look or a notice put off for later (named so too) only starts seconds from now."""
    name = getattr(task.get_coro(), "__qualname__", "")
    return name.endswith(("loop", "_later", "_after_delay")) or name.startswith("GateSession.typing_start.")


async def until_quiet(cap: float = 5.0) -> None:
    """Return once no task has been at work for a few turns of the event loop, `cap` seconds from now at the latest:
    a few milliseconds on an idle machine, as long as the work takes on a busy one."""
    me, end, calm = asyncio.current_task(), time.monotonic() + cap, 0
    while time.monotonic() < end and calm < 5:
        await asyncio.sleep(0.005)
        busy = any(t is not me and not _keeps_running(t) for t in asyncio.all_tasks())
        calm = 0 if busy else calm + 1
