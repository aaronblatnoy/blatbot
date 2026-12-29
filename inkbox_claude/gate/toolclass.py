"""Every tool's class, from one table: a read, a write or a hard write. Code never guesses it from a name.

The three classes (their definitions are the defaults the seeding command proposes; the table, not the
definitions, is what the code obeys):

- read: only looks. Changes nothing anywhere (opening a page, searching, listing, getting, a screenshot of a page
  being read).
- write: changes something that stays inside the owner's own workspace, that no other person is told about, and
  that can be undone (a draft, a note, a memory or ledger entry, a file in the assistant's own folders, a branch
  and an open pull request, a calendar hold with no guests).
- hard write: reaches another person or a system of record, or cannot be taken back (sending, posting,
  publishing, merging, deploying, restarting, deleting, paying, submitting, sharing, inviting).

The table lives in the instance's own database (store.tool_classes), one row per tool: its class, an optional
plain-words kind, its ordered argument rules and who set it and when. A tool whose class depends on its arguments
(one "manage" tool that creates and deletes, a send to the owner himself or to someone else, a script tool) carries
explicit argument rules, first match wins, the tool's own class last. A tool with no row is a hard write and is
listed as unclassified wherever the table is shown; it is never silently a read.

What happens for each class is the owner's setting (permission_of): a hard write asks (the default), is always
allowed or never runs; a write is allowed (the default), asks or never runs; a read is always allowed. A per-tool
override, or one for a tool's argument rule, beats the class setting. The class permissions and the overrides are
settings in the same database table as every other knob (GATE_HARD_WRITE_PERMISSION, GATE_WRITE_PERMISSION,
GATE_TOOL_OVERRIDES); they are not console knobs, so they change only through this module (the console's tool table,
the owner's chat tools), where every change is recorded with who made it, when, and from what to what
(store.tool_class_changes). A change takes effect at once in this process and within a few seconds in any other.

The name-guessing classifiers of before (callclass.guess, jevagent's name patterns) survive only inside the seeding
command (gate/toolseed.py), which proposes this table from what that code decided.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

READ = "read"
WRITE = "write"
HARD = "hard_write"
CLASSES = (READ, WRITE, HARD)
CLASS_WORDS = {READ: "read", WRITE: "write", HARD: "hard write"}
_RANK = {READ: 0, WRITE: 1, HARD: 2}

ALLOW = "allow"
ASK = "ask"
ALWAYS = "always_allow"
NEVER = "never"
PERMISSION_WORDS = {ALLOW: "allowed", ASK: "asks first", ALWAYS: "always allowed", NEVER: "never runs"}
# What each class may be set to. A read is always allowed: nothing may make a read ask.
CLASS_PERMISSIONS: Dict[str, Tuple[str, ...]] = {HARD: (ASK, ALWAYS, NEVER), WRITE: (ALLOW, ASK, NEVER), READ: (ALLOW,)}
DEFAULT_PERMISSION = {HARD: ASK, WRITE: ALLOW, READ: ALLOW}
# The class permissions are settings (gate/settings.py KNOBS), stored like every other knob.
PERMISSION_SETTING = {HARD: "GATE_HARD_WRITE_PERMISSION", WRITE: "GATE_WRITE_PERMISSION"}
# How strict a permission is, for telling a tightening from a loosening.
_STRICT = {NEVER: 2, ASK: 1, ALLOW: 0, ALWAYS: 0}

SEEDED = "seeded"
UNCLASSIFIED_KIND = "unclassified"

# The kinds of a hard write in plain words (shared with callclass.HELD_KINDS).
HARD_KINDS = {
    "reach": "reaches another person",
    "release": "merges to a default branch or deploys to production",
    "access": "changes someone's access",
    "delete": "deletes or overwrites what cannot be restored",
    "spend": "spends money or starts paid compute",
    "account": "changes account or security settings",
    "run": "runs, starts or changes something in a live system",
    "marked": "is marked destructive by the server it runs on",
    "hard": "is a hard write",
    UNCLASSIFIED_KIND: "is not classified yet, so it is a hard write until it is",
}
WRITE_KINDS = ("own", "write")
# Hard writes no permission may let run without his yes (the owner: "for prs and merges no it shouldn't ever be
# always allow"): a merge or a deploy, opening a pull request, starting a code change or an agent.
NEVER_ALWAYS_KINDS = frozenset({"release"})
NEVER_ALWAYS_TOOLS = frozenset({"mcp__host__merge_pr", "mcp__host__change_code", "mcp__host__start_agent",
                                "mcp__host__start_work", "mcp__host__open_pr"})


@dataclass(frozen=True)
class CallClass:
    """The class of one call: from the tool's row, one of its argument rules, or no row at all."""
    cls: str
    kind: str = ""
    why: str = ""
    tool: str = ""
    rule: str = ""              # the id of the argument rule that decided it; "" for the tool's own class
    unclassified: bool = False
    sure: bool = True           # False when the seeding command was not sure, or a script could not be read in full
    unread: bool = False        # a content rule decided it without reading the script in full
    send: bool = False          # a hard write that puts words in front of someone (a message, an email, a post)

    @property
    def read(self) -> bool:
        return self.cls == READ

    @property
    def write(self) -> bool:
        return self.cls == WRITE

    @property
    def hard(self) -> bool:
        return self.cls == HARD


