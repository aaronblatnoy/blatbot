"""Set a Telegram group's photo: through the owner's own account, or through the bot when the bot is
an admin of that group with the right to change its info.

The owner (2026-12-14) asked the assistant to make a logo a group's photo. It answered that its Telegram
access could not do that and told him the steps to do it in the app. Both were wrong: his own account
(the Telethon user session in the telegram-user folder, the same one tgread.py and tgsend.py use) sets a
basic group's photo with messages.EditChatPhotoRequest and a supergroup's or channel's with
channels.EditPhotoRequest when he is an admin there, and the Bot API's setChatPhoto does it for a group
where the bot is an admin with can_change_info.

The image: a file people sent the assistant (a stored_name from search_stored_files), an image file a
run already has on this machine (an absolute path, such as a Drive file a Drive tool downloaded or a
screenshot), or an http(s) link to the image (the download link a Drive tool gives). Only a JPEG or PNG
image up to 10 MB is taken; anything else is refused before Telegram sees it.

When it runs (permhook.decide calls decide() below; the tool itself also refuses anyone but the owner):
a group's photo is a visible change every member sees, so it is held for the owner's yes like any other
write that others see, unless his own request, in his own words, named both the group and the image.
Proactive and background work (schedules, timers, goals, prepared items) never counts as naming them.

Nothing here reads or copies the session file: the subprocess imports the telegram-user server module
and uses its own client() exactly as the reader does.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST  # noqa: F401

import difflib
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

TOOL = "mcp__host__telegram_set_group_photo"
MAX_BYTES = 10 * 1024 * 1024
# A stored file counts as sent with the request when it arrived in the same chat this long before it.
SENT_WITH_REQUEST_S = 15 * 60

DESCRIPTION = (
    "SET A TELEGRAM GROUP'S PHOTO (its profile picture) from an image: through the owner's own Telegram account "
    "when he is an admin of the group, or through the bot when the bot is an admin there with the right to change "
    "the group's info. Give the group's exact title as the chat list shows it (or its id from "
    "telegram_find_chats), and the image: a stored_name from search_stored_files, an absolute path to an image "
    "file this run already has (a Drive file a Drive tool downloaded, a screenshot), or an http(s) link to the "
    "image (the download link a Drive tool gives). JPEG or PNG only, up to 10 MB. Everyone in the group sees the "
    "change, so it waits for the owner's yes unless his own request named the group and the image.")
SCHEMA = {"type": "object", "required": ["chat", "image"], "properties": {
    "chat": {"type": "string", "description": "the group's exact title, or its id from telegram_find_chats"},
    "image": {"type": "string", "description": "a stored_name from search_stored_files, an absolute path to an "
                                               "image file, or an http(s) link to the image"},
    "via": {"type": "string", "enum": ["auto", "owner", "bot"],
            "description": "auto (default): the owner's account, then the bot; owner or bot to use only that one"}},
    "additionalProperties": False}
PURPOSE = ("SET A TELEGRAM GROUP'S PHOTO from an image (a stored file, a downloaded Drive file, a link): through the "
           "owner's account or the bot, whichever is an admin there. Use it instead of telling anyone how to do it.")
REFUSAL = "Only the owner can change a Telegram group's photo through this assistant. Nothing was changed."


# ---------------------------------------------------------------------------------------------
# When it may run without a card
# ---------------------------------------------------------------------------------------------

_GENERIC_NAMES = {"photo", "image", "img", "picture", "pic", "file", "logo", "download", "screenshot", "untitled",
                  "unnamed", "document", "attachment"}


def _norm(text: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def mentions(words: Any, name: Any, *, ratio: float = 0.85) -> bool:
    """Whether a name appears in someone's words, allowing a small typo ("Spirng" for "Spring"): the name
    itself, or a run of as many words that reads the same to within `ratio`."""
    w, n = _norm(words), _norm(name)
    if not w or not n or len(n) < 3:
        return False
    if re.search(r"(?:^| )" + re.escape(n) + r"(?: |$)", w):
        return True
    toks, size = w.split(), len(n.split())
    for i in range(0, max(1, len(toks) - size + 1)):
        window = " ".join(toks[i:i + size])
        if window and difflib.SequenceMatcher(None, window, n).ratio() >= ratio:
            return True
    return False


def _is_chat_id(value: str) -> bool:
    return bool(re.fullmatch(r"-?\d{5,}", str(value or "").strip()))


def _owner_words(req: Any) -> Tuple[str, str]:
    """(the group the request was asked in, his words without the routing note)."""
    from . import ownertext
    group, _who, rest = ownertext.split_group_tag(getattr(req, "original_message", "") or "")
    return group, rest


def _request_chat(manager: Any, req: Any) -> str:
    try:
        from .ledgerfiles import _request_chat as chat_of
        return str(chat_of(manager, req) or "")
    except Exception:  # noqa: BLE001
        return ""


def _proactive(req: Any) -> bool:
    from . import permhook
    return permhook.proactive(req)


def group_named(manager: Any, req: Any, chat: str) -> bool:
    """His request names the group: its title is in his words, or he asked in that very group."""
    chat = str(chat or "").strip()
    if not chat:
        return False
    group, words = _owner_words(req)
    if _is_chat_id(chat):
        return chat == _request_chat(manager, req)
    return mentions(words, chat) or (bool(group) and _norm(group) == _norm(chat))


def _image_names(image: str) -> list:
    """The names an image goes by, for matching against his words: a stored file's original name, a path's
    or a link's file name, a Drive file id. Generic names ("photo.jpg") name nothing."""
    image = str(image or "").strip()
    out = []
    stored = _stored(image)
    if stored is not None:
        out.append(os.path.splitext(str(stored[1].get("original_name") or ""))[0])
    tail = image.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    out.append(os.path.splitext(tail)[0])
    m = re.search(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{20,})", image)
    if m:
        out.append(m.group(1))
    return [n for n in dict.fromkeys(out) if n and _norm(n) not in _GENERIC_NAMES and len(_norm(n)) >= 3]


