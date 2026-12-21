#!/usr/bin/env python3
"""One-off: the asks already sent on Telegram without their buttons get them, edited in place.

The owner, 2026-12-21, about a schedule's question posted in a group as plain text: "all of these should come with a
button ... backtrack and add buttons to the ones that didn't get buttons please." Since then every ask on Telegram
carries its buttons (manager.send_schedule_notice); this gives the ones sent before it theirs.

Only asks still open: a schedule's question (state proposed) and a goal's one question (goal_asked), on the newest
Telegram message that asked it, when that message never carried buttons. Nothing is sent, nothing is answered: the
message's buttons are set (editMessageReplyMarkup, its words and formatting untouched) and its stored copy is given
the same buttons, so a tap is read exactly as on a message sent today. A schedule's question whose first line the
header rule had cut (schedprop.format_proposal, fixed 2026-12-21) also gets its own first line back in the same edit. A message Telegram will not edit (deleted,
too old) is listed as not editable and left alone.

    GATE_DB_PATH=postgresql://... TELEGRAM_BOT_TOKEN=... python scripts/backfill_ask_buttons.py          # dry run
    GATE_DB_PATH=postgresql://... TELEGRAM_BOT_TOKEN=... python scripts/backfill_ask_buttons.py --apply  # edit
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, goals, schedprop
from inkbox_claude.gate.schedules import ScheduleService
from inkbox_claude.gate.store import Store

ASK_KINDS = ("approval", "proactive")


def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _newest(db: Any, needle: str, match) -> Optional[Dict[str, Any]]:
    """The newest delivered Telegram message whose meta names the ask (`match` reads the meta to be sure)."""
    rows = db.execute("SELECT id, kind, text, meta_json, sent_at, provider_message_id FROM outbox "
                      "WHERE mode='telegram' AND provider_message_id LIKE ? AND meta_json LIKE ? "
                      "ORDER BY id DESC LIMIT 20", ("tg:%", f"%{needle}%")).fetchall()
    for r in rows:
        r = dict(r)
        if r.get("kind") in ASK_KINDS and not _meta(r).get("card_piece") and match(_meta(r)):
            return r
    return None


def _where(meta: Dict[str, Any]) -> str:
    if meta.get("conversation_kind") == "group":
        return str(meta.get("group_title") or "a group")
    return "his own chat"


def _first_line(text: str) -> str:
    return telegram.visible(str(text or "").strip().split("\n", 1)[0]).strip()[:90]


def candidates(store: Store) -> List[Dict[str, Any]]:
    db = store._db
    out: List[Dict[str, Any]] = []
    for schedule in store.schedules(states=["proposed"]):
        sid = int(schedule.id)
        row = _newest(db, f'"ask_schedule_id": {sid}', lambda m, s=sid: int(m.get("ask_schedule_id") or 0) == s)
        if row is None:
            continue        # never asked on Telegram
        # A change to one he already approved asks with Change (ScheduleService._is_change); its revert note says so.
        revert = ScheduleService._edit_revert(None, schedule) or {}
        change = revert.get("state") in ("active", "paused")
        had = _meta(row).get("telegram_buttons")
        if "telegram_buttons" in _meta(row) and not had:
            continue        # its buttons were taken off on purpose (answered or replaced)
        buttons = had or schedprop.card_buttons(sid, schedprop.action_kind(schedule, change=change))
        found = {"what": "schedule question", "row": row, "buttons": buttons, "extra": {}}
        if not change:
            # A question whose first line the header rule cut ('Update for you: Set up "Send spring schedule', no
            # closing quote, no question mark) gets its own first line back, the rest of its words as they were.
            want = f'Set up "{schedule.title}"?'
            head, sep, rest = str(row.get("text") or "").partition("\n")
            if head.strip() != want:
                found["text"] = want + sep + rest
        if had and not found.get("text"):
            continue        # has its buttons and its whole first line: nothing to do
        out.append(found)
    for req_row in db.execute("SELECT id FROM requests WHERE state=?", (goals.ASKED_STATE,)).fetchall():
        req = store.get_request(int(dict(req_row)["id"]))
        if req is None or not (req.status or {}).get("goal_ask"):
            continue
        rid = int(req.id)
        row = _newest(db, f'"ask_request_id": {rid}', lambda m, r=rid: int(m.get("ask_request_id") or 0) == r)
        if row is None or "telegram_buttons" in _meta(row):
            continue
        # The answers its card offers today (manager.send_to_approver): the goal's own, then dropping the goal.
        options = [o for o in askcard.options_of(req) if str(o).casefold() != goals.DROP_GOAL.casefold()][:3]
        options += [goals.DROP_GOAL]
        out.append({"what": "goal question", "row": row, "buttons": askcard.option_rows(rid, options),
                    "extra": {"ask_options": options, "card_for": f"#{rid}"}})
    return out


def describe(c: Dict[str, Any]) -> str:
    row, meta = c["row"], _meta(c["row"])
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(row.get("sent_at") or 0)))
    labels = " / ".join(b["text"] for r in c["buttons"] for b in r)
    fixed = f" | first line becomes: {_first_line(c['text'])}" if c.get("text") else ""
    return f"{_where(meta)} | {_first_line(row.get('text'))} | sent {when} | {c['what']} | buttons: {labels}{fixed}"


async def apply(store: Store, found: List[Dict[str, Any]]) -> None:
    for c in found:
        row = c["row"]
        m = re.match(r"^tg:(-?\d+):(\d+)$", str(row.get("provider_message_id") or ""))
        if not m:
            print("NOT EDITABLE (no message id) |", describe(c))
            continue
        try:
            if c.get("text"):
                await telegram.edit_message(m.group(1), m.group(2), c["text"], buttons=c["buttons"])
            else:
                await telegram.edit_buttons(m.group(1), m.group(2), c["buttons"])
        except Exception as exc:  # noqa: BLE001 - deleted, too old, or refused: listed and left alone
            print(f"NOT EDITABLE ({str(exc)[:120]}) |", describe(c))
            continue
        meta = _meta(store.get_outbox(int(row["id"])) or row)
        meta.update(c["extra"])
        meta["telegram_buttons"] = c["buttons"]
        store.set_outbox_meta(int(row["id"]), meta)
        if c.get("text"):
            store.set_outbox_text(int(row["id"]), c["text"])
        print("EDITED |", describe(c))


def main(argv: List[str]) -> int:
    path = os.environ.get("GATE_DB_PATH") or ""
    if not path:
        print("GATE_DB_PATH is not set", file=sys.stderr)
        return 2
    store = Store(path)
    found = candidates(store)
    print(f"{len(found)} open ask(s) on Telegram without buttons")
    for c in found:
        print("WOULD EDIT |", describe(c))
    if "--apply" not in argv:
        return 0
    if not telegram.enabled():
        print("TELEGRAM_BOT_TOKEN is not set", file=sys.stderr)
        return 2
    asyncio.run(apply(store, found))
    left = candidates(store)
    print(f"{len(left)} open ask(s) on Telegram still without buttons")
    for c in left:
        print("STILL WITHOUT |", describe(c))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
