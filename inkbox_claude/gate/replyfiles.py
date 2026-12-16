"""The files a message carried, found by the message: one lookup from (chat, message id) to the stored file.

Why. A reply to a clip the assistant had sent two minutes earlier arrived as the clip's words only ("(a clip)"),
so the run that followed searched another machine for a file the server already held. Every file that passes
through here is kept somewhere already: what the assistant sends goes through the Outbox (its media paths in the
row's meta: generated_images / generated_videos / generated_files, or a proof's album), a proof's record keeps each
picture's own message id, and what anyone sends to the assistant is kept in the file store (filestore.py) or under
the inbound media folders, with its message id. This module reads those records; it keeps nothing new.

A reference is a small dict, never the file itself:

    {"kind": "clip" | "photo" | "file" | "voice note" | "audio", "name": "<original name>",
     "path": "<where it is stored on this server>", "size": <bytes>, "from": "S<outbox id>" | "M<message id>" | "",
     "message_id": "<the channel's id of the message it came with>", "item": n, "of": m}

`item`/`of` place one picture of an album; a reply to an album resolves to the item replied to, and the rest of
the album is listed beside it (`album`). The reference is metadata on the event (meta["replied_to"]["files"]),
shown to the step that reads the message and to any run as a line it can use: the stored path is a handle for
tools (send it, attach it, open it), never words for a reply to him.

The content itself is handed over only for the message being handled and the one it replies to (content_lines):
a photo as an image file the run attaches (executor.prompt_images reads "image file: <path>"), a document as its
text as read (the same reader a file sent directly goes through, the same size limit), a clip or audio by its
stored path, kind, name and size. A file too large to read is said so in one line, with its stored path.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")
AUDIO_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".caf", ".amr")
DOC_CHARS = 8000          # a document's text handed over, as for a file sent directly (chatfiles.FILE_CHARS)
READ_MAX_BYTES = 20 * 1024 * 1024


def kind_of_path(path: str, hint: str = "") -> str:
    """photo, clip, audio or file, from the stored name (a hint from the record wins when it is one of those)."""
    h = str(hint or "").strip().lower()
    if h in ("photo", "clip", "file", "audio", "voice note"):
        return h
    low = str(path or "").lower()
    if low.endswith(IMAGE_EXT):
        return "photo"
    if low.endswith(VIDEO_EXT):
        return "clip"
    if low.endswith(AUDIO_EXT):
        return "audio"
    return "file"


def _size(path: str) -> int:
    try:
        return int(os.path.getsize(path))
    except OSError:
        return 0


def _meta(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def ref(path: str, *, kind: str = "", name: str = "", src: str = "", message_id: str = "",
        item: int = 0, of: int = 0) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind_of_path(path, kind), "name": name or os.path.basename(str(path or "")),
                           "path": str(path or ""), "size": _size(str(path or "")), "from": src,
                           "message_id": str(message_id or "")}
    if of > 1:
        out.update(item=int(item), of=int(of))
    return out


# ---- what one sent row carried ----------------------------------------------------------------------------

def _picture_names(store: Any, meta: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """A proof's pictures by their place in the album (1-based): original name and message id, from its record."""
    token = str(meta.get("proof_tick") or "")
    if not token or store is None:
        return {}
    try:
        from . import proofreview
        item = proofreview._load(store, token) or {}
    except Exception:  # noqa: BLE001
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    for p in item.get("pictures") or []:
        if isinstance(p, dict) and p.get("n"):
            try:
                out[int(p["n"])] = p
            except (TypeError, ValueError):
                continue
    return out


