"""Read-only reads of the owner's own Telegram account (his Telethon user session),
for a gate run holding the `telegram_read` scope.

This module never logs in, sends, edits, deletes or marks anything read. The
real work happens in the existing standalone client at
`~/blatbot/telegram-user/server.py` (owned outside this package; not edited
here). That module's own `read_chat` tool formats a reply for a person to read
and truncates each message to 400 characters -- this reader must never cut
text -- so instead of calling its TOOLS registry, the subprocess transport
below imports server.py and calls its `client()`/`_entity()`/`_kind()` helpers
directly, the same way server.py's own functions do, just without the
truncation. No send/edit/delete/mark-read call is ever made or even available
through the three functions here.

Session safety: Telethon's sqlite session file (`<name>.session`) must not be
opened by two processes at once. server.py's own `cli.py` already runs as a
fresh subprocess per call -- connect, one read, exit -- so this transport does
the same thing rather than holding a second long-lived client open next to a
live server.py process. The lock below only serializes this process's own
concurrent calls; it is not a cross-process guarantee (see the report for
what a live rollout should check)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "America/New_York"
DEFAULT_TIMEOUT_SECONDS = 30

TELEGRAM_USER_DIR = Path(os.getenv("BLATBOT_TELEGRAM_USER_DIR") or (Path.home() / "blatbot" / "telegram-user"))


class ReaderError(Exception):
    """A plain, expected failure of the Telegram reader (down, timed out, not
    set up, chat not found) -- callers turn this into an {"error": ...} dict,
    never an uncaught traceback."""


class Transport:
    """What find_chats/list_chats/read_chat need from a Telegram reader.
    Strictly read-only: no method here sends, edits, deletes, marks read, or
    logs in. Production uses SubprocessTransport (below); tests supply a fake
    that raises on any method outside this contract."""

    async def find(self, query: str, limit: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    async def list(self, limit: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    async def read(self, chat: Any, since: Optional[float], until: Optional[float],
                    limit: int) -> Dict[str, Any]:
        raise NotImplementedError

    async def phones(self, ids: List[str]) -> Dict[str, str]:
        """{telegram user id: phone number} for those of `ids` whose phone the owner's own
        Telegram account exposes (a saved contact, or someone who shares it). Others are
        simply absent."""
        raise NotImplementedError

    async def users(self, limit: int) -> List[Dict[str, Any]]:
        """Every person on the owner's own Telegram account: his saved contacts and the people he
        has a direct chat with, as {id, username, phone, name}. The phone is there only when his
        account shows it. Bots, deleted accounts and the owner himself are left out."""
        raise NotImplementedError


_transport: Optional[Transport] = None


def set_transport(t: Optional[Transport]) -> None:
    """Tests inject a fake here. Left unset in production: importing this
    module never touches Telegram, and the real transport is only built the
    first time a call actually needs it."""
    global _transport
    _transport = t


def _get_transport() -> Transport:
    global _transport
    if _transport is None:
        _transport = SubprocessTransport()
    return _transport


def _parse_when(v: Optional[str]) -> Optional[float]:
    if not v:
        return None
    dt = datetime.fromisoformat(str(v))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


async def _call(coro: Any) -> Any:
    try:
        return await asyncio.wait_for(coro, DEFAULT_TIMEOUT_SECONDS)
    except ReaderError:
        raise
    except asyncio.TimeoutError:
        raise ReaderError("the Telegram reader timed out")
    except Exception as exc:  # noqa: BLE001 -- any transport failure becomes a plain error
        raise ReaderError(f"the Telegram reader is unavailable: {type(exc).__name__}: {exc}")


async def find_chats(query: str, limit: int = 10) -> Dict[str, Any]:
    """Chats (groups, channels, people) matching `query` by name. Read-only."""
    try:
        rows = await _call(_get_transport().find(str(query or ""), int(limit or 10)))
    except ReaderError as exc:
        return {"error": str(exc)}
    return {"chats": list(rows)[: int(limit or 10)]}


async def list_chats(limit: int = 30) -> Dict[str, Any]:
    """The most recently active chats, read-only."""
    try:
        rows = await _call(_get_transport().list(int(limit or 30)))
    except ReaderError as exc:
        return {"error": str(exc)}
    return {"chats": list(rows)[: int(limit or 30)]}


async def phones_for(ids: List[str]) -> Dict[str, str]:
    """The phone numbers the owner's Telegram account shows for these user ids (read-only; {} when the
    reader is down). Used only to find the same person in Apple Contacts."""
    ids = [str(i) for i in ids if str(i or "").strip().isdigit()]
    if not ids:
        return {}
    try:
        return dict(await _call(_get_transport().phones(ids)))
    except ReaderError as exc:
        logger.info("[tgread] phones unavailable: %s", str(exc)[:160])
        return {}


USERS_TIMEOUT_SECONDS = 150


async def account_users(limit: int = 400) -> List[Dict[str, Any]]:
    """The people on the owner's Telegram account (Transport.users), read-only; [] when the reader
    is down. Used only to put Telegram ids on the right person (gate/personkeys.py)."""
    try:
        rows = await asyncio.wait_for(_get_transport().users(int(limit or 400)), USERS_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 -- a down reader is an ordinary, silent miss
        logger.info("[tgread] users unavailable: %s", str(exc)[:160])
        return []
    out = []
    for u in rows or []:
        uid = str((u or {}).get("id") or "").strip()
        if uid.isdigit():
            out.append({"id": uid, "username": str(u.get("username") or ""), "phone": str(u.get("phone") or ""),
                        "name": " ".join(str(u.get("name") or "").split())})
    return out


async def read_chat(chat: Any, since: Optional[str] = None, until: Optional[str] = None,
                     limit: int = 200, tz: str = DEFAULT_TIMEZONE) -> Dict[str, Any]:
    """Messages in one chat, oldest first, windowed by `since`/`until` (ISO
    datetimes). When more than `limit` messages exist in the window,
    `truncated` is set true with the count still in the window; page by
    calling again with `since` set to the last message's `at`. Text is never
    cut. `tz` is the owner's time zone to stamp each message's `at` with."""
    try:
        since_ts = _parse_when(since)
        until_ts = _parse_when(until)
    except ValueError:
        return {"error": "since and until must be ISO datetimes"}
    try:
        raw = await _call(_get_transport().read(chat, since_ts, until_ts, int(limit or 200)))
    except ReaderError as exc:
        return {"error": str(exc)}
    if isinstance(raw, dict) and raw.get("error"):
        return {"error": str(raw["error"])}
    try:
        zone = ZoneInfo(tz)
    except Exception:
        zone = ZoneInfo(DEFAULT_TIMEZONE)
    all_msgs = sorted((raw.get("messages") or []), key=lambda m: float(m["at"]))
    total = len(all_msgs)
    want = int(limit or 200)
    shown = all_msgs[:want]
    messages = []
    for m in shown:
        at = datetime.fromtimestamp(float(m["at"]), tz=timezone.utc).astimezone(zone).isoformat()
        row = {
            "at": at,
            "sender_name": m.get("sender_name") or "?",
            "text": m.get("text") or "",
            "has_media": bool(m.get("has_media")),
        }
        if row["has_media"] and m.get("id"):
            # What the file is called and the message it is on, so a run can hand it to an agent (gate/workfiles.py).
            row.update(id=m["id"], file_name=str(m.get("file_name") or ""))
        messages.append(row)
    return {
        "chat": raw.get("chat") or {},
        "messages": messages,
        "truncated": total > len(shown),
        "total_in_window": total,
    }


# ---------------------------------------------------------------------------
# Production transport: a fresh subprocess per call into telegram-user's own
# venv, calling server.py's connect/resolve helpers directly (never its TOOLS
# registry, which truncates read_chat's text). Never started unless a call
# actually asks for one -- importing this module touches nothing.
# ---------------------------------------------------------------------------

_FIND_SCRIPT = r"""
import sys, json, asyncio
import server

