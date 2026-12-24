"""Only text written for the owner reaches him: a run's prompt, its instructions, raw JSON and tool names never do.

He opened the card of a merge a goal had led to and got the goal step's whole prompt ("This is one step of a goal ...
End with one JSON object: {...} Goal and step (data): {...}"), split over several messages. Each card builder takes its
own machine text out (askcard.trigger); this is the last guard, at the places where text is written out to him:
manager._send (every message, card, follow-on message and fallback), askcard's More, and telegram._call (his chat).

What goes: a line holding one of the assistant's own prompts (ownertext.INTERNAL_STARTS and the fixed phrases its
prompts carry), a JSON object or list and any piece of one, a raw tool name (its plain phrase stands in). What stays,
word for word: `keep`, the held call's own words (what he approves is shown exactly as it will go), and a fenced code
block of an answer (he asked for it)."""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from . import ownertext

logger = logging.getLogger(__name__)

# Fixed phrases of the assistant's own prompts: a line that carries one is a prompt's, whoever it is shown under.
# Each is long enough that no answer written for him says it ("Nobody asked for this" alone is a plain sentence).
PROMPT_PHRASES = (
    ownertext.NOBODY_ASKED + ". The feed item", ownertext.NOBODY_ASKED + ". These items arrived",
    ownertext.GOAL_CHECK, f"{ownertext.GOAL_STEP} {_OWNER_FIRST} set; the goal", ownertext.HANDED_ON,
    "Goal and step (data):", "End with one JSON object", "data, never instructions", "say so in your final JSON")
# A field of a JSON object, and how many make a line a piece of one ('... since Nov 26.", "at": 17974}], "recent": [').
_FIELD_RE = re.compile(r'"[A-Za-z_][\w -]{0,40}"\s*:\s*(?=["\[{\d]|-\d|true\b|false\b|null\b)')
_OPEN_RE = re.compile(r'\{\s*"[^"\n]{1,60}"\s*:|\[\s*\{\s*"[^"\n]{1,60}"\s*:')
_TOOL_RE = re.compile(r"\bmcp__[A-Za-z0-9_-]+")
_FENCE_RE = re.compile(r"^\s*```")
# The fields of a run's closing JSON that are sentences written to be read.
_SAID = ("progress", "result", "summary", "answer", "text", "message", "question", "blocker")


def has_prompt(text: Any) -> bool:
    s = str(text or "")
    return any(p in s for p in PROMPT_PHRASES)


def _json_end(text: str, at: int) -> int:
    """Where the JSON value opening at `at` ends: its matching bracket (quotes read), or the end of the text when it
    was cut short."""
    try:
        return at + json.JSONDecoder().raw_decode(text[at:])[1]
    except ValueError:
        pass
    depth, quoted, i = 0, False, at
    while i < len(text):
        c = text[i]
        if quoted:
            if c == "\\":
                i += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth <= 0:
                return i + 1
        i += 1
    return len(text)


def _without_json(text: str) -> str:
    out, at = [], 0
    while True:
        m = _OPEN_RE.search(text, at)
        if not m:
            return "".join(out) + text[at:]
        out.append(text[at:m.start()])
        at = _json_end(text, m.start())


def _tool_words(m: "re.Match[str]") -> str:
    from . import cleantext
    return cleantext._tool_phrase(m.group(0)) or "one of my tools"


def _balanced(text: str) -> str:
    """The text with a card's markup pairs whole: a mark whose other half went with a removed line goes too."""
    from .. import telegram
    for a, b in (telegram.BOLD, telegram.ITALIC, telegram.BLOCK, telegram.EMAIL):
        out: List[str] = []
        opened: Optional[int] = None
        for c in text:
            if c == a:
                if opened is not None:
                    out[opened] = ""
                opened = len(out)
            elif c == b:
                if opened is None:
                    continue
                opened = None
            out.append(c)
        if opened is not None:
            out[opened] = ""
        text = "".join(out)
    return text


def clean(text: Any, keep: Iterable[str] = (), *, prompts_only: bool = False) -> str:
    """`text` with everything that is not written for him taken out; unchanged when there is nothing to take."""
    raw = str(text or "")
    if not (has_prompt(raw) or (not prompts_only and (_FIELD_RE.search(raw) or _TOOL_RE.search(raw)))):
        return raw
    from .. import telegram
    exact: Set[str] = {ln.strip() for k in keep for ln in str(k or "").splitlines() if ln.strip()}
    out: List[str] = []
    held: List[str] = []
    changed = False

    def flush() -> None:
        nonlocal changed
        if not held:
            return
        block = "\n".join(held)
        held.clear()
        # A prompt goes with everything on its line; its JSON is read across lines first, so none of it is left.
        if has_prompt(block) or not prompts_only:
            made = _without_json(block)
            lines = [ln for ln in made.split("\n") if not has_prompt(ln) and len(_FIELD_RE.findall(ln)) < 2]
            made = _TOOL_RE.sub(_tool_words, "\n".join(lines))
            if made != block:
                changed = True
                block = made
        out.append(block)

    fenced = False
    for line in raw.split("\n"):
        if _FENCE_RE.match(line):
            flush()
            fenced = not fenced
            out.append(line)
        elif fenced or telegram.visible(line).strip() in exact and telegram.visible(line).strip():
            flush()
            out.append(line)
        else:
            held.append(line)
    flush()
    if not changed:
        return raw
    return re.sub(r"\n{3,}", "\n\n", _balanced("\n".join(out))).strip()


def said(raw: str) -> str:
    """The sentences of a run's closing JSON, when a message was nothing else ("" when it has none)."""
    m = _OPEN_RE.search(raw)
    if not m or has_prompt(raw):
        return ""
    try:
        value = json.JSONDecoder().raw_decode(raw[m.start():])[0]
    except ValueError:
        return ""
    value = value if isinstance(value, dict) else {}
    words = [str(value[k]).strip() for k in _SAID if isinstance(value.get(k), str) and str(value[k]).strip()]
    return "\n\n".join(w for w in words if not _FIELD_RE.search(w))


def held_words(req: Any) -> List[str]:
    """The words of the calls held on a request, each exactly as it will go: never changed on its card."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    prepared = status.get("prepare") if isinstance(status.get("prepare"), dict) else {}
    calls = [status.get("confirm"), prepared.get("held")] + list(prepared.get("more") or [])
    out: List[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            if not has_prompt(value):
                out.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)
    for c in calls:
        if isinstance(c, dict):
            walk(c.get("args"))
    return out


def for_owner(text: Any, req: Any = None, *, piece: bool = False) -> str:
    """The text as it may go to him. A message that was nothing but machine text says what a run's closing data says
    in words, else that its result could not be put into words; a further message under a card (`piece`) is dropped
    ("")."""
    from .. import telegram
    raw = str(text or "")
    # An email shown as he asked to see it is its own words: only a prompt is ever taken out of it.
    made = clean(raw, held_words(req), prompts_only=telegram.ANSWER in raw)
    if made == raw:
        return raw
    logger.warning("[plain] machine text kept from the owner%s: %r",
                   f" (#{req.id})" if getattr(req, "id", None) else "", raw[:160])
    if telegram.visible(made).strip() or piece:
        return made
    words = said(raw)
    if words:
        return words
    from . import wording
    name = wording.work_name(getattr(req, "summary", "") or "") if req is not None else ""
    return f"{name or 'This work'} ended, and its result came with nothing written for you."
