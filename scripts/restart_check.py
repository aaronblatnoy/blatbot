"""Which requests a restart at this moment would disturb. Run it before a deploy, on the server, with the service's
environment loaded. Reads only.

    set -a; . ~/blatbot/.env; set +a; cd <checkout> && <venv>/bin/python -m scripts.restart_check

Prints "none" and exits 0 when everything under way would simply carry on by itself after the restart
(inkbox_claude/gate/carryon.py decides both). Otherwise one line for each request that would not, with why, and exit 1:
wait for those to end. What is under way and would carry on is listed on stderr, for information."""
from __future__ import annotations

import os
import sys


def lines(store) -> tuple:
    from inkbox_claude.gate import carryon
    bad = carryon.disturbed(store)
    named = {req.id for req, _ in bad}
    out = [f"#{req.id} {req.state}: {' '.join(str(req.summary or '').split())[:80]} ({why})" for req, why in bad]
    out += ["a message to someone else is going out right now" for _ in others_going_out(store)]
    fine = [f"#{req.id} {req.state}: carries on" for req in carryon.under_way(store) if req.id not in named]
    return out, fine


def others_going_out(store) -> list:
    """Messages to other people being handed to their channel this second: cut there, nobody knows if they left."""
    from inkbox_claude.gate.manager import OWNER_THREAD
    return [row for row in store.outbox_being_sent() if str(row.get("chat_id") or "") != OWNER_THREAD]


def main() -> int:
    from inkbox_claude.gate.store import Store
    store = Store(os.getenv("GATE_DB_PATH") or os.path.expanduser("~/blatbot/state/gate.db"))
    bad, fine = lines(store)
    for line in fine:
        print(line, file=sys.stderr)
    print("\n".join(bad) if bad else "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