@dataclass(frozen=True)
class Permission:
    """What happens for one call: allow, ask, always_allow or never, and why (the class's setting or an override)."""
    value: str
    source: str                 # "class" | "override" | "fixed"
    cls: str
    rule: str = ""              # the override's argument rule ("" for the whole tool)
    set_by: str = ""
    set_at: float = 0.0
    why: str = ""


# ---------------------------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------------------------

def server_of(tool: str) -> str:
    parts = str(tool or "").split("__")
    return parts[1] if len(parts) >= 3 and parts[0] == "mcp" else ""


def short_of(tool: str) -> str:
    tool = str(tool or "")
    return tool.split("__", 2)[-1] if tool.startswith("mcp__") and tool.count("__") >= 2 else tool


def tool_name(tool: str) -> str:
    """A tool's own readable name, never its id: "List deployments" for mcp__vercel__vercel_list_deployments (its
    connection's own words in front are left out). Never empty."""
    from . import callclass
    tool = str(tool or "")
    short = short_of(tool)
    server = server_of(tool)
    if server and server not in ("host", "inkbox"):
        short = callclass.strip_server_word(short, server)
    if server == "inkbox" and short.startswith("inkbox_"):
        short = short[len("inkbox_"):]
    words = " ".join(w for w in short.replace("-", "_").split("_") if w)
    if not words:
        return "A tool"
    return words[:1].upper() + words[1:]


CONNECTION_WORDS = {"host": "The assistant", "inkbox": "The assistant's mail and phone", "": "Built in"}


def connection_name(tool: str) -> str:
    """The connection a tool belongs to, in words ("Vercel cobalt" for mcp__vercel-cobalt__...). Never empty."""
    server = server_of(tool)
    if server in CONNECTION_WORDS:
        return CONNECTION_WORDS[server]
    words = " ".join(w for w in server.replace("-", " ").replace("_", " ").split() if w)
    return (words[:1].upper() + words[1:]) if words else "Built in"


# ---------------------------------------------------------------------------------------------
# where the table is read from
# ---------------------------------------------------------------------------------------------

_lock = threading.RLock()
_store: Any = None
_cache: Dict[str, Any] = {"at": 0.0, "store": None, "rows": {}, "overrides": {}}
_TTL = 2.0      # another process's change shows up within this many seconds; this process's at once

# The suite's stand-in for a seeded table (tests/conftest.py): with it set, a tool with no row is answered by the
# seeding command's own proposal, exactly as the live table holds after `inkbox-claude tools seed`. Never set in a
# running gateway: there a tool with no row is unclassified, a hard write.
_seeded_stand_in: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None


def bind(store: Any) -> None:
    """Point the table at the database (called once when the gate comes up, next to settings.bind)."""
    global _store
    with _lock:
        _store = store
        _cache["at"] = 0.0


def bound() -> Any:
    return _store


def invalidate() -> None:
    with _lock:
        _cache["at"] = 0.0


def _load(store: Any = None) -> Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[str, str], Dict[str, Any]]]:
    store = store if store is not None else _store
    if store is None:
        return {}, {}
    now = time.time()
    with _lock:
        if _cache["store"] is store and now - _cache["at"] <= _TTL:
            return _cache["rows"], _cache["overrides"]
        try:
            rows = {str(r["tool"]): r for r in store.tool_classes()}
        except Exception:  # noqa: BLE001 - an unreadable table answers nothing (every tool unclassified)
            rows = {}
        overrides = {(str(o["tool"]), str(o.get("rule") or "")): o for o in stored_overrides(store)}
        _cache.update(at=now, store=store, rows=rows, overrides=overrides)
        return rows, overrides


# The per-tool overrides are settings like the class permissions (gate/settings.py's table), one JSON list.
OVERRIDES_SETTING = "GATE_TOOL_OVERRIDES"


def stored_overrides(store: Any) -> List[Dict[str, Any]]:
    try:
        rows = json.loads((store.settings() or {}).get(OVERRIDES_SETTING) or "[]")
    except Exception:  # noqa: BLE001
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("tool") and r.get("permission")]


def _save_overrides(store: Any, rows: List[Dict[str, Any]]) -> None:
    store.set_setting(OVERRIDES_SETTING, json.dumps(rows))
    try:
        from . import settings
        settings.invalidate()
    except Exception:  # noqa: BLE001
        pass


def entry_for(tool: str, store: Any = None) -> Optional[Dict[str, Any]]:
    """The tool's row in the table, or None when it has none."""
    rows, _ = _load(store)
    row = rows.get(str(tool or ""))
    if row is None and _seeded_stand_in is not None:
        try:
            row = _seeded_stand_in(str(tool or ""))
        except Exception:  # noqa: BLE001 - the stand-in failing is a missing row
            row = None
    return row


# ---------------------------------------------------------------------------------------------
# argument rules
# ---------------------------------------------------------------------------------------------
# A rule is {"id": "r1", "when": {...}, "class": <class>, "kind": "", "why": ""}; every condition in "when" must hold:
#   "arg": name with "in": [values] (compared case-insensitively; a missing argument is ""), or "matches": a regular
#          expression searched in the value, or "present": true/false (the argument is given and not empty);
#   "any_arg_matches": a regular expression searched in every argument's words, never inside an address (said_text);
#   "recipients": "owner_only" (everyone the call reaches is the owner himself), "others" (someone else) or "none";
#   "guests": "others" (an event with a guest besides the owner);
#   "carries": "recipients_or_words" (the call names somewhere to put words, or words to put there) or "nothing"
#          (it has arguments, and none of them is somewhere to put words or words to put there);
#   "content": "aws_script" | "sql" | "graphql" | "http", with "is": <class>: what the call's own script, query or
#          request does, read from the content itself (gate/callclass.py's content readers).

