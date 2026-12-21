"""Turning the owner's words into a schedule proposal he can judge, and the
permission that comes with it -- chosen without any probability judgment.

A scope is granted to a schedule only for one of three reasons, all deterministic
and grounded in something that already happened: he named it, his own message
used a synonym for it, or the schedule's prompt names one of its tools literally.
Jev is never called from this module.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from .schedules import names_tool
from .scopes import LABELS, SCOPES, SYNONYMS


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

def label(scope: str) -> str:
    """The owner-facing verb phrase for a scope ("read public web pages"). A
    dynamically discovered vault knowledge scope (name "vault:<folder>") has no
    entry in scopes.yaml, so its label is generated here from its folder name."""
    found = LABELS.get(scope)
    if found:
        return found
    if scope.startswith("vault:"):
        return f"read your notes on {scope.split(':', 1)[1]}"
    if scope.lower().startswith("memory:topic:"):
        from . import memtopics
        return "read what it knows about " + memtopics.label(scope.split(":", 2)[2])
    # Fallback for a scope with no written label and no vault pattern: a scope
    # that is in the registry but was never given one, which registry_problems()
    # style checks are expected to catch during review, not here.
    return scope.replace("_", " ")


def labels(scopes: Iterable[str]) -> str:
    """Scope labels joined in words: one, "X and Y", or "X, Y, and Z" for three
    or more."""
    ls = [label(s) for s in scopes]
    if not ls:
        return ""
    if len(ls) == 1:
        return ls[0]
    if len(ls) == 2:
        return f"{ls[0]} and {ls[1]}"
    return ", ".join(ls[:-1]) + ", and " + ls[-1]


def short_label(scope: str) -> str:
    """label(), cut at a parenthetical detail -- the short, re-sayable form a
    recovery phrase offers him ("act in Brightspace", never "act in Brightspace
    (submit, post, mark complete)"). A label with no parenthesis is unchanged."""
    return label(scope).split("(", 1)[0].strip()


def short_labels(scopes: Iterable[str]) -> str:
    """Like labels(), but each scope's short, re-sayable form."""
    ls = [short_label(s) for s in scopes]
    if not ls:
        return ""
    if len(ls) == 1:
        return ls[0]
    if len(ls) == 2:
        return f"{ls[0]} and {ls[1]}"
    return ", ".join(ls[:-1]) + ", and " + ls[-1]


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------

class UnknownScopes(ValueError):
    """Raised by capabilities_for when named_scopes or suggested_scopes contains
    a name that is not in the registry, so the caller can refuse the proposal
    with a plain reply instead of silently dropping or granting it."""

    def __init__(self, names: List[str]):
        self.names = names
        super().__init__(f"unknown scope(s): {', '.join(names)}")


def _said_scopes(said_text: str) -> List[str]:
    """Scope names whose synonym appears in the owner's own words, whole-phrase
    and case-insensitive. Synonyms are checked longest-first and a match
    consumes its span of the text, so a shorter synonym that is only a
    substring of an already-matched longer one is not also counted."""
    text = said_text or ""
    remaining = text.lower()
    candidates = [(len(syn), name, syn.lower()) for name, syns in SYNONYMS.items() for syn in syns]
    # Every scope's own label is always a valid phrase for that scope too (the
    # recovery phrase the bot itself dictates, "let it <label>", must work for
    # every scope, including a discovered vault knowledge scope with no entry
    # in scopes.yaml). Where a label and a synonym overlap, the longest match
    # wins via the same sort below.
    candidates += [(len(label(name).lower()), name, label(name).lower()) for name in SCOPES]
    # And the short, parenthesis-free form of that same label: the recovery phrase
    # offers him the short form ("act in Brightspace"), so his reply must be
    # accepted whichever form he actually says back.
    candidates += [(len(short_label(name).lower()), name, short_label(name).lower())
                   for name in SCOPES if short_label(name) != label(name)]
    candidates.sort(key=lambda t: -t[0])
    found: List[str] = []
    for _, name, syn in candidates:
        # A hand-written \b fails at either end of a phrase that ends or
        # starts on punctuation (several labels do, e.g. "...(submit, post,
        # mark complete)"): \b needs a word character on exactly one side,
        # and two adjacent non-word characters are never a boundary. These
        # lookarounds require a non-word character (or string edge) outside
        # the phrase instead, which also still blocks a word being matched
        # mid-token (no match of "cat" inside "category").
        m = re.search(r"(?<![\w])" + re.escape(syn) + r"(?![\w])", remaining)
        if not m:
            continue
        if name not in found:
            found.append(name)
        start, end = m.span()
        remaining = remaining[:start] + (" " * (end - start)) + remaining[end:]
    return found


def _prompt_tool_scopes(prompt: str) -> List[str]:
    """Scopes whose own tools are named literally, by short name, in a prompt."""
    found: List[str] = []
    for name, info in SCOPES.items():
        for tool in info.get("tools") or []:
            if names_tool(prompt, tool):
                if name not in found:
                    found.append(name)
                break
    return found


def capabilities_for(prompt: str, named_scopes: Optional[List[str]], suggested_scopes: Optional[List[str]],
                      said_text: str) -> List[str]:
    """The de-duplicated union, in registry order, of: scopes he named
    explicitly, scopes his own words name by synonym, scopes whose tools the
    prompt names literally, and the scopes the router suggests the work needs
    (a suggestion only -- it becomes permission only with his yes).

    A scope he named himself (named_scopes) that is not in the registry
    always refuses the proposal with UnknownScopes -- that is his own typed
    or spoken word for something that does not exist. A scope the router
    merely *suggests* that is not in the registry (the model hallucinating a
    name) is dropped silently as long as some other, real capability is
    still matched from any source; it is refused only when nothing real is
    left to propose at all, so the caller can fall back to "tell me what it
    should be allowed to do" rather than naming a made-up scope back to him."""
    named_unknown = sorted({n for n in (named_scopes or []) if n not in SCOPES})
    if named_unknown:
        raise UnknownScopes(named_unknown)
    valid_suggested = [n for n in (suggested_scopes or []) if n in SCOPES]
    matched = set(named_scopes or []) | set(_said_scopes(said_text)) | set(_prompt_tool_scopes(prompt)) | set(valid_suggested)
    if not matched:
        suggested_unknown = sorted({n for n in (suggested_scopes or []) if n not in SCOPES})
        if suggested_unknown:
            raise UnknownScopes(suggested_unknown)
    return [name for name in SCOPES if name in matched]


def friendly_error(exc: Exception) -> str:
    """Plain owner-facing text for a scope/cadence service error -- never the
    words "scope", "cadence" or "cadence_kind". Shared by the proposal path
    (manager.py) and the schedule-management path (schedcmd.py) so an error
    from either is worded the same way."""
    if isinstance(exc, UnknownScopes):
        return ('I can\'t tell what it should be allowed to do. Tell me in plain words, '
                'like "read public web pages".')
    from . import cadence as cadence_mod
    msg = str(exc)
    if isinstance(exc, cadence_mod.CadenceError):
        if "at least 5 minutes" in msg:
            return "It has to run at least every 5 minutes."
        return "I didn't understand that timing."
    if msg.startswith("missing capability:"):
        return f"It isn't allowed to {msg.split(':', 1)[1].strip()} yet."
    # "already has a run in flight", "needs to be told how often to run
    # first", "That time has already passed." -- already plain sentences.
    return msg


# Phrases that open a permission grant ("let it edit contacts") and words that
# close one off within the same clause ("but don't send email"). Used only by
# capabilities_from_permission -- the mid-run, no-fresh-approval widening path
# (item D) -- never by capabilities_for, whose said_text is read at proposal
# time where a plain description of the work ("update the contact note") is
# not itself a permission grant.
_PERMISSION_PHRASES = [
    "let it", "allow it to", "it can", "it may", "give it", "it should be able to",
]
_NEGATION_WORDS = ["don't", "do not", "not", "never", "without", "except", "but not", "can't", "cannot",
                   "won't", "shouldn't", "mustn't", "no longer", "stop", "isn't allowed", "may not"]
# A permission phrase must stand as its own words: "it can" inside "it can't" or
# "it cannot" is a refusal, not a grant.
_PERMISSION_RE = re.compile(
    r"\b(?:let it|allow it to|it can|it may|give it|it should be able to)\b(?!'t|not| not)")
_VAGUE_PHRASES = ["do that", "fix that", "fix it"]
# Comma is deliberately NOT a split point: several scope labels are
# themselves comma-separated lists ("read the club's Drive, Sheets, Docs and
# Forms"), and splitting on every comma would strand the "let it" phrase in
# the first fragment and leave the rest unmatched. A negated tail is still
# cut off below via _NEGATION_WORDS ("not"/"without"/etc), comma or no comma.
_CLAUSE_SPLIT_RE = re.compile(r"[.;]| but | except | without ")


def _permitted_scopes_from_words(said_text: str) -> List[str]:
    """Scopes named by a synonym inside a clause that a permission phrase
    opens, never inside a clause (or the part of one) that a negation word
    closes off first."""
    text = (said_text or "").lower().replace("\u2019", "'")
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text) if c.strip()]
    found: List[str] = []
    for clause in clauses:
        if not _PERMISSION_RE.search(clause):
            continue
        cut = len(clause)
        for neg in _NEGATION_WORDS:
            # Word-boundary search: plain substring search would find "not"
            # inside "notes" (as in the label "read your notes") and wrongly
            # truncate the clause before the scope name ever appears.
            m = re.search(r"\b" + re.escape(neg) + r"\b", clause)
            idx = m.start() if m else -1
            if idx != -1:
                cut = min(cut, idx)
        for name in _said_scopes(clause[:cut]):
            if name not in found:
                found.append(name)
    return [name for name in SCOPES if name in found]


