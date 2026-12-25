"""No opaque identifier on a card, ever.

The owner, 2026-12-18, about a ready card whose body was a held call's raw inputs (four 24-character application
identifiers joined with commas, "Wait: True", "Timeout seconds: 600"): "no uuids ever." Every card is checked here in
code, never by asking a model:

* the detector (opaque, find): what a person cannot read as a name. A UUID; a token of 16 or more letters and digits
  (or hex with dashes) that mixes letters and digits the way a generated key does; the value of an argument or field
  whose name says it is one (id, uuid, key, token, ref, hash, cursor, "*_id", "*_uuid", "tag_or_uuid") when that value
  is not a plain word; a bare row number shown as "id: 134"; an internal handle ("tg:<digits>",
  "<source>:<server>:<hex>"). Never an email address, a link, a file name, a phone number, an amount, a date or a
  time, a percentage, a short code a person uses (a booking code, INV-2041) or a word or name of any length;
* the resolver (names_for, resolve): every identifier a held call carries is looked up to a name from what the
  request already holds, with no new call to any service, in this order: the item it came from, its task text, then
  the results the run already read (any object in a recorded tool result that carries the identifier next to a name,
  title, label, subject, display name, email or host name; note_result records them as the run reads). A comma- or
  list-joined value is resolved item by item;
* the guard (guard): the last step of every card renderer. Any identifier left in a card's text becomes its name
  when it resolves, else a plain noun and count from the tool and argument ("4 applications"), never the identifier;
  a line left empty by that is dropped. Each replacement is logged ("[cards] #<request>: identifier kept off the card
  (<tool>.<argument>)") so every leak becomes a test; the identifier itself is never logged, and the raw call stays on
  the request's record and the console as before.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

NAMES_KEY = "card_names"       # request status: identifier -> [name, kind], read from the run's own tool results
NAMES_MAX = 600                # identifiers kept per request
NAME_FIELDS = ("name", "title", "label", "subject", "display_name", "displayName", "email", "fqdn")
LIST_MAX = 6                   # names listed on a card, then "and N more"

# -- the detector ---------------------------------------------------------------------------------------------------

_ID_WORDS = frozenset({"id", "ids", "uuid", "uuids", "guid", "uid", "key", "keys", "token", "tokens", "ref", "refs",
                       "hash", "hashes", "cursor", "sha", "oid", "rowid", "handle"})
_ID_EXACT = frozenset({"tag_or_uuid", "uuid_or_name", "id_or_name", "tag_or_id"})
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_RE = re.compile(rf"(?<![0-9a-z]){_UUID}(?![0-9a-z])", re.I)
_DASHED_HEX_RE = re.compile(r"^[0-9a-f]{4,}(?:-[0-9a-f]{4,})+$", re.I)
_HEX_RE = re.compile(r"^[0-9a-f]+$", re.I)
# A code a person reads and types (an invoice number, a booking code), even under an argument named "ref".
_PERSON_CODE_RE = re.compile(r"^(?:[A-Z]{2,6}-\d{2,8}|(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]{5,8})$")
_PLAIN_WORDS_RE = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .'&’/-])*$")
_EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
_FILE_RE = re.compile(r"(?<![\w.-])[\w][\w .()&'-]{0,120}?\.(?:[a-z][a-z0-9]{0,4})(?![\w-])", re.I)
# An internal handle: a short lower-case prefix, a colon, then a part that is a long number, hex or a generated key.
_HANDLE_RE = re.compile(r"(?<![\w:/@.-])[a-z][a-z0-9_-]{0,31}(?::[\w.-]+)+", re.I)
_TOKEN_RE = re.compile(r"(?<![\w@./:-])[A-Za-z0-9][A-Za-z0-9_-]{14,}(?![\w@-])")
_LABELLED_RE = re.compile(r"\b(?P<label>(?:[a-z]+[ _-])?(?:id|ids|uuid|guid|rowid|row id|ref|key|hash|cursor))"
                          r"\s*[:=#]\s*(?P<value>[\w-]+(?:,[\w-]+)*)", re.I)


def id_key(key: Any) -> bool:
    """Whether an argument or field name says its value is an identifier ("id", "event_id", "tag_or_uuid", "eventId")."""
    k = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key or "")).lower().strip("_")
    if not k:
        return False
    if k in _ID_EXACT:
        return True
    words = [w for w in re.split(r"[_\s-]+", k) if w]
    return bool(words) and (words[-1] in _ID_WORDS or (len(words) >= 2 and words[-2:] == ["or", "uuid"]))


def _transitions(token: str) -> int:
    kinds = ["d" if c.isdigit() else "a" for c in token if c.isalnum()]
    return sum(1 for a, b in zip(kinds, kinds[1:]) if a != b)


def generated(token: str) -> bool:
    """Whether one token (no spaces) reads as a generated key: a UUID, or 16 or more letters and digits (hex with
    dashes counts) that mix letters and digits the way no word, name or code a person uses does."""
    t = str(token or "").strip()
    if not t or " " in t:
        return False
    if _UUID_RE.fullmatch(t):
        return True
    bare = t.replace("-", "").replace("_", "")
    if len(bare) < 16 or not bare.isalnum():
        return False
    if not (any(c.isdigit() for c in bare) and any(c.isalpha() for c in bare)):
        return False
    if _DASHED_HEX_RE.match(t) or _HEX_RE.match(bare):
        return True
    # "AnnualReport2026" is a word with a year; "q7w2e9r4t6y1u8i3o5p0a2s4" is not.
    return _transitions(bare) >= 3


def handle(token: str) -> bool:
    """An internal handle: "tg:1234567", "<source>:<server>:<hex>", "<source>:<generated key>"."""
    t = str(token or "")
    if ":" not in t or "://" in t or "@" in t:
        return False
    head, _, rest = t.partition(":")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", head, re.I) or not rest:
        return False
    for part in rest.split(":"):
        if re.fullmatch(r"-?\d{5,}", part) or (len(part) >= 8 and _HEX_RE.match(part) and any(c.isdigit() for c in part)) \
                or generated(part):
            return True
    return False


def opaque(value: Any, key: str = "") -> bool:
    """The detector: whether a value (or one item of a list) is an identifier a person cannot read as a name.
    `key`: the argument or field name it came under ("event_id" says it is one, unless the value is a plain word)."""
    if value is None or isinstance(value, bool) or isinstance(value, (dict, list, tuple)):
        return False
    s = str(value).strip()
    if not s:
        return False
    if _EMAIL_RE.fullmatch(s) or _URL_RE.match(s):
        return False
    if key and id_key(key) and not _PLAIN_WORDS_RE.match(s) and not _PERSON_CODE_RE.match(s):
        return True
    if " " in s:
        return False
    if _FILE_RE.fullmatch(s) and not handle(s):
        return False
    return generated(s) or handle(s)


def _masked(text: str) -> List[Tuple[int, int]]:
    """The spans of a text no identifier is looked for in: links, email addresses, file names."""
    spans = [m.span() for m in _URL_RE.finditer(text)] + [m.span() for m in _EMAIL_RE.finditer(text)]
    for m in _FILE_RE.finditer(text):
        word = m.group(0).rsplit(" ", 1)[-1]
        spans.append((m.end() - len(word), m.end()))
    return spans


def find(text: Any, values: Iterable[str] = ()) -> List[Tuple[int, int, str]]:
    """Every identifier in a card's text as (start, end, the text found), in order, never inside a link, an email
    address or a file name. `values`: identifiers known from the held call (an argument whose name says it is one),
    found as whole tokens too."""
    s = str(text or "")
    masked = _masked(s)

    def free(a: int, b: int) -> bool:
        return not any(a < y and x < b for x, y in masked)
    found: List[Tuple[int, int, str]] = []
    for m in _UUID_RE.finditer(s):
        if free(*m.span()):
            found.append((m.start(), m.end(), m.group(0)))
    for m in _HANDLE_RE.finditer(s):
        if free(*m.span()) and handle(m.group(0).rstrip(".:")):
            tok = m.group(0).rstrip(".:")
            found.append((m.start(), m.start() + len(tok), tok))
    for m in _TOKEN_RE.finditer(s):
        if free(*m.span()) and generated(m.group(0)):
            found.append((m.start(), m.end(), m.group(0)))
    for m in _LABELLED_RE.finditer(s):
        for part in re.finditer(r"[\w-]+", m.group("value")):
            a, b = m.start("value") + part.start(), m.start("value") + part.end()
            if free(a, b) and part.group(0).isdigit():
                found.append((a, b, part.group(0)))
    for v in {str(v) for v in values if v is not None and len(str(v).strip()) >= 3}:
        for m in re.finditer(rf"(?<![\w$#@./-]){re.escape(v)}(?![\w%@-])", s):
            if free(*m.span()):
                found.append((m.start(), m.end(), m.group(0)))
    # Keep the outermost of overlapping finds.
    found.sort(key=lambda f: (f[0], -(f[1] - f[0])))
    out: List[Tuple[int, int, str]] = []
    for f in found:
        if out and f[0] < out[-1][1]:
            continue
        out.append(f)
    return out


def has_ids(text: Any) -> bool:
    return bool(find(text))


# -- the resolver ---------------------------------------------------------------------------------------------------

class Names:
    """Identifier -> (name, kind of thing), from what a request already holds."""

    def __init__(self) -> None:
        self.by_id: Dict[str, Tuple[str, str]] = {}

    def add(self, ident: Any, name: Any, kind: str = "") -> None:
        i = str(ident or "").strip()
        n = " ".join(str(name or "").split())
        if not i or not n or i == n or opaque(n) or len(n) > 120 or i in self.by_id:
            return
        self.by_id[i] = (n, str(kind or ""))

    def name(self, ident: Any) -> str:
        return (self.by_id.get(str(ident or "").strip()) or ("", ""))[0]

    def kind(self, ident: Any) -> str:
        return (self.by_id.get(str(ident or "").strip()) or ("", ""))[1]

    def __len__(self) -> int:
        return len(self.by_id)


def _name_of(row: Dict[str, Any]) -> str:
    for f in NAME_FIELDS:
        v = row.get(f)
        if isinstance(v, str) and v.strip() and not opaque(v):
            return v.strip()
    return ""


def _kind_of(row: Dict[str, Any], fallback: str = "") -> str:
    for f in ("type", "kind", "resource_type", "object"):
        v = row.get(f)
        if isinstance(v, str) and re.fullmatch(r"[a-z][a-z ]{1,30}", v.strip().lower()):
            return singular(v.strip().lower())
    return fallback


def pairs(value: Any, kind: str = "") -> List[Tuple[str, str, str]]:
    """(identifier, name, kind) for every object in `value` (a tool's result, parsed) that carries an identifier
    next to a name. JSON held in a text field is read too."""
    out: List[Tuple[str, str, str]] = []

    def walk(v: Any, depth: int = 0) -> None:
        if depth > 12 or len(out) > NAMES_MAX:
            return
        if isinstance(v, dict):
            name = _name_of(v)
            if name:
                k = _kind_of(v, kind)
                for key, val in v.items():
                    if isinstance(val, (str, int)) and not isinstance(val, bool) and (opaque(val, key) or
                                                                                      (id_key(key) and str(val).isdigit())):
                        out.append((str(val), name, k))
            for key, val in v.items():
                if key == "text" and isinstance(val, str) and val.strip()[:1] in "[{":
                    try:
                        walk(json.loads(val), depth + 1)
                    except ValueError:
                        pass
                elif isinstance(val, (dict, list)):
                    walk(val, depth + 1)
        elif isinstance(v, list):
            for x in v:
                walk(x, depth + 1)
        elif isinstance(v, str) and v.strip()[:1] in "[{":
            try:
                walk(json.loads(v), depth + 1)
            except ValueError:
                pass
    walk(value)
    return out


def tool_kind(tool: str) -> str:
    """The kind of thing a tool's name says it reads or acts on ("list_applications" -> "application")."""
    from . import cardtemplates
    _, obj = cardtemplates.action_and_object(tool)
    words = obj.split()
    if not words or len(words) > 2:
        return ""
    return singular(words[-1]) if words[-1] not in _ID_WORDS else ""


def note_result(req: Any, tool: str, content: Any, manager: Any) -> int:
    """Keep, on the request, every identifier the run just read next to a name (the resolver's third place). Called
    for each tool result a run gets; never raises. How many new ones were kept."""
    if manager is None or req is None:
        return 0
    try:
        found = pairs(content, tool_kind(tool))
        if not found:
            return 0
        fresh = manager.store.get_request(int(req.id)) or req
        kept = dict(((getattr(fresh, "status", None) or {}).get(NAMES_KEY)) or {})
        new = 0
        for ident, name, kind in found:
            if ident not in kept and len(kept) < NAMES_MAX:
                kept[ident] = [name, kind]
                new += 1
        if new:
            manager.store.put_status(int(req.id), NAMES_KEY, kept)
        return new
    except Exception as exc:  # noqa: BLE001 - a run never fails for its card's names
        logger.debug("[cards] #%s names not kept (%s)", getattr(req, "id", "?"), type(exc).__name__)
        return 0


_NAMED_ID_RES = (
    re.compile(r"(?P<name>[A-Za-z][\w.'&-]*(?: [A-Za-z][\w.'&-]*){0,5})\s*\(\s*(?P<id>[\w:.-]{8,})\s*\)"),
    re.compile(r"(?P<id>[\w:.-]{8,})\s*\(\s*(?P<name>[A-Za-z][\w.'&-]*(?: [A-Za-z][\w.'&-]*){0,5})\s*\)"),
    re.compile(r"(?P<name>[A-Za-z][\w.'&-]*(?: [A-Za-z][\w.'&-]*){0,3})\s*[:=]\s*(?P<id>[\w:.-]{8,})"),
)


def _name_words(said: str) -> str:
    """The name in the words right before (or inside) an identifier's brackets: a lower-case name is its one word
    ("check orders-api (...)" -> "orders-api"), a capitalized one its capitalized words less a leading verb."""
    from . import cardtemplates
    words = said.split()
    if not words:
        return ""
    if not words[-1][:1].isupper():
        return words[-1]
    run: List[str] = []
    for w in reversed(words):
        if not w[:1].isupper():
            break
        run.insert(0, w)
    if len(run) > 1 and run[0].lower() in cardtemplates.VERBS:
        run = run[1:]
    return " ".join(run[-4:])


def _from_text(names: Names, text: Any) -> None:
    for rx in _NAMED_ID_RES:
        for m in rx.finditer(str(text or "")):
            name = _name_words(m.group("name"))
            if opaque(m.group("id")) and name and not opaque(name):
                names.add(m.group("id"), name)


def names_for(req: Any) -> Names:
    """Every identifier this request can name without asking anything, in this order: the item it came from (its
    fields, and the identifiers in its key), its task text, then what the run read (NAMES_KEY)."""
    names = Names()
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    p = status.get("prepare") or {}
    item = p.get("item") if isinstance(p.get("item"), dict) else {}
    if item:
        title = _name_of(item)
        kind, _state = item_kind(item)
        for ident, name, k in pairs(item, kind):
            names.add(ident, name, k)
        if title:
            for part in str(item.get("key") or "").split(":"):
                if opaque(part):
                    names.add(part, title, kind)
    for text in (p.get("task"), ((p.get("arrive") or {}).get("offer") or {}).get("task"),
                 (status.get("offer") or {}).get("task") if isinstance(status.get("offer"), dict) else ""):
        _from_text(names, text)
    for ident, got in (status.get(NAMES_KEY) or {}).items():
        if isinstance(got, (list, tuple)) and got:
            names.add(ident, got[0], got[1] if len(got) > 1 else "")
    return names


def parts_of(value: Any) -> List[str]:
    """A held call's value item by item: a list's items, or a comma-, semicolon- or space-joined text split."""
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip() and not isinstance(v, (dict, list))]
    s = str(value if value is not None else "").strip()
    if not s:
        return []
    if re.search(r"[,;]", s):
        return [p.strip() for p in re.split(r"\s*[,;]\s*", s) if p.strip()]
    if " " in s and all(opaque(p) for p in s.split()):
        return s.split()
    return [s]


