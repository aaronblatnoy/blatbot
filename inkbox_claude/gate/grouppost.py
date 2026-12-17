"""What Blatbot may post to a group about someone's request (the owner's rule, 2026-12-10, after a
run's closing notes landed in a team group chat).

A group reply is deliberate (send_message by the run, never a run's closing text), goes to the
person who asked, says what was done or what happens next in one to three short lines, and
carries nothing about how Blatbot works. `check` lists what is wrong with a draft; `ensure`
rewrites a failing draft once and re-checks it.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import logging
import re
from typing import Any, List, Optional, Tuple

from . import blob

logger = logging.getLogger(__name__)

MAX_LINES = 3
MAX_LINE_CHARS = 200
MAX_TOTAL_CHARS = 420

_INTERNAL = re.compile(
    r"\b(internal error|errors?|retr(?:y|ied|ies)|declined|denied|was held|held for|blocked|"
    r"timed out|time-?out|couldn.?t verify|could not verify|unable to verify|verify(?:ing)? whether|"
    r"didn.?t land|did not land|duplicate risk|tool call|the run|my run|this run|sub-?agent|"
    r"(?:task|request|record|ticket|run)\s*#?\s*\d+|#\d+|I.?ve stopped|I have stopped|where things stand|"
    r"here.?s where|not logged|logged in the crm|outbox|permission hook)\b", re.I)
_PROCEED = re.compile(
    r"(tell me how you want|how (?:do|would|should) (?:you|I) [^.?!]{0,30}proceed|how to proceed|"
    r"let me know how you.d like me to|what would you like me to do|do you want me to (?:re-?post|retry|try)|"
    r"which (?:option|of these) (?:do you|would you)|re-?post .*\?)", re.I)
_OTHERS_WILL = re.compile(
    rf"(\bwho (?:already )?said (?:they|he|she)\b|\b(?:{_OWNER_FIRST}|[A-Z][a-z]+(?: and [A-Z][a-z]+)?) "
    r"(?:will|won.?t|will not|is taking|are taking|is going to|are going to|already said|has said|is handling)\b)")
_SAFE_SUBJECT = {"I", "It", "This", "That", "We", "They", "He", "She", "You", "There", "Nothing", "Blatbot"}


def _lines(text: str) -> List[str]:
    return [ln.strip() for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip()]


def check(text: str, asker: str = "") -> List[str]:
    """What is wrong with `text` as a group reply (empty list: it may go)."""
    body = str(text or "").strip()
    problems: List[str] = []
    if not body:
        return ["empty"]
    lines = _lines(body)
    if len(lines) > MAX_LINES or any(len(ln) > MAX_LINE_CHARS for ln in lines) or len(body) > MAX_TOTAL_CHARS:
        problems.append("too long: one to three short lines")
    if blob.is_blob(body):
        problems.append(BLOB)
    if _INTERNAL.search(body):
        problems.append("internal mechanics (errors, retries, held or declined calls, numbers, \"I've stopped\")")
    if _PROCEED.search(body):
        problems.append("asks the group how Blatbot should proceed")
    m = _OTHERS_WILL.search(body)
    if m and m.group(0).split()[0] not in _SAFE_SUBJECT:
        problems.append(f"says what {_OWNER_FIRST} or a teammate will or will not do")
    first = (asker or "").split()[0].lower() if (asker or "").strip() else ""
    if first and first not in body.lower():
        problems.append("not addressed to the person who asked")
    return problems


REWRITE_SYSTEM = (
    "You rewrite a message that Blatbot (an assistant) is about to post in a group chat, to the person who "
    "asked for something. Rules: address the person by first name; say what was done or what happens next in "
    f"one to three short lines, plain words: each line one sentence, two at most, under {MAX_LINE_CHARS} "
    f"characters, with an empty line between lines, and under {MAX_TOTAL_CHARS} characters in all; no errors, "
    "retries, declined or held steps, doubts about checks, "
    "run, task or record numbers, no \"I've stopped\", no \"where things stand\"; no question about how "
    f"Blatbot should proceed; nothing about what {_OWNER_FIRST} or any teammate will or will not do. Use only facts "
    "already in the draft. Reply with the message only."
)
REWRITES = 2
BLOB = "a blob of text"


def laid_out(text: str, asker: str = "") -> str:
    """`text` with only its layout changed, when that alone makes it pass; otherwise "".

    The block-of-text check reads lines that follow each other as one paragraph, so three short lines in a
    row count as a block. Each line as its own paragraph, or the block reshaped by rule (blob.restructure),
    changes no word of it."""
    if check(text, asker) != [BLOB]:
        return ""
    for shaped in ("\n\n".join(_lines(text)), blob.restructure(text)):
        if shaped and not check(shaped, asker):
            return shaped
    return ""


async def ensure(text: str, asker: str = "", *, model: Any = None) -> Tuple[bool, str]:
    """(may go, the text). A draft whose only fault is its layout is laid out by rule. Any other failing
    draft is rewritten by the model, which is told what is wrong, at most REWRITES times; each rewrite
    gets the same layout fix before it is given up on."""
    if not check(text, asker):
        return True, text
    shaped = laid_out(text, asker)
    if shaped:
        return True, shaped
    ask = model
    if ask is None:
        from .prepare import ask_model as ask
    draft = text
    for _attempt in range(REWRITES):
        wrong = "\n".join(f"- {p}" for p in check(draft, asker))
        try:
            out = "\n".join(ln.strip() for ln in str(await ask(
                REWRITE_SYSTEM, f"Person who asked: {asker or 'unknown'}\n\nWhat is wrong with the draft:\n{wrong}"
                                f"\n\nDraft:\n{draft}") or "").splitlines() if ln.strip())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[grouppost] rewrite failed (%s); not sent", type(exc).__name__)
            return False, draft
        if not out:
            continue
        if not check(out, asker):
            return True, out
        shaped = laid_out(out, asker)
        if shaped:
            return True, shaped
        draft = out
    logger.warning("[grouppost] the rewrite still fails: %s", "; ".join(check(draft, asker)))
    return False, draft


def is_group_target(target: str, meta: Optional[dict]) -> bool:
    meta = meta or {}
    if meta.get("conversation_kind") == "group" or meta.get("group_title"):
        return True
    t = str(target or "")
    return t.startswith("tg:-") or t.startswith("telegram:-")