def capabilities_from_permission(said_text: str, denied_scopes: Optional[List[str]] = None) -> List[str]:
    """What a mid-run "let it ..."/"it can't ... yet" exchange grants (item D):
    only scopes matched from a permission clause in his own words, never the
    router's suggestion. When nothing matches but his words are a vague
    approval ("let it do that", "fix that") and a previous run was refused
    something, narrow to exactly those denied scopes; otherwise grant
    nothing, so the caller can ask what it should be allowed to do."""
    found = _permitted_scopes_from_words(said_text)
    if found:
        return found
    text = (said_text or "").lower().replace("\u2019", "'")
    refused = re.search(r"\bno\b", text) or any(
        re.search(r"\b" + re.escape(neg) + r"\b", text) for neg in _NEGATION_WORDS)
    if denied_scopes and not refused and any(phrase in text for phrase in _VAGUE_PHRASES):
        denied = set(denied_scopes)
        return [name for name in SCOPES if name in denied]
    return []


def looks_like_permission_grant(text: str) -> bool:
    """Whether `text` reads as an attempt to grant permission at all (a "let it
    ..." phrase, or one of the vague-approval phrases) -- used to decide whether
    a message after a one-off request's denied-tool failure is a "let it <label>"
    reply at all, before capabilities_from_permission is asked what it grants."""
    low = (text or "").lower().replace("’", "'")
    return bool(_PERMISSION_RE.search(low)) or any(p in low for p in _VAGUE_PHRASES)


