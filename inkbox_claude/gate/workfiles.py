"""The files a file-making agent opens, handed to it before it starts.

The miss (2026-12-24). An agent was approved to correct a list from two files sent in Telegram chats. Its brief named
both files and said it had been given them; nothing had been: a launch had no way to carry a file, and the worker's
sandbox reaches nothing outside its own folder. It looked, found nothing, stopped in ten seconds as its brief told it
to, and the owner got an error.

So a launch names every file its work opens (`inputs`), in one of three forms:

* ``telegram:<chat id>:<message id>``, as telegram_read_chat prints it: fetched through the owner's own account
  (read-only) and kept in the file store, so it is fetched once;
* the stored_name of a stored file this request may see;
* the absolute path of a file this run downloaded.

`check` runs before a launch is held or started: a file that cannot be got, or a brief about files that hands none
over, sends the call back, so no card offers work that cannot be done. `gather` runs when the work starts and returns
the paths to copy into the worker's folder. The file on the message the work rests on goes along by itself.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

logger = logging.getLogger(__name__)

FIELD = "inputs"
ASKED = "inputs_asked"          # request status: a launch was sent back once for the files its brief names
GRANTED = "inputs_granted"      # request status: this run's own downloaded files, checked when the launch was made
TELEGRAM_TOOL = "mcp__host__telegram_read_chat"
STORED_TOOLS = ("mcp__host__search_stored_files", "mcp__host__read_stored_file")
FETCH_S = 120.0
SCHEMA = {
    "type": "array", "items": {"type": "string"},
    "description": "EVERY file the work opens; the agent can open nothing else. Each is telegram:<chat id>:<message id> "
                   "as telegram_read_chat prints it, the stored_name of a stored file, or the absolute path of a file "
                   "this run downloaded. [] when the work opens no file."}

_TELEGRAM_REF = re.compile(r"^telegram:(-?\d+):(\d+)$")
_ITEM_KEY = re.compile(r"^(-?\d+):(\d+)$")
_NAMED = re.compile(r"[\w][\w,.()&'+-]*\.(?:xlsx|xlsm|xls|csv|tsv|pdf|docx?|pptx?|txt|md|zip|png|jpe?g|ics|json)\b", re.I)
_ABOUT_FILES = re.compile(r"\binput files?\b|\battached\b|\battachments?\b", re.I)


def telegram_ref(chat: Any, message: Any) -> str:
    return f"telegram:{chat}:{message}"


def given(args: Dict[str, Any]) -> List[str]:
    value = (args or {}).get(FIELD)
    return [str(x).strip() for x in value if str(x or "").strip()] if isinstance(value, list) else []


def item_file(req: Any) -> str:
    """The message the work rests on, as a file reference: "" unless it is one Telegram message."""
    from . import prepare
    status = getattr(req, "status", None) or {}
    if str(status.get("feed_source") or "") not in prepare.CHAT_SOURCES:
        return ""
    item = (status.get("prepare") or {}).get("item") or {}
    m = _ITEM_KEY.match(str(item.get("key") or ""))
    return telegram_ref(m.group(1), m.group(2)) if m else ""


async def _telegram(chat: str, message: str) -> Tuple[str, bool]:
    """(path of the file on this message, whether it is not known to hold one). The path is "" when it could not be got."""
    from .. import chatfiles, filestore
    hit = chatfiles._kept_files(chat).get(message)
    if hit:
        path = filestore.file_path(*hit)
        if os.path.isfile(path):
            return path, False
    tmp = tempfile.mkdtemp(prefix="blatbot-input-")
    try:
        data = await chatfiles._run_account(chatfiles._FILES_SCRIPT, {
            "chat": int(chat), "ids": [int(message)], "dir": tmp, "per_file": FETCH_S}, FETCH_S + 15, None)
        row = next(iter(data.get("files") or []), {})
        if not row.get("path"):
            if row.get("download_error"):
                logger.warning("[work files] chat %s message %s: %s", chat, message, row["download_error"])
            return "", bool(row) and not row.get("download_error")
        source = Path(row["path"])
        stored = filestore.keep_bytes(source.read_bytes(), original_name=source.name, channel="telegram",
                                      chat_id=f"tg:{chat}", message_id=message)
        if not stored:
            return "", False
        chatfiles._remember_seen(chat, message, stored)
        path = filestore.file_path(stored, filestore.load_index().get(stored))
        return (path, False) if os.path.isfile(path) else ("", False)
    except Exception as exc:  # noqa: BLE001 - a file that cannot be got is said, never raised
        logger.warning("[work files] chat %s message %s could not be fetched: %s", chat, message, type(exc).__name__)
        return "", True         # not known to hold a file: only one the launch named is missing for it
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _stored(name: str, manager: Any, req: Any) -> str:
    """The path of a stored file this request may see (gate/ledgerfiles.py decides which), else ""."""
    from . import ledgerfiles
    try:
        lib = ledgerfiles._lib()
        stored = ledgerfiles._resolve(lib, name, manager, req)
        path = ledgerfiles._path(lib, stored, lib.load_index()[stored]) if stored else ""
        return path if path and os.path.isfile(path) else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("[work files] a stored file could not be looked up: %s", type(exc).__name__)
        return ""


async def _one(ref: str, manager: Any, req: Any, read_dirs: Iterable[str]) -> Tuple[str, bool]:
    m = _TELEGRAM_REF.match(ref)
    if m:
        return await _telegram(m.group(1), m.group(2))
    if os.path.isabs(ref):
        real = os.path.realpath(ref)
        roots = [os.path.realpath(str(r)) for r in read_dirs]
        ok = os.path.isfile(real) and any(real == r or real.startswith(r + os.sep) for r in roots)
        return (real if ok else ""), False
    return _stored(ref, manager, req), False


def name_of(ref: str) -> str:
    """A file as he is told of it: its name, never a reference or a path."""
    if _TELEGRAM_REF.match(ref):
        return "the file sent on Telegram"
    return re.sub(r"^\d{8}-\d{6}-", "", os.path.basename(ref)) or "a file"


async def gather(args: Dict[str, Any], manager: Any, req: Any, read_dirs: Iterable[str] = ()
                 ) -> Tuple[List[str], List[str]]:
    """(the paths to hand to the worker, the references that could not be got)."""
    read_dirs = [*read_dirs, *((getattr(req, "status", None) or {}).get(GRANTED) or [])]
    paths: List[str] = []
    missing: List[str] = []
    refs = list(dict.fromkeys(given(args)))
    own = item_file(req)
    for ref in [*refs, *([own] if own and own not in refs else [])]:
        path, no_file = await _one(ref, manager, req, read_dirs)
        if path:
            if path not in paths:
                paths.append(path)
        elif ref in refs or not no_file:
            missing.append(ref)
    return paths, missing


def _names_files(brief: str) -> str:
    """What in the brief says the work opens files: a file's name, or the words for one. "" when nothing does."""
    m = _NAMED.search(brief) or _ABOUT_FILES.search(brief)
    return m.group(0) if m else ""


