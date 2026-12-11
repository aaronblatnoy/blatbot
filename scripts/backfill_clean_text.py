#!/usr/bin/env python3
"""One-off: give every task its clean short title (tasks.display_title) and mask secrets in the
derived text fields (task title and summary, follow-up note and result, run summary).

Stored message bodies, prompts and ledger events are never changed. Before it writes anything it saves
the rows it may change to a JSON file (mode 600) under $INKBOX_BACKUP_DIR or ~/blatbot/backups.

    GATE_DB_PATH=postgresql://... python scripts/backfill_clean_text.py          # dry run, counts only
    GATE_DB_PATH=postgresql://... python scripts/backfill_clean_text.py --apply  # backup, then write
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from inkbox_claude.gate import cleantext
from inkbox_claude.gate.store import Store


def main(argv: list) -> int:
    apply = "--apply" in argv
    path = os.environ.get("GATE_DB_PATH") or ""
    if not path:
        print("GATE_DB_PATH is not set", file=sys.stderr)
        return 2
    store = Store(path)
    db = store._db
    tasks = [dict(r) for r in db.execute("SELECT id, title, summary, display_title FROM tasks ORDER BY id").fetchall()]
    followups = [dict(r) for r in db.execute("SELECT id, note, result FROM followups ORDER BY id").fetchall()]
    runs = [dict(r) for r in db.execute("SELECT id, summary FROM requests ORDER BY id").fetchall()]

    changes = {"tasks": [], "followups": [], "requests": []}
    for t in tasks:
        title, summary = cleantext.mask_secrets(t["title"]), cleantext.mask_secrets(t["summary"])
        shown = cleantext.clean_title(title, summary) or "Task"
        if (title, summary, shown) != (t["title"], t["summary"], t["display_title"]):
            changes["tasks"].append({"id": t["id"], "title": title, "summary": summary, "display_title": shown,
                                     "was": {"title": t["title"], "summary": t["summary"], "display_title": t["display_title"]}})
    for f in followups:
        note, result = cleantext.mask_secrets(f["note"]), cleantext.mask_secrets(f["result"])
        if (note, result) != (f["note"] or "", f["result"] or ""):
            changes["followups"].append({"id": f["id"], "note": note, "result": result, "was": {"note": f["note"], "result": f["result"]}})
    for r in runs:
        summary = cleantext.mask_secrets(r["summary"])
        if summary != (r["summary"] or ""):
            changes["requests"].append({"id": r["id"], "summary": summary, "was": {"summary": r["summary"]}})

    rewritten = sum(1 for c in changes["tasks"] if c["display_title"] != c["was"]["title"])
    masked = {k: sum(1 for c in v if c.get("was") and any(
        MASK in str(c.get(f) or "") for f in ("title", "summary", "note", "result")) ) for k, v in changes.items()}
    print(f"tasks to update {len(changes['tasks'])} (display title differs from the stored title: {rewritten}); "
          f"followups {len(changes['followups'])}; run summaries {len(changes['requests'])}; secrets masked {masked}")
    if not apply:
        return 0

    backup_dir = Path(os.environ.get("INKBOX_BACKUP_DIR") or (Path.home() / "blatbot" / "backups"))
    backup_dir.mkdir(parents=True, exist_ok=True)
    out = backup_dir / f"clean-text-before-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"tasks": tasks, "followups": followups, "requests": runs}, default=str))
    out.chmod(0o600)
    print("backup", out)

    with store._lock:
        for c in changes["tasks"]:
            db.execute("UPDATE tasks SET title=?, summary=?, display_title=? WHERE id=?",
                       (c["title"], c["summary"], c["display_title"], c["id"]))
        for c in changes["followups"]:
            db.execute("UPDATE followups SET note=?, result=? WHERE id=?", (c["note"], c["result"], c["id"]))
        for c in changes["requests"]:
            db.execute("UPDATE requests SET summary=? WHERE id=?", (c["summary"], c["id"]))
        db.commit()
    for c in changes["tasks"]:
        store.reindex_task(int(c["id"]))
    print("applied")
    return 0


MASK = cleantext.MASK

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
