"""The approvals ledger the console's Approvals page shows under what is waiting.

The owner, 2026-12-20: "approvals should be a complete ledger of all approvals that had come in", "or
disapprove or comment or whatever", "it all needs to be logged here". Two records feed it, read as they
stand and never copied: the task ledger's approved, rejected and expired events (every ask for his yes that
was answered or ran out, on any surface), and the proof reviews (each Approve, Disapprove or Comment under a
proof). Newest first. No ids are served for display: `key` only tells one row from another.
"""
from __future__ import annotations

from typing import Any, Dict, List

from ..gate import cleantext
from .workstreams import _clean, _rows

ASK_VERDICTS = {"approved": "Approved", "rejected": "Declined", "expired": "Expired"}
PROOF_VERDICTS = {"approve": "Approved", "disapprove": "Disapproved", "comment": "Commented"}
CAP = 500


def _asks(store: Any, limit: int) -> List[Dict[str, Any]]:
    from .api import _surface_word
    rows = _rows(store,
                 "SELECT e.id, e.kind, e.text, e.created_at, r.summary, r.mode FROM task_events e "
                 "LEFT JOIN requests r ON r.id = e.request_id "
                 "WHERE e.kind IN ('approved','rejected','expired') AND e.request_id IS NOT NULL "
                 f"ORDER BY e.created_at DESC, e.id DESC LIMIT {int(limit)}")
    out = []
    for r in rows:
        title = cleantext.whole_sentences(_clean(r.get("summary")), 140)
        said = cleantext.whole_sentences(_clean(r.get("text")), 400)
        withheld = "[withheld]" in (title, said)
        out.append({"key": f"ask-{int(r['id'])}", "what": "Ask", "verdict": ASK_VERDICTS[str(r["kind"])],
                    "at": float(r["created_at"] or 0), "title": "" if withheld else title,
                    "said": "" if withheld else said, "withheld": withheld, "surface": _surface_word(r.get("mode"))})
    return out


def _proofs(store: Any, limit: int) -> List[Dict[str, Any]]:
    try:
        from ..gate import proofreview
        items = list(proofreview.items(store))
    except Exception:  # noqa: BLE001 - a store without proofs still has its asks
        return []
    out = []
    for item in items:
        title = cleantext.whole_sentences(_clean(item.get("caption") or item.get("about")), 140)
        for n, review in enumerate(item.get("reviews") or []):
            verdict = PROOF_VERDICTS.get(str(review.get("verdict") or ""))
            if not verdict:
                continue
            at = float(review.get("at") or item.get("approved_at") or item.get("at") or 0)
            said = cleantext.whole_sentences(_clean(review.get("words")), 400)
            withheld = "[withheld]" in (title, said)
            out.append({"key": f"proof-{item.get('id')}-{n}", "what": "Proof", "verdict": verdict, "at": at,
                        "title": "" if withheld else title, "said": "" if withheld else said,
                        "withheld": withheld,
                        "surface": "Console" if review.get("via") == "console" else "Telegram"})
    out.sort(key=lambda r: -r["at"])
    return out[:limit]


def ledger(store: Any, limit: int = 200) -> Dict[str, Any]:
    limit = max(1, min(int(limit or 200), CAP))
    rows = _asks(store, limit) + _proofs(store, limit)
    rows.sort(key=lambda r: -r["at"])
    return {"rows": rows[:limit]}
