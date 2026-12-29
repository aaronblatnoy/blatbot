"""Memory keeps what cannot be looked up again: for anything that lives in another system, a pointer.

The owner's rule (2026-12-18): "memory should only hold what the agent can't look up again. If something already
lives in another system, such as an issue tracker, you should save a pointer instead", "while still using graphiti",
"and while still being able to point to the direct information".

So the graph (gate/graphmem.py, Graphiti) still learns its facts from the whole text of every episode, exactly as
before, and every fact still leads to the episode it was learned from (Graphiti's own provenance). What changes is
what the episode keeps once its facts are learned: for a kind whose original lives in a system the assistant can read
again, the episode keeps a pointer to that original instead of a copy of it. A kind that exists only here is kept
whole, as before.

A pointer says where the original is and how to open it:

  system      a key of SYSTEMS (its label is what a person reads: "Mail", "Telegram"; never a product name made up
              for one instance; the private folder may rename a label)
  connection  the connection or line that reads it (a connection's own name, a channel), or ""
  account     the account inside that system (a mailbox's key), or ""
  ids         the item's identifier(s) in that system: name=value pairs (message=..., chat=..., first=..., last=...)
  link        a direct link when the system has one, or ""
  at          when (ISO time, UTC)
  who         who wrote or attended it, a few names
  title       its title, subject or place
  gist        at most two sentences, built in code from what the writer already has (no model call); "" for a
              short chat message, where the pointer alone is enough

render() is the short text an episode stores; parse() reads it back; validate() says what is wrong with one.

KINDS is the table of episode kinds, by the prefix of the episode's name. Each says what it is, whether it is kept
as a "pointer" (the original lives in a system the assistant can read again) or "whole" (it exists only here), and for
a pointer kind the system whose reader opens the original. A writer whose kind is not in the table fails a test
(tests/test_memory_pointers.py). The owner's own breakdown of the types of memory an always-on agent should store is
the `type` column of this table: one of his four (TYPES), POINTER_ONLY for a kind whose original lives elsewhere, or
UNPLACED for a kind kept whole that his list has no place for yet.

An item whose words are no longer than its pointer is kept whole (attach: nothing would be saved). A stored message
can be given its number again (the store numbered its rows from 1 after moving to a new database), so a message
pointer also carries its chat and the opening of its words (as digests, message_ids) and opening it checks them
(same_row): a number that now holds another message is said to be no longer there, never shown.

open_original() opens a pointer's original through that system's own read tool (READERS). It never decides who may
read it: the caller has already asked the memory rule (gate/episodes.py allowed, gate/brainaccess.py), exactly as for
any episode. A system that cannot be reached gives (None, why); the caller then says so in one line and shows the
gist.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from inkbox_claude.instance import private

logger = logging.getLogger(__name__)

MARK = "[memory pointer]"          # the first line of every stored pointer (the memory service checks it too)
GIST_CHARS = 320                   # a gist is at most two sentences and at most this long
SHORT_CHARS = 280                  # a chat message this short needs no gist: the pointer alone is enough
TITLE_CHARS = 160
WHO_MAX = 6
READ_TIMEOUT = 45.0

# ---- the systems a pointer can name ---------------------------------------------------------------------------------
# key -> label (what a person reads) and what the original is there. The private folder may rename a label
# (mempointer.yaml `labels: {mail: Work mail}`); the keys never change.
_SYSTEMS: Dict[str, Dict[str, str]] = {
    "messages": {"label": "Messages", "what": "the assistant's own stored message rows"},
    "mail": {"label": "Mail", "what": "a watched mailbox, read through its connection"},
    "telegram": {"label": "Telegram", "what": "the owner's own chat account, read through its read-only reader"},
    "whatsapp": {"label": "WhatsApp", "what": "the assistant's own chat line, and its stored message rows"},
    "sessions": {"label": "Claude Code", "what": "the owner's coding session files on his own computer"},
    "meetings": {"label": "Granola", "what": "the meeting notes service, and the stored meeting_notes rows"},
    "requests": {"label": "Tasks", "what": "the assistant's own record of a request and the result it stored"},
}


def _labels() -> Dict[str, str]:
    try:
        return {str(k): str(v) for k, v in dict(private("mempointer", "labels", {}) or {}).items() if str(v).strip()}
    except Exception:  # noqa: BLE001 - a bad setting keeps the default labels
        return {}


SYSTEMS: Dict[str, Dict[str, str]] = {k: dict(v, label=_labels().get(k, v["label"])) for k, v in _SYSTEMS.items()}


def system_label(system: str) -> str:
    return (SYSTEMS.get(str(system or "")) or {}).get("label", "")


# ---- the kinds of episode ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Kind:
    prefix: str          # the episode name's prefix: "msg" for msg-<id>
    what: str            # one line
    keep: str            # "pointer" or "whole"
    system: str = ""     # pointer kinds: the system whose reader opens the original
    writer: str = ""     # the module that writes it
    type: str = ""       # the owner's breakdown of memory types: a key of TYPES, POINTER_ONLY or UNPLACED
    whole_when: str = "" # a pointer kind whose name matches this has no original to point at, so it is kept whole
    named: str = ""      # the prefix its episodes' names carry when it is not the kind's own key ("" = the key)

    @property
    def name_prefix(self) -> str:
        return self.named or self.prefix


# The owner's breakdown of the types of memory an always-on agent should store, as reported from the article he was
# quoting (2026-12-18). It reached this table through a summary, so it AWAITS HIS CONFIRMATION: change it here, in
# this one place (the keys are what the KINDS rows name). Left out by that list on purpose: anything that lives in
# another system (memory keeps a pointer to it, POINTER_ONLY below) and the full transcript.
TYPES: Dict[str, str] = {
    "instructions": "his instructions about how the assistant behaves, loaded at the start of every run",
    "about_him": "notes about him: his role, his preferences, his corrections",
    "told_him": "what the assistant already told him",
    "task_progress": "progress on each ongoing task",
}
POINTER_ONLY = "a pointer only: not one of the four"     # its original lives elsewhere; memory keeps where it is
UNPLACED = "not one of the four: his to place"           # kept whole, and his list has no place for it yet

KINDS: Dict[str, Kind] = {k.prefix: k for k in (
    Kind("msg", "one message in the assistant's own chats", "pointer", "messages", "gate/graphmem.py episode",
         type=POINTER_ONLY,
         whole_when=r"msg-\d{12,}"),     # written without a stored row (its name is a time): nothing to point at
    Kind("task", "the result of a finished task (the request's own record keeps it)", "pointer", "requests",
         "gate/taskresult.py", type="task_progress",
         named="msg"),                   # named after the one-line row in the chat, so that chat's readers read it
    Kind("gmail", "one email from a watched mailbox", "pointer", "mail", "mailledger.py", type=POINTER_ONLY),
    Kind("tgacct", "one day of the owner's own chat-account conversation with a team chat", "pointer", "telegram",
         "accountledger.py", type=POINTER_ONLY),
    Kind("claude", "what the owner did in one day of a coding session", "pointer", "sessions", "gate/claudeledger.py",
         type=POINTER_ONLY),
    Kind("wa", "one day of a chat the assistant's own line is in", "pointer", "whatsapp", "whatsappledger.py",
         type=POINTER_ONLY),
    Kind("granola", "one meeting note", "pointer", "meetings", "gate/meetingnotes.py", type=POINTER_ONLY),
    Kind("text", "a text the owner asked to keep word for word", "whole", "", "gate/savedtexts.py", type=UNPLACED),
    Kind("dream", "a correction the nightly review made to what was learned", "whole", "", "gate/dream.py",
         type="about_him"),
    Kind("memory", "a note the assistant wrote for itself", "whole", "", "", type=UNPLACED),
    Kind("taskcard", "where one of the owner's tasks stood when it ended: what was done on it and what was left",
         "whole", "", "gate/taskgraph.py", type="task_progress"),    # as short as a pointer to it would be
)}


def kind_of(name: Any) -> str:
    """The kind prefix of an episode name ("gmail" for gmail-<account>-<id>), or ""."""
    m = re.match(r"([a-z]+)-", str(name or ""))
    return m.group(1) if m else ""


def kind(name_or_prefix: Any) -> Optional[Kind]:
    s = str(name_or_prefix or "")
    return KINDS.get(s) or KINDS.get(kind_of(s))


def keeps_pointer(name_or_prefix: Any) -> bool:
    k = kind(name_or_prefix)
    return bool(k and k.keep == "pointer")


# ---- the pointer ---------------------------------------------------------------------------------------------------------
_ID_VALUE = re.compile(r"[^\s,=;]{1,200}")
_ID_NAME = re.compile(r"[a-z][a-z_]{0,30}")
_FIELDS = ("system", "connection", "account", "ids", "link", "at", "who", "title", "gist")


@dataclass
class Pointer:
    system: str
    ids: Dict[str, str]
    connection: str = ""
    account: str = ""
    link: str = ""
    at: str = ""
    who: List[str] = field(default_factory=list)
    title: str = ""
    gist: str = ""

    @property
    def label(self) -> str:
        return system_label(self.system)


def _one_line(value: Any, limit: int = 400) -> str:
    return " ".join(str(value or "").split())[:limit]


def _iso(at: Any) -> str:
    if at in (None, ""):
        return ""
    if isinstance(at, (int, float)):
        return datetime.fromtimestamp(float(at), tz=timezone.utc).isoformat()
    if isinstance(at, datetime):
        return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    s = str(at).strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def gist_of(text: Any, *, title: str = "", short: int = 0) -> str:
    """At most two sentences of `text`, from its first line that says something (a title already shown is not
    repeated), cut at a word and never longer than GIST_CHARS. "" when the text is no longer than `short`."""
    raw = str(text or "").strip()
    if short and len(raw) <= short:
        return ""
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip() and ln.strip() != title.strip()]
    while len(lines) > 1 and re.fullmatch(r"[^.!?]{0,40},", lines[0]):
        lines.pop(0)                    # a greeting ("Hi Sam,") says nothing
    t = " ".join(lines)
    t = " ".join(t.split())
    if not t:
        return ""
    parts = [p for p in _SENTENCE.split(t) if p.strip()]
    out = " ".join(parts[:2])
    if len(out) > GIST_CHARS:
        out = " ".join(parts[:1])
    if len(out) > GIST_CHARS:
        cut = out[:GIST_CHARS].rsplit(" ", 1)[0].rstrip(",;:")
        out = cut + "..."
    return out


def build(system: str, *, ids: Dict[str, Any], connection: str = "", account: str = "", link: str = "",
          at: Any = None, who: Iterable[Any] = (), title: str = "", gist: str = "") -> Pointer:
    """A pointer from the fields a writer already has. Values are put on one line; who is cut to a few names."""
    names: List[str] = []
    for w in who or ():
        n = _one_line(w, 120).replace(";", ",")   # "; " separates names in the stored line
        if re.fullmatch(r"\+?[\d\s().-]{7,}", n):
            continue                    # a number is not a name: the stored row or the system knows who it is
        if n and n not in names:
            names.append(n)
    link = _one_line(link, 600)
    if not re.fullmatch(r"https?://\S+", link):
        link = ""                       # only a web address is a link
    return Pointer(system=str(system or ""), ids={str(k): _one_line(v, 200) for k, v in (ids or {}).items()},
                   connection=_one_line(connection, 120), account=_one_line(account, 120), link=link,
                   at=_iso(at), who=names[:WHO_MAX], title=_one_line(title, TITLE_CHARS), gist=_one_line(gist, GIST_CHARS + 3))


def validate(p: Any) -> List[str]:
    """What is wrong with a pointer ([] when it is good)."""
    if not isinstance(p, Pointer):
        return ["not a pointer"]
    bad = []
    if p.system not in SYSTEMS:
        bad.append(f"unknown system {p.system!r}")
    if not p.ids:
        bad.append("no identifier")
    for k, v in p.ids.items():
        if not _ID_NAME.fullmatch(k) or not _ID_VALUE.fullmatch(v):
            bad.append(f"bad identifier {k!r}")
    if p.link and not re.fullmatch(r"https?://\S+", p.link):
        bad.append("link is not a web address")
    if p.at and not _iso(p.at):
        bad.append("unreadable time")
    if len([s for s in _SENTENCE.split(p.gist) if s.strip()]) > 2 or len(p.gist) > GIST_CHARS + 3:
        bad.append("gist longer than two sentences")
    for name in ("connection", "account", "title", "gist", "link"):
        if "\n" in getattr(p, name):
            bad.append(f"{name} is not one line")
    return bad


def valid(p: Any) -> bool:
    return not validate(p)


def render(p: Pointer) -> str:
    """The short text a pointer episode stores: the mark line, then one `name: value` line per field that has one."""
    lines = [f"{MARK} the original lives in {p.label or p.system}", f"system: {p.system}"]
    if p.connection:
        lines.append(f"connection: {p.connection}")
    if p.account:
        lines.append(f"account: {p.account}")
    lines.append("ids: " + ", ".join(f"{k}={v}" for k, v in p.ids.items()))
    for name in ("link", "at"):
        if getattr(p, name):
            lines.append(f"{name}: {getattr(p, name)}")
    if p.who:
        lines.append("who: " + "; ".join(p.who))
    for name in ("title", "gist"):
        if getattr(p, name):
            lines.append(f"{name}: {getattr(p, name)}")
    return "\n".join(lines)


def is_pointer(text: Any) -> bool:
    return str(text or "").startswith(MARK)


def parse(text: Any) -> Optional[Pointer]:
    """A stored pointer read back, or None for anything else (a whole episode, a broken pointer)."""
    s = str(text or "")
    if not is_pointer(s):
        return None
    got: Dict[str, str] = {}
    for line in s.split("\n")[1:]:
        k, sep, v = line.partition(": ")
        if sep and k in _FIELDS and k not in got:
            got[k] = v.strip()
    ids: Dict[str, str] = {}
    for pair in (got.get("ids") or "").split(", "):
        k, sep, v = pair.partition("=")
        if sep and k.strip():
            ids[k.strip()] = v.strip()
    p = Pointer(system=got.get("system", ""), ids=ids, connection=got.get("connection", ""),
                account=got.get("account", ""), link=got.get("link", ""), at=got.get("at", ""),
                who=[w.strip() for w in (got.get("who") or "").split("; ") if w.strip()],
                title=got.get("title", ""), gist=got.get("gist", ""))
    return p if valid(p) else None


def label(p: Pointer, *, link: bool = False) -> str:
    """Where a fact was learned, as one line: 'Mail "Quarterly plan", 2026-12-01' (with its link when asked)."""
    bits = [p.label or p.system]
    if p.title:
        bits[0] += f' "{p.title}"'
    if p.at:
        bits.append(p.at[:10])
    out = ", ".join(bits)
    if link and p.link:
        out += f", {p.link}"
    return out


def card_line(p: Pointer) -> str:
    """What a card shows of a pointer: its system's label and its title (else its gist), never an identifier."""
    words = p.title or p.gist or "an item"
    return f"{p.label or 'Memory'}: {words}"


