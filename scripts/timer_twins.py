"""List every pending follow-up timer that has a twin: a schedule (proposed, active or paused) or another pending
follow-up for the same task, or in the same chat, due within five minutes of it (gate/timerguard.py).

Read-only. It opens the database read-only (Postgres: a read-only session; SQLite: mode=ro), reads two tables and
prints ids and due times only: no titles, notes, names or chat ids. It never writes and never prints the connection
string.

    python scripts/timer_twins.py                      # GATE_DB_PATH from the environment
    python scripts/timer_twins.py --env-file ~/app/.env
    python scripts/timer_twins.py --db /path/to/gate.db
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inkbox_claude.gate import timerguard  # noqa: E402
from inkbox_claude.gate.store import SYSTEM_TIMER_KINDS  # noqa: E402

_EASTERN = ZoneInfo("America/New_York")
_SCHEDULES = "SELECT id, task_id, chat_id, state, kind, next_run, cadence_kind, cadence_json, timezone FROM schedules"
_FOLLOWUPS = "SELECT id, task_id, chat_id, status, kind, due_at FROM followups WHERE status = 'pending'"


def _db_from_env_file(path: str) -> str:
    for line in Path(path).expanduser().read_text().splitlines():
        line = line.strip()
        if line.startswith("GATE_DB_PATH="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _rows(db: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if db.startswith(("postgres://", "postgresql://")):
        import psycopg
        with psycopg.connect(db) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                out = []
                for sql in (_SCHEDULES, _FOLLOWUPS):
                    cur.execute(sql)
                    cols = [c.name for c in cur.description]
                    out.append([dict(zip(cols, r)) for r in cur.fetchall()])
            conn.rollback()
        return out[0], out[1]
    conn = sqlite3.connect(f"file:{Path(db).expanduser()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return ([dict(r) for r in conn.execute(_SCHEDULES).fetchall()],
                [dict(r) for r in conn.execute(_FOLLOWUPS).fetchall()])
    finally:
        conn.close()


def _schedule(row: Dict[str, Any]) -> Any:
    try:
        cadence = json.loads(row.get("cadence_json") or "{}")
    except (TypeError, ValueError):
        cadence = {}
    return SimpleNamespace(id=int(row["id"]), task_id=int(row.get("task_id") or 0), chat_id=str(row.get("chat_id") or ""),
                           state=str(row.get("state") or ""), next_run=row.get("next_run"),
                           cadence_kind=str(row.get("cadence_kind") or ""), cadence=cadence,
                           timezone=str(row.get("timezone") or "America/New_York"))


def _shown(epoch: Any) -> str:
    if not epoch:
        return "-"
    return datetime.fromtimestamp(float(epoch), _EASTERN).strftime("%Y-%m-%d %H:%M %Z")


def find(db: str, now: float) -> List[Dict[str, Any]]:
    schedules, followups = _rows(db)
    live = [_schedule(r) for r in schedules if str(r.get("kind") or "") not in SYSTEM_TIMER_KINDS]
    return timerguard.twins(live, followups, now=now)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default="", help="the gate database: a Postgres URL or a SQLite path")
    ap.add_argument("--env-file", default="", help="read GATE_DB_PATH from this file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    db = args.db or (_db_from_env_file(args.env_file) if args.env_file else "") or os.getenv("GATE_DB_PATH", "")
    if not db:
        print("No database: give --db, --env-file, or set GATE_DB_PATH.", file=sys.stderr)
        return 2
    found = find(db, time.time())
    if args.json:
        print(json.dumps(found, indent=1))
        return 0
    if not found:
        print("No pending follow-up has a twin.")
        return 0
    print(f"{'follow-up':>10}  {'due':<22} {'twin':<18} {'twin due':<22}")
    for t in found:
        twin = f"{t['twin_kind']} {t['twin']}"
        print(f"{t['followup']:>10}  {_shown(t['due']):<22} {twin:<18} {_shown(t['twin_due']):<22}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
