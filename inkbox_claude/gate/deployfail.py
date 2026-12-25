"""Why a deploy did not go through, as he reads it: one plain sentence made here from what the tool printed.

The miss (2026-12-24): a merge he approved went through, the deploy after it was refused because the project holds more
than one stack and the command named none, and he read "The merge you approved did not go through" over "its command
stopped with an error (the output is in the deploy log)": a wrong statement, and a log he cannot open. The tool's own
output is never shown (2026-12-13): it is sorted into a class, and the class has its words here.
"""
from __future__ import annotations

import re
import shlex
from typing import Any, Dict, List, Tuple

WHICH, SIGN_IN, COMMAND, BUILD, TIMEOUT, OTHER = "which", "sign_in", "command", "build", "timeout", "other"
ALL = "All of them"
LEAVE = "Leave it"


class Why(str):
    """The sentence, with its class and, when the tool refused for want of a name, the names it offered."""
    cls: str = OTHER
    names: Tuple[str, ...] = ()

    def __new__(cls, text: str, kind: str = OTHER, names: Tuple[str, ...] = ()) -> "Why":
        out = super().__new__(cls, text)
        out.cls, out.names = kind, tuple(names)
        return out


_WHICH = re.compile(r"specify which|more than (?:a single|one) (?:stack|project|target|service|app)|"
                    r"multiple (?:stacks|projects|targets|services) (?:were )?found|must specify (?:a|the|which) ", re.I)
_STACKS = re.compile(r"^\s*Stacks:\s*(.+)$", re.M)
_NAME = re.compile(r"^[A-Za-z][\w-]{0,127}$")
# First match wins: (class, what the output says, the sentence).
_KINDS: List[Tuple[str, "re.Pattern[str]", str]] = [
    (SIGN_IN, re.compile(r"set a CLOUDFLARE_API_TOKEN|no Cloudflare token", re.I),
     "this server has no Cloudflare token to deploy with"),
    (SIGN_IN, re.compile(r"expired ?token|token (?:has|is|included in the request is) (?:expired|invalid)|session has expired|"
                         r"sso login|not logged in|unauthenticated|unauthorized|\b401\b|invalid (?:api )?token|"
                         r"unable to locate credentials|could not load credentials|no credentials|authentication failed|"
                         r"need to perform aws calls .* no credentials|please (?:log|sign) ?in", re.I),
     "the sign-in it deploys with is missing or has expired"),
    (SIGN_IN, re.compile(r"access ?denied|permission denied|not authorized to perform|\b403\b|forbidden", re.I),
     "the account it deploys with is not allowed to do this"),
    (BUILD, re.compile(r"error TS\d+|type error|typeerror:.*tsc", re.I), "the project did not build: its code has a type error"),
    (BUILD, re.compile(r"cannot find module|module not found|could not resolve|ERESOLVE|no matching version", re.I),
     "the project did not build: a package it needs is missing or does not fit"),
    (BUILD, re.compile(r"\btests? failed|\d+ failed\b|failing tests?", re.I), "the project did not build: its tests failed"),
    (BUILD, re.compile(r"build failed|failed to (?:build|compile)|compilation (?:error|failed)|syntaxerror|"
                       r"command \"?(?:npm|pnpm|yarn) run build\"? exited|npm (?:err!|error) (?:code ELIFECYCLE|lifecycle)|"
                       r"bundling .* failed", re.I), "the project did not build"),
    (COMMAND, re.compile(r"command not found|no such file or directory|unknown (?:option|argument|command)|"
                         r"unrecognized (?:option|argument)|missing script|invalid (?:option|choice)|is required$|"
                         r"--app is required|no stacks? match", re.I | re.M),
     "the deploy command does not fit this project as it is now"),
    (TIMEOUT, re.compile(r"timed out|timeout exceeded|ETIMEDOUT", re.I), "the deploy ran out of time"),
]
_NEXT = {
    SIGN_IN: "Once it is signed in again, tell me to deploy it.",
    COMMAND: "Tell me how this project is deployed and I will do it.",
    BUILD: "Tell me to fix it and I will open the change.",
    TIMEOUT: "Tell me to deploy it again and I will.",
    OTHER: "Tell me to deploy it again, or to look into it.",
    WHICH: "Tell me which part to deploy and I will.",
}


def classify(output: str, code: int = 1) -> Why:
    """What a failed deploy command's output says, in his words. Never any of the output itself."""
    text = str(output or "")
    if code == 124:
        return Why("the deploy ran out of time", TIMEOUT)
    if _WHICH.search(text):
        m = _STACKS.search(text)
        names = tuple(n for n in re.split(r"[\s,·|]+", m.group(1)) if _NAME.match(n)) if m else ()
        count = f"{len(names)} parts" if len(names) > 1 else "more than one part"
        return Why(f"the project has {count} to deploy and the command names none, so nothing was deployed", WHICH, names)
    for kind, seen, said in _KINDS:
        if seen.search(text):
            return Why(said, kind)
    return Why("the deploy stopped with an error I do not recognise", OTHER)


def with_answer(command: str, names: Tuple[str, ...], answer: str) -> str:
    """The approved command, naming the part he chose; "" when his answer names none of them or the command is not one
    this can complete. Only names the tool itself printed ever reach the command."""
    words = " ".join(str(answer or "").split())
    head, sep, last = str(command or "").rpartition("&&")
    if not re.search(r"\bcdk deploy\b", last) or re.search(r"[;|&<>`$]", last):
        return ""
    if words.casefold() in (ALL.casefold(), "all", "both"):
        add = "--all"
    else:
        chosen = [n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", words, re.I)]
        if not chosen:
            return ""
        add = " ".join(shlex.quote(n) for n in chosen)
    return f"{head}{sep}{last.rstrip()} {add}"


def line(why: Any) -> str:
    """What he is told after a merge that went through and a deploy that did not: the card's line and the message."""
    kind = getattr(why, "cls", OTHER)
    said = str(why).rstrip(".")
    return f"Merged, but not deployed: {said}. {_NEXT.get(kind, _NEXT[OTHER])}"


def question(why: Why) -> Tuple[str, List[str]]:
    """The one question that lets a refused deploy go on, with its answers; ("", []) when there is none to ask."""
    names = list(getattr(why, "names", ()) or ())
    if getattr(why, "cls", "") != WHICH or len(names) < 2:
        return "", []
    shown = names if len(names) == 2 else []
    listed = ", ".join(names[:-1]) + " and " + names[-1]
    return (f"It is merged, but nothing was deployed: the project has {len(names)} parts, {listed}, and its deploy "
            "command names none. Which should I deploy?"), [ALL, *shown, LEAVE]


def record(why: Any) -> Dict[str, Any]:
    return {"class": getattr(why, "cls", OTHER), "names": list(getattr(why, "names", ()) or ()), "why": str(why)}