def files_of_row(row: Dict[str, Any], store: Any = None) -> List[Dict[str, Any]]:
    """Every file one sent Outbox row carried, in order (an album's items numbered)."""
    meta = _meta(row.get("meta_json") if "meta_json" in row else row.get("_meta"))
    src = f"S{row.get('id')}" if row.get("id") is not None else ""
    mid = str(row.get("provider_message_id") or "")
    album = [a for a in meta.get("proof_album") or [] if isinstance(a, dict) and a.get("path")]
    if album:
        names = _picture_names(store, meta)
        out = []
        for n, a in enumerate(album, start=1):
            pic = names.get(n) or {}
            pid = str(pic.get("message_id") or "")
            if pid and mid.startswith("tg:") and ":" not in pid:
                pid = f"{mid.rsplit(':', 1)[0]}:{pid}"
            r = ref(str(a["path"]), kind=str(a.get("kind") or ""), name=str(pic.get("file") or ""),
                    src=src, message_id=pid or (mid if n == 1 else ""), item=n, of=len(album))
            if str(a.get("caption") or "").strip():
                r["caption"] = str(a["caption"]).strip()      # the item's own words (the album's text joins them)
            out.append(r)
        return out
    paths = ([("photo", p) for p in meta.get("generated_images") or []]
             + [("clip", p) for p in meta.get("generated_videos") or []]
             + [("", p) for p in meta.get("generated_files") or []])
    names = _picture_names(store, meta)
    single = names.get(1) if len(paths) == 1 else None
    return [ref(str(p), kind=k, name=str((single or {}).get("file") or ""), src=src, message_id=mid)
            for k, p in paths if str(p or "").strip()]


# ---- the lookup -------------------------------------------------------------------------------------------

def _num(message_id: str) -> str:
    tail = str(message_id or "").rsplit(":", 1)[-1]
    return tail if tail.isdigit() else ""


def _chat_of(message_id: str) -> str:
    """The gateway's chat key a channel message id names ("tg:<chat>:<n>" -> "tg:<chat>"), or ""."""
    m = re.match(r"^(tg:-?\d+):\d+$", str(message_id or ""))
    return m.group(1) if m else ""


def _from_proofs(store: Any, message_id: str) -> Optional[Dict[str, Any]]:
    """An album picture other than the first: its proof's record knows its own message id."""
    num, chat = _num(message_id), _chat_of(message_id)
    if not num or not hasattr(store, "get_outbox"):
        return None
    try:
        from . import proofreview
        records = proofreview.records(store) or {}
    except Exception:  # noqa: BLE001
        return None
    for item in records.values():
        if not isinstance(item, dict):
            continue
        if chat and str(item.get("chat") or "") and f"tg:{item.get('chat')}" != chat:
            continue
        for p in item.get("pictures") or []:
            if isinstance(p, dict) and str(p.get("message_id") or "") == num and p.get("outbox_id"):
                try:
                    row = store.get_outbox(int(p["outbox_id"]))
                except Exception:  # noqa: BLE001
                    row = None
                if row:
                    return {"row": dict(row), "n": int(p.get("n") or 0)}
    return None


def _from_filestore(message_id: str, chat_id: str = "") -> List[Dict[str, Any]]:
    """Files anyone sent to the assistant, kept in the file store with the message they came with."""
    num = _num(message_id) or str(message_id or "")
    if not num:
        return []
    chat = chat_id or _chat_of(message_id)
    try:
        from .. import filestore
        idx = filestore.load_index()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for stored, ent in idx.items():
        if not isinstance(ent, dict):
            continue
        if str(ent.get("message_id") or "") not in (num, str(message_id)):
            continue
        if chat and str(ent.get("chat_id") or "") not in ("", chat):
            continue
        try:
            path = filestore.file_path(stored, ent)
        except Exception:  # noqa: BLE001
            continue
        if not os.path.isfile(path):
            continue
        kind = kind_of_path(str(ent.get("original_name") or path))
        if str(ent.get("content_type") or "").startswith("image/"):
            kind = "photo"
        elif str(ent.get("content_type") or "").startswith("video/"):
            kind = "clip"
        r = ref(path, kind=kind, name=str(ent.get("original_name") or ""), message_id=message_id)
        r["stored"] = stored
        out.append(r)
    return out


def _from_message_text(text: str, message_id: str, src: str) -> List[Dict[str, Any]]:
    """Images and attachments named in a stored message's own text (Telegram's "image file: <path>", the
    attachments note of the other channels), as a file sent directly is kept."""
    from .. import chatfiles, imagememory
    paths = list(dict.fromkeys(chatfiles.image_paths(text) + imagememory.attached_files(text)))
    return [ref(p, src=src, message_id=message_id) for p in paths if os.path.isfile(p)]


