"""Final guards shared by code-written and run-written owner deliveries."""
from __future__ import annotations

import hashlib
import json
import re
import time
from difflib import SequenceMatcher

from . import replystyle

_HANDOFF = re.compile(r"\b(?:I['’]ll|I will|let me)\s+(?:confirm|check|ask|discuss|verify|clear)\b[^.!?\n]{0,100}\b(?:with\s+)?Aaron\b", re.I)
_LIMIT = re.compile(r"usage limit|apply (?:the )?credits|stuck behind.{0,30}limit", re.I)


def forbidden(text: str, quota: dict) -> bool:
    """A stranger handoff never belongs in the owner's chat; an old hold is not current."""
    return bool(_HANDOFF.search(replystyle.plain(text)) or
                re.search(r"^Done for Aaron(?: Blatnoy)?\b.*(?:Asked:|Sent to Aaron)", replystyle.plain(text), re.I | re.S) or
                (quota.get("state") == "ok" and _LIMIT.search(text)))


def recipient(target: str, mode: str, meta: dict) -> str:
    """Different internal aliases for one transport chat share the delivery window."""
    chat = (meta.get("telegram_chat_id") if mode == "telegram" else
            meta.get("conversation_id") if mode in ("imessage", "sms") else "")
    return mode + ":" + str(chat or target)


def duplicate(manager, target: str, text: str, task: str = "", token: str = "") -> bool:
    """Reserve a near-identical answer for five minutes, including concurrent sends.

    Durable, bounded per-chat history also covers gateway restarts. Different numeric facts
    always pass; brief acknowledgements and cards are not candidates.
    """
    normalized = re.sub(r"\W+", " ", replystyle.plain(text).lower()).strip()
    if len(normalized) < 50:
        return False
    key = "OWNER_DELIVERY:" + hashlib.sha256(target.encode()).hexdigest()[:20]
    now = time.time()
    try:
        records = json.loads(manager.store.settings().get(key) or "[]")
    except (ValueError, TypeError):
        records = []
    records = [r for r in records if now - r.get("at", 0) < 300]
    words = set(normalized.split())
    numbers = re.findall(r"\d+", normalized)
    for row in records:
        other = row["text"]
        if re.findall(r"\d+", other) != numbers:
            continue
        # A changed negation can reverse the meaning despite near-identical wording.
        polarity = {"not", "no", "never", "failed", "blocked", "missing", "cannot"}
        if words & polarity != set(other.split()) & polarity:
            continue
        overlap = len(words & set(other.split())) / max(1, len(words | set(other.split())))
        similarity = SequenceMatcher(None, normalized, other).ratio()
        # Near-identical answer text establishes the same task even when separate requests
        # have separate task ids. A shared task permits small wording changes.
        if similarity >= .9 or overlap >= .85 or (task and task == row.get("task") and similarity >= .78):
            return True
    records.append({"text": normalized, "task": task, "at": now, "token": token})
    manager.store.set_setting(key, json.dumps(records[-20:]))
    return False


def release(manager, target: str, token: str) -> None:
    """A confirmed transport failure must not suppress the retry."""
    key = "OWNER_DELIVERY:" + hashlib.sha256(target.encode()).hexdigest()[:20]
    try:
        rows = json.loads(manager.store.settings().get(key) or "[]")
        manager.store.set_setting(key, json.dumps([row for row in rows if row.get("token") != token]))
    except (ValueError, TypeError):
        pass


async def tap(manager, tap):
    """An offer button is a new owner request in the same chat, once, never a permission bypass."""
    from .. import telegram
    owner = str(getattr(manager, "approver_telegram_id", "") or "")
    if (not owner or str(tap.get("from_id")) != owner or tap.get("is_bot")
            or tap.get("chat_type") != "private" or str(tap.get("chat_id")) != owner):
        await telegram.answer_tap(tap["id"], "Only the owner can answer this.")
        return {"result": "refused"}
    row = manager.store.outbox_by_provider_id(f"tg:{owner}:{tap['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (ValueError, TypeError):
        meta = {}
    action = meta.get("reply_action")
    data = tap.get("data")
    key = f"OWNER_OFFER:{owner}:{tap['message_id']}"
    if not action or data not in ("offer:go", "offer:no") or not any(
            b.get("callback_data") == data for r in meta.get("telegram_buttons", []) for b in r):
        await telegram.answer_tap(tap["id"], "This action is no longer available.")
        return {"result": "unknown"}
    if manager.store.settings().get(key):
        await telegram.answer_tap(tap["id"], "Already handled.")
        return {"result": "already"}
    manager.store.set_setting(key, "1")  # before the first await: racing taps cannot execute twice
    await telegram.answer_tap(tap["id"])
    # The message keeps its own words and only loses its buttons. It used to fall back to the
    # literal "Not now." whenever the row carried no text, so tapping the action itself read as
    # a refusal (Aaron 2026-12-12: "why when i clicked capture ... it says not now?").
    label = next((str(b.get("text") or "") for r in meta.get("telegram_buttons", []) for b in r
                  if b.get("callback_data") == data), "")
    kept = str((row or {}).get("text") or meta.get("reply_rest") or "").strip()
    await telegram.edit_message(owner, tap["message_id"], kept or label or "Not now", buttons=[], html=True)
    if data == "offer:go":
        session = manager.get(f"tg:{owner}")
        await session.handle_inbound(action, "telegram", {
            "sender": f"telegram:{owner}", "telegram_user_id": owner,
            "telegram_chat_id": owner, "conversation_kind": "direct"})
    return {"result": "started" if data == "offer:go" else "dismissed"}
