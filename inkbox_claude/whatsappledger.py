"""WhatsApp ledger: every message in every WhatsApp chat the assistant's line is in, written into
the long-term memory graph (gate/graphmem.py) as dated, named transcripts.

Rule: WhatsApp chats, groups above all, go into the brain whole, whether or not a message was
addressed to the assistant. Every inbound message already becomes a stored message (whatsapp.py,
answered or only overheard) and each stored message an episode, but that path writes once and
forgets: an outage drops the episode, a group sender is known to the graph only as "a member of
the group", an overheard photo or file leaves no trace, and a message that never reached the
gateway is never written. This ledger reads the line's own history from Inkbox, read-only
(listing conversations and their messages; it never sends, reacts, marks anything read or
starts model work), and writes it the way the account ledger writes Telegram
(accountledger.py): one chat, one local day, one transcript, each line with its time, the
sender's name and the words, files named.

  WHATSAPP_LEDGER=1         switch; off by default. Refused when memory is a team brain.
  WHATSAPP_LEDGER_EVERY     seconds between sweeps (default 300, minimum 60).
  ACCOUNT_LEDGER_EXCLUDE    the patient-data chat-title pattern the account ledger uses; a chat whose
                            title matches is never read.

Names: the assistant for what the line sent; otherwise the name the gateway knows for the number
(a person on record, Apple Contacts, the messaging service's contact book; console/api._phone_name),
else the number itself (so the console can name it once Contacts answers). A group sender nobody
knows is noted for the Contacts lookup (gate/heardnames.py), as a live overheard message is.

Who reads it: each episode is named wa-<conversation key>-<first>-<last> and carries the access label
of the gateway chat the conversation is (chat:<chat id>), recorded in this ledger's state at every
sweep; gate/brainaccess.py reads that list, so an episode is readable exactly where that chat's own
stored messages are (the owner everywhere, a group inside that group). A conversation the gateway has
no chat for is owner only.

One item per message: a day whose messages are all the gateway's own stored rows of its chat (each already its own
memory episode) is not written again as a transcript (stored_row_by_row); its cursor still moves past it.

State (cursor per conversation, the access list) is in $INKBOX_CLAUDE_HOME/whatsapp-ledger.json. A
cursor moves only after Graphiti accepted the episode, so an outage delays, never drops. The first
sweeps backfill everything Inkbox still holds, a capped number of episodes per sweep.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import accountledger
from .config import env_flag, state_dir
from .gate import graphmem
from .instance import ASSISTANT, OWNER_FIRST

logger = logging.getLogger(__name__)

DEFAULT_EVERY = 300.0
FIRST_DELAY = 90.0
PAGE = 100
MAX_PAGES = 50                  # messages read from one conversation in one sweep: at most PAGE * MAX_PAGES
MAX_EPISODES_PER_CHAT = 10      # per sweep
MAX_EPISODES_PER_SWEEP = 30
KEY_LEN = 12                    # hex digits of the conversation id kept in an episode name


def enabled() -> bool:
    """On only when switched on and memory is this instance's own graph (never the team brain)."""
    return env_flag("WHATSAPP_LEDGER") and graphmem.backend() != graphmem.TEAM_BRAIN and graphmem.enabled()


def state_path() -> Path:
    return state_dir() / "whatsapp-ledger.json"


def load_state(path: Optional[Path] = None) -> Dict[str, Any]:
    p = path or state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("cursors", {})
            data.setdefault("access", {})
            return data
    except (OSError, ValueError):
        pass
    return {"cursors": {}, "access": {}}