def resolve(value: Any, names: Names, key: str = "") -> Tuple[List[str], int, str]:
    """(the names of the identifiers in a value, how many could not be named, the kind of thing they are). A value
    that holds no identifier gives ([], 0, "")."""
    got: List[str] = []
    missing = 0
    kind = ""
    for part in parts_of(value):
        if not opaque(part, key):
            continue
        name = names.name(part)
        kind = kind or names.kind(part)
        if name:
            got.append(name)
        else:
            missing += 1
    return got, missing, kind


# -- nouns ----------------------------------------------------------------------------------------------------------

_IRREGULAR = {"person": "people", "child": "children", "datum": "data", "index": "indexes", "medium": "media"}
_SINGULAR = {v: k for k, v in _IRREGULAR.items()}
_PLAIN_NOUNS = {"app": "application", "apps": "applications", "followup": "follow-up", "followups": "follow-ups",
                "db": "database", "repo": "repository", "msg": "message", "doc": "document", "env": "environment"}


def singular(word: str) -> str:
    w = str(word or "").strip().lower()
    w = _PLAIN_NOUNS.get(w, w)
    if w in _SINGULAR:
        return _SINGULAR[w]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if re.search(r"(?:ss|sh|ch|x)es$", w):
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        return w[:-1]
    return w


