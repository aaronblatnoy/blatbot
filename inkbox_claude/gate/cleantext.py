"""One cleaner for every text the console API and Aaron-facing cards show.

Stored data is never changed by it (message bodies stay as they were written); it runs on the way
out. It does three things, in this order:

1. masks secrets: a value that follows a word like password, passcode, pin, token, api key or secret
   (with or without a colon, quotes or brackets), and every recognisable key format, becomes MASK;
2. removes text that is Blatbot's own plumbing: reply headers and their "n/m" counters, Inkbox routing
   headers, the image-description wrapper (a plain "Photo" stays), run receipts, raw tool names, stack
   traces and code in a failure line, and Blatbot's own prompts;
3. never leaves a title or sentence cut mid-word or mid-sentence.

`clean_data` applies the right one of these to every string of a JSON-shaped read model by the name of
its field, so the console API has one place where this happens (console/routes.py `_json` and the
`clean_responses` middleware).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MASK = "•" * 8  # eight dots: the one fixed mask, whatever the length of what it hides
PHOTO = "Photo"
TITLE_WORDS = 8
DID_NOT_FINISH = "It did not finish."

# ---------------------------------------------------------------- secrets
_STRONG = (r"pass(?:word|code|wd|phrase|key)s?|pwd|pw|pin|token|secret|api[ _-]?key|credentials?|"
           r"private[ _-]?key|access[ _-]?key")
_WEAK = r"key|login|log[ -]in|logon|passcodes?"
_TRIGGER = re.compile(rf"\b(?P<word>{_STRONG}|{_WEAK})\b(?P<prot>[ -]?(?:protected|gated|locked|secured|secure|restricted|guarded))?", re.I)
_AFTER = re.compile(
    r"""(?P<sep>\s*(?:(?P<is>\b(?:is|was|will\sbe|should\sbe|would\sbe)\b)|(?P<eq>:=|=|:|->|=>))\s*
        |\s*[.,\-–—]+\s*
        |\s+)
        (?:(?:a|the|my|our|this|it|your)\s+)?
        (?P<open>["'`“‘(\[<{]?)
        (?P<val>[^\s"'`”’)\]>}]+)""", re.I | re.X)
_NOT_VALUES = frozenset("""
a an the and or to for on in at of by is are was be been it this that these those here there below above
required needed need protected protect set sets reset resets changed change expired expires wrong incorrect
correct valid invalid ok okay fine empty missing not no yes none null nil unknown tbd blank stored saved sent
working works ready strong weak long short secure enabled disabled default same new old current next first
last only also again please thanks with from into via per than then when what which who how why if so as but
your my our their his her its you we they i me us them will would should could can may might must have has had
do does did done being able using use used uses reset-link link page field form screen prompt policy rules rule
manager reset resetting protection protected. entry login sign signin sign-in signup verify verified
expiry expiration length requirements strength hint question answer code codes account accounts
""".split())
_LONG_LIKE = re.compile(r"^[A-Za-z0-9+/_=\-]{24,}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_DOMAIN = re.compile(r"^(?:[a-z0-9-]+\.)+[a-z]{2,}$")
_SYMBOLS = re.compile(r"[!@#$%^&*_+=~?;|\\]")


def _credential_like(v: str, *, numeric_ok: bool = False) -> bool:
    if "://" in v or "/" in v and not _SYMBOLS.search(v.replace("/", "")):
        return False
    if _EMAIL.match(v) or _DOMAIN.match(v):
        return False
    letters = any(c.isalpha() for c in v)
    digits = any(c.isdigit() for c in v)
    if numeric_ok and v.isdigit() and 4 <= len(v) <= 12:
        return True
    if len(v) < 6:
        return False
    if letters and digits:
        return True
    if letters and _SYMBOLS.search(v):
        return True
    if _LONG_LIKE.match(v) and len(v) >= 32:
        return True
    uppers = sum(1 for c in v if c.isupper())
    return len(v) >= 8 and uppers >= 2 and any(c.islower() for c in v)


def _mask_contextual(text: str) -> str:
    out: List[str] = []
    pos = 0
    for m in _TRIGGER.finditer(text):
        if m.start() < pos:
            continue
        word = m.group("word").lower().replace("-", " ").replace("_", " ")
        weak = word in ("key", "login", "log in", "logon", "passcodes") and not word.startswith("passcode")
        a = _AFTER.match(text, m.end())
        if not a:
            continue
        val = a.group("val")
        core = val.rstrip(".,;:")
        if not core:
            continue
        quoted = bool(a.group("open")) and a.group("open") not in "([<{"
        explicit_eq = bool(a.group("eq"))
        explicit_is = bool(a.group("is"))
        numeric_ok = word.startswith(("pin", "passcode")) and (explicit_eq or explicit_is)
        like = _credential_like(core, numeric_ok=numeric_ok)
        if weak:
            hit = like and (explicit_eq or explicit_is or quoted)
        elif explicit_eq:
            hit = len(core) >= 3 and core.lower() not in _NOT_VALUES and (like or quoted or not core.isalpha()
                                                                          or core[0].isupper() is False and len(core) >= 6)
        elif explicit_is or quoted:
            hit = like or (quoted and len(core) >= 3 and core.lower() not in _NOT_VALUES)
        else:
            hit = like
        if not hit:
            continue
        start = a.start("val")
        out.append(text[pos:start])
        out.append(MASK)
        pos = start + len(core)
    out.append(text[pos:])
    return "".join(out)


_FORMATS = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bxox[abposr]-[A-Za-z0-9\-]{10,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[A-Za-z0-9_\-]{30,}|\bya29\.[A-Za-z0-9_.\-]{20,}|\bglpat-[A-Za-z0-9_\-]{16,}"
    r"|\bhf_[A-Za-z0-9]{20,}|\b(?:rk|sk)_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}(?:\.[A-Za-z0-9_\-]*)?"
    r"|\b(?i:bearer)\s+[A-Za-z0-9._~+/\-]{16,}=*)")


def mask_secrets(text: Any) -> str:
    """`text` with every secret in it replaced by MASK: the stored-secret and key-format masker of
    logredact, the key formats the session reader already used, and a value that follows a word like
    password, passcode, pin or token. A sentence that only mentions the word ("reset my password") is
    left alone."""
    raw = str(text or "")
    if not raw:
        return raw
    try:
        from ..logredact import mask_credentials
        raw = mask_credentials(raw).replace("[secret removed]", MASK)
    except Exception:  # noqa: BLE001
        pass
    raw = _FORMATS.sub(MASK, raw)
    raw = raw.replace("[masked]", MASK)
    return _mask_contextual(raw)


# ---------------------------------------------------------------- wrappers
_REPLY_HEAD = re.compile(r"-{2,}\s*THE MESSAGE THIS REPLIES TO:[^\n]*?-{2,}[ \t]*(?:\d{1,3}\s*/\s*\d{1,3}(?=\s|$)[ \t]*)?", re.I)
_REPLY_FULL = re.compile(r"-{2,}\s*THE MESSAGE THIS REPLIES TO:.*?-{2,}\s*END OF THE REPLIED-TO MESSAGE[^\n]*?-{2,}\s*", re.I | re.S)
_REPLY_TAIL = re.compile(r"-{2,}\s*END OF THE REPLIED-TO MESSAGE[^\n]*?---\s*", re.I)
_REPLY_PARTIAL = re.compile(r"-{2,}\s*THE MESSAGE THIS REPLIES TO:[^\n]*$", re.I)
_IMAGE_BLOCK = re.compile(
    r"\[(?P<kind>photo|image|file[^,\]\n]*),\s*(?:image file:|the image itself could not be read)[\s\S]*?(?:\n\]|$)", re.I)
_IMAGE_SHOWS = re.compile(r"\[(?:WHAT THE IMAGE SHOWS|NOTE: the image could not be looked at)[\s\S]*?(?:\n\]|$)")
_DESCRIPTION_TAIL = re.compile(r"\s*automatic description\b[\s\S]*$", re.I)
_RECEIPT_LINE = re.compile(r"(?m)^[ \t]*(?:(?:Done|Failed) via [^\n]*|CONFIDENCE:[^\n]*|WRITES PERFORMED:[^\n]*|"
                           r"STATUS:[^\n]*|Nothing was sent, created, changed or deleted\.?[^\n]*)\n?")
_RECEIPT_INLINE = re.compile(
    r"\s*(?:(?:Done|Failed) via Jev agent in [\d.]+s\s*(?:\([^)]*\))?\.?|CONFIDENCE:\s*[\d.]+\.[^\n]*?(?=WRITES PERFORMED|$)|"
    r"WRITES PERFORMED:[\s\S]*?(?:Nothing was sent, created, changed or deleted\.?|$))", re.I)
_TOOL_NAME = re.compile(r"\bmcp__[A-Za-z0-9_\-]+__[A-Za-z0-9_\-]+\b|\bmcp__[A-Za-z0-9_\-]+\b")
_CODE_CALL = re.compile(r"\b(?:await\s+)?(?:page|browser|locator|frame|context|window|document|driver)\.[A-Za-z_]+\([^\n]*", re.I)
_STACK_LINE = re.compile(
    r"(?m)^[ \t]*(?:Traceback \(most recent call last\):|File \"[^\"\n]+\", line \d+.*|at\s+[\w.$<>\[\] ]+\s*\([^\n)]*:\d+(?::\d+)?\)|"
    r"[A-Za-z]*(?:Error|Exception)(?:\s*\[[^\]]*\])?:[^\n]*|Call log:[^\n]*|\s*-\s*(?:waiting|locator|navigat)[^\n]*|"
    r"\^+|[\{\}\[\]]|\s*[\w.]+\([^\n]*\)\s*;?\s*)$")
_CODE_MARKERS = re.compile(r"[{}<>]|=>|\(\)|\)\s*\.|\.\w+\(|`|\\n|\bawait\b|\bnull\b|\bundefined\b|\bTraceback\b|\bhttp[s]?://\S{40,}"
                           r"|\b[a-z]+_[a-z_]+\(|\bmcp__|\bexit code\b|\bstderr\b|\bstdout\b|\bTimeoutError\b|\b0x[0-9a-f]+\b|\b[a-z]+\.[a-z]+\s*[:(]|\b\d+\s?ms\b", re.I)
_LEAD_FAIL = re.compile(r"^\s*(?:failed|error|exception|fail|tool error|run failed)\s*[:\-–]?\s*", re.I)
_HANDLE_LEAD = re.compile(r"^(?:\s*@[A-Za-z0-9_]{3,}\b[\s,:;\-]*)+")
_FENCED = re.compile(r"```[\s\S]*?(?:```|$)")
_TRACE_LINE = re.compile(r"(?m)^[ \t]*(?:#{2,}[ \t]*(?:Ran|Page|Snapshot|Result|Error|Console)[^\n]*|-[ \t]*Page (?:URL|Title):[^\n]*|-[ \t]*(?:browser|page)_\w+:[ \t]*)\n?")
_SPACES = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")

_SCOPE_BY_SHORT: Optional[Dict[str, str]] = None


def _tool_phrase(token: str) -> str:
    """The plain phrase the scopes registry has for a tool, or empty."""
    global _SCOPE_BY_SHORT
    try:
        if _SCOPE_BY_SHORT is None:
            from . import scopes
            by: Dict[str, str] = {}
            for name, info in scopes.SCOPES.items():
                for t in info.get("tools") or []:
                    by.setdefault(str(t), name)
            _SCOPE_BY_SHORT = by
        scope = _SCOPE_BY_SHORT.get(token)
        if scope:
            from . import schedprop
            return schedprop.label(scope)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _drop_tools(text: str) -> str:
    def swap(m: "re.Match[str]") -> str:
        return _tool_phrase(m.group(0))
    return _TOOL_NAME.sub(swap, text)


def strip_wrappers(text: Any, ids: bool = True) -> str:
    """Blatbot's own plumbing out of a text: routing headers, reply headers and counters, the
    image-description wrapper (a plain "Photo" stays), run receipts, raw tool names and its own prompts."""
    raw = str(text or "")
    if not raw:
        return ""
    try:
        from .ownertext import scrub
        raw = scrub(raw, ids=ids)
    except Exception:  # noqa: BLE001
        pass
    if _REPLY_FULL.search(raw):
        after = _REPLY_FULL.sub("", raw).strip()
        raw = after if after else _REPLY_FULL.sub("", raw)
    raw = _REPLY_TAIL.sub("", raw)
    raw = _REPLY_HEAD.sub("", raw)
    raw = _REPLY_PARTIAL.sub("", raw)

    def photo(m: "re.Match[str]") -> str:
        kind = m.group("kind").lower()
        return PHOTO if kind in ("photo", "image") else "File"
    raw = _IMAGE_BLOCK.sub(photo, raw)
    raw = _IMAGE_SHOWS.sub("", raw)
    if re.search(r"\[photo,\s*image file:", raw, re.I):
        raw = re.sub(r"\[photo,\s*image file:[\s\S]*$", PHOTO, raw, flags=re.I)
    raw = _FENCED.sub("", raw)
    raw = _TRACE_LINE.sub("", raw)
    raw = _RECEIPT_LINE.sub("", raw)
    raw = _RECEIPT_INLINE.sub("", raw)
    raw = _DESCRIPTION_TAIL.sub("", raw) if re.search(r"\(a small local model", raw) else raw
    raw = _drop_tools(raw)
    raw = "\n".join(_SPACES.sub(" ", line).strip() for line in raw.split("\n"))
    return _BLANKS.sub("\n\n", raw).strip()


def clean_text(text: Any, ids: bool = True) -> str:
    """A text for the screen: wrappers out, then secrets masked. Never shortened. `ids=False` keeps
    anything that looks like an identifier (a field a page uses to find a row)."""
    return mask_secrets(strip_wrappers(text, ids=ids))


# ---------------------------------------------------------------- whole pieces
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[A-Z0-9#])")
_TERMINAL = tuple(".!?)\"'”’…:;]*`")
_TRAILING_WORDS = frozenset("a an the of to and or with for in on at by that which is are so my our your this these as from into "
                            "like about over under per than if but also not who whose where when while".split())


def sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENTENCE_END.split(text.strip()) if s.strip()]


def whole_sentences(text: Any, limit: int) -> str:
    """`text` shortened to whole sentences that fit `limit`; the first sentence is kept whole even when
    longer. Never cut mid-word, never an ellipsis."""
    t = str(text or "").strip()
    if len(t) <= limit:
        return t
    out = ""
    for s in sentences(t):
        cand = (out + " " + s).strip()
        if out and len(cand) > limit:
            break
        out = cand
        if len(out) > limit:
            break
    return out or t


def uncut(text: Any) -> str:
    """A stored text that was cut mid-sentence upstream (a title cut at 160 characters) is brought back
    to its last whole sentence; one with no whole sentence loses its unfinished last word."""
    t = str(text or "").strip()
    if len(t) < 100 or t.endswith(_TERMINAL) or t[-1:].isdigit():
        return t
    parts = sentences(t)
    if len(parts) > 1:
        return " ".join(parts[:-1])
    words = t.split()
    return " ".join(words[:-1]).rstrip(",;:-") if len(words) > 3 else t


def whole_words(text: Any, count: int = TITLE_WORDS) -> str:
    """The first `count` whole words, trimmed back off a dangling article or conjunction, with no
    ellipsis and no trailing punctuation."""
    words = str(text or "").split()
    if len(words) > count:
        words = words[:count]
        while len(words) > 2 and words[-1].lower().strip(",;:") in _TRAILING_WORDS:
            words.pop()
    out = " ".join(words).rstrip(" ,;:-–—.!?")
    return out


def _first_sentence(text: str) -> str:
    first = re.split(r"\n+", text.strip(), maxsplit=1)[0]
    parts = sentences(first)
    return parts[0] if parts else first


def clean_title(raw: Any, summary: Any = "") -> str:
    """A short title from a task's first message or a run's summary: wrappers and secrets out, the
    first sentence, at most TITLE_WORDS whole words. A title that is already short and clean is kept as
    written; a long raw first message gives way to the task's generated summary when there is one."""
    t = _HANDLE_LEAD.sub("", clean_text(raw)).strip()
    short = len(t.split()) <= TITLE_WORDS and len(t) <= 70
    summ = _HANDLE_LEAD.sub("", clean_text(summary)).strip()
    if summ.startswith("Latest: Aaron asked for something") or summ.lower().startswith("nobody asked"):
        summ = ""
    if (not t or not short) and summ:
        t = _first_sentence(summ)
    elif not t:
        return ""
    elif not short:
        t = _first_sentence(uncut(t) if len(t) >= 150 and not t.endswith(_TERMINAL) else t)
    title = whole_words(t)
    return (title[:1].upper() + title[1:]) if title else ""


def failure_line(text: Any) -> str:
    """One plain sentence for what failed. Stack traces, code, error dumps and raw tool names stay in the
    log; when nothing plain is left the line says it did not finish."""
    t = strip_wrappers(text)
    t = _CODE_CALL.sub("", t)
    t = _STACK_LINE.sub("", t)
    t = mask_secrets(t)
    t = _LEAD_FAIL.sub("", t)
    for sent in sentences(" ".join(t.split())):
        sent = _LEAD_FAIL.sub("", sent).strip()
        if 12 <= len(sent) <= 200 and not _CODE_MARKERS.search(sent) and sum(c in "()[]{}=;_/\\" for c in sent) <= 2:
            return sent if sent.endswith(_TERMINAL[:4]) else sent.rstrip(",;:") + "."
    return DID_NOT_FINISH


# ---------------------------------------------------------------- a whole read model
TITLE_KEYS = frozenset({"title", "session_title", "display_title"})
FAILURE_KEYS = frozenset({"error", "last_error", "failure_reason", "result_line", "final_status", "last_outcome", "reason"})
PROSE_KEYS = frozenset({"title", "session_title", "display_title", "summary", "note", "text", "preview", "result", "body",
                        "question", "error", "last_error", "original_message", "detail", "waiting_on", "last_note", "reason",
                        "why", "goal", "message", "prompt", "description", "answer", "reply", "headline"})
_ID_KEY = re.compile(r"(?:^|_)ids?$|^(?:lane|session|client_id|kind|state|status|surface|mode|slug|chat|channel|sender_key|workstream)$", re.I)
_SKIP_KEYS = frozenset({"id", "key", "tool", "tools", "scopes", "scope", "url", "href", "path", "token", "ticket", "cron", "tz", "timezone", "email", "phone"})


def clean_data(value: Any, key: str = "", failed: bool = False) -> Any:
    """Every string of a JSON-shaped read model cleaned by the name of its field: titles shortened to a
    clean title, failure fields to one plain sentence, summaries and notes uncut, and every other string
    stripped of wrappers and masked. Numbers, ids and non-text values pass through."""
    if isinstance(value, str):
        if not value or key in _SKIP_KEYS or _ID_KEY.search(key):
            return value
        if key in TITLE_KEYS:
            return clean_title(value) or mask_secrets(value)
        if key in FAILURE_KEYS or (failed and key == "text"):
            return failure_line(value) if value.strip() else value
        t = clean_text(value, ids=key in PROSE_KEYS)
        if key in ("summary", "note", "waiting_on", "last_note", "headline", "goal", "preview", "result"):
            t = uncut(t)
        return t
    if isinstance(value, list):
        return [clean_data(v, key, failed) for v in value]
    if isinstance(value, dict):
        bad = failed or str(value.get("kind") or value.get("state") or value.get("status") or "").lower() in ("failed", "fail")
        return {k: clean_data(v, str(k), bad) for k, v in value.items()}
    return value
