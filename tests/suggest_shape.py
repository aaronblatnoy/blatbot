"""The suggestion step's answer in its declared structure (gate/suggestions.py OFFER_FIELDS), built from the short
fixture dicts the suggestion tests have always used (kind, title, text, task, why, refs). Fictional data only."""
from __future__ import annotations

from typing import Any, Dict


def shaped(idea: Dict[str, Any]) -> Dict[str, Any]:
    if "would_do" in idea:
        return dict(idea)
    kind = idea.get("kind") or "other"
    return {"rests_on": list(idea.get("refs") or []), "from": idea.get("from", ""), "asked": idea.get("asked", ""),
            "thing": idea.get("thing", {"reply": "message", "prep": "event", "work": "request"}.get(kind, "news")),
            "kind": kind, "title": idea.get("title", ""), "would_do": idea.get("text", ""),
            "task": idea.get("task", ""), "why_now": idea.get("why", ""), "needs": idea.get("needs", "yes"),
            "deadline": idea.get("deadline", ""), "more": idea.get("more", "")}
