"""Every file Blatbot receives, kept and indexed, on every channel it hears on.

A ledger instance keeps the files of its team chats in the ledger (teamledger.py, deploy/ledger/ledger.py:
files/, files/index.json, files/text/). This is the same store for an instance that is not a ledger
(Blatbot): iMessage, SMS/MMS, email, WhatsApp and Telegram (DMs and groups, the bot's own updates and
the files other bots post, read through the owner's account). The index has the ledger's format, one entry
per stored name:

    {"original_name", "file_id", "sha256", "size", "chat", "sender", "date"}

plus what a multi-channel store needs: "channel", "chat_id" (the gateway's chat key, the one a request
carries, so a request can be held to its own chat), "sender_id", "message_id", "content_type" and
"path" (where the original bytes are when they are not under files/ itself: an Inkbox attachment stays
in the media directory the run reads it from, a Telegram photo stays where chatfiles keeps it). The
text read from a file is kept in files/text/<stored>.txt exactly as the ledger keeps it, so the
stored-file tools (gate/ledgerfiles.py) work on either store unchanged.

Saving is never silent: a download or write that fails is logged as "[files] MISSED ..." and written to
files/missed.jsonl with the channel, chat, sender and reason; a file on disk that never got indexed (a
handler that failed half way) is picked up by sweep(), which runs at start and every few hours.

  FILE_STORE=0      turn the store off (on by default; never on in a ledger instance, which has its own)
  FILE_STORE_DIR    where index.json, text/ and kept originals live (default $INKBOX_CLAUDE_HOME/files)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".gif")
MEDIA_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".mp4", ".mov", ".mkv", ".avi",
             ".webm", ".m4v", ".caf", ".amr")
TX_DIR = ""             # no chat transcripts here; ledgerfiles reads none
SWEEP_EVERY_S = 6 * 3600

_lock = threading.RLock()
_tasks: "set[asyncio.Task[Any]]" = set()
_text_sem: Optional[asyncio.Semaphore] = None


def _flag(name: str, default: str = "") -> bool:
    return (os.getenv(name) or default).strip().lower() in {"1", "true", "yes", "on"}


def _ledger_files() -> bool:
    return _flag("TELEGRAM_LEDGER") and _flag("LEDGER_FILES")


def enabled() -> bool:
    """On for every instance that is not a ledger (the ledger keeps its own files)."""
    return _flag("FILE_STORE", "1") and not _ledger_files()


def store_dir() -> str:
    d = (os.getenv("FILE_STORE_DIR") or "").strip()
    if not d:
        d = os.path.join(os.getenv("INKBOX_CLAUDE_HOME") or os.path.expanduser("~/.inkbox-claude"), "files")
    return os.path.expanduser(d)


# The ledger module's attribute names, so gate/ledgerfiles.py reads either store the same way.
def __getattr__(name: str) -> Any:
    if name == "FILES_DIR":
        return store_dir()
    if name == "FILES_INDEX":
        return os.path.join(store_dir(), "index.json")
    raise AttributeError(name)


def index_path() -> str:
    return os.path.join(store_dir(), "index.json")


def missed_path() -> str:
    return os.path.join(store_dir(), "missed.jsonl")


def load_index() -> Dict[str, Any]:
    try:
        with open(index_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.error("[files] index unreadable (%s); treating it as empty", type(exc).__name__)
        return {}


def _write_index(idx: Dict[str, Any]) -> None:
    os.makedirs(store_dir(), exist_ok=True)
    tmp = index_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, indent=1)
    os.replace(tmp, index_path())


def text_path(stored: str) -> str:
    return os.path.join(store_dir(), "text", os.path.basename(stored) + ".txt")


def cached_text(stored: str) -> Optional[str]:
    try:
        with open(text_path(stored), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def save_text(stored: str, text: str) -> None:
    try:
        os.makedirs(os.path.dirname(text_path(stored)), exist_ok=True)
        with open(text_path(stored) + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(text_path(stored) + ".tmp", text_path(stored))
    except OSError as exc:
        logger.error("[files] text write failed for %s: %s", stored, exc)


def is_media(name: str, mime: str = "") -> bool:
    return (mime or "").startswith(("audio/", "video/")) or (name or "").lower().endswith(MEDIA_EXT)


def _reader() -> Any:
    from . import chatfiles
    return chatfiles._file_reader()


def file_text(name: str, data: bytes) -> str:
    return _reader().file_text(name, data)


async def extract(name: str, data: bytes) -> str:
    return await _reader().extract(name, data)


def file_path(stored: str, ent: Optional[Dict[str, Any]] = None) -> str:
    ent = ent if ent is not None else load_index().get(stored) or {}
    return str(ent.get("path") or os.path.join(store_dir(), stored))


def safe_name(name: str) -> str:
    n = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(name or "file")).strip("._") or "file"
    return n[:100]


def _date(at: Any) -> str:
    try:
        ts = float(at or 0) or time.time()
    except (TypeError, ValueError):
        ts = time.time()
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def plain_name(content_type: str = "", path: str = "") -> str:
    """A name for an attachment that came without one: what it is, with its extension, never the
    message id the media directory's file names carry."""
    ext = Path(path or "").suffix.lower()
    if not ext or ext == ".bin":
        ext = mimetypes.guess_extension((content_type or "").split(";", 1)[0].strip()) or ext or ""
    ct = (content_type or "").lower()
    kind = ("photo" if ct.startswith("image/") or ext in IMAGE_EXT else
            "audio" if ct.startswith("audio/") else "video" if ct.startswith("video/") else
            "document" if ext == ".pdf" else "file")
    return kind + ext