def capability_match(text: str) -> Optional[str]:
    """The first known scope whose label or a synonym appears in `text` (a
    run's own NEEDS or RESULT sentence), or None. Used to decide whether a
    blocked run's notice can offer a concrete "let it <label>" fix, or must
    fall back to asking the owner where the thing is -- never guesses a
    capability that is not actually in the registry."""
    found = _said_scopes(text or "")
    return found[0] if found else None


def scopes_named(text: str) -> List[str]:
    """Every known scope whose label or a synonym appears in `text`, whole-phrase,
    in the order found -- capability_match() without stopping at the first. Used by
    accesscmd.py to read "let Sam read the club calendar"."""
    return _said_scopes(text or "")


# ---------------------------------------------------------------------------
# What his own words say about when it starts, what ends it, and where it posts.
# Read in code from the message itself, so a stated start or stop condition holds
# even when the router leaves its field empty.
# ---------------------------------------------------------------------------

# The routing tag the bridge puts in front of a group message ("[telegram group:
# <room> | from: <name> | ...]"). Never part of what he said.
_GROUP_TAG_RE = re.compile(r"^\s*\[(?:telegram|imessage|sms|whatsapp) group:[^\]]*\]\s*")


def strip_group_tag(text: str) -> str:
    """`text` without the bridge's group routing tag, trimmed."""
    from . import ownertext
    return _GROUP_TAG_RE.sub("", ownertext.strip_group_tag(text or ""), count=1).strip()


