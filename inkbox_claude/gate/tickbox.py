"""Tick one box of a checklist another bot keeps, as the owner's own Telegram account.

Some work is tracked in a checklist bot: each deliverable is one message from that bot, and each open box
is an inline button under it. Tapping a box as the owner ticks it, and whoever runs that bot sees the tick.
This file finds the deliverable and the box and taps it. It is used by the Approve button on a proof
(gate/proofreview.py), which runs it in the owner-account reader's own virtualenv, the same way
gate/tgread.py runs its reads.

Matching (the same rule as the owner's shell tool for this):

* the deliverable is the NEWEST message from the bot, among its last 80, that has buttons and whose text
  starts with the given title (case and spacing ignored, a leading "<" ignored);
* the box is the one button whose text starts with the given box text, after any leading check mark
  (a button the bot cut short with "…" also matches a box text that starts with what it shows);
* the bot's own untick control is never a box;
* zero or several matches: nothing is tapped, and the answer lists what was there.

After a tap the message is read again (up to three times, two seconds apart): the box is ticked when its
button has gone (or shows a tick).

Session safety: Telethon keeps its session in one sqlite file that two processes must not use at once.
The tap holds an exclusive lock on `<session path>.lock` from before it connects until after it
disconnects; the owner's other tools for the same session take the same lock.

Run on its own (standard library at import; Telethon only when it runs):

    python tickbox.py '{"bot": "<checklist bot>", "deliverable": "<title start>", "box": "<box start>",
                        "mode": "tap" | "list"}'

It prints one JSON object: {"result": "ticked" | "unconfirmed" | "no_deliverable" | "no_box" |
"several_boxes" | "already_ticked" | "listed" | "error", "boxes": [...], "box": "<the button tapped>",
"detail": "..."}. TELEGRAM_SESSION, TELEGRAM_API_ID and TELEGRAM_API_HASH come from the environment.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Dict, List, Optional

SCAN = 80                       # how many of the bot's latest messages are looked through
SETTLE_S = 2.0                  # how long the bot is given to redraw the checklist after a tap
CHECKS = 3                      # how many times the checklist is read again before a tap is unconfirmed
TICKS = "⬜✅☑✔☐ "            # check marks a box button may start with
CUT = "…"


def norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def box_text(text: Any) -> str:
    """A button's words, without the check mark in front."""
    return norm(text).lstrip(TICKS)


def is_ticked(text: Any) -> bool:
    return norm(text)[:1] in ("✅", "☑", "✔")


def is_untick_control(text: Any) -> bool:
    return box_text(text).startswith("untick")


def matches(button: Any, want: str) -> bool:
    """Whether a button's text is the box `want` names (`want` already normalised)."""
    have = box_text(button)
    if not want or is_untick_control(button):
        return False
    if have.startswith(want):
        return True
    shown = have[:-1].rstrip() if have.endswith(CUT) else ""
    return bool(shown) and want.startswith(shown)


def deliverable_of(messages: List[Any], title: str) -> Optional[Any]:
    """The newest checklist message from the bot whose text starts with `title` (messages newest first)."""
    want = norm(title)
    if not want:
        return None
    for m in messages:
        if getattr(m, "out", False) or not getattr(m, "buttons", None):
            continue
        if norm(getattr(m, "text", "")).lstrip("<").startswith(want):
            return m
    return None


def buttons_of(message: Any) -> List[Any]:
    return [b for row in (getattr(message, "buttons", None) or []) for b in row]


def labels(buttons: List[Any]) -> List[str]:
    return [str(getattr(b, "text", "") or "") for b in buttons]


async def run(client: Any, bot: str, deliverable: str, box: str, mode: str = "tap") -> Dict[str, Any]:
    """Find the deliverable and the box among the bot's messages and, in "tap" mode, tap it once."""
    messages = [m async for m in client.iter_messages(bot, limit=SCAN)]
    found = deliverable_of(messages, deliverable)
    if found is None:
        return {"result": "no_deliverable", "boxes": []}
    buttons = buttons_of(found)
    if mode == "list":
        return {"result": "listed", "boxes": labels(buttons)}
    want = norm(box)
    hits = [b for b in buttons if matches(getattr(b, "text", ""), want)]
    if len(hits) != 1:
        return {"result": "no_box" if not hits else "several_boxes", "boxes": labels(buttons)}
    hit = hits[0]
    if is_ticked(hit.text):
        return {"result": "already_ticked", "box": hit.text, "boxes": labels(buttons)}
    await hit.click()
    now: List[Any] = []
    for _ in range(CHECKS):
        await asyncio.sleep(SETTLE_S)
        after = await client.get_messages(bot, ids=found.id)
        now = buttons_of(after) if after is not None else []
        same = [b for b in now if norm(getattr(b, "text", "")) == norm(hit.text)]
        if not same or any(is_ticked(getattr(b, "text", "")) for b in same):
            return {"result": "ticked", "box": hit.text, "boxes": labels(now)}
    return {"result": "unconfirmed", "box": hit.text, "boxes": labels(now)}


def lock_path() -> str:
    return os.path.expanduser(os.environ["TELEGRAM_SESSION"]) + ".lock"


async def _main(args: Dict[str, Any]) -> Dict[str, Any]:
    import fcntl

    from telethon import TelegramClient

    bot = str(args.get("bot") or "").strip().lstrip("@")
    if not bot:
        return {"result": "error", "detail": "no checklist bot is set"}
    with open(lock_path(), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        client = TelegramClient(os.environ["TELEGRAM_SESSION"], int(os.environ["TELEGRAM_API_ID"]),
                                os.environ["TELEGRAM_API_HASH"])
        await client.connect()
        try:
            if not await client.is_user_authorized():
                return {"result": "error", "detail": "the account is not signed in"}
            return await run(client, bot, str(args.get("deliverable") or ""), str(args.get("box") or ""),
                             "list" if args.get("mode") == "list" else "tap")
        finally:
            await client.disconnect()


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = json.loads(argv[0]) if argv else {}
    except ValueError:
        args = {}
    try:
        out = asyncio.run(_main(args if isinstance(args, dict) else {}))
    except Exception as exc:  # noqa: BLE001 -- the caller reads the answer, never a traceback
        out = {"result": "error", "detail": type(exc).__name__}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
