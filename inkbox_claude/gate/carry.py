"""One yes covers the rest of a request's browser steps on the same site.

When the owner approves a held browser interaction step (a click, typing, filling, selecting,
pressing a key, hovering, dragging, answering a page dialog, or going to an address on the same
site), the same request's later browser interaction steps on that site run without a new card.
Asked 2026-12-12 after a password reset and log-in on one web page brought a card per click:
one approval is meant to cover the rest of that task.

What the yes is:
- Kept on the request's own stored status (status["carry"]), never as a standing rule. It exists
  only for that request; a run that finishes ends it, Skip on any card of the request ends it, and
  a restart keeps it exactly as it keeps the request.
- Made only by the owner's own approval of a held browser interaction step (manager.decide_request,
  actor the owner's name, the same check that keeps an edited send to teach from). Edit followed by his
  go-ahead counts as a yes.
- One site: the host the browser was on when he approved. The gateway knows the host from the
  run's own navigation calls and from a held navigation's address. When it cannot know the host,
  the page is unknown and the yes covers only the steps before the next navigation. A step after
  the run moves to another host is held again.
- Never an upload, never a call that is not a browser interaction step (a message, an email, a
  calendar change, a write to any other connection each keep their own card), never a step the
  code places in an always-asked kind (callclass.HELD_KINDS other than "reach" and "marked", a browser
  step held only because its server marks it destructive: a merge or deploy,
  access, a delete, spending, account settings, running something live). The words a step clicks
  or types are read with callclass's own sign words and held kinds; nothing here is a second list.
- Bounded: after LIMIT carried steps under one yes, the next one is held again.
- Checked once: before a step is carried, one yes/no judgment is asked (confirm(), through the
  gateway's existing judgment client, taskpick.TaskPicker.judge_carried_step) with his instruction
  (routing notes stripped), the card's stored context sentence and the request's summary, the step he
  approved and this step. It asks for the harm directly (pays, buys, deletes; or changes access or
  settings, or reaches someone, beyond what he asked) and whether the step leaves his task. Unless both
  are clearly low, and on any error or timeout, the step is held with a normal card.

Each carried step is recorded on the request with the yes it ran under, logged, and listed in the
console's run outcome (console/api.run_outcome). Nothing new is sent to the owner per carried step.
A command on the owner's Mac that asked to reach his whole home (gate/macreach.py) is covered the same way, by his
yes on an earlier one of the same request: same record, same limit, same words that always ask, same one judgment. The
Mac's kernel holds it to the same places. A command that only looks, or builds in the task's own folder, never asks.

The console knob GATE_ONE_YES_CARRIES turns the rule off: every step asks, as before.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from . import callclass

logger = logging.getLogger(__name__)

KEY = "carry"
SETTING = "GATE_ONE_YES_CARRIES"
LIMIT = 60

# The browser interaction steps, by connection: the fixed list. Nothing else is ever carried.
INTERACTION: Dict[str, frozenset] = {
    "playwright": frozenset({"browser_click", "browser_type", "browser_fill_form", "browser_select_option",
                             "browser_press_key", "browser_hover", "browser_drag", "browser_handle_dialog",
                             "browser_navigate",
                             # Marked destructive by their server (callclass tool_hints) though they change
                             # only the browser itself: carried like the steps above, never asked one by one.
                             "browser_close", "browser_resize", "browser_tabs"}),
    callclass.LMS_SERVER: frozenset({"bs_browser_click", "bs_browser_type", "bs_browser_fill",
                                     "bs_browser_select", "bs_browser_press", "bs_browser_hover"}),
}
# Calls that move the browser to an address the gateway can read.
NAVIGATE = frozenset({"browser_navigate", "bs_browser_navigate"})
# Calls that move the browser somewhere the gateway cannot read (back, another tab).
MOVES_UNKNOWN = frozenset({"browser_navigate_back", "bs_browser_back"})
# A key whose name says "key": the tool's own name, not anything the step does.
_KEY_TOOLS = frozenset({"browser_press_key"})

_ENDED_STATES = frozenset({"done", "failed", "rejected", "expired", "cancelled", "stopped", "drafted", "withdrawn"})
_YES = frozenset({"yes", "y", "1", "ok", "approve", "run", "go"})
_NO = frozenset({"no", "n", "3", "deny", "reject", "drop", "cancel", "stop", "decline"})


def enabled() -> bool:
    try:
        from . import settings
        return bool(settings.get(SETTING))
    except Exception:
        return True


def _mac_step(tool: str, args: Dict[str, Any]) -> bool:
    """A command on the owner's Mac that asked for the widest level by name (gate/macreach.py). The narrower ones never
    ask, so there is nothing to carry."""
    from . import macreach
    return macreach.asks_home(tool, args)


def covered_kind(tool: str, args: Dict[str, Any]) -> bool:
    """A step his yes can cover: a browser interaction step, or a command at the widest level on his Mac."""
    return is_step(tool) or _mac_step(tool, args or {})


def is_step(tool: str) -> bool:
    """True for a tool on the fixed list of browser interaction steps."""
    return callclass.short_name(tool) in INTERACTION.get(callclass.server_of(tool), frozenset())


def host_of(url: Any) -> str:
    try:
        return (urlparse(str(url or "").strip()).hostname or "").lower()
    except Exception:
        return ""


def _moves(tool: str, args: Dict[str, Any]) -> Optional[str]:
    """The host a call moves the browser to ("" when it cannot be read), or None if it stays."""
    short = callclass.short_name(tool)
    if short in NAVIGATE:
        return host_of(args.get("url"))
    if short in MOVES_UNKNOWN:
        return ""
    if short == "browser_tabs" and str(args.get("action") or "list").lower() != "list":
        return ""
    return None


# ---------------------------------------------------------------------------------------------
# the record on the request
# ---------------------------------------------------------------------------------------------

def _load(manager: Any, req: Any) -> tuple:
    """(record, state) read fresh from the store, so a step carried a moment ago in this run counts."""
    store = getattr(manager, "store", None)
    fresh = None
    get = getattr(store, "get_request", None)
    if callable(get):
        try:
            fresh = get(int(req.id))
        except Exception:
            fresh = None
    src = fresh if fresh is not None else req
    status = getattr(src, "status", None) or {}
    return dict(status.get(KEY) or {}), str(getattr(src, "state", "") or "")


def _save(manager: Any, req: Any, rec: Dict[str, Any]) -> None:
    status = getattr(req, "status", None)
    if isinstance(status, dict):
        status[KEY] = rec
    put = getattr(getattr(manager, "store", None), "put_status", None)
    if callable(put):
        try:
            put(int(req.id), KEY, rec)
        except Exception:
            logger.warning("[carry] #%s could not store the yes record", getattr(req, "id", "?"))


_SECRET_FIELD = frozenset({"password", "passcode", "passphrase", "pin", "otp", "secret", "token", "cvv", "cvc"})
_TYPED = frozenset({"text", "value", "values", "fields"})


def _trim(args: Dict[str, Any]) -> Dict[str, Any]:
    """The step's input as recorded: short values, and what was typed into a password-like field
    left out."""
    args = dict(args or {})
    secret = bool(set(callclass.tokens(json.dumps({k: v for k, v in args.items() if k not in _TYPED},
                                                  default=str))) & _SECRET_FIELD) or \
        bool(set(callclass.tokens(json.dumps(args.get("fields") or "", default=str))) & _SECRET_FIELD)
    out: Dict[str, Any] = {}
    for k, v in args.items():
        if secret and k in _TYPED:
            out[str(k)] = "(not recorded)"
            continue
        text = v if isinstance(v, str) else json.dumps(v, default=str)
        out[str(k)] = text if len(text) <= 200 else text[:200] + "..."
    return out


def _end(rec: Dict[str, Any], why: str) -> bool:
    yes = rec.pop("yes", None)
    if not yes:
        return False
    rec["ended"] = {"why": why, "at": time.time(), "yes": yes}
    return True


# ---------------------------------------------------------------------------------------------
# the check, where a call is about to be held
# ---------------------------------------------------------------------------------------------

def _never(tool: str, args: Dict[str, Any], verdict: Any) -> str:
    """Why this held step may never be carried ("" when it may)."""
    from .jevagent import is_outbound_message
    mac = _mac_step(tool, args)
    if not is_step(tool) and not mac:
        return "not a browser interaction step"
    if is_outbound_message(tool, args):
        return "it puts words in front of someone"
    kind = getattr(verdict, "kind", "")
    if callclass.short_name(tool) in _KEY_TOOLS and kind == "account":
        kind = "reach"          # "key" is the keyboard key in the tool's name, not an account key
    if mac and kind == "run":
        kind = "reach"          # what every command at this level is held for; its words are read below
    if kind not in ("reach", "marked"):
        # "marked": held only because its server marks every browser step destructive (callclass
        # tool_hints); the step is judged like any other browser step below.
        return f"it {callclass.describe_kind(kind) or 'is always asked'}"
    server = callclass.server_of(tool)
    from . import toolclass
    for m in callclass._SIGNS.finditer(toolclass.said_text(args or {})):
        sign_kind = callclass._name_kind(callclass.tokens(m.group(1)), server)
        if sign_kind and sign_kind != "reach":
            return f"\"{m.group(1)}\" {callclass.describe_kind(sign_kind)}"
    return ""


def check(manager: Any, req: Any, tool: str, args: Dict[str, Any], verdict: Any) -> bool:
    """Called for every in-scope call the permission hook decides by class. Notes where the browser
    went, and returns True when this held step may run under the owner's earlier yes. It then runs
    only after confirm() (the one judgment) says a clear yes, which is also when it is recorded."""
    moves = _moves(tool, args or {})
    if moves is None and not covered_kind(tool, args or {}):
        return False
    held = bool(getattr(verdict, "held", False))
    rec, state = _load(manager, req)
    eligible = held and _covers(rec, state, tool, args or {}, verdict)
    if moves is not None and not held:
        _note_page(rec, tool, moves)
        _save(manager, req, rec)
    return eligible


JUDGE_TIMEOUT_S = 10.0
UNJUDGED_REASON = ("Not run: this step can only go ahead after the check that runs in the main permission "
                   "hook. Do not retry it; finish with what you have and say what could not be done.")
HOLD_REASON = (f"Held for {_OWNER_FIRST}'s yes: this step was not clearly part of what he approved. If he says yes it "
               "runs exactly as written. Do not retry it or try another route.")


def instruction_of(req: Any) -> str:
    """His words for the task, with the gateway's routing notes taken out."""
    from .ownertext import strip_routing
    words = str(getattr(req, "original_message", "") or getattr(req, "summary", "") or "")
    return (strip_routing(words) or words)[:4000]


