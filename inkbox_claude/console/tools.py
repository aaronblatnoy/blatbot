"""The console's tool table (gate/toolclass.py): every tool with its class, argument rules and the permission that
applies; changes to a tool's class or rules, a class's permission, and a tool's own override. Every change is
recorded with who made it and when, from what to what, and takes effect at once."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..gate import toolchat, toolclass

BY = "console"


class ToolTableError(ValueError):
    """A request the table cannot take; its message is shown as given."""


def _row(r: Dict[str, Any]) -> Dict[str, Any]:
    return {**r, "label": toolchat.plain(r["tool"])}


def table(store: Any, *, tool: str = "", unclassified_only: bool = False, cls: str = "") -> Dict[str, Any]:
    rows = [_row(r) for r in toolclass.listing(store=store)]
    if tool:
        rows = [r for r in rows if r["tool"] == tool]
    if unclassified_only:
        rows = [r for r in rows if r["unclassified"]]
    if cls:
        rows = [r for r in rows if r["class"] == cls and not r["unclassified"]]
    return {"tools": rows, "classes": toolclass.class_settings(),
            "unclassified": sum(1 for r in rows if r["unclassified"])}


def changes(store: Any, limit: int = 200) -> Dict[str, Any]:
    return {"changes": toolclass.changes(max(1, min(int(limit or 200), 1000)), store=store)}


def _one(store: Any, tool: str) -> Dict[str, Any]:
    got = [r for r in toolclass.listing([tool], store=store) if r["tool"] == tool]
    return _row(got[0]) if got else {}


def set_class(store: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    tool = str(body.get("tool") or "").strip()
    if not tool:
        raise ToolTableError("tool is required")
    cls = body.get("class")
    rules = body.get("rules")
    if cls is None and rules is None:
        raise ToolTableError("give class, rules, or both")
    if rules is not None and not isinstance(rules, list):
        raise ToolTableError("rules must be a list")
    try:
        change = toolclass.set_class(tool, cls, rules=rules, kind=body.get("kind"), by=BY, store=store)
    except ValueError as exc:
        raise ToolTableError(str(exc)) from exc
    return {"tool": _one(store, tool), "change": change}


def remove_class(store: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    tool = str(body.get("tool") or "").strip()
    if not tool:
        raise ToolTableError("tool is required")
    change = toolclass.remove_class(tool, by=BY, store=store)
    return {"tool": _one(store, tool), "change": change}


def set_permission(store: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        change = toolclass.set_class_permission(str(body.get("class") or ""), str(body.get("permission") or ""),
                                                by=BY, store=store)
    except ValueError as exc:
        raise ToolTableError(str(exc)) from exc
    return {"classes": toolclass.class_settings(), "change": change}


def set_override(store: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    tool = str(body.get("tool") or "").strip()
    if not tool:
        raise ToolTableError("tool is required")
    if "permission" not in body:
        raise ToolTableError("permission is required (null clears the override)")
    value: Optional[str] = body.get("permission")
    try:
        change = toolclass.set_override(tool, None if value in (None, "") else str(value),
                                        rule=str(body.get("rule") or ""), by=BY, store=store)
    except ValueError as exc:
        raise ToolTableError(str(exc)) from exc
    return {"tool": _one(store, tool), "change": change}


ROUTES: List[str] = ["/console/api/tools", "/console/api/tools/changes", "/console/api/tools/class",
                     "/console/api/tools/class/remove", "/console/api/tools/permission", "/console/api/tools/override"]
