"""Owner-only Telegram controls, bound to the exact message and request shown."""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import json
import re
import time

from . import stalebuttons, wording


async def _answered(manager, req, tap, choice, *, surface="telegram card", text=""):
    """A button on a held request, written to the inbox as one answer event; True when its Decide step carried it
    out (gate/cardanswer.py). The button itself carries nothing out."""
    from . import cardanswer
    origin = {"surface": surface, "chat": f"tg:{tap.get('chat_id')}", "message": str(tap.get("message_id") or ""),
              "by": f"{_OWNER_FIRST}", "account": str(tap.get("from_id") or ""), "press_id": cardanswer.tap_press_id(tap)}
    out = await cardanswer.press(manager, cardanswer.fields(req, choice=choice, option=choice, origin=origin,
                                                            text=text))
    return bool(out.get("ok"))


# The asks these buttons carry that can be posted in a group: a schedule's question (whichs, schedules._ask) and the
# "Yes to which?" choice (which / whichs, manager._ask_which). Anything else here is his own chat's.
GROUP_KINDS = ("which", "whichs")


async def tap(manager, tap):
    """A tap counts only from the verified owner (the Telegram user id Telegram stamps on the tap; the sender cannot
    set it): in his own chat with the bot, or in a group on an ask posted in that group (GROUP_KINDS). Anyone else's
    tap is refused with one short line, shown to that person alone, and changes nothing."""
    from .. import telegram
    owner = str(getattr(manager, "approver_telegram_id", "") or "")
    in_group = str(tap.get("chat_type") or "") in ("group", "supergroup")
    if (not owner or str(tap.get("from_id")) != owner or tap.get("is_bot")
            or not (in_group or (tap.get("chat_type") == "private" and str(tap.get("chat_id")) == owner))):
        await telegram.answer_tap(tap["id"], "Only the owner can answer this.")
        return {"result": "refused"}
    match = re.fullmatch(r"(follow|which|whichs|control|code):(\d+):(retry|partial|allow|yes|no|edit|stop|keep|model|update|skip|proof)",
                         tap.get("data", ""))
    # The message tapped, in the chat it was tapped in: his own chat, or the group it was posted in.
    chat = str(tap.get("chat_id")) if in_group else owner
    row = manager.store.outbox_by_provider_id(f"tg:{chat}:{tap['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (ValueError, TypeError):
        meta = {}
    data = tap.get("data")

    async def dead(answer: str, result: str, drop=None):
        """A button that can no longer do anything is answered and taken off the message too, and off its
        stored copy (it used to stay, to be tapped again and bring "Already handled" back every time).
        `drop` names the buttons that are dead when the others on the message are still good."""
        await telegram.answer_tap(tap["id"], answer)
        if row is not None:
            await stalebuttons.settle(manager, row, chat_id=chat, message_id=tap["message_id"], drop=drop,
                                      html=bool(meta.get("_reply_shaped")), force=True,
                                      fallback=str(meta.get("reply_rest") or ""))
        return {"result": result}

    if in_group and (not match or match.group(1) not in GROUP_KINDS):
        # Not an ask a group is shown (a failure's Try again, a Stop control): his own chat's, refused there as
        # before. Nothing is touched.
        await telegram.answer_tap(tap["id"], "Only the owner can answer this.")
        return {"result": "refused"}

    if match:
        _kind, _rid, _act = match.groups()
        _used = f"TELEGRAM_ACTION:{tap['chat_id']}:{tap['message_id']}" + (":" + _rid if _kind == "control" else "")
        if manager.store.settings().get(_used):
            # Taken already (by this very button, or one of its siblings): nothing more to do, and nothing to offer.
            return await dead("Already answered." if _kind == "whichs" else "Already handled.", "already",
                              _gone(_kind, _rid, data))
    if not match or not any(b.get("callback_data") == data for r in meta.get("telegram_buttons", []) for b in r):
        return await dead("This action is no longer available.", "unknown", lambda b: b.get("callback_data") == data)
    kind, rid, action = match.groups()
    req = manager.store.get_schedule(int(rid)) if kind == "whichs" else manager.store.get_request(int(rid))
    used = f"TELEGRAM_ACTION:{tap['chat_id']}:{tap['message_id']}"
    if kind == "control":
        used += ":" + rid
    if not req or manager.store.settings().get(used):
        return await dead("Already handled.", "already", _gone(kind, rid, data))
    if kind == "control":
        from . import codework
        code = (req.status or {}).get("code") or {}
        if req.state not in ("running", "approved") and not codework.busy(req.id) and code.get("state") not in ("running", "starting") and req.id not in getattr(manager.executor, "late_runs", set()):
            return await dead("Already finished.", "already", _gone(kind, rid, data))
        manager.store.set_setting(used, "1")
        if action == "stop":
            await manager.stop_request(req)
        done = True
    elif kind == "code":
        # A code change that did not reach a PR: the same change started again (codework.retry), once.
        from . import agentmodel, codework
        if action == agentmodel.BUTTON_ACTION:
            # The agent stopped on its model's usage limit: the same work on the main model (agentmodel.py).
            if not agentmodel.can_rerun(req):
                return await dead("This action is no longer available.", "stale", _gone(kind, rid, data))
            manager.store.set_setting(used, "1")
            done = await _answered(manager, req, tap, "agent_model")
        elif action == "proof":
            # Capture proof, on a merge card whose proof is missing: its own answer event; the merge card stays as
            # it is, Merge still on it (codework.capture_proof).
            if not codework.can_capture(req):
                return await dead("This action is no longer available.", "stale", lambda b: b.get("callback_data") == data)
            manager.store.set_setting(used, "1")
            done = await _answered(manager, req, tap, "code_proof")
        elif action in ("update", "skip"):
            # Under an approved merge refused for a conflict (gate/failedwrite.py): Update and merge, or Skip, each
            # its own answer event; the button carries nothing out.
            if not codework.can_update(req):
                return await dead("This action is no longer available.", "stale", _gone(kind, rid, data))
            manager.store.set_setting(used, "1")
            done = await _answered(manager, req, tap, "code_update" if action == "update" else "code_skip")
        elif action != "retry" or not codework.can_retry(req):
            return await dead("This action is no longer available.", "stale", _gone(kind, rid, data))
        else:
            manager.store.set_setting(used, "1")
            done = await _answered(manager, req, tap, "code_retry")
    elif kind == "whichs":
        # A schedule's question (its own card, or a "which one?" choice): the same as his typed yes or no on it.
        if req.state != "proposed":
            return await dead("Already answered.", "already", _gone(kind, rid, data))
        if action == "edit":
            # Edit: one short line asks what to change; his next words there change it (schedules.ask_edit). The
            # question keeps its buttons until then.
            asked = await manager.schedules.ask_edit(req.id)
            await telegram.answer_tap(tap["id"], "Editing" if asked else "No longer available.")
            return {"result": "editing" if asked else "stale"}
        manager.store.set_setting(used, "1")
        await manager.schedules.decide(req.id, action == "yes", tapped=bool(meta.get("ask_schedule_id")))
        done = True
    elif kind == "follow" and action in ("keep", "stop"):
        # Keep going / Stop here on a run that stopped early (gate/steplimit.py).
        from . import steplimit
        if not steplimit.waiting(req):
            return await dead("Already handled.", "already", _gone(kind, rid, data))
        manager.store.set_setting(used, "1")
        done = await steplimit.decide(manager, req, action)
    elif kind == "which":
        if req.state != "pending":
            return await dead("Already handled.", "already", _gone(kind, rid, data))
        manager.store.set_setting(used, "1")
        # His choice on a held request, as that request's answer event (gate/cardanswer.py): the same decision as
        # before (decide_request, source "telegram choice"), taken by its Decide step.
        done = await _answered(manager, req, tap, action, surface="telegram choice",
                               text=str(meta.get("owner_instruction", "") or ""))
    else:
        if req.state != "failed" or not wording.within_retry_window(req.updated_at, time.time()):
            return await dead("This action is no longer available.", "stale", _gone(kind, rid, data))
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
        drop = stalebuttons.is_action
        if kind == "control":
            # Keep controls for the other requests on a multi-run status card.
            def drop(b, _data=data):
                cb = str(b.get("callback_data") or "")
                return cb == _data or (cb.startswith("control:") and bool(manager.store.settings().get(
                    f"TELEGRAM_ACTION:{tap['chat_id']}:{tap['message_id']}:" + cb.split(":")[1])))
        await stalebuttons.settle(manager, row, chat_id=chat, message_id=tap["message_id"], drop=drop,
                                  html=bool(meta.get("_reply_shaped")), force=True,
                                  fallback=wording.work_name(getattr(req, "summary", "Work")))
    else:
        # The handler found nothing it could still do (the retry window passed): the button is dead.
        manager.store.clear_setting(used)
        if row is not None:
            await stalebuttons.settle(manager, row, chat_id=chat, message_id=tap["message_id"],
                                      drop=_gone(kind, rid, data), html=bool(meta.get("_reply_shaped")), force=True,
                                      fallback=wording.work_name(getattr(req, "summary", "Work")))
    return {"result": "handled" if done else "stale"}


def _gone(kind: str, rid: str, data: str):
    """The buttons a dead tap takes off: a failure's, or a "which one" question's tapped option, or one Stop
    control, each only for its own request; everything else on the message may still be used."""
    if kind == "follow":
        return lambda b: str(b.get("callback_data") or "").startswith(f"follow:{rid}:")
    return lambda b: b.get("callback_data") == data