NO_CARD = ("Never hold an agent whose files are missing: get the file, or end by saying which file is missing.")


async def check(manager: Any, req: Any, args: Dict[str, Any], allowed: Iterable[str], read_dirs: Iterable[str] = ()
                ) -> str:
    """Why this launch is sent back for its files, or "". A launch for a repo opens the repo, not files."""
    args = args or {}
    brief = str(args.get("brief") or "")
    if not brief.strip() or str(args.get("repo") or "").strip():
        return ""
    allowed = set(allowed)
    refs = given(args)
    if any(_TELEGRAM_REF.match(r) for r in refs) and TELEGRAM_TOOL not in allowed:
        return "This run may not read those Telegram chats, so it cannot hand over their files."
    if any(not _TELEGRAM_REF.match(r) and not os.path.isabs(r) for r in refs) and not allowed & set(STORED_TOOLS):
        return "This run may not open stored files, so it cannot hand them over."
    if not refs:
        said = _names_files(brief)
        status = getattr(manager.store.get_request(req.id), "status", None) or {}
        if said and not (isinstance(args.get(FIELD), list) and status.get(ASKED)):
            manager.store.put_status(req.id, ASKED, True)
            return (f"The brief speaks of files (\"{said}\") and {FIELD} hands none over; the agent can open only what "
                    f"{FIELD} lists. Make the same call again with every file it opens in {FIELD}, or {FIELD}: [] when "
                    f"it opens none. {NO_CARD}")
    _paths, missing = await gather(args, manager, req, read_dirs)
    if missing:
        return f"These files could not be opened: {', '.join(missing)}. {NO_CARD}"
    downloaded = [os.path.realpath(r) for r in refs if os.path.isabs(r)]
    if downloaded:
        # Files of this run's own, checked just now against what it may read: the work may open exactly these later.
        manager.store.put_status(req.id, GRANTED, downloaded)
    return ""
