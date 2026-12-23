"""A command he meant for another bot and sent here: one line says so, and nothing is started.

Which bots he uses and their commands are his own (the private folder: private/otherbots.yaml, `bots`: a list of
{"name": how he calls it, "commands": ["/name", ...]}), never written here. With none listed this does nothing. Only a
message that opens with one of those commands counts, compared whole and by code; every other message is read as before.
"""

from __future__ import annotations

from typing import Any, List, Tuple


def _bots() -> List[Tuple[str, set]]:
    from inkbox_claude.instance import private
    out = []
    for b in private("otherbots", "bots", []) or []:
        if not isinstance(b, dict):
            continue
        name = " ".join(str(b.get("name") or "").split())
        commands = {"/" + str(c).strip().lstrip("/").lower() for c in b.get("commands") or [] if str(c or "").strip("/ ")}
        if name and commands:
            out.append((name, commands))
    return out


def line_for(body: Any) -> str:
    """The one line for a message that opens with another bot's command, "" for any other message."""
    words = str(body or "").split()
    if not words or not words[0].startswith("/"):
        return ""
    command = words[0].split("@", 1)[0].lower()
    name = next((n for n, commands in _bots() if command in commands), "")
    return f"That looks meant for {name}. I did nothing with it." if name else ""