def public(p: Pointer) -> Dict[str, Any]:
    """A pointer as the console and a run's source list see it: what a person reads, no identifier."""
    return {"system": p.label or p.system, "title": p.title, "at": p.at, "link": p.link, "who": list(p.who),
            "gist": p.gist}


# ---- payloads: every writer's message carries its kind, and a pointer kind its pointer ----------------------------------
WHOLE_MARK = "_whole"      # a payload message's own note, never sent: why a pointer kind is kept whole (wire() drops it)
SHORTER = "its words are no longer than their pointer"


def shorter_than_pointer(content: Any, pointer_text: Any) -> bool:
    """True when an item's words are no longer than the pointer that would replace them: then a pointer saves
    nothing, and the item is kept whole (new items here, existing ones in gate/memconvert.py)."""
    return len(str(content or "")) <= len(str(pointer_text or ""))


def attach(message: Dict[str, Any], kind_prefix: str, pointer: Optional[Pointer] = None) -> Dict[str, Any]:
    """One payload message with its kind and, for a pointer kind, the pointer text the memory service stores once it
    has learned the facts from `content` (the whole text). An item whose words are no longer than its pointer is sent
    with no pointer, so the service keeps it whole (WHOLE_MARK says why, inside the gateway only)."""
    message["kind"] = kind_prefix
    if pointer is not None:
        text = render(pointer)
        if shorter_than_pointer(message.get("content"), text):
            message[WHOLE_MARK] = SHORTER
        else:
            message["pointer"] = text
    return message