CONTENT_KINDS = ("aws_script", "sql", "graphql", "http")
_WHEN_KEYS = {"arg", "in", "matches", "present", "any_arg_matches", "recipients", "guests", "carries", "content", "is"}


def _text(v: Any) -> str:
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, default=str)
    except Exception:  # noqa: BLE001
        return str(v)


# An address is not words: "/post/" in a link says nothing about what a call does (2026-12-24: opening a page whose address
# held it was held for his yes). What a word is looked for in (said_text) has every address taken out: a link, a host
# with its path, a file path, a query string, and the whole value of an argument that is named for one.
_ADDRESS_KEYS = frozenset({"url", "urls", "uri", "href", "link", "links", "endpoint", "path", "paths", "file", "files",
                           "file_path", "filepath", "filename", "file_name", "query_string", "querystring", "referrer",
                           "attachment_paths", "directory", "folder", "cwd"})
_LABEL_KEYS = frozenset({"element", "text", "name", "label", "value", "values", "key", "action", "operation", "method"})
_ADDRESS_IN_TEXT = re.compile(
    r"(?!javascript:)\b[a-z][a-z0-9+.-]*://[^\s\"'<>`]+"                                   # a link
    r"|(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/[^\s\"'<>`]*"                      # a host and its path
    r"|(?<![\w<])(?:~|\.{1,2}|[a-z]:)?(?:[/\\][\w.%~+@=-]+){2,}/?(?:\?[^\s\"'<>`]*)?"        # a path of two parts or more
    r"|(?<![\w<])(?:~|\.{1,2})?/?(?:[\w.%~+@=-]+/)*[\w%~+@=-]+\."
    r"(?!(?:send|post|pay|buy|book|order|share|grant|merge|reply)\b)[a-z][a-z0-9]{1,4}(?![\w(.])"   # a file by its name
    r"|\?[\w.%~-]+=[^\s\"'<>`]*", re.I)                                                     # a query string
_WHOLE_PATH = re.compile(r"(?:~|\.{1,2})?/[^\s]*$")