def add(*, path: str, original_name: str, channel: str, chat_id: str, chat: str = "", sender: str = "",
        sender_id: str = "", at: Any = None, message_id: str = "", content_type: str = "",
        file_id: str = "", copy_into_store: bool = False) -> Optional[str]:
    """Index one file that is on disk. Returns its stored name, or None when it could not be indexed
    (then it is recorded as missed). The same bytes from the same chat are indexed once."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        record_missed(channel=channel, chat_id=chat_id, chat=chat, sender=sender, original_name=original_name,
                      message_id=message_id, at=at, reason=f"file not on disk after download ({type(exc).__name__})")
        return None
    sha = hashlib.sha256(data).hexdigest()
    real = str(Path(path).resolve())
    with _lock:
        idx = load_index()
        for k, v in idx.items():
            if v.get("sha256") == sha and str(v.get("chat_id") or "") == str(chat_id or ""):
                if copy_into_store:
                    # A run hands off durable bytes even if the previous indexed copy was temporary.
                    _write_bytes(os.path.join(store_dir(), k), data)
                    v.pop("path", None)
                    _write_index(idx)
                # The same file again: one entry, and the other copy's path is remembered so the
                # sweep knows it is indexed.
                if v.get("path") and real != v.get("path") and real not in (v.get("also_at") or []):
                    v.setdefault("also_at", []).append(real)
                    _write_index(idx)
                return k
        try:
            ts = float(at or 0) or time.time()
        except (TypeError, ValueError):
            ts = time.time()
        stem = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + safe_name(original_name)
        stored, n = stem, 1
        while stored in idx or os.path.exists(os.path.join(store_dir(), stored)):
            n += 1
            stored = f"{stem}.{n}"
        ent: Dict[str, Any] = {"original_name": original_name, "file_id": file_id, "sha256": sha, "size": len(data),
                               "chat": chat, "sender": sender, "date": _date(ts), "channel": channel,
                               "chat_id": str(chat_id or ""), "sender_id": str(sender_id or ""),
                               "message_id": str(message_id or ""), "content_type": content_type or ""}
        if copy_into_store:
            _write_bytes(os.path.join(store_dir(), stored), data)
        else:
            ent["path"] = str(Path(path).resolve())
        idx[stored] = ent
        _write_index(idx)
    logger.info("[files] kept %s from %s chat %s (%d bytes)", stored, channel, chat_id or "?", len(data))
    return stored


def _write_bytes(target: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, target)


def keep_bytes(data: bytes, *, original_name: str, channel: str, chat_id: str, chat: str = "", sender: str = "",
               sender_id: str = "", at: Any = None, message_id: str = "", content_type: str = "",
               file_id: str = "") -> Optional[str]:
    """Keep bytes that exist only in memory (a Telegram document) under files/ and index them. A failed
    write is tried once more, then recorded as missed."""
    sha = hashlib.sha256(data).hexdigest()
    with _lock:
        for k, v in load_index().items():
            if v.get("sha256") == sha and str(v.get("chat_id") or "") == str(chat_id or ""):
                return k
    target = os.path.join(store_dir(), "originals", f"{sha[:16]}-{safe_name(original_name)}")
    for attempt in (1, 2):
        try:
            if not os.path.exists(target):
                _write_bytes(target, data)
            break
        except OSError as exc:
            if attempt == 2:
                record_missed(channel=channel, chat_id=chat_id, chat=chat, sender=sender,
                              original_name=original_name, message_id=message_id, at=at,
                              reason=f"could not be written ({type(exc).__name__}: {exc})")
                return None
            time.sleep(0.5)
    return add(path=target, original_name=original_name, channel=channel, chat_id=chat_id, chat=chat,
               sender=sender, sender_id=sender_id, at=at, message_id=message_id, content_type=content_type,
               file_id=file_id)


def link(stored: str, episode: str) -> bool:
    """Tie a kept file to the brain episode it belongs to (gate/sentbrain.py: a file the assistant sent, to the stored message
    that sent it). A file can belong to several; the same one is never listed twice. False when the file is not in the index."""
    with _lock:
        idx = load_index()
        ent = idx.get(stored)
        if ent is None:
            return False
        eps = [str(e) for e in ent.get("episodes") or []]
        if episode not in eps:
            ent["episodes"] = eps + [episode]
            _write_index(idx)
        return True


def record_missed(*, channel: str, chat_id: str, reason: str, chat: str = "", sender: str = "",
                  original_name: str = "", message_id: str = "", at: Any = None) -> None:
    """An attachment that was sent but could not be kept: logged loudly and kept on file."""
    row = {"date": _date(at), "channel": channel, "chat_id": str(chat_id or ""), "chat": chat, "sender": sender,
           "original_name": original_name, "message_id": str(message_id or ""), "reason": reason,
           "recorded_at": _date(None)}
    logger.error("[files] MISSED an attachment on %s in chat %s from %s (%s): %s", channel, chat_id or "?",
                 sender or "?", original_name or "unnamed", reason)
    try:
        os.makedirs(store_dir(), exist_ok=True)
        with _lock, open(missed_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as exc:
        logger.error("[files] could not write the missed record: %s", exc)


def missed() -> List[Dict[str, Any]]:
    try:
        with open(missed_path(), encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except OSError:
        return []


# -- inbound attachments from the Inkbox channels ------------------------------------------------

def index_received(saved: Iterable[Dict[str, Any]], *, channel: str, chat_id: str, chat: str = "",
                   sender: str = "", sender_id: str = "", at: Any = None, message_id: str = "") -> List[str]:
    """Index what media.download_media returned for one message: saved files are indexed (their text
    read in the background), missed ones recorded. Returns the stored names. Never raises."""
    out: List[str] = []
    for item in saved or []:
        try:
            if item.get("missed"):
                record_missed(channel=channel, chat_id=chat_id, chat=chat, sender=sender,
                              original_name=str(item.get("filename") or ""), message_id=message_id, at=at,
                              reason=str(item.get("reason") or "not downloaded"))
                continue
            path = str(item.get("path") or "")
            ctype = str(item.get("content_type") or "")
            name = str(item.get("filename") or "") or plain_name(ctype, path)
            stored = add(path=path, original_name=name, channel=channel, chat_id=chat_id, chat=chat, sender=sender,
                         sender_id=sender_id, at=at, message_id=message_id, content_type=ctype)
            if stored:
                out.append(stored)
                read_later(stored)
        except Exception as exc:  # noqa: BLE001
            record_missed(channel=channel, chat_id=chat_id, chat=chat, sender=sender,
                          original_name=str(item.get("filename") or item.get("path") or ""), message_id=message_id,
                          at=at, reason=f"indexing failed ({type(exc).__name__}: {exc})")
    return out


# -- text, read once ------------------------------------------------------------------------------

def read_later(stored: str, text: Optional[str] = None) -> None:
    """Keep a file's text: the text given (a description already read), else read it in the
    background, one file at a time so the vision model is never flooded. Audio and video are not
    transcribed. Without a running loop (a script) nothing is scheduled; search reads text layers
    itself and read_stored_file reads anything on demand."""
    if text and text.strip():
        save_text(stored, text.strip())
        return
    if cached_text(stored) is not None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_read_text(stored), name=f"files-text-{stored[:40]}")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _read_text(stored: str) -> None:
    global _text_sem
    if _text_sem is None:
        _text_sem = asyncio.Semaphore(1)
    ent = load_index().get(stored) or {}
    name = str(ent.get("original_name") or stored)
    if is_media(name, str(ent.get("content_type") or "")):
        return
    async with _text_sem:
        try:
            data = await asyncio.to_thread(Path(file_path(stored, ent)).read_bytes)
            text = (await asyncio.wait_for(extract(name, data), 300)).strip()
        except Exception as exc:  # noqa: BLE001
            logger.info("[files] no text read from %s yet: %s", stored, type(exc).__name__)
            return
    if text:
        save_text(stored, text)


# -- the sweep: anything on disk that never got indexed ---------------------------------------------

_MEDIA_NAME = re.compile(r"^(imsg|sms|mail|whatsapp)-(.+)-(\d+)(\.[A-Za-z0-9]+)?$")
_CHANNEL = {"imsg": "imessage", "sms": "sms", "mail": "email", "whatsapp": "whatsapp"}


def media_files() -> List[Tuple[str, str, str]]:
    """(path, channel, chat_id) for every received attachment on disk: the Inkbox media directory
    (channel from the file name's prefix, chat unknown) and the Telegram per-chat folders. Generated
    images (Blatbot's own output) are not received files and are left out."""
    from . import chatfiles, media
    out: List[Tuple[str, str, str]] = []
    try:
        base = media.media_dir()
        for p in sorted(base.iterdir()):
            if p.is_file() and not p.name.endswith(".tmp"):
                m = _MEDIA_NAME.match(p.name)
                out.append((str(p), _CHANNEL.get(m.group(1), "") if m else "", ""))
    except OSError:
        pass
    try:
        tg = chatfiles.MEDIA_DIR
        for d in sorted(tg.iterdir()):
            if d.is_dir():
                for p in sorted(d.iterdir()):
                    if p.is_file():
                        out.append((str(p), "telegram", f"tg:{d.name}"))
    except OSError:
        pass
    return out


def sweep(rows: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, int]:
    """Index every received file on disk that the index does not hold yet (by its path). `rows` maps
    a file's base name to what the message it came on says (chat_id, chat, sender, at, channel) when
    a caller knows it (scripts/backfill_stored_files.py reads that from the database). Returns
    {"indexed", "full", "partial", "already"}. Never moves or deletes a file."""
    counts = {"indexed": 0, "full": 0, "partial": 0, "already": 0}
    idx = load_index()
    known = {str(Path(str(v.get("path"))).resolve()) for v in idx.values() if v.get("path")}
    known |= {str(p) for v in idx.values() for p in (v.get("also_at") or [])}
    before = set(idx)
    for path, channel, chat_id in media_files():
        real = str(Path(path).resolve())
        if real in known:
            counts["already"] += 1
            continue
        info = (rows or {}).get(os.path.basename(path)) or {}
        ch = info.get("channel") or channel or "unknown"
        cid = info.get("chat_id") or chat_id
        ctype = mimetypes.guess_type(path)[0] or ""
        name = info.get("original_name") or (path.rsplit("/", 1)[-1] if not _MEDIA_NAME.match(os.path.basename(path))
                                              and ch != "telegram" else plain_name(ctype, path))
        try:
            at = info.get("at") or os.path.getmtime(path)
        except OSError:
            at = None
        stored = add(path=path, original_name=name, channel=ch, chat_id=cid or "", chat=info.get("chat") or "",
                     sender=info.get("sender") or "", sender_id=info.get("sender_id") or "", at=at,
                     message_id=info.get("message_id") or "", content_type=ctype)
        if not stored:
            continue
        known.add(real)
        if stored in before:
            counts["already"] += 1          # the same bytes as a file already indexed in that chat
            continue
        before.add(stored)
        if info.get("text"):
            save_text(stored, str(info["text"]))
        counts["indexed"] += 1
        counts["full" if (cid and info.get("sender")) else "partial"] += 1
        known.add(real)
    return counts


async def sweep_forever() -> None:
    while True:
        try:
            c = await asyncio.to_thread(sweep)
            if c["indexed"]:
                logger.warning("[files] sweep indexed %d received file(s) that had not been indexed", c["indexed"])
        except Exception as exc:  # noqa: BLE001
            logger.error("[files] sweep failed: %s", exc)
        await asyncio.sleep(SWEEP_EVERY_S)


def start() -> None:
    """Called once by the gateway at start."""
    if not enabled():
        return
    task = asyncio.get_running_loop().create_task(sweep_forever(), name="files-sweep")
    _tasks.add(task)
    logger.info("[files] store on at %s (%d file(s) indexed)", store_dir(), len(load_index()))