_DAY_WORDS = r"(today|tomorrow|tonight)"
_START_RE = re.compile(
    r"\b(?:starting|start(?:ing)?\s+at|beginning|begin(?:ning)?\s+at|from)\s+(?:at\s+)?"
    + _DAY_WORDS + r"?\s*(?:at\s+)?(noon|midnight|\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?![\w])"
    + r"(?:\s+" + _DAY_WORDS + r")?", re.I)


def parse_start(text: str, timezone_name: Optional[str], now: Optional[float] = None) -> Optional[float]:
    """The first-run time he stated ("starting 9am today", "start at 7:30 tomorrow"),
    as epoch seconds, or None when he stated none or it has already passed. A bare
    hour with no am/pm is its next occurrence; "from" counts only with am/pm or
    minutes, so "from 2 people" is never a time."""
    body = strip_group_tag(text)
    tz = ZoneInfo(timezone_name or "America/New_York")
    now_dt = datetime.fromtimestamp(time.time() if now is None else now, tz)
    for m in _START_RE.finditer(body):
        day = (m.group(1) or m.group(5) or "").lower()
        hour_text, minute_text, suffix = m.group(2).lower(), m.group(3), (m.group(4) or "").lower().replace(".", "")
        if m.group(0).lower().startswith("from") and not (suffix or minute_text or hour_text in ("noon", "midnight")):
            continue
        if hour_text == "noon":
            hour, suffix = 12, "pm"
        elif hour_text == "midnight":
            hour, suffix = 0, "am"
        else:
            hour = int(hour_text)
        minute = int(minute_text) if minute_text else 0
        if hour > 23 or minute > 59:
            continue
        if suffix == "pm" and hour < 12:
            hour += 12
        elif suffix == "am" and hour == 12:
            hour = 0
        if day == "tonight" and not suffix and hour < 12:
            hour += 12
        base = now_dt + timedelta(days=1) if day == "tomorrow" else now_dt
        hours = [hour] if (suffix or hour >= 12 or hour == 0) else [hour, hour + 12]
        choices = [base.replace(hour=h, minute=minute, second=0, microsecond=0) for h in hours]
        if not day:
            choices += [c + timedelta(days=1) for c in choices]
        future = sorted(c for c in choices if c > now_dt)
        if future:
            return future[0].timestamp()
    return None


_UNTIL_RE = re.compile(r"\buntil\s+(.+?)\s*(?:[.!?;\n]|$)", re.I)
_DATE_START_RE = re.compile(
    r"^(?:\d|today\b|tomorrow\b|tonight\b|noon\b|midnight\b|next\b|this\b|end\b|the end\b|"
    r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b|"
    r"(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\b|may\s+\d)", re.I)


def parse_stop_when(text: str) -> Optional[str]:
    """The condition he said ends it ("until he gives us his email" -> "he gives us
    his email"), or None. An end date or time ("until Friday", "until 5pm") is not a
    condition; that is `until`."""
    m = _UNTIL_RE.search(strip_group_tag(text))
    if not m:
        return None
    cond = " ".join(m.group(1).split())
    if not cond or _DATE_START_RE.match(cond):
        return None
    return cond


# "Remind me ...": the thing he asks to be reminded of is his to do. The reminder's job is to tell him at that time,
# so it needs nothing beyond messaging him, whatever the thing mentions (a person, an email, a form). Read from the
# shape of his own words, never a model: it opens with "remind me", says when, and says what ("to ...", "about ...").
# Words that hand the doing to the assistant ("for me", "have you send ...") make it work for the assistant instead.
_REMIND_ME_RE = re.compile(
    r"^\s*(?:(?:hey|ok|okay|oh)[,!.\s]+)?(?:please\s+|pls\s+|(?:can|could|would|will) you\s+)?remind me\b(?P<rest>.*)$",
    re.I | re.S)
