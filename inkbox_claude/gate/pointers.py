"""Episodes that point to where their words live.

The owner's rule (2026-12-18): memory holds only what cannot be looked up again. A thing that already lives somewhere
else is kept as a pointer to it, never as a second copy that goes stale. Long-term memory is still Graphiti's graph
(gate/graphmem.py): an episode is still an episode, and the graph still reads every word of it once, to learn its facts
and entities exactly as before. What changes is what the episode keeps afterwards: a short readable line (who, where,
when, the title or subject) and its holder, the place its words live. Facts keep pointing at their episode.

Where the words of each kind live (its holder):

  msg-<id>-<hex>          the gateway's `messages` table row (the bot's own chats, groups it only overheard, call
                          transcripts, its own sends): Blatbot is the source or holds the only copy. The hex part names
                          the chat, the kind and the words, so a new name never repeats (row ids restarted once; a row
                          written twice, as an added message or a send kept again, has two different names).
  tgacct-<chat>-<a>-<b>   the owner's own Telegram account (read again through the account ledger's read-only reader).
  gmail-<account>-<id>    the watched mailbox (read again by the message id).
  wa-<key>-<a>-<b>        the WhatsApp line's history at Inkbox (read again through the ledger's read-only reader).
  granola-<id>            the gateway's `meeting_notes` row, which is the one copy inside Blatbot; Granola itself
                          holds the original.
  text-<id>               the gateway's `saved_texts` row.
  claude-<session>-<a>-<b> the owner's Claude Code session files.
  dream-<id>              the `dream_changes` row of the correction.

How a write works: the gateway sends the episode as before, plus `pointer` (the line) and `holder` (where its words
live). The graph service (its wrapper's part of this change) learns from the full text, then keeps only the line and the
holder on the episode, a few episodes later so the next ones still read the words as their context. A service that has
not been given its part answers /healthcheck without `pointers`; then the gateway sends exactly what it sent before and
nothing here changes anything (on()).

How a read works: gate/episodes.py opens a pointer episode from its holder (open_content) and shows it exactly as an
episode whose words the graph held. When the holder no longer has it, the episode says so in plain words, with its line
and what was learned from it. Old episodes (no holder) keep their words in the graph and read exactly as before.

  MEMORY_POINTERS           the switch, on unless set to 0 / off / false / no.
  MEMORY_POINTER_KINDS      which kinds are kept as pointers, comma-separated (default: the kinds whose words stay in a
                            gateway table: message, run, text, granola). The others, read from an outside system:
                            mail, telegram, whatsapp; and dream, claude. A kind not listed is written and read exactly
                            as before this change. "run" is a finished run's line in its chat (run_note).
  MEMORY_POINTER_CONFIRM_S  how long a blocking write waits for its episode to appear in the graph (default 60). Nothing
                            on the path that answers a chat message waits on it (savedtexts.save hands the write to a
                            thread of its own; store.add_message only reads the last known answer, on(cached=True)).

`python -m inkbox_claude.gate.pointers pointer-preview` counts, read-only, what a later change to the existing
episodes would do: per kind, how many would become pointers, how many of a sample are readable at their holder now, the
characters the graph would stop holding, and the repeated names. Counts and kinds only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

SWITCH = "MEMORY_POINTERS"
KINDS_ENV = "MEMORY_POINTER_KINDS"
ALL_KINDS = ("message", "run", "text", "granola", "dream", "mail", "telegram", "whatsapp", "claude")
DEFAULT_KINDS = ("message", "run", "text", "granola")     # words kept in a gateway table: these go first
CONFIRM_ENV = "MEMORY_POINTER_CONFIRM_S"
DEFAULT_CONFIRM_S = 60.0
READY_TTL_S = 300.0           # how long one answer of the graph service about its part is trusted
POINTER_CHARS = 800           # the most a pointer line may hold
OPEN_TIMEOUT_S = 25.0         # one read at a holder
OPEN_CACHE_S = 600.0          # a read at a holder is reused this long (the console opens an episode, then its parts)
OPEN_CACHE_MAX = 200
TZ = ZoneInfo("America/New_York")

OK, GONE, UNAVAILABLE = "ok", "gone", "unavailable"

# The plain words an episode says when its words cannot be shown (never ids, never JSON).
GONE_WORDS = {
    "telegram": "This conversation is no longer in Telegram.",
    "whatsapp": "This conversation is no longer in the WhatsApp history.",
    "mail": "This email is no longer in the mailbox.",
    "message": "This message is no longer kept.",
    "granola": "This meeting note is no longer kept.",
    "text": "This text is no longer kept.",
}
UNAVAILABLE_WORDS = {
    "telegram": "Telegram could not be read just now.",
    "whatsapp": "The WhatsApp history could not be read just now.",
    "mail": "The mailbox could not be read just now.",
}

_TG_NAME = re.compile(r"tgacct-(-?\d+)-(\d+)-(\d+)")
_WA_NAME = re.compile(r"wa-([0-9a-f]{12})-(\d+)-(\d+)")
_MAIL_NAME = re.compile(r"gmail-([0-9a-f]{16})-(.+)")
_NOTE_NAME = re.compile(r"granola-([A-Za-z0-9_-]{4,80})")
_TEXT_NAME = re.compile(r"text-(\d{1,12})")
_DREAM_NAME = re.compile(r"dream-(\d{1,12})")
_CLAUDE_NAME = re.compile(r"claude-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-\d+-\d+")
_PLAIN_MSG = re.compile(r"msg-(\d{1,11})")
_LINE = re.compile(r"^\[(\d{1,2}:\d{2})\] ([^:\n]{1,120}): ")
_CHAT_LABEL = re.compile(r";\s*access chat:(.+?)\s*$")


# ---- is it on ---------------------------------------------------------------------------------------------------------
def switch_on() -> bool:
    return (os.getenv(SWITCH) or "1").strip().lower() not in ("0", "false", "off", "no")


_ready: Dict[str, Any] = {"at": -1e9, "value": False}
_ready_lock = threading.Lock()


def wrapper_ready(refresh: bool = False, cached: bool = False) -> bool:
    """Whether the graph service has been given its part (its /healthcheck says `pointers`). The last real answer is
    kept: a failed check (the service down, a timeout) leaves it as it was, so an outage never flips how episodes are
    written; before any answer it is False, which is exactly today's behaviour. cached: the last answer only, never a
    call (a caller on the path that answers a chat message; the graph writer's own thread keeps the answer fresh)."""
    from . import graphmem
    if graphmem.backend() != "graphiti" or not graphmem.base_url():
        return False
    now = time.monotonic()
    with _ready_lock:
        if cached or (not refresh and now - _ready["at"] < READY_TTL_S):
            return bool(_ready["value"])
    try:
        res = graphmem._get("/healthcheck", 5.0) or {}
        value = int(res.get("pointers") or 0) >= 1
    except Exception as exc:  # noqa: BLE001 - unknown: keep the last real answer, ask again in a minute
        graphmem._log_error("pointer check", exc)
        with _ready_lock:
            _ready["at"] = now - READY_TTL_S + 60.0
            return bool(_ready["value"])
    with _ready_lock:
        _ready.update(at=now, value=value)
    return value


def on(cached: bool = False) -> bool:
    """Episodes may be written as pointers: the switch is on and the graph service has its part. Which kinds: kind_on."""
    return switch_on() and wrapper_ready(cached=cached)


def kinds() -> Tuple[str, ...]:
    """The kinds kept as pointers (MEMORY_POINTER_KINDS; unset: DEFAULT_KINDS). Unknown words are left out."""
    raw = os.getenv(KINDS_ENV)
    if raw is None:
        return DEFAULT_KINDS
    listed = [w.strip().lower() for w in raw.replace(";", ",").split(",") if w.strip()]
    if "all" in listed:
        return ALL_KINDS
    return tuple(k for k in ALL_KINDS if k in listed)


def kind_on(kind: str, cached: bool = False) -> bool:
    """This kind is kept as a pointer now: listed, and on()."""
    return kind in kinds() and on(cached=cached)


_PREFIX_KIND = (("msg-", "message"), ("tgacct-", "telegram"), ("gmail-", "mail"), ("wa-", "whatsapp"),
                ("granola-", "granola"), ("text-", "text"), ("dream-", "dream"), ("claude-", "claude"))


def kind_of(name: Any) -> str:
    """The kind an episode name is (a key of MEMORY_POINTER_KINDS), or ""."""
    n = str(name or "")
    return next((k for p, k in _PREFIX_KIND if n.startswith(p)), "")


def confirm_s() -> float:
    try:
        return max(0.0, float(os.getenv(CONFIRM_ENV) or DEFAULT_CONFIRM_S))
    except ValueError:
        return DEFAULT_CONFIRM_S


# ---- the write side: each message's holder, line and name -----------------------------------------------------------
def _when(ts: Any) -> str:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M")


def _one_line(text: Any, n: int = 200) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def message_chat(source_description: Any) -> str:
    """The chat a msg- episode was said in, from the access label its source description ends with."""
    m = _CHAT_LABEL.search(str(source_description or ""))
    return m.group(1).strip() if m else ""


def message_name(message_id: int, chat: str, role_type: str, content: str) -> str:
    """A stored message's episode name that never repeats: its row, then 8 hex digits of its chat, kind and words."""
    digest = hashlib.sha1(f"{chat}\x1f{role_type}\x1f{content}".encode("utf-8")).hexdigest()[:8]
    return f"msg-{int(message_id)}-{digest}"


def _transcript_line(content: str) -> str:
    """A ledger transcript (Telegram, WhatsApp) as its header line and how many messages, when and from whom."""
    lines = str(content or "").split("\n")
    head = lines[0].strip() if lines else ""
    said = [m for m in (_LINE.match(ln.strip()) for ln in lines[1:]) if m]
    if not said:
        return head
    who: List[str] = []
    for m in said:
        if m.group(2).strip() not in who:
            who.append(m.group(2).strip())
    span = said[0].group(1) if said[0].group(1) == said[-1].group(1) else f"{said[0].group(1)} to {said[-1].group(1)}"
    names = ", ".join(who[:6]) + (f" and {len(who) - 6} more" if len(who) > 6 else "")
    return f"{head}\n{len(said)} message{'s' if len(said) != 1 else ''}, {span}, from {names}"


def describe(msg: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]], str]:
    """(name, holder, line) for one message of a POST /messages body. holder None: its words stay in the graph (a kind
    whose words live nowhere else, or a message with no stored row)."""
    name = str(msg.get("name") or "")
    content = str(msg.get("content") or "")
    when = _when(msg.get("timestamp"))
    m = _PLAIN_MSG.fullmatch(name)
    if m:
        chat = message_chat(msg.get("source_description"))
        if not chat:
            return name, None, ""
        role_type = str(msg.get("role_type") or "")
        descr = str(msg.get("source_description") or "")
        group = re.search(r"group chat ([^,;]+)", descr)
        mode = re.search(r", over ([A-Za-z0-9_-]+)", descr)
        where = f"group chat {group.group(1).strip()}" if group else "a direct chat"
        who = str(msg.get("role") or ("a record" if role_type == "system" else "someone"))
        line = f"{who} in {where}" + (f" over {mode.group(1)}" if mode else "") + (f", {when}" if when else "")
        holder = {"kind": "message", "id": int(m.group(1)), "chat": chat, "role": role_type}
        return message_name(int(m.group(1)), chat, role_type, content), holder, line
    m = _TG_NAME.fullmatch(name)
    if m:
        return name, {"kind": "telegram", "chat": m.group(1), "first": int(m.group(2)), "last": int(m.group(3))}, \
            _transcript_line(content)
    m = _WA_NAME.fullmatch(name)
    if m:
        return name, {"kind": "whatsapp", "conv": m.group(1), "first": int(m.group(2)), "last": int(m.group(3))}, \
            _transcript_line(content)
    m = _MAIL_NAME.fullmatch(name)
    if m:
        head = content.split("\n\n", 1)[0]
        head = "\n".join(ln for ln in head.split("\n") if ln.strip() and not re.fullmatch(r"[A-Za-z]+:", ln.strip()))
        return name, {"kind": "mail", "account": m.group(1), "id": m.group(2)}, head
    m = _NOTE_NAME.fullmatch(name)
    if m:
        return name, {"kind": "granola", "note": m.group(1)}, content.split("\n\n", 1)[0]
    m = _TEXT_NAME.fullmatch(name)
    if m:
        title = content.split("\n", 1)[0]
        return name, {"kind": "text", "id": int(m.group(1))}, \
            f"{_one_line(title) or 'A text'}, kept word for word" + (f", {when}" if when else "")
    m = _DREAM_NAME.fullmatch(name)
    if m:
        return name, {"kind": "dream", "id": int(m.group(1))}, \
            f"A correction by {msg.get('role') or 'the owner'}" + (f", {when}" if when else "")
    if _CLAUDE_NAME.fullmatch(name):
        lines = content.split("\n")
        facts = sum(1 for ln in lines[1:] if ln.startswith("- "))
        return name, {"kind": "claude", "name": name}, \
            (lines[0] if lines else "A Claude Code session") + f"\n{facts} thing{'s' if facts != 1 else ''} learned"
    return name, None, ""