def save_state(state: Dict[str, Any], path: Optional[Path] = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def conv_key(conversation_id: Any) -> str:
    """The conversation as it appears in an episode name: the first KEY_LEN hex digits of its id."""
    return re.sub(r"[^0-9a-f]", "", str(conversation_id or "").lower())[:KEY_LEN]


# --- reading Inkbox (read-only) --------------------------------------------------------------------

def _f(value: Any, name: str, default: Any = None) -> Any:
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _ts(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return 0.0


def _enum(value: Any) -> str:
    return str(getattr(value, "value", value) or "").lower()


class Reader:
    """What a sweep needs from Inkbox: the line's conversations and a conversation's messages.
    Read-only by construction. Tests substitute a fake."""

    def conversations(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def messages(self, conversation_id: str, after: float) -> List[Dict[str, Any]]:
        """Every message of the conversation recorded after `after` (epoch seconds), any order."""
        raise NotImplementedError


class InkboxReader(Reader):
    """The gateway's own Inkbox identity, through the SDK's list calls only."""

    def __init__(self, identity_fn: Callable[[], Any]):
        self._identity_fn = identity_fn

    def _identity(self):
        ident = self._identity_fn()
        if ident is None or not callable(getattr(ident, "list_whatsapp_messages", None)):
            raise RuntimeError("no WhatsApp identity yet")
        return ident

    def conversations(self) -> List[Dict[str, Any]]:
        ident = self._identity()
        out: List[Dict[str, Any]] = []
        offset = 0
        for _ in range(MAX_PAGES):
            page = ident.list_whatsapp_conversations(limit=PAGE, offset=offset) or []
            for c in page:
                out.append({"id": str(_f(c, "id", "")), "is_group": _f(c, "is_group") is True,
                            "group_name": str(_f(c, "group_name") or ""),
                            "remote_number": str(_f(c, "remote_number") or ""),
                            "latest_at": _ts(_f(c, "latest_message_at"))})
            if len(page) < PAGE:
                break
            offset += PAGE
        return out

    def messages(self, conversation_id: str, after: float) -> List[Dict[str, Any]]:
        ident = self._identity()
        out: List[Dict[str, Any]] = []
        offset = 0
        for _ in range(MAX_PAGES):
            page = ident.list_whatsapp_messages(conversation_id=conversation_id, limit=PAGE, offset=offset) or []
            rows = [as_row(m) for m in page]
            seen = {r["id"] for r in out}
            out.extend(r for r in rows if r["at"] > after and r["id"] not in seen)
            # Pages come newest first; once a page reaches the cursor, the rest is older still.
            if len(page) < PAGE or (rows and min(r["at"] for r in rows) <= after):
                break
            offset += PAGE
        return out


def _media_word(item: Any) -> str:
    ctype = str(_f(item, "content_type") or "").lower()
    name = " ".join(str(_f(item, "filename") or "").split())[:120]
    if ctype.startswith("image/"):
        word = "photo"
    elif ctype.startswith("audio/"):
        word = "voice note"
    elif ctype.startswith("video/"):
        word = "video"
    else:
        word = "file"
    return f"{word}: {name}" if name and word != "photo" else word


def as_row(m: Any) -> Dict[str, Any]:
    """One Inkbox WhatsApp message as the plain row a sweep works on."""
    mentions = []
    for item in _f(m, "mentions") or []:
        mentions.append({"text": str(_f(item, "text") or ""), "phone_number": str(_f(item, "phone_number") or ""),
                         "is_agent": _f(item, "is_agent") is True})
    return {
        "id": str(_f(m, "id", "")),
        "at": _ts(_f(m, "created_at")),
        "said_at": _ts(_f(m, "source_at")) or _ts(_f(m, "created_at")),
        "direction": _enum(_f(m, "direction")),
        "sender": str(_f(m, "sender_number") or ""),
        "text": str(_f(m, "content") or ""),
        "media": [_media_word(x) for x in _f(m, "media") or []],
        "mentions": mentions,
        "status": _enum(_f(m, "status")),
        "blocked": _f(m, "is_blocked") is True,
    }


# --- names -----------------------------------------------------------------------------------------

class Names:
    """Who a number is, as the gateway knows it; the number itself when nobody does."""

    def __init__(self, store: Any = None, assistant: str = ""):
        self.store = store
        self.assistant = assistant or os.getenv("ASSISTANT_NAME") or ASSISTANT
        self._cache: Dict[str, str] = {}

    def of(self, number: str) -> str:
        number = " ".join(str(number or "").split())
        if not number:
            return "someone"
        if number not in self._cache:
            name = ""
            if self.store is not None:
                try:
                    from .console import api as capi
                    name = capi._phone_name(self.store, number)
                except Exception:  # noqa: BLE001 - a name is a nicety; the words still go in
                    name = ""
            self._cache[number] = name or number
        return self._cache[number]

    def note(self, number: str, title: str, chat_id: str) -> None:
        """A group sender nobody knows is kept for the Contacts lookup, as a live overheard one is."""
        if self.store is None or not number or self.of(number) != number:
            return
        try:
            from .gate import heardnames
            heardnames.note(self.store, number, title=title, chat_id=chat_id)
        except Exception:  # noqa: BLE001
            logger.debug("[whatsapp-ledger] could not keep a sender's number", exc_info=True)


def words(row: Dict[str, Any], names: Names) -> str:
    """The message's words with @<digits> mentions as names, then its files: "[photo]"."""
    text = str(row.get("text") or "")
    for item in sorted(row.get("mentions") or [], key=lambda i: len(i.get("text") or ""), reverse=True):
        token = item.get("text") or ""
        if not re.fullmatch(r"@[0-9]+", token):
            continue
        who = names.assistant if item.get("is_agent") else names.of(item.get("phone_number") or "")
        text = re.sub(re.escape(token) + r"(?![0-9])", "@" + who, text)
    text = " ".join(text.split())
    files = " ".join(f"[{w}]" for w in row.get("media") or [])
    return (text + " " + files).strip() if files else text


def keep(row: Dict[str, Any]) -> bool:
    """A message that was said in the chat: not one Inkbox blocked, not a send that failed."""
    if row.get("blocked"):
        return False
    if row.get("direction") == "outbound" and row.get("status") in ("failed", "rejected", "canceled", "cancelled"):
        return False
    return True


def ledger_messages(rows: List[Dict[str, Any]], names: Names) -> List[Dict[str, Any]]:
    """Rows (oldest first) as the account ledger's message shape: {id, at, sender_name, text, media},
    plus "_rec" (when Inkbox recorded it, the cursor's clock). A message keep() refuses has no text, so it
    is passed over in the transcript while the cursor still moves past it."""
    out = []
    for r in rows:
        who = names.assistant if r.get("direction") == "outbound" else names.of(r.get("sender") or "")
        out.append({"id": r["id"], "at": r.get("said_at") or r["at"], "_rec": r["at"], "sender_name": who,
                    "text": words(r, names) if keep(r) else "", "media": ""})
    return out


def title_of(conv: Dict[str, Any], names: Names) -> str:
    if conv.get("is_group"):
        return " ".join(str(conv.get("group_name") or "").split()) or "a WhatsApp group"
    return names.of(conv.get("remote_number") or "")


def episode(conv: Dict[str, Any], title: str, run: List[Dict[str, Any]], chat_id: str) -> Optional[Dict[str, Any]]:
    """One run of one conversation's messages as the body Graphiti's POST /messages takes; None when
    it has no words."""
    lines = [ln for ln in (accountledger._line(m) for m in run) if ln]
    if not lines:
        return None
    where = f"group chat {title}" if conv.get("is_group") else f"direct chat with {title}"
    day = accountledger._local(run[0]["at"]).strftime("%Y-%m-%d")
    body = f"WhatsApp {where}, {day} (times US Eastern):\n" + "\n".join(lines)
    label = f"chat:{chat_id}" if chat_id else "owner"
    first, last = int(run[0]["at"]), int(run[-1]["at"])
    # The graph learns from the whole transcript; the episode keeps a pointer to the conversation (its messages are
    # also the gateway's own stored rows of that chat, which is where the pointer opens).
    pointer = graphmem.mempointer.build(
        "whatsapp", connection="line", ids={"conversation": conv_key(conv["id"]), "first": first, "last": last},
        at=float(run[0]["at"]), who=[str(m.get("sender_name") or "") for m in run if str(m.get("text") or "").strip()],
        title=where, gist=graphmem.mempointer.gist_of(lines[0].split(": ", 1)[-1]))
    return {"group_id": graphmem.SHARED_GROUP, "messages": [graphmem.mempointer.attach({
        "content": body, "role_type": "user", "role": f"WhatsApp {where}",
        "timestamp": datetime.fromtimestamp(float(run[0]["at"]), tz=timezone.utc).isoformat(),
        "name": f"wa-{conv_key(conv['id'])}-{first}-{last}",
        "source_description": f"{OWNER_FIRST}'s assistant's WhatsApp line, {where}, {day}; "
                              + graphmem.brainaccess.label_text(label),
    }, "wa", pointer)]}


# --- one item per message --------------------------------------------------------------------------
# The gateway stores every message of a chat it has (whatsapp.py: answered or only overheard) as its own row, and each
# row is its own memory episode (msg-<row>, gate/graphmem.py). A day transcript of the same messages would be the
# same words a second time. So a run is written as a transcript only when its messages are NOT all stored row by row:
# the conversation has no gateway chat, or any message with words has no stored row of that chat, from STORED_BEFORE_S
# before to STORED_AFTER_S after the time it was said, holding the same words (a message that never reached the
# gateway, a file the row names differently, a mention written another way).
STORED_BEFORE_S = 120.0
STORED_AFTER_S = 900.0


def row_said(text: Any) -> List[str]:
    """What a stored row of a chat said, as the forms a ledger line is compared with: its words without the bridge's
    group marker, and those without an overheard "<sender>: " in front. Whitespace as single spaces."""
    from .gate.ownertext import split_group_tag
    _group, _, body = split_group_tag(str(text or ""))
    body = " ".join(body.split())
    out = [body]
    m = re.match(r"[^:]{1,80}: (.+)$", body)
    if m:
        out.append(m.group(1).strip())
    return [w for w in out if w]


def rows_hold(store: Any, chat_id: str, said: List[Any], since: float, until: float) -> bool:
    """Whether every message in `said` ((time, words) pairs) is a stored row of `chat_id` with the same words, said
    within the window above. False when there is no store, no chat or nothing to compare."""
    if store is None or not chat_id or not said:
        return False
    from .gate import episodes
    try:
        rows = episodes.message_rows(store, chats=[chat_id], since=since - STORED_BEFORE_S,
                                     until=until + STORED_AFTER_S, limit=2000)
    except Exception:  # noqa: BLE001 - not known: the transcript is written
        return False
    stored = [(float(r.get("created_at") or 0), set(row_said(r.get("text")))) for r in rows]
    for at, words_ in said:
        w = " ".join(str(words_ or "").split())
        if not w:
            continue
        if not any(at - STORED_BEFORE_S <= t <= at + STORED_AFTER_S and w in forms for t, forms in stored):
            return False
    return True


def stored_row_by_row(store: Any, chat_id: str, run: List[Dict[str, Any]]) -> bool:
    """Whether a run's messages are all the gateway's own stored rows of its chat (see above)."""
    said = [(float(m["at"]), m.get("text") or "") for m in run if str(m.get("text") or "").strip()]
    if not said:
        return False
    return rows_hold(store, chat_id, said, min(a for a, _ in said), max(a for a, _ in said))


# --- one sweep -------------------------------------------------------------------------------------

def _post(payload: Dict[str, Any]) -> bool:
    return graphmem.write_now(payload)


async def sweep(reader: Reader, state: Dict[str, Any], *, store: Any = None,
                chats: Optional[Dict[str, str]] = None,
                post: Callable[[Dict[str, Any]], bool] = _post, now: Optional[float] = None) -> Dict[str, Any]:
    """Write what is new in every conversation. Mutates and returns `state`; this sweep's counts are
    under state["last"]. `chats` maps a conversation id to the gateway chat it is (Store.whatsapp_chats)."""
    now = time.time() if now is None else now
    counts = {"chats": 0, "episodes": 0, "messages": 0, "errors": 0, "at": now}
    state["last"] = counts
    if graphmem.backend() == graphmem.TEAM_BRAIN:
        return state
    chats = dict(chats or {})
    names = Names(store)
    convs = await asyncio.to_thread(reader.conversations)
    access = {}
    for conv in convs:
        title = title_of(conv, names)
        if accountledger.excluded(title) or accountledger.excluded(conv.get("group_name") or ""):
            continue
        access[conv_key(conv["id"])] = {"chat": chats.get(conv["id"], ""), "title": title,
                                       "group": bool(conv.get("is_group"))}
    # Written before anything else, so reads follow the chats at once (gate/brainaccess.py).
    state["access"] = access
    graphmem.brainaccess.clear_cache()
    budget = MAX_EPISODES_PER_SWEEP
    for conv in convs:
        if budget <= 0:
            break
        key = conv_key(conv["id"])
        if key not in access:
            continue
        cur = state["cursors"].get(conv["id"]) or {}
        after = float(cur.get("at") or 0)
        done = set(cur.get("ids") or [])
        if conv.get("latest_at") and float(conv["latest_at"]) < after:
            continue
        try:
            rows = await asyncio.to_thread(reader.messages, conv["id"], after - 1)
        except Exception as exc:  # noqa: BLE001 - one conversation failing never stops the others
            counts["errors"] += 1
            logger.warning("[whatsapp-ledger] could not read a conversation (%s)", type(exc).__name__)
            continue
        rows = sorted((r for r in rows if r["at"] > after or (r["at"] >= after and r["id"] not in done)),
                      key=lambda r: (r["at"], r["id"]))
        if not rows:
            continue
        counts["chats"] += 1
        title, chat_id = access[key]["title"], access[key]["chat"]
        if conv.get("is_group"):
            for r in rows:
                if r.get("direction") == "inbound":
                    names.note(r.get("sender") or "", title, chat_id)
        written = 0
        for run in accountledger.chunks(ledger_messages(rows, names)):
            if budget <= 0 or written >= MAX_EPISODES_PER_CHAT:
                break
            ep = episode(conv, title, run, chat_id)
            if ep is not None and stored_row_by_row(store, chat_id, run):
                counts["stored"] = counts.get("stored", 0) + 1     # its messages are each their own episode already
                ep = None
            if ep is not None:
                try:
                    ok = await asyncio.to_thread(post, ep)
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    counts["errors"] += 1
                    break       # the cursor stays before this run; the next sweep retries it
                written += 1
                budget -= 1
                counts["episodes"] += 1
            counts["messages"] += len(run)
            last_at = max(m["_rec"] for m in run)
            at_last = {m["id"] for m in run if m["_rec"] == last_at}
            prev = set(cur.get("ids") or []) if float(cur.get("at") or 0) == last_at else set()
            cur = {"at": last_at, "ids": sorted(prev | at_last)}
            state["cursors"][conv["id"]] = cur
    return state


async def run(store_fn: Callable[[], Any], identity_fn: Callable[[], Any], reader: Optional[Reader] = None) -> None:
    """The background loop the gateway starts; never raises."""
    reader = reader or InkboxReader(identity_fn)
    every = DEFAULT_EVERY
    try:
        every = max(60.0, float(os.getenv("WHATSAPP_LEDGER_EVERY") or DEFAULT_EVERY))
    except ValueError:
        pass
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            store = store_fn()
            if enabled():
                chats = {}
                if store is not None and hasattr(store, "whatsapp_chats"):
                    chats = await asyncio.to_thread(store.whatsapp_chats)
                state = load_state()
                await sweep(reader, state, store=store, chats=chats)
                save_state(state)
                graphmem.brainaccess.clear_cache()
                c = state.get("last") or {}
                logger.info("[whatsapp-ledger] sweep: %d chat(s) with news, %d episode(s), %d message(s), %d error(s)",
                            c.get("chats", 0), c.get("episodes", 0), c.get("messages", 0), c.get("errors", 0))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the ledger must never take the gateway down
            logger.warning("[whatsapp-ledger] sweep failed: %s", type(exc).__name__)
        await asyncio.sleep(every)
