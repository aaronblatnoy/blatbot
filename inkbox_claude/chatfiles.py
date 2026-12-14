"""What a Telegram chat holds, read for a run: the files and photos sent in it, the
message a request replies to, and the chat's recent messages from everyone.

Files: photos, images, PDFs (text layer; scans through the vision model), .docx, .pptx,
.xlsx/.xls/.csv and text files. The extraction itself is the ledger's
(deploy/ledger/ledger.py: ``extract``), imported from the same repo rather than
written twice; images go to the local Ollama vision model (qwen2.5vl:7b at
127.0.0.1:11434 by default, BLATBOT_OLLAMA_URL / BLATBOT_VISION_MODEL to change).
What a file reads as becomes the text of its message, so it is stored with the chat
like any message and reaches long-term memory tagged with that chat (store.add_message
-> graphmem.record), where the per-fact privacy already applies.

Recent messages: the Bot API never delivers other bots' messages and has no history
call, so for a GROUP chat the window is read through the owner's own Telegram account
(read-only, ~/blatbot/telegram-user, a fresh subprocess per read, the same transport
gate/tgread.py uses). Only group chats are read that way: a bot DM's chat id is the
person's user id, which in the owner's account is his own private DM with them, so DMs use
only what Blatbot itself stored for that chat. Nothing here sends, edits or marks read.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

FILE_MAX_BYTES = 20 * 1024 * 1024      # the most a bot may download
FILE_CHARS = int(os.getenv("BLATBOT_FILE_CHARS") or 8000)   # per file, in a run and in memory
WINDOW_MESSAGES = 40
WINDOW_MIN_MESSAGES = 20               # always this many, however old: a follow-up hours later still has its context
WINDOW_SECONDS = 6 * 3600
# Photos and images are kept on disk so the model that answers sees the pixels, not only
# the local vision model's description (which can misname a pattern it has not seen).
MEDIA_DIR = Path(os.getenv("BLATBOT_MEDIA_DIR") or (Path.home() / "blatbot" / "media" / "telegram"))
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
IMAGE_MARK = "image file: "
_IMAGE_RE = re.compile(r"image file: (/\S+?\.(?:jpg|jpeg|png|webp|gif))", re.IGNORECASE)
DOWNLOADS_PER_WINDOW = 12              # files fetched in the background per context build (the whole window, once)
TZ = ZoneInfo("America/New_York")

_READER_PATH = Path(__file__).resolve().parents[1] / "deploy" / "ledger" / "ledger.py"
_reader: Any = None


def _file_reader() -> Any:
    """The ledger's module (the file reader), loaded once by path (it is a deploy script, not a package)."""
    global _reader
    if _reader is None:
        spec = importlib.util.spec_from_file_location("file_reader", str(_READER_PATH))
        if spec is None or spec.loader is None:
            raise RuntimeError("the file reader (deploy/ledger/ledger.py) is missing")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.OLLAMA = (os.getenv("BLATBOT_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
        mod.VISION_MODEL = os.getenv("BLATBOT_VISION_MODEL") or "qwen2.5vl:7b"
        if (os.getenv("FILES_VISION") or "local").strip().lower() != "bedrock":
            mod.BEDROCK_KEY = ""   # Blatbot's images stay on the local model, whatever the environment holds
        # FILES_VISION=bedrock (a ledger instance): images and scans go to the Bedrock vision model that
        # ledger.py reads from BEDROCK_VISION_KEY / BEDROCK_VISION_MODEL.
        _reader = mod
    return _reader


def _cap(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= FILE_CHARS:
        return text
    return text[:FILE_CHARS].rstrip() + f"\n(truncated: the file reads as {len(text)} characters; the first {FILE_CHARS} are shown)"


async def read_bytes(name: str, data: bytes) -> str:
    """The text of one file, capped. Never raises: a file that cannot be read says so."""
    if len(data) > FILE_MAX_BYTES:
        return "(too large to read)"
    try:
        text = await _file_reader().extract(name or "file", data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[files] could not read %s: %s: %s", name, type(exc).__name__, exc)
        return f"(could not be read: {type(exc).__name__})"
    return _cap(text) or "(no readable text)"


def is_image(kind: str, name: str = "") -> bool:
    return kind == "photo" or Path(name or "").suffix.lower() in IMAGE_EXTS


def save_image(chat_id: str, key: str, name: str, data: bytes, at: float = 0.0) -> str:
    """Keep an image under MEDIA_DIR/<chat>/ and return its path ("" when it cannot be
    written). The file's time is the message's time, so "recent images in this chat"
    is a directory listing that survives restarts."""
    try:
        ext = Path(name or "").suffix.lower()
        ext = ext if ext in IMAGE_EXTS else ".jpg"
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(key or "img"))[:80] or "img"
        d = MEDIA_DIR / re.sub(r"[^0-9A-Za-z_-]", "_", str(chat_id or "unknown"))
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{safe}{ext}"
        if not path.exists():
            path.write_bytes(data)
        if at:
            os.utime(path, (float(at), float(at)))
        return str(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[files] could not keep image %s: %s", name or key, exc)
        return ""


# The note the gateway appends for attachments on iMessage, SMS, email and the other Inkbox
# channels (media.inbound_media_note): "- /path (image/png)". Telegram context uses
# "image file: /path" instead; an image named either way is an image of the message.
_NOTE_LINE_RE = re.compile(r"^- (/\S+) \(([^)]*)\)\s*$", re.M)


def _inbound_media_roots() -> List[Path]:
    from . import media
    return [media.media_dir().resolve(), MEDIA_DIR.resolve()]


def _attached_in_note(text: str) -> List[str]:
    """Image files an attachments note lists, only when they sit in an inbound media
    directory: a path typed into a message by hand is not an attachment."""
    if "[Attachments received" not in (text or ""):
        return []
    roots = _inbound_media_roots()
    out: List[str] = []
    for path, ctype in _NOTE_LINE_RE.findall(text):
        if not ((ctype or "").lower().startswith("image/") or path.lower().endswith(IMAGE_EXTS)):
            continue
        if not path.lower().endswith(IMAGE_EXTS):
            continue
        try:
            real = Path(path).resolve()
        except OSError:
            continue
        if real.is_file() and any(real == r or r in real.parents for r in roots):
            out.append(path)
    return out


def image_paths(text: str) -> List[str]:
    """Image files named in a text (a message, a prompt), in order, once each, that exist:
    "image file: /path" (Telegram) and the attachments note's "- /path (image/png)"."""
    out: List[str] = []
    for p in _IMAGE_RE.findall(text or "") + _attached_in_note(text):
        if p not in out and os.path.isfile(p):
            out.append(p)
    return out


def mentions_unread_image(text: str) -> bool:
    """A photo or image is in the text but its pixels are not on disk (download failed)."""
    t = text or ""
    return ("[photo," in t or "[photo]" in t) and not image_paths(t)


def recent_images(chat_id: str, within_s: float = 900.0) -> List[str]:
    """Images kept for this chat whose message time is within `within_s`, newest first."""
    d = MEDIA_DIR / re.sub(r"[^0-9A-Za-z_-]", "_", str(chat_id or ""))
    try:
        now = time.time()
        files = [p for p in d.iterdir() if p.suffix.lower() in IMAGE_EXTS and now - p.stat().st_mtime <= within_s]
    except OSError:
        return []
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [str(p) for p in files]


def label(kind: str, name: str = "") -> str:
    if kind == "photo":
        return "photo"
    return f"file {name}" if name else "file"


def render(kind: str, name: str, read: str, path: str = "") -> str:
    """How a file appears inside a message's text. An image kept on disk carries its path
    (the run that answers attaches it as an image); the description is the local vision
    model's and is marked as such."""
    if path:
        return (f"[{label(kind, name)}, {IMAGE_MARK}{path}\n"
                f"automatic description (a small local model; can be wrong, the image itself is what counts):\n{read}\n]")
    if is_image(kind, name):
        return f"[{label(kind, name)}, the image itself could not be read; automatic description:\n{read}\n]"
    return f"[{label(kind, name)}, contents as read:\n{read}\n]"


# -- files delivered by the Bot API ----------------------------------------------------

_reads: Dict[str, "asyncio.Future[Tuple[str, str]]"] = {}
_by_time: Dict[Tuple[str, int], str] = {}   # (chat_id, unix second) -> rendered files of that message


DOWNLOAD_TRIES = 3


async def download_with_retry(file_id: str) -> bytes:
    """A Bot API file's bytes, tried up to three times (1 s, then 3 s apart)."""
    from . import telegram
    last: Optional[BaseException] = None
    for attempt in range(DOWNLOAD_TRIES):
        if attempt:
            await asyncio.sleep(1.0 if attempt == 1 else 3.0)
        try:
            return await telegram.download(file_id)
        except Exception as exc:  # noqa: BLE001
            last = exc
            logger.warning("[files] telegram download failed (try %d): %s", attempt + 1, type(exc).__name__)
    assert last is not None
    raise last


def keep_in_store(item: Dict[str, Any], chat_id: str, at: float, origin: Optional[Dict[str, Any]],
                  data: Optional[bytes], path: str = "", reason: str = "") -> Optional[str]:
    """One Telegram file into the file store (filestore.py): the kept image by its path, any other
    file's bytes under the store, or a missed record when it could not be downloaded."""
    from . import filestore
    if origin is None or not filestore.enabled():
        return None
    name = str(item.get("name") or "file")
    common = dict(channel="telegram", chat_id=f"tg:{chat_id}", chat=str(origin.get("chat") or ""),
                  sender=str(origin.get("sender") or ""), at=at or None, message_id=str(origin.get("message_id") or ""))
    try:
        if data is None:
            filestore.record_missed(original_name=name, reason=reason or "not downloaded", **common)
            return None
        ctype = str(item.get("mime_type") or "")
        if path:
            return filestore.add(path=path, original_name=name, sender_id=str(origin.get("sender_id") or ""),
                                 content_type=ctype or "image/jpeg", file_id=str(item.get("file_id") or ""), **common)
        return filestore.keep_bytes(data, original_name=name, sender_id=str(origin.get("sender_id") or ""),
                                    content_type=ctype, file_id=str(item.get("file_id") or ""), **common)
    except Exception as exc:  # noqa: BLE001
        logger.error("[files] could not keep %s from chat %s: %s", name, chat_id, exc)
        return None


async def _read_bot_file(item: Dict[str, Any], chat_id: str = "", at: float = 0.0,
                         origin: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """(text as read, kept image path or ""). With `origin` (who sent it, where), the file is also
    kept in the file store."""
    from . import filestore
    if int(item.get("size") or 0) > FILE_MAX_BYTES:
        keep_in_store(item, chat_id, at, origin, None, reason="over 20 MB, more than a bot may download")
        return "(too large to read)", ""
    try:
        data = await download_with_retry(item["file_id"])
    except Exception as exc:  # noqa: BLE001
        logger.error("[files] telegram %s NOT downloaded after %d tries: %s", item.get("kind"), DOWNLOAD_TRIES,
                     type(exc).__name__)
        keep_in_store(item, chat_id, at, origin, None, reason=f"download failed ({type(exc).__name__})")
        return f"(could not be downloaded: {type(exc).__name__})", ""
    path = ""
    if is_image(item.get("kind") or "", item.get("name") or ""):
        path = save_image(chat_id, str(item.get("file_unique_id") or item.get("file_id") or ""),
                          item.get("name") or "", data, at)
    stored = keep_in_store(item, chat_id, at, origin, data, path)
    if not path:
        read = await read_bytes(item.get("name") or "file", data)
        if stored:
            filestore.read_later(stored)       # the whole text, not the capped one
        return read, path
    # An image goes to Claude itself, so the small local model's description must never hold
    # the reply: wait a few seconds for it, then go ahead without it and let it finish in the
    # background for the stored record.
    task = asyncio.ensure_future(asyncio.wait_for(read_bytes(item.get("name") or "file", data), VISION_BG_S))
    if stored:
        task.add_done_callback(lambda t: _keep_description(t, stored))
    try:
        return await asyncio.wait_for(asyncio.shield(task), VISION_WAIT_S), path
    except asyncio.TimeoutError:
        task.add_done_callback(lambda t: _late_description(t, item, chat_id, at, path))
        return NO_DESCRIPTION, path
    except Exception as exc:  # noqa: BLE001
        return f"(could not be read: {type(exc).__name__})", path


_EXTRA_KINDS = {"voice": ("voice", ".ogg"), "audio": ("audio", ".mp3"), "video": ("video", ".mp4"),
                "video_note": ("video", ".mp4"), "animation": ("animation", ".mp4")}


def extra_media_of(msg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The files on a message that are not read for an answer (voice notes, audio, video, video
    notes, animations): kept in the file store all the same."""
    out = []
    for key, (kind, ext) in _EXTRA_KINDS.items():
        m = msg.get(key)
        if isinstance(m, dict) and m.get("file_id"):
            name = str(m.get("file_name") or f"{kind}-{msg.get('message_id') or ''}{ext}")
            out.append({"kind": kind, "file_id": m["file_id"], "file_unique_id": m.get("file_unique_id") or m["file_id"],
                        "name": name, "size": int(m.get("file_size") or 0), "mime_type": str(m.get("mime_type") or "")})
    return out


async def keep_extra_media(update: Dict[str, Any]) -> int:
    """Keep the voice notes, audio and video on one Telegram update in the file store. Never raises."""
    from . import filestore
    msg = update.get("message") or {}
    items = extra_media_of(msg)
    if not items or not filestore.enabled():
        return 0
    chat, frm = msg.get("chat") or {}, msg.get("from") or {}
    chat_id = str(chat.get("id") or "")
    who = " ".join(str(frm.get(k) or "").strip() for k in ("first_name", "last_name")).strip() or str(frm.get("username") or "")
    origin = {"sender": who, "sender_id": str(frm.get("id") or ""), "chat": str(chat.get("title") or ""),
              "message_id": str(msg.get("message_id") or "")}
    at = float(msg.get("date") or 0)
    kept = 0
    for item in items:
        if int(item.get("size") or 0) > FILE_MAX_BYTES:
            keep_in_store(item, chat_id, at, origin, None, reason="over 20 MB, more than a bot may download")
            continue
        try:
            data = await download_with_retry(item["file_id"])
        except Exception as exc:  # noqa: BLE001
            keep_in_store(item, chat_id, at, origin, None, reason=f"download failed ({type(exc).__name__})")
            continue
        if keep_in_store(item, chat_id, at, origin, data):
            kept += 1
    return kept


def _keep_description(task: "asyncio.Future[str]", stored: str) -> None:
    """An image's description, once read, is its text in the file store."""
    from . import filestore
    try:
        read = task.result()
    except BaseException:  # noqa: BLE001
        return
    if read and not read.startswith("(") and read != NO_DESCRIPTION:
        filestore.read_later(stored, read)


NO_DESCRIPTION = "(automatic description unavailable)"
VISION_WAIT_S = float(os.getenv("BLATBOT_VISION_WAIT_S") or 4)   # how long a reply waits on it
VISION_BG_S = float(os.getenv("BLATBOT_VISION_BG_S") or 90)     # how long it may keep going after


def _late_description(task: "asyncio.Future[str]", item: Dict[str, Any], chat_id: str, at: float, path: str) -> None:
    """The description that arrived after the reply went ahead: keep it for later lookups."""
    try:
        read = _cap(task.result()) or NO_DESCRIPTION
    except BaseException:  # noqa: BLE001  (timed out or failed: the placeholder stands)
        return
    rendered = render(item.get("kind") or "file", item.get("name") or "", read, path)
    key = str(item.get("file_unique_id") or item.get("file_id") or "")
    fut = asyncio.get_event_loop().create_future()
    fut.set_result((read, path))
    _reads[key] = fut
    if chat_id and at:
        _by_time[(str(chat_id), int(at))] = rendered


async def read_media(media: List[Dict[str, Any]], chat_id: str = "", at: float = 0.0,
                     origin: Optional[Dict[str, Any]] = None) -> str:
    """All files on one Bot API message, rendered. One read per file however many
    messages ask (the photo and a reply to it share the same read). With `origin`
    ({"sender", "sender_id", "chat", "message_id"}) each file is kept in the file store."""
    parts = []
    for item in media or []:
        key = str(item.get("file_unique_id") or item.get("file_id") or "")
        fut = _reads.get(key)
        if fut is None:
            fut = asyncio.ensure_future(_read_bot_file(item, chat_id, at, origin))
            _reads[key] = fut
            if len(_reads) > 500:
                for k in list(_reads)[:100]:
                    _reads.pop(k, None)
        try:
            read, path = await asyncio.shield(fut)
        except Exception as exc:  # noqa: BLE001
            read, path = f"(could not be read: {type(exc).__name__})", ""
        parts.append(render(item.get("kind") or "file", item.get("name") or "", read, path))
    return "\n".join(parts)


def remember_read(chat_id: str, date: int, rendered: str) -> None:
    if chat_id and date and rendered:
        _by_time[(str(chat_id), int(date))] = rendered
        if len(_by_time) > 2000:
            for k in list(_by_time)[:500]:
                _by_time.pop(k, None)


def when(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=TZ).strftime("%a %H:%M")
    except Exception:  # noqa: BLE001
        return "?"


def reply_block(reply: Dict[str, Any], rendered_files: str) -> str:
    """The message a request replies to, whole."""
    who = reply.get("name") or reply.get("username") or "someone"
    if reply.get("is_bot") and reply.get("username"):
        who = f"{who} (@{reply['username']}, a bot)"
    body = (reply.get("text") or "").strip()
    kind = str(reply.get("kind") or "").strip()
    lines = [f"--- THE MESSAGE THIS REPLIES TO: {who}, {when(reply.get('date') or 0)} ---"]
    if kind and kind != "text":
        # What it is, even when nothing of it can be read here (a clip with no caption is still a clip).
        lines.append(f"(a {kind}{'' if body else ' with no caption'})")
    if body:
        lines.append(body)
    if rendered_files:
        lines.append(rendered_files)
    if not body and not rendered_files and (not kind or kind == "text"):
        lines.append("(no text)")
    quote = str(reply.get("quote") or "").strip()
    if quote and quote != body:
        lines.append(f"(the part they quoted: {quote})")
    lines.append("--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---")
    return "\n".join(lines)


# -- the chat's recent messages ----------------------------------------------------------
#
# The window's text is read first, through the owner's account, with no downloads: a few seconds.
# Files are looked up in the file store (filestore.py) by chat and message id; one already kept
# is never downloaded again and its cached text is reused, across restarts. A file not kept yet is
# downloaded, stored and read by a background task; a turn waits for it at most FILES_WAIT_S in
# total and shows what is not finished as present but not yet read.

FILES_WAIT_S = float(os.getenv("BLATBOT_CONTEXT_FILES_WAIT_S") or 5)    # all files together, per turn
WINDOW_READ_S = float(os.getenv("BLATBOT_CONTEXT_READ_S") or 12)        # the account read of the text
ACCOUNT_LOCK_WAIT_S = float(os.getenv("BLATBOT_CONTEXT_LOCK_WAIT_S") or 3)
FILL_TIMEOUT_S = float(os.getenv("BLATBOT_CONTEXT_FILL_S") or 420)      # a background download run
FILL_PER_FILE_S = float(os.getenv("BLATBOT_CONTEXT_FILE_S") or 45)
GIVE_UP_S = 600.0                                                         # a failed file is not retried sooner
NOT_READ_YET = "(not read yet; being read now)"

_CONTEXT_SCRIPT = r"""
import sys, json, asyncio, os
import server

async def main():
    a = json.loads(sys.argv[1])
    c = await server.client()
    ent = await server._entity(c, a["chat"])
    since = float(a["since"])
    out = []
    keep = int(a.get("keep") or 0)
    until = float(a.get("until") or 0)
    import datetime as _dt
    start = _dt.datetime.fromtimestamp(until, tz=_dt.timezone.utc) if until else None
    async for m in c.iter_messages(ent, limit=int(a["limit"]) + 10, offset_date=start):
        ts = m.date.timestamp()
        if until and ts >= until:
            continue
        if ts < since and len(out) >= keep:
            break
        s = m.sender
        name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x) \
            or getattr(s, "title", None) or getattr(s, "username", None) or "?"
        row = {"id": m.id, "at": ts, "name": name, "is_bot": bool(getattr(s, "bot", False)),
               "username": getattr(s, "username", None) or "", "text": m.message or "", "media": ""}
        if m.media:
            row["media"] = "photo" if m.photo else ("file" if m.document else "media")
            f = getattr(m, "file", None)
            row["file_name"] = (getattr(f, "name", None) or "") if f else ""
            row["size"] = int((getattr(f, "size", 0) or 0) if f else 0)
        out.append(row)
    print(json.dumps({"messages": out}))

asyncio.run(main())
"""

_FILES_SCRIPT = r"""
import sys, json, asyncio, os
import server

async def main():
    a = json.loads(sys.argv[1])
    c = await server.client()
    ent = await server._entity(c, a["chat"])
    out = []
    for mid in a["ids"]:
        row = {"id": int(mid)}
        try:
            m = await c.get_messages(ent, ids=int(mid))
            if m is not None and m.media:
                d = os.path.join(a["dir"], str(mid))
                os.makedirs(d, exist_ok=True)
                p = await asyncio.wait_for(m.download_media(file=d + "/"), float(a["per_file"]))
                if p:
                    row["path"] = p
                else:
                    row["download_error"] = "nothing came back"
        except asyncio.TimeoutError:
            row["download_error"] = "TimeoutError"
        except Exception as e:
            row["download_error"] = type(e).__name__
        out.append(row)
    print(json.dumps({"files": out}))

asyncio.run(main())
"""

_account_lock: Optional[asyncio.Lock] = None
_filling: Dict[Tuple[str, int], "asyncio.Task[None]"] = {}   # files being fetched right now
_mem: Dict[Tuple[str, int], str] = {}                       # (chat_id, message id) -> rendered, when no file store keeps it
_gave_up: Dict[Tuple[str, int], float] = {}                 # (chat_id, message id) -> when a download last failed


def _lock() -> asyncio.Lock:
    global _account_lock
    if _account_lock is None:
        _account_lock = asyncio.Lock()
    return _account_lock


async def _run_account(script: str, args: Dict[str, Any], timeout: float, wait_lock: Optional[float]) -> Dict[str, Any]:
    """One subprocess through the owner's Telegram account. Only one runs at a time in this process
    (they share one session file); `wait_lock` bounds how long to wait for the one in front."""
    from .gate import tgread
    transport = tgread.SubprocessTransport()
    lock = _lock()
    try:
        if wait_lock is None:
            await lock.acquire()
        else:
            await asyncio.wait_for(lock.acquire(), wait_lock)
    except asyncio.TimeoutError:
        raise RuntimeError(f"the Telegram account was busy for {wait_lock:g} s (a file download is running)") from None
    try:
        return await asyncio.wait_for(transport._run(script, args, timeout=timeout), timeout + 5)
    finally:
        lock.release()


async def _account_window(chat_id: str, since: float, until: float = 0.0) -> List[Dict[str, Any]]:
    """The group's messages since `since`, newest first, through the owner's account: text and
    what each file is, no file downloaded."""
    data = await _run_account(_CONTEXT_SCRIPT, {
        "chat": int(chat_id), "since": since, "limit": WINDOW_MESSAGES,
        "keep": WINDOW_MIN_MESSAGES, "until": until}, WINDOW_READ_S, ACCOUNT_LOCK_WAIT_S)
    return list(data.get("messages") or [])


_seen_lock = threading.Lock()


def _seen_path() -> str:
    from . import filestore
    return os.path.join(filestore.store_dir(), "chat-context-seen.json")


def _load_seen() -> Dict[str, Dict[str, str]]:
    try:
        with open(_seen_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_seen(chat_id: str, message_id: Any, stored: str) -> None:
    """This account message id is kept as `stored`. The store itself keeps one entry per file
    content and chat, with the message id it first met it under (often the Bot API's, which is not
    this account's id for the same message), so the account's ids are recorded here."""
    try:
        with _seen_lock:
            data = _load_seen()
            data.setdefault(str(chat_id), {})[str(message_id)] = stored
            os.makedirs(os.path.dirname(_seen_path()), exist_ok=True)
            tmp = _seen_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, _seen_path())
    except OSError as exc:
        logger.warning("[files] could not record message %s of chat %s as kept: %s", message_id, chat_id, exc)


def _kept_files(chat_id: str) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    """account message id -> (stored name, index entry) for every file kept from this chat."""
    from . import filestore
    if not filestore.enabled():
        return {}
    key = f"tg:{chat_id}"
    idx = filestore.load_index()
    out: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for stored, ent in idx.items():
        if str(ent.get("chat_id") or "") == key and ent.get("message_id"):
            out.setdefault(str(ent["message_id"]), (stored, ent))
    for mid, stored in (_load_seen().get(str(chat_id)) or {}).items():
        if stored in idx:
            out[str(mid)] = (stored, idx[stored])
    return out


def _file_name(r: Dict[str, Any]) -> str:
    return r.get("file_name") or ("photo.jpg" if r.get("media") == "photo" else "")


def _render_row_file(chat_id: str, r: Dict[str, Any], kept: Dict[str, Tuple[str, Dict[str, Any]]]) -> str:
    """How one message's file reads now: from the store's cached text (never read twice), from this
    process's memory, or present but not read yet. "" when the message has no file."""
    from . import filestore
    media = r.get("media") or ""
    if not media:
        return ""
    mid = str(r.get("id") or "")
    name = _file_name(r)
    hit = kept.get(mid)
    if hit:
        stored, ent = hit
        text = filestore.cached_text(stored)
        path = ""
        if is_image(media, name):
            p = filestore.file_path(stored, ent)
            path = p if os.path.isfile(p) else ""
        if text is None:
            mem = _mem.get((str(chat_id), int(mid or 0)))
            if mem:
                return mem
            filestore.read_later(stored)       # it is on disk but unread: read it in the background
            return render(media, name, NOT_READ_YET, path)
        return render(media, name, _cap(text) or "(no readable text)", path)
    mem = _mem.get((str(chat_id), int(mid or 0)))
    if mem:
        return mem
    return f"[{label(media, name)}, not read yet]"


def _wanted_files(chat_id: str, rows: List[Dict[str, Any]],
                  kept: Dict[str, Tuple[str, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Files in the window to fetch now: not kept, not read this run, not already being fetched,
    not failed lately; the newest few."""
    now = time.time()
    out = []
    for r in rows:
        if r.get("media") not in ("photo", "file") or not r.get("id"):
            continue
        key = (str(chat_id), int(r["id"]))
        if str(r["id"]) in kept or key in _mem or key in _filling:
            continue
        if now - _gave_up.get(key, 0) < GIVE_UP_S or int(r.get("size") or 0) > FILE_MAX_BYTES:
            continue
        out.append(r)
    out.sort(key=lambda r: float(r.get("at") or 0), reverse=True)
    return out[:DOWNLOADS_PER_WINDOW]


async def _fill_files(chat_id: str, items: List[Dict[str, Any]], chat_title: str = "") -> None:
    """Download, keep in the store and read these files. Runs in the background; never raises."""
    ids = [int(r["id"]) for r in items]
    by_id = {int(r["id"]): r for r in items}
    tmp = tempfile.mkdtemp(prefix="blatbot-files-")
    try:
        data = await _run_account(_FILES_SCRIPT, {"chat": int(chat_id), "ids": ids, "dir": tmp,
                                                  "per_file": FILL_PER_FILE_S}, FILL_TIMEOUT_S, None)
        for row in data.get("files") or []:
            r = by_id.get(int(row.get("id") or 0))
            if r is None:
                continue
            key = (str(chat_id), int(r["id"]))
            p = row.get("path")
            try:
                raw = Path(p).read_bytes() if p else None
            except OSError:
                raw = None
            if raw is None:
                _gave_up[key] = time.time()
                logger.warning("[files] chat %s message %s not downloaded through the account: %s",
                               chat_id, r["id"], row.get("download_error") or "no file")
                continue
            await _keep_and_read(chat_id, r, raw, chat_title)
    except Exception as exc:  # noqa: BLE001
        for r in items:
            _gave_up[(str(chat_id), int(r["id"]))] = time.time()
        logger.warning("[files] background download for chat %s failed: %s", chat_id, _why(exc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for r in items:
            _filling.pop((str(chat_id), int(r["id"])), None)


async def _keep_and_read(chat_id: str, r: Dict[str, Any], raw: bytes, chat_title: str) -> None:
    from . import filestore
    media = r.get("media") or "file"
    name = _file_name(r) or "file"
    kept = save_image(chat_id, f"m{r.get('id')}", name, raw, float(r.get("at") or 0)) if is_image(media, name) else ""
    who = r.get("name") or "?"
    if r.get("is_bot") and r.get("username"):
        who = f"{who} (@{r['username']}, a bot)"
    # Files other bots post never reach a bot through the Bot API: this read is the only
    # time Blatbot sees them, so they are kept here, before they are read.
    stored = keep_in_store({"name": name}, chat_id, float(r.get("at") or 0),
                           {"sender": who, "chat": chat_title or "", "message_id": str(r.get("id") or "")}, raw, kept)
    if stored:
        _remember_seen(chat_id, r.get("id"), stored)
    cached = filestore.cached_text(stored) if stored else None
    if cached:                                   # the same content was read before: never read twice
        _mem[(str(chat_id), int(r["id"]))] = render(media, name, _cap(cached), kept)
        return
    read = await read_bytes(name, raw)
    if stored and not read.startswith("("):
        if kept:
            filestore.read_later(stored, read)
        else:
            filestore.read_later(stored)           # the whole text, not the capped one
    _mem[(str(chat_id), int(r["id"]))] = render(media, name, read, kept)
    if len(_mem) > 500:
        for k in list(_mem)[:100]:
            _mem.pop(k, None)


def _why(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else (
        "timed out" if isinstance(exc, asyncio.TimeoutError) else type(exc).__name__)


_CHANNEL_WORDS = {"telegram": "Telegram", "imessage": "iMessage", "sms": "text", "email": "email",
                  "whatsapp": "WhatsApp", "voice": "phone"}


def _store_lines(store: Any, chat_key: str, since: float, before: float, *,
                 channels: bool = False) -> List[str]:
    """`channels`: the record spans several chats (the owner's Telegram and iMessage are one
    conversation), so each line says which one it was said on."""
    lines: List[str] = []
    bot = os.getenv("TELEGRAM_BOT_NAME") or "Blatbot"
    rows = [r for r in store.history(chat_key, WINDOW_MESSAGES + 10)
            if r.get("kind") in ("inbound", "outbound")
            and not (float(r.get("created_at") or 0) and float(r.get("created_at") or 0) >= before)]
    for i, row in enumerate(rows):
        at = float(row.get("created_at") or 0)
        if at and at < since and i < len(rows) - WINDOW_MIN_MESSAGES:
            continue
        text = str(row.get("text") or "").strip()
        if text.startswith("[telegram group:"):
            head, _, rest = text.partition("]")
            who = ""
            for part in head.split("|"):
                if part.strip().startswith("from:"):
                    who = part.split(":", 1)[1].strip()
            text = f"{who}: {rest.strip()}" if who else rest.strip()
        if row.get("kind") == "outbound":
            text = f"{bot}: {text}"
        if channels and text and row.get("mode") in _CHANNEL_WORDS:
            text = f"[{_CHANNEL_WORDS[row['mode']]}] {text}"
        if text:
            lines.append(f"{when(at)} {text}" if at else text)
    return lines[-WINDOW_MESSAGES:]


async def recent_chat(chat_id: str, *, is_group: bool, store: Any, before: float = 0.0,
                      record: str = "") -> str:
    """The last ~40 messages or ~6 hours of THIS chat (whichever is smaller, but never fewer
    than the last 20 however old), oldest first,
    with names, times and files as read. Before `before` (the message being answered,
    shown separately). "" when there is nothing. The text never waits on files (see above);
    when the account cannot be read quickly, Blatbot's own record stands in at once."""
    now = time.time()
    before = before or now + 1
    since = max(now - WINDOW_SECONDS, 0)
    lines: List[str] = []
    if is_group and str(chat_id).startswith("-"):
        try:
            rows = await _account_window(chat_id, since, before)
            kept = _kept_files(chat_id)
            wanted = _wanted_files(chat_id, rows, kept)
            if wanted:
                task = asyncio.ensure_future(_fill_files(chat_id, wanted))
                for r in wanted:
                    _filling[(str(chat_id), int(r["id"]))] = task
                await asyncio.wait({task}, timeout=FILES_WAIT_S)   # not cancelled when it runs out
                kept = _kept_files(chat_id)
            else:
                waiting = {t for (c, _), t in _filling.items() if c == str(chat_id)}
                if waiting:
                    await asyncio.wait(waiting, timeout=FILES_WAIT_S)
                    kept = _kept_files(chat_id)
            for r in reversed(rows):
                at = float(r.get("at") or 0)
                if at >= before:
                    continue
                who = r.get("name") or "?"
                if r.get("is_bot") and r.get("username"):
                    who = f"{who} (@{r['username']}, bot)"
                files = _render_row_file(chat_id, r, kept) or _by_time.get((str(chat_id), int(at)), "")
                text = (r.get("text") or "").strip()
                body = "\n".join(x for x in (files, text) if x)
                lines.append(f"{when(at)} {who}: {body}")
            lines = lines[-WINDOW_MESSAGES:]
        except Exception as exc:  # noqa: BLE001
            logger.warning("[files] could not read the chat through the owner's account (%s); using Blatbot's own record",
                           _why(exc))
            lines = []
    if not lines and store is not None:
        try:
            # `record`: the owner's own chat is read from his one record, so a card or notice
            # that went to his other chat is in view here too.
            lines = _store_lines(store, record or f"tg:{chat_id}", since, before, channels=bool(record))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[files] could not read the stored chat: %s", exc)
    if not lines:
        return ""
    return ("--- RECENT MESSAGES IN THIS CHAT (everyone, people and bots, oldest first; "
            "only this chat) ---\n" + "\n".join(lines) + "\n--- END OF RECENT MESSAGES ---")