_KIND = {"dm": "person", "bot": "person", "group": "group", "channel": "channel"}

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    q = str(args.get("query") or "").lower()
    limit = int(args.get("limit") or 10)
    out = []
    for archived in (False, True):
        async for d in c.iter_dialogs(archived=archived):
            if q and q not in (d.name or "").lower():
                continue
            out.append({
                "id": d.id,
                "title": d.name or "",
                "kind": _KIND.get(server._kind(d), "person"),
                "participants": None,
                "last_message_at": d.date.timestamp() if d.date else None,
            })
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    print(json.dumps({"chats": out}))

asyncio.run(main())
"""

_LIST_SCRIPT = r"""
import sys, json, asyncio
import server

_KIND = {"dm": "person", "bot": "person", "group": "group", "channel": "channel"}

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    limit = int(args.get("limit") or 30)
    out = []
    async for d in c.iter_dialogs(limit=limit):
        out.append({
            "id": d.id,
            "title": d.name or "",
            "kind": _KIND.get(server._kind(d), "person"),
            "participants": None,
            "last_message_at": d.date.timestamp() if d.date else None,
        })
    print(json.dumps({"chats": out}))

asyncio.run(main())
"""

_READ_SCRIPT = r"""
import sys, json, asyncio, datetime
import server

_KIND = {"dm": "person", "bot": "person", "group": "group", "channel": "channel"}

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    chat = args["chat"]
    since = args.get("since")
    until = args.get("until")
    limit = int(args.get("limit") or 200)
    ent = await server._entity(c, chat)
    title, kind = str(chat), "person"
    async for d in c.iter_dialogs():
        if await c.get_input_entity(d.entity) == ent or str(d.id) == str(chat):
            chat = d.id
            title, kind = d.name or title, _KIND.get(server._kind(d), "person")
            break
    offset_date = (datetime.datetime.fromtimestamp(float(until), tz=datetime.timezone.utc)
                   if until else None)
    msgs = []
    async for m in c.iter_messages(ent, limit=max(limit * 4, limit + 1), offset_date=offset_date):
        ts = m.date.timestamp()
        if since and ts < float(since):
            break
        who = (getattr(m.sender, "first_name", None) or getattr(m.sender, "title", None)
               or getattr(m.sender, "username", None) or "?")
        msgs.append({"at": ts, "sender_name": who, "text": m.text or m.message or "",
                     "has_media": bool(m.media), "id": m.id,
                     "file_name": (getattr(getattr(m, "file", None), "name", None) or "") if m.media else ""})
        if len(msgs) >= limit + 1:
            break
    print(json.dumps({"chat": {"id": chat, "title": title, "kind": kind}, "messages": msgs}))