def _sent_with_request(manager: Any, req: Any, image: str) -> bool:
    """The image is a file that arrived in the request's own chat shortly before he asked."""
    stored = _stored(image)
    if stored is None:
        return False
    name, ent = stored
    chat = _request_chat(manager, req)
    if not chat or str(ent.get("chat_id") or "") != chat:
        return False
    try:
        at = datetime.strptime(name[:15], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return False
    asked = float(getattr(req, "created_at", 0) or 0)
    return bool(asked) and -60 <= asked - at <= SENT_WITH_REQUEST_S


def image_named(manager: Any, req: Any, image: str) -> bool:
    _group, words = _owner_words(req)
    if any(mentions(words, n, ratio=0.9) for n in _image_names(image)):
        return True
    return _sent_with_request(manager, req, image)


def named_by_owner(manager: Any, req: Any, args: Dict[str, Any], *, from_owner: bool) -> bool:
    """The owner's own request, asked just now (not a schedule, timer, goal or prepared item), named both the
    group and the image in his own words."""
    from . import permhook
    if req is None or _proactive(req):
        return False
    try:
        if not permhook.owner_task(req, manager, from_owner):
            return False
    except Exception:  # noqa: BLE001 - who asked unknown: held
        return False
    args = args or {}
    return group_named(manager, req, str(args.get("chat") or "")) and image_named(manager, req, str(args.get("image") or ""))


def hold_reason(args: Dict[str, Any]) -> str:
    chat = str((args or {}).get("chat") or "").strip()
    where = "a Telegram group" if not chat or _is_chat_id(chat) else chat
    return f"Ask {_OWNER_FIRST} before changing the photo of {where}: everyone in it sees the change."


def decide(req: Any, args: Dict[str, Any], *, manager: Any, from_owner: bool) -> Tuple[str, str, str]:
    """permhook's decision for this tool once it is in the run's scope: runs at once only for his own request
    that named the group and the image; otherwise it waits for his yes on its card."""
    if named_by_owner(manager, req, args, from_owner=from_owner):
        return "allow", "", ""
    return "defer", hold_reason(args), "destructive"


# ---------------------------------------------------------------------------------------------
# The image
# ---------------------------------------------------------------------------------------------

def _stored(image: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(stored name, index entry) when the image names a file in the assistant's file store."""
    image = str(image or "").strip()
    if not image or "/" in image:
        return None
    try:
        from .ledgerfiles import _lib, _resolve
        mod = _lib()
        name = _resolve(mod, image)
        if not name:
            return None
        return name, dict(mod.load_index().get(name) or {})
    except Exception:  # noqa: BLE001
        return None


def image_kind(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return ""


async def _download(url: str) -> bytes:
    import httpx
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        async with client.stream("GET", url) as r:
            if r.status_code >= 400:
                raise ValueError(f"the link answered {r.status_code}")
            out = bytearray()
            async for chunk in r.aiter_bytes():
                out += chunk
                if len(out) > MAX_BYTES:
                    raise ValueError("the image is larger than 10 MB")
            return bytes(out)


async def load_image(image: str) -> Tuple[bytes, str]:
    """The image's bytes and a short name for it. Raises ValueError with a plain reason."""
    image = str(image or "").strip()
    if not image:
        raise ValueError("no image was given")
    if re.match(r"^https?://", image, re.I):
        data, label = await _download(image), "the linked image"
    elif os.path.isabs(image):
        if not os.path.isfile(image):
            raise ValueError("there is no file at that path")
        if os.path.getsize(image) > MAX_BYTES:
            raise ValueError("the image is larger than 10 MB")
        with open(image, "rb") as f:
            data = f.read()
        label = os.path.basename(image)
    else:
        stored = _stored(image)
        if stored is None:
            raise ValueError("no stored file by that name; use the stored_name search_stored_files printed")
        name, ent = stored
        from .ledgerfiles import _lib, _path
        path = _path(_lib(), name, ent)
        if not os.path.isfile(path):
            raise ValueError("the stored original is no longer on disk")
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError("the image is larger than 10 MB")
        with open(path, "rb") as f:
            data = f.read()
        label = str(ent.get("original_name") or name)
    if len(data) > MAX_BYTES:
        raise ValueError("the image is larger than 10 MB")
    if not image_kind(data):
        raise ValueError("it is not a JPEG or PNG image")
    return data, label


# ---------------------------------------------------------------------------------------------
# Setting it: the owner's account, then the bot
# ---------------------------------------------------------------------------------------------

_OWNER_SCRIPT = r'''
import sys, json, asyncio
import server
from telethon import functions, types as tl, utils, errors

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    try:
        ent = await server._entity(c, args["chat"])
    except Exception as exc:
        print(json.dumps({"error": "no chat matches that name or id", "missing": True}))
        return
    peer_id = utils.get_peer_id(ent)
    full = await c.get_entity(ent)
    title = getattr(full, "title", "") or ""
    out = {"chat_id": peer_id, "title": title}
    if isinstance(ent, tl.InputPeerUser) or not title:
        print(json.dumps({**out, "error": "that is a person, not a group", "not_group": True}))
        return
    try:
        photo = tl.InputChatUploadedPhoto(file=await c.upload_file(args["path"]))
        if isinstance(ent, tl.InputPeerChat):
            await c(functions.messages.EditChatPhotoRequest(chat_id=ent.chat_id, photo=photo))
        else:
            await c(functions.channels.EditPhotoRequest(channel=ent, photo=photo))
    except (errors.ChatAdminRequiredError, errors.ChatWriteForbiddenError, errors.RightForbiddenError) as exc:
        print(json.dumps({**out, "error": "the account is not an admin there", "admin": True}))
        return
    except errors.ChatNotModifiedError:
        print(json.dumps({**out, "ok": True, "same": True}))
        return
    except Exception as exc:
        print(json.dumps({**out, "error": type(exc).__name__}))
        return
    print(json.dumps({**out, "ok": True}))

asyncio.run(main())
'''


async def _via_owner(chat: str, path: str) -> Dict[str, Any]:
    from . import tgread
    transport = tgread._get_transport()
    if not isinstance(transport, tgread.SubprocessTransport):
        run = getattr(transport, "set_photo", None)
        if callable(run):            # a test's stand-in
            return dict(await run(chat, path))
        return {"error": "the owner's Telegram account is not set up here", "unavailable": True}
    try:
        return dict(await transport._run(_OWNER_SCRIPT, {"chat": chat, "path": path}, timeout=90))
    except tgread.ReaderError as exc:
        return {"error": str(exc), "unavailable": True}


async def _bot_can_change(chat_id: str) -> Tuple[bool, str]:
    from .. import telegram
    if not telegram.enabled():
        return False, "the bot is not set up here"
    try:
        me = await telegram.get_me()
        member = await telegram._call("getChatMember", {"chat_id": chat_id, "user_id": int(me.get("id") or 0)})
    except Exception as exc:  # noqa: BLE001
        return False, f"the bot is not in that group ({type(exc).__name__})"
    status = str(member.get("status") or "")
    if status == "creator" or (status == "administrator" and member.get("can_change_info")):
        return True, ""
    if status == "administrator":
        return False, "the bot is an admin there without the right to change the group's info"
    return False, "the bot is not an admin there"


async def _via_bot(chat_id: str, data: bytes, kind: str) -> Dict[str, Any]:
    from .. import telegram
    ok, why = await _bot_can_change(chat_id)
    if not ok:
        return {"error": why}
    if telegram._intercept("setChatPhoto", {"chat_id": str(chat_id), "bytes": len(data)}) is not None:
        return {"ok": True, "shadow": True}
    import httpx
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(f"{telegram.API}/bot{telegram.token()}/setChatPhoto", data={"chat_id": str(chat_id)},
                              files={"photo": (f"photo.{kind}", data)})
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400 or not body.get("ok"):
        # The URL carries the bot token: only Telegram's own description is kept.
        return {"error": f"Telegram refused it ({str(body.get('description') or r.status_code)[:160]})"}
    return {"ok": True}


async def set_group_photo(args: Dict[str, Any], *, allowed: bool) -> str:
    """Do it. `allowed` is the owner's own request or his yes on its card; anyone else is refused."""
    if not allowed:
        return REFUSAL
    args = args or {}
    chat = str(args.get("chat") or "").strip()
    via = str(args.get("via") or "auto").strip().lower()
    if not chat:
        return "ERROR: name the group (its exact title or its id)."
    try:
        data, label = await load_image(str(args.get("image") or ""))
    except ValueError as exc:
        return f"ERROR: the image could not be used: {exc}. Nothing was changed."
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: the image could not be fetched ({type(exc).__name__}). Nothing was changed."
    kind = image_kind(data)
    fd, path = tempfile.mkstemp(prefix="group-photo-", suffix="." + kind)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        tried = []
        owner: Dict[str, Any] = {}
        if via in ("auto", "owner"):
            owner = await _via_owner(chat, path)
            if owner.get("ok"):
                logger.info("[tgphoto] group photo set through the owner's account")
                return f"Done: {owner.get('title') or chat} now has {label} as its photo (set from your account)."
            if owner.get("missing") or owner.get("not_group"):
                return f"ERROR: {owner['error']}. Nothing was changed."
            tried.append(f"your account: {owner.get('error') or 'it did not answer'}")
        if via in ("auto", "bot"):
            chat_id = str(owner.get("chat_id") or (chat if _is_chat_id(chat) else ""))
            if not chat_id:
                tried.append("the bot: it needs the group's id, which your account could not look up")
            else:
                bot = await _via_bot(chat_id, data, kind)
                if bot.get("ok"):
                    logger.info("[tgphoto] group photo set through the bot")
                    return f"Done: {owner.get('title') or chat} now has {label} as its photo (set by the bot)."
                tried.append(f"the bot: {bot.get('error') or 'it did not answer'}")
        return "ERROR: the photo was not changed. " + "; ".join(tried) + "."
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def confirmed_in(req: Any, manager: Any, args: Dict[str, Any]) -> bool:
    """His yes on this exact call's card, read fresh from the request (a resumed run makes the call again)."""
    try:
        fresh = manager.store.get_request(int(req.id)) if manager is not None and req is not None else req
    except Exception:  # noqa: BLE001
        fresh = req
    st = (getattr(fresh, "status", None) or {}) if fresh is not None else {}
    held = st.get("deferred") or {}
    return ((st.get("deferred_decision") or {}).get("allow") is True and held.get("name") == TOOL
            and (held.get("input") or {}) == (args or {}))


__all__ = ["TOOL", "DESCRIPTION", "SCHEMA", "PURPOSE", "decide", "named_by_owner", "set_group_photo",
           "load_image", "mentions", "confirmed_in", "hold_reason"]