def context_of(req: Any) -> str:
    """What the task is about when his words are terse ("reset it"): the context sentence stored on the
    request's card (askcard "context" slot) and the request's own summary."""
    parts = []
    try:
        from .askcard import SUMMARIES_KEY
        kept = ((getattr(req, "status", None) or {}).get(SUMMARIES_KEY) or {})
        sentences = [str(v) for k, v in kept.items() if str(k).startswith("context:") and v] \
            if isinstance(kept, dict) else []
        if sentences:
            parts.append(sentences[-1])
    except Exception:
        pass
    summary = str(getattr(req, "summary", "") or "").strip()
    if summary:
        parts.append("Request: " + summary)
    return " ".join(parts)[:1500]


def _step_view(tool: str, args: Dict[str, Any], site: str) -> Dict[str, Any]:
    return {"action": callclass.short_name(tool).replace("browser_", "").replace("bs_", ""),
            **{k: v for k, v in dict(args or {}).items() if k != "ref"}, "site": site}


async def confirm(manager: Any, req: Any, tool: str, args: Dict[str, Any]) -> bool:
    """The one yes/no judgment before an eligible step is carried, asked the way the gateway's decide
    steps ask (manager.task_picker, taskpick.TaskPicker.judge_carried_step). A clear yes records the
    step and returns True; anything else, an error or a timeout returns False and the step is held."""
    rid = getattr(req, "id", "?")
    rec, _state = _load(manager, req)
    yes = rec.get("yes") or {}
    if not yes:
        return False
    picker = getattr(manager, "task_picker", None)
    judged: Dict[str, Any] = {"yes": None, "p": 1.0, "reason": "no judgment model"}
    if picker is not None and callable(getattr(picker, "judge_carried_step", None)):
        try:
            judged = await asyncio.wait_for(picker.judge_carried_step(
                instruction=instruction_of(req),
                context=context_of(req),
                approved=_step_view(str(yes.get("tool") or ""), yes.get("input") or {}, yes.get("host") or ""),
                step=_step_view(tool, _trim(args), _moves(tool, args or {}) or ((rec.get("page") or {}).get(
                    callclass.server_of(tool)) or {}).get("host", ""))), timeout=JUDGE_TIMEOUT_S)
        except asyncio.TimeoutError:
            judged = {"yes": None, "p": 1.0, "reason": "timeout"}
        except Exception as exc:
            judged = {"yes": None, "p": 1.0, "reason": f"error: {type(exc).__name__}"}
    answer = {"yes": judged.get("yes") is True, "p": round(float(judged.get("p") if judged.get("p") is not None
                                                                  else 1.0), 3),
              "reason": str(judged.get("reason") or "")}
    for key in ("p_spend", "p_leave"):
        if judged.get(key) is not None:
            answer[key] = round(float(judged[key]), 3)
    rec, _state = _load(manager, req)
    if not answer["yes"] or not rec.get("yes"):
        logger.info("[carry] #%s %s held: the judgment was not a clear yes (%s, risk=%.2f)", rid,
                    callclass.short_name(tool), answer["reason"] or "no", answer["p"])
        return False
    yes = rec["yes"]
    moves = _moves(tool, args or {})
    rec["count"] = int(rec.get("count") or 0) + 1
    step = {"tool": tool, "input": _trim(args),
            "host": moves if moves is not None else ((rec.get("page") or {}).get(
                callclass.server_of(tool)) or {}).get("host", ""),
            "at": time.time(), "under": {"tool": yes.get("tool"), "at": yes.get("at"), "host": yes.get("host", "")},
            "judgment": answer}
    rec["steps"] = (list(rec.get("steps") or []) + [step])[-(LIMIT * 4):]
    if moves is not None:
        _note_page(rec, tool, moves)
    _save(manager, req, rec)
    logger.info("[carry] #%s %s ran under the yes on %s (%s), step %d of %d, judgment risk=%.2f", rid,
                callclass.short_name(tool), callclass.short_name(str(yes.get("tool") or "")),
                yes.get("host") or "this page", rec["count"], LIMIT, answer["p"])
    return True