def plural(word: str) -> str:
    w = str(word or "").strip()
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if re.search(r"[^aeiou]y$", w):
        return w[:-1] + "ies"
    if re.search(r"(?:s|sh|ch|x|z)$", w):
        return w + "es"
    return w + "s"


def counted(n: int, noun: str) -> str:
    """"4 applications", "an application", "a follow-up"."""
    noun = noun or "item"
    if n == 1:
        return ("an " if noun[:1].lower() in "aeiou" else "a ") + noun
    return f"{n} {plural(noun)}"


_RECIPIENT_KEYS = frozenset({"to", "cc", "bcc", "recipient", "recipients", "conversation", "target", "from"})


def key_kind(key: str) -> str:
    """The thing an identifier argument names ("application_uuid" -> "application"; "id" -> "")."""
    k = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key or "")).lower()
    words = [w for w in re.split(r"[_\s-]+", k) if w and w not in _ID_WORDS and w not in ("or", "tag", "by")]
    if words and words[-1] in _RECIPIENT_KEYS:
        return "chat"           # "to" names no thing: "a to" is what a card once said of a group (2026-12-24)
    return singular(words[-1]) if words else ""


_STATES = {"exited": "stopped", "stopped": "stopped", "dead": "stopped", "down": "down", "error": "failed",
           "errored": "failed", "failed": "failed", "failure": "failed", "crashed": "crashed",
           "restarting": "restarting", "unhealthy": "unhealthy", "degraded": "degraded", "starting": "starting",
           "running": "running", "paused": "paused", "canceled": "canceled", "cancelled": "canceled",
           "building": "building", "queued": "queued", "ready": "ready", "offline": "offline", "online": "online"}


