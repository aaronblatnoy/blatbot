"""Proofs waiting on the owner, reviewed from the console's Approvals page.

The owner, 2026-12-20: "i should be able to approve from blatbot console", "if i approve on telegram the console
should be updated. if i approve on console, telegram buttons should be updated", "or disapprove or comment or
whatever", "it all needs to be logged here."

* `GET /console/api/proofs/open` (open_view): every proof still waiting on him, newest first: its caption, what it
  shows, when it was sent, its pictures (served by `GET /console/api/proofs/picture`), its buttons as the proof names
  them, and whether it has comments. `key` only tells one proof from another; it is never shown.
* `POST /console/api/proofs/review` (review): {key, verdict, words?}. The same press as the same tap on Telegram,
  through gate/proofreview.py console_review: the same guards, recorded once, into the event inbox the same way, and
  the Telegram message's buttons edited to show the outcome. Disapprove and Comment carry his words; Approve none.
* Every change to a proof (sent, reviewed, commented, lapsed) is told to the console's live updates as
  "proof.changed" (on_change), so the page follows wherever he answered.
"""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, List

from . import events

KEY_RE = re.compile(r"[0-9a-f]{8}")
EVENT = "proof.changed"
PICTURE_MAX_BYTES = 25 * 1024 * 1024
KINDS = {"photo": "photo", "clip": "clip"}


class Invalid(ValueError):
    """A request the route answers with 400 (the reason is safe to show)."""


def _clean(text: Any) -> str:
    from ..gate import cleantext
    from .workstreams import _clean as clean
    return cleantext.whole_sentences(clean(text), 400)