_REMIND_WHAT_RE = re.compile(r"\b(?:to|about)\b\s+(?P<what>.+)$", re.I | re.S)
_REMIND_THAT_RE = re.compile(r"\b(?:that|of)\b\s+(?P<what>.+)$", re.I | re.S)
_FOR_ME_RE = re.compile(
    r"\b(?:for me|on my behalf|have you|get you to|you (?:should|can|will|could) |(?:do|send|handle) it yourself)",
    re.I)
_WHEN_SAID_RE = re.compile(
    r"\b(?:in\s+(?:\d+|an?|a few|half an)\s+\w+|at\s+\d|on\s+(?:the\s+)?\w+|by\s+\w+|tomorrow|tonight|today|"
    r"this (?:morning|afternoon|evening|weekend|week)|next\s+\w+|noon|midnight|later today|"
    r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?s?|"
    r"(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?\s+\d+|may\s+\d+|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\d{1,2}/\d{1,2}|every\s+\w+|each\s+\w+|daily|weekly)\b", re.I)


def reminder_task(text: str) -> str:
    """What he asked to be reminded to do, when his own words are a plain reminder to himself ("remind me on the
    20th to follow up with Sam"); "" for anything else: no "remind me", no time said, or the doing handed to the
    assistant ("... for me")."""
    body = strip_group_tag(text)
    m = _REMIND_ME_RE.match(body)
    if not m:
        return ""
    rest = m.group("rest")
    if _FOR_ME_RE.search(rest) or not _WHEN_SAID_RE.search(rest):
        return ""
    what = _REMIND_WHAT_RE.search(rest) or _REMIND_THAT_RE.search(rest)
    task = " ".join((what.group("what") if what else "").split()).rstrip(" .!?")
    return task


def reminder_prompt(task: str, said: str) -> str:
    """The unattended run of a plain reminder: it tells him, and does nothing else."""
    words = " ".join(strip_group_tag(said).split())
    return (f"{_OWNER_FIRST} asked to be reminded: \"{words}\". The thing to do is his, not yours: do not contact "
            "anyone, look anything up or change anything. End with a RESULT line that reminds him, in one plain "
            f"sentence, to {task}, then STATUS: OK.")


def follow_up_prompt(prompt: str, stop_when: str) -> str:
    """The schedule's prompt with its stop condition stated as the first check of
    every run, so the run itself ends the follow-up with STATUS: STOP."""
    return (f"{prompt.rstrip()}\n\nThis is a follow-up that ends when: {stop_when}. Before sending anything, "
            f"read the recent conversation: if that has happened, or {_OWNER_FIRST} has said to stop, send nothing, "
            "say what happened in the RESULT line, and end with STATUS: STOP.")


_GROUP_SEND_SCOPES = ("imessage_send", "sms_send", "email_send", "whatsapp_send")


def origin_meta(schedule_or_origin: Any) -> Dict[str, Any]:
    """The reply meta captured where a schedule was set up (origin_chat_id JSON)."""
    raw = schedule_or_origin if isinstance(schedule_or_origin, str) else \
        str(getattr(schedule_or_origin, "origin_chat_id", "") or "")
    if not raw.startswith("{"):
        return {}
    try:
        import json
        return dict((json.loads(raw) or {}).get("meta") or {})
    except Exception:
        return {}


def group_title(schedule: Any) -> Optional[str]:
    """The group chat a schedule was set up in, or None when it was not a group."""
    meta = origin_meta(schedule)
    if meta.get("conversation_kind") != "group":
        return None
    return str(meta.get("group_title") or "").strip() or "this"


