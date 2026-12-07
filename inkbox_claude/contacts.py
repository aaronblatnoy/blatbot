"""A bot's own contact identity: its email address, phone number, iMessage and WhatsApp lines
(all from its own Inkbox identity) and its own Telegram bot. Each bot holds these in its own
settings: the keys in its private env file, the names in its profile. Nothing of Blatbot's is
copied, and a Telegram bot or Inkbox identity that already belongs to another bot is refused
(two bots on one token would mean two pollers on one Telegram bot).

Nothing here buys a number, creates an account or messages anyone. Where an identity costs money
or needs a person (a phone number, a WhatsApp line, a new Telegram bot), the dashboard shows it as
missing with a link to where it is made, and the field where its key or name is entered.

Reading what an identity holds is one read of the bot's own Inkbox identity (get_identity),
cached; a bot's Telegram name is read from its own gateway log, never by calling Telegram.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SECRETS = {"INKBOX_API_KEY": "Inkbox key", "TELEGRAM_BOT_TOKEN": "Telegram bot token"}
VALUES = {"INKBOX_IDENTITY": "Inkbox handle", "TELEGRAM_BOT_NAME": "Telegram name"}
INKBOX_SITE = "https://inkbox.ai"
BOTFATHER = "https://t.me/BotFather"
HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
TG_NAME_RE = re.compile(r"^@?[A-Za-z][A-Za-z0-9_]{3,31}$")
TG_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,64}$")

_CACHE: Dict[str, Any] = {}
_TTL = 600.0


def _fp(value: str) -> str:
    return hashlib.sha256(value.strip().encode()).hexdigest()


def validate_value(name: str, value: str) -> str:
    value = str(value or "").strip()
    if name == "INKBOX_IDENTITY" and value and not HANDLE_RE.match(value):
        raise ValueError("That is not an Inkbox handle.")
    if name == "TELEGRAM_BOT_NAME" and value:
        if not TG_NAME_RE.match(value):
            raise ValueError("That is not a Telegram bot name.")
        value = "@" + value.lstrip("@")
    return value


def validate_secret(name: str, value: str) -> None:
    if name == "TELEGRAM_BOT_TOKEN" and value and not TG_TOKEN_RE.match(value.strip()):
        raise ValueError("That is not a Telegram bot token.")


def owner_of(name: str, value: str, everyone_values: List[Dict[str, Any]]) -> str:
    """The title of another bot already holding this token or identity, or ""."""
    fp = _fp(value)
    for other in everyone_values:
        if other.get(name) and _fp(other[name]) == fp:
            return str(other.get("title") or other.get("slug") or "another bot")
    return ""


def _log_telegram_name(log: Path) -> str:
    try:
        with open(log, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 2_000_000))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    found = re.findall(r"\[bridge\] telegram (@[A-Za-z0-9_]{4,32}) ", tail)
    return found[-1] if found else ""


def identity(key: str, handle: str, cache_key: str) -> Dict[str, Any]:
    """What a bot's own Inkbox identity holds: email, phone, iMessage, WhatsApp. {} if unknown."""
    if not key or not handle:
        return {}
    hit = _CACHE.get(cache_key)
    if hit and time.time() - hit[0] < _TTL and hit[1] == _fp(key + handle):
        return hit[2]
    out: Dict[str, Any] = {}
    try:
        from inkbox import Inkbox
        from .config import inkbox_client_kwargs
        ident = Inkbox(**inkbox_client_kwargs(key, None)).get_identity(handle)
        mailbox = getattr(ident, "mailbox", None)
        phone = getattr(getattr(ident, "phone_number", None), "number", None)
        out = {"email": getattr(mailbox, "email_address", None) or "", "phone": phone or "",
               "imessage": bool(getattr(ident, "imessage_enabled", False)),
               "whatsapp": bool(getattr(ident, "whatsapp_enabled", False))}
    except Exception:  # noqa: BLE001 - shown as not reachable, never as an error page
        out = {"error": True}
    _CACHE[cache_key] = (time.time(), _fp(key + handle), out)
    return out


def view(*, has_key: bool, has_token: bool, handle: str, tg_name: str, ident: Dict[str, Any],
         editable: bool) -> List[Dict[str, Any]]:
    """The five contact rows the dashboard shows. `fields` are what a person enters for a missing
    one (none on built-in bots); `where` is where a missing one is made."""
    id_fields = ([] if has_key else [{"name": "INKBOX_API_KEY", "title": SECRETS["INKBOX_API_KEY"], "secret": True}]) + \
        [{"name": "INKBOX_IDENTITY", "title": VALUES["INKBOX_IDENTITY"], "secret": False, "value": handle if has_key else ""}]
    tg_fields = ([] if has_token else [{"name": "TELEGRAM_BOT_TOKEN", "title": SECRETS["TELEGRAM_BOT_TOKEN"], "secret": True}]) + \
        [{"name": "TELEGRAM_BOT_NAME", "title": VALUES["TELEGRAM_BOT_NAME"], "secret": False, "value": tg_name}]
    phone = ident.get("phone") or ""
    rows = [
        {"kind": "email", "title": "Email", "logo": "inkbox.ai", "value": ident.get("email") or "",
         "fields": id_fields, "where": INKBOX_SITE},
        {"kind": "phone", "title": "Phone", "logo": "inkbox.ai", "value": phone, "fields": id_fields, "where": INKBOX_SITE},
        {"kind": "imessage", "title": "iMessage", "logo": "apple.com", "value": phone if ident.get("imessage") else "",
         "fields": id_fields, "where": INKBOX_SITE},
        {"kind": "whatsapp", "title": "WhatsApp", "logo": "whatsapp.com", "value": phone if ident.get("whatsapp") else "",
         "fields": id_fields, "where": INKBOX_SITE},
        {"kind": "telegram", "title": "Telegram", "logo": "telegram.org", "value": tg_name if has_token else "",
         "fields": tg_fields, "where": BOTFATHER},
    ]
    for r in rows:
        r["missing"] = not r["value"]
        if not editable:
            r["fields"] = []
    return rows