def lookup(store: Any, message_id: str, *, chat_id: str = "", record_id: str = "") -> Dict[str, List[Dict[str, Any]]]:
    """The files of the message a channel knows by `message_id`: {"files": the one(s) that message carried,
    "album": the other items of its album}. Empty lists when it carried none or none is on record. Never raises."""
    out: Dict[str, List[Dict[str, Any]]] = {"files": [], "album": []}
    mid = str(message_id or "").strip()
    if not mid or store is None:
        return out
    try:
        row = store.sent_outbox_by_provider_id(mid) if hasattr(store, "sent_outbox_by_provider_id") else None
        n = 1
        if row is None:
            found = _from_proofs(store, mid)
            if found:
                row, n = found["row"], found["n"]
        if row is not None:
            files = files_of_row(row, store)
            if files and files[0].get("of"):
                hit = next((f for f in files if f.get("item") == n), files[0])
                out["files"] = [hit]
                out["album"] = [f for f in files if f is not hit]
            else:
                out["files"] = files
            if out["files"]:
                return out
        out["files"] = _from_filestore(mid, chat_id)
        if out["files"]:
            return out
        if record_id and hasattr(store, "inbound_by_source_id"):
            stored = store.inbound_by_source_id(record_id, mid)
            if stored:
                out["files"] = _from_message_text(str(stored.get("text") or ""), mid, f"M{stored.get('id')}")
    except Exception:  # noqa: BLE001 - a message without its files is still the message
        logger.warning("[replyfiles] the files of a replied-to message could not be read", exc_info=True)
    return out


def reply_id_of(meta: Dict[str, Any]) -> str:
    from . import sentcontext
    return sentcontext.reply_to_of(meta or {})


def attach(store: Any, meta: Dict[str, Any], *, chat_id: str = "", record_id: str = "") -> List[Dict[str, Any]]:
    """Put the replied-to message's file references on the event (meta["replied_to"]["files"] and ["album"]),
    once. Returns the files. Never raises; an event that is not a reply is left as it is."""
    try:
        if not isinstance(meta, dict):
            return []
        mid = reply_id_of(meta)
        if not mid or meta.get("reaction"):
            return []
        replied = meta.get("replied_to") if isinstance(meta.get("replied_to"), dict) else None
        if replied is not None and "files" in replied:
            return list(replied.get("files") or [])
        got = lookup(store, mid, chat_id=chat_id or _chat_of(mid), record_id=record_id)
        replied = dict(replied or {"id": mid})
        replied["files"] = got["files"]
        if got["album"]:
            replied["album"] = got["album"]
        meta["replied_to"] = replied
        if got["files"]:
            logger.info("[replyfiles] a reply carries %d file(s) of the message it replies to (%s)",
                        len(got["files"]), ", ".join(f["kind"] for f in got["files"]))
        return got["files"]
    except Exception:  # noqa: BLE001
        logger.warning("[replyfiles] could not attach the replied-to files", exc_info=True)
        return []


# ---- the stored roots -------------------------------------------------------------------------------------

def stored_roots() -> List[Path]:
    """Where the files the assistant holds live: what it made or sent (the generated media folder), what it was
    sent (the inbound media folders) and the file store."""
    roots: List[Path] = []
    try:
        from .imagetool import GENERATED_DIR
        roots.append(Path(GENERATED_DIR))
    except Exception:  # noqa: BLE001
        pass
    try:
        from .. import imagememory
        roots += list(imagememory.media_roots())
    except Exception:  # noqa: BLE001
        pass
    try:
        from .. import filestore
        roots.append(Path(filestore.store_dir()))
    except Exception:  # noqa: BLE001
        pass
    out = []
    for r in roots:
        try:
            out.append(r.expanduser().resolve())
        except OSError:
            continue
    return out


def is_stored(path: Any) -> bool:
    """A file the assistant itself holds (under stored_roots), that exists."""
    try:
        q = Path(str(path)).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return q.is_file() and any(r == q or r in q.parents for r in stored_roots())


