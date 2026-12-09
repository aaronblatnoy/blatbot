"""Steps the owner said to always allow, so he is not asked about them again.

A rule is one tool and one kind of call (callclass.Verdict.kind for a STEP: "own" or "write").
It is made by the Always button on a card, listed and removed on the console's Permissions page
and from chat. A rule never covers the always-held class (a send to someone, a merge or deploy,
access, deletes, spending, account settings): those are asked every time, whatever rule exists.
Rules apply to work the owner started and to work the assistant started on its own; a request
from anyone else gets nothing from them.

Stored as one JSON list in the settings table (not a console knob), so both bots keep their own.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional

from . import callclass

KEY = "GATE_ALWAYS_RULES"


def _load(store: Any) -> List[Dict[str, Any]]:
    try:
        raw = (store.settings() or {}).get(KEY) or "[]"
        rows = json.loads(raw)
    except Exception:
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("tool") and r.get("kind")]


def _save(store: Any, rows: List[Dict[str, Any]]) -> None:
    store.set_setting(KEY, json.dumps(rows))
    try:
        from . import settings
        settings.invalidate()
    except Exception:
        pass


def label(tool: str, kind: str) -> str:
    """The rule in plain words: the system and the tool, and which kind of call."""
    server = callclass.server_of(tool) or "built in"
    short = callclass.short_name(tool).replace("_", " ")
    what = "changes in your own space" if kind == "own" else "changes"
    return f"{server.replace('-', ' ').title()} {short}: {what}"


def rules(store: Any) -> List[Dict[str, Any]]:
    return [{**r, "label": label(r["tool"], r["kind"])} for r in _load(store)]


def offer(tool: str, args: Optional[Dict[str, Any]], verdict: Optional[callclass.Verdict] = None) -> bool:
    """Whether a card for this held call may carry the Always button."""
    if not tool or tool.startswith(("mcp__host__", "mcp__inkbox__")):
        return False
    v = verdict or callclass.classify(tool, args or {})
    return v.cls == callclass.STEP


def add(store: Any, tool: str, args: Optional[Dict[str, Any]] = None, *, by: str = "card") -> Optional[Dict[str, Any]]:
    """Remember a STEP-class call's tool and kind. Refused (None) for anything always held."""
    v = callclass.classify(tool, args or {})
    if v.cls != callclass.STEP or tool.startswith(("mcp__host__", "mcp__inkbox__")):
        return None
    rows = _load(store)
    for r in rows:
        if r["tool"] == tool and r["kind"] == v.kind:
            return {**r, "label": label(tool, v.kind)}
    rid = max([int(r.get("id") or 0) for r in rows] + [0]) + 1
    row = {"id": rid, "tool": tool, "kind": v.kind, "at": time.time(), "by": by}
    _save(store, rows + [row])
    return {**row, "label": label(tool, v.kind)}


def remove(store: Any, rule_id: int) -> Optional[Dict[str, Any]]:
    rows = _load(store)
    gone = [r for r in rows if int(r.get("id") or 0) == int(rule_id)]
    if not gone:
        return None
    _save(store, [r for r in rows if int(r.get("id") or 0) != int(rule_id)])
    return {**gone[0], "label": label(gone[0]["tool"], gone[0]["kind"])}


def covers(store: Any, tool: str, verdict: callclass.Verdict) -> bool:
    """True when a remembered rule lets this call run without a card. Never for the held class."""
    if store is None or verdict.cls != callclass.STEP:
        return False
    return any(r["tool"] == tool and r["kind"] == verdict.kind for r in _load(store))


def find(store: Any, words: str) -> List[Dict[str, Any]]:
    """Rules the owner's words point at: a number ("rule 2", "#2") or words of the label."""
    text = " ".join(str(words or "").lower().replace("_", " ").split())
    rows = rules(store)
    m = re.fullmatch(r"(?:rule\s*)?#?(\d{1,4})", text)
    if m:
        return [r for r in rows if int(r["id"]) == int(m.group(1))]
    if text in ("all", "everything", "all of them", "all rules", "them all"):
        return rows
    want = [w for w in re.split(r"[^a-z0-9]+", text) if w and w not in ("the", "for", "rule", "rules", "always")]
    return [r for r in rows if want and all(w in r["label"].lower() + " " + r["tool"].lower() for w in want)]


def list_text(store: Any) -> str:
    rows = rules(store)
    if not rows:
        return "Always allowed: none."
    return "Always allowed:\n" + "\n".join(f"{r['id']}. {r['label']}" for r in rows)


def remove_text(store: Any, words: str) -> str:
    hits = find(store, words)
    if not hits:
        return "No always rule matches that. " + list_text(store)
    for r in hits:
        remove(store, int(r["id"]))
    names = "; ".join(r["label"] for r in hits)
    return f"Asking again for: {names}."