def _note_page(rec: Dict[str, Any], tool: str, host: str) -> None:
    pages = dict(rec.get("page") or {})
    server = callclass.server_of(tool)
    before = pages.get(server) or {}
    pages[server] = {"host": host, "seq": int(before.get("seq") or 0) + 1}
    rec["page"] = pages


def _covers(rec: Dict[str, Any], state: str, tool: str, args: Dict[str, Any], verdict: Any) -> bool:
    yes = rec.get("yes")
    if not yes or not enabled() or state in _ENDED_STATES:
        return False
    if _never(tool, args, verdict):
        return False
    if int(rec.get("count") or 0) >= LIMIT:
        return False
    server = callclass.server_of(tool)
    if server != callclass.server_of(str(yes.get("tool") or "")):
        return False
    page = (rec.get("page") or {}).get(server) or {}
    moves = _moves(tool, args)
    if moves is not None:
        # Going somewhere: only to the site he approved on, and only when that site is known.
        return bool(yes.get("host")) and moves == yes["host"]
    if yes.get("host"):
        return page.get("host") == yes["host"]
    # The site was not known when he approved: the yes covers this page until the next navigation.
    return int(page.get("seq") or 0) == int(yes.get("seq") or 0)


# ---------------------------------------------------------------------------------------------
# the owner's answer on a card of the request
# ---------------------------------------------------------------------------------------------