def group_scopes(scopes: Iterable[str], said_text: str, prompt: str, meta: Optional[Dict[str, Any]]) -> List[str]:
    """Scopes for a schedule set up in a group chat. Its runs post in that group
    with send_message, which needs no scope, so an iMessage, SMS or email scope is
    kept only when his own words or the prompt's tool names call for it; a Telegram
    group also gets reading Telegram, to see the replies. Unchanged outside a group."""
    scopes = list(scopes)
    meta = meta or {}
    if meta.get("conversation_kind") != "group":
        return scopes
    asked = set(_said_scopes(strip_group_tag(said_text))) | set(_prompt_tool_scopes(prompt))
    kept = {s for s in scopes if s not in _GROUP_SEND_SCOPES or s in asked}
    if meta.get("telegram_chat_id") and "telegram_read" in SCOPES:
        kept.add("telegram_read")
    return [name for name in SCOPES if name in kept]


# ---------------------------------------------------------------------------
# Report-every-time default (item 4): a digest hears every time by default, a
# watch only on change, unless the router states a value explicitly (that
# check happens in the caller -- this function is only ever consulted when no
# explicit value was given).
# ---------------------------------------------------------------------------

_DIGEST_WORDS = [
    "summary", "summarize", "summarise", "recap", "digest", "brief", "briefing",
    "report", "roundup", "send me", "text me", "tell me every", "each morning",
    "every morning", "remind",
]
_WATCH_WORDS = ["when ", "if ", "changes", "alert me", "let me know if"]


def default_report_every_time(text: str, cadence_kind: str) -> bool:
    """True (hear from it every time) when the owner's words or the schedule's
    prompt read as a digest; False (only on change) when they read as a watch.
    Neither matching, a one-time schedule defaults to every time (there is
    only ever one run to hear about); a repeating one defaults to only on
    change, per the specification's default for a watch."""
    low = (text or "").lower()
    if any(w in low for w in _DIGEST_WORDS):
        return True
    if any(w in low for w in _WATCH_WORDS):
        return False
    return cadence_kind == "once"


# missing_capabilities reads every tool of every scope (about 3,000) against the prompt: about 80 ms a call.
# The console's schedule list asked it twice per schedule, so the list took four to eight seconds and held the
# gateway while it did (2026-12-21). The answer depends only on the prompt, the granted scopes and the registry,
# so it is kept by exactly those: a changed prompt, grant or registry is a new key.
_MISSING_MEMO: Dict[Any, List[str]] = {}
_MISSING_MEMO_MAX = 512


def _registry_key() -> Any:
    return (id(SCOPES), len(SCOPES), sum(len(info.get("tools") or []) for info in SCOPES.values()))


def missing_capabilities(prompt: str, scopes: Iterable[str]) -> List[str]:
    """Scopes whose tools the prompt names literally but that are not in
    `scopes` -- what a proposal or an activation attempt is missing."""
    granted = set(scopes)
    key = (str(prompt or ""), frozenset(granted), _registry_key())
    hit = _MISSING_MEMO.get(key)
    if hit is not None:
        return list(hit)
    out = _missing_capabilities(prompt, granted)
    if len(_MISSING_MEMO) >= _MISSING_MEMO_MAX:
        _MISSING_MEMO.clear()
    _MISSING_MEMO[key] = list(out)
    return out


def _missing_capabilities(prompt: str, granted: set) -> List[str]:
    out: List[str] = []
    for name, info in SCOPES.items():
        if name in granted:
            continue
        for tool in info.get("tools") or []:
            if names_tool(prompt, tool):
                out.append(name)
                break
    return out


# ---------------------------------------------------------------------------
# Wording seams onto cadence.py (owned by another package; not built yet in
# this tree). Tests replace these two functions directly.
# ---------------------------------------------------------------------------

def _cadence_text(schedule: Any) -> str:
    from . import cadence as cadence_mod
    return cadence_mod.describe(schedule.cadence_kind, schedule.cadence, schedule.timezone)


def _first_run_text(schedule: Any) -> str:
    from . import cadence as cadence_mod
    when = cadence_mod.next_run(schedule.cadence_kind, schedule.cadence, schedule.timezone, time.time())
    return _format_time(when, schedule.timezone)


