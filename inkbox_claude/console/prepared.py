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

from ..gate import askcard, feeds, learned, settings, suggestions
from ..instance import private

# The knobs the view changes in place (the Settings view lists the same ones).
SETTING_NAMES = ("GATE_PREPARE", "GATE_LEARN", "UPDATES_CHANNEL", "ASKS_CHANNEL", "PREPARE_PER_HOUR",
                 "PREPARE_EXPIRE_HOURS", "PREPARE_TIMEOUT_S", "MEETING_LINKS", "MEETING_LINK_LEAD_MIN")

# Each polled source: its name on screen and the organization whose logo marks it. The
# logo is fetched by domain from the console's own /connections/logo/<domain> route.
SOURCES: Dict[str, Dict[str, str]] = {
    "mail": {"title": "Mail", "logo": "google.com"},
    "calendar": {"title": "Calendar", "logo": "calendar.google.com"},
    "coursework": {"title": "Brightspace", "logo": "d2l.com"},
    "code": {"title": "GitHub", "logo": "github.com"},
    "owner_post": {"title": "Posts", "logo": ""},
    "goal": {"title": "Goals", "logo": ""},
    # The owner's own team sources (its mail and chats feeds), from the private folder.
    **{str(k): dict(v) for k, v in (private("prepared", "sources", {}) or {}).items()},
}
# Every other watched source (feedspecs.py): its name on screen; the console marks it with its
# own generic line icon, never a brand logo.
for _name, _title, _group, _icon, _conn in feeds.feedspecs.catalog():
    SOURCES.setdefault(_name, {"title": _title, "logo": ""})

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


