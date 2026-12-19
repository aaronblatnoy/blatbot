"""The brain's episodes and files, readable whole: what was said, by whom, where and when.

The owner's rule (2026-12-12): the brain's episodes are legible, and its files and episodes can be
retrieved.

An episode is one thing the long-term memory graph (gate/graphmem.py) was given to learn from. Three
kinds are written today, and each is read back from where its words are kept whole:

  msg-<message id>             one stored message (the gateway's `messages` table: chat, kind, channel,
                               time and the words as they arrived). The graph's copy was clipped at
                               6000 characters and lost its routing note; the table has the whole text.
                               Read here as ref "m-<id>". The graph's item is opened by its own identity
                               (gate/memorigin.py), never by its name's number: its ref "g-<item uuid>" opens
                               the stored row it is confirmed to (which may carry another number), and an item
                               whose chat is not confirmed reads as what the graph holds for it, kind "item",
                               the owner's alone. Its name "msg-<n>" alone opens nothing: several items can
                               share it. An item is read from the memory service over HTTP (POST
                               /episodes/by-uuid); when the service does not answer it is not read any other way.
  tgacct-<chat>-<first>-<last> one day's run of the owner's own Telegram conversation with a team chat
                               (accountledger.py): a transcript, one line per message. Only the graph
                               holds it. Read here as ref "g-<episode uuid>".
  gmail-<account>-<id>         one email from a ledger mailbox (mailledger.py): headers and body. Only the
                               graph holds it. Ref "g-<episode uuid>".
  wa-<conversation>-<a>-<b>    one day's run of a WhatsApp chat the assistant's line is in
                               (whatsappledger.py): a transcript like the Telegram one. Its messages are
                               also stored messages, which the lists show; this kind opens when a fact
                               leads to it. Ref "g-<episode uuid>".
  granola-<note id>            one Granola meeting note (meetingnotes.py): its title, when it was held, who
                               attended, the summary, the owner's own notes and the note's link. The gateway's
                               `meeting_notes` table holds it whole, one row per note, updated in place when
                               the note changes. Read here as ref "n-<note id>", kind "meeting". The owner's
                               only, unless it was shared as a link in a Telegram chat (sharednotes.py): then
                               also whoever may read a message it was shared in (brainaccess.note_readable).
  text-<text id>               one text the owner asked to keep word for word (savedtexts.py): its title, then the
                               exact words. The gateway's `saved_texts` table holds it whole, byte for byte; a change
                               is a new row (the old one is kept retired), so a new episode. Read here as ref
                               "t-<text id>", kind "text", never clipped, reworded or masked. The owner's, and whoever
                               holds a role it is shared with now (brainaccess.text_readable, the one rule for it and
                               for every fact learned from it); a broad memory grant never opens one.

  claude-<session>-<a>-<b>     what the owner did in one day of a coding session (claudeledger.py): the facts kept from
                               it. Owner only. Ref "g-<episode uuid>", kind "session".

Since the owner's rule of 2026-12-18 (gate/mempointer.py), an episode whose original lives in another system keeps a
pointer to it, not a copy. Such an episode reads here from its original: once the memory rule below has admitted the
reader, open_pointer() opens it through that system's own reader (a stored message row, the mailbox, the owner's chat
account, the stored meeting note), in the same shape the episode used to store, so it reads exactly as before. An
original that is gone or cannot be reached is said in one line, and the pointer's gist is shown in its place. Each such
episode carries `pointer` (its system, title, time, link, who and gist: no identifier) and `original` ("opened" or
"gone", with `original_why`). A list shows the pointer's title and gist; only an opened episode reads its original.

The bot's own chatter (acks, approval asks, phrasing hints; graphmem.is_chatter) never became an episode
and is never listed. `system` rows (the gateway's own bookkeeping: "Approved request ...") are episodes
the graph learned from; they are shown only when a fact leads to one, never in a list.

Who may read what is the memory rule that already gates facts, applied to whole episodes:
`allowed(ep, groups)` builds the one-episode fact and asks graphmem's provenance rule and
gate/brainaccess.py's team rule, so a person never reads another person's private exchange, a group
reads only its own conversation, a team member only the team's episodes, and a ledger episode is the
owner's unless a team rule opens it. `groups` is graphmem.groups_for_request()'s answer: None is the
owner (everything), [] is nothing. A subject grant (memory:topic:...) opens facts on a subject, never
anyone's raw words, so it opens no episode here.

Files are the file store's (filestore.py): every file the bot received, kept with its chat, sender and
time. A file is tied to the episode it arrived with by the attachment note in the message, else by its
chat and time; a file is named outward only by an opaque handle ("f-<hash>"), and served only from the
path the store's own index holds.

Read-only everywhere: nothing here writes to the store, the graph or the file store.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from . import brainaccess, brainoverrides, graphmem, mempointer

logger = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")
PAGE = 30
MAX_PAGE = 60
SCAN_ROWS = 400                 # rows read per pass while filling a page that skips chatter or unreadable chats
MAX_SCAN_PASSES = 12
SENT_BY = "assistant"           # a file index entry whose sender_id is this was sent by the assistant (gate/sentbrain.py)
FILE_WINDOW_S = 180.0           # a file and the message it came with are stored within this many seconds
OWNER_CHATS = ("owner", "console:owner")
WITHHELD = "[withheld]"

_MSG_REF = re.compile(r"m-(\d{1,12})")
_GRAPH_REF = re.compile(r"g-([0-9A-Za-z-]{8,64})")
_NOTE_REF = re.compile(r"n-([A-Za-z0-9_-]{4,80})")
_TEXT_REF = re.compile(r"t-(\d{1,12})")
_FILE_REF = re.compile(r"f-[0-9a-f]{16}")
_CHAT_REF = re.compile(r"c-[0-9a-f]{12}")
_ATTACH_BLOCK = re.compile(r"\[Attachments? received[^\]\n]*\][ \t]*((?:\n[ \t]*-[ \t]*[^\n]*)*)", re.I)
_ATTACH_LINE = re.compile(r"-[ \t]*(?P<path>/[^\n]*?)[ \t]*\((?P<mime>[\w.+-]+/[\w.+-]+)\)[ \t]*$")
_MISSED_BLOCK = re.compile(r"\[\d+ attachment\(s\) were sent but could not be downloaded[^\]\n]*\][ \t]*(?:\n[ \t]*-[ \t]*[^\n]*)*", re.I)
_IMAGE_PATH = re.compile(r"image file: (/\S+?\.(?:jpg|jpeg|png|webp|gif|heic))", re.I)
_TG_HEAD = re.compile(r"^(?:Telegram|WhatsApp) (?P<where>direct chat with .+|group chat .+), (?P<day>\d{4}-\d{2}-\d{2}) \(times US Eastern\):\s*$")
_TG_LINE = re.compile(r"^\[(?P<hm>\d{1,2}:\d{2})\] (?P<who>[^:\n]{1,120}): (?P<text>.*)$")
_OVERHEARD = re.compile(r"^([^\n:]{1,80}?): ([\s\S]*)$")
_MAIL_FIELD = re.compile(r"^(?P<k>From|To|Cc|Subject|Date|Attachments):[ \t]*(?P<v>.*)$")


# ---- handles ---------------------------------------------------------------------------------------------------
def msg_ref(message_id: Any) -> str:
    return f"m-{int(message_id)}"


def graph_ref(uuid: Any) -> str:
    return f"g-{uuid}"


def chat_ref(chat_id: Any) -> str:
    """An opaque handle for a chat: chat keys carry phone numbers and addresses, which stay on the server."""
    return "c-" + hashlib.sha1(str(chat_id or "").encode("utf-8")).hexdigest()[:12]


def file_ref(stored: Any) -> str:
    return "f-" + hashlib.sha1(str(stored or "").encode("utf-8")).hexdigest()[:16]


def parse_ref(ref: Any) -> Tuple[str, str]:
    """("msg", "<id>"), ("graph", "<uuid>"), ("note", "<Granola note id>"), ("text", "<kept text id>"), ("item",
    "msg-<n>"), or ("", "") for anything else. Graph episode names (msg-12, tgacct-..., gmail-..., text-3) are taken
    too, so a run can pass what a fact named. "m-<n>" is the stored row itself; "msg-<n>" is the name of a memory item,
    which may be shared by several items (gate/memorigin.py), so it is opened only through an item's own identity."""
    r = str(ref or "").strip()
    m = _MSG_REF.fullmatch(r)
    if m:
        return "msg", m.group(1)
    if re.fullmatch(r"msg-\d{1,11}", r):
        return "item", r
    m = _TEXT_REF.fullmatch(r) or re.fullmatch(r"text-(\d{1,12})", r)
    if m:
        return "text", m.group(1)
    m = _GRAPH_REF.fullmatch(r)
    if m:
        return "graph", m.group(1)
    m = _NOTE_REF.fullmatch(r) or re.fullmatch(r"granola-([A-Za-z0-9_-]{4,80})", r)
    if m:
        return "note", m.group(1)
    if re.fullmatch(r"(?:tgacct-[-\d]+-\d+-\d+|wa-[0-9a-f]{12}-\d+-\d+|gmail-[0-9a-f]{16}-[^\s]{1,200}"
                    r"|claude-[0-9a-f-]{36}-\d+-\d+)", r):
        return "name", r
    return "", ""


