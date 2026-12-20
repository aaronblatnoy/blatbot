"""The suggestion step's answer in its declared structure (gate/suggestions.py OFFER_FIELDS), built from the short
fixture dicts the suggestion tests have always used (kind, title, text, task, why, refs). Fictional data only."""
from __future__ import annotations

from typing import Any, Dict


def plan_for(idea: Dict[str, Any]) -> list:
    """A plan for a fixture that has none (the field is required since 2026-12-16): two concrete made-up steps."""
    what = str(idea.get("title") or idea.get("text") or "the item").rstrip(".")
    return [f"Read the source of this offer again in its mailbox: {what}"[:110],
            "Send the result to you here; nothing goes out without your yes"]


def response_for(idea: Dict[str, Any]) -> Dict[str, Any]:
    """A suggested response for a fixture that has none (required on an offer about an email since 2026-12-18): a
    short made-up reply to whoever the offer is from."""
    who = str(idea.get("from") or "there").split()[0]
    what = str(idea.get("title") or idea.get("text") or "this").rstrip(".")
    return {"to": [str(idea.get("from") or "Dana Reyes")], "cc": [],
            "subject": "Re: " + what[:60],
            "body": f"Hi {who},\n\nThanks for the note about {what[:80].lower()}. I am on it and will send it over "
                    "today.\n\nBest,\nSam"}


def shaped(idea: Dict[str, Any]) -> Dict[str, Any]:
    if "would_do" in idea:
        out = dict(idea)
        out.setdefault("plan", plan_for(idea))
        out.setdefault("response", response_for(idea))
        return out
    kind = idea.get("kind") or "other"
    return {"response": idea["response"] if "response" in idea else response_for(idea),"rests_on": list(idea.get("refs") or []), "from": idea.get("from", ""), "asked": idea.get("asked", ""),
            "thing": idea.get("thing", {"reply": "message", "prep": "event", "work": "request"}.get(kind, "news")),
            "kind": kind, "title": idea.get("title", ""), "would_do": idea.get("text", ""),
            "task": idea.get("task", ""), "why_now": idea.get("why", ""), "needs": idea.get("needs", "yes"),
            "deadline": idea.get("deadline", ""), "more": idea.get("more", ""),
            "plan": list(idea.get("plan") or plan_for(idea)), **({"writes": list(idea["writes"])} if idea.get("writes")
                                                                  else {})}
