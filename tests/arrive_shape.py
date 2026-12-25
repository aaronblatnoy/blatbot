"""The one decision on arriving items in its declared structure (gate/arrive.py ITEM_FIELDS), built from short
fixture dicts, and a stub model that answers with it and counts its calls. Fictional data only."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from tests.suggest_shape import shaped

_VERDICT = {"act": ("card", True), "tell": ("info", False), "skip": ("nothing", False)}


def decision(key: str, outcome: str = "nothing", *, prepare: bool = False, offer: Optional[Dict[str, Any]] = None,
             todo: str = "none", direct: bool = False, why: str = "", **reading: Any) -> Dict[str, Any]:
    out = {"key": key, "outcome": outcome, "prepare": prepare, "kind": "", "task": "", "work": False,
           "doable": False, "action": "", "action_repo": False, "open": "", "goal": None,
           "offer": shaped(offer) if offer is not None else None, "todo": todo, "direct_ask": direct, "why": why,
           # What is asked, by type (gate/asks.py). Tests about something else state only words; tests/test_signal_asks.py
           # is about work.
           "asks": [ask("Answer him", "words")] if direct else []}
    out.update(reading)
    return out


def ask(what: str, type: str = "deliver", *, needs: str = "", repo: bool = False, at: str = "") -> Dict[str, Any]:
    return {"what": what, "type": type, "needs": needs, "repo": repo, "at": at}


def from_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """A reading row in the old act/tell/skip words, as the one decision says it: act is a card with the work
    prepared first (its offer is what the card says if it cannot be), tell is info, skip is nothing."""
    verdict = str(row.get("verdict") or "skip")
    outcome, prep = _VERDICT.get(verdict, ("nothing", False))
    reading = {k: row[k] for k in ("kind", "task", "work", "doable", "action", "action_repo", "open", "goal")
               if k in row}
    if isinstance(reading.get("goal"), str) and reading["goal"].isdigit():
        reading["goal"] = int(reading["goal"])
    offer = None
    if outcome == "card":
        task = str(row.get("task") or "Do it")
        offer = {"kind": "work", "title": task[:60], "text": task, "task": task, "why": "it arrived"}
    return decision(str(row.get("key")), outcome, prepare=prep, offer=offer, **reading)


def answer(rows: List[Dict[str, Any]]) -> str:
    return json.dumps({"items": [r if "outcome" in r else from_row(r) for r in rows]})


class Model:
    """A stub decision model: answers each call with the next of `answers` (the last one repeats), counts calls."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.calls: List[tuple] = []

    async def __call__(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        if isinstance(self.answers[min(len(self.calls), len(self.answers)) - 1], Exception):
            raise self.answers[min(len(self.calls), len(self.answers)) - 1]
        return self.answers[min(len(self.calls), len(self.answers)) - 1]


def prompt_keys(prompt: str) -> List[str]:
    """The item keys the one decision was asked about (its prompt's JSON body)."""
    for part in prompt.split("\n\n"):
        if part.startswith("{"):
            try:
                return [str(i["key"]) for i in json.loads(part)["items"]]
            except Exception:  # noqa: BLE001
                continue
    return []


def prompt_body(prompt: str) -> Dict[str, Any]:
    for part in prompt.split("\n\n"):
        if part.startswith("{"):
            try:
                return json.loads(part)
            except Exception:  # noqa: BLE001
                continue
    return {}


def _clean(row: Dict[str, Any]) -> Dict[str, Any]:
    from inkbox_claude.gate import prepare
    row = dict(row)
    if str(row.get("kind") or "") not in prepare.KINDS:
        row["kind"] = "other"
    if str(row.get("open") or "") not in ("fold", "none", "new", ""):
        row.pop("open", None)
    return row


def rows_model(rows: Any):
    """A stub decision model that answers from reading rows in the old act/tell/skip words (a list, or a callable
    returning one, or a JSON string of {"items": [...]}): rows for keys it was not asked about are dropped and a
    key it was asked about with no row is nothing. The calls are kept on `.calls`."""
    calls: List[tuple] = []

    async def call(system: str, prompt: str) -> str:
        calls.append((system, prompt))
        got = rows(system, prompt) if callable(rows) else rows
        if hasattr(got, "__await__"):
            got = await got
        if isinstance(got, str):
            try:
                got = json.loads(got).get("items") or []
            except Exception:  # noqa: BLE001
                return got
        keys = prompt_keys(prompt)
        by_key: Dict[str, Dict[str, Any]] = {}
        for r in got or []:
            if isinstance(r, dict) and str(r.get("key")) in keys and str(r.get("key")) not in by_key:
                by_key[str(r["key"])] = r if "outcome" in r else from_row(_clean(r))
        return json.dumps({"items": [by_key.get(k) or decision(k) for k in keys]})
    call.calls = calls  # type: ignore[attr-defined]
    return call
