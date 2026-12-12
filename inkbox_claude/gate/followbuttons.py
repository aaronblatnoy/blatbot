"""Owner-only Telegram controls, bound to the exact message and request shown."""
from __future__ import annotations

import json
import re
import time

from . import wording


async def tap(manager, tap):
    from .. import telegram
    owner = str(getattr(manager, "approver_telegram_id", "") or "")
    if (not owner or str(tap.get("from_id")) != owner or tap.get("is_bot")
            or tap.get("chat_type") != "private" or str(tap.get("chat_id")) != owner):
        await telegram.answer_tap(tap["id"], "Only the owner can answer this.")
        return {"result": "refused"}
    match = re.fullmatch(r"(follow|which|whichs|control):(\d+):(retry|partial|allow|yes|no|stop|keep)", tap.get("data", ""))
    row = manager.store.outbox_by_provider_id(f"tg:{owner}:{tap['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (ValueError, TypeError):
        meta = {}
    data = tap.get("data")
    if not match or not any(b.get("callback_data") == data for r in meta.get("telegram_buttons", []) for b in r):
        await telegram.answer_tap(tap["id"], "This action is no longer available.")
        return {"result": "unknown"}
    kind, rid, action = match.groups()
    req = manager.store.get_schedule(int(rid)) if kind == "whichs" else manager.store.get_request(int(rid))
    used = f"TELEGRAM_ACTION:{tap['chat_id']}:{tap['message_id']}"
    if kind == "control":
        used += ":" + rid
    if not req or manager.store.settings().get(used):
        await telegram.answer_tap(tap["id"], "Already handled.")
        return {"result": "already"}
    if kind == "control":
        from . import codework
        code = (req.status or {}).get("code") or {}
        if req.state not in ("running", "approved") and not codework.busy(req.id) and code.get("state") not in ("running", "starting") and req.id not in getattr(manager.executor, "late_runs", set()):
            await telegram.answer_tap(tap["id"], "Already finished.")
            return {"result": "already"}
        manager.store.set_setting(used, "1")
        if action == "stop":
            await manager.stop_request(req)
        done = True
    elif kind == "whichs":
        if req.state != "proposed":
            await telegram.answer_tap(tap["id"], "Already handled.")
            return {"result": "already"}
        manager.store.set_setting(used, "1")
        await manager.schedules.decide(req.id, action == "yes")
        done = True
    elif kind == "which":
        if req.state != "pending":
            await telegram.answer_tap(tap["id"], "Already handled.")
            return {"result": "already"}
        manager.store.set_setting(used, "1")
        out = await manager.decide_request(req.id, action, actor="Aaron", source="telegram choice",
                                           note=meta.get("owner_instruction", ""))
        done = bool(out.get("ok"))
    else:
        if req.state != "failed" or not wording.within_retry_window(req.updated_at, time.time()):
            await telegram.answer_tap(tap["id"], "This action is no longer available.")
            return {"result": "stale"}
        from .manager import GateSession
        session = GateSession(f"tg:{owner}", manager)
        session.mode = "telegram"
        session.reply_meta = {"sender": f"telegram:{owner}", "telegram_user_id": owner,
                              "telegram_chat_id": owner, "conversation_kind": "direct"}
        phrase = {"retry": "try again", "partial": "send what you have",
                  "allow": f"let it {wording._denied_label(req.status or {})}"}.get(action)
        if phrase is None:
            return {"result": "unknown"}
        manager.store.set_setting(used, "1")
        session.inbound_id = manager.store.add_message(session.record_id, "inbound", phrase, "telegram")
        handler = {"retry": manager._handle_try_again, "partial": manager._handle_send_what_you_have,
                   "allow": manager._handle_let_it_label}[action]
        done = await handler(session, phrase, request=req)
    await telegram.answer_tap(tap["id"], "" if done else "No longer available.")
    if done:
        saved = manager.store.get_outbox(row["id"]) or {}
        remaining = []
        if kind == "control":
            for buttons in meta.get("telegram_buttons", []):
                # Keep controls for the other requests on a multi-run status card.
                other = [b for b in buttons if b.get("callback_data") != data and
                         not (str(b.get("callback_data", "")).startswith("control:") and
                              manager.store.settings().get(
                                  f"TELEGRAM_ACTION:{tap['chat_id']}:{tap['message_id']}:" +
                                  str(b["callback_data"]).split(":")[1]))]
                if other:
                    remaining.append(other)
        await telegram.edit_message(owner, tap["message_id"], saved.get("text") or wording.work_name(getattr(req, "summary", "Work")),
                                    buttons=remaining, html=bool(meta.get("_reply_shaped")))
    else:
        manager.store.clear_setting(used)
    return {"result": "handled" if done else "stale"}
