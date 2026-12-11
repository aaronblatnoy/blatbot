"""A teammate's build request ("do the above", a spec, "send me a demo when it's ready") is a
build request, not a note to file (Aaron, 2026-12-10). For anyone but Aaron, Blatbot asks him
one question naming who asked and what, with buttons for the real choices, and does what he
picks; it never silently chooses the smaller action (a CRM task)."""
from __future__ import annotations

import re
from typing import List

_DO = re.compile(r"\b(do|build|make|implement|ship|add|create)\s+(the\s+)?(above|following|these|this|those|"
                 r"texts?|spec|specs|list|tab|page|feature)\b|\bdo\s+th(?:e|ee)\s+above\b|\bdo\s+the\s+above\b", re.I)
_DEMO = re.compile(r"\b(send|show|give)\s+me\s+(a\s+)?(demo|preview|build|version)\b|\bwhen\s+it.?s\s+ready\b", re.I)

OPTIONS: List[str] = ["Start the build", "Log it as a task", "Leave it"]


def is_build_request(message: str, from_owner: bool = False) -> bool:
    """True when someone other than Aaron is asking for something to be built."""
    if from_owner:
        return False
    text = " ".join(str(message or "").split())
    if not text:
        return False
    asks = bool(_DO.search(text)) or bool(_DEMO.search(text))
    return asks


def question(who: str, message: str) -> str:
    """The one question for Aaron: who asked, what, and the choice."""
    first = (who or "Someone").split()[0]
    said = " ".join(str(message or "").split())
    ask = re.search(r"(do\s+th\w+\s+above[^.!?]*|send me a demo[^.!?]*)", said, re.I)
    what = (ask.group(1).strip() if ask else said[:80]).rstrip(".")
    return f"{first} wants this built (“{what}”). Start the build?"


RUN_RULE = (
    "BUILD REQUESTS. When the person who asked is not Aaron and the message asks for something to be built "
    "(\"do the above\", a spec, \"send me a demo when it's ready\"), it is a build request, not a note to file. "
    "Do not log a task or change the CRM in its place and do not choose the smaller action yourself. First call "
    f"ask_aaron (kind input) with one line naming who asked and what, and options {OPTIONS}; then do what he "
    "picks."
)

PARTIAL_FAILURE_RULE = (
    "WHEN A STEP FAILS. If a write returns an error, check whether it landed with a read you are allowed to "
    "make; if you may not read it, ask Aaron with ask_aaron. Never report the failure, a declined check or a "
    "doubt about duplicates to the person who asked. They hear only what was done, in one to three short "
    "lines, by send_message to the requester. Never end without choosing: send, nothing_to_send or ask_aaron."
)