def wire(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The payload as the memory service is sent it: the gateway's own notes (keys starting "_") left out."""
    out = {k: v for k, v in (payload or {}).items() if not str(k).startswith("_")}
    if isinstance(out.get("messages"), list):
        out["messages"] = [{k: v for k, v in m.items() if not str(k).startswith("_")} if isinstance(m, dict) else m
                           for m in out["messages"]]
    return out


def check(payload: Any) -> Tuple[bool, str]:
    """Whether a payload may be written: every message of a pointer kind carries a valid pointer. A whole kind is
    written as before. A message with no kind is read by its name's prefix."""
    try:
        for m in (payload or {}).get("messages") or []:
            k = str(m.get("kind") or kind_of(m.get("name")))
            entry = KINDS.get(k)
            if entry is None:
                continue
            if entry.keep == "pointer":
                if not m.get("pointer") and entry.whole_when and re.fullmatch(entry.whole_when, str(m.get("name") or "")):
                    continue        # nothing elsewhere to point at: kept whole
                if not m.get("pointer") and m.get(WHOLE_MARK) == SHORTER and len(str(m.get("content") or "")) <= 2000:
                    continue        # no longer than its pointer would be: kept whole (attach decided)
                p = parse(m.get("pointer"))
                if p is None:
                    return False, f"a {k} episode without a valid pointer"
                if p.system != entry.system:
                    return False, f"a {k} episode pointing at {p.system}"
            elif m.get("pointer"):
                return False, f"a {k} episode is kept whole and carries no pointer"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"unreadable payload ({type(exc).__name__})"


# ---- opening the original ------------------------------------------------------------------------------------------------
Reader = Callable[[Pointer, Any], Optional[str]]
READERS: Dict[str, Reader] = {}
_loop: Dict[str, Any] = {"loop": None}
_loop_lock = threading.Lock()


def register_loop(loop: Any) -> None:
    """The gateway's own event loop: a reader that needs the gateway's connections (a mailbox, the chat account) runs
    its call there, from whatever thread asks."""
    with _loop_lock:
        _loop["loop"] = loop


def run_async(coro: Any, timeout: float = READ_TIMEOUT) -> Any:
    """Run one coroutine to its answer from synchronous code: on the gateway's loop when one is registered and this
    is another thread, else on a loop of its own."""
    loop = _loop["loop"]
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if loop is not None and loop.is_running() and loop is not current:
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), loop).result(timeout + 5)
    if current is None:
        return asyncio.run(asyncio.wait_for(coro, timeout))
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, asyncio.wait_for(coro, timeout)).result(timeout + 5)


