"""One cleaner for every text the console API and the owner-facing cards show.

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

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import os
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



# ---------------------------------------------------------------- raw tool output
_ID_PAREN = re.compile(r"\s*\(\s*(?:ID|id|Id)\s*[:=]\s*[^()\n]*\)")
_ID_EQ = re.compile(r"[ \t]*\b(?:ID|id)\s*=\s*[^\s,;)]+")
_ID_COLON = re.compile(r"[ \t]*\b(?:ID|id)\s*:\s*(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{6,}")
_OPAQUE = re.compile(r"(?<![\w/=.@:+-])(?=[A-Za-z0-9]*\d[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[a-z])[A-Za-z0-9]{20,}(?![\w/@-])")


def strip_tool_ids(text: str) -> str:
    """The identifiers a tool prints about its own objects ("(ID: vfq4...)", "id=...", a long
    opaque token) taken out of prose."""
    t = _ID_PAREN.sub("", text)
    t = _ID_EQ.sub("", t)
    t = _ID_COLON.sub("", t)
    return _OPAQUE.sub("", t)


_RSVP = re.compile(r"Successfully updated RSVP for ['\"“](?P<what>.+?)['\"”](?:\s*\([^)]*\))?\s+to ['\"“](?P<resp>\w+)['\"”]", re.I)
_DONE_VERB = re.compile(r"^Successfully\s+(?P<verb>\w+)\s+(?P<rest>[^\n]+)", re.I)
_RSVP_WORD = {"accepted": "Accepted", "declined": "Declined", "tentative": "Replied maybe to", "needsaction": "Left open"}
_PAST = {"updated": "Updated", "created": "Created", "deleted": "Deleted", "sent": "Sent", "added": "Added", "removed": "Removed",
         "moved": "Moved", "renamed": "Renamed", "scheduled": "Scheduled", "cancelled": "Cancelled", "canceled": "Cancelled",
         "saved": "Saved", "uploaded": "Uploaded", "shared": "Shared", "archived": "Archived", "labeled": "Labeled"}


def plain_result(text: Any) -> str:
    """A bare tool result put in plain words: "Successfully updated RSVP for 'Club: Startup Night'
    (ID: ...) to 'accepted' for <email>." becomes "Accepted Club: Startup Night."; any other
    result loses its identifiers and the trailing address. Raw tool output is not a message."""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    m = _RSVP.search(t)
    if m:
        what = m.group("what").strip()
        lead = _RSVP_WORD.get(m.group("resp").lower(), "Answered")
        return f"{lead} {what}."
    m = _DONE_VERB.match(t)
    if m:
        verb = _PAST.get(m.group("verb").lower(), m.group("verb").capitalize())
        rest = strip_tool_ids(m.group("rest"))
        rest = re.sub(r"\s+for\s+\S+@\S+?(?=[.,;]?(?:\s|$))", "", rest).strip(" .")
        return f"{verb} {rest}." if rest else f"{verb}."
    return strip_tool_ids(t)


_WRITES_BLOCK = re.compile(r"(?:Done via [^\n]*\n)?WRITES PERFORMED:[ \t]*(?:[A-Za-z_]\w*)\((?:[^\n]*)\)[ \t]*\n"
                           r"(?:[ \t]*-[ \t]*[A-Za-z_]\w*:[ \t]*\n)?(?P<out>[\s\S]*?)(?:\n?[ \t]*STATUS:[^\n]*|\Z)")


def plain_write_result(text: Any) -> str:
    """A confirmed call's receipt ("WRITES PERFORMED: tool({...}) - tool: <its output> STATUS: OK") as one
    plain sentence of what was done."""
    raw = str(text or "")
    m = _WRITES_BLOCK.search(raw)
    if not m:
        return raw
    out = m.group("out").strip()
    line = plain_result(out)
    if not line or len(line) > 160 or _CODE_MARKERS.search(line):
        line = "Done."
    return (raw[:m.start()] + line + raw[m.end():]).strip()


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


_ATTACH_BLOCK = re.compile(r"\[Attachments? received[^\]\n]*\][ \t]*(?:\n[ \t]*-[ \t]*[^\n]*)*", re.I)
_ATTACH_CUT = re.compile(r"\[Attachments?\s+received[^\]]*$", re.I)
_ATTACH_LINE = re.compile(r"-[ \t]*(?P<path>[^\n]*?)[ \t]*\((?P<mime>[\w.+-]+/[\w.+-]+)\)[ \t]*$")


def photo_ref(path: str) -> str:
    """The opaque handle of a stored photo: a short hash of its file name, so no name or id shows."""
    import hashlib
    return "ph-" + hashlib.sha1(os.path.basename(str(path)).encode("utf-8")).hexdigest()[:12]


def _attachments(m: "re.Match[str]") -> str:
    marks: List[str] = []
    for line in m.group(0).split("\n")[1:]:
        a = _ATTACH_LINE.match(line.strip())
        if not a:
            marks.append("[attachment]")
        elif a.group("mime").lower().startswith("image/"):
            marks.append(f"[photo {photo_ref(a.group('path'))}]")
        else:
            marks.append("[attachment]")
    return " ".join(marks) or "[attachment]"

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


def strip_wrappers(text: Any, ids: bool = True, code: bool = False) -> str:
    """Blatbot's own plumbing out of a text: routing headers, reply headers and counters, the
    image-description wrapper (a plain "Photo" stays), run receipts, raw tool names and its own prompts.
    Fenced code is removed (a title, a failure line) unless `code` keeps it (a message's own body, where the
    console draws it as a code block, or as a JSON mark when it is machine output)."""
    raw = str(text or "")
    if not raw:
        return ""
    raw = _ATTACH_BLOCK.sub(_attachments, raw)   # before the id scrub, which would mangle the file's name
    raw = _ATTACH_CUT.sub("[attachment]", raw)    # a title or preview cut inside the block
    try:
        from .ownertext import scrub
        raw = scrub(raw, ids=ids)
    except Exception:  # noqa: BLE001
        pass
    if ids:
        raw = strip_tool_ids(raw)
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
    if not code:
        raw = _FENCED.sub("", raw)
    raw = _TRACE_LINE.sub("", raw)
    raw = plain_write_result(raw)
    raw = re.sub(r"(?m)^[ \t]*Successfully\s+\w+[^\n]*$", lambda m: plain_result(m.group(0)), raw)
    raw = _RECEIPT_LINE.sub("", raw)
    raw = _RECEIPT_INLINE.sub("", raw)
    raw = _DESCRIPTION_TAIL.sub("", raw) if re.search(r"\(a small local model", raw) else raw
    raw = _drop_tools(raw)
    if code:
        from .ownertext import tidy_lines
        raw = tidy_lines(raw)
    else:
        raw = "\n".join(_SPACES.sub(" ", line).strip() for line in raw.split("\n"))
    return _BLANKS.sub("\n\n", raw).strip()


def clean_text(text: Any, ids: bool = True, code: bool = False) -> str:
    """A text for the screen: wrappers out, then secrets masked. Never shortened. `ids=False` keeps
    anything that looks like an identifier (a field a page uses to find a row); `code=True` keeps fenced
    code (a message body)."""
    return mask_secrets(strip_wrappers(text, ids=ids, code=code))


# ---------------------------------------------------------------- whole pieces
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[A-Z0-9#])")
_TERMINAL = tuple(".!?)\"'”’…:;]*`")
_TRAILING_WORDS = frozenset("a an the of to and or with for in on at by that which is are so my our your this these as from into "
                            "like about over under per than if but also not who whose where when while".split())


def sentences(text: str) -> List[str]:
    from .ownertext import split_outside_quotes
    return [s.strip() for s in split_outside_quotes(_SENTENCE_END, text.strip()) if s.strip()]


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
    only_attachments = bool(re.match(r"\s*\[Attachments?\s+received", str(raw or ""), re.I))
    raw = re.sub(r"\[Attachments?\s+received.*$", "", str(raw or ""), flags=re.I | re.S)   # a title is the head of the message: the attachments listing after it never is
    t = _HANDLE_LEAD.sub("", re.sub(r"\[(?:photo[^\]]*|attachment)\]", "", clean_text(raw))).strip()
    short = len(t.split()) <= TITLE_WORDS and len(t) <= 70
    summ = _HANDLE_LEAD.sub("", clean_text(summary)).strip()
    if summ.startswith(f"Latest: {_OWNER_FIRST} asked for something") or summ.lower().startswith("nobody asked"):
        summ = ""
    if (not t or not short) and summ:
        t = _first_sentence(summ)
    elif not t:
        return PHOTO if only_attachments else ""
    elif not short:
        t = _first_sentence(uncut(t) if len(t) >= 150 and not t.endswith(_TERMINAL) else t)
    title = whole_words(t)
    if _PROFANE.search(title):
        return ""       # a name never carries the person's profanity; the session is "Task" until it is named
    if not title and only_attachments:
        return PHOTO
    return (title[:1].upper() + title[1:]) if title else ""


_FIRST_PERSON_REFUSAL = re.compile(r"\b(?:can'?t|cannot|can not|couldn'?t|could not|unable to|won'?t be able)\b", re.I)
_PROFANE = re.compile(r"\b(?:fuck\w*|shit\w*|bitch\w*|asshole\w*|dick\w*|cunt\w*|nigg\w*|fag\w*|retard\w*|bastard\w*|damn\w*|crap\w*|piss\w*)\b", re.I)
_RAW_SHAPE = re.compile(r"^(?:fatal|error|warning|hint|remote|npm ERR!|ERR!)\b|\bplease make sure\b|\bsee (?:the )?(?:above|log)\b", re.I)


_RAW_FAILURES = (
    (re.compile(r"usage limit|hit (?:your|a|the) (?:\w+ )?limit|credit balance|out of (?:usage|credits)|quota|rate[ _-]?limit|429|too many requests", re.I),
     "The usage limit was reached."),
    (re.compile(r"correct access rights|could not read from remote repository|repository not found|permission denied \(publickey\)|"
                r"not a git repository|could not clone|remote: (?:repository|invalid)|fatal: (?:unable to access|repository)", re.I),
     "Could not open that repository."),
    (re.compile(r"merge conflict|automatic merge failed|CONFLICT \(", re.I), "The change conflicted with newer work."),
    (re.compile(r"timed? ?out|timeout|deadline exceeded|ETIMEDOUT|took too long", re.I), "It took too long and was stopped."),
    (re.compile(r"connection (?:refused|reset|closed|aborted|error)|ECONN\w+|ENOTFOUND|could not resolve host|name or service not known|"
                r"network is unreachable|temporary failure in name resolution|SSL\w*(?: error)?|certificate", re.I),
     "The connection dropped."),
    (re.compile(r"\b(?:HTTP[ /\d.]*|status(?: code)?:?\s*|error\s*)?(?:401|403)\b|unauthori[sz]ed|forbidden|authentication failed|"
                r"invalid (?:api[ _-]?)?(?:key|token|credentials)|not authenticated|access denied|permission denied", re.I),
     "The service refused the sign-in."),
    (re.compile(r"\b(?:HTTP[ /\d.]*|status(?: code)?:?\s*|error\s*)?404\b|not found|does not exist|no such (?:file|directory|object)", re.I),
     "What was asked for could not be found."),
    (re.compile(r"\b(?:HTTP[ /\d.]*|status(?: code)?:?\s*|error\s*)?5\d\d\b|internal server error|bad gateway|service unavailable|overloaded", re.I),
     "The service had a problem on its side."),
    (re.compile(r"\b(?:HTTP[ /\d.]*|status(?: code)?:?\s*|error\s*)?4\d\d\b|bad request|invalid (?:request|argument|parameter)|validation error", re.I),
     "The service did not accept the request."),
    (re.compile(r"command not found|exit(?:ed with)? (?:code|status) \d+|non-zero exit|segmentation fault|errno|traceback|"
                r"no space left|out of memory|killed", re.I),
     DID_NOT_FINISH),
)


def raw_failure(text: str) -> str:
    """The plain sentence for a known raw failure shape (git, HTTP status, timeouts, the usage limit), or empty."""
    for pattern, sentence in _RAW_FAILURES:
        if pattern.search(text):
            return sentence
    return ""


def failure_line(text: Any) -> str:
    """One plain sentence for what failed, in Blatbot's own words. A known raw shape (git, an HTTP status, a
    timeout, the usage limit) is mapped to its sentence; stack traces, code, error dumps and raw tool names
    stay in the log, and when nothing plain is left the line says it did not finish. Raw text never shows."""
    t = strip_wrappers(text)
    known = raw_failure(t)
    if known:
        return known
    t = _CODE_CALL.sub("", t)
    t = _STACK_LINE.sub("", t)
    t = mask_secrets(t)
    t = _LEAD_FAIL.sub("", t)
    for sent in sentences(" ".join(t.split())):
        sent = _LEAD_FAIL.sub("", sent).strip()
        # A sentence quoting his words is as long as they are: whole, never dropped for its length.
        if 12 <= len(re.sub(r"“[^“”]*”", "“”", sent)) <= 110 and not _CODE_MARKERS.search(sent) and not _RAW_SHAPE.search(sent) and \
                not _FIRST_PERSON_REFUSAL.search(sent) and not _PROFANE.search(sent) and \
                sum(c in "()[]{}=;_/\\" for c in sent) <= 2:
            return sent if sent.endswith(_TERMINAL[:4]) else sent.rstrip(",;:") + "."
    return DID_NOT_FINISH


_FAILED_LEAD = re.compile(r"^\s*(?:[\w#&' -]{1,48}\s)?(?:failed|FAILED)\b\s*[:\-.]|^\s*(?:could not|couldn't|unable to)\b[^.\n]{0,80}:\s*\S", re.I)
_RAW_TRACE = re.compile(r"\b(?:ERROR|fatal|Traceback|npm ERR!|exit code \d+)\b|\btmux\b|\bplease make sure\b|\bremote:", re.I)


def is_raw_failure(text: Any) -> bool:
    """A message that is a run's failure told in its raw words ("Dev work failed: could not clone x: ERROR:
    Repository not found ... (tmux ...)"): it opens with a failure and carries a tool's own error text. The
    console draws it as failure_line(text) with the raw words behind a click. Plain, short sentences that merely
    mention a failure are not raw and stay as written."""
    raw = strip_wrappers(text)
    return bool(_FAILED_LEAD.search(raw) and (_RAW_TRACE.search(raw) or raw_failure(raw)) and len(raw) > 60)


_RESTART = re.compile(r"^\s*Interrupted by a restart\b", re.I)


def failure_event_line(text: Any) -> str:
    """The one plain sentence for a ledger entry of a failed run: the run's own result after " -> ", never the
    words the person typed; a run a restart cut off says so."""
    raw = str(text or "")
    if _RESTART.match(raw):
        return "A restart stopped it."
    if " -> " in raw:
        raw = raw.split(" -> ", 1)[1]
    return failure_line(raw)


# ---------------------------------------------------------------- a whole read model
TITLE_KEYS = frozenset({"title", "session_title", "display_title"})
FAILURE_KEYS = frozenset({"error", "last_error", "failure_reason", "result_line", "final_status", "last_outcome", "reason"})
PROSE_KEYS = frozenset({"title", "session_title", "display_title", "summary", "note", "text", "preview", "result", "body",
                        "question", "error", "last_error", "original_message", "detail", "waiting_on", "last_note", "reason",
                        "why", "goal", "message", "prompt", "description", "answer", "reply", "headline"})
BODY_KEYS = frozenset({"text", "body", "preview", "result", "reply", "answer", "message"})   # fenced code in these is kept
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
        t = clean_text(value, ids=key in PROSE_KEYS, code=key in BODY_KEYS)
        if key in ("summary", "note", "waiting_on", "last_note", "headline", "goal", "preview", "result"):
            t = uncut(t)
        return t
    if isinstance(value, list):
        return [clean_data(v, key, failed) for v in value]
    if isinstance(value, dict):
        bad = failed or str(value.get("kind") or value.get("state") or value.get("status") or "").lower() in ("failed", "fail")
        return {k: clean_data(v, str(k), bad) for k, v in value.items()}
    return value