def _format_time(when: Optional[float], timezone_name: str) -> str:
    if when is None:
        return "an unknown time"
    tz = ZoneInfo(timezone_name or "America/New_York")
    dt = datetime.fromtimestamp(when, tz)
    now = datetime.now(tz)
    clock = dt.strftime("%-I:%M %p")
    if dt.date() == now.date():
        return f"{clock} today"
    if dt.date() == now.date() + timedelta(days=1):
        return f"{clock} tomorrow"
    return f"{dt.strftime('%A, %B %-d')}, {clock}"


def stop_condition(schedule: Any) -> Optional[str]:
    """The condition that ends a follow-up, as stored in its cadence, or None."""
    cadence = getattr(schedule, "cadence", None) or {}
    stop = str(cadence.get("stop_when") or "").strip() if isinstance(cadence, dict) else ""
    return stop or None


def is_follow_up(schedule: Any) -> bool:
    """A follow-up (the article's deadline the agent sets for itself): it ends on
    its own condition, and the owner hears from it only when it ends."""
    return str(getattr(schedule, "report_mode", "") or "") == "end"


def _until_text(schedule: Any) -> str:
    return _format_time(schedule.until, schedule.timezone).replace(" today", "").replace(" tomorrow", "")


# ---------------------------------------------------------------------------
# What he reads
# ---------------------------------------------------------------------------

def _day_time(when: Optional[float], timezone_name: str) -> str:
    """"Sun Dec 20 at 9:00 AM": one moment, said once (the year only when it is not this year)."""
    if when is None:
        return "an unknown time"
    tz = ZoneInfo(timezone_name or "America/New_York")
    dt = datetime.fromtimestamp(when, tz)
    day = dt.strftime("%a %b %-d")
    if dt.year != datetime.fromtimestamp(time.time(), tz).year:
        day += dt.strftime(", %Y")
    return f"{day} at {dt.strftime('%-I:%M %p')}"


def _once_at(schedule: Any) -> Optional[float]:
    """The moment a one-time schedule runs, from its own cadence (a time already past included)."""
    from . import cadence as cadence_mod
    try:
        at = cadence_mod._parse_once_at(str((schedule.cadence or {})["at"]))
    except (KeyError, TypeError, ValueError):
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=ZoneInfo(schedule.timezone or "America/New_York"))
    return at.timestamp()


def _first_run_obvious(schedule: Any) -> bool:
    """Whether the cadence alone says when it first runs: a time of day ("daily at 8:00 AM") with no later start
    he stated and no run right away. An interval or a cron line does not say it."""
    cadence = getattr(schedule, "cadence", None) or {}
    return (schedule.cadence_kind in ("daily", "weekdays", "weekly")
            and not cadence.get("not_before") and not cadence.get("anchor") and not cadence.get("start_now"))


def when_text(schedule: Any) -> str:
    """The "When" of a proposal, saying each moment once: a one-time schedule's day and time; a repeating one's
    cadence, then its first run when the cadence does not already say it."""
    if schedule.cadence_kind == "once":
        return _day_time(_once_at(schedule), schedule.timezone)
    if _first_run_obvious(schedule):
        return _cadence_text(schedule)
    return f"{_cadence_text(schedule)}, starting {_first_run_text(schedule)}"


def messages_only(schedule: Any) -> bool:
    """A schedule that can do nothing but message him in his own chat: a reminder."""
    return not list(getattr(schedule, "scopes", None) or []) and group_title(schedule) is None


def _will_text(schedule: Any) -> str:
    does: List[str] = []
    group = group_title(schedule)
    if group:
        does.append(f"post in the {group} group")
    if schedule.scopes:
        does.append(labels(schedule.scopes))
    return " and ".join(does) if does else "remind you here"


def action_kind(schedule: Any, *, change: bool = False) -> str:
    """What his yes on the question does, as a key of cardtemplates.SCHEDULE_VERBS."""
    if change:
        return "change"
    return "remind" if messages_only(schedule) else "set_up"