def _row(r: Dict[str, Any], notes: Dict[int, Dict[str, Any]] | None = None) -> Dict[str, Any]:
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
            "learned": [{"id": int(i), "text": notes[int(i)]["text"], "scope_kind": notes[int(i)]["scope_kind"]}
                        for i in (p.get("notes") or []) if notes and int(i) in notes],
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
    cat = {n: (title, group, icon, conn) for n, title, group, icon, conn in feeds.feedspecs.catalog()}
    out = []
    for name in feeds.SOURCES:
        meta = SOURCES.get(name, {"title": name, "logo": ""})
        state = report.get(name, {})
        counts = by_source.get(name, {})
        _title, group, icon, connection = cat.get(name, (name, "", "plug", ""))
        status = state.get("status") or ("not_set_up" if not state.get("available") else
                                         "live" if state.get("on") else "off")
        out.append({
            "source": name, "title": meta["title"], "logo": meta["logo"],
            "group": group, "icon": icon, "connection": connection, "status": status,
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
    used = []
    for r in rows:
        try:
            used += [int(i) for i in ((json.loads(r.get("status_json") or "{}").get("prepare") or {}).get("notes")) or []]
        except ValueError:
            pass
    note_texts = learned.texts(store, used)
    return {
        "items": [_row(r, note_texts) for r in rows],
        "totals": totals,
        "last_day": last_day,
        "feeds": feed_rows(store, manager),
        "groups": list(feeds.feedspecs.GROUPS),
        "not_sources": [{"connection": k, "why": v} for k, v in sorted(feeds.feedspecs.NOT_SOURCES.items())],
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


POST_SOURCE = "owner_post"


async def queue_post(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Hold one exact message to a known group chat for the owner's yes, like any prepared write.

    The words are not drafted or changed: the ask shows them as given, "#N yes" posts them once,
    "no" drops them, "edit: ..." redrafts on the same #N. dry_run records and sends nothing and
    returns the ask text. The group must be one Blatbot already speaks in, matched by its exact
    title, so a post never lands in a guessed room."""
    import copy
    import hashlib
    from . import api
    from ..gate import outcomes, prepare
    from ..gate.store import Store
    to = " ".join(str(payload.get("to") or "").split())
    text = str(payload.get("text") or "")
    if not to or not text.strip():
        raise api.ValidationError("give the group's name in to and the exact words in text")
    groups = manager.store.known_group_chats()
    exact = [g for g in groups if str(g["title"]).strip().lower() == to.lower()]
    if len(exact) != 1:
        raise api.ValidationError(
            f'"{to}" is not exactly one known group chat. Known: ' + "; ".join(sorted({g["title"] for g in groups})))
    group = exact[0]
    mode = str(group.get("channel") or "")
    dest = outcomes.resolve(manager, None, group["title"], mode)
    if dest["target"] != group["chat_id"]:
        raise api.ValidationError(f'"{to}" resolves to {dest["who"]}, not the group asked for')
    args = {"to": group["title"], "text": text, "surface": mode}
    digest = hashlib.sha256(json.dumps([group["chat_id"], text, time.time()]).encode()).hexdigest()[:12]
    item = {"key": f"post:{digest}", "title": f"Post to the {group['title']} group", "sender_name": "Claude Code",
            "post_to": group["title"], "post_chat_id": group["chat_id"], "text": text}
    task = f'Post the exact text in item.text to the "{group["title"]}" group on {mode} with send_message.'
    dry = bool(payload.get("dry_run"))
    store = Store(":memory:") if dry else manager.store
    try:
        rows = suggestions._rows(store, "SELECT id FROM tasks WHERE title=? ORDER BY id LIMIT 1", ("Prepared actions",))
        tid = rows[0]["id"] if rows else store.create_task("Prepared actions", [])["id"]
        req, result = store.create_prepared_request(
            source=POST_SOURCE, item=item, task=task, kind="post",
            prompt=prepare.prompt_for(POST_SOURCE, item, task, kind="post"),
            scopes=prepare.standing_scopes(), task_id=tid, limit=100000)
        if req is None or not store.hold_prepared_call(req.id, outcomes.SEND_TOOL, args):
            raise api.ValidationError(f"could not hold the post ({result})")
        req = store.get_request(req.id)
        if dry:
            req.status["prepare"]["preview"] = True
            held = req.status["prepare"]["held"]
            shown = copy.copy(manager)
            shown.store = store
            return {"dry_run": True, "group": group["title"], "chat_id": group["chat_id"], "held": held,
                    "ask": askcard.plain_quote(await prepare.ask_text(shown, req, prepare.confirm_for(held, item)))}
        await prepare.finish(manager, req, {"ok": True})
        return {"queued": True, "request_id": req.id, "group": group["title"], "chat_id": group["chat_id"],
                "handle": f"#{req.id} yes / no / edit: what to change"}
    finally:
        if dry:
            store._db.close()


# ---- Learned notes: what his corrections taught, listed, changed or removed by clicking --------------------

def learned_listing(store: Any) -> Dict[str, Any]:
    from ..gate.learned import MAX_PER_SCOPE
    notes = learned.list_notes(store)
    for n in notes:
        meta = SOURCES.get(n["scope_source"], {"title": n["scope_source"], "logo": ""}) if n["scope_source"] else {"title": "", "logo": ""}
        n["scope_source_title"], n["scope_source_logo"] = meta["title"], meta["logo"]
    return {"notes": notes, "enabled": learned.enabled(), "cap": MAX_PER_SCOPE,
            "settings": [s for s in settings.describe() if s["name"] == "GATE_LEARN"], "now": time.time()}


def _note_id(payload: Dict[str, Any]) -> int:
    from . import api
    value = payload.get("id")
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdigit():
        raise api.ValidationError("id must be a note number")
    return int(value)


def learned_add(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """A note typed in the console. Refused text (an address, a number, anything about access or who gets a
    message, patient data) is not stored."""
    from . import api, events
    scope = str(payload.get("scope") or learned.VOICE)
    note = learned.add_note(store, scope, str(payload.get("text") or ""), (), str(payload.get("source") or "seed"))
    if note is None:
        raise api.ValidationError("that cannot be a note: it must be a short sentence about wording or judgment, "
                                  "with no addresses, numbers, access or recipients")
    events.publish("learned.changed", {"id": note["id"]})
    return {"ok": True, "note": note}


def learned_edit(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from . import api, events
    nid = _note_id(payload)
    note = learned.edit_note(store, nid, payload.get("text"), payload.get("scope"))
    if note is None:
        raise api.ValidationError("that note cannot be changed to that")
    events.publish("learned.changed", {"id": nid})
    return {"ok": True, "note": note}


def learned_retire(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from . import api, events
    nid = _note_id(payload)
    if not learned.retire_note(store, nid, "removed in the console"):
        raise api.ValidationError("no active note with that number")
    events.publish("learned.changed", {"id": nid})
    return {"ok": True, "id": nid}