def set_reader(system: str, fn: Optional[Reader]) -> None:
    """A system's reader (tests set a fake one). None puts the built-in reader back."""
    if fn is None:
        READERS.pop(system, None)
    else:
        READERS[system] = fn


def _reader(system: str) -> Optional[Reader]:
    if system in READERS:
        return READERS[system]
    return _BUILT_IN.get(system)


class Unreachable(Exception):
    """A reader's plain reason the original cannot be opened from here (said to the reader as it is)."""


def open_original(p: Pointer, store: Any = None) -> Tuple[Optional[str], str]:
    """(the original text, "") through the system's own read tool, or (None, why it could not be opened). Never
    raises. The caller has already decided this reader may read it."""
    fn = _reader(p.system)
    if fn is None:
        return None, f"{p.label or p.system} has no reader here"
    try:
        text = fn(p, store)
    except Unreachable as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 - an unreachable system is said in one line, never a failure
        logger.info("[mempointer] %s original not opened: %s", p.system, type(exc).__name__)
        return None, f"{p.label or p.system} did not answer ({type(exc).__name__})"
    if text is None or not str(text).strip():
        return None, f"it is no longer in {p.label or p.system}"
    return str(text), ""


# The built-in readers. Each answers the original in the same shape the episode stored before pointers, so the
# episode views (gate/episodes.py) read it unchanged.
SAME_TIME_S = 2.0      # two records of one moment (an episode's time and the payload it was written from) agree to this
GONE = "the original is no longer there"


