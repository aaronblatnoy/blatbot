#!/usr/bin/env python3
"""Index the files Blatbot already received (before the file store existed) in the file store.

Every received file on disk (the Inkbox media directory and the Telegram per-chat folders; never
Blatbot's own generated images) is indexed where it is: nothing is moved, copied or deleted. A file
the live database ties to a message (its path is in that message's text) gets that message's chat,
sender, time and channel, and a Telegram photo's description already read becomes its text; any
other file is indexed with what is known (channel from its name, the file's time). Documents get
their text layer read locally (no vision model). Safe to run again: indexed files are skipped.

Usage (on the server, from ~/blatbot/app):
  set -a; . ~/blatbot/.env; set +a
  .venv/bin/python scripts/backfill_stored_files.py [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PATH_RE = re.compile(r"(/[^\s()\[\]|]*/media/(?:telegram/[^/\s]+/)?[^/\s()\[\]|]+\.[A-Za-z0-9]{1,5})")
TG_GROUP_RE = re.compile(r"\[telegram group: (.*?) \| from: (.*?) \|")
LEAD_NAME_RE = re.compile(r"^([^\[\]:\n]{1,80}): \[(?:photo|file)")
FROM_RE = re.compile(r"\bfrom=(\S+)")
GROUP_RE = re.compile(r"\bgroup='([^']*)'")
DESC_RE = re.compile(r"can be wrong, the image itself is what counts\):\s*\n(.*?)\n\]", re.S)
LABEL = {"imessage": "iMessage", "sms": "SMS", "email": "email", "whatsapp": "WhatsApp", "telegram": "Telegram"}


def _row_info(chat_id: str, mode: str, at: float, text: str, owner_name: str) -> Dict[str, Any]:
    channel = mode or ("telegram" if chat_id.startswith("tg:") else "")
    info: Dict[str, Any] = {"chat_id": chat_id, "chat": LABEL.get(channel, channel), "sender": "", "at": at,
                            "channel": channel}
    m = TG_GROUP_RE.search(text)
    if m:
        info["chat"], info["sender"] = m.group(1).strip(), m.group(2).strip()
    else:
        lead = LEAD_NAME_RE.match(text)
        if lead:
            info["sender"] = lead.group(1).strip()
        elif FROM_RE.search(text):
            info["sender"] = FROM_RE.search(text).group(1)
            g = GROUP_RE.search(text)
            info["chat"] = f"{LABEL.get(channel, channel)} group {g.group(1)}".strip() if g else \
                f"{LABEL.get(channel, channel)} group"
        elif chat_id == "owner":
            info["sender"] = owner_name
        elif re.fullmatch(r"\+?\d{7,15}|[^@\s]+@[^@\s]+", chat_id or ""):
            info["sender"] = chat_id
    if channel == "telegram" and info["chat"] == "Telegram" and not chat_id.startswith("tg:-"):
        info["chat"] = "Telegram DM"
    return info


def rows_by_file(rows: Iterable[Sequence[Any]], owner_name: str) -> Dict[str, Dict[str, Any]]:
    """File base name -> what the first inbound message that names it says. `rows` are
    (chat_id, kind, mode, created_at, text), oldest first."""
    out: Dict[str, Dict[str, Any]] = {}
    for chat_id, kind, mode, at, text in rows:
        if kind != "inbound":
            continue
        text = str(text or "")
        for path in PATH_RE.findall(text):
            base = os.path.basename(path)
            if base in out:
                continue
            info = _row_info(str(chat_id or ""), str(mode or ""), float(at or 0), text, owner_name)
            seg = text[text.find(path):]
            d = DESC_RE.search(seg)
            if d and "(automatic description unavailable)" not in d.group(1):
                info["text"] = d.group(1).strip()
            out[base] = info
    return out


def _db_rows() -> Tuple[Tuple[Any, ...], ...]:
    import psycopg
    dsn = os.environ.get("GATE_PG_URL") or ""
    if not dsn:
        raise SystemExit("GATE_PG_URL is not set (load ~/blatbot/.env first)")
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT chat_id, kind, mode, created_at, text FROM messages "
                    "WHERE text LIKE '%%/media/%%' ORDER BY id")
        return tuple(cur.fetchall())


def main(argv: Optional[Sequence[str]] = None) -> int:
    from inkbox_claude import filestore
    from inkbox_claude.instance import OWNER_NAME
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print what would be indexed, write nothing")
    args = ap.parse_args(argv)
    if not filestore.enabled():
        print("the file store is off in this instance (FILE_STORE=0 or a ledger instance)")
        return 1
    rows = rows_by_file(_db_rows(), OWNER_NAME)
    files = filestore.media_files()
    if args.dry_run:
        tied = sum(1 for p, _, _ in files if os.path.basename(p) in rows)
        print(f"{len(files)} received file(s) on disk; {tied} tied to a message in the database")
        return 0
    counts = filestore.sweep(rows)
    texts = 0
    for stored, ent in filestore.load_index().items():
        name = str(ent.get("original_name") or stored)
        if filestore.cached_text(stored) is not None or name.lower().endswith(filestore.IMAGE_EXT) \
                or filestore.is_media(name, str(ent.get("content_type") or "")):
            continue
        try:
            with open(filestore.file_path(stored, ent), "rb") as f:
                text = (filestore.file_text(name, f.read()) or "").strip()
        except Exception:  # noqa: BLE001
            text = ""
        if text:
            filestore.save_text(stored, text)
            texts += 1
    print(f"indexed {counts['indexed']} (full details {counts['full']}, partial {counts['partial']}); "
          f"already indexed {counts['already']}; document text read for {texts}; "
          f"index now holds {len(filestore.load_index())} file(s) at {filestore.store_dir()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
