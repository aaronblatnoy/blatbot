"""Which model an agent runs on, and what is said when the account has hit that model's limit.

The owner's rule (2026-12-14): an agent he asks for runs on whatever model he names (Fable, Opus, Sonnet,
Haiku, or a full id such as claude-fable-5-2), and on the bot's own main model when he names none.
Decided here, by code, from his words and the run's tool call; never guessed by a model:

* His own words come first. Only the owner's words count, never an email's or a group member's: the words of
  the request he wrote (plus his edit of the card), or none at all for a request the gateway prepared from
  somebody else's message.
* The run's tool call may carry a `model`. It counts only when that model is one this module knows and his
  words mention it, so a run cannot pick a model he did not name.
* With neither, the agent runs on the bot's main model: CLAUDE_MODEL, which is Opus unless the instance says
  otherwise.

The model decided is written into the held call's arguments (so the card shows it, one value, and the
agent starts on exactly that), and is passed to the agent CLI as --model.

When the account has hit a model's usage limit the CLI says so ("You've hit your Fable limit · resets Dec 18,
1pm"). That is read here (`limit_in`) from what the agent last said and from its screen; the owner is told
plainly on the chat the request came from, with the reset time, and offered one button to run the same work
on the bot's main model. The agent is never started on another model without that tap.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

ALIASES = ("fable", "opus", "sonnet", "haiku")
DEFAULT = "opus"
STATUS_KEY = "agent_model"       # request status: the model chosen for the work (set again by the button)
LIMIT_KEY = "agent_limit"        # request status: the limit an agent hit {model, reset, via, ...}
BUTTON_ACTION = "model"          # callback data "code:<request id>:model" (followbuttons)

_ID_RE = re.compile(r"claude-(?:fable|opus|sonnet|haiku)-\d[a-z0-9.\-]*", re.I)
_NAME = r"(?:claude[\s-]+)?(fable|opus|sonnet|haiku)"
_PHRASES = tuple(re.compile(p, re.I) for p in (
    rf"\b(?:on|with|using|via|use|run(?:ning)?\s+(?:it\s+)?(?:on|with)|powered\s+by)\s+(?:the\s+|a\s+|an\s+)?{_NAME}\b",
    rf"\b(?:an?|the|my|your)?\s*{_NAME}\s+(?:agent|model|subagent)\b",
    rf"\bmodel\s*(?:is|=|:|to)?\s*{_NAME}\b",
    rf"\bhave\s+{_NAME}\s+(?:do|build|run|handle|write|work|take|fix)\b",
))


def normalize(value: Any) -> str:
    """The model a value names: an alias (fable, opus, sonnet, haiku) or a full id, else ""."""
    text = " ".join(str(value or "").strip().lower().split())
    text = re.sub(r"\[[^\]]*\]$", "", text)       # "sonnet[1m]": the alias with its context-size mark
    text = re.sub(r"^claude[\s-]+(fable|opus|sonnet|haiku)$", r"\1", text)
    if text in ALIASES:
        return text
    if _ID_RE.fullmatch(text):
        return text.rstrip(".-")
    return ""


def family(model: str) -> str:
    """fable / opus / sonnet / haiku, for an alias or a full id."""
    m = re.match(r"claude-(fable|opus|sonnet|haiku)\b", model or "")
    return m.group(1) if m else (model if model in ALIASES else "")


def label(model: str) -> str:
    """The model as the owner reads it: Fable, Opus, Sonnet, Haiku, or the full id as it is."""
    return model.capitalize() if model in ALIASES else str(model or "")


def from_words(text: Any) -> str:
    """The model his words name, or "" when they name none or name more than one (never a guess)."""
    words = str(text or "")
    found = set()
    for m in _ID_RE.finditer(words):
        found.add(normalize(m.group(0)))
    words = _ID_RE.sub(" ", words)
    for pattern in _PHRASES:
        for m in pattern.finditer(words):
            found.add(m.group(1).lower())
    found.discard("")
    return next(iter(found)) if len(found) == 1 else ""


def _families(words: str) -> set:
    return {m.lower() for m in re.findall(r"\b(fable|opus|sonnet|haiku)\b", str(words or ""), re.I)}


def _mentions(words: str, model: str) -> bool:
    """His words name this model: its full id as written, or its family when the model is an alias, and no
    other family."""
    if model not in ALIASES:
        return model in str(words or "").lower()
    return _families(words) == {model}


def default_model() -> str:
    """The bot's main model: what the instance runs on (CLAUDE_MODEL), Opus unless it says otherwise."""
    return normalize(os.getenv("CLAUDE_MODEL")) or DEFAULT