def _said(value: Any, key: str = "") -> Any:
    low = key.lower()
    if isinstance(value, dict):
        return {k: _said(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_said(v, key) for v in value]
    if not isinstance(value, str):
        return value
    if low in _ADDRESS_KEYS and (web_address(value) or not re.search(r"\s", value.strip()) or "/" in value):
        return "" if not value.strip().lower().startswith(("javascript:", "data:")) else value
    if low not in _LABEL_KEYS and _WHOLE_PATH.match(value.strip()):
        return ""
    return _ADDRESS_IN_TEXT.sub(" ", value)


def said_text(args: Any) -> str:
    """The words of a call's arguments, their names included, with every address in them left out."""
    return _text(_said(args)).replace("_", " ")


def _recipients(args: Dict[str, Any]) -> List[str]:
    from .jevagent import recipients_of
    return recipients_of(args)


def _guests(args: Dict[str, Any]) -> List[str]:
    people: List[str] = []
    for key in ("attendees", "guests", "invitees", "add_attendees", "participants"):
        v = args.get(key)
        for item in (v if isinstance(v, (list, tuple)) else [v] if v else []):
            if isinstance(item, dict):
                item = item.get("email") or item.get("address") or ""
            if str(item or "").strip():
                people.append(str(item).strip())
    return people


def content_present(kind: str, args: Dict[str, Any]) -> bool:
    """Whether the call carries the content a content rule reads (a query, a request's address); a cloud script tool's
    call always does (an empty script is read as one)."""
    if kind == "aws_script":
        return True
    if kind in ("sql", "graphql"):
        return isinstance(args.get("query") or (args.get("sql") if kind == "sql" else None), str)
    if kind == "http":
        return any(k in args for k in ("url", "path", "endpoint"))
    return False


def content_class(kind: str, args: Dict[str, Any]) -> Tuple[str, str, str]:
    """(class, kind, why) of a call's own script, query or request, read from its content."""
    return content_verdict(kind, args)[:3]


def content_verdict(kind: str, args: Dict[str, Any]) -> Tuple[str, str, str, bool]:
    """(class, kind, why, sure) of a call's own script, query or request, read from its content."""
    from . import callclass
    if kind == "aws_script":
        v = callclass.classify_aws_script(str(args.get("code") or ""), owner_task=False)
    elif kind == "sql":
        v = callclass.classify_sql(args.get("query") or args.get("sql") or "")
    elif kind == "graphql":
        v = callclass.classify_graphql(str(args.get("query") or ""))
    elif kind == "http":
        v = callclass.classify_http(args)
    else:
        return HARD, UNCLASSIFIED_KIND, f"no reader for {kind} content", True
    return {callclass.READ: READ, callclass.STEP: WRITE}.get(v.cls, HARD), v.kind, v.why, bool(v.sure)


# An upload hands its file over: the file's name is what is given, not an address the call goes to, so its words still count.
_UPLOADS = re.compile(r"(?:^|_)(?:file_)?upload(?:_|$)")


def words_of(tool: str, args: Any) -> str:
    """What a word is looked for in, for one call: said_text, and an upload's file names with it."""
    if _UPLOADS.search(short_of(tool)):
        return _text(args).replace("_", " ")
    return said_text(args)


def rule_matches(when: Dict[str, Any], args: Dict[str, Any], *,
                 owner_only: Optional[Callable[[List[str]], bool]] = None, tool: str = "") -> bool:
    """Whether every condition of one argument rule holds for these arguments."""
    if not isinstance(when, dict) or not when:
        return False
    if "arg" in when:
        raw = args.get(str(when["arg"]))
        value = "" if raw is None else (raw if isinstance(raw, str) else _text(raw))
        if "in" in when and value.strip().lower() not in {str(x).strip().lower() for x in when["in"] or []}:
            return False
        if "matches" in when and not re.search(str(when["matches"]), value, re.I):
            return False
        if "present" in when and bool(raw not in (None, "", [], {}, False)) != bool(when["present"]):
            return False
    if "any_arg_matches" in when and not re.search(str(when["any_arg_matches"]), words_of(tool, args), re.I):
        return False
    if "recipients" in when:
        recips = _recipients(args)
        mine = bool(recips) and owner_only is not None and bool(owner_only(recips))
        want = str(when["recipients"])
        if want == "owner_only" and not mine:
            return False
        if want == "others" and (not recips or mine):
            return False
        if want == "none" and recips:
            return False
    if "guests" in when:
        people = _guests(args)
        if str(when["guests"]) == "others" and not (people and not (owner_only is not None and owner_only(people))):
            return False
    if "carries" in when:
        from .jevagent import _carries_words
        carries = bool(_recipients(args) or _carries_words(args))
        want = str(when["carries"])
        if want == "recipients_or_words" and not carries:
            return False
        if want == "nothing" and (carries or not args):
            return False
    if "content" in when:
        if not content_present(str(when["content"]), args):
            return False
        got, _kind, _why = content_class(str(when["content"]), args)
        if got != str(when.get("is") or ""):
            return False
    return True


def rule_problems(rules: Any) -> List[str]:
    """What is wrong with a list of argument rules, in plain words ([] when nothing)."""
    out: List[str] = []
    if not isinstance(rules, list):
        return ["rules must be a list"]
    seen: set = set()
    for i, r in enumerate(rules, 1):
        if not isinstance(r, dict):
            out.append(f"rule {i} is not an object")
            continue
        rid = str(r.get("id") or "")
        if not rid or rid in seen:
            out.append(f"rule {i} needs its own id")
        seen.add(rid)
        if r.get("class") not in CLASSES:
            out.append(f"rule {i} needs a class: read, write or hard_write")
        when = r.get("when")
        if not isinstance(when, dict) or not when:
            out.append(f"rule {i} needs a condition")
            continue
        unknown = set(when) - _WHEN_KEYS
        if unknown:
            out.append(f"rule {i} has unknown conditions: {', '.join(sorted(unknown))}")
        if "content" in when and (when["content"] not in CONTENT_KINDS or when.get("is") not in CLASSES):
            out.append(f"rule {i}: content must be one of {', '.join(CONTENT_KINDS)} with is: a class")
        for key in ("matches", "any_arg_matches"):
            if key in when:
                try:
                    re.compile(str(when[key]))
                except re.error:
                    out.append(f"rule {i}: {key} is not a valid pattern")
    return out


# ---------------------------------------------------------------------------------------------
# the class of one call
# ---------------------------------------------------------------------------------------------

def unclassified(tool: str) -> CallClass:
    return CallClass(HARD, UNCLASSIFIED_KIND, f"{short_of(tool)} is not classified yet", tool, "", True, True)


# The assistant's own browsers, and the calls that only look after one: closing it, its tabs and size, going back,
# waiting, looking. None can reach anyone or change anything outside it, whatever its arguments, so none is ever his to
# approve, in a goal's step or anywhere else (2026-12-24: he was asked for permission to close it).
OWN_BROWSERS = frozenset({"playwright", "browser-use", "brightspace", "quickbooks"})
_HOUSEKEEPING = re.compile(r"^(?:[a-z]{2}_)?browser_(?:close|tabs|resize|back|navigate_back|wait_for|snapshot|screenshot|"
                           r"take_screenshot|emulate_media)$")


def own_browser_housekeeping(tool: str) -> bool:
    parts = str(tool or "").split("__")
    return len(parts) == 3 and parts[0] == "mcp" and parts[1] in OWN_BROWSERS and bool(_HOUSEKEEPING.match(parts[2]))


# Opening an address is always allowed (the owner, 2026-12-24: "blatbot should ALWAYS open websites, and never ask me for
# permissions"), whatever words the address holds, for whoever asked and in every kind of run. Decided here, ahead of the
# table: no row, seeded rule or guess from a name can turn it into a held call. What it is, exactly:
# - WebSearch and WebFetch;
# - a connection's tool (never the assistant's own host or mail tools) whose own name, less the connection's two-letter
#   mark ("bs_"), says it goes to an address (_OPENS) or back and forward (_MOVES), so a browser connected later is known
#   by its tool's name with no row for it;
# - called with nothing but an address on the web and how to load it (_OPEN_ARGS). Any other argument (a method, a body,
#   a script, an element), and an address that is not one (javascript:, data:, file:), leaves the call to the table.
# Clicking, typing, filling, pressing, choosing, uploading and running code on a page are never this.
_WEB_READS = frozenset({"WebSearch", "WebFetch"})
_OPENS = re.compile(r"^(?:[a-z]{2}_)?(?:(?:browser|page|tab|chrome|puppeteer|playwright)_)?(?:navigate|navigate_page|navigate_to|"
                    r"goto|goto_url|go_to_url|open|open_url|open_page|visit|visit_url|new_tab|new_page|tab_new|"
                    r"web_fetch|fetch_url|fetch_page|web_search)$")
_MOVES = re.compile(r"^(?:[a-z]{2}_)?(?:(?:browser|page|tab|chrome)_)?(?:navigate_back|navigate_forward|go_back|go_forward|"
                    r"back|forward)$")
_ADDRESS_ARGS = frozenset({"url", "urls", "uri", "href"})
_OPEN_ARGS = _ADDRESS_ARGS | {"timeout", "timeout_ms", "wait_until", "waituntil", "wait", "new_tab", "newtab", "tab_id",
                              "tabid", "index", "page_id", "pageid", "background", "max_length", "max_chars", "format",
                              "query", "prompt", "intent", "reason", "description", "limit", "allowed_domains",
                              "blocked_domains"}


def web_address(value: Any) -> bool:
    """An address a browser goes to: http(s), a bare host with or without a path, or a blank page."""
    s = str(value or "").strip()
    if not s or re.search(r"\s", s):
        return False
    if s.lower() == "about:blank" or re.match(r"https?://[^/]", s, re.I):
        return True
    return bool(re.match(r"(?:localhost|[\w-]+(?:\.[\w-]+)+)(?::\d+)?(?:[/?#]|$)", s, re.I))


def opens_address(tool: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this call only goes to an address (see above)."""
    tool = str(tool or "")
    if tool in _WEB_READS:
        return True
    parts = tool.split("__")
    if len(parts) != 3 or parts[0] != "mcp" or parts[1] in ("host", "inkbox"):
        return False
    given = {str(k).lower(): v for k, v in (args or {}).items() if v not in (None, "", [], {})}
    short = parts[2].lower().replace("-", "_")
    if set(given) - _OPEN_ARGS:
        return False
    named = [x for k in _ADDRESS_ARGS & set(given) for x in (given[k] if isinstance(given[k], (list, tuple)) else [given[k]])]
    if not all(web_address(x) for x in named):
        return False
    if _MOVES.match(short):
        return "browser" in short or parts[1] in OWN_BROWSERS
    if not _OPENS.match(short):
        return False
    if short in ("open", "visit", "goto", "navigate") and parts[1] not in OWN_BROWSERS:
        return bool(named) and all(re.match(r"https?://", str(x).strip(), re.I) for x in named)
    # With no address it is one only for a tool named for a browser or the web ("open" alone could open anything).
    return bool(named) or bool(re.search(r"browser_navigate|web_search|web_fetch|new_tab|tab_new|new_page", short))


def class_of(tool: str, args: Optional[Dict[str, Any]] = None, *,
             owner_only: Optional[Callable[[List[str]], bool]] = None, store: Any = None) -> CallClass:
    """The class of one call, from the table only: the first of the tool's argument rules that holds, else the
    tool's own class; a tool with no row is an unclassified hard write. `owner_only(recipients)` says whether every
    recipient is the owner himself (for a recipients rule)."""
    tool = str(tool or "")
    args = dict(args or {})
    if own_browser_housekeeping(tool):
        return CallClass(READ, "browser", f"{short_of(tool)} only looks after the assistant's own browser", tool)
    if opens_address(tool, args):
        return CallClass(READ, "browser", f"{short_of(tool)} only goes to an address", tool)
    row = entry_for(tool, store)
    if row is None:
        return unclassified(tool)
    for rule in row.get("rules") or []:
        if not isinstance(rule, dict) or rule.get("class") not in CLASSES:
            continue
        try:
            hit = rule_matches(rule.get("when") or {}, args, owner_only=owner_only, tool=tool)
        except Exception:  # noqa: BLE001 - a rule that cannot be checked does not hold
            hit = False
        if hit:
            cls = str(rule["class"])
            kind = str(rule.get("kind") or "")
            why = str(rule.get("why") or "")
            when = rule.get("when") or {}
            sure, unread = bool(row.get("sure", True)), False
            if "content" in when:
                _c, ckind, cwhy, read_all = content_verdict(str(when["content"]), args)
                kind, why, sure, unread = kind or ckind, cwhy, read_all, not read_all
            send = cls == HARD and bool(rule.get("send", (kind or "") == "reach"))
            return CallClass(cls, kind or _default_kind(cls), why or f"{short_of(tool)}: {rule.get('id')}",
                             tool, str(rule.get("id") or ""), False, sure, unread, send)
    cls = str(row.get("cls") or row.get("class") or HARD)
    if cls not in CLASSES:
        return unclassified(tool)
    kind = str(row.get("kind") or "") or _default_kind(cls)
    return CallClass(cls, kind, str(row.get("why") or "") or f"{short_of(tool)} is a {CLASS_WORDS[cls]}", tool, "",
                     False, bool(row.get("sure", True)), False, cls == HARD and bool(row.get("send", kind == "reach")))


def _default_kind(cls: str) -> str:
    return {READ: "table", WRITE: "write", HARD: "hard"}[cls]


def is_read(tool: str, args: Optional[Dict[str, Any]] = None, **kw: Any) -> bool:
    return class_of(tool, args, **kw).read


def is_hard(tool: str, args: Optional[Dict[str, Any]] = None, **kw: Any) -> bool:
    return class_of(tool, args, **kw).hard


def can_change(tool: str, store: Any = None) -> bool:
    """Whether any call of this tool can be more than a read: its own class, or any of its argument rules', is not a
    read (a tool with no row can be anything)."""
    if own_browser_housekeeping(tool):
        return False
    row = entry_for(tool, store)
    if row is None:
        return True
    classes = {str(row.get("cls"))} | {str(r.get("class")) for r in row.get("rules") or []
                                       if isinstance(r, dict) and not r.get("guard")}
    return classes != {READ}


def is_send(tool: str, args: Optional[Dict[str, Any]] = None, **kw: Any) -> bool:
    """A hard write the table says puts words in front of someone (a message, an email, a post)."""
    return class_of(tool, args, **kw).send


# ---------------------------------------------------------------------------------------------
# permissions
# ---------------------------------------------------------------------------------------------

def class_permission(cls: str) -> str:
    """The owner's setting for a class (gate/settings.py), within what the class may be set to."""
    if cls == READ:
        return ALLOW
    from . import settings
    value = str(settings.get(PERMISSION_SETTING[cls]) or DEFAULT_PERMISSION[cls])
    return value if value in CLASS_PERMISSIONS[cls] else DEFAULT_PERMISSION[cls]


def never_always(tool: str, c: CallClass, args: Optional[Dict[str, Any]] = None) -> bool:
    """A hard write no permission lets run without his yes (a merge, a deploy, a pull request, an agent). For a tool
    the table does not hold there is no class to go by, so this call's own name and action decide
    (alwaysrules.unclassified_asked_every_time): one that may send, release, remove, pay or change access asks."""
    if tool in NEVER_ALWAYS_TOOLS or c.kind in NEVER_ALWAYS_KINDS:
        return True
    if c.unclassified:
        from . import alwaysrules
        return alwaysrules.unclassified_asked_every_time(tool, args or {})
    return False


def permission_of(tool: str, args: Optional[Dict[str, Any]] = None, c: Optional[CallClass] = None, *,
                  owner_only: Optional[Callable[[List[str]], bool]] = None, store: Any = None) -> Permission:
    """What happens for this call: the override for its argument rule, else the tool's override, else its class's
    setting. A read is always allowed."""
    tool = str(tool or "")
    c = c or class_of(tool, args, owner_only=owner_only, store=store)
    if c.read:
        return Permission(ALLOW, "fixed", READ, why="a read is always allowed")
    _rows, overrides = _load(store)
    for key in ((tool, c.rule), (tool, "")) if c.rule else ((tool, ""),):
        o = overrides.get(key)
        if o and str(o.get("permission") or "") in CLASS_PERMISSIONS[c.cls]:
            value = str(o["permission"])
            if value == ALWAYS and never_always(tool, c, args):
                value = ASK
            return Permission(value, "override", c.cls, key[1], str(o.get("set_by") or ""),
                              float(o.get("set_at") or 0), "set for this tool" + (" and rule" if key[1] else ""))
    value = class_permission(c.cls)
    if value == ALWAYS and never_always(tool, c, args):
        value = ASK
    return Permission(value, "class", c.cls, why=f"the setting for every {CLASS_WORDS[c.cls]}")


# ---------------------------------------------------------------------------------------------
# changes: each one recorded, each one in effect at once
# ---------------------------------------------------------------------------------------------

def tightens_class(before: str, after: str) -> bool:
    """Toward hard write (or no change)."""
    return _RANK.get(after, 2) >= _RANK.get(before, 2)


def tightens_permission(before: str, after: str) -> bool:
    """Toward ask or never (or no change). always_allow and allow are equally loose."""
    return _STRICT.get(after, 0) >= _STRICT.get(before, 0)


def _rules_loosen(before: List[Dict[str, Any]], after: List[Dict[str, Any]], before_cls: str) -> bool:
    """Whether new argument rules can make any call looser than the old rules made it: a rule whose class is looser
    than the tool's old class, unless the very same rule (same id and condition) was there before with that class
    or looser."""
    old = {str(r.get("id")): r for r in before or [] if isinstance(r, dict)}
    for r in after or []:
        if not isinstance(r, dict):
            continue
        prev = old.get(str(r.get("id")))
        if prev is not None and prev.get("when") == r.get("when") and \
                _RANK.get(str(r.get("class")), 2) >= _RANK.get(str(prev.get("class")), 2):
            continue
        if _RANK.get(str(r.get("class")), 2) < _RANK.get(before_cls, 2):
            return True
        if prev is not None and _RANK.get(str(r.get("class")), 2) < _RANK.get(str(prev.get("class")), 2):
            return True
    # Taking away a rule that made calls stricter than the tool's own class loosens those calls.
    keep = {str(r.get("id")) for r in after or [] if isinstance(r, dict)}
    return any(_RANK.get(str(r.get("class")), 2) > _RANK.get(before_cls, 2) for rid, r in old.items() if rid not in keep)


def _store_or(store: Any) -> Any:
    store = store if store is not None else _store
    if store is None:
        raise RuntimeError("the tool table has no database")
    return store


def _record(store: Any, by: str, what: str, target: str, before: Any, after: Any, *,
            record: bool = True) -> Dict[str, Any]:
    """One change someone made, kept in the change list (store.tool_class_changes). `record` False: the change is made
    but not listed (the seeding command's fill: each row already says it was seeded, and when)."""
    row = {"at": time.time(), "by": by, "what": what, "target": target, "before": before, "after": after}
    log = getattr(store, "log_tool_class_change", None)
    if record and callable(log):
        log(row)
    invalidate()
    return shown_change(row)


def set_class(tool: str, cls: Optional[str] = None, *, rules: Optional[List[Dict[str, Any]]] = None,
              kind: Optional[str] = None, by: str, store: Any = None, server: str = "", why: Optional[str] = None,
              sure: Optional[bool] = None, send: Optional[bool] = None) -> Dict[str, Any]:
    """Set a tool's class and/or its argument rules. Returns the change as recorded."""
    store = _store_or(store)
    tool = str(tool or "").strip()
    if not tool:
        raise ValueError("name a tool")
    rows, _ = _load(store)
    old = rows.get(tool)
    before = _public_row(old) if old else None
    new_cls = cls if cls is not None else (str(old.get("cls")) if old else None)
    if new_cls not in CLASSES:
        raise ValueError("class must be read, write or hard_write")
    new_rules = list(rules) if rules is not None else list((old or {}).get("rules") or [])
    problems = rule_problems(new_rules)
    if problems:
        raise ValueError("; ".join(problems))
    new_kind = kind if kind is not None else (str((old or {}).get("kind") or "") if (old and old.get("cls") == new_cls) else "")
    if new_kind and new_cls == HARD and new_kind not in HARD_KINDS:
        raise ValueError(f"kind must be one of {', '.join(sorted(HARD_KINDS))}")
    row = {"tool": tool, "server": server or (old or {}).get("server") or server_of(tool), "cls": new_cls,
           "kind": new_kind, "rules": new_rules,
           "why": why if why is not None else ((old or {}).get("why") or "") if old and old.get("cls") == new_cls else (why or ""),
           "sure": bool(sure) if sure is not None else (by == SEEDED and bool((old or {}).get("sure", True))) or by != SEEDED,
           "set_by": by, "set_at": time.time()}
    row["send"] = new_cls == HARD and (bool(send) if send is not None else
                                       bool((old or {}).get("send")) if old and old.get("cls") == HARD and kind is None
                                       else new_kind == "reach")
    store.upsert_tool_class(row)
    return _record(store, by, "class", tool, before, _public_row(row))


def remove_class(tool: str, *, by: str, store: Any = None) -> Dict[str, Any]:
    """Take a tool's row out (it is unclassified, a hard write, from then on)."""
    store = _store_or(store)
    rows, _ = _load(store)
    old = rows.get(tool)
    store.delete_tool_class(tool)
    return _record(store, by, "class", tool, _public_row(old) if old else None, None)


def set_class_permission(cls: str, value: str, *, by: str, store: Any = None) -> Dict[str, Any]:
    if cls not in (HARD, WRITE):
        raise ValueError("only a write or a hard write has a permission to set; a read is always allowed")
    if value not in CLASS_PERMISSIONS[cls]:
        raise ValueError(f"a {CLASS_WORDS[cls]} may be: {', '.join(CLASS_PERMISSIONS[cls])}")
    store = _store_or(store)
    before = class_permission(cls)
    store.set_setting(PERMISSION_SETTING[cls], value)
    from . import settings
    settings.invalidate()
    return _record(store, by, "permission", cls, before, value)


def override_choices(tool: str, rule: str = "", store: Any = None) -> Tuple[str, ...]:
    """The permissions an override for this tool (or one of its argument rules) may take: those of every class its
    calls can have, never a read's (a read is always allowed)."""
    row = entry_for(tool, store)
    classes = {str(row.get("cls"))} | {str(r.get("class")) for r in row.get("rules") or []} if row else {HARD}
    if rule:
        match = next((r for r in (row or {}).get("rules") or [] if str(r.get("id")) == rule), None)
        classes = {str(match.get("class"))} if match else set()
    out: List[str] = []
    for c in (HARD, WRITE):
        if c in classes:
            out += [p for p in CLASS_PERMISSIONS[c] if p not in out]
    return tuple(out)


def set_override(tool: str, value: Optional[str], *, rule: str = "", by: str, store: Any = None,
                 record: bool = True) -> Dict[str, Any]:
    """Set (value) or clear (None) the permission for one tool, or one tool's argument rule."""
    store = _store_or(store)
    tool = str(tool or "").strip()
    rule = str(rule or "")
    rows, overrides = _load(store)
    row = entry_for(tool, store)
    # The classes this override can apply to: the rule's own, or every class the tool's calls can have.
    classes = {str(row.get("cls"))} | {str(r.get("class")) for r in row.get("rules") or []} if row else {HARD}
    if rule:
        match = next((r for r in (row or {}).get("rules") or [] if str(r.get("id")) == rule), None)
        if match is None:
            raise ValueError(f"{short_of(tool)} has no argument rule {rule}")
        classes = {str(match.get("class"))}
    old = overrides.get((tool, rule))
    before = str(old.get("permission")) if old else None
    keep = [o for o in stored_overrides(store) if (str(o["tool"]), str(o.get("rule") or "")) != (tool, rule)]
    if value is None:
        _save_overrides(store, keep)
        return _record(store, by, "override", tool + (f"#{rule}" if rule else ""), before, None, record=record)
    classes.discard(READ)
    if not classes:
        raise ValueError("a read is always allowed; it takes no override")
    if not any(value in CLASS_PERMISSIONS[c] for c in classes if c in CLASS_PERMISSIONS):
        cls = sorted(classes)[0]
        raise ValueError(f"a {CLASS_WORDS.get(cls, cls)} may be: {', '.join(CLASS_PERMISSIONS.get(cls, ()))}")
    if value == ALWAYS:
        whole = class_of(tool, {}, store=store)
        if never_always(tool, whole):
            if whole.unclassified and tool not in NEVER_ALWAYS_TOOLS:
                raise ValueError(f"{short_of(tool)} is not classified yet and its name says it may send, release, "
                                 "remove, pay or change access, so it is asked each time until it is classified")
            raise ValueError("a merge, a deploy, a pull request or an agent is never always allowed")
    _save_overrides(store, keep + [{"tool": tool, "rule": rule, "permission": value, "set_by": by,
                                    "set_at": time.time()}])
    return _record(store, by, "override", tool + (f"#{rule}" if rule else ""), before, value, record=record)


def change_loosens(change: Dict[str, Any], store: Any = None) -> bool:
    """Whether a proposed change loosens a limit: a class toward read, rules that make a call looser, a permission
    toward allow, or lifting a never. The one security rule for changes from chat: a loosening is itself a hard write."""
    rows, overrides = _load(store)
    what = str(change.get("what") or "")
    if what == "class":
        tool = str(change.get("tool") or "")
        old = rows.get(tool)
        before_cls = str(old.get("cls")) if old else HARD
        after_cls = str(change.get("cls") or before_cls)
        if not tightens_class(before_cls, after_cls):
            return True
        if "rules" in change:
            return _rules_loosen(list((old or {}).get("rules") or []), list(change.get("rules") or []), before_cls)
        return False
    if what == "permission":
        cls = str(change.get("cls") or "")
        if cls not in PERMISSION_SETTING:
            return False
        return not tightens_permission(class_permission(cls), str(change.get("value") or ""))
    if what == "override":
        tool = str(change.get("tool") or "")
        rule = str(change.get("rule") or "")
        c = class_of(tool, {}, store=store)
        current = permission_of(tool, {}, c if not rule else CallClass(c.cls, c.kind, "", tool, rule), store=store)
        after = change.get("value")
        if after is None:
            # Clearing an override hands the call back to its class's setting.
            return not tightens_permission(current.value, class_permission(c.cls))
        return not tightens_permission(current.value, str(after))
    return True


# ---------------------------------------------------------------------------------------------
# the table, shown
# ---------------------------------------------------------------------------------------------

def _public_row(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {"class": row.get("cls"), "kind": row.get("kind") or "", "send": bool(row.get("send")),
            "rules": list(row.get("rules") or [])}


def listing(tools: Optional[List[str]] = None, *, store: Any = None) -> List[Dict[str, Any]]:
    """Every tool the instance has (`tools`, default: every registry tool and every row), each with its server, its
    purpose, its class, argument rules, who set it and when, whether it is unclassified, and the permission that
    applies to it now and why."""
    rows, overrides = _load(store)
    names = list(dict.fromkeys(list(tools if tools is not None else known_tools()) + list(rows)))
    out: List[Dict[str, Any]] = []
    for name in sorted(names):
        row = rows.get(name)
        c = class_of(name, {}, store=store) if row is not None else unclassified(name)
        perm = permission_of(name, {}, c, store=store)
        rule_perms = []
        for r in (row or {}).get("rules") or []:
            o = overrides.get((name, str(r.get("id"))))
            rule_perms.append({**r, "override": (o or {}).get("permission")})
        out.append({
            "tool": name, "server": (row or {}).get("server") or server_of(name), "name": tool_name(name),
            "connection": connection_name(name),
            "purpose": purpose(name), "class": c.cls, "kind": c.kind, "rules": rule_perms,
            "unclassified": row is None, "sure": bool((row or {}).get("sure", True)) if row else False,
            "set_by": (row or {}).get("set_by") or "", "set_at": float((row or {}).get("set_at") or 0),
            "permission": perm.value, "permission_source": perm.source, "permission_why": perm.why,
            "override": (overrides.get((name, "")) or {}).get("permission"),
        })
    return out


def purpose(tool: str) -> str:
    try:
        from .scopes import TOOL_PURPOSE
        return str(TOOL_PURPOSE.get(tool) or "")
    except Exception:  # noqa: BLE001
        return ""


def known_tools() -> List[str]:
    """Every tool the instance can call: the registry's scopes, the assistant's own tools and Claude Code's own."""
    from . import toolseed
    return toolseed.instance_tools()


def class_settings() -> Dict[str, Dict[str, Any]]:
    """Each class's permission now, and what it may be set to."""
    return {cls: {"permission": class_permission(cls), "choices": list(CLASS_PERMISSIONS[cls]),
                  "default": DEFAULT_PERMISSION[cls]} for cls in CLASSES}


def shown_change(row: Dict[str, Any]) -> Dict[str, Any]:
    """A change as it is shown: `tool` (the tool's id, for keys; "" for a whole class's permission), `target` (the
    tool's own readable name, exactly the Tools list's `name`; or the class's name), `server`, `connection` (the
    connection's name, as the Tools list gives it), and `rule` (the argument rule an override is for). No display
    field is ever empty or a raw id."""
    out = dict(row)
    what = str(row.get("what") or "")
    raw = str(row.get("target") or "")
    if what == "permission":
        name = CLASS_WORDS.get(raw, raw.replace("_", " "))
        out.update(tool="", target=name[:1].upper() + name[1:] if name else "A class", server="",
                   connection="", rule="")
        return out
    tool, _, rule = raw.partition("#")
    out.update(tool=tool, target=tool_name(tool), server=server_of(tool), connection=connection_name(tool), rule=rule)
    return out


def changes(limit: int = 200, store: Any = None) -> List[Dict[str, Any]]:
    """The newest changes first, each named by its tool (shown_change)."""
    store = _store_or(store)
    return [shown_change(r) for r in store.tool_class_changes(limit)]