# ---- how a reference is shown ----------------------------------------------------------------------------

def human_size(n: int) -> str:
    if n <= 0:
        return "size unknown"
    if n < 1024 * 1024:
        return f"{max(1, n // 1024)} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def line(f: Dict[str, Any]) -> str:
    """One reference as a line a run or the step can use: kind, name, size, where it is stored, which message."""
    where = f"item {f['item']} of {f['of']} of an album, " if f.get("of") else ""
    src = f" ({where}{f['from']})" if f.get("from") else (f" ({where.rstrip(', ')})" if where else "")
    return f"{f.get('kind') or 'file'} \"{f.get('name') or os.path.basename(str(f.get('path') or ''))}\", " \
           f"{human_size(int(f.get('size') or 0))}, stored at {f.get('path')}{src}"


_GENERATED_NAME = re.compile(r"^[0-9a-f]{24,}\.\w+$")


def short(f: Dict[str, Any]) -> str:
    """One reference as the conversation record shows it: kind, name and size; where it is stored stays with the
    reference (Record.files_of), out of the words the step reads."""
    name = str(f.get("name") or "")
    named = f' "{name}"' if name and not _GENERATED_NAME.match(name) else ""
    return f"{f.get('kind') or 'file'}{named}, {human_size(int(f.get('size') or 0))}, kept here"


def lines(files: Iterable[Dict[str, Any]], album: Iterable[Dict[str, Any]] = ()) -> List[str]:
    out = [f"its file: {line(f)}" for f in files or []]
    rest = list(album or [])
    if rest:
        out.append("the rest of its album: " + "; ".join(line(f) for f in rest))
    return out


def _doc_text(f: Dict[str, Any]) -> str:
    """A document's text as read, as a file sent directly is read: the file store's cached text first."""
    path = str(f.get("path") or "")
    try:
        from .. import filestore
        if f.get("stored"):
            cached = filestore.cached_text(str(f["stored"]))
            if cached:
                return cached
        with open(path, "rb") as fh:
            data = fh.read()
        return str(filestore.file_text(str(f.get("name") or os.path.basename(path)), data) or "")
    except Exception as exc:  # noqa: BLE001
        return f"(could not be read: {type(exc).__name__})"


def content_lines(files: Iterable[Dict[str, Any]], *, read_docs: bool = True,
                  images_in_body: bool = False) -> List[str]:
    """The files themselves, for the message being handled and the one it replies to only: a photo as the image
    file the run is given as an image, a document's text as read, a clip or audio by its stored path. A file too
    large to put in front of the model is said so in one line, with its stored path."""
    out: List[str] = []
    for f in files or []:
        path, kind, size = str(f.get("path") or ""), str(f.get("kind") or "file"), int(f.get("size") or 0)
        if not path or not os.path.isfile(path):
            out.append(f"(its {kind} is not on this server any more)")
            continue
        if kind == "photo":
            if images_in_body:
                continue                # the gateway put the picture itself in his message already
            if size > READ_MAX_BYTES:
                out.append(f"(its photo is {human_size(size)}, too large to show; it is stored at {path})")
            else:
                out.append(f"image file: {path}")
        elif kind == "file":
            if not read_docs:
                continue
            if size > READ_MAX_BYTES:
                out.append(f"(its file is {human_size(size)}, too large to read; it is stored at {path})")
                continue
            text = _doc_text(f).strip()
            if len(text) > DOC_CHARS:
                text = text[:DOC_CHARS].rstrip() + f"\n(cut at {DOC_CHARS} characters; the whole file is at {path})"
            out.append(f"[file {f.get('name') or os.path.basename(path)}, contents as read:\n{text or '(no text)'}\n]")
        else:
            out.append(f"(the {kind} itself is at {path}, {human_size(size)}: send or attach it by that path)")
    return out


def images(files: Iterable[Dict[str, Any]]) -> List[str]:
    """The photos among these files that can be shown as images."""
    return [str(f["path"]) for f in files or [] if f.get("kind") == "photo" and f.get("path")
            and os.path.isfile(str(f["path"])) and int(f.get("size") or 0) <= READ_MAX_BYTES]
