"""When Blatbot is missing something only Aaron can give, the message IS the question.

Aaron, 2026-12-10, on a Telegram message that read "I can't draft the reply to Tyler without knowing who's
actually recording tomorrow, that's a fact only Aaron has, and his answer ("see my iMessages") didn't resolve
it. I've already asked twice without getting a usable answer, so I'll stop here rather than guess ...": "i don't
like the wording of i can't do x, it would be better if it j asked me for the thing".

The rule (RULE, handed to every run with replystyle.RULE):

* What is missing from him (a fact, a choice, a file, a permission) is asked for in one short line, in the
  existing question format: the chat or subject in bold, then the question. Answer buttons when the options are
  knowable (ask_aaron options). Never "I can't ... without ...", "I'm unable to", "I don't have", "I won't",
  "I'll stop here", or an account of what was tried.
* Spoken to him as "you", never about him as "Aaron" / "his".
* No blame and no bookkeeping: never that his answer "didn't resolve it", never "asked twice". An answer that
  did not settle it is asked again in fewer words or with choices; past the ask limit the question stays open as
  a card and nothing more is said.
* A real limit (a tool it lacks, a refusal) is a request for the one thing he can do ("Connect LinkedIn to let
  me read those"). With nothing he can do: one plain line of what happened.

Code holds the line at the one place every owner-bound run message passes (manager.send):
found() detects the wording; the run that wrote it is sent back to rewrite it (refusal(), from send_message and
ask_aaron), and a message that gets through anyway (the run's closing text) is rewritten into the ask by
ensure(), a one-shot model turn that is held to the same detector. Nothing is ever stripped silently.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

RULE = (
    "WHEN YOU NEED SOMETHING FROM HIM. If you are missing something only he can give (a fact, a choice, a file, "
    "a permission), the message is the question: one short line asking for exactly that, with the chat or "
    "subject in bold first, e.g. <b>Judea and Samaria Podcast.</b> Who is recording tomorrow? Use ask_aaron, "
    "with options when the answers are knowable. Never write \"I can't ... without ...\", \"I'm unable to\", "
    "\"I don't have\", \"I won't\", \"I'll stop here\", or an account of what you tried. Speak to him as "
    "\"you\", never about him as \"Aaron\" or \"his\". Never tell him his answer did not resolve it or that you "
    "asked before; if his answer did not settle it, ask again in fewer words or with choices. A real limit (a "
    "tool you lack, a refusal) is a request for the one thing he can do (\"Connect LinkedIn to let me read "
    "those\"); with nothing he can do, one plain line of what happened.\n"
)

# Detected wording, each with the short reason a run is told.
_APOS = r"['’]"
_PATTERNS = (
    ("inability", re.compile(
        rf"\bI(?:\s+(?:can{_APOS}?t|cannot|can\s+not)\b|(?:{_APOS}m|\s+am)\s+(?:not\s+able|unable)\b"
        rf"|\s+(?:won{_APOS}?t|will\s+not)\b|\s+(?:don{_APOS}?t|do\s+not)\s+have\b)", re.I)),
    ("stopping", re.compile(rf"\bI{_APOS}ll\s+stop\s+(?:here|now)\b|\bstopping\s+here\b|\bI\s+will\s+stop\b"
                            rf"|\bwithout\s+guessing\b|\brather\s+than\s+guess", re.I)),
    ("bookkeeping", re.compile(
        rf"\b(?:already\s+asked|asked\s+(?:you\s+)?(?:twice|two\s+times|\d+\s+times|again)\b"
        rf"|(?:your|his)\s+(?:answer|reply|response)\b[^.!?\n]{{0,40}}\b(?:didn{_APOS}t|did\s+not|doesn{_APOS}t|"
        rf"does\s+not|wasn{_APOS}t|was\s+not)\s+(?:resolve|answer|help|settle|work|clear|usable))", re.I)),
    ("third person", re.compile(rf"\bAaron(?:{_APOS}s)?\b|\b(?:his|him)\s+(?:answer|reply|response|iMessages?|"
                                rf"messages|texts|inbox|calendar)\b|\bonly\s+he\b|\bonly\s+he\s+(?:has|knows)\b", re.I)),
)
_QUOTE_RE = re.compile(r"<\s*blockquote\s*>.*?<\s*/\s*blockquote\s*>", re.I | re.S)
_TAG_RE = re.compile(r"</?\s*(?:b|strong|i|em|blockquote)\s*>", re.I)

MAX_REFUSALS = 2        # a run is sent back this many times; after that the code rewrites it itself
_REFUSED: Dict[int, int] = {}


def found(text: str) -> List[str]:
    """The kinds of wording in a message to Aaron that the rule forbids (empty when it is clean).
    Words inside a quoted blockquote are other people's and are not read."""
    body = _QUOTE_RE.sub(" ", str(text or ""))
    return [kind for kind, rx in _PATTERNS if rx.search(body)]