def item_kind(item: Dict[str, Any]) -> Tuple[str, str]:
    """(the kind of thing an arriving item is about, its state in plain words) from its own fields: "application;
    exited:unhealthy" -> ("application", "stopped"). Either may be ""."""
    item = item if isinstance(item, dict) else {}
    kind = ""
    for f in ("type", "kind", "resource_type"):
        v = item.get(f)
        if isinstance(v, str) and re.fullmatch(r"[A-Za-z][A-Za-z ]{1,30}", v.strip()):
            kind = singular(v.strip())
            break
    state = ""
    parts = [p.strip() for p in str(item.get("detail") or "").split(";") if p.strip()]
    for p in parts:
        word = p.split(":", 1)[0].strip().lower()
        if word in _STATES:
            state = state or _STATES[word]
            if state == "running" and "unhealthy" in p.lower():
                state = "unhealthy"
        elif not kind and re.fullmatch(r"[a-z][a-z ]{1,30}", p) and "@" not in p:
            kind = singular(p)
    return kind, state


# -- the guard ------------------------------------------------------------------------------------------------------

_LOGGED: set = set()


def _call_values(args: Any) -> Dict[str, str]:
    """Every scalar a held call carries (lists and joined values item by item) -> the argument it came under."""
    out: Dict[str, str] = {}

    def walk(v: Any, key: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{key}.{k}" if key else str(k))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x, key)
        elif v is not None and not isinstance(v, bool):
            parts = parts_of(v)
            for part in parts:
                out.setdefault(part, key)
            if len(parts) <= 1:
                out.setdefault(str(v).strip(), key)
    walk(args or {}, "")
    return out


def noun_for(key: str, kinds: Iterable[str], tool: str, req: Any) -> str:
    """The plain noun for identifiers that could not be named: from the argument's name, else what the run read
    about them, else the tool's own name, else the kind of item the request came from, else "item"."""
    got = key_kind(key.rsplit(".", 1)[-1]) if key else ""
    if got:
        return got
    for k in kinds:
        if k:
            return k
    got = tool_kind(tool) if tool else ""
    if got:
        return got
    p = ((getattr(req, "status", None) or {}).get("prepare") or {}) if req is not None else {}
    return item_kind(p.get("item") or {})[0] or "item"


def _log(req: Any, tool: str, key: str, where: str) -> None:
    rid = getattr(req, "id", None)
    mark = (rid, tool, key, where)
    if mark in _LOGGED:
        return
    _LOGGED.add(mark)
    if len(_LOGGED) > 2048:
        _LOGGED.clear()
    short = str(tool or "").rsplit("__", 1)[-1] or where
    logger.warning("[cards] #%s: identifier kept off the card (%s.%s)", rid if rid is not None else "?", short,
                   key or "text")


_JOIN_RE = re.compile(r"^\s*(?:,|;|and|&)?\s*$")
_ID_LABEL_LINE_RE = re.compile(r"^(?P<lead>[^\w\n]*)(?P<label>[A-Za-z][A-Za-z ]{0,30}?)\s*[:=]\s*$")


def _groups(text: str, found: List[Tuple[int, int, str]]) -> List[Tuple[int, int, List[str]]]:
    """Identifiers joined by commas or "and" as one group (start, end, the identifiers)."""
    out: List[Tuple[int, int, List[str]]] = []
    for a, b, tok in found:
        if out and _JOIN_RE.match(text[out[-1][1]:a]) and "\n" not in text[out[-1][1]:a]:
            out[-1] = (out[-1][0], b, out[-1][2] + [tok])
        else:
            out.append((a, b, [tok]))
    return out


def _named(names_: List[str]) -> str:
    shown = names_[:LIST_MAX]
    more = len(names_) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def guard(text: Any, req: Any = None, *, tool: str = "", args: Any = None, where: str = "card",
          names: Optional[Names] = None) -> str:
    """A card's text with no identifier left in it: each one (a comma-joined run counts as one) becomes its name
    when the request can name it, else a plain noun and count ("4 applications"); a "Tag or uuid:" style label in
    front of it goes with it, one in brackets goes with its brackets, and a line left empty is dropped. `tool` and
    `args`: the held call the card is about, when there is one (it says which argument an identifier came under,
    and so its noun); by default the request's own held call."""
    s = str(text or "")
    if not s:
        return s
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    if not tool:
        c = status.get("confirm") or {}
        tool, args = str(c.get("tool") or ""), (c.get("args") if args is None else args)
    values = _call_values(args)
    keyed = [v for v, k in values.items() if id_key(k.rsplit(".", 1)[-1]) and opaque(v, k.rsplit(".", 1)[-1])]
    found = find(s, keyed)
    if not found:
        return s
    names = names if names is not None else names_for(req)
    out: List[str] = []
    pos = 0
    for a, b, toks in _groups(s, found):
        got = [names.name(t) for t in toks]
        key = next((values[t] for t in toks if t in values), "")
        named = [g for g in got if g]
        if len(named) == len(toks):
            said = _named(named)
        elif named:
            said = _named(named) + f" and {len(toks) - len(named)} more"
        else:
            said = counted(len(toks), noun_for(key, [names.kind(t) for t in toks], tool, req))
        _log(req, tool, key, where)
        before = s[pos:a]
        line_start = before.rfind("\n") + 1
        m = _ID_LABEL_LINE_RE.match(before[line_start:])
        if m and (id_key(m.group("label").strip().replace(" ", "_")) or "uuid" in m.group("label").lower()):
            before = before[:line_start] + m.group("lead")      # "Tag or uuid: <ids>" -> "<names>"
        if before.rstrip(" \t").endswith(("(", "[")) and s[b:].lstrip(" \t").startswith((")", "]")):
            said = ""                                            # "ledger-api (<id>)" -> "ledger-api"
        out.append(before)
        out.append(said)
        pos = b
    out.append(s[pos:])
    joined = re.sub(r"[ \t]*[(\[][ \t]*[)\]]", "", "".join(out))
    old_lines = s.split("\n")
    new_lines = joined.split("\n")
    if len(old_lines) != len(new_lines):
        return joined
    return "\n".join(n for n, o in zip(new_lines, old_lines) if n.strip() or not o.strip())


def guard_markup(markup: Any, req: Any = None) -> Any:
    """A card's buttons with no identifier in their labels (the callback data is left as it is)."""
    if not isinstance(markup, list):
        return markup
    out = []
    for row in markup:
        if not isinstance(row, list):
            out.append(row)
            continue
        new_row = []
        for b in row:
            if isinstance(b, dict) and isinstance(b.get("text"), str) and find(b["text"]):
                b = {**b, "text": guard(b["text"], req, where="button")}
            new_row.append(b)
        out.append(new_row)
    return out
