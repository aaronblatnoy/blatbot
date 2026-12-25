"""What he reads when work done for him in the background does not finish.

The miss (2026-12-24): one minute after he pressed Start he got a bare "Worker produced no finished files", the text of
an exception. So the words he reads are never the failure's own text. Every failure of the file worker carries a reason
code (workers.WorkerFailed); this module alone turns a code into words: what could not be done, why in plain words, and
what he can do. A failure with no code gets the plainest line there is. The raw text stays on the request's record.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Tuple

AGAIN = 'Say "try again" and I will start it over.'
SEND = "Send me the file here and I will do it."

# code -> (why it did not finish, what he can do). {detail} is a file's name or a question, checked by `_detail`.
REASONS: Dict[str, Tuple[str, str]] = {
    "missing": ("I could not open {detail}", SEND),
    "input": ("one of the files it needs could not be opened", SEND),
    "question": ("it needs an answer from you: {detail}", "Answer here and I will go on with it."),
    "no_files": ("it ended twice without making anything", AGAIN),
    "output": ("what it made could not be used", AGAIN),
    "timeout": ("it ran out of time", AGAIN),
    "stopped": ("it stopped partway", AGAIN),
    "interrupted": ("it was cut off before it was done", AGAIN),
    "limit": ("the usage limit was reached", 'Say "try again" once it resets.'),
    "unavailable": ("I cannot make files right now", 'Say "try again" later today.'),
    "brief": ("it was not clear what to make", "Tell me what you want made and I will do it."),
}
DEFAULT = "stopped"
_NO_DETAIL = {"missing": "a file it needs", "question": "it did not say what"}
ENDINGS = ("Could not finish", "Not finished")       # how every line of an ended work begins

# Words that belong to the machinery, never to him.
_INTERNAL = re.compile(r"\bworker\b|\bexit(?:ed)?\s+(?:code\s+)?\d|\b\w*(?:Error|Exception)\b|Traceback|\bmcp__|\bstderr\b|"
                       r"\btelegram:-?\d|(?:^|\s)/\w+/|\bAgent failed\b|\bsandbox\b|\bsymlink\b", re.I)


def reason_of(failure: Any) -> str:
    """The code a failure carries: a worker's result, a status, an exception. Unknown is the plainest one."""
    value = failure.get("reason") if isinstance(failure, dict) else getattr(failure, "reason", "")
    return value if value in REASONS else DEFAULT


def _detail(code: str, failure: Any) -> str:
    from . import ownertext
    value = failure.get("asks") if isinstance(failure, dict) else getattr(failure, "asks", "")
    text = ownertext.one_line(ownertext.scrub(str(value or "")), 200).rstrip(".")
    return _NO_DETAIL.get(code, "") if not text or _INTERNAL.search(text) else text


def question(failure: Any) -> str:
    """The question a worker ended with, when it can be put to him as it is; else ""."""
    said = _detail("question", failure)
    return "" if said == _NO_DETAIL["question"] else said


def why(failure: Any) -> str:
    code = reason_of(failure)
    return REASONS[code][0].format(detail=_detail(code, failure))


def title(req: Any) -> str:
    """The work as he knows it: its card's title, else the request's own name."""
    from . import ownertext, wording
    p = (getattr(req, "status", None) or {}).get("prepare") or {}
    offered = ((p.get("arrive") or {}).get("offer") or {}).get("title")
    name = str(offered or "") or wording.work_name(str(getattr(req, "summary", "") or ""), 10) or "this"
    return ownertext.one_line(name, 120).rstrip(".")


def line(req: Any, failure: Any) -> str:
    """The one message he gets."""
    said = why(failure)
    end = "" if said[-1:] in "?!." else "."
    return f'Could not finish "{title(req)}": {said}{end} {REASONS[reason_of(failure)][1]}'


def card_line(failure: Any) -> str:
    """The same ending, on the work's own card."""
    said = why(failure)
    return f"Not finished: {said}" + ("" if said[-1:] in "?!." else ".")


def told(req: Any, status: Dict[str, Any], *, repo: bool = False) -> Dict[str, Any]:
    """A failed agent run's status with the words he may read as its error; its raw text is kept under `detail`.
    A coding agent's own plain reason stands (devwork.plain_failure) unless it carries the machinery's words."""
    raw = str(status.get("error") or "")
    if repo and raw and status.get("reason") not in REASONS and not _INTERNAL.search(raw):
        from . import devwork
        said = devwork.plain_failure(raw)
        return {**status, "detail": raw, "error": said, "card_line": "Not finished."}
    return {**status, "detail": raw, "error": line(req, status), "card_line": card_line(status)}