def listed(msg: Dict[str, Any], listed_kinds: Optional[Tuple[str, ...]] = None) -> bool:
    """Whether this message's kind is one kept as a pointer (MEMORY_POINTER_KINDS)."""
    return kind_of(msg.get("name")) in (kinds() if listed_kinds is None else listed_kinds)


def wire(payload: Dict[str, Any], pointing: bool, listed_kinds: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
    """The body sent to POST /messages. pointing False: the payload exactly as built (today's body). True: each message
    of a listed kind (MEMORY_POINTER_KINDS) with a holder gets its unique name, `holder` (JSON text) and `pointer` (its
    line); the words still go in `content`, since the graph learns from them once. Any other message goes as built."""
    if not pointing:
        return payload
    out = dict(payload)
    msgs = []
    for msg in payload.get("messages") or []:
        msg = dict(msg)
        if listed(msg, listed_kinds):
            name, holder, line = describe(msg)
            if holder is not None and line.strip():
                msg.update(name=name, holder=json.dumps(holder, sort_keys=True), pointer=line.strip()[:POINTER_CHARS])
        msgs.append(msg)
    out["messages"] = msgs
    return out


# ---- the read side: an episode's words from its holder ----------------------------------------------------------------
def holder_of(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The holder an episode row of the graph carries (memgraph's `holder` column), or None for an episode that keeps
    its own words (every episode written before this change)."""
    raw = row.get("holder") if isinstance(row, dict) else None
    if not raw:
        return None
    try:
        holder = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        return None
    return holder if isinstance(holder, dict) and holder.get("kind") else None


_loop: Dict[str, Any] = {"loop": None, "identity": None}


def bind(loop: Optional[asyncio.AbstractEventLoop] = None, whatsapp_identity: Optional[Callable[[], Any]] = None) -> None:
    """The gateway's own event loop (a holder read from a console or tool thread runs on it, so it shares the readers'
    locks) and its WhatsApp identity (the WhatsApp history's reader)."""
    if loop is not None:
        _loop["loop"] = loop
    if whatsapp_identity is not None:
        _loop["identity"] = whatsapp_identity


def _run(make: Callable[[], Any], timeout: float = OPEN_TIMEOUT_S) -> Any:
    """Run one coroutine to its end from a plain (non-loop) thread: on the gateway's loop when one is bound and running,
    else on a loop of this thread's own (the preview command). Raises on failure or timeout."""
    loop = _loop.get("loop")
    if loop is not None and loop.is_running():
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise RuntimeError("a holder read cannot block the gateway's own loop")
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(make(), timeout), loop).result(timeout + 5.0)
    return asyncio.run(asyncio.wait_for(make(), timeout))


_cache: "OrderedDict[str, Tuple[float, Tuple[str, str]]]" = OrderedDict()
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _header(pointer: str) -> str:
    return str(pointer or "").split("\n", 1)[0].strip()


def _telegram(holder: Dict[str, Any], pointer: str) -> Tuple[str, str]:
    from .. import accountledger
    chat, first, last = str(holder.get("chat") or ""), int(holder.get("first") or 0), int(holder.get("last") or 0)
    if not chat or not first or last < first:
        return GONE, ""
    reader = _readers.get("telegram") or accountledger.SubprocessReader()
    chat_id: Any = int(chat) if re.fullmatch(r"-?\d+", chat) else chat
    msgs = _run(lambda: reader.read(chat_id, first - 1, min(1000, last - first + 50)))
    run = sorted((m for m in msgs or [] if first <= int(m.get("id") or 0) <= last), key=lambda m: int(m["id"]))
    lines = [ln for ln in (accountledger._line(m) for m in run) if ln]
    if not lines:
        return GONE, ""
    return OK, _header(pointer) + "\n" + "\n".join(lines)


def _whatsapp(holder: Dict[str, Any], pointer: str, store: Any) -> Tuple[str, str]:
    from .. import accountledger, whatsappledger
    key, first, last = str(holder.get("conv") or ""), int(holder.get("first") or 0), int(holder.get("last") or 0)
    reader = _readers.get("whatsapp")
    if reader is None:
        ident = _loop.get("identity")
        if ident is None:
            return UNAVAILABLE, ""
        reader = whatsappledger.InkboxReader(ident)
    state = whatsappledger.load_state()
    conv = next((c for c in (state.get("cursors") or {}) if whatsappledger.conv_key(c) == key), "")
    if not conv:
        conv = next((c["id"] for c in reader.conversations() if whatsappledger.conv_key(c["id"]) == key), "")
    if not conv:
        return GONE, ""
    # The name's times are when each message was said; Inkbox lists by when it was recorded, which is never earlier.
    rows = sorted(reader.messages(conv, first - 1), key=lambda r: (r["at"], r["id"]))
    run = [m for m in whatsappledger.ledger_messages(rows, whatsappledger.Names(store))
           if first <= int(float(m.get("at") or 0)) <= last]
    lines = [ln for ln in (accountledger._line(m) for m in run) if ln]
    if not lines:
        return GONE, ""
    return OK, _header(pointer) + "\n" + "\n".join(lines)


def _mail(holder: Dict[str, Any]) -> Tuple[str, str]:
    from .. import mailledger
    from . import originals
    key, mid = str(holder.get("account") or ""), str(holder.get("id") or "")
    found = next(((s, a) for s, a in mailledger.accounts() if mailledger.account_key(s, a) == key), None)
    if found is None or not mid:
        return UNAVAILABLE if found is None else GONE, ""
    server, account = found
    call = _readers.get("mail") or originals._feed_call
    raw = _run(lambda: call(f"mcp__{server}__get_gmail_messages_content_batch",
                            {"user_google_email": account, "message_ids": [mid], "format": "full", "body_format": "text"}))
    rows = [r for r in originals._rows(raw) if str(r.get("id") or r.get("message_id") or "") == mid and not r.get("error")]
    if not rows:
        return GONE, ""
    ep = mailledger.episode(server, account, rows[0])
    return (OK, ep["messages"][0]["content"]) if ep else (GONE, "")


# Tests (and the preview's dry runs) put their own readers here: {"telegram": ..., "whatsapp": ..., "mail": call}.
_readers: Dict[str, Any] = {}


def set_reader(kind: str, reader: Any) -> None:
    if reader is None:
        _readers.pop(kind, None)
    else:
        _readers[kind] = reader
    clear_cache()


def open_content(name: str, holder: Dict[str, Any], pointer: str, store: Any = None) -> Tuple[str, str]:
    """(state, words) of one pointer episode read at its holder, in the very form its words had in the graph, so the
    episode reads as before: OK with the words, GONE when the holder no longer has it, UNAVAILABLE when the holder
    could not be read just now. Never raises. Reused for OPEN_CACHE_S."""
    kind = str((holder or {}).get("kind") or "")
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < OPEN_CACHE_S:
            _cache.move_to_end(name)
            return hit[1]
    try:
        if kind == "telegram":
            got = _telegram(holder, pointer)
        elif kind == "whatsapp":
            got = _whatsapp(holder, pointer, store)
        elif kind == "mail":
            got = _mail(holder)
        else:
            got = (UNAVAILABLE, "")      # the table kinds are read from their rows by gate/episodes.py itself
    except Exception as exc:  # noqa: BLE001 - a holder that cannot be read says so; it never fails the read
        logger.info("[pointers] %s could not be read at its holder: %s", kind or "an episode", type(exc).__name__)
        got = (UNAVAILABLE, "")
    if got[0] != UNAVAILABLE:
        with _cache_lock:
            _cache[name] = (now, got)
            while len(_cache) > OPEN_CACHE_MAX:
                _cache.popitem(last=False)
    return got


# ---- finding by words: the source is asked, for a search only ---------------------------------------------------------
# A pointer episode keeps only its line, so a word search over the graph finds it only by words of its line. For a word
# search (never a list), each outside kind kept as pointers is also asked through the connection that already reads it:
#   mail       the mailbox's own search (Gmail search: every word of the mail, sender, subject), each ledger mailbox;
#   telegram   Telegram's own message search, in each chat the account ledger writes (the same read-only reader);
#   whatsapp   no word search: the line's history at Inkbox lists by conversation and date only. Not asked; this is why
#              whatsapp is not in DEFAULT_KINDS.
SEARCHABLE = ("mail", "telegram")
SEARCH_LIMIT = 20


def _mail_search(q: str) -> List[str]:
    from .. import mailledger
    from . import originals
    call = _readers.get("mail_search") or _readers.get("mail") or originals._feed_call
    names: List[str] = []
    for server, account in mailledger.accounts():
        try:
            raw = _run(lambda: call(f"mcp__{server}__search_gmail_messages",
                                    {"user_google_email": account, "query": q, "page_size": SEARCH_LIMIT}))
            ids, _ = mailledger.search_page(str(raw or ""))
        except Exception as exc:  # noqa: BLE001 - one mailbox not answering leaves the others
            logger.info("[pointers] a mailbox could not be searched: %s", type(exc).__name__)
            continue
        key = mailledger.account_key(server, account)
        names += [f"gmail-{key}-{mid}" for mid in ids]
    return names


def _telegram_search(q: str, chat: str = "") -> List[str]:
    from .. import accountledger
    from ..console import memgraph
    chats = [chat] if chat else sorted(str(c) for c in (accountledger.load_state().get("chats") or {}))
    if not chats:
        return []
    reader = _readers.get("telegram") or accountledger.SubprocessReader()
    ids = {str(k): v for k, v in (_run(lambda: reader.search([int(c) if re.fullmatch(r"-?\d+", c) else c for c in chats],
                                                             q, SEARCH_LIMIT)) or {}).items()}
    names: List[str] = []
    for c, found in ids.items():
        if not found:
            continue
        for name in memgraph.episode_names(f"tgacct-{c}-"):
            m = _TG_NAME.fullmatch(name)
            if m and any(int(m.group(2)) <= int(i) <= int(m.group(3)) for i in found):
                names.append(name)
    return names


def search_sources(q: str, *, chat: str = "", mail: bool = True) -> List[str]:
    """The graph episode names the sources' own word searches find for `q`: mail and Telegram, each only when it is a
    kind kept as pointers. chat: only that Telegram chat (its id), and no mail. Never raises; a source that cannot be
    asked adds nothing. The caller decides who may read each (episodes.allowed)."""
    q = " ".join(str(q or "").split())[:200]
    if not q:
        return []
    names: List[str] = []
    for kind, ask in (("mail", lambda: [] if chat or not mail else _mail_search(q)),
                      ("telegram", lambda: _telegram_search(q, chat))):
        if not kind_on(kind):
            continue
        try:
            names += ask()
        except Exception as exc:  # noqa: BLE001
            logger.info("[pointers] %s could not be searched: %s", kind, type(exc).__name__)
    return list(dict.fromkeys(names))


def missing_words(kind: str, state: str) -> str:
    """What an episode says when its words cannot be shown: plain words, no ids."""
    if state == UNAVAILABLE:
        return UNAVAILABLE_WORDS.get(kind, "Where this was kept could not be read just now.")
    return GONE_WORDS.get(kind, "This is no longer kept where it was.")


# ---- a finished run's record in its chat ------------------------------------------------------------------------------
RUN_NOTE = re.compile(r"\A(Task #(\d+) [^\n]*)\nResult:\n(.*)\Z", re.S)
RUN_KEPT = "Result: kept with the run"
RUN_KEEP_CHARS = 280          # a result this short is kept in the line whole


def run_note(text: str) -> str:
    """A finished run's line for its chat (manager: "Task #<request> <outcome>: <summary>\\nResult:\\n<result>"): its
    outcome and summary, the opening of the result, and a pointer to the run that keeps the whole result. Any other
    text comes back unchanged."""
    m = RUN_NOTE.match(str(text or ""))
    if not m or len(m.group(3)) <= RUN_KEEP_CHARS:
        return text
    opening = _one_line(m.group(3), RUN_KEEP_CHARS)
    return f"{m.group(1)}\n{RUN_KEPT} (#{m.group(2)}, {len(m.group(3))} characters). It opened: {opening}"


def run_of(text: str) -> Optional[int]:
    """The request a shortened run line points to, or None."""
    m = re.match(r"\ATask #(\d+) [^\n]*\n" + re.escape(RUN_KEPT) + r" \(#(\d+),", str(text or ""))
    return int(m.group(2)) if m else None


def run_result(store: Any, request_id: int) -> str:
    """A run's whole result from the run's own record: its done or failed ledger line (what the run's task holds), else
    its raw output. "" when neither is kept."""
    try:
        with store._lock:
            ev = store._db.execute(
                "SELECT text FROM task_events WHERE request_id=? AND kind IN ('done','failed') ORDER BY id DESC LIMIT 1",
                (int(request_id),)).fetchone()
        if ev and str(ev["text"] or "").strip():
            text = str(ev["text"])
            req = store.get_request(int(request_id))
            head = f"{req.summary} -> " if req is not None and req.summary else ""
            return text[len(head):] if head and text.startswith(head) else text
        req = store.get_request(int(request_id))
        return str(getattr(req, "raw_output", "") or "") if req is not None else ""
    except Exception as exc:  # noqa: BLE001
        logger.info("[pointers] a run's result could not be read: %s", type(exc).__name__)
        return ""


# ---- the read-only preview --------------------------------------------------------------------------------------------
KINDS = (("message", "msg-"), ("telegram", "tgacct-"), ("mail", "gmail-"), ("whatsapp", "wa-"), ("granola", "granola-"),
         ("text", "text-"), ("claude", "claude-"), ("dream", "dream-"))
SAMPLE = 20


def _kind_of(name: str) -> str:
    return next((k for k, p in KINDS if name.startswith(p)), "other")


def _readable_now(store: Any, kind: str, name: str, holder: Optional[Dict[str, Any]], line: str) -> Optional[bool]:
    """Whether one episode's words can be read at its holder right now; None when this kind is not sampled."""
    if holder is None:
        return False
    if kind == "message":
        with store._lock:
            row = store._db.execute("SELECT chat_id FROM messages WHERE id=?", (int(holder["id"]),)).fetchone()
        return row is not None and str(row["chat_id"]) == str(holder.get("chat"))
    if kind == "granola":
        from . import meetingnotes
        return meetingnotes.get(store, str(holder["note"])) is not None
    if kind == "text":
        return store.get_text(int(holder["id"])) is not None
    if kind == "dream":
        try:
            with store._lock:
                return store._db.execute("SELECT 1 FROM dream_changes WHERE id=?", (int(holder["id"]),)).fetchone() is not None
        except Exception:  # noqa: BLE001
            return False
    if kind == "claude":
        return None         # its session files are on the owner's Mac; nothing here reads them back (not sampled)
    if kind == "whatsapp" and _readers.get("whatsapp") is None and _loop.get("identity") is None:
        return None         # the WhatsApp history is read with the gateway's own identity, which only it holds
    state, _ = open_content(name, holder, line, store)
    return state == OK


def preview(store: Any, *, sample: int = SAMPLE, read: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
            readable: Optional[Callable[..., bool]] = None) -> Dict[str, Dict[str, int]]:
    """Per kind, read-only: existing episodes, how many would become pointers (their holder is known), of a sample how
    many are readable at their holder now, the characters the graph would stop holding, and names used more than once.
    `read(statement, params)` runs one read-only graph query (default: the console's graph connection)."""
    import random
    from ..console import memgraph
    if read is None:
        read = _graph_read
    rows = read("MATCH (e:Episodic {group_id: $g}) RETURN e.name AS name, e.content AS content, "
                "e.role AS role, e.source_description AS descr, toString(e.valid_at) AS at",
                {"g": memgraph.group()})
    out: Dict[str, Dict[str, int]] = {}
    seen: Dict[str, int] = {}
    pointable: Dict[str, List[Tuple[str, Dict[str, Any], str]]] = {}
    for r in rows:
        name = str(r.get("name") or "")
        kind = _kind_of(name)
        c = out.setdefault(kind, {"episodes": 0, "would_point": 0, "sampled": 0, "readable": 0, "chars_freed": 0,
                                  "repeated_names": 0})
        c["episodes"] += 1
        seen[name] = seen.get(name, 0) + 1
        content = str(r.get("content") or "")
        msg = {"name": name, "content": content, "timestamp": r.get("at"), "source_description": r.get("descr"),
               "role_type": _role_type(content), "role": content.split(":", 1)[0] if ":" in content[:120] else ""}
        _, holder, line = describe(msg)
        if holder is None or not line.strip():
            continue
        c["would_point"] += 1
        c["chars_freed"] += max(0, len(content) - len(line))
        pointable.setdefault(kind, []).append((name, holder, line))
    for name, n in seen.items():
        if n > 1:
            out[_kind_of(name)]["repeated_names"] += 1
    check = readable or _readable_now
    rng = random.Random(20261218)
    for kind, items in pointable.items():
        for name, holder, line in rng.sample(items, min(sample, len(items))):
            try:
                got = check(store, kind, name, holder, line)
            except Exception as exc:  # noqa: BLE001 - counted as not readable
                logger.info("[pointers] preview read failed for a %s episode: %s", kind, type(exc).__name__)
                got = False
            if got is None:
                break
            out[kind]["sampled"] += 1
            out[kind]["readable"] += 1 if got else 0
    return out


def _role_type(content: str) -> str:
    """The graph keeps "<role>: <words>"; a system record's role is "system record"."""
    return "system" if content.startswith("system record: ") else "user"


def _graph_read(statement: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One read-only query on this bot's graph, through the console's connection. Only MATCH ... RETURN is sent."""
    import base64
    import urllib.request
    from ..console import memgraph
    if not re.match(r"\s*MATCH\b", statement) or re.search(r"\b(CREATE|MERGE|SET|DELETE|REMOVE|DROP|CALL)\b", statement, re.I):
        raise ValueError("read-only queries only")
    base, user, password = memgraph.connection()
    body = json.dumps({"statements": [{"statement": statement, "parameters": params}]}).encode()
    req = urllib.request.Request(base + "/db/neo4j/tx/commit", data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read() or b"{}")
    if data.get("errors"):
        raise RuntimeError("the graph refused the query")
    res = (data.get("results") or [{}])[0]
    cols = res.get("columns") or []
    return [dict(zip(cols, row.get("row") or [])) for row in res.get("data") or []]


def _print_preview(counts: Dict[str, Dict[str, int]]) -> None:
    cols = ("episodes", "would_point", "sampled", "readable", "chars_freed", "repeated_names")
    print("kind".ljust(10) + "".join(c.rjust(16) for c in cols))
    for kind, _ in KINDS + (("other", ""),):
        if kind in counts:
            print(kind.ljust(10) + "".join(str(counts[kind][c]).rjust(16) for c in cols))
    tot = {c: sum(v[c] for v in counts.values()) for c in cols}
    print("total".ljust(10) + "".join(str(tot[c]).rjust(16) for c in cols))


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python -m inkbox_claude.gate.pointers")
    p.add_argument("command", choices=["pointer-preview"])
    p.add_argument("--sample", type=int, default=SAMPLE)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    from ..config import state_dir
    store = ReadOnlyStore(str(os.getenv("GATE_DB_PATH") or str(state_dir() / "gate.db")).strip())
    # The sources' own readers (mail connections, the Telegram reader) log to stderr with their accounts named; the
    # preview prints counts and kinds only, so their stderr goes nowhere while it samples.
    import sys
    sys.stdout.flush()
    saved = os.dup(2)
    with open(os.devnull, "w") as null:
        os.dup2(null.fileno(), 2)
        try:
            counts = preview(store, sample=max(0, args.sample))
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    _print_preview(counts)
    return 0


class ReadOnlyStore:
    """The few reads the preview makes of the gateway's database, over a connection that cannot write: a Postgres
    session set read only, or SQLite opened read only. Never runs the store's own set-up."""

    _meeting_notes_ready = True       # meetingnotes.ensure would create its table: here it is only read

    def __init__(self, path: str):
        import sqlite3
        from .pgdb import PGConnection, is_postgres_target
        self._lock = threading.Lock()
        if is_postgres_target(path):
            self._db = PGConnection(path)
            self._db._conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            self._db._conn.commit()
        else:
            self._db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
            self._db.row_factory = sqlite3.Row

    def get_text(self, text_id: int) -> Optional[Dict[str, Any]]:
        try:
            with self._lock:
                row = self._db.execute("SELECT id FROM saved_texts WHERE id=?", (int(text_id),)).fetchone()
        except Exception:  # noqa: BLE001 - no such table: nothing kept
            return None
        return dict(row) if row else None


if __name__ == "__main__":
    raise SystemExit(main())