def named(words: Any, arg: Any = "") -> str:
    """The model he named for an agent, or "": his words first; the tool call's `model` only when his words
    mention it."""
    said = from_words(words)
    if said:
        return said
    given = normalize(arg)
    # Two models in his words ("opus, not fable") is no choice, whatever the run passes.
    return given if given and _mentions(str(words or ""), given) else ""


def words_of(req: Any) -> str:
    """The owner's own words for a request: what he wrote and, after Edit, his change. A request the gateway
    prepared from someone else's message (an email, a feed item) has only his change."""
    from .store import EDIT_MARK
    prompt = str(getattr(req, "prompt", "") or "")
    edit = prompt.split(EDIT_MARK, 1)[1] if EDIT_MARK in prompt else ""
    if "prepare" in (getattr(req, "status", None) or {}):
        return edit
    return str(getattr(req, "original_message", "") or "") + ("\n" + edit if edit else "")


def decide(manager: Any, req: Any, arg: Any = "") -> str:
    """The model this request's agent runs on: the one he named, else the bot's main model. Never ""."""
    status = getattr(req, "status", None) or {}
    chosen = normalize(status.get(STATUS_KEY))
    if chosen:
        return chosen
    try:
        own = bool(manager is not None and manager._asked_by_owner(req))
    except Exception:  # noqa: BLE001 -- not known to be his: his words do not count
        own = False
    return (named(words_of(req), arg) if own else "") or default_model()


def mark(model: Any) -> str:
    """The card's one value for the model, as the headline template's {model} slot takes it."""
    shown = label(normalize(model))
    return f" · {shown}" if shown else ""


# ---------------------------------------------------------------------------------------------
# the usage limit
# ---------------------------------------------------------------------------------------------

_LIMIT_RE = re.compile(
    r"you(?:'|’)ve\s+hit\s+(?:your|the)\s+(?P<what>[^\n·•|]{0,40}?)\s*limit\b"
    r"(?:\s*[·•|–—-]+\s*resets?\s*(?:at\s+|on\s+)?(?P<reset>[^\n]*))?", re.I)
_OWN_LINE_RE = re.compile(r"^[\s\u2502\u2503|\u23bf\u25cf\u2022>*-]{0,6}you(?:'|\u2019)ve\s+hit\b", re.I)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def limit_in(text: Any, ran_on: str = "", *, screen: bool = False) -> Optional[Dict[str, str]]:
    """The usage limit the agent CLI reported in `text` ("You've hit your Fable limit · resets Dec 18, 1pm"):
    {"model": the model that limit is for ("" when it names none: "You've hit your weekly limit" is the
    account's, for every model), "what": the limit's own word ("Fable", "weekly"), "reset": when it lifts, as
    the CLI said it, "raw": the sentence}, or None."""
    body = _ANSI_RE.sub("", str(text or ""))
    if screen:
        # Read off an agent's screen or last words: only the CLI's own line counts, which begins a line (after
        # the marks the screen draws). The same words inside an agent's output, a quoted brief or a tool's
        # result (indented, quoted, after a file name) are not the CLI speaking.
        lines = [ln for ln in body.splitlines() if ln.strip()][-12:]
        found = [ln for ln in lines if _OWN_LINE_RE.match(ln)]
        if not found:
            return None
        body = found[-1]
    m = _LIMIT_RE.search(body)
    if not m:
        return None
    what = m.group("what").lower()
    found = re.search(r"claude-(?:fable|opus|sonnet|haiku)-\d[a-z0-9.\-]*|\b(?:fable|opus|sonnet|haiku)\b", what)
    model = normalize(found.group(0)) if found else ""
    reset = re.sub(r"[\s│|┃]+$", "", " ".join(str(m.group("reset") or "").split())).rstrip(".")[:60]
    raw = " ".join(m.group(0).split()).rstrip(" .")
    return {"model": model, "what": " ".join(what.split()), "reset": reset, "raw": raw}