def refusal(kinds: List[str]) -> str:
    """What a run is told when its message to Aaron is sent back."""
    return (
        "Not sent. This message says what you cannot do or talks about him in the third person ("
        + ", ".join(kinds) + "). Aaron wants to be asked for the thing instead. If you are missing something "
        "only he can give, call ask_aaron with one short line asking for exactly that (give options when the "
        "answers are knowable) and stop. If it is a real limit, write the one thing he can do as a request "
        "(\"Connect LinkedIn to let me read those\"). If there is nothing he can do, one plain line of what "
        "happened. Say \"you\", never \"Aaron\" or \"his\"; never say his answer did not resolve it or that you "
        "asked before; never \"I'll stop here\"."
    )


def sent_back(request_id: Optional[int]) -> bool:
    """True while this run may still be sent back to rewrite (counts the call)."""
    if request_id is None:
        return False
    n = _REFUSED.get(int(request_id), 0)
    if n >= MAX_REFUSALS:
        return False
    if len(_REFUSED) > 500:
        _REFUSED.clear()
    _REFUSED[int(request_id)] = n + 1
    return True


_SUBJECT_RES = (
    re.compile(r"\bReply to (.{1,40}?) on iMessage\b", re.I),
    re.compile(r"\bdraft(?:ing)? a reply (?:from my \w+ )?to (.{1,60}?)(?: \(chat\b|[.,]|$)", re.I),
)


def subject_of(context: str) -> str:
    """The chat or person a request was about, when its words name one ("" when not)."""
    for rx in _SUBJECT_RES:
        m = rx.search(str(context or ""))
        if m:
            return m.group(1).strip()
    return ""


REWRITE_SYSTEM = (
    "You rewrite one message that Blatbot (an assistant) was about to send to its owner, Aaron. Speak to him as "
    "\"you\". The draft says what the assistant cannot do or talks about him in the third person. Rewrite it by "
    "this rule only:\n"
    "- If something is missing that only he can give (a fact, a choice, a file, a permission), the message is "
    "one short question asking for exactly that. Start with the chat or subject in bold, <b>Name.</b>, when the "
    "context names one, then the question, e.g. <b>Judea and Samaria Podcast.</b> Who is recording tomorrow?\n"
    "- If it is a limit he can fix, one short request for the one thing he can do (e.g. Connect LinkedIn to let "
    "me read those).\n"
    "- If there is nothing he can do, one plain line of what happened, with no apology and no blame.\n"
    "Never use: I can't, I cannot, I'm unable, I'm not able, I won't, I don't have, I'll stop here, rather than "
    "guess; never mention that you asked before, that his answer did not help, or what you tried; never write "
    "the name Aaron or his/him. Keep names, dates and facts exactly as in the draft; invent nothing. One line, "
    "at most 140 characters, the only tag allowed is <b>. Reply with the message text only."
)


async def _model(system: str, prompt: str) -> str:
    from .prepare import ask_model
    return await ask_model(system, prompt)


async def rewrite(text: str, context: str = "", *, model: Any = None) -> str:
    """The message rewritten into the ask, held to found(); the original text if no clean rewrite
    comes back (the failure is logged, never hidden)."""
    ask = model or _model
    subject = subject_of(context)
    prompt = ("Draft to rewrite:\n" + str(text or "").strip()
              + ("\n\nWhat he had asked for (context):\n" + " ".join(str(context).split())[:600] if context else "")
              + ("\n\nThe chat or subject it is about: " + subject if subject else ""))
    last = ""
    for attempt in range(2):
        try:
            out = " ".join(str(await ask(REWRITE_SYSTEM, prompt + (
                "" if not last else "\n\nYour last try still broke the rule: " + last)) or "").split())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[askwords] rewrite failed (%s); the message goes as written", type(exc).__name__)
            return text
        out = out.strip().strip('"')
        if out and not found(out):
            return out
        last = out
    logger.warning("[askwords] no clean rewrite after two tries; the message goes as written")
    return text


async def ensure(text: str, context: str = "", *, model: Any = None) -> str:
    """A message to Aaron as it may go out: unchanged when clean, else rewritten into the ask."""
    kinds = found(text)
    if not kinds:
        return text
    logger.info("[askwords] rewriting a message to the owner (%s)", ", ".join(kinds))
    return await rewrite(text, context, model=model)