def _ts(value: Any) -> Optional[float]:
    iso = _iso(value)
    return datetime.fromisoformat(iso).timestamp() if iso else None


def same_time(a: Any, b: Any, tolerance: float = SAME_TIME_S) -> bool:
    """Whether two recorded times (epoch seconds or ISO) are the same moment, to `tolerance` seconds."""
    ta, tb = _ts(a), _ts(b)
    return ta is not None and tb is not None and abs(ta - tb) <= tolerance


OLD_POINTER_S = 600.0  # a pointer written before it carried chat= and words=: its time against the row's, this close


def digest(value: Any) -> str:
    """Ten hex digits standing for a value (a chat, the opening of a message's words): enough to tell two rows
    apart, and nothing a person can read back."""
    import hashlib
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:10]


def row_words(text: Any) -> str:
    """A stored message's own words: the bridge's group marker left out, whitespace as single spaces."""
    from .ownertext import split_group_tag
    _group, _, body = split_group_tag(str(text or ""))
    return " ".join(body.split())


def words_key(text: Any) -> str:
    """What a message pointer checks of the row's words: the opening of them (a later message joined to the same
    row only adds words at its end), as a digest."""
    return digest(row_words(text)[:200])


def message_ids(message_id: Any, chat_id: Any, row_text: Any) -> Dict[str, str]:
    """A message pointer's identifiers: the row's number, and what tells that row from another one given the same
    number later (its chat and the opening of its words, as digests). Its time is the pointer's `at`."""
    return {"message": str(int(message_id)), "chat": digest(chat_id), "words": words_key(row_text)}


