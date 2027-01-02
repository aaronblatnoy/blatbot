"""Final guards shared by code-written and run-written owner deliveries."""
from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, OWNER_NAME as _OWNER_NAME  # noqa: F401

import asyncio
import hashlib
import json
import re
import time
from difflib import SequenceMatcher

from . import replystyle, stalebuttons

_O = re.escape(_OWNER_FIRST)                                         # the owner's name as a pattern
_O_REST = re.escape(_OWNER_NAME[len(_OWNER_FIRST):]) if _OWNER_NAME.startswith(_OWNER_FIRST) else ""
_HANDOFF = re.compile(r"\b(?:I['’]ll|I will|let me)\s+(?:confirm|check|ask|discuss|verify|clear)\b[^.!?\n]{0,100}\b(?:with\s+)?" + _O + r"\b", re.I)
_LIMIT = re.compile(r"usage limit|apply (?:the )?credits|stuck behind.{0,30}limit", re.I)


def forbidden(text: str, quota: dict) -> bool:
    """A stranger handoff never belongs in the owner's chat; an old hold is not current."""
    return bool(_HANDOFF.search(replystyle.plain(text)) or
                re.search(r"^Done for " + _O + r"(?:" + _O_REST + r")?\b.*(?:Asked:|Sent to " + _O + r")", replystyle.plain(text), re.I | re.S) or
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
    """Execute a stored continuation under its original task, once, without chat routing."""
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
    chosen = re.fullmatch(r"offer:o(\d)", str(data or ""))
    choices = [str(c) for c in (meta.get("reply_options") or []) if str(c).strip()]
    if chosen and int(chosen.group(1)) < len(choices):
        action = choices[int(chosen.group(1))]       # his tap on a choice the reply listed

    async def dead(answer: str, result: str):
        """A button that can no longer do anything is answered and taken off the message too (it used to
        stay there, to be tapped again), and off its stored copy so More / Less cannot bring it back."""
        await telegram.answer_tap(tap["id"], answer)
        await stalebuttons.settle(manager, row, chat_id=owner, message_id=tap["message_id"], html=True, force=True,
                                  fallback=str(meta.get("reply_rest") or ""))
        return {"result": result}

    if manager.store.settings().get(key):
        return await dead("Already handled.", "already")
    if not action or not (data in ("offer:go", "offer:no") or chosen) or not any(
            b.get("callback_data") == data for r in meta.get("telegram_buttons", []) for b in r):
        return await dead("This action is no longer available.", "unknown")
    parent_id = meta.get("action_request_id") or meta.get("_request_id")
    parent = manager.store.get_request(parent_id) if parent_id else None
    task_id = manager.store.task_id_for_request(parent.id) if parent else None
    if data == "offer:go" and (not parent or not task_id or parent.state in ("rejected", "cancelled", "stopped") or not manager._asked_by_owner(parent)):
        return await dead("This action has no original request.", "unknown")
    if data == "offer:go" and meta.get("proof_capture"):
        from . import proof
        if not proof.missing(parent):
            return await dead("Proof is not ready to retry or is already delivered.", "unavailable")
    manager.store.set_setting(key, "1")  # before the first await: racing taps cannot execute twice
    await telegram.answer_tap(tap["id"])
    # The message keeps its own words and only loses its action buttons (More / Less stays while something is
    # folded). It used to fall back to the literal "Not now." whenever the row carried no text, so tapping the
    # action itself read as a refusal (2026-12-12).
    label = next((str(b.get("text") or "") for r in meta.get("telegram_buttons", []) for b in r
                  if b.get("callback_data") == data), "")
    kept = str((row or {}).get("text") or meta.get("reply_rest") or "").strip()
    await stalebuttons.settle(manager, row, chat_id=owner, message_id=tap["message_id"], html=True, force=True,
                              fallback=kept or label or "Not now")
    if chosen:
        # A choice the reply listed is his own answer, typed for him: the same chat, the same routing.
        session = manager.get(f"tg:{owner}")
        await session.handle_inbound(action, "telegram", {
            "sender": f"telegram:{owner}", "telegram_user_id": owner,
            "telegram_chat_id": owner, "conversation_kind": "direct",
            # The answer to a question is a reply to that very message, whatever was said since (gate/ownergate.py).
            **({"reply_to_message_id": str(tap["message_id"])} if meta.get("reply_question") else {})})
        return {"result": "started"}
    if data == "offer:go":
        req, created = manager.store.create_request_once(
            chat_id=parent.chat_id, sender=parent.sender, sender_name=parent.sender_name,
            mode=parent.mode, subject=parent.subject, original_message=action, summary=action,
            scopes=list(parent.scopes), prompt=(action + "\nOriginal request: " + parent.original_message +
                "\nExecute this accepted action now. No acknowledgement or progress messages; "
                "deliver only its result. Do not start unrelated work."),
            state="approved", task_id=task_id, bypass_dedupe=True, born_of=parent.id)
        manager.store.set_state(req.id, "approved", status={
            "action_parent_id": parent.id, "silent_action": True,
            "proof_capture": bool(meta.get("proof_capture"))})
        if created:
            asyncio.create_task(_run_action(manager, manager.store.get_request(req.id)),
                                name=f"offer-action-{req.id}")
    return {"result": "started" if data == "offer:go" else "dismissed"}


async def _run_action(manager, request):
    await manager.execute(request)
    if not (request.status or {}).get("proof_capture"):
        return
    from . import codework, proof
    parent = manager.store.get_request(request.status["action_parent_id"])
    # A proof retry resumes the held merge instead of stranding the original build.
    if (parent and parent.state == "pending" and not proof.missing(parent) and
            ((parent.status or {}).get("confirm") or {}).get("tool") == codework.MERGE_TOOL):
        await manager.ask_confirmation(parent, parent.status)