def _meta(store: Any, outbox_id: Any) -> Dict[str, Any]:
    import json
    if not outbox_id or not hasattr(store, "get_outbox"):
        return {}
    try:
        row = store.get_outbox(int(outbox_id)) or {}
        meta = row.get("meta_json")
        meta = meta if isinstance(meta, dict) else json.loads(meta or "{}")
    except (TypeError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _kept_of(meta: Dict[str, Any]) -> List[Dict[str, str]]:
    """The kept files one photo, clip or album message carries, in order: {"path", "kind"}."""
    album = meta.get("proof_album")
    if isinstance(album, list) and album:
        return [{"path": str(a.get("path") or ""), "kind": str(a.get("kind") or "photo")} for a in album
                if isinstance(a, dict)]
    for key, kind in (("generated_images", "photo"), ("generated_videos", "clip")):
        paths = meta.get(key)
        if isinstance(paths, list) and paths:
            return [{"path": str(paths[0] or ""), "kind": kind}]
    return []


def pictures_of(store: Any, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A proof's pictures and clips in order, each with the file the gateway kept when it was sent: a single photo or
    clip from its own message, a deliverable's from the album messages its pictures went out in. A picture that was not
    sent, or whose kept file is not known, is left out."""
    pics = [p for p in item.get("pictures") or [] if isinstance(p, dict)]
    out: List[Dict[str, Any]] = []
    if not pics:
        kept = _kept_of(_meta(store, item.get("outbox_id")))
        if kept and item.get("kind") in KINDS:
            out.append({"caption": "", "kind": KINDS[item["kind"]], "path": kept[0]["path"]})
        return out
    seen: Dict[str, int] = {}
    for p in pics:
        if p.get("failed") or not p.get("outbox_id"):
            continue
        rid = str(p["outbox_id"])
        place = seen.get(rid, 0)
        seen[rid] = place + 1
        kept = _kept_of(_meta(store, rid))
        if place < len(kept) and kept[place]["path"]:
            out.append({"caption": str(p.get("caption") or ""), "kind": kept[place]["kind"], "path": kept[place]["path"]})
    return out


def _withheld(*texts: Any) -> bool:
    from ..gate import macfiles
    return any(macfiles._PHI.search(str(t or "")) for t in texts)


def _on_approve_line(item: Dict[str, Any]) -> str:
    """What his Approve does, in the words the photo shows under its caption ("On Merge: ..."), or the box it ticks."""
    from ..gate import proofreview
    act = proofreview.on_approve(item)
    if act.get("kind") == "tick":
        return f"{proofreview.TICK}: {act.get('box') or ''}"
    if act.get("kind") == "run":
        return proofreview.caption_line(act.get("action") or "", act.get("call"), proofreview.write_label(item))
    return ""


def open_view(store: Any) -> Dict[str, Any]:
    """GET /console/api/proofs/open."""
    from ..gate import proofreview
    rows = []
    for item in proofreview.open_items(store):
        token = item["id"]
        withheld = _withheld(item.get("caption"), item.get("about"))
        pics = [] if withheld else pictures_of(store, item)
        buttons = proofreview.console_buttons(item)
        rows.append({
            "key": token,
            "title": "" if withheld else _clean(item.get("caption") or item.get("about")),
            "about": "" if withheld else _clean(item.get("about")),
            "on_approve": "" if withheld else _clean(_on_approve_line(item)),
            "at": float(item.get("at") or 0),
            "kind": str(item.get("kind") or ""),
            "pictures": [{"n": n, "kind": p["kind"], "caption": _clean(p["caption"])} for n, p in enumerate(pics)],
            "buttons": [buttons["approve"], buttons["disapprove"], buttons["comment"]],
            "labels": buttons,
            "commented": bool(item.get("comments")),
            "failed": item.get("status") == "failed",
            "withheld": withheld,
        })
    return {"proofs": rows}


def picture(store: Any, key: str, n: Any) -> Dict[str, Any]:
    """GET /console/api/proofs/picture?key=&n=: {"path", "mime"} to serve one of an open or settled proof's kept
    pictures, {"phi": True} for a proof whose words may concern patient data (never served), {} when unknown. Only a
    file inside the gateway's own kept proof folder is ever served."""
    from ..gate import imagetool, proofreview
    if not KEY_RE.fullmatch(str(key or "")):
        return {}
    try:
        n = int(n)
    except (TypeError, ValueError):
        return {}
    item = proofreview.record_of(store, key)
    if not item:
        return {}
    if _withheld(item.get("caption"), item.get("about")):
        return {"phi": True}
    pics = pictures_of(store, item)
    if not 0 <= n < len(pics):
        return {}
    root = (Path(imagetool.GENERATED_DIR) / "proof").resolve()
    try:
        real = Path(pics[n]["path"]).resolve(strict=True)
    except (OSError, RuntimeError):
        return {}
    if root not in real.parents or not real.is_file() or real.stat().st_size > PICTURE_MAX_BYTES:
        return {}
    mime = mimetypes.guess_type(str(real))[0] or ""
    if not (mime.startswith("image/") or mime.startswith("video/")):
        return {}
    return {"path": str(real), "mime": mime}


async def review(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /console/api/proofs/review: checked, then the same press as on Telegram (proofreview.console_review)."""
    from ..gate import proofreview
    key = str(payload.get("key") or "").strip().lower()
    if not KEY_RE.fullmatch(key):
        raise Invalid("key must name a proof")
    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict not in proofreview.VERDICTS:
        raise Invalid("verdict must be approve, disapprove or comment")
    raw = payload.get("words")
    if raw is not None and not isinstance(raw, str):
        raise Invalid("words must be text")
    words = " ".join(str(raw or "").split())
    if verdict == "approve" and words:
        raise Invalid("approve takes no words")
    if verdict != "approve" and not words:
        raise Invalid(f"{verdict} needs your words")
    if len(words) > proofreview.WORDS_MAX:
        raise Invalid(f"words must be at most {proofreview.WORDS_MAX} characters")
    return await proofreview.console_review(manager, key, verdict, words)


def on_change(store: Any, kind: str, key: Any) -> None:
    """Store.CHANGE_LISTENERS: a proof's record changed (sent, reviewed, commented, lapsed): the console hears which."""
    if kind != "proof":
        return
    events.publish_soon(EVENT, {"key": str(key)})


def listen() -> None:
    from ..gate.store import Store
    if on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(on_change)