def same_row(p: Pointer, row: Dict[str, Any]) -> bool:
    """Whether a stored row is the message a pointer was written for. The row's time alone cannot say it (the store
    dates a row again when it learns when it really arrived or was sent), so a pointer carrying chat= and words=
    is checked by those; an earlier one by its time."""
    if p.ids.get("words"):
        return (p.ids.get("chat") == digest(row.get("chat_id")) and p.ids.get("words") == words_key(row.get("text")))
    return same_time(row.get("created_at"), p.at, OLD_POINTER_S)


def _read_message(p: Pointer, store: Any) -> Optional[str]:
    """The stored row the pointer names, only when it is the same message: row numbers can be used again (a store
    moved to a new database numbers its rows from 1), so a row whose number now holds another message is never
    shown (same_row)."""
    from . import episodes, taskresult
    mid = p.ids.get("message", "")
    if store is None or not mid.isdigit():
        return None
    row = episodes.message_row(store, int(mid))
    if not row:
        return None
    if not same_row(p, row):
        raise Unreachable(f"{GONE}: that stored message number now holds another message")
    return taskresult.expanded_text(store, row)


def _read_request(p: Pointer, store: Any) -> Optional[str]:
    """A finished task's result, from the request's own record, only when it is the same request (its number can be
    used again; its creation time cannot)."""
    from . import taskresult
    rid, created = p.ids.get("request", ""), p.ids.get("created", "")
    if store is None or not rid.isdigit():
        return None
    req = store.get_request(int(rid))
    if req is None:
        return None
    if not created.isdigit() or int(float(getattr(req, "created_at", 0) or 0)) != int(created):
        raise Unreachable(f"{GONE}: that request number now holds another request")
    return taskresult.note_of(req)