asyncio.run(main())
"""


_PHONES_SCRIPT = r"""
import sys, json, asyncio
import server
from telethon.tl.functions.contacts import GetContactsRequest

async def main():
    args = json.loads(sys.argv[1])
    want = {int(i) for i in args.get("ids") or []}
    c = await server.client()
    out = {}
    res = await c(GetContactsRequest(hash=0))
    for u in getattr(res, "users", None) or []:
        if getattr(u, "id", None) in want and getattr(u, "phone", None):
            out[str(u.id)] = str(u.phone)
    if len(out) < len(want):
        async for d in c.iter_dialogs(limit=400):
            u = d.entity
            if getattr(u, "id", None) in want and getattr(u, "phone", None):
                out[str(u.id)] = str(u.phone)
    print(json.dumps({"phones": out}))

asyncio.run(main())
"""


_USERS_SCRIPT = r"""
import sys, json, asyncio
import server
from telethon.tl.functions.contacts import GetContactsRequest

def row(u):
    name = " ".join(x for x in (getattr(u, "first_name", None), getattr(u, "last_name", None)) if x)
    return {"id": str(u.id), "username": getattr(u, "username", None) or "",
            "phone": getattr(u, "phone", None) or "", "name": name}

def person(u, me):
    return (type(u).__name__ == "User" and not getattr(u, "bot", False) and not getattr(u, "deleted", False)
            and getattr(u, "id", None) != me.id)

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    me = await c.get_me()
    out = {}
    res = await c(GetContactsRequest(hash=0))
    for u in getattr(res, "users", None) or []:
        if person(u, me):
            out[str(u.id)] = row(u)
    async for d in c.iter_dialogs(limit=int(args.get("limit") or 400)):
        u = d.entity
        if person(u, me):
            out.setdefault(str(u.id), row(u))
    print(json.dumps({"users": list(out.values())}))

asyncio.run(main())
"""


class SubprocessTransport(Transport):
    def __init__(self, telegram_user_dir: Optional[Path] = None):
        self.dir = telegram_user_dir or TELEGRAM_USER_DIR
        self.python = self.dir / ".venv" / "bin" / "python"
        self._lock = asyncio.Lock()

    def _env(self) -> Dict[str, str]:
        """telegram-user's own .env (API id/hash/session path) merged over this
        process's environment. Never printed or logged, never ~/blatbot/.env."""
        env = dict(os.environ)
        try:
            for line in (self.dir / ".env").read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            pass
        return env

    async def _run(self, script: str, args: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        if not self.python.exists():
            raise ReaderError("the Telegram reader is not set up on this server")
        async with self._lock:
            proc = await asyncio.create_subprocess_exec(
                str(self.python), "-c", script, json.dumps(args),
                cwd=str(self.dir), env=self._env(),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout or DEFAULT_TIMEOUT_SECONDS)
            except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
                if proc.returncode is None:
                    proc.kill()
                await proc.communicate()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ReaderError("the Telegram reader timed out")
        if proc.returncode != 0:
            msg = err.decode("utf-8", "replace").strip()[:200] or "unknown error"
            raise ReaderError(f"the Telegram reader is unavailable: {msg}")
        try:
            return json.loads(out.decode("utf-8", "replace"))
        except ValueError:
            raise ReaderError("the Telegram reader returned something unreadable")

    async def find(self, query: str, limit: int) -> List[Dict[str, Any]]:
        data = await self._run(_FIND_SCRIPT, {"query": query, "limit": limit})
        return list(data.get("chats") or [])

    async def list(self, limit: int) -> List[Dict[str, Any]]:
        data = await self._run(_LIST_SCRIPT, {"limit": limit})
        return list(data.get("chats") or [])

    async def read(self, chat: Any, since: Optional[float], until: Optional[float],
                    limit: int) -> Dict[str, Any]:
        return await self._run(_READ_SCRIPT, {"chat": chat, "since": since, "until": until, "limit": limit})

    async def phones(self, ids: List[str]) -> Dict[str, str]:
        data = await self._run(_PHONES_SCRIPT, {"ids": ids})
        return {str(k): str(v) for k, v in (data.get("phones") or {}).items()}

    async def users(self, limit: int) -> List[Dict[str, Any]]:
        data = await self._run(_USERS_SCRIPT, {"limit": limit}, timeout=USERS_TIMEOUT_SECONDS)
        return list(data.get("users") or [])
