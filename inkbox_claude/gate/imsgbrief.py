"""Aaron's texts at a glance: the answer to "see my messages" laid out as one card, not a paragraph.

Aaron, 2026-12-10, on a reply that read "Checked your iMessages. Most relevant thread: ... 1. (15:46) "set up
another invite..." 2. ...": "blob of text-y", then "make it really really nice" and "mimic claude duet in how it
does this". So the run no longer writes this answer as prose. It reads his chats (mac_messages action=brief),
condenses each one to who and what they want in a few plain words, and hands that to texts_brief. Code lays it out
the way Claude Duet answers: one plain lead sentence, then a short numbered list where each item opens with the
person's name in bold and a few plain words after it, a blank line between items, grouped into the chats that
want his reply and the ones that are just for his information. No timestamps, no quoted paragraphs.

Under it, buttons for the natural next steps instead of prose:
- Reply to <name>: Blatbot drafts a reply to that chat; it reaches him as the usual approval card and goes out
  from his Messages only after his yes (imessage_send is always held).
- Open: the card turns into that chat's last few messages (read live from the Mac, patient data withheld there),
  with Draft reply and Back.

Everything here is Aaron-only: the tool is offered with mac_messages_read (owner_only), refused for anyone but the
verified commander, and a tap is honoured only from his own account in his own chat with the bot.
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOOL = "mcp__host__texts_brief"
DATA_PREFIX = "im:"
MAX_ITEMS = 8
WHO_MAX = 40
ASK_MAX = 90
LEAD_MAX = 160
THREAD_MESSAGES = 8
THREAD_WORDS = 280

DESCRIPTION = (
    "SHOW AARON HIS TEXTS AS ONE CARD. After mac_messages action=brief, call this once instead of writing the "
    "answer yourself, whenever he asks to see his messages or texts ('see my messages', 'any texts?', 'who texted "
    "me', 'what's in my iMessages'). Give a one-sentence lead that answers (e.g. 'Pete has three things for you; "
    "the rest can wait.'), then one item per chat worth his attention, most important first: chat = the chat id "
    "from the brief, who = the person's or group's short name as he knows it ('Pete', 'Podcast group'), ask = what "
    "they want or said in a few plain words, lower case, no quotes, no times ('set up a Weds noon PST invite with "
    "Harry'), reply = true when it waits on his answer, false when it is just for his information. Leave out "
    "chats where he had the last word and nothing is needed, promotions and spam. At most 8 items. It is sent to "
    "him with buttons (reply, open the thread); after it, end the run without sending anything else."
)
SCHEMA = {"type": "object", "required": ["lead", "items"], "properties": {
    "lead": {"type": "string", "description": "one plain sentence that answers, no list, no counts of chats checked"},
    "items": {"type": "array", "maxItems": MAX_ITEMS, "items": {"type": "object", "required": ["chat", "who", "ask"],
              "properties": {
                  "chat": {"type": "string", "description": "the chat id from mac_messages action=brief"},
                  "who": {"type": "string", "description": "short name: a first name, or a short group name"},
                  "ask": {"type": "string", "description": "what they want or said, a few plain words"},
                  "reply": {"type": "boolean", "description": "true when it waits on Aaron's answer"}}}}},
    "additionalProperties": False}
REFUSAL = "Only Aaron, as the verified commander, can be shown his texts."


# ---------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------

def _one_line(text: Any, limit: int) -> str:
    t = " ".join(str(text or "").split())
    t = t.replace("—", ",").replace("–", "-")
    t = re.sub(r"^[\"'“”‘’]+|[\"'“”‘’]+$", "", t)
    return t if len(t) <= limit else t[:limit - 1].rstrip(" ,;:") + "…"


def clean_items(items: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for it in list(items or [])[:MAX_ITEMS]:
        if not isinstance(it, dict):
            continue
        chat = str(it.get("chat") or "").strip()
        who = _one_line(it.get("who"), WHO_MAX)
        ask = _one_line(it.get("ask"), ASK_MAX)
        if not chat or not who:
            continue
        if ask[:1].isupper() and not ask[:2].isupper():
            ask = ask[:1].lower() + ask[1:]
        out.append({"chat": chat, "who": who, "ask": ask.rstrip("."), "reply": bool(it.get("reply", True))})
    # The chats that want his answer first, each group keeping the run's order.
    return [i for i in out if i["reply"]] + [i for i in out if not i["reply"]]


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def render(lead: str, items: List[Dict[str, Any]], style: str = "duet") -> str:
    """The card's text, with <b> and <i> tags (replystyle.entities turns them into Telegram entities).

    duet    : lead, then bold group heads and a numbered list, a blank line between items (the chosen layout).
    compact : lead, then group heads and one line per chat, no numbers, no blank lines inside a group.
    flat    : lead, then one numbered list, the FYI items in italics after the ones that want a reply."""
    lead = _one_line(lead, LEAD_MAX) or "Here is what is waiting in your texts."
    if not lead.endswith((".", "?", "!")):
        lead += "."
    want = [i for i in items if i["reply"]]
    fyi = [i for i in items if not i["reply"]]
    parts: List[str] = [_esc(lead)]
    if not items:
        return parts[0]
    if style == "compact":
        for head, group in (("Needs your reply", want), ("FYI", fyi)):
            if group:
                parts.append(f"<b>{head}</b>\n" + "\n".join(
                    f"<b>{_esc(i['who'])}</b>  {_esc(i['ask'])}" for i in group))
        return "\n\n".join(parts)
    if style == "flat":
        n = 0
        for i in want:
            n += 1
            parts.append(f"{n}. <b>{_esc(i['who'])}.</b> {_esc(_sentence(i['ask']))}")
        for i in fyi:
            n += 1
            parts.append(f"{n}. <i>{_esc(i['who'])}. {_esc(_sentence(i['ask']))}</i>")
        return "\n\n".join(parts)
    n = 0
    for head, group in (("Needs your reply", want), ("FYI", fyi)):
        if not group:
            continue
        parts.append(f"<b>{head}</b>")
        for i in group:
            n += 1
            parts.append(f"{n}. <b>{_esc(i['who'])}.</b> {_esc(_sentence(i['ask']))}")
    return "\n\n".join(parts)


def _sentence(ask: str) -> str:
    ask = ask.strip()
    if not ask:
        return ""
    ask = ask[:1].upper() + ask[1:]
    return ask if ask.endswith(("…", "?", "!", ".")) else ask + "."


def _short(who: str) -> str:
    return who if len(who) <= 14 else who.split()[0][:14]


def buttons(items: List[Dict[str, Any]]) -> List[List[Dict[str, str]]]:
    """Reply and Open for each chat that wants an answer; one row of Open buttons for the rest."""
    rows: List[List[Dict[str, str]]] = []
    fyi: List[Dict[str, str]] = []
    for n, i in enumerate(items):
        if i["reply"] and len(rows) < 5:
            rows.append([{"text": f"Reply to {_short(i['who'])}", "callback_data": f"{DATA_PREFIX}d:{n}"},
                         {"text": "Open", "callback_data": f"{DATA_PREFIX}o:{n}"}])
        elif not i["reply"] and len(fyi) < 3:
            fyi.append({"text": f"Open {_short(i['who'])}", "callback_data": f"{DATA_PREFIX}o:{n}"})
    if fyi:
        rows.append(fyi)
    return rows


# ---------------------------------------------------------------------------
# one chat, opened in place
# ---------------------------------------------------------------------------

def _day(iso: str, now: Optional[datetime] = None) -> str:
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    now = now or datetime.now(d.tzinfo)
    if d.date() == now.date():
        return "Today"
    if d.date() == (now - timedelta(days=1)).date():
        return "Yesterday"
    return d.strftime("%a, %b %-d")


def render_thread(title: str, messages: List[Dict[str, Any]], now: Optional[datetime] = None) -> str:
    """A chat's newest messages: its name in bold, then each message as the sender's first name in bold and their
    words, a blank line between, a day line in italics only where the day changes (Today, Yesterday, Mon, Dec 8)."""
    parts = [f"<b>{_esc(_one_line(title, 80))}</b>"]
    last_day = ""
    for m in messages[-THREAD_MESSAGES:]:
        day = _day(str(m.get("at") or ""), now)
        if day and day != last_day:
            parts.append(f"<i>{_esc(day)}</i>")
            last_day = day
        words = _one_line(m.get("text"), THREAD_WORDS)
        files = [str(f) for f in (m.get("files") or [])]
        if files and not words:
            words = "sent " + ", ".join(files[:3])
        elif files:
            words += f" (+ {', '.join(files[:3])})"
        parts.append(f"<b>{_esc(str(m.get('first') or m.get('who') or 'someone'))}</b>  {_esc(words or '…')}")
    if len(parts) == 1:
        parts.append("Nothing to show in this chat.")
    return "\n\n".join(parts)


def thread_buttons(n: int) -> List[List[Dict[str, str]]]:
    return [[{"text": "Draft reply", "callback_data": f"{DATA_PREFIX}d:{n}"},
             {"text": "Back", "callback_data": f"{DATA_PREFIX}b"}]]


def draft_request(item: Dict[str, Any], title: str = "") -> str:
    """What a Reply tap asks Blatbot to do, as if Aaron had typed it."""
    where = title or item["who"]
    return (f"Draft a reply from my Messages to {item['who']} (chat {where}, chat id {item['chat']}). "
            f"They want: {item['ask']}. Read the chat first, then hold the text for my yes.")


# ---------------------------------------------------------------------------
# the tool and the taps
# ---------------------------------------------------------------------------

async def show(args: Dict[str, Any], manager: Any, request: Any, is_commander: bool,
               log: Optional[Dict[str, Any]] = None) -> str:
    """The tool: lay out the card and send it to Aaron, who asked."""
    from . import hosttools, outcomes
    if not hosttools.mac_messages_enabled():
        return "Reading Messages on the Mac is not switched on for this assistant."
    if not is_commander:
        return REFUSAL
    items = clean_items((args or {}).get("items"))
    lead = str((args or {}).get("lead") or "")
    text = render(lead, items)
    meta = {"telegram_buttons": buttons(items) or None,
            "imsg_brief": {"lead": lead, "items": items, "text": text}}
    out = await outcomes.send_message({"to": "requester", "text": text}, manager, request, log, card_meta=meta)
    if out.startswith("Sent") or out.startswith("Queued"):
        return out + " That is the whole answer: end the run now without sending anything else."
    return out


def _owner_tap(manager: Any, t: Dict[str, Any]) -> bool:
    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    return bool(owner) and str(t.get("from_id") or "") == owner and not t.get("is_bot") \
        and t.get("chat_type") == "private" and str(t.get("chat_id") or "") == owner


def _brief_of(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except ValueError:
        meta = {}
    return meta.get("imsg_brief") or {}


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """Reply / Open / Back on the card. Returns {"result", "say"}: "say" is a request the gateway passes on as if
    Aaron had typed it (only for Reply, only from him)."""
    from .. import telegram
    from . import hosttools, macmessages

    async def ack(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[imsgbrief] could not acknowledge a tap: %s", type(exc).__name__)

    if not _owner_tap(manager, t) or not hosttools.mac_messages_enabled():
        await ack("Only the owner can use this.")
        return {"result": "refused"}
    brief = _brief_of(manager, t)
    items = brief.get("items") or []
    m = re.fullmatch(r"im:(d|o|b)(?::(\d+))?", str(t.get("data") or ""))
    if not m or not brief:
        await ack()
        return {"result": "unknown"}
    action, n = m.group(1), int(m.group(2) or -1)
    if action == "b":
        await ack()
        await telegram.edit_message(t["chat_id"], t["message_id"], brief.get("text") or "",
                                    buttons=buttons(items), html=True)
        return {"result": "back"}
    if not 0 <= n < len(items):
        await ack()
        return {"result": "unknown"}
    item = items[n]
    if action == "d":
        await ack("Drafting a reply")
        return {"result": "draft", "say": draft_request(item)}
    await ack()
    import asyncio
    res = await asyncio.to_thread(macmessages.request, "thread", {"chat": item["chat"], "limit": THREAD_MESSAGES})
    if not res.get("ok"):
        body = f"<b>{_esc(item['who'])}</b>\n\n{_esc(_one_line(res.get('reason') or 'The Mac could not open it.', 200))}"
    else:
        body = render_thread(str(res.get("title") or item["who"]), list(res.get("messages") or []))
    await telegram.edit_message(t["chat_id"], t["message_id"], body, buttons=thread_buttons(n), html=True)
    return {"result": "opened"}
