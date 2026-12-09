"""The console's read model of prepared actions: what the assistant did on its own from the
feeds it watches, the one write it holds for the owner's yes, how each ended, how healthy
each feed is, and which (source, kind) pairs learning has stopped preparing.

Everything here reads stored rows. Nothing sends, performs, or asks the model anything."""
from __future__ import annotations

import json
import re
import time
from email.utils import parseaddr
from typing import Any, Dict, List

from ..gate import feeds, settings, suggestions

# The knobs the view changes in place (the Settings view lists the same ones).
SETTING_NAMES = ("GATE_PREPARE", "PREPARE_PER_HOUR", "PREPARE_EXPIRE_HOURS", "PREPARE_TIMEOUT_S")

# Each polled source: its name on screen and the organization whose logo marks it. The
# logo is fetched by domain from the console's own /connections/logo/<domain> route.
SOURCES: Dict[str, Dict[str, str]] = {
    "mail": {"title": "Mail", "logo": "google.com"},
    "calendar": {"title": "Calendar", "logo": "calendar.google.com"},
    "coursework": {"title": "Brightspace", "logo": "d2l.com"},
    "code": {"title": "GitHub", "logo": "github.com"},
    "corgi_mail": {"title": "Corgi mail", "logo": "corgi.com"},
    "corgi_chat": {"title": "Corgi chats", "logo": "telegram.org"},
}

# Addresses on these belong to a person, not an organization, so they have no logo.
_PERSONAL = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "qq.com",
}
_TWO_PART_TLDS = {"co.uk", "org.uk", "ac.uk", "com.au", "co.jp", "co.in", "com.br"}

OUTCOMES = ("preparing", "pending", "done", "taken", "declined", "lapsed", "failed")
MAX_ROWS = 80


def org_domain(item: Dict[str, Any]) -> str:
    """The sender's organization, from the address the item arrived from. Empty when the
    sender is a private person or the item carries no address."""
    for key in ("from", "sender", "sender_email", "detail"):
        _name, addr = parseaddr(str(item.get(key) or ""))
        if "@" not in addr:
            continue
        host = addr.rsplit("@", 1)[1].lower().strip(".")
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host) or host in _PERSONAL:
            return ""
        labels = host.split(".")
        keep = 3 if ".".join(labels[-2:]) in _TWO_PART_TLDS else 2
        return ".".join(labels[-keep:])
    return ""


def held_words(held: Dict[str, Any], item: Dict[str, Any], source: str) -> str:
    """The held write as a short plain statement of what it is."""
    from ..gate import prepare
    tool = str(held.get("tool") or "")
    args = held.get("args") or {}
    short = tool.rsplit("__", 1)[-1]
    who = prepare.item_who(item, source)
    if short == "start_agent":
        brief = " ".join(str(args.get("brief") or "").split())
        repo = str(args.get("repo") or "").strip()
        return "Start an agent to " + brief + (f" in {repo}" if repo else "")
    action = str(args.get("action") or "").lower()
    response = str(args.get("response") or "").lower()
    if short == "manage_event" and action == "rsvp":
        return {"accepted": "Accept the invite", "declined": "Decline the invite",
                "tentative": "Answer maybe to the invite"}.get(response, "Answer the invite")
    if "submit_assignment" in short:
        return "Submit the assignment"
    if "post_discussion" in short or "reply_discussion" in short:
        return "Post to the discussion"
    if confirm_is_send(tool, args):
        return f"Send this reply to {who}"
    return re.sub(r"\s+", " ", short.replace("_", " ")).strip().capitalize() or "Make the change"


def confirm_is_send(tool: str, args: Dict[str, Any]) -> bool:
    from ..gate import prepare
    return prepare.confirm_for({"tool": tool, "args": args}, {}).get("kind") == "send"


def draft_of(held: Dict[str, Any]) -> str:
    """The exact words of a held message, as laid out for the owner's approval."""
    from ..gate.manager import _draft_text
    args = held.get("args") or {}
    if not confirm_is_send(str(held.get("tool") or ""), args):
        return ""
    return _draft_text(args)