def limit_line(model: str, reset: str = "", what: str = "") -> str:
    """The limit in one plain line: "Fable limit reached, resets Dec 18, 1pm"; a limit that is the account's
    own ("weekly") says that: "Weekly limit reached, resets Dec 18, 3am"."""
    name = label(model) or (what.strip().capitalize() if what.strip() else "Usage")
    return f"{name} limit reached" + (f", resets {reset}" if reset else "")


def run_line(limit: Dict[str, Any]) -> str:
    """The same, as the reason an agent did not run (kept on the request)."""
    return limit_line(str(limit.get("model") or ""), str(limit.get("reset") or ""), str(limit.get("what") or ""))


def offer(limit: Dict[str, Any]) -> str:
    """The model the button runs the work on, "" when there is no other one to run it on: the limit is the
    account's own (it names no model: another model would meet it too) or the bot's main model's."""
    hit = normalize(limit.get("model"))
    other = default_model()
    return other if hit and other != hit else ""


def buttons(req_id: int, limit: Dict[str, Any]) -> list:
    """The one button: run it on the main model instead. Nothing when the limit is the main model's own."""
    other = offer(limit)
    if not other:
        return []
    from .cardcontract import Button
    return [Button(f"Run on {label(other)}", f"code:{int(req_id)}:{BUTTON_ACTION}")]


async def tell_limit(manager: Any, req: Any, limit: Dict[str, Any]) -> None:
    """Say it plainly on the chat the request came from: which model's limit, when it resets, and the one
    button to run the same work on the main model. The request keeps the limit (LIMIT_KEY) for the button."""
    from . import ownerroute, wording
    fresh = manager.store.get_request(req.id) or req
    manager.store.set_state(fresh.id, fresh.state, status={**(fresh.status or {}), LIMIT_KEY: dict(limit)})
    fresh = manager.store.get_request(req.id) or fresh
    try:
        title = wording.plain_title(manager.store, fresh)
    except Exception:  # noqa: BLE001
        title = "The agent"
    await manager.send_to_approver(f"{title}: {run_line(limit)}.", about=fresh,
                                   unprompted=ownerroute.unprompted(manager, fresh),
                                   buttons=buttons(fresh.id, limit))


def can_rerun(req: Any) -> bool:
    """The request's agent stopped on a limit, and a button can start the same work on the main model."""
    status = (getattr(req, "status", None) or {})
    limit = status.get(LIMIT_KEY)
    if req is None or not limit or not offer(limit):
        return False
    if limit.get("via") == "code":
        from . import codework
        return codework.can_retry(req, windowed=False)
    return getattr(req, "state", "") == "failed" and bool((status.get("confirm") or {}).get("tool"))


async def rerun_on_default(manager: Any, req: Any) -> bool:
    """The button: the same work again, on the main model. False when there is nothing it could start."""
    import asyncio
    if not can_rerun(req):
        return False
    status = dict(req.status or {})
    limit = dict(status.pop(LIMIT_KEY))
    other = offer(limit)
    status[STATUS_KEY] = other
    for key in ("ok", "error", "summary", "raw", "final_status", "limit"):
        status.pop(key, None)
    if limit.get("via") == "code":
        manager.store.set_state(req.id, req.state, status=status)
        from . import codework
        return codework.retry(manager, manager.store.get_request(req.id) or req, windowed=False)
    confirm = dict(status.get("confirm") or {})
    if not confirm.get("tool"):
        return False
    confirm["args"] = {**(confirm.get("args") or {}), "model": other}
    status["confirm"] = confirm
    manager.store.set_state(req.id, "approved", status=status)
    asyncio.create_task(manager.perform_confirmed(manager.store.get_request(req.id)), name=f"agent-rerun-{req.id}")
    logger.info("[agent] #%s starts again on %s after the %s limit", req.id, other, limit.get("model") or "usage")
    return True
