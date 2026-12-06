"""Media helpers for the bridge.

Inbound: download attachments that arrive on webhooks (MMS/iMessage media,
email attachments) to local files so Claude can open them with the Read tool.
Outbound: turn local files into the shapes each channel's send API wants
(base64 for email, an uploaded URL for SMS/iMessage).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import aiohttp
except ImportError:  # pragma: no cover - aiohttp is a runtime dep
    aiohttp = None  # type: ignore

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def media_dir() -> Path:
    """Directory inbound attachments are saved to (created if missing)."""
    base = os.getenv("INKBOX_CLAUDE_MEDIA_DIR") or str(Path.home() / ".inkbox-claude" / "media")
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _extension_for(content_type: Optional[str], url: str) -> str:
    """Pick a file extension from the URL, falling back to the MIME type."""
    name = url.split("?", 1)[0]
    _, dot, ext = name.rpartition(".")
    if dot and 1 <= len(ext) <= 5 and ext.isalnum():
        return f".{ext.lower()}"
    if content_type:
        guessed = mimetypes.guess_extension(content_type.split(";", 1)[0].strip())
        if guessed:
            return guessed
    return ".bin"


def _item_field(item: Any, name: str) -> Any:
    # Webhook payloads are dicts; SDK objects expose the same attrs.
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


DOWNLOAD_TRIES = 3
RETRY_DELAYS = (1.0, 3.0)   # seconds before the 2nd and 3rd try


async def download_media(items: List[Any], *, prefix: str) -> List[Dict[str, Any]]:
    """Download inbound media items to local files. Each one is tried up to three times (a
    timeout, a 5xx or a write error is retried; a 4xx is not) and written atomically.

    Args:
        items (list): Media items (each carrying a ``url`` + ``content_type``, optionally a
            ``filename``), from a webhook's ``media`` list or fetched email attachments.
        prefix (str): Filename prefix (e.g. ``sms-<msgid>``) for the saved files.

    Returns:
        list[dict]: One entry per item. Downloaded: ``{"path", "content_type", "size"}``
        (plus ``filename`` when the item had one). Not downloaded:
        ``{"missed": True, "reason", "content_type", "filename"}``, never silently dropped.
    """
    if not items:
        return []
    if aiohttp is None:
        return [_missed(item, "no HTTP client installed") for item in items]
    dest = media_dir()
    safe_prefix = _UNSAFE.sub("-", prefix) or "media"
    saved: List[Dict[str, Any]] = []
    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for idx, item in enumerate(items):
            url = str(_item_field(item, "url") or "")
            content_type = _item_field(item, "content_type")
            if not url:
                saved.append(_missed(item, "the attachment came without a download link"))
                logger.error("[media] attachment %d of %s NOT saved: no download link", idx, safe_prefix)
                continue
            target = dest / f"{safe_prefix}-{idx}{_extension_for(content_type, url)}"
            reason = ""
            for attempt in range(DOWNLOAD_TRIES):
                if attempt:
                    await asyncio.sleep(RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)])
                try:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            reason = f"HTTP {resp.status}"
                            logger.warning("[media] download %s… -> HTTP %s (try %d)", url[:60], resp.status,
                                           attempt + 1)
                            if 400 <= resp.status < 500 and resp.status not in (408, 429):
                                break
                            continue
                        data = await resp.read()
                    tmp = target.with_name(target.name + ".tmp")
                    tmp.write_bytes(data)
                    os.replace(tmp, target)
                    reason = ""
                    break
                except Exception as exc:  # noqa: BLE001
                    reason = f"{type(exc).__name__}: {exc}"[:200]
                    logger.warning("[media] download failed (try %d): %s", attempt + 1, reason)
            if reason:
                logger.error("[media] attachment %d of %s NOT saved after %d tries: %s", idx, safe_prefix,
                             DOWNLOAD_TRIES, reason)
                saved.append(_missed(item, reason))
                continue
            entry = {
                "path": str(target),
                "content_type": content_type or "application/octet-stream",
                "size": _item_field(item, "size"),
            }
            if _item_field(item, "filename"):
                entry["filename"] = str(_item_field(item, "filename"))
            saved.append(entry)
    return saved


def _missed(item: Any, reason: str) -> Dict[str, Any]:
    return {"missed": True, "reason": reason, "content_type": _item_field(item, "content_type") or "",
            "filename": str(_item_field(item, "filename") or "")}


def inbound_media_note(saved: List[Dict[str, Any]]) -> str:
    """Render a note about saved attachments to append to an inbound message. An attachment
    that could not be downloaded is named too, so it is never mistaken for one that was not sent."""
    if not saved:
        return ""
    lines: List[str] = []
    got = [i for i in saved if not i.get("missed")]
    lost = [i for i in saved if i.get("missed")]
    if got:
        lines += ["", "[Attachments received — saved locally. Use the Read tool to view images/files:]"]
        for item in got:
            lines.append(f"- {item['path']} ({item['content_type']})")
    if lost:
        lines += ["", f"[{len(lost)} attachment(s) were sent but could not be downloaded; do not guess what "
                      "they contain:]"]
        for item in lost:
            lines.append(f"- {item.get('filename') or item.get('content_type') or 'attachment'}: {item.get('reason')}")
    return "\n".join(lines)


def file_to_email_attachment(path: str) -> Dict[str, str]:
    """Read a local file into the email attachment shape (base64 inline).

    Args:
        path (str): Local file path to attach.

    Returns:
        dict: ``{"filename", "content_type", "content_base64"}`` for send_email.
    """
    resolved = Path(path).expanduser()
    data = resolved.read_bytes()
    content_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    return {
        "filename": resolved.name,
        "content_type": content_type,
        "content_base64": base64.b64encode(data).decode("ascii"),
    }