# ---- time ---------------------------------------------------------------------------------------------------------
def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ts(value: Any) -> float:
    """A graph time (ISO text, a Neo4j date-time as text) as seconds since the epoch; 0 when unknown."""
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value or "").strip().replace("[UTC]", "")
    if not s:
        return 0.0
    try:
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def day_bound(value: Any, end: bool = False) -> Optional[float]:
    """A YYYY-MM-DD day (US Eastern) or a number of seconds as a bound: the day's start, or with end the
    next day's start. None when not given or not a date."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        d = datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=TZ)
    except ValueError:
        return None
    return d.timestamp() + (86400 if end else 0)


def when_text(ts: float) -> str:
    """A time as a run reads it: 'Fri 2026-12-11 14:05 ET'."""
    if not ts:
        return "unknown time"
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(TZ).strftime("%a %Y-%m-%d %H:%M ET")


# ---- channels and names -----------------------------------------------------------------------------------------
CHANNELS = ("telegram", "imessage", "whatsapp", "sms", "email", "voice", "console", "mail")


def channel_of(mode: Any, chat_id: Any = "") -> str:
    m = str(mode or "").strip().lower()
    if m in ("text",):
        return "sms"
    if m in CHANNELS:
        return m
    c = str(chat_id or "")
    if c in OWNER_CHATS:
        return "console" if c.startswith("console") else "telegram"
    for prefix, ch in (("tg:", "telegram"), ("imessage:", "imessage"), ("whatsapp:", "whatsapp"), ("sms:", "sms"),
                       ("email:", "email"), ("voice:", "voice"), ("console", "console")):
        if c.startswith(prefix):
            return ch
    return "email" if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27,}", c) else ""


def _assistant() -> str:
    from .. import instance
    return (os.getenv("ASSISTANT_NAME") or "").strip() or instance.ASSISTANT


def _owner() -> str:
    from .. import instance
    return (os.getenv("OWNER_NAME") or "").strip() or instance.OWNER_NAME


def _is_owner_name(name: str) -> bool:
    from ..console import api as capi
    return capi._is_owner_name(name)


def _phone_name(store: Any, name: str) -> str:
    from ..console import api as capi
    return capi._phone_name(store, name)


UNKNOWN = "Someone"


def _letters(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    out = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def sender_in(raw: Any, role: Any = "") -> str:
    """The sender a stored group message names (its routing note, or an overheard message's "<sender>: "),
    without reading the rest of it."""
    from .ownertext import split_group_tag
    text = str(raw or "")
    _g, sender, rest = split_group_tag(text[:4000])
    if not sender and str(role or "") == "overheard":
        m = _OVERHEARD.match(rest)
        sender = m.group(1) if m else ""
    return " ".join(str(sender or "").split())


class Names:
    """Chat labels and the people behind them, built once per call (the console's own labeler)."""

    def __init__(self, store: Any):
        self.store = store
        self._label: Optional[Callable[[str], str]] = None
        self._meta: Dict[str, Dict[str, Any]] = {}
        self._shown: Dict[str, str] = {}
        self._unknown: Dict[str, Dict[str, str]] = {}

    def shown(self, sender: str) -> str:
        """A sender as a name (never a number), "" when nobody knows them."""
        if sender not in self._shown:
            self._shown[sender] = _phone_name(self.store, sender) if sender else ""
        return self._shown[sender]

    def unknown(self, chat_id: str, sender: str) -> str:
        """A group sender nobody has a name for, told apart from the others in that group: "Someone A",
        "Someone B", in the order they first spoke there. Never a number or an id."""
        if chat_id not in self._unknown:
            order: Dict[str, str] = {}
            try:
                rows = _rows(self.store, "SELECT text, role FROM messages WHERE chat_id = ? AND kind = 'inbound' "
                                         "ORDER BY created_at ASC, id ASC", [chat_id])
            except Exception:  # noqa: BLE001
                rows = []
            for r in rows:
                who = sender_in(r.get("text"), r.get("role"))
                if who and who not in order and not self.shown(who) and not _is_owner_name(who):
                    order[who] = f"{UNKNOWN} {_letters(len(order))}"
            self._unknown[chat_id] = order
        return self._unknown[chat_id].get(sender) or UNKNOWN

    def label(self, chat_id: str) -> str:
        if self._label is None:
            try:
                from ..console import api as capi
                self._label = capi._chat_labeler(self.store)
            except Exception as exc:  # noqa: BLE001 - names are a nicety; the words still read
                logger.info("[episodes] chat labels unavailable: %s", type(exc).__name__)
                self._label = lambda _k: ""
        try:
            return self._label(chat_id) or ""
        except Exception:  # noqa: BLE001
            return ""

    def meta(self, chat_id: str) -> Dict[str, Any]:
        if chat_id not in self._meta:
            try:
                route = self.store.thread_route(chat_id) or {}
                self._meta[chat_id] = dict(route.get("meta") or {})
            except Exception:  # noqa: BLE001
                self._meta[chat_id] = {}
        return self._meta[chat_id]

    def is_group(self, chat_id: str) -> bool:
        m = self.meta(chat_id)
        return m.get("conversation_kind") == "group" or bool(m.get("group_title"))

    def person(self, chat_id: str) -> str:
        """Who a direct chat is with: its label, else the sender's own address (never a phone number)."""
        if chat_id in OWNER_CHATS:
            return _owner()
        name = self.label(chat_id)
        if name:
            return name
        sender = " ".join(str(self.meta(chat_id).get("sender") or "").split())
        shown = _phone_name(self.store, sender) if sender else ""
        return shown or ""


# ---- the words, as a message -----------------------------------------------------------------------------------------
def gateway_marks() -> str:
    """Every private-use character the gateway writes into a stored text as a marker of its own: a card's bold,
    italic and quoted blocks, an expandable quote, an email kept whole, a link (telegram.py), where a card's folded
    part and its trigger begin, where an id was taken out (ownertext.py). They mean something only to the Telegram renderer; on any
    other screen they draw as boxes."""
    from .. import telegram as tg
    from . import ownertext
    marks = (tg.QUOTE_START + tg.QUOTE_END + "".join(tg.BOLD + tg.ITALIC + tg.BLOCK + tg.EMAIL + tg.LINK) + tg.CARD_MARKS
             + tg._HIDDEN + ownertext.DETAIL + ownertext.CARD_FULL + ownertext.TRIGGER + getattr(ownertext, "_GONE", ""))
    return "".join(dict.fromkeys(marks))


_MARKS_RE: Optional["re.Pattern[str]"] = None


def unmark(text: Any) -> str:
    """A stored text read as its words: a card kept at rest and opened reads opened (ownertext.unfold: the
    whole card once, its folded part after a blank line), and no gateway marker is left in it. Only these
    characters go; a private-use character a person typed (a logo in a name) stays."""
    global _MARKS_RE
    from . import ownertext
    raw = str(text or "")
    if _MARKS_RE is None:
        _MARKS_RE = re.compile("[" + re.escape(gateway_marks()) + "]")
    if not _MARKS_RE.search(raw):
        return raw
    return _MARKS_RE.sub("", ownertext.unfold(raw))


def attachment_paths(raw: str) -> List[str]:
    """The paths a message's attachment note names (where the files it came with were saved)."""
    out: List[str] = []
    for block in _ATTACH_BLOCK.finditer(raw or ""):
        for line in block.group(1).split("\n"):
            a = _ATTACH_LINE.match(line.strip())
            if a:
                out.append(a.group("path").strip())
    out += [m.group(1) for m in _IMAGE_PATH.finditer(raw or "")]
    return list(dict.fromkeys(out))


def words(raw: Any, *, bookkeeping: bool = False) -> Tuple[str, str, str]:
    """(group title, sender name from the routing note, the words alone) for one stored message: the
    routing note, the replied-to block, the attachment note, image descriptions, run receipts and tool
    names out, secrets masked, line breaks kept, nothing shortened."""
    from . import cleantext
    from .ownertext import split_group_tag
    text = unmark(raw)
    group, sender, rest = split_group_tag(text)
    rest = _ATTACH_BLOCK.sub("", rest)
    rest = _MISSED_BLOCK.sub("", rest)
    rest = cleantext.clean_text(rest, code=True)
    rest = re.sub(r"(?m)^\s*(?:Photo|File)\s*$", "", rest) if attachment_paths(text) else rest
    if bookkeeping:
        rest = re.sub(r"[ \t]*#\d+\b", "", rest)
    rest = re.sub(r"\n{3,}", "\n\n", rest).strip()
    return group, sender, rest


def first_line(text: str) -> str:
    """A row's one line: the first line of the words, and when that is long, its first sentence. Whole,
    never cut."""
    from . import cleantext
    line = next((ln.strip() for ln in str(text or "").split("\n") if ln.strip()), "")
    if len(line) > 160:
        parts = cleantext.sentences(line)
        if parts:
            line = parts[0]
    return line


def phi(text: Any) -> bool:
    from .macfiles import _PHI
    return bool(_PHI.search(str(text or "")))


# ---- message episodes ----------------------------------------------------------------------------------------------
# `sent_card`: a card the assistant sent him is kept as an episode whatever its words (gate/sentbrain.py), so it is not chatter.
_COLS = ("id, chat_id, kind, mode, text, created_at, role, context_json, (SELECT 1 FROM sent_episodes s WHERE s.message_id = messages.id "
         "AND s.kind = 'card' LIMIT 1) AS sent_card")


def _rows(store: Any, sql: str, params: Iterable[Any]) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, tuple(params)).fetchall()]


def _like_words(q: str) -> List[str]:
    return [w for w in re.findall(r"[^\s%_]+", str(q or "").lower()) if len(w) >= 2][:8]


def _cursor(value: Any) -> Tuple[Optional[float], Optional[int]]:
    """A page cursor 'seconds:message id' (the id breaks ties among messages)."""
    s = str(value or "").strip()
    if not s:
        return None, None
    a, _, b = s.partition(":")
    try:
        return float(a), (int(b) if b.strip().lstrip("-").isdigit() else None)
    except ValueError:
        return None, None