def _plain(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _call_fields(held: Dict[str, Any]) -> List[List[str]]:
    skip = {"user_google_email", "confirm", "calendar_id"}
    return [[str(k), _plain(v)[:600]] for k, v in (held.get("args") or {}).items() if k not in skip and v not in (None, "")]


def _row(r: Dict[str, Any]) -> Dict[str, Any]:
    from ..gate import prepare
    try:
        status = json.loads(r.get("status_json") or "{}")
    except ValueError:
        status = {}
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    source = str(r["source"])
    held = p.get("held") or None
    meta = SOURCES.get(source, {"title": source, "logo": ""})
    run_error = str(status.get("error") or "")
    return {
        "request_id": int(r["request_id"]),
        "task_id": int(r["task_id"]) if r.get("task_id") else None,
        "source": source,
        "source_title": meta["title"],
        "source_logo": meta["logo"],
        "kind": r["kind"],
        "outcome": r["outcome"],
        "created_at": float(r["created_at"]),
        "decided_at": float(r["decided_at"]) if r.get("decided_at") else None,
        "about": prepare.item_words(item, source) or str(item.get("title") or ""),
        "who": prepare.item_who(item, source),
        "org_logo": org_domain(item),
        "task": str(p.get("task") or ""),
        "held": ({"tool": str(held.get("tool") or "").rsplit("__", 1)[-1],
                  "words": held_words(held, item, source), "draft": draft_of(held),
                  "fields": _call_fields(held)} if held else None),
        "run": {
            "state": r.get("state") or "",
            "ok": status.get("ok"),
            "summary": str(status.get("final_status") or status.get("summary") or "")[:1200],
            "tools": [str(t).rsplit("__", 1)[-1] for t in (status.get("tool_calls") or [])][:30],
            "error": run_error[:400],
            "revised": bool(p.get("revised")),
        },
    }


def feed_rows(store: Any, manager: Any) -> List[Dict[str, Any]]:
    """Per-source feed health plus how much each source has produced."""
    seen = {r["source"]: int(r["n"]) for r in suggestions._rows(
        store, "SELECT source, COUNT(*) AS n FROM feed_items GROUP BY source")}
    prepared = suggestions._rows(
        store, "SELECT source, outcome, COUNT(*) AS n FROM prepared_actions GROUP BY source, outcome")
    by_source: Dict[str, Dict[str, int]] = {}
    for r in prepared:
        by_source.setdefault(r["source"], {})[r["outcome"]] = int(r["n"])
    report = {r["source"]: r for r in manager.feeds.report()} if getattr(manager, "feeds", None) else {}
    out = []
    for name in feeds.SOURCES:
        meta = SOURCES.get(name, {"title": name, "logo": ""})
        state = report.get(name, {})
        counts = by_source.get(name, {})
        out.append({
            "source": name, "title": meta["title"], "logo": meta["logo"],
            "available": bool(state.get("available")), "on": bool(state.get("on")),
            "last_poll": state.get("last_poll"), "last_ok": state.get("last_ok"),
            "last_new_at": state.get("last_new_at"), "last_error": state.get("last_error") or "",
            "failures": int(state.get("failures") or 0),
            "seen": seen.get(name, 0), "prepared": sum(counts.values()), "outcomes": counts,
        })
    return out


def downgrades(store: Any) -> List[Dict[str, Any]]:
    """Pairs learning has stopped preparing: three or more unwanted, none taken, in 30 days."""
    rows = suggestions._rows(
        store, "SELECT source,kind,outcome,COUNT(*) AS n FROM prepared_actions WHERE decided_at>? "
        "AND outcome IN ('taken','declined','lapsed') GROUP BY source,kind,outcome", (time.time() - 30 * 86400,))
    pairs: Dict[tuple, Dict[str, int]] = {}
    for r in rows:
        pairs.setdefault((r["source"], r["kind"]), {})[r["outcome"]] = int(r["n"])
    out = []
    for (source, kind), counts in sorted(pairs.items()):
        unwanted = counts.get("declined", 0) + counts.get("lapsed", 0)
        if not counts.get("taken") and unwanted >= 3:
            meta = SOURCES.get(source, {"title": source, "logo": ""})
            out.append({"source": source, "source_title": meta["title"], "source_logo": meta["logo"],
                        "kind": kind, "declined": counts.get("declined", 0), "lapsed": counts.get("lapsed", 0)})
    return out


def listing(store: Any, manager: Any, limit: int = MAX_ROWS) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 300))
    rows = suggestions._rows(
        store,
        "SELECT p.source, p.item_key, p.request_id, p.kind, p.outcome, p.created_at, p.decided_at, "
        "r.state, r.status_json, r.task_id FROM prepared_actions p JOIN requests r ON r.id=p.request_id "
        "ORDER BY p.created_at DESC LIMIT ?", (limit,))
    totals = {r["outcome"]: int(r["n"]) for r in suggestions._rows(
        store, "SELECT outcome, COUNT(*) AS n FROM prepared_actions GROUP BY outcome")}
    last_day = {r["outcome"]: int(r["n"]) for r in suggestions._rows(
        store, "SELECT outcome, COUNT(*) AS n FROM prepared_actions WHERE created_at>? GROUP BY outcome",
        (time.time() - 86400,))}
    names = set(SETTING_NAMES)
    return {
        "items": [_row(r) for r in rows],
        "totals": totals,
        "last_day": last_day,
        "feeds": feed_rows(store, manager),
        "downgrades": downgrades(store),
        "settings": [s for s in settings.describe() if s["name"] in names],
        "now": time.time(),
    }


def set_feed(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Turn one watched source on or off, the way the chat command "feed <name> on|off" does."""
    from . import api, events
    name = str(payload.get("source") or "").strip().lower()
    if name not in feeds.SOURCES:
        raise api.ValidationError("source must be one of " + ", ".join(feeds.SOURCES))
    if not isinstance(payload.get("on"), bool):
        raise api.ValidationError("on must be true or false")
    off = feeds.disabled()
    off.discard(name) if payload["on"] else off.add(name)
    store.set_setting("FEEDS_OFF", ",".join(sorted(off)))
    settings.invalidate()
    events.publish("settings.changed", {"name": "FEEDS_OFF"})
    return {"ok": True, "source": name, "on": payload["on"]}
