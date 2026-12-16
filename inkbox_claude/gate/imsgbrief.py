"""The owner's texts at a glance: the answer to "see my messages" laid out as one card, not a paragraph.

The owner, 2026-12-10: a paragraph about his texts is unusable, a clipped ask cannot be read, and
chats that only chat are not asks. So the run no longer writes
this answer as prose. It reads his chats (mac_messages action=brief) and hands texts_brief only the chats where
someone is asking him for something, each ask as its own complete short phrase. Code lays it out the way Claude Duet
answers: a lead line written from the items (the source, then who is waiting on him), then a numbered list with the
chat's name in bold, a chat with several asks listing each on its own line, a blank line between items, grouped
into Needs your reply and FYI (only things worth knowing: a time change, a cancellation, a result). Nothing is ever
clipped: an ask that is too long goes back to the run to be written shorter, and past four items the rest sit whole
behind More. Acknowledgements, guesses and unreadable messages are dropped by code as well as by the rule.

Under it, buttons for the natural next steps instead of prose:
- Reply to <name>: Blatbot drafts a reply to that chat; it reaches him as the usual approval card and goes out
  from his Messages only after his yes (imessage_send is always held).
- Open: the card turns into that chat's last few messages (read live from the Mac, patient data withheld there),
  with Draft reply and Back.

Everything here is the owner-only: the tool is offered with mac_messages_read (owner_only), refused for anyone but the
verified commander, and a tap is honoured only from his own account in his own chat with the bot.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private  # noqa: F401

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
AT_REST = 4               # items shown at rest; the rest, whole, behind More
MAX_ASKS = 4
WHO_MAX = 28
ASK_MAX = 60
THREAD_MESSAGES = 8
SOURCE = "iMessage"

# Examples in the tool's description taken from the owner's own chats (private, per instance).
_GROUP_EXAMPLES = _private("imsgbrief", "group_examples", "'Sam/Alex/Jo' or 'Book club'")
_ASK_EXAMPLES = _private("imsgbrief", "ask_examples", "'Weds noon invite with Alex', 'Contract follow-up to Jo', 'Notes into the shared doc'")
DESCRIPTION = (
    f"SHOW {_OWNER_FIRST.upper()} HIS TEXTS AS ONE CARD. After mac_messages action=brief, call this once instead of writing the "
    "answer yourself, when he asks to see his texts or iMessages. If the conversation just before was about another "
    "app (LinkedIn, email, Telegram, Slack), 'my messages' means that app's messages: do not use this then. "
    "Include a chat ONLY when someone is asking him for something or waiting on his answer (a question, a request, "
    "a decision): reply=true. An acknowledgement ('yup', 'ok', 'lol'), small talk, a link, or a message you could "
    "not read is NOT an item: leave the chat out entirely, never guess ('probably'). reply=false (FYI) only for "
    "something he would want to know without answering: a time change, a cancellation, a result. Per item: chat = "
    "the chat id from the brief; who = the chat as he knows it, short (a first name, or a short group label like "
    f"{_GROUP_EXAMPLES}); from = the first name of the person asking (the brief's short=); asks = "
    f"each separate thing they want as its own complete phrase of at most 8 words ({_ASK_EXAMPLES}), never cut short, no quotes, no times. Most "
    "important first, at most 8 items; an empty list says nothing needs him. Code writes the lead line from your "
    "items. It is sent to him with Reply and Open buttons; after it, end the run without sending anything else."
)
SCHEMA = {"type": "object", "required": ["items"], "properties": {
    "items": {"type": "array", "maxItems": MAX_ITEMS, "items": {"type": "object", "required": ["chat", "who", "asks"],
              "properties": {
                  "chat": {"type": "string", "description": "the chat id from mac_messages action=brief"},
                  "who": {"type": "string", "description": f"the chat as {_OWNER_FIRST} knows it, short"},
                  "from": {"type": "string", "description": "first name of the person asking"},
                  "asks": {"type": "array", "maxItems": MAX_ASKS, "items": {"type": "string"},
                           "description": "each thing they want, a complete phrase of at most 8 words"},
                  "reply": {"type": "boolean", "description": f"true when it waits on {_OWNER_FIRST}'s answer; false = FYI"}}}}},
    "additionalProperties": False}
REFUSAL = f"Only {_OWNER_FIRST}, as the verified commander, can be shown his texts."

# Not an ask, whatever the run wrote: an acknowledgement, a guess, or something that could not be read.
_NOT_AN_ASK = re.compile(
    r"\b(withheld|probably|maybe|might be|seems|unclear|not sure what)\b|"
    r"^(just )?(said|sent|replied|wrote)\b|"
    r"^(yup|yep|yes|ok|okay|k|kk|lol|lmao|haha|thanks|thank you|thx|sure|cool|nice|got it|sounds good|bet|word)[.!]*$",
    re.I)


class Rewrite(ValueError):
    """The run must write it again: an ask too long to show whole, or a name too long."""


def _plain(text: Any) -> str:
    t = " ".join(str(text or "").split())
    t = t.replace("—", ",").replace("–", "-")
    return re.sub(r"^[\"'“”‘’]+|[\"'“”‘’]+$", "", t).strip()


def is_ask(text: str) -> bool:
    t = _plain(text)
    return bool(t) and not _NOT_AN_ASK.search(t)


def clean_items(items: Any) -> List[Dict[str, Any]]:
    """The run's items, checked. Never clipped: an ask or a name that does not fit is sent back to be rewritten
    (Rewrite). Asks that are not asks are dropped, and a chat left with none is dropped whole."""
    out: List[Dict[str, Any]] = []
    long: List[str] = []
    for it in list(items or [])[:MAX_ITEMS]:
        if not isinstance(it, dict):
            continue
        chat, who = str(it.get("chat") or "").strip(), _plain(it.get("who"))
        if not chat or not who:
            continue
        raw = it.get("asks")
        if raw is None and it.get("ask"):
            raw = [it.get("ask")]
        asks = [_plain(a).rstrip(".") for a in (raw if isinstance(raw, list) else [raw]) if is_ask(str(a or ""))]
        asks = [a[:1].upper() + a[1:] for a in asks][:MAX_ASKS]
        if not asks:
            continue
        if len(who) > WHO_MAX:
            long.append(f"who “{who}” (at most {WHO_MAX} characters)")
        long += [f"“{a}” (at most {ASK_MAX} characters)" for a in asks if len(a) > ASK_MAX or a.endswith("…")]
        out.append({"chat": chat, "who": who, "from": _plain(it.get("from")).split(" ")[0] or who.split(" ")[0],
                    "asks": asks, "reply": bool(it.get("reply", True))})
    if long:
        raise Rewrite("Not sent. Write these shorter, each whole (never cut with …), then call texts_brief again: "
                      + "; ".join(long))
    return [i for i in out if i["reply"]] + [i for i in out if not i["reply"]]


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _names(names: List[str]) -> str:
    names = list(dict.fromkeys(n for n in names if n))
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def lead(items: List[Dict[str, Any]]) -> str:
    """The first line, written from the items themselves so it always matches the list: the source, then who is
    waiting on him (or that nobody is)."""
    want = [i for i in items if i["reply"]]
    fyi = [i for i in items if not i["reply"]]
    if want:
        who = [i["from"] for i in want]
        many = len(set(who)) > 1
        line = f"{SOURCE}: {_names(who)} {'are' if many else 'is'} waiting on you"
        return line + (", plus something to know." if fyi else ".")
    if fyi:
        return f"{SOURCE}: nothing needs your reply; {'one thing' if len(fyi) == 1 else 'a few things'} to know."
    return f"{SOURCE}: nothing needs you right now."


def _item(n: int, i: Dict[str, Any]) -> str:
    if len(i["asks"]) == 1:
        return f"{n}. <b>{_esc(i['who'])}.</b> {_esc(_sentence(i['asks'][0]))}"
    return f"{n}. <b>{_esc(i['who'])}</b>\n" + "\n".join(f"      {_esc(a)}" for a in i["asks"])


def render(items: List[Dict[str, Any]], *, limit: Optional[int] = None) -> str:
    """The card's text, with <b> tags (replystyle.entities turns them into Telegram entities): the lead line, then
    bold group heads and a numbered list, a blank line between items; a chat with several asks lists each on its
    own line under its name. With `limit`, only the first `limit` items (the rest sit behind More, whole)."""
    parts: List[str] = [_esc(lead(items))]
    shown = items if limit is None else items[:limit]
    n = 0
    for head, group in (("Needs your reply", [i for i in shown if i["reply"]]),
                        ("FYI", [i for i in shown if not i["reply"]])):
        if not group:
            continue
        parts.append(f"<b>{head}</b>")
        for i in group:
            n += 1
            parts.append(_item(n, i))
    return "\n\n".join(parts)


def _sentence(ask: str) -> str:
    ask = ask.strip()
    return ask if ask.endswith(("?", "!", ".")) else ask + "."


def _short(who: str) -> str:
    first = re.split(r"[\s/,&]+", who.strip())[0] if who.strip() else who
    return who if len(who) <= 10 else first[:14]


def buttons(items: List[Dict[str, Any]], *, limit: Optional[int] = None, opened: bool = False,
            state: Optional[Dict[str, str]] = None) -> List[Any]:
    """One "Reply to <chat>" per chat that wants an answer, then "Open 1", "Open 2" ... (the list's own numbers),
    as card data (gate/cardcontract.py; the renderer puts what does not fit at rest behind More). `state`
    relabels a pressed button ("Drafting…", "Drafted ✓", "Opened ✓"); a button in progress or done does nothing
    when tapped again. `limit` and `opened` are kept for callers: every item's buttons are on the card."""
    from .cardcontract import Button
    state = state or {}
    out: List[Any] = []

    def button(key: str, label: str) -> Any:
        now = state.get(key)
        if not now:
            return Button(label, f"{DATA_PREFIX}{key}")
        retry = now.endswith(RETRY_MARK)
        return Button(now, f"{DATA_PREFIX}{key}" if retry else f"{DATA_PREFIX}x")

    for n, i in enumerate(items):
        if i["reply"]:
            out.append(button(f"d:{n}", f"Reply to {i['who']}"))
    out += [button(f"o:{n}", f"Open {n + 1}") for n in range(len(items))]
    return out


def card_of(brief: Dict[str, Any], state: Optional[Dict[str, str]] = None) -> Any:
    """The texts card as card data: its own words (the list at rest, every item opened) and its buttons; its
    More / Hide are this card's own (im:m / im:l)."""
    from . import cardcontract
    items = brief.get("items") or []
    return cardcontract.Card(cardcontract.NOTICE, text=str(brief.get("text") or ""),
                             body_full=str(brief.get("full") or "") if len(items) > AT_REST else "",
                             buttons=buttons(items, state=state), toggle=(f"{DATA_PREFIX}m", f"{DATA_PREFIX}l"),
                             path="imsgbrief")


RETRY_MARK = ", tap to retry"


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
    parts = [f"<b>{_esc(_plain(title))}</b>"]
    last_day = ""
    for m in messages[-THREAD_MESSAGES:]:
        day = _day(str(m.get("at") or ""), now)
        if day and day != last_day:
            parts.append(f"<i>{_esc(day)}</i>")
            last_day = day
        words = _plain(m.get("text"))
        files = [str(f) for f in (m.get("files") or [])]
        if files and not words:
            words = "sent " + ", ".join(files[:3])
        elif files:
            words += f" (+ {', '.join(files[:3])})"
        parts.append(f"<b>{_esc(str(m.get('first') or m.get('who') or 'someone'))}</b>  {_esc(words or '…')}")
    if len(parts) == 1:
        parts.append("Nothing to show in this chat.")
    return "\n\n".join(parts)


def thread_buttons(n: int) -> List[Any]:
    from .cardcontract import Button
    return [Button("Draft reply", f"{DATA_PREFIX}d:{n}"), Button("Back", f"{DATA_PREFIX}b")]


def draft_request(item: Dict[str, Any]) -> str:
    """What a Reply tap asks Blatbot to do, as if the owner had typed it: the button's own words and the source,
    nothing else (no ids, no instructions: it is shown back to him as what started the draft)."""
    return f"Reply to {item['who']} on {SOURCE}"


_SUBJECT_RE = re.compile(rf"\s*Reply to (.{{1,{WHO_MAX + 10}}}?) on {SOURCE}\.?\s*", re.I)


def subject_of(text: str) -> str:
    """The chat a Reply button was for, from the message the button handed on ("" for anything else)."""
    m = _SUBJECT_RE.fullmatch(str(text or ""))
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------------------
# the tool and the taps
# ---------------------------------------------------------------------------

async def show(args: Dict[str, Any], manager: Any, request: Any, is_commander: bool,
               log: Optional[Dict[str, Any]] = None) -> str:
    """The tool: lay out the card and send it to the owner, who asked."""
    from . import hosttools, outcomes
    if not hosttools.mac_messages_enabled():
        return "Reading Messages on the Mac is not switched on for this assistant."
    if not is_commander:
        return REFUSAL
    try:
        items = clean_items((args or {}).get("items"))
    except Rewrite as exc:
        return str(exc)
    rest = render(items, limit=AT_REST)
    full = render(items)
    from . import cardcontract
    brief = {"items": items, "text": rest, "full": full}
    meta = cardcontract.put({"imsg_brief": brief}, cardcontract.render(card_of(brief)))
    out = await outcomes.send_message({"to": "requester", "text": rest},
                                      manager, request, log, card_meta=meta)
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


# Pressed buttons per card, in this process: (chat, message) -> {"d:0": "Drafting…", ...}, and whether More is open.
_PRESSED: Dict[Tuple[str, str], Dict[str, str]] = {}
_OPENED: Dict[Tuple[str, str], bool] = {}


async def _relabel(t: Dict[str, Any], brief: Dict[str, Any], key: str, label: str) -> None:
    """Show a pressed button's state on the card itself, at once."""
    from .. import telegram
    card = (str(t["chat_id"]), str(t["message_id"]))
    _PRESSED.setdefault(card, {})[key] = label
    opened = _OPENED.get(card, False)
    items = brief.get("items") or []
    from . import cardcontract
    data = card_of({**brief, "items": items}, _PRESSED[card])
    try:
        await telegram.edit_message(t["chat_id"], t["message_id"],
                                    (brief.get("full") if opened else brief.get("text")) or brief.get("text") or "",
                                    buttons=cardcontract.render(data, opened=opened).keyboard, html=True,
                                    card=data, opened=opened)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[imsgbrief] could not relabel a button: %s", type(exc).__name__)


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """Reply / Open / More on the card. The tap is answered at once (a toast), the pressed button shows its state
    on the card, and the result lands as its own message. Returns {"result", "say"}: "say" is the button's words,
    which the gateway passes on as if the owner had typed them (Reply only, only from him)."""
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
    data = str(t.get("data") or "")
    if data == f"{DATA_PREFIX}x":
        await ack("Already on it")
        return {"result": "busy"}
    brief = _brief_of(manager, t)
    items = brief.get("items") or []
    m = re.fullmatch(r"im:(d|o|m|l)(?::(\d+))?", data)
    if not m or not brief:
        await ack()
        return {"result": "unknown"}
    action, n = m.group(1), int(m.group(2) or -1)
    card = (str(t["chat_id"]), str(t["message_id"]))
    if action in ("m", "l"):
        await ack()
        _OPENED[card] = action == "m"
        from . import cardcontract
        data = card_of(brief, _PRESSED.get(card))
        await telegram.edit_message(t["chat_id"], t["message_id"],
                                    (brief.get("full") if action == "m" else brief.get("text")) or brief.get("text") or "",
                                    buttons=cardcontract.render(data, opened=action == "m").keyboard, html=True,
                                    card=data, opened=action == "m")
        return {"result": "opened_all" if action == "m" else "folded"}
    if not 0 <= n < len(items):
        await ack()
        return {"result": "unknown"}
    item = items[n]
    if action == "d":
        await ack(f"Drafting reply to {item['who']}")
        await _relabel(t, brief, f"d:{n}", "Drafting…")
        return {"result": "draft", "say": draft_request(item), "n": n}
    await ack(f"Opening {item['who']}")
    await _relabel(t, brief, f"o:{n}", "Opening…")
    import asyncio
    res = await asyncio.to_thread(macmessages.request, "thread", {"chat": item["chat"], "limit": THREAD_MESSAGES})
    if not res.get("ok"):
        why = _plain(res.get("reason") or "the Mac could not open it")
        await _relabel(t, brief, f"o:{n}", f"Open failed{RETRY_MARK}")
        await telegram.send_message(t["chat_id"], f"<b>{_esc(item['who'])}.</b> {_esc(why)}", html=True,
                                    reply_to=t["message_id"])
        return {"result": "open_failed"}
    body = render_thread(item["who"], list(res.get("messages") or []))
    await telegram.send_message(t["chat_id"], body, html=True, reply_to=t["message_id"])
    await _relabel(t, brief, f"o:{n}", "Opened ✓")
    return {"result": "opened"}


async def watch_draft(manager: Any, t: Dict[str, Any], n: int, said: str, started: float,
                      timeout_s: float = 900.0, every_s: float = 2.0) -> str:
    """After a Reply tap: follow the run its words started and show its outcome on the button ("Drafted ✓"
    when the draft card is waiting for his yes, "Asked you ✓" when it needs a fact from him first, "Draft failed"
    when it failed). Returns the label it settled on ("" when nothing was found in time)."""
    import asyncio
    import time as _time
    brief = _brief_of(manager, t)
    rid = None
    label = ""
    deadline = _time.time() + timeout_s
    while _time.time() < deadline:
        if rid is None:
            try:
                recent = await asyncio.to_thread(manager.store.recent_requests, "", 30)
            except Exception:
                recent = []
            for r in recent:
                if str(getattr(r, "original_message", "") or "").strip() == said and \
                        float(getattr(r, "created_at", 0) or 0) >= started - 5:
                    rid = r.id
                    break
        else:
            r = manager.store.get_request(rid)
            st = (getattr(r, "status", None) or {}) if r is not None else {}
            state = getattr(r, "state", "") if r is not None else ""
            if state == "pending" and (st.get("confirm") or (st.get("deferred") or {}).get("kind") == "send"):
                label = "Drafted ✓"
            elif state == "pending" and (st.get("ask") or (st.get("deferred") or {}).get("kind") == "ask"):
                label = "Asked you ✓"
            elif state == "done":
                label = "Done ✓"
            elif state in ("failed", "rejected", "cancelled"):
                label = f"Draft failed{RETRY_MARK}"
            if label:
                await _relabel(t, brief, f"d:{n}", label)
                return label
        await asyncio.sleep(every_s)
    return label