def card_buttons(schedule_id: int, kind: str) -> List[List[Dict[str, str]]]:
    """The question's one row of buttons: the action, Edit, Skip. They ride the schedule's own tap route
    (whichs:<id>:yes|edit|no, gate/followbuttons.py): the owner's tap in his own chat, once."""
    from . import cardtemplates
    sid = int(schedule_id)
    return [[{"text": cardtemplates.SCHEDULE_VERBS[kind], "callback_data": f"whichs:{sid}:yes"},
             {"text": cardtemplates.EDIT, "callback_data": f"whichs:{sid}:edit"},
             {"text": cardtemplates.SKIP, "callback_data": f"whichs:{sid}:no"}]]


def typed_answer(text: str, schedule: Any, *, change: bool = False) -> str:
    """A button's own label typed as a whole message ("set up", "skip"): "yes", "no", "edit", or ""."""
    from . import cardtemplates
    said = " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())
    if not said:
        return ""
    if said == cardtemplates.SCHEDULE_VERBS[action_kind(schedule, change=change)].lower():
        return "yes"
    if said == cardtemplates.SKIP.lower():
        return "no"
    if said == cardtemplates.EDIT.lower():
        return "edit"
    return ""


def outcome_line(schedule: Any, outcome: str, next_run: Optional[float] = None) -> str:
    """The first line of an answered question: what happened ("Set up.", with when it first runs)."""
    if outcome == "skipped":
        return "Skipped."
    if outcome == "kept":
        return "Skipped. Kept as it was."
    when = _day_time(next_run, schedule.timezone) if next_run else ""
    if outcome == "changed":
        return f"Changed. Next run {when}." if when else "Changed."
    if schedule.cadence_kind == "once":
        return f"Set up for {when}." if when else "Set up."
    return f"Set up. First run {when}." if when else "Set up."


def format_proposal(schedule: Any) -> str:
    """The proposal message, in the house format (ownertext.py). No scope names, no
    cadence kind, no cron string, no "#<id>" and no markdown: its buttons, a typed
    yes or a bare yes on this thread answer it."""
    from . import ownertext
    when = when_text(schedule)
    if getattr(schedule, "until", None):
        when += f", until {_until_text(schedule)}"
    stop = stop_condition(schedule)
    follow_up = is_follow_up(schedule)
    ends = ""
    if stop:
        ends = stop
        if follow_up and schedule.cadence_kind != "once":
            ends += f", or it gives up after {getattr(schedule, 'max_runs', 20)} tries"
    # A schedule with nothing beyond messaging him is a reminder: it reminds him here, never "It will: .".
    will = _will_text(schedule)
    if follow_up:
        hears = "only when it ends"
    else:
        hears = ("every time it runs" if schedule.report_every_time
                 else "only when something changed or it could not finish")
    from . import cardids
    # `checked`: the question's first line is its own template, the schedule's whole name in quotes and a question
    # mark, whatever its length. The header rule's word count once rebuilt a long one as 'Update for you: Set up
    # "Send spring schedule' (2026-12-21: cut mid-name, no closing quote, no question).
    return cardids.guard(ownertext.compose(
        "ask", f'Set up "{schedule.title}"?',
        facts=[("When", when), ("Stops when", ends), ("It will", will), ("You hear from it", hears)],
        checked=True), where="schedule card")


def format_change(schedule: Any, changes: Dict[str, Any]) -> str:
    """The message after an edit: the new cadence if it changed, and/or newly
    added capabilities. Each half asks for his yes on its own."""
    from . import ownertext
    facts = []
    if any(k in changes for k in ("cadence_kind", "cadence", "until", "report_every_time")):
        runs = (when_text(schedule) if schedule.cadence_kind == "once"
                else f"{_cadence_text(schedule)}, next {_first_run_text(schedule)}")
        facts.append(("Runs", runs))
    added = changes.get("scopes")
    if added:
        facts.append(("Also allowed to", labels(added)))
    if not facts and "prompt" in changes:
        # What it does changed, nothing else: what it will then do, and when.
        facts = [("When", when_text(schedule)), ("It will", _will_text(schedule))]
    if not facts:
        return ""
    from . import cardids
    return cardids.guard(ownertext.compose("ask", f"Change {schedule.title}?", facts=facts, checked=True),
                         where="schedule card")