def _candidate(rec: Dict[str, Any], tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The yes his approval of this held step would make: the step and the site it was on."""
    server = callclass.server_of(tool)
    moves = _moves(tool, args or {})
    if moves is not None:
        _note_page(rec, tool, moves)        # an approved navigation moves the page there
    page = (rec.get("page") or {}).get(server) or {}
    return {"tool": tool, "input": _trim(args), "host": page.get("host", ""), "seq": int(page.get("seq") or 0)}


def on_decision(manager: Any, req: Any, decision: str, actor: str) -> None:
    """Called where an answer on a card of this request is recorded (manager.decide_request), before
    the answer is acted on. Skip ends the yes; the owner's yes on a held browser interaction step
    makes it; Edit keeps the step so that his go-ahead on the revised card makes it."""
    try:
        d = str(decision or "").strip().lower()
        status = getattr(req, "status", None) or {}
        rec = dict(status.get(KEY) or {})
        deferred = status.get("deferred") or {}
        owner = str(actor or "").strip().lower() == f"{_OWNER_FIRST.lower()}"
        changed = False
        if d in _NO:
            changed = _end(rec, "skip") or bool(rec.pop("edited", None))
            if changed:
                logger.info("[carry] #%s Skip ended the yes", getattr(req, "id", "?"))
        elif d == "edit":
            if owner and covered_kind(str(deferred.get("name") or ""), deferred.get("input") or {}):
                rec["edited"] = _candidate(rec, str(deferred["name"]), deferred.get("input") or {})
                changed = True
        elif d in _YES and owner and enabled():
            if covered_kind(str(deferred.get("name") or ""), deferred.get("input") or {}) and \
                    deferred.get("kind") in ("send", "destructive"):
                yes = _candidate(rec, str(deferred["name"]), deferred.get("input") or {})
            elif not deferred and rec.get("edited"):
                yes = rec["edited"]
            else:
                yes = None
            if yes:
                rec.pop("edited", None)
                rec.pop("ended", None)
                rec["yes"] = {**yes, "at": time.time(), "by": f"{_OWNER_FIRST.lower()}"}
                rec["count"] = 0
                changed = True
                logger.info("[carry] #%s yes on %s covers this request's browser steps on %s",
                            getattr(req, "id", "?"), callclass.short_name(yes["tool"]),
                            yes.get("host") or "this page until the next navigation")
        if changed:
            _save(manager, req, rec)
    except Exception:
        logger.warning("[carry] #%s could not record the answer for the yes", getattr(req, "id", "?"),
                       exc_info=True)


# ---------------------------------------------------------------------------------------------
# a run's end, and what the console lists
# ---------------------------------------------------------------------------------------------

def keep(manager: Any, req: Any, out: Dict[str, Any]) -> None:
    """A run's final status replaces the request's stored one, so the record is carried into it.
    The yes stays only while the request waits on a card; a run that finishes ends it."""
    try:
        rec, _state = _load(manager, req)
        if not rec:
            return
        paused = bool(out.get("deferred") or out.get("confirm") or out.get("access_request")
                      or out.get("held_sends")) or out.get("outcome") in ("held", "deferred")
        if not paused and _end(rec, "finished"):
            logger.info("[carry] #%s the request's run finished; its yes ended", getattr(req, "id", "?"))
        out[KEY] = rec
    except Exception:
        logger.warning("[carry] #%s could not keep the yes record", getattr(req, "id", "?"), exc_info=True)


def listing(status: Dict[str, Any]) -> list:
    """Every step carried under a yes on this request, for the console's run outcome."""
    rec = (status or {}).get(KEY) or {}
    return [{"tool": s.get("tool"), "step": callclass.short_name(str(s.get("tool") or "")),
             "input": s.get("input") or {}, "host": s.get("host") or "", "at": s.get("at"),
             "under": s.get("under") or {}, "judgment": s.get("judgment")}
            for s in rec.get("steps") or [] if isinstance(s, dict)]