def _read_mail(p: Pointer, store: Any) -> Optional[str]:
    from .. import mailledger
    mid = p.ids.get("message", "")
    box = next(((s, a) for s, a in _mailboxes() if mailledger.account_key(s, a) == p.account), None)
    if not mid or box is None:
        return None
    server, account = box
    text = run_async(mailledger.Reader().call(f"mcp__{server}__get_gmail_messages_content_batch", {
        "user_google_email": account, "message_ids": [mid], "format": "full", "body_format": "text"}))
    rows = [r for r in mailledger.content_rows(text) if str(r.get("id") or r.get("message_id") or "") == mid]
    if not rows or rows[0].get("error"):
        return None
    ep = mailledger.episode(server, account, rows[0])
    return ep["messages"][0]["content"] if ep else None


def _mailboxes() -> List[Tuple[str, str]]:
    from .. import mailledger
    pairs: List[Tuple[str, str]] = []
    try:
        pairs += list(mailledger.accounts())
    except Exception:  # noqa: BLE001
        pass
    pairs += [(m["server"], m["account"]) for m in mailledger.mailboxes()]
    return list(dict.fromkeys(pairs))


def _read_telegram(p: Pointer, store: Any) -> Optional[str]:
    from .. import accountledger
    chat, first, last = p.ids.get("chat", ""), p.ids.get("first", ""), p.ids.get("last", "")
    if not re.fullmatch(r"-?\d+", chat) or not first.isdigit() or not last.isdigit():
        return None
    lo, hi = int(first), int(last)
    reader = accountledger.SubprocessReader()
    msgs = run_async(reader.read(int(chat), lo - 1, min(1000, hi - lo + 50)))
    run = [m for m in msgs or [] if lo <= int(m.get("id") or 0) <= hi]
    if not run:
        return None
    where = p.title or "chat"
    kind_word = "dm" if where.startswith("direct chat with ") else "group"
    title = where[len("direct chat with "):] if kind_word == "dm" else where[len("group chat "):]
    ep = accountledger.episode({"id": chat, "title": title or chat, "kind": kind_word}, run, label="owner")
    return ep["messages"][0]["content"] if ep else None


def _read_whatsapp(p: Pointer, store: Any) -> Optional[str]:
    """The run's messages as the gateway stored them (its own message rows of that chat), as a transcript."""
    from . import brainaccess, episodes
    conv, first, last = p.ids.get("conversation", ""), p.ids.get("first", ""), p.ids.get("last", "")
    if store is None or not first.isdigit() or not last.isdigit():
        return None
    chat = brainaccess.ledger_chat(f"wa-{conv}-{first}-{last}") or ""
    if not chat:
        return None
    rows = episodes.message_rows(store, chats=[chat], since=float(first) - 120, until=float(last) + 121, limit=400)
    if not rows:
        return None
    names = episodes.Names(store)
    lines = []
    for r in sorted(rows, key=lambda r: (float(r["created_at"]), int(r["id"]))):
        ep = episodes.from_message(r, names)
        hm = datetime.fromtimestamp(float(r["created_at"]), tz=timezone.utc).astimezone(episodes.TZ).strftime("%H:%M")
        text = " ".join(str(ep["text"]).split())
        if text:
            lines.append(f"[{hm}] {ep['who']['name']}: {text}")
    if not lines:
        return None
    day = datetime.fromtimestamp(float(first), tz=timezone.utc).astimezone(episodes.TZ).strftime("%Y-%m-%d")
    return f"WhatsApp {p.title or 'chat'}, {day} (times US Eastern):\n" + "\n".join(lines)


def _read_meeting(p: Pointer, store: Any) -> Optional[str]:
    from . import meetingnotes
    note = p.ids.get("note", "")
    row = meetingnotes.get(store, note) if store is not None and note else None
    if not row:
        return None
    return meetingnotes.body(dict(row, transcript=None, context=""))


def _read_session(p: Pointer, store: Any) -> Optional[str]:
    # The session file is on the owner's own computer, under a folder its file link never opens (gate/macfiles.py
    # refuses every hidden folder in home). The pointer says where it is; nothing here reads it.
    raise Unreachable("the session file is on the owner's own computer, which this server does not open")


_BUILT_IN: Dict[str, Reader] = {"messages": _read_message, "mail": _read_mail, "telegram": _read_telegram,
                                "whatsapp": _read_whatsapp, "meetings": _read_meeting, "sessions": _read_session,
                                "requests": _read_request}
