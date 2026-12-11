#!/usr/bin/env python3
"""One-off: give every session whose name is still derived from the raw first message a neutral
three-to-six-word title, from the instance's fast model (the same call that sorts a new task into its
workstream; gate/workstreams.py `refine`). The title is stored once (tasks.display_title, title_by
"model") and never recomputed; a name set by hand ("owner") and the system sessions are left alone, and
text that looks like patient data never reaches the model (such a session keeps its derived name).

Run it again whenever some sessions are left (the usage limit, a failed call): it only touches sessions with no
generated name, and it does nothing at all while the model is not answering.

Before it writes anything it saves the rows it may change to a JSON file (mode 600) under
$INKBOX_BACKUP_DIR or ~/blatbot/backups.

    GATE_DB_PATH=postgresql://... python scripts/backfill_session_titles.py          # dry run, counts only
    GATE_DB_PATH=postgresql://... python scripts/backfill_session_titles.py --apply  # backup, then write
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from inkbox_claude.gate import workstreams
from inkbox_claude.gate.store import Store

SYSTEM = {"goals", "blatbot suggestions", "feed updates", "prepared actions"}
PARALLEL = 3


def todo(store: Store) -> list:
    rows = [dict(r) for r in store._db.execute(
        "SELECT id, title, display_title, title_by FROM tasks ORDER BY id").fetchall()]
    return [r for r in rows if not (r["title_by"] or "") and str(r["title"] or "").strip().lower() not in SYSTEM
            and str(r["title"] or "").strip()]


async def run(store: Store, rows: list) -> dict:
    sem = asyncio.Semaphore(PARALLEL)
    done = skipped = 0

    async def one(r: dict) -> None:
        nonlocal done, skipped
        async with sem:
            await workstreams.refine(store, int(r["id"]), str(r["title"]), "", apply_workstream=False)
        if store.title_by(int(r["id"])) == "model":
            done += 1
        else:
            skipped += 1
    await asyncio.gather(*(one(r) for r in rows))
    return {"titled": done, "kept_derived": skipped}


def probe() -> str:
    """"" when the model answers, else the reason (the usage limit, most often): then nothing is attempted."""
    try:
        from inkbox_claude.gate.prepare import ask_model
        asyncio.run(asyncio.wait_for(ask_model("Answer with one word.", "hi"), 60))
        return ""
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:200]}"


def main(argv: list) -> int:
    apply = "--apply" in argv
    path = os.environ.get("GATE_DB_PATH") or ""
    if not path:
        print("GATE_DB_PATH is not set", file=sys.stderr)
        return 2
    store = Store(path)
    rows = todo(store)
    print(f"sessions to name: {len(rows)}")
    if not apply:
        return 0
    down = probe()
    if down:
        print(f"the model is not answering ({down}); nothing was changed. Run it again when it is.")
        return 3
    backup_dir = Path(os.environ.get("INKBOX_BACKUP_DIR") or (Path.home() / "blatbot" / "backups"))
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"tasks-titles-before-{time.strftime('%Y%m%d-%H%M%S')}.json"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rows, f, ensure_ascii=False)
    print(f"backup: {target}")
    print(json.dumps(asyncio.run(run(store, rows))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