def message_rows(store: Any, *, words_q: str = "", chats: Optional[List[str]] = None, inbound_only: bool = False,
                 since: Optional[float] = None, until: Optional[float] = None, before: Tuple[Optional[float], Optional[int]] = (None, None),
                 sender_like: str = "", limit: int = PAGE, include_system: bool = False,
                 person_chats: Optional[List[str]] = None, within: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Stored messages, newest first, by words (every word appears), chat, time and page cursor. With
    person_chats or sender_like: incoming messages in those chats, or whose routing note names that sender
    (`within` then narrows to some chats)."""
    where = ["(role IS NULL OR role <> 'ack')"]
    params: List[Any] = []
    where.append("kind IN ('inbound','outbound','system')" if include_system else "kind IN ('inbound','outbound')")
    if inbound_only:
        where.append("kind = 'inbound'")
    if chats is not None:
        if not chats:
            return []
        where.append("chat_id IN (" + ",".join("?" for _ in chats) + ")")
        params += list(chats)
    if since is not None:
        where.append("created_at >= ?")
        params.append(float(since))
    if until is not None:
        where.append("created_at < ?")
        params.append(float(until))
    b_ts, b_id = before
    if b_ts is not None:
        if b_id is not None:
            where.append("(created_at < ? OR (created_at = ? AND id < ?))")
            params += [b_ts, b_ts, b_id]
        else:
            where.append("created_at < ?")
            params.append(b_ts)
    for w in _like_words(words_q):
        where.append("LOWER(text) LIKE ?")
        params.append(f"%{w}%")
    if person_chats is not None or sender_like:
        alts: List[str] = []
        if person_chats:
            alts.append("chat_id IN (" + ",".join("?" for _ in person_chats) + ")")
            params += list(person_chats)
        if sender_like:
            # A Telegram group's note names the sender ("from: Dana"); a WhatsApp or iMessage group's names
            # a handle ("from=+1..."), so those rows are read and kept by the name the handle resolves to.
            alts.append("LOWER(text) LIKE ?")
            params.append(f"%from: {sender_like.lower()}%")
            alts.append("text LIKE ?")
            params.append("%[inkbox:group_%")
            alts.append("role = 'overheard'")
        if not alts:
            return []
        where.append("kind = 'inbound' AND (" + " OR ".join(alts) + ")")
        if within is not None:
            if not within:
                return []
            where.append("chat_id IN (" + ",".join("?" for _ in within) + ")")
            params += list(within)
    params.append(int(limit))
    return _rows(store, f"SELECT {_COLS} FROM messages WHERE {' AND '.join(where)} "
                        "ORDER BY created_at DESC, id DESC LIMIT ?", params)


def message_row(store: Any, message_id: int) -> Optional[Dict[str, Any]]:
    got = _rows(store, f"SELECT {_COLS} FROM messages WHERE id = ?", [int(message_id)])
    return got[0] if got else None


def chat_neighbours(store: Any, chat_id: str, row: Dict[str, Any], n: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The n messages just before and after one, in the same chat (chatter and bookkeeping left out)."""
    base = "chat_id = ? AND kind IN ('inbound','outbound') AND (role IS NULL OR role <> 'ack')"
    before = _rows(store, f"SELECT {_COLS} FROM messages WHERE {base} AND (created_at < ? OR (created_at = ? AND id < ?)) "
                          "ORDER BY created_at DESC, id DESC LIMIT ?",
                   [chat_id, row["created_at"], row["created_at"], row["id"], n * 3])
    after = _rows(store, f"SELECT {_COLS} FROM messages WHERE {base} AND (created_at > ? OR (created_at = ? AND id > ?)) "
                         "ORDER BY created_at ASC, id ASC LIMIT ?",
                  [chat_id, row["created_at"], row["created_at"], row["id"], n * 3])
    keep = lambda r: not _chatter(r)  # noqa: E731
    return [r for r in before if keep(r)][:n][::-1], [r for r in after if keep(r)][:n]


def _chatter(row: Dict[str, Any]) -> bool:
    return (str(row.get("kind") or "") == "outbound" and not row.get("sent_card")
            and graphmem.is_chatter(row.get("text"), row.get("role")))


def from_message(row: Dict[str, Any], names: Names) -> Dict[str, Any]:
    """One stored message as an episode."""
    chat = str(row.get("chat_id") or "")
    kind = str(row.get("kind") or "")
    raw = str(row.get("text") or "")
    if kind == "system" and row.get("context_json"):
        # A finished task's one line reads as its whole note, from the request's record (gate/taskresult.py).
        from . import taskresult
        raw = taskresult.expanded_text(getattr(names, "store", None), row)
    group, sender, text = words(raw, bookkeeping=kind == "system")
    is_group = bool(group) or names.is_group(chat)
    if not sender and str(row.get("role") or "") == "overheard":
        # A message the bot overheard in a group is kept as "<sender>: <words>" (a name or a number).
        m = _OVERHEARD.match(text)
        if m:
            sender, text = m.group(1).strip(), m.group(2).strip()
    if kind in ("outbound", "system"):
        who = {"name": _assistant(), "role": "bot"}
    elif sender:
        own = _is_owner_name(sender)
        who = {"name": _owner(), "role": "owner"} if own else {
            "name": names.shown(sender) or (names.unknown(chat, sender) if is_group else UNKNOWN), "role": "person"}
    elif chat in OWNER_CHATS or (not is_group and names.meta(chat).get("owner")):
        who = {"name": _owner(), "role": "owner"}
    else:
        who = {"name": names.person(chat) or "Someone", "role": "person"}
    if is_group:
        label = names.label(chat) or " ".join(group.split()) or "Group"
    elif chat in OWNER_CHATS or names.meta(chat).get("owner"):
        label = _assistant()
    else:
        label = names.person(chat) or who["name"]
    withheld = phi(raw) or phi(label)
    return {
        "id": msg_ref(row["id"]), "graph": f"msg-{int(row['id'])}", "kind": "message",
        "who": who, "where": {"label": label, "channel": channel_of(row.get("mode"), chat), "chat": chat_ref(chat),
                              "group": is_group},
        "place": place_name(label, who, is_group, own_chat=not is_group and (chat in OWNER_CHATS or bool(names.meta(chat).get("owner")))),
        "at": float(row.get("created_at") or 0), "text": WITHHELD if withheld else text,
        "line": WITHHELD if withheld else first_line(text), "withheld": withheld,
        "_chat": chat, "_raw": raw, "_row": row,
    }


_PLACEHOLDERS = {"", "group", "telegram", "mail", "imessage", "whatsapp", "text", "phone", UNKNOWN.lower()}


def place_name(label: Any, who: Dict[str, Any], group: bool, own_chat: bool = False) -> str:
    """Where an episode was said, as a list row shows it beside who said it: a group's title; for a direct
    chat the person it is with, unless that is who said it (the name is not shown twice). "" for the owner's
    own chat with the bot (where most rows are said; naming it on each would only repeat it), and when the
    place has no name of its own (a placeholder such as "Group" or "Mail")."""
    if own_chat:
        return ""
    name = " ".join(str(label or "").split())
    if name.lower() in _PLACEHOLDERS or name.lower().startswith(UNKNOWN.lower() + " "):
        return ""
    if not group and name == str((who or {}).get("name") or ""):
        return ""
    return name


# ---- chat-message items, opened by their own identity (gate/memorigin.py) -----------------------------------------------
def from_item(row: Dict[str, Any], origin: Any = None) -> Dict[str, Any]:
    """A chat-message item whose origin is not confirmed, as what the graph holds for it (its words, or what its pointer
    keeps), never as a stored row: kind "item", the owner's alone (allowed)."""
    content = str(row.get("content") or "")
    p = mempointer.parse(content)
    who_name = ""
    if p is not None:
        text = p.gist or p.title
        who_name = p.who[0] if p.who else ""
    else:
        text = unmark(content)
        head, sep, rest = text.partition(": ")
        if sep and len(head) <= 120 and "\n" not in head:
            who_name, text = head.strip(), rest
    if who_name.startswith("the person in chat ") or who_name == "system record":
        who_name = ""
    own = bool(who_name) and _is_owner_name(who_name)
    bot = who_name == _assistant()
    who = {"name": _owner() if own else (who_name or UNKNOWN), "role": "owner" if own else ("bot" if bot else "person")}
    withheld = phi(text) or phi(who_name)
    return {"id": graph_ref(row.get("id")), "graph": str(row.get("name") or ""), "kind": "item", "who": who,
            "where": {"label": "Memory", "channel": "", "chat": "", "group": False}, "place": "",
            "at": _ts(row.get("at")), "text": WITHHELD if withheld else text.strip(),
            "line": WITHHELD if withheld else first_line(text), "withheld": withheld,
            "unconfirmed": str(getattr(origin, "how", "") or "it could not be confirmed"),
            "_chat": "", "_item": str(row.get("id") or "")}


def _open_item(store: Any, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One item (a graph row) by its identity: the stored row it is confirmed to, read as that row; else what the graph
    holds for it (from_item). Never the row that merely has its number."""
    from . import memorigin
    origin = memorigin.of_items([row]).get(str(row.get("id") or ""))
    if origin is not None and origin.confirmed and origin.row is not None and store is not None:
        got = message_row(store, int(origin.row))
        if got and str(got.get("chat_id") or "") == origin.chat and not _chatter(got):
            ep = from_message(got, Names(store))
            ep["_item"] = str(row.get("id") or "")
            return ep
    return from_item(row, origin)


def _open_item_by_name(store: Any, name: str) -> Optional[Dict[str, Any]]:
    """An item by its name alone: never. A name can stand for several items (the store's row numbers were used
    twice), and only the item's own id (its handle "g-<id>", which every source carries) says which one."""
    return None


def graph_rows(value: str, *, by_name: bool = False) -> List[Dict[str, Any]]:
    """The memory service's episodes with this id (or, by_name, this name: a mail's or a day transcript's, which one
    episode holds), over HTTP (memorigin.episodes_by_uuid / episodes_by_name). [] when there is none or the service
    did not answer; never read any other way."""
    from . import memorigin
    rows, _how = (memorigin.episodes_by_name([value]) if by_name else memorigin.episodes_by_uuid([value]))
    return rows


def memorigin_read(uuid: str) -> Tuple[List[Dict[str, Any]], str]:
    """The chat-message item with this id from the memory service over HTTP, and how it answered (memorigin.read_items).
    Another kind of episode (a mail, a day transcript) is not an item: the graph store's own read opens it."""
    from . import memorigin
    return memorigin.read_items([str(uuid or "")])


def origin_ref(origin: Any) -> str:
    """The handle a fact's item opens with: the stored row it is confirmed to ("m-<n>"), else its own graph id."""
    if getattr(origin, "chat", None) and getattr(origin, "row", None) is not None:
        return msg_ref(origin.row)
    return graph_ref(origin.id) if getattr(origin, "id", "") else ""


# ---- ledger episodes (only the graph holds them) ---------------------------------------------------------------------
def _graph():
    from ..console import memgraph
    return memgraph


def graph_ready() -> bool:
    try:
        return _graph().available()
    except Exception:  # noqa: BLE001
        return False


def _transcript(content: str) -> Tuple[str, str, List[Dict[str, Any]]]:
    """(where, day, lines) of an account-ledger transcript; each line {who, hm, text}."""
    lines = str(content or "").split("\n")
    where, day = "", ""
    head = _TG_HEAD.match(lines[0].strip()) if lines else None
    if head:
        where, day = head.group("where"), head.group("day")
        lines = lines[1:]
    out: List[Dict[str, Any]] = []
    for ln in lines:
        m = _TG_LINE.match(ln.strip())
        if m:
            out.append({"who": m.group("who").strip(), "hm": m.group("hm"), "text": m.group("text").strip()})
        elif ln.strip() and out:
            out[-1]["text"] += "\n" + ln.strip()
    return where, day, out


def _local_ts(day: str, hm: str) -> float:
    try:
        return datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return 0.0


def _mail(content: str) -> Tuple[Dict[str, str], str]:
    head, _, body = str(content or "").partition("\n\n")
    fields: Dict[str, str] = {}
    for ln in head.split("\n"):
        m = _MAIL_FIELD.match(ln.strip())
        if m:
            fields[m.group("k").lower()] = m.group("v").strip()
    return fields, body


def _mail_name(value: str) -> str:
    """'Dana Whitfield <dana@example.org>' -> 'Dana Whitfield'; a bare address stays an address."""
    v = " ".join(str(value or "").split())
    m = re.match(r'^"?([^"<]+?)"?\s*<[^>]+>', v)
    return m.group(1).strip() if m else v


def from_graph(row: Dict[str, Any], store: Any = None) -> Optional[Dict[str, Any]]:
    """One ledger episode (a Telegram transcript, an email, a coding session day) as an episode, or None for another
    kind. One that keeps a pointer (gate/mempointer.py) reads as its pointer until open_pointer() opens it."""
    from . import cleantext
    name = str(row.get("name") or "")
    pointer = mempointer.parse(row.get("content"))
    if pointer is not None:
        return from_pointer(row, pointer)
    content = unmark(row.get("content"))
    at = _ts(row.get("at"))
    withheld = phi(content)
    if name.startswith("claude-"):
        head, _, rest = re.sub(r"^Claude Code session: ", "", content).partition("\n")
        return {"id": graph_ref(row.get("id")), "graph": name, "kind": "session",
                "who": {"name": _owner(), "role": "owner"},
                "where": {"label": "Claude Code", "channel": "", "chat": "", "group": False}, "place": "",
                "at": at, "subject": WITHHELD if withheld else head, "text": WITHHELD if withheld else rest.strip(),
                "line": WITHHELD if withheld else first_line(rest.replace("- ", "", 1)), "withheld": withheld,
                "_chat": ""}
    if name.startswith("tgacct-"):
        where, day, lines = _transcript(content)
        group = where.startswith("group chat ")
        label = where[len("group chat "):] if group else where[len("direct chat with "):]
        messages = []
        for ln in lines:
            own = _is_owner_name(ln["who"])
            messages.append({"who": {"name": _owner() if own else (_phone_name(store, ln["who"]) or ln["who"]),
                                     "role": "owner" if own else "person"},
                             "at": _local_ts(day, ln["hm"]) or at, "text": cleantext.mask_secrets(ln["text"])})
        first = messages[0] if messages else {"who": {"name": label or "Someone", "role": "person"}, "text": ""}
        m = re.fullmatch(r"tgacct-(-?\d+)-\d+-\d+", name)
        chat = m.group(1) if m else ""
        return {"id": graph_ref(row.get("id")), "graph": name, "kind": "telegram", "who": first["who"],
                "where": {"label": label or "Telegram", "channel": "telegram", "chat": chat_ref(f"tg:{chat}"), "group": group},
                "place": place_name(label, first["who"], group),
                "at": at, "text": WITHHELD if withheld else "\n".join(f"{m['who']['name']}: {m['text']}" for m in messages),
                "messages": [] if withheld else messages, "line": WITHHELD if withheld else first_line(first["text"]),
                "withheld": withheld, "_chat": f"tg:{chat}", "_prefix": f"tgacct-{chat}-"}
    if name.startswith("wa-"):
        from . import brainaccess
        where, day, lines = _transcript(content)
        group = where.startswith("group chat ")
        label = where[len("group chat "):] if group else where[len("direct chat with "):]
        messages = []
        for ln in lines:
            own = _is_owner_name(ln["who"])
            bot = ln["who"] == _assistant()
            messages.append({"who": {"name": _owner() if own else (ln["who"] if bot else (_phone_name(store, ln["who"]) or UNKNOWN)),
                                     "role": "owner" if own else ("bot" if bot else "person")},
                             "at": _local_ts(day, ln["hm"]) or at, "text": cleantext.mask_secrets(ln["text"])})
        first = messages[0] if messages else {"who": {"name": UNKNOWN, "role": "person"}, "text": ""}
        if not group:
            label = _phone_name(store, label) or UNKNOWN
        chat = brainaccess.ledger_chat(name) or ""
        m = re.fullmatch(r"(wa-[0-9a-f]{12}-)\d+-\d+", name)
        return {"id": graph_ref(row.get("id")), "graph": name, "kind": "whatsapp", "who": first["who"],
                "where": {"label": label or "WhatsApp", "channel": "whatsapp", "chat": chat_ref(chat) if chat else "",
                          "group": group},
                "place": place_name(label, first["who"], group),
                "at": at, "text": WITHHELD if withheld else "\n".join(f"{m_['who']['name']}: {m_['text']}" for m_ in messages),
                "messages": [] if withheld else messages, "line": WITHHELD if withheld else first_line(first["text"]),
                "withheld": withheld, "_chat": chat, "_prefix": m.group(1) if m else ""}
    if name.startswith("gmail-"):
        fields, body = _mail(content)
        sender = _mail_name(fields.get("from", ""))
        own = _is_owner_name(sender)
        body = cleantext.mask_secrets(body.strip())
        files = [a.strip() for a in fields.get("attachments", "").split(",") if a.strip()]
        return {"id": graph_ref(row.get("id")), "graph": name, "kind": "mail",
                "who": {"name": _owner() if own else (sender or "Someone"), "role": "owner" if own else "person"},
                "where": {"label": _mail_name(fields.get("to", "")) or "Mail", "channel": "email", "chat": "", "group": False},
                "place": "",
                "at": at, "subject": cleantext.mask_secrets(fields.get("subject", "")),
                "text": WITHHELD if withheld else body, "line": WITHHELD if withheld else (fields.get("subject") or first_line(body)),
                "withheld": withheld, "mail_files": [] if withheld else files, "_chat": ""}
    return None


_POINTER_KIND = {"tgacct": "telegram", "wa": "whatsapp", "gmail": "mail", "claude": "session"}


def from_pointer(row: Dict[str, Any], p: "mempointer.Pointer") -> Optional[Dict[str, Any]]:
    """An episode that keeps a pointer, before its original is opened: who, where and when from the pointer, its
    title and its gist as the words. None for a kind the graph rows do not carry here (a stored message, a meeting
    note: those are read from the gateway's own tables)."""
    name = str(row.get("name") or "")
    kind = _POINTER_KIND.get(mempointer.kind_of(name))
    if kind is None:
        return None
    gist = p.gist or p.title
    withheld = phi(" ".join([p.title, p.gist, *p.who]))
    group = p.title.startswith("group chat ")
    label = (p.title[len("group chat "):] if group else p.title[len("direct chat with "):]
             if p.title.startswith("direct chat with ") else (p.connection if kind == "mail" else "") or p.label)
    who_name = p.who[0] if p.who else (p.label or "Someone")
    if kind == "mail":
        who_name = _mail_name(who_name)
    own = _is_owner_name(who_name) or kind == "session"
    chat = ""
    if kind == "telegram":
        chat = f"tg:{p.ids.get('chat', '')}"
    elif kind == "whatsapp":
        chat = brainaccess.ledger_chat(name) or ""
    m = re.fullmatch(r"(tgacct-[-\d]+-|wa-[0-9a-f]{12}-)\d+-\d+", name)
    return {"id": graph_ref(row.get("id")), "graph": name, "kind": kind,
            "who": {"name": _owner() if own else who_name, "role": "owner" if own else "person"},
            "where": {"label": label or p.label, "channel": {"telegram": "telegram", "whatsapp": "whatsapp",
                                                             "mail": "email"}.get(kind, ""),
                      "chat": chat_ref(chat) if chat else "", "group": group},
            "place": place_name(label, {"name": who_name}, group) if kind in ("telegram", "whatsapp") else "",
            "at": _ts(p.at) or _ts(row.get("at")), "subject": WITHHELD if withheld else p.title,
            "text": WITHHELD if withheld else gist,
            "line": WITHHELD if withheld else ((p.title or first_line(gist)) if kind in ("mail", "session")
                                               else (first_line(gist) or p.title)),
            "withheld": withheld, "link": "" if withheld else p.link,
            "pointer": {} if withheld else mempointer.public(p), "original": "",
            "messages": [], "mail_files": [], "_chat": chat, "_prefix": m.group(1) if m else "",
            "_pointer": p, "_graph_row": dict(row)}


def open_pointer(ep: Dict[str, Any], store: Any = None) -> Dict[str, Any]:
    """An episode that keeps a pointer, with its original opened through that system's own reader, read as it always
    was; or, when the original is gone or cannot be reached, its gist with `original` "gone" and why. Call it only for
    a reader the memory rule has admitted. Anything else comes back unchanged."""
    p = ep.get("_pointer")
    if p is None or ep.get("original") == "opened":
        return ep
    text, why = mempointer.open_original(p, store)
    if text:
        row = dict(ep.get("_graph_row") or {}, content=text)
        opened = from_graph(row, store) if not mempointer.is_pointer(text) else None
        if opened is not None:
            opened.update(pointer=ep.get("pointer") or {}, original="opened", link=opened.get("link") or ep.get("link", ""),
                          _pointer=p)
            return opened
    out = dict(ep, original="gone", original_why=why or "it could not be read")
    return out


def ledger_rows(*, words_q: str = "", since: Optional[float] = None, until: Optional[float] = None,
                before: Optional[float] = None, prefix: str = "", person: str = "", limit: int = PAGE) -> List[Dict[str, Any]]:
    if not graph_ready():
        return []
    mg = _graph()
    w = _like_words(words_q) + ([person.lower()] if person else [])
    return mg.ledger_episodes(words=w, since=_iso(since) if since else "", until=_iso(until) if until else "",
                              before=_iso(before) if before else "", prefix=prefix, limit=limit)


# ---- meeting notes (the gateway's own table holds them whole) -----------------------------------------------------
def note_ref(note_id: Any) -> str:
    return f"n-{note_id}"


def from_note(row: Dict[str, Any], shares: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """One stored Granola meeting note as an episode, held when the meeting was, read whole. `shares` (the owner's
    view only) says where it was shared: chat, who shared it and when."""
    from . import cleantext, meetingnotes
    text = cleantext.mask_secrets(meetingnotes.body(row))
    title = " ".join(str(row.get("title") or "").split()) or "Meeting"
    try:
        attendees = [str(a) for a in json.loads(row.get("attendees") or "[]")]
    except (TypeError, ValueError):
        attendees = []
    withheld = phi(text)
    return {"id": note_ref(row["note_id"]), "graph": f"granola-{row['note_id']}", "kind": "meeting",
            "who": {"name": _owner(), "role": "owner"},
            "where": {"label": "Granola", "channel": "granola", "chat": "", "group": False, "logo": meetingnotes.LOGO},
            "place": "", "at": float(row.get("held_at") or 0), "subject": WITHHELD if withheld else title,
            "text": WITHHELD if withheld else text, "line": WITHHELD if withheld else title, "withheld": withheld,
            "attendees": [] if withheld else attendees, "link": "" if withheld else str(row.get("url") or ""),
            "updated": float(row.get("updated_at") or 0), "_chat": "",
            "shared": [{"chat": str(sh.get("chat_title") or ""), "by": str(sh.get("sender") or ""),
                        "at": float(sh.get("shared_at") or 0), "via": str(sh.get("via") or "")} for sh in shares or []]}


def _note_shares(store: Any, note_id: Any) -> List[Dict[str, Any]]:
    from . import sharednotes
    try:
        return sharednotes.shares_of(store, str(note_id)) if store is not None else []
    except Exception:  # noqa: BLE001 - where it was shared is extra; the note still reads
        return []


def note_rows(store: Any, *, words_q: str = "", person: str = "", since: Optional[float] = None,
              until: Optional[float] = None, before: Optional[float] = None, limit: int = PAGE,
              shared: bool = False) -> List[Dict[str, Any]]:
    from . import meetingnotes
    if store is None:
        return []
    return meetingnotes.find(store, words=_like_words(words_q), person=person, since=since, until=until,
                             before=before, limit=limit, shared=shared)


# ---- texts the owner asked to keep word for word (the gateway's own table holds them whole) -------------------------
def text_ref(text_id: Any) -> str:
    return f"t-{int(text_id)}"


def text_name(text_id: Any) -> str:
    """The kept text's episode name in the graph (savedtexts.graph_payload)."""
    return f"text-{int(text_id)}"


def from_text(row: Dict[str, Any], shares: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """One kept text as an episode, at the time it was saved: its title, and its words exactly as kept (never clipped,
    reworded or masked: a reader the rule admits reads it whole). `shares` (the owner's view only): the roles it is
    shared with, in the field a meeting note's shares use."""
    title = " ".join(str(row.get("title") or "").split())
    return {"id": text_ref(row["id"]), "graph": text_name(row["id"]), "kind": "text",
            "who": {"name": _owner(), "role": "owner"},
            "where": {"label": _assistant(), "channel": "", "chat": "", "group": False},
            "place": "", "at": float(row.get("created_at") or 0), "subject": title,
            "text": str(row.get("text") if row.get("text") is not None else ""), "line": title, "withheld": False,
            "updated": float(row.get("updated_at") or 0), "retired": row.get("retired_at") is not None, "_chat": "",
            "shared": [{"role": str(sh.get("role") or ""), "chat": "", "by": str(sh.get("asked_by") or ""),
                        "at": float(sh.get("shared_at") or 0), "via": "role"} for sh in shares or []]}


def _text_shares(store: Any, text_id: Any) -> List[Dict[str, Any]]:
    try:
        return store.text_share_rows(int(text_id)) if store is not None else []
    except Exception:  # noqa: BLE001 - who it is shared with is extra; the text still reads
        return []


def _texts_on(store: Any) -> bool:
    return store is not None and bool(getattr(store, "saved_texts_available", False)) and hasattr(store, "list_texts")


def text_rows(store: Any, *, words_q: str = "", since: Optional[float] = None, until: Optional[float] = None,
              before: Optional[float] = None, limit: int = PAGE) -> List[Dict[str, Any]]:
    """The live kept texts, newest first, whose title or words hold every word of words_q, saved in [since, until)
    and before the cursor. Who may read each is decided by the caller through allowed()."""
    if not _texts_on(store):
        return []
    want = _like_words(words_q)
    out = []
    for row in store.list_texts():
        at = float(row.get("created_at") or 0)
        if since is not None and at < since or until is not None and at >= until or before is not None and at >= before:
            continue
        hay = (str(row.get("title") or "") + "\n" + str(row.get("text") or "")).lower()
        if want and not all(w in hay for w in want):
            continue
        out.append(row)
    out.sort(key=lambda r: (float(r.get("created_at") or 0), int(r["id"])), reverse=True)
    return out[:max(1, int(limit))]


def texts_matching(store: Any, query: str, *, groups: Any = None, limit: int = 8) -> List[Dict[str, Any]]:
    """The kept texts one whole message means (the store's own ranking: a title match first, else two words of the
    body), as episodes this reader may read (allowed: brainaccess.text_readable), best first. The per-turn block
    (savedtexts.recall_block) is built from these."""
    if not _texts_on(store) or not " ".join(str(query or "").split()):
        return []
    out = []
    for row in store.search_texts(query, limit=50, strict=True):
        ep = from_text(row)
        if groups is None or allowed(ep, groups):
            out.append(ep)
        if len(out) >= limit:
            break
    return out


# ---- who may read an episode ----------------------------------------------------------------------------------------
def allowed(ep: Dict[str, Any], groups: Any, overrides: bool = True) -> bool:
    """The memory rule for one whole episode. None: the owner, everything. Anyone else: the provenance
    rule and the team rule (graphmem.readable_by's two halves) on the episode alone, narrowed by the owner's
    override on it (overrides=False: the default rule alone, for the console); any doubt is no."""
    if groups is None:
        return True
    allowed_set = set(groups or [])
    if not allowed_set:
        return False
    name = str(ep.get("graph") or "")
    if ep.get("kind") == "item":
        return False        # a chat-message item whose chat is not confirmed: the owner's alone (gate/memorigin.py)
    try:
        if ep.get("kind") == "meeting":
            # The owner's own, unless shared in a chat this reader may read (gate/sharednotes.py).
            ok = brainaccess.note_readable(name, allowed_set, graphmem.group_for)
        elif ep.get("kind") == "text":
            # The owner's own, and whoever holds a role it is shared with now: the one rule for a kept text.
            ok = brainaccess.text_readable(name, allowed_set)
        elif ep.get("kind") == "message":
            mid = int(name.split("-", 1)[1])
            chat = str(ep.get("_chat") or "")
            if not chat:
                return False
            base = graphmem.group_for(chat) in allowed_set or graphmem.ALL_CHATS in allowed_set
            ok = brainaccess.fact_allowed({"episodes": [name]}, {mid: chat}, allowed_set, graphmem.group_for, base)
        elif ep.get("kind") == "whatsapp":
            chat = brainaccess.ledger_chat(name) or ""
            base = bool(chat) and (graphmem.group_for(chat) in allowed_set or graphmem.ALL_CHATS in allowed_set)
            ok = brainaccess.fact_allowed({"episodes": [name]}, {}, allowed_set, graphmem.group_for, base)
        else:
            ok = brainaccess.fact_allowed({"episodes": [name]}, {}, allowed_set, graphmem.group_for, False)
        # The owner's own override on this episode narrows it further, and a forgotten one reads as nothing
        # (gate/brainoverrides.py).
        return brainoverrides.episode_decide(name, allowed_set, ok) if overrides else ok
    except Exception as exc:  # noqa: BLE001 - an unresolved rule never widens access
        logger.info("[episodes] access check failed closed: %s", type(exc).__name__)
        return False


# ---- finding episodes --------------------------------------------------------------------------------------------------
def _chats_matching(store: Any, names: Names, chat_q: str) -> List[str]:
    """Chats whose handle is chat_q, or whose name contains its words."""
    rows = _rows(store, "SELECT DISTINCT chat_id FROM messages", [])
    keys = [str(r["chat_id"]) for r in rows if r.get("chat_id")]
    q = str(chat_q or "").strip()
    if _CHAT_REF.fullmatch(q):
        return [k for k in keys if chat_ref(k) == q]
    want = q.lower()
    return [k for k in keys if want and want in (names.label(k) or names.person(k) or "").lower()]


def _owner_chats(store: Any, names: Names) -> List[str]:
    return [c for c in _rows_chats(store) if c in OWNER_CHATS or (not names.is_group(c) and names.meta(c).get("owner"))]


def find(store: Any, *, q: str = "", person: str = "", chat: str = "", since: Any = None, until: Any = None,
         cursor: Any = "", limit: int = PAGE, groups: Any = None, ledgers: bool = True) -> Dict[str, Any]:
    """Episodes newest first, by words, person, chat and time, with the cursor of the next page.

    person: what that person said: their direct chats' incoming messages, and their lines in groups
    (the sender a group message's routing note names), and their lines in the owner's Telegram transcripts.
    chat: a chat handle (c-...) or words of a chat's name."""
    limit = max(1, min(MAX_PAGE, int(limit or PAGE)))
    names = Names(store)
    lo, hi = day_bound(since), day_bound(until, end=True)
    b_ts, b_id = _cursor(cursor)
    chats: Optional[List[str]] = None
    ledger_prefix, ledger_on = "", ledgers
    if chat:
        chats = _chats_matching(store, names, chat)
        tg = [c for c in chats if c.startswith("tg:")]
        ledger_prefix = f"tgacct-{tg[0][3:]}-" if len(tg) == 1 else ""
        ledger_on = ledgers and bool(ledger_prefix)
    p = " ".join(str(person or "").split())
    person_chats: Optional[List[str]] = None
    sender_like = ""
    if p:
        own = _is_owner_name(p)
        person_chats = _owner_chats(store, names) if own else [
            c for c in _chats_matching(store, names, p) if not names.is_group(c)]
        if chats is not None:
            person_chats = [c for c in person_chats if c in chats]
        sender_like = (_owner().split()[0] if own else p).lower()
    out: List[Dict[str, Any]] = []
    scan_before = (b_ts, b_id)
    exhausted = False
    size = limit * 2 + 1
    for _ in range(MAX_SCAN_PASSES):
        rows = message_rows(store, words_q=q, chats=None if p else chats, since=lo, until=hi, before=scan_before,
                            limit=size, person_chats=person_chats, sender_like=sender_like,
                            within=chats if p else None)
        for r in rows:
            if _chatter(r):
                continue
            ep = from_message(r, names)
            if p and ep["_chat"] not in (person_chats or []) and p.lower() not in ep["who"]["name"].lower() \
                    and not (_is_owner_name(p) and ep["who"]["role"] == "owner"):
                continue
            if groups is not None and not allowed(ep, groups):
                continue
            out.append(ep)
        if len(rows) < size:
            exhausted = True
            break
        last = rows[-1]
        scan_before = (float(last["created_at"]), int(last["id"]))
        size = SCAN_ROWS
        if len(out) >= limit:
            break
    if ledger_on and (groups is None or groups):
        try:
            for row in ledger_rows(words_q=q, since=lo, until=hi, before=b_ts, prefix=ledger_prefix,
                                   person=p if p and not _is_owner_name(p) else "", limit=limit + 1):
                ep = from_graph(row, store)
                if ep and (groups is None or allowed(ep, groups)):
                    out.append(ep)
        except Exception as exc:  # noqa: BLE001 - the ledgers are extra; the messages still list
            logger.info("[episodes] ledger episodes unavailable: %s", type(exc).__name__)
    if (groups is None or groups) and not chat:
        # Meeting notes, found by their words and by who attended, placed by when the meeting was: the owner's,
        # and for anyone else those shared in a chat they may read.
        try:
            for row in note_rows(store, words_q=q, person=p if p and not _is_owner_name(p) else "", since=lo,
                                 until=hi, before=b_ts, limit=(limit + 1) * (1 if groups is None else 4),
                                 shared=groups is not None):
                if groups is None:
                    out.append(from_note(row, _note_shares(store, row["note_id"])))
                else:
                    ep = from_note(row)
                    if allowed(ep, groups):
                        out.append(ep)
        except Exception as exc:  # noqa: BLE001 - the notes are extra; the messages still list
            logger.info("[episodes] meeting notes unavailable: %s", type(exc).__name__)
    if (groups is None or groups) and not chat and (not p or _is_owner_name(p)):
        # Texts the owner asked to keep word for word, by their title and words, placed by when they were saved: the
        # owner's, and for anyone else those shared with a role they hold.
        try:
            for row in text_rows(store, words_q=q, since=lo, until=hi, before=b_ts,
                                 limit=(limit + 1) if groups is None else 10 ** 6):
                if groups is None:
                    out.append(from_text(row, _text_shares(store, row["id"])))
                else:
                    ep = from_text(row)
                    if allowed(ep, groups):
                        out.append(ep)
        except Exception as exc:  # noqa: BLE001 - the texts are extra; the messages still list
            logger.info("[episodes] kept texts unavailable: %s", type(exc).__name__)
    out.sort(key=lambda e: (e["at"], int(e["id"][2:]) if e["id"].startswith("m-") else 0), reverse=True)
    page = out[:limit]
    more = len(out) > limit or (not exhausted and len(page) == limit)
    nxt = ""
    if page and more:
        last = page[-1]
        nxt = f"{last['at']!r}:{last['id'][2:]}" if last["id"].startswith("m-") else f"{last['at']!r}:"
    return {"episodes": page, "next": nxt}


def _rows_chats(store: Any) -> List[str]:
    return [str(r["chat_id"]) for r in _rows(store, "SELECT DISTINCT chat_id FROM messages", [])]


def by_meaning(store: Any, q: str, *, groups: Any = None, limit: int = 20) -> List[Dict[str, Any]]:
    """Episodes the facts matching `q` (the graph's own search, by meaning) were learned from, best first."""
    from . import memorigin
    facts = graphmem.search(q, "", groups is None, max_facts=min(40, limit * 2), timeout=8.0,
                            groups=None if groups is None else groups)
    try:
        items = memorigin.of_facts(facts)
    except memorigin.Unresolved:
        items = [[] for _ in facts]
    seen: List[str] = []
    for f, its in zip(facts, items):
        # A chat-message item opens by its own identity (the row it is confirmed to, or its own graph id).
        for name in [str(n) for n in f.get("episodes") or [] if not memorigin.is_item(n)] + [origin_ref(o) for o in its]:
            if name and name not in seen:
                seen.append(name)
    if not seen and facts:
        # Facts that named no episode: their episodes from the memory service, over HTTP (its chat-message items are
        # opened only by their own ids, which this does not give).
        for f in facts:
            try:
                names = graphmem.fact_episodes(str(f.get("uuid") or ""))
            except Exception:  # noqa: BLE001
                names = []
            for name in names:
                if name not in seen and not memorigin.is_item(name):
                    seen.append(name)
    return [ep for ep in (get(store, n, groups=groups) for n in seen[: limit * 2]) if ep][:limit]


def fact_episode_names(fact_id: str) -> List[str]:
    """The names of the episodes one fact was learned from: the memory service's (graphmem.fact_episodes, GET
    /entity-edge/<id>, over HTTP). [] when it does not answer."""
    fid = str(fact_id or "")[:80]
    try:
        return graphmem.fact_episodes(fid)
    except Exception as exc:  # noqa: BLE001
        logger.info("[episodes] fact episodes unavailable: %s", type(exc).__name__)
        return []


def of_fact(store: Any, fact_id: str, *, groups: Any = None, open_original: bool = False) -> List[Dict[str, Any]]:
    """The episodes one fact (a graph edge) was learned from, newest first; system rows included. open_original:
    each one that keeps a pointer is opened from its original (the memory tool's fact=...)."""
    from . import memorigin
    try:
        edge = graphmem.fact_edge(fact_id)      # the memory service, over HTTP: names and sources with item ids
    except Exception as exc:  # noqa: BLE001
        logger.info("[episodes] fact unavailable from the memory service: %s", type(exc).__name__)
        edge = {}
    names = [str(n) for n in edge.get("episodes") or [] if n] or fact_episode_names(fact_id)
    refs = [n for n in names if not memorigin.is_item(n)]
    if any(memorigin.is_item(n) for n in names):
        # Its chat-message items by their own identity, never by the row that has their number.
        try:
            items = memorigin.of_facts([{"uuid": str(fact_id or "")[:80], "episodes": names,
                                         "sources": edge.get("sources") or []}])[0]
        except memorigin.Unresolved:
            items = []
        refs += [r for r in dict.fromkeys(origin_ref(o) for o in items) if r]
    eps = [ep for ep in (get(store, n, groups=groups, include_system=True, open_original=open_original)
                         for n in refs) if ep]
    return sorted(eps, key=lambda e: e["at"], reverse=True)


def get(store: Any, ref: Any, *, groups: Any = None, include_system: bool = True,
        open_original: bool = True) -> Optional[Dict[str, Any]]:
    """One episode by its handle or its graph name, or None (unknown, or not this reader's to read). An episode that
    keeps a pointer is opened from its original (open_pointer) once the reader is admitted; open_original=False
    leaves it as its pointer."""
    kind, value = parse_ref(ref)
    ep: Optional[Dict[str, Any]] = None
    if kind == "msg":
        row = message_row(store, int(value)) if store is not None else None
        if row and (include_system or row.get("kind") != "system") and not _chatter(row):
            ep = from_message(row, Names(store))
    elif kind == "item":
        ep = _open_item_by_name(store, value)
    elif kind == "note":
        from . import meetingnotes
        row = meetingnotes.get(store, value) if store is not None else None
        if row:
            ep = from_note(row, _note_shares(store, value) if groups is None else None)
    elif kind == "text":
        row = store.get_text(int(value)) if _texts_on(store) else None
        if row:
            ep = from_text(row, _text_shares(store, value) if groups is None else None)
    elif kind in ("graph", "name"):
        # Any episode, read from the memory service over HTTP: by its own id, or (a mail, a day's transcript) by its
        # name. A chat-message item is opened by its identity. The service not answering: it does not open, and
        # nothing is read any other way (no process is started).
        rows = graph_rows(value, by_name=kind == "name")
        if rows:
            from . import memorigin
            ep = (_open_item(store, rows[0]) if memorigin.is_item(rows[0].get("name"))
                  else from_graph(rows[0], store))
    if ep is None or (groups is not None and not allowed(ep, groups)):
        return None
    if open_original and ep.get("_pointer") is not None:
        # Admitted by the memory rule above: now, and only now, its original is opened (gate/mempointer.py).
        ep = open_pointer(ep, store)
    if ep.get("kind") == "message" and store is not None:
        from . import sentbrain
        sent = sentbrain.public_info(store, int(ep["graph"].split("-", 1)[1]))
        if sent:
            ep["sent"] = sent
    return ep


def conversation(store: Any, ep: Dict[str, Any], n: int = 3, *, groups: Any = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The episodes just before and after one in the same conversation (same chat; for a Telegram
    transcript, the same chat's other days)."""
    try:
        if ep.get("kind") == "message":
            row = ep["_row"]
            if row.get("kind") == "system":
                return [], []
            names = Names(store)
            b, a = chat_neighbours(store, ep["_chat"], row, n)
            conv = [from_message(r, names) for r in b], [from_message(r, names) for r in a]
        elif ep.get("kind") == "telegram" and graph_ready():
            mg = _graph()
            b = mg.ledger_episodes(words=[], since="", until="", before=_iso(ep["at"]), prefix=ep["_prefix"], limit=n)
            a = mg.ledger_after(prefix=ep["_prefix"], after=_iso(ep["at"]), limit=n)
            conv = ([x for x in (from_graph(r, store) for r in reversed(b)) if x],
                    [x for x in (from_graph(r, store) for r in a) if x])
        else:
            return [], []
    except Exception as exc:  # noqa: BLE001
        logger.info("[episodes] conversation unavailable: %s", type(exc).__name__)
        return [], []
    keep = (lambda e: True) if groups is None else (lambda e: allowed(e, groups))
    return [e for e in conv[0] if keep(e)], [e for e in conv[1] if keep(e)]


def facts_of(ep: Dict[str, Any], limit: int = 40) -> List[Dict[str, Any]]:
    """What the brain learned from one episode: each fact, and the two things it links (graph node ids). The episode's
    own id comes from what it was opened by, else from the memory service over HTTP (POST /episodes/by-name); the
    service not answering: no facts, and the graph store is not asked for the id. The facts themselves are the graph
    store's MENTIONS links (memgraph.episode_facts): the memory service has no route that lists an episode's facts."""
    if not graph_ready():
        return []
    try:
        mg = _graph()
        uuid = str(ep.get("_item") or "") or (ep["id"][2:] if ep["id"].startswith("g-") else "")
        if not uuid:
            from . import memorigin
            rows, _how = memorigin.episodes_by_name([ep["graph"]])
            if ep.get("kind") == "message":
                # A stored row's own item: the one confirmed to this row, never another item that shares its name.
                from . import memorigin
                rid = int(ep["graph"].split("-", 1)[1])
                origins = memorigin.of_items(rows)
                rows = [r for r in rows if (origins.get(str(r.get("id"))) or memorigin.Origin("")).row == rid
                        and (origins.get(str(r.get("id"))) or memorigin.Origin("")).chat == ep.get("_chat")]
            uuid = str(rows[0]["id"]) if rows else ""
        return mg.episode_facts(uuid, limit) if uuid else []
    except Exception as exc:  # noqa: BLE001
        logger.info("[episodes] facts unavailable: %s", type(exc).__name__)
        return []


# ---- files ---------------------------------------------------------------------------------------------------------------
FILE_KINDS = (("photo", ("image/",), (".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".gif")),
              ("pdf", ("application/pdf",), (".pdf",)),
              ("sheet", ("text/csv", "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml"),
               (".csv", ".tsv", ".xls", ".xlsx", ".numbers")),
              ("slides", ("application/vnd.ms-powerpoint", "application/vnd.openxmlformats-officedocument.presentationml"),
               (".ppt", ".pptx", ".key")),
              ("doc", ("application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml"),
               (".doc", ".docx", ".rtf", ".pages")),
              ("audio", ("audio/",), (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".caf", ".amr")),
              ("video", ("video/",), (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v")),
              ("text", ("text/",), (".txt", ".md", ".json", ".log")))
# What a browser may show in place. Anything else (HTML, SVG, scripts, office files) only downloads.
INLINE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "text/plain",
                "audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/x-wav", "audio/aac", "audio/flac",
                "video/mp4", "video/quicktime", "video/webm")
MAX_SERVE_BYTES = 60 * 1024 * 1024


def file_kind(name: str, mime: str = "") -> str:
    n, m = str(name or "").lower(), str(mime or "").lower()
    for kind, mimes, exts in FILE_KINDS:
        if any(m.startswith(x) for x in mimes) or n.endswith(exts):
            return kind
    return "file"


def file_mime(name: str, mime: str = "") -> str:
    m = str(mime or "").split(";")[0].strip().lower()
    if m and m != "application/octet-stream":
        return m
    return (mimetypes.guess_type(str(name or ""))[0] or "application/octet-stream").lower()


def _file_at(ent: Dict[str, Any]) -> float:
    try:
        return datetime.strptime(str(ent.get("date") or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _index() -> Dict[str, Dict[str, Any]]:
    from .. import filestore
    try:
        return filestore.load_index() if filestore.enabled() else {}
    except Exception:  # noqa: BLE001
        return {}


def _paths(stored: str, ent: Dict[str, Any]) -> List[str]:
    from .. import filestore
    return [p for p in [str(ent.get("path") or ""), *[str(x) for x in ent.get("also_at") or []],
                        filestore.file_path(stored, ent)] if p]


def file_row(stored: str, ent: Dict[str, Any], names: Optional[Names] = None) -> Dict[str, Any]:
    """One stored file as the console and a run see it: no path, no id, an opaque handle."""
    name = str(ent.get("original_name") or stored)
    mime = file_mime(name, str(ent.get("content_type") or ""))
    chat = str(ent.get("chat_id") or "")
    sender = " ".join(str(ent.get("sender") or "").split())
    shown = _phone_name(names.store, sender) if names and sender else sender
    sent = ent.get("sender_id") == SENT_BY
    own = not sent and (bool(sender) and _is_owner_name(sender) or chat in OWNER_CHATS)
    where = ""
    if names and chat:
        where = names.label(chat) or ("" if not names.is_group(chat) else "Group")
    where = where or " ".join(str(ent.get("chat") or "").split())
    withheld = phi(" ".join(str(v or "") for v in (ent.get("chat"), name, stored, sender)))
    kind = file_kind(name, mime)
    return {"ref": file_ref(stored), "stored_name": stored, "name": name, "kind": kind, "mime": mime,
            "size": int(ent.get("size") or 0), "at": _file_at(ent),
            "who": ({"name": _assistant(), "role": "bot"} if sent else
                    {"name": _owner() if own else (shown or "Someone"), "role": "owner" if own else "person"}),
            "where": {"label": where or channel_word(ent.get("channel")), "channel": channel_of(ent.get("channel"), chat),
                      "chat": chat_ref(chat) if chat else ""},
            "inline": mime in INLINE_TYPES, "withheld": withheld,
            # A picture a browser shows safely is its own row mark (served by the file route, never when withheld).
            "thumb": bool(not withheld and kind == "photo" and mime in THUMB_TYPES),
            "_chat": chat, "_ent": ent}


def with_line(row: Dict[str, Any]) -> Dict[str, Any]:
    """A file row as a list shows it: one line of the words read out of the file. Read only for the rows
    a page shows. A file whose words may concern patient information gets no line and no picture."""
    if row.get("withheld") or "line" in row:
        return row
    read = file_line(row["stored_name"])
    if read == WITHHELD:
        row["thumb"], read = False, ""
    row["line"] = read
    return row


THUMB_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*)")
_EMPHASIS = re.compile(r"(\*\*|__)(.+?)\1")
# The labels the file reader (the other instance's, under deploy/) writes into the words it reads out: the vision form's
# "What it shows:" and "Text in it:", and the name that opens each part ("Slide 3:", "Page 2:", "Sheet <name>:").
# A label is the reader's, not the file's: the line is what follows it. (A label a person wrote in their own
# document, such as "Notes:" or a title ending in a colon with words after it, is words of the file and stays.)
_READER_LABEL = re.compile(r"^(?:what it shows|text in it)\s*:\s*", re.I)
_READER_PART = re.compile(r"^(?:(?:slide|page)\s+\d+|sheet\s+.+?)\s*:$", re.I)


def file_line(stored: str) -> str:
    """One line of the words the store read out of a file (a photo's description, a document's opening text),
    whole: the first line that says something, markdown marks off, secrets masked. WITHHELD when the words
    may concern patient information; "" when the store keeps none."""
    from .. import filestore
    from . import cleantext
    try:
        text = filestore.cached_text(stored)
    except Exception:  # noqa: BLE001
        text = None
    if not text or not text.strip():
        return ""
    if phi(text):
        return WITHHELD
    label = ""
    for raw in str(text).split("\n"):
        ln = _EMPHASIS.sub(r"\2", _HEADING.sub("", raw)).strip()
        if not re.search(r"\w", ln):
            continue
        # A heading or a short label ("# Description", "Text:") names what follows; the line is what follows.
        if re.match(r"\s*#{1,6}\s", raw) or (ln.endswith(":") and len(ln.split()) <= 4) or _READER_PART.match(ln):
            label = label or ln
            continue
        reader = _READER_LABEL.match(ln)
        if reader:
            ln = ln[reader.end():].strip()
            if not re.search(r"\w", ln) or (reader.group(0).lower().startswith("text in it") and ln.strip(" .").lower() == "none"):
                continue
        return first_line(cleantext.mask_secrets(ln))
    return first_line(cleantext.mask_secrets(label)) if label else ""


def channel_word(ch: Any) -> str:
    return {"telegram": "Telegram", "imessage": "iMessage", "whatsapp": "WhatsApp", "sms": "Text", "email": "Mail",
            "voice": "Phone", "granola": "Granola"}.get(str(ch or "").lower(), "")


def files_of(ep: Dict[str, Any], index: Optional[Dict[str, Dict[str, Any]]] = None, names: Optional[Names] = None) -> List[Dict[str, Any]]:
    """The stored files that came with one episode: the paths its attachment note names, else the files
    kept in the same chat within a few minutes of an inbound message, else (a Telegram transcript) the
    files of that chat whose message ids fall inside the transcript's run."""
    idx = index if index is not None else _index()
    if not idx or ep.get("withheld"):
        return []
    hits: List[str] = []
    if ep.get("kind") == "message":
        paths = set(attachment_paths(ep.get("_raw") or ""))
        if paths:
            for stored, ent in idx.items():
                if paths & {os.path.realpath(p) for p in _paths(stored, ent)} or paths & set(_paths(stored, ent)):
                    hits.append(stored)
        # A file the assistant sent is tied to the message that sent it (gate/sentbrain.py), not found by its time.
        hits += [stored for stored, ent in idx.items() if ep.get("graph") in (ent.get("episodes") or [])]
        if not hits and ep["who"]["role"] != "bot":
            chat, at = ep["_chat"], float(ep["at"])
            for stored, ent in idx.items():
                if (str(ent.get("chat_id") or "") == chat and abs(_file_at(ent) - at) <= FILE_WINDOW_S
                        and ent.get("sender_id") != SENT_BY):
                    hits.append(stored)
    elif ep.get("kind") == "telegram":
        m = re.fullmatch(r"tgacct-(-?\d+)-(\d+)-(\d+)", str(ep.get("graph") or ""))
        if m:
            chat, lo, hi = f"tg:{m.group(1)}", int(m.group(2)), int(m.group(3))
            for stored, ent in idx.items():
                mid = str(ent.get("message_id") or "")
                if str(ent.get("chat_id") or "") == chat and mid.isdigit() and lo <= int(mid) <= hi:
                    hits.append(stored)
    return [with_line(file_row(s, idx[s], names)) for s in dict.fromkeys(hits)]


def episode_of_file(store: Any, row: Dict[str, Any], names: Names) -> str:
    """The handle of the message episode a file came with, or ""."""
    chat, at = row["_chat"], row["at"]
    linked = [str(e) for e in (row["_ent"].get("episodes") or []) if re.fullmatch(r"msg-\d{1,11}", str(e))]
    if linked:
        return msg_ref(linked[0].split("-", 1)[1])
    if not chat or not at or store is None:
        return ""
    try:
        got = _rows(store, f"SELECT {_COLS} FROM messages WHERE chat_id = ? AND kind = 'inbound' AND created_at >= ? "
                           "AND created_at <= ? ORDER BY created_at ASC LIMIT 12", [chat, at - FILE_WINDOW_S, at + FILE_WINDOW_S + 60])
    except Exception:  # noqa: BLE001
        return ""
    stored = row["stored_name"]
    for r in got:
        paths = attachment_paths(str(r.get("text") or ""))
        if paths and set(paths) & set(_paths(stored, row["_ent"])):
            return msg_ref(r["id"])
    return msg_ref(min(got, key=lambda r: abs(float(r["created_at"]) - at))["id"]) if got else ""


def file_allowed(store: Any, row: Dict[str, Any], names: Names, groups: Any,
                 index: Optional[Dict[str, Dict[str, Any]]] = None, seen: Optional[Dict[str, Any]] = None) -> bool:
    """Whether a reader may read one stored file. A run reads a file only through the episode it came with
    (files_of an episode it may read), so a file is this reader's when the episode it came with is one this
    reader may read (get with groups, which is allowed) and that episode's own files hold it. None: the owner,
    every file. A file tied to no episode, and any doubt, is no. `seen` caches each episode's answer."""
    if groups is None:
        return True
    if not groups:
        return False
    try:
        handle = row.get("episode") or episode_of_file(store, row, names)
        row["episode"] = handle
        if not handle:
            return False
        cache = seen if seen is not None else {}
        if handle not in cache:
            ep = get(store, handle, groups=groups)
            idx = index if index is not None else _index()
            cache[handle] = {f["stored_name"] for f in files_of(ep, idx, names)} if ep else set()
        return row["stored_name"] in cache[handle]
    except Exception as exc:  # noqa: BLE001 - an unresolved rule never widens access
        logger.info("[episodes] file access check failed closed: %s", type(exc).__name__)
        return False


def find_files(store: Any, *, q: str = "", person: str = "", chat: str = "", since: Any = None, until: Any = None,
               cursor: Any = "", limit: int = PAGE, episode: str = "", visible: Optional[Callable[[Dict[str, Any]], bool]] = None,
               groups: Any = None) -> Dict[str, Any]:
    """Stored files newest first, by name or kept text, person, chat, time, or the episode they came with.
    groups: what one reader may read (None = the owner, every file; [] = none); see file_allowed."""
    limit = max(1, min(MAX_PAGE, int(limit or PAGE)))
    if groups is not None and not groups:
        return {"files": [], "next": ""}
    idx = _index()
    if visible is not None:
        idx = {k: v for k, v in idx.items() if visible(v)}
    names = Names(store)
    if episode:
        ep = get(store, episode, groups=groups)
        rows = files_of(ep, idx, names) if ep else []
        return {"files": rows, "next": ""}
    lo, hi = day_bound(since), day_bound(until, end=True)
    b_ts, _ = _cursor(cursor)
    want = _like_words(q)
    from .. import filestore
    chat_keys: Optional[set] = None
    if chat:
        cq = chat.strip()
        chat_keys = {str(v.get("chat_id") or "") for v in idx.values()
                     if (chat_ref(v.get("chat_id") or "") == cq if _CHAT_REF.fullmatch(cq) else
                         cq.lower() in (names.label(str(v.get("chat_id") or "")) + " " + str(v.get("chat") or "")).lower())}
    rows = []
    for stored, ent in idx.items():
        at = _file_at(ent)
        if lo is not None and at < lo or hi is not None and at >= hi or b_ts is not None and at >= b_ts:
            continue
        if chat_keys is not None and str(ent.get("chat_id") or "") not in chat_keys:
            continue
        row = file_row(stored, ent, names)
        if person and person.lower() not in (row["who"]["name"] + " " + str(ent.get("sender") or "")).lower():
            continue
        if want:
            hay = " ".join([row["name"], row["who"]["name"], row["where"]["label"], str(ent.get("chat") or "")]).lower()
            text = (filestore.cached_text(stored) or "").lower()
            if not all(w in hay or w in text for w in want):
                continue
        rows.append(row)
    rows.sort(key=lambda r: (r["at"], r["stored_name"]), reverse=True)
    if groups is not None:
        # Newest first, only this reader's, until a page and one more are found.
        seen: Dict[str, Any] = {}
        kept = []
        for r in rows:
            if file_allowed(store, r, names, groups, idx, seen):
                kept.append(r)
                if len(kept) > limit:
                    break
        rows = kept
    page = rows[:limit]
    for r in page:
        if "episode" not in r:
            r["episode"] = episode_of_file(store, r, names)
        with_line(r)
    nxt = f"{page[-1]['at']!r}:" if len(rows) > limit and page else ""
    return {"files": page, "next": nxt}


def file_by_ref(ref: str) -> Optional[Tuple[str, Dict[str, Any], str]]:
    """(stored name, index entry, the path on disk) for a handle, from the store's own index only."""
    if not _FILE_REF.fullmatch(str(ref or "")):
        return None
    for stored, ent in _index().items():
        if file_ref(stored) == ref:
            real = next((p for p in _paths(stored, ent) if os.path.isfile(p)), "")
            return (stored, ent, real) if real else None
    return None


def public(ep: Dict[str, Any]) -> Dict[str, Any]:
    """An episode without its server-side parts (raw text, chat key, row)."""
    return {k: v for k, v in ep.items() if not k.startswith("_")}


def public_file(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_") and k != "stored_name"}


# ---- for a run: the episodes whole, as text -------------------------------------------------------------------------------
RUN_PAGE_CHARS = 20000


def source_line(ep: Dict[str, Any]) -> str:
    """Where an episode that keeps a pointer lives, as one line: its system, title, time and link; "" for any other."""
    if ep.get("kind") == "item":
        return ("source: memory only. Where it was said could not be confirmed (" + str(ep.get("unconfirmed") or "")
                + "), so no stored message is shown for it.")
    p = ep.get("_pointer")
    if p is None:
        return ""
    line = "source: " + (p.label if ep.get("withheld") else mempointer.label(p, link=True))
    if ep.get("original") == "gone":
        line += (f"\nThe original could not be opened ({ep.get('original_why') or 'it could not be read'}); "
                 "what memory kept of it is shown instead.")
    return line


def render(ep: Dict[str, Any], *, offset: int = 0, files: Optional[List[Dict[str, Any]]] = None) -> str:
    """One episode as a run reads it: who, where, when, then the words whole (a very long one in pages). An episode
    that keeps a pointer says where its original lives, and, when the original could not be opened, says so in one
    line before its gist."""
    src = source_line(ep)
    out = _render(ep, offset=offset, files=files)
    if not src:
        return out
    head, sep, rest = out.partition("\n")
    return head + "\n" + src + (sep + rest if sep else "")


def _render(ep: Dict[str, Any], *, offset: int = 0, files: Optional[List[Dict[str, Any]]] = None) -> str:
    where = ep["where"]["label"]
    if ep.get("kind") == "text":
        head = (f"episode {ep['id']} | a text {_owner()} (the owner) asked to keep word for word: \"{ep.get('subject') or ''}\""
                f" | saved {when_text(ep['at'])}" + (" | replaced since by a newer wording" if ep.get("retired") else ""))
        roles = [sh["role"] for sh in ep.get("shared") or [] if sh.get("role")]
        if roles:
            head += "\nShared with the role" + ("s " if len(roles) > 1 else " ") + ", ".join(roles)
        body = ep.get("text") or ""
        page = body[offset:offset + RUN_PAGE_CHARS]
        tail = ""
        if offset + len(page) < len(body):
            tail = (f"\n(continues: call memory_episodes with episode={ep['id']} and offset={offset + len(page)}; "
                    f"{len(body) - offset - len(page)} more characters)")
        elif offset:
            tail = "\n(end of this episode)"
        return head + "\nThe words, exactly as kept (quote them unchanged):\n" + page + tail
    if ep.get("kind") == "meeting":
        shared = ep.get("shared") or []
        whose = "shared in a chat" if shared else "the owner's"
        head = f"episode {ep['id']} | meeting note (Granola), {whose} | held {when_text(ep['at'])}"
        if shared:
            head += "\nShared: " + "; ".join(
                " ".join(x for x in [f"in {sh['chat']}" if sh.get("chat") else "in a chat",
                                     f"by {sh['by']}" if sh.get("by") else "", f"on {when_text(sh['at'])}"] if x)
                for sh in shared)
        if ep.get("withheld"):
            return head + "\n[withheld: may concern patient information]"
        body = ep.get("text") or ""
        page = body[offset:offset + RUN_PAGE_CHARS]
        tail = ""
        if offset + len(page) < len(body):
            tail = (f"\n(continues: call memory_episodes with episode={ep['id']} and offset={offset + len(page)}; "
                    f"{len(body) - offset - len(page)} more characters)")
        elif offset:
            tail = "\n(end of this episode)"
        return head + "\n" + page + tail
    head = (f"episode {ep['id']} | {ep['who']['name']}"
            + (" (the owner)" if ep["who"]["role"] == "owner" else f" ({_assistant()}, you)" if ep["who"]["role"] == "bot" else "")
            + f" | {('group chat ' + where) if ep['where'].get('group') else where} on {channel_word(ep['where']['channel']) or ep['where']['channel'] or 'unknown channel'}"
            + f" | {when_text(ep['at'])}")
    if ep.get("withheld"):
        return head + "\n[withheld: may concern patient information]"
    if ep.get("kind") == "telegram" and ep.get("messages"):
        body = "\n".join(f"[{datetime.fromtimestamp(m['at'], tz=timezone.utc).astimezone(TZ).strftime('%H:%M')}] "
                         f"{m['who']['name']}: {m['text']}" for m in ep["messages"])
    elif ep.get("kind") == "mail":
        body = (f"Subject: {ep.get('subject') or ''}\n\n" + (ep.get("text") or "")
                + (f"\n\nAttachments named in the email: {', '.join(ep['mail_files'])}" if ep.get("mail_files") else ""))
    else:
        body = ep.get("text") or ""
    page = body[offset:offset + RUN_PAGE_CHARS]
    tail = ""
    if offset + len(page) < len(body):
        tail = (f"\n(continues: call memory_episodes with episode={ep['id']} and offset={offset + len(page)}; "
                f"{len(body) - offset - len(page)} more characters)")
    elif offset:
        tail = "\n(end of this episode)"
    out = head + "\n" + (page if page.strip() else "(no words: only a file came with it)") + tail
    if ep.get("sent"):
        out += "\n" + sent_line(ep["sent"])
    if files:
        out += "\nfiles that came with it: " + "; ".join(
            f"{f['name']} (stored_name {f['stored_name']})" for f in files if not f.get("withheld"))
    return out


def sent_line(sent: Dict[str, Any]) -> str:
    """What the record says about a thing the assistant sent: what it was, to whom, what for, and the steps that followed it."""
    kind = {"card": "an approval or question card", "proof": "a proof", "file": "a file, picture or clip", "email": "an email",
            "text": "a message", "other": "a message", "reply": "a reply", "proof_step": "a step after a proof",
            "card_outcome": "what became of a card"}.get(str(sent.get("kind") or ""), "a message")
    bits = [f"sent: {kind}" + (f" to {sent['to']}" if sent.get("to") else "")]
    why = sent.get("for") or {}
    if (why.get("request") or {}).get("about"):
        bits.append(f"for the request: {why['request']['about']}")
    if why.get("about"):
        bits.append(f"about: {why['about']}")
    if why.get("on_approve"):
        bits.append(f"On Approve: {why['on_approve']}")
    if why.get("session"):
        s = why["session"]
        bits.append("from the session " + " on ".join(x for x in (s.get("session") or s.get("session_id"), s.get("host")) if x))
    if sent.get("review"):
        bits.append(f"review {sent['review']}")
    if sent.get("private"):
        bits.append("kept private to the owner")
    out = "; ".join(bits)
    steps = sent.get("steps") or []
    if steps:
        out += "\nsteps after it: " + "; ".join(f"{st['part'].split(':')[0]} (episode {st['episode']})" for st in steps if st.get("episode"))
    return out


def brief(ep: Dict[str, Any]) -> str:
    if ep.get("kind") == "text":
        return f"{ep['id']} | {ep['who']['name']} | {when_text(ep['at'])} | \"{ep.get('subject') or ''}\""
    return (f"{ep['id']} | {ep['who']['name']} | {when_text(ep['at'])} | "
            + (WITHHELD if ep.get("withheld") else first_line(ep.get("text") or "") or "(a file)"))
