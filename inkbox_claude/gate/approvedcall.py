"""The owner's Approve on a proof, bound to the one call it consents to (2026-12-14).

A proof may declare its on-approve action as an exact call (gate/proofreview.py, `on_approve.call`): the tool
and its arguments, for example a scheduled email (recipients, subject, body, send time) or a merge (repo and
pull request). The card names it ("On Approve: ..."), so his tap is consent to that call and nothing else
(the owner, 2026-12-14, asked whether his Approve should count as the yes for the send itself: "Yes, one tap
is enough").

When his Approve becomes a request of his on the task that sent the proof, the call is bound to that request
here (bind): the tool, and a digest of the arguments that matter (every non-empty argument, whitespace made
plain and the recipient fields put in order, so a different recipient, a different subject or body, or a
different time is a different call). The permission hook (permhook.decide, and the executor's fallback
check) and the gateway's own hold on messages to others (manager.send) then let exactly that call through
once, on that request, as already approved (take, pass_send). Any other call, or the same tool with
different recipients, content or time, is decided as it always was. The yes is used once and is gone when
the request ends: a request that is no longer approved or running never matches, and a retry or any other
request never carries it (it lives only on this request's own status).

Every call it let through is logged and kept on the request's status (`approved_call.used_at`, `.proof`),
and the console's request view shows which approval let it through (console/api._request_model).

A checklist tick needs none of this: Approve ticks the named box in code (gate/tickbox.py), so the box is the
binding and no run asks again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

KEY = "approved_call"
ARGS_MAX = 16 * 1024
_RECIPIENT_KEYS = ("to", "recipient", "recipients", "cc", "bcc", "addresses", "to_email", "email")
_TIME_KEYS = ("send_at", "scheduled_time", "schedule_at", "scheduled_at", "at", "when", "time", "date")
_SUBJECT_KEYS = ("subject", "title")
_BODY_KEYS = ("body", "text", "message", "content", "html")


class Refused(ValueError):
    """A declared call that cannot be bound (the reason is safe to show the caller)."""


def _plain(value: Any) -> Any:
    """Whitespace made plain in every string; empty values dropped; nested values kept in order."""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, dict):
        out = {}
        for k in sorted(value):
            v = _plain(value[k])
            if v not in (None, "", [], {}):
                out[str(k)] = v
        return out
    if isinstance(value, (list, tuple)):
        return [v for v in (_plain(x) for x in value) if v not in (None, "", [], {})]
    return value


def _normal(args: Dict[str, Any]) -> Dict[str, Any]:
    out = _plain(dict(args or {}))
    for key in _RECIPIENT_KEYS:
        if key in out:
            vals = out[key] if isinstance(out[key], list) else [out[key]]
            out[key] = sorted(str(v).strip().lower() for v in vals)
    return out


def digest(tool: str, args: Dict[str, Any]) -> str:
    """The call as consented: the tool and every argument that matters."""
    raw = json.dumps({"tool": str(tool or ""), "args": _normal(args)}, sort_keys=True, ensure_ascii=False,
                     default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def check(call: Any) -> Optional[Dict[str, Any]]:
    """A declared call, checked: {"tool", "args"}; None when there is none."""
    if call in (None, "", {}):
        return None
    if not isinstance(call, dict):
        raise Refused("on_approve.call must be an object with a tool and its arguments")
    tool = str(call.get("tool") or "").strip()
    args = call.get("args") if call.get("args") is not None else {}
    if not tool or len(tool) > 200 or any(c.isspace() for c in tool):
        raise Refused("on_approve.call needs the tool's exact name")
    if not isinstance(args, dict):
        raise Refused("on_approve.call.args must be an object")
    if len(json.dumps(args, default=str)) > ARGS_MAX:
        raise Refused("on_approve.call.args is too large")
    return {"tool": tool, "args": args}


def fields(call: Dict[str, Any]) -> Dict[str, Any]:
    """What the card and the console show of a bound call: the tool, who it reaches, its subject and time,
    and a short digest of its body."""
    args = call.get("args") or {}
    out: Dict[str, Any] = {"tool": str(call.get("tool") or "").split("__")[-1]}
    to = [str(v) for k in _RECIPIENT_KEYS for v in (args.get(k) if isinstance(args.get(k), list) else [args.get(k)])
          if v not in (None, "")]
    if to:
        out["to"] = to
    for name, keys in (("subject", _SUBJECT_KEYS), ("at", _TIME_KEYS)):
        found = next((args[k] for k in keys if args.get(k) not in (None, "")), None)
        if found is not None:
            out[name] = " ".join(str(found).split())
    body = next((args[k] for k in _BODY_KEYS if args.get(k) not in (None, "")), None)
    if body is not None:
        out["body_digest"] = hashlib.sha256(" ".join(str(body).split()).encode()).hexdigest()[:12]
    for k in ("repo", "pr", "pull_request", "number"):
        if args.get(k) not in (None, ""):
            out[k] = args[k]
    return out


def card_words(call: Dict[str, Any]) -> str:
    """The values that make the call this call, for the line on the card: who, and when."""
    f = fields(call)
    parts = []
    if f.get("to"):
        parts.append("to " + ", ".join(f["to"]))
    if f.get("at"):
        parts.append(str(f["at"]))
    if f.get("repo"):
        parts.append(str(f["repo"]) + (f" #{f.get('pr') or f.get('number') or f.get('pull_request')}"
                                       if (f.get("pr") or f.get("number") or f.get("pull_request")) else ""))
    return " · ".join(parts)


def bind(store: Any, req_id: int, call: Dict[str, Any], *, proof: str, review: int) -> Dict[str, Any]:
    """Bind his Approve to this one call on this one request. Returns what was bound."""
    req = store.get_request(int(req_id))
    if req is None:
        raise ValueError("no such request")
    bound = {"tool": call["tool"], "digest": digest(call["tool"], call.get("args") or {}), "fields": fields(call),
             "proof": proof, "review": int(review), "bound_at": time.time(), "used_at": None}
    store.set_state(req.id, req.state, status={**(req.status or {}), KEY: bound})
    logger.info("[approvedcall] #%s: his Approve on proof %s is bound to one %s call", req.id, proof,
                bound["fields"]["tool"])
    return bound


def _fresh(manager: Any, req: Any) -> Any:
    store = getattr(manager, "store", None)
    try:
        return (store.get_request(int(req.id)) if store is not None else None) or req
    except Exception:  # noqa: BLE001
        return req


def take(req: Any, name: str, args: Dict[str, Any], manager: Any) -> bool:
    """Whether this call is the one his Approve bound to this request, not yet used and the request still
    open. True uses it (never again). Never raises: anything unclear is decided as it always was."""
    try:
        status = (getattr(req, "status", None) or {})
        if not isinstance(status.get(KEY), dict):
            return False
        fresh = _fresh(manager, req)
        bound = ((fresh.status or {}).get(KEY) or {})
        if not bound or bound.get("used_at") or fresh.state not in ("approved", "running"):
            return False
        if bound.get("tool") != name or bound.get("digest") != digest(name, args or {}):
            logger.info("[approvedcall] #%s: %s is not the call his Approve bound; decided as usual",
                        getattr(req, "id", "?"), str(name).split("__")[-1])
            return False
        bound = dict(bound, used_at=time.time())
        from .jevagent import is_outbound_message
        if is_outbound_message(name, args or {}):
            bound["send_pass"] = True       # the gateway's own hold on a message to others lets this one through
        manager.store.set_state(fresh.id, fresh.state, status={**(fresh.status or {}), KEY: bound})
        if isinstance(getattr(req, "status", None), dict):
            req.status[KEY] = bound
        logger.info("[approvedcall] #%s: %s let through by his Approve on proof %s (review %s)", fresh.id,
                    str(name).split("__")[-1], bound.get("proof"), bound.get("review"))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[approvedcall] check failed (%s); decided as usual", type(exc).__name__)
        return False


def pass_send(store: Any, req: Any) -> bool:
    """The send his bound Approve just let through, at the gateway's hold on messages to others: once."""
    try:
        bound = ((getattr(req, "status", None) or {}).get(KEY) or {})
        if not bound.get("send_pass") or req.state not in ("approved", "running"):
            return False
        store.set_state(req.id, req.state, status={**(req.status or {}), KEY: dict(bound, send_pass=False)})
        logger.info("[approvedcall] #%s: the approved send was not held a second time", req.id)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[approvedcall] send pass check failed (%s)", type(exc).__name__)
        return False


def shown(req: Any) -> Optional[Dict[str, Any]]:
    """What the console shows on a request: which approval let which call through, or is waiting to."""
    bound = ((getattr(req, "status", None) or {}).get(KEY) or {})
    if not bound:
        return None
    return {"proof": bound.get("proof"), "review": bound.get("review"), "tool": (bound.get("fields") or {}).get("tool"),
            "to": (bound.get("fields") or {}).get("to") or [], "at": (bound.get("fields") or {}).get("at") or "",
            "used_at": bound.get("used_at")}
