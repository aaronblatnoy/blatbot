"""Run-local file provenance, derived from tool calls, never from image pixels."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

RULE = (
    "Give the owner a local file with post_stored_file(path=..., caption=...); no mail workaround is needed. "
    "A screenshot or picture from a page, site or app must be captured from the real page with the browser "
    "screenshot tool. Never draw, render or compose an image and present it as a screenshot. If the page "
    "cannot be reached or signed in to, explain that and ask the owner; do not substitute. "
    "Before attaching or sending an empty picture or table to someone else (No deals, No results, "
    "Nothing to show), first tell the owner that it is empty."
)
KEY = "file_provenance"
EMPTY = re.compile(r"\b(?:no (?:deals|results|records|rows|items|data)|nothing to (?:show|display)|0 results)\b", re.I)
NOTICE = re.compile(EMPTY.pattern + r"|\bempty\b", re.I)
SHOT = re.compile(r"screen\s*shot", re.I)
PATH_KEYS = {"path", "file_path", "local_path", "saved_path", "output_path", "filename", "file",
             "files", "images", "attachments", "attachment_paths", "image_path", "output_file"}


def owner(req: Any, manager: Any) -> bool:
    for name in ("_asked_by_owner", "_is_owner_request"):
        fn = getattr(manager, name, None)
        try:
            if callable(fn) and fn(req):
                return True
        except (AttributeError, TypeError):
            pass
    return False


# The run's working folder, by request id. Kept here, not in the request's status: a request with nothing to
# record carries no trace of this module.
_CWD: dict[Any, str] = {}


def state(req: Any, *, create: bool = False) -> dict:
    """What is recorded for this request. Read-only callers get a detached dict when nothing is recorded yet;
    only a caller about to record something (create=True) attaches one to the request."""
    if req is None:
        return {}
    status = getattr(req, "status", None)
    found = status.get(KEY) if isinstance(status, dict) else None
    if isinstance(found, dict):
        found.setdefault("cwd", _CWD.get(getattr(req, "id", None), ""))
        return found
    fresh = {"files": {}, "cwd": _CWD.get(getattr(req, "id", None), "")}
    if create:
        if not isinstance(status, dict):
            req.status = status = {}
        status[KEY] = fresh
    return fresh


def save(req: Any, manager: Any) -> None:
    """Persist what was recorded. Recording is a side note to the call it follows: it never fails that call."""
    recorded = (getattr(req, "status", None) or {}).get(KEY)
    if not isinstance(recorded, dict) or not (recorded.get("files") or "page_empty" in recorded):
        return
    store = getattr(manager, "store", None)
    try:
        fresh = store.get_request(req.id)
        if fresh is not None:
            status = dict(fresh.status or {})
            status[KEY] = recorded
            store.set_state(req.id, fresh.state, status=status)
    except Exception:  # noqa: BLE001 - a store without these (or a failed write) must not break a send
        pass


def bind(req: Any, cwd: str) -> None:
    if req is not None and cwd:
        _CWD[getattr(req, "id", None)] = os.path.realpath(cwd)


def absolute(req: Any, value: str) -> str:
    if not os.path.isabs(value):
        cwd = state(req).get("cwd")
        if not cwd:
            return ""
        value = os.path.join(cwd, value)
    return os.path.realpath(value)


def digest(path: str) -> str:
    try:
        with open(path, "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except (OSError, ValueError):
        return ""


def paths(req: Any, value: Any, key: str = "") -> set[str]:
    found: set[str] = set()
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if isinstance(value, dict):
        for k, v in value.items():
            found.update(paths(req, v, k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            found.update(paths(req, v, key))
    elif isinstance(value, str):
        if key in PATH_KEYS and value and not value.startswith(("http:", "https:", "data:")):
            p = absolute(req, value)
            if p:
                found.add(p)
        # MCP text results often wrap JSON or quote a saved path in backticks.
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            found.update(paths(req, parsed))
        for p in re.findall(r"(?:^|[\s:])(/[^\s`\"'<>]+\.(?:png|jpe?g|webp|gif|svg|csv|html|pdf|mp4|txt|xlsx))(?=$|[\s`\"'])", value, re.I):
            found.add(absolute(req, p))
        for p in re.findall(r"[`\"']([^`\"'\n]+\.(?:png|jpe?g|webp|gif|svg|csv|html|pdf|mp4|txt|xlsx))[`\"']", value, re.I):
            if not p.startswith(("http:", "https:")):
                resolved = absolute(req, p)
                if resolved:
                    found.add(resolved)
    return found


def own_path(req: Any, value: str) -> str:
    p = absolute(req, value)
    cwd = state(req).get("cwd")
    if p and ((cwd and Path(p).is_relative_to(cwd)) or p in state(req).get("files", {})):
        return p
    from . import workactions
    if p and p in {os.path.realpath(f) for f in workactions.read_dirs(req)}:
        return p
    return ""


def to_owner(req: Any, manager: Any, tool: str, args: dict) -> bool:
    if tool == "mcp__host__post_stored_file":
        return owner(req, manager)
    if tool == "mcp__host__send_message":
        from . import outcomes
        try:
            return bool(outcomes.resolve(manager, req, args.get("to"), args.get("surface")).get("owner"))
        except (ValueError, AttributeError):
            return False
    from .jevagent import recipients_of
    from .executor import _is_owner_handle
    recipients = recipients_of(args)
    protected = getattr(getattr(manager, "executor", None), "protected", [])
    return bool(recipients) and all(_is_owner_handle(r, protected) for r in recipients)


def refusal(req: Any, manager: Any, tool: str, args: dict, *, from_owner: bool = False) -> str:
    if req is None or not (from_owner or owner(req, manager)):
        return ""
    from .jevagent import is_outbound_message
    short = tool.rsplit("__", 1)[-1].lower()
    if not (is_outbound_message(tool, args) or any(w in short for w in ("attach", "draft", "send", "post"))):
        return ""
    files = state(req).get("files", {})
    if not files:
        return ""
    targets = paths(req, args)
    description = json.dumps(args, default=str)
    for path in targets:
        info = files.get(path)
        if not info:
            # Copies into the store keep their provenance by content identity.
            sha = digest(path)
            info = next((v for v in files.values() if sha and v.get("sha256") == sha), {})
        image = bool(info.get("image")) or Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
        screenshot = SHOT.search(description)
        if image and screenshot and info:
            if info.get("source") == "generated" or (info.get("source") == "browser" and digest(path) != info.get("sha256")):
                return "Refused: this image was drawn or written by code, not captured from the real page. Take a browser screenshot; if the page is inaccessible, tell the owner and ask."
        if info.get("empty") and not info.get("notified") and not to_owner(req, manager, tool, args):
            return "Refused: this picture or table has no results. Tell the owner it is empty before attaching or sending it to someone else."
    return ""


CODE_TOOLS = {"bash", "execute_code", "run_code", "exec_command"}


def snapshot(req: Any, tool: str) -> dict[str, tuple[int, int]]:
    """Metadata only, in the run's working area, before/after local code writes."""
    cwd = state(req).get("cwd") if req is not None else None
    if not cwd or tool.rsplit("__", 1)[-1].lower() not in CODE_TOOLS:
        return {}
    result = {}
    for folder, dirs, files in os.walk(cwd, followlinks=False):
        dirs[:] = [d for d in dirs if d not in {".git", ".venv", "node_modules", "__pycache__"}
                   and not os.path.islink(os.path.join(folder, d))]
        for name in files:
            p = Path(folder) / name
            if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".csv", ".html", ".xlsx"}:
                continue
            try:
                if not p.is_symlink() and p.is_file():
                    st = p.stat()
                    result[str(p)] = (st.st_mtime_ns, st.st_size)
            except OSError:
                pass
    return result


def empty_data(value: Any) -> bool:
    if isinstance(value, dict):
        return any((k in {"rows", "results", "deals", "data"} and v == []) or empty_data(v)
                   for k, v in value.items())
    if isinstance(value, list):
        return any(empty_data(v) for v in value)
    return False


def note(req: Any, manager: Any, tool: str, args: dict, result: Any, *, before: dict | None = None) -> None:
    if req is None:
        return
    if hasattr(result, "model_dump"):
        result = result.model_dump()
    raw = json.dumps(result, default=str)
    if isinstance(result, dict) and (result.get("isError") or result.get("is_error") or result.get("ok") is False):
        return
    short = tool.rsplit("__", 1)[-1].lower()
    browser = tool == "mcp__playwright__browser_take_screenshot"
    generated = short in CODE_TOOLS | {"write", "edit"} or any(w in short for w in ("imagegen", "generate_image", "draw_image", "render"))
    download = "download" in short
    from .jevagent import is_outbound_message
    outbound = is_outbound_message(tool, args)
    if not (browser or generated or download or outbound or tool.startswith("mcp__playwright__")):
        return
    s = state(req, create=True)
    if tool.startswith("mcp__playwright__") and short in {"browser_snapshot", "browser_navigate", "browser_click", "browser_evaluate", "browser_tabs"}:
        s["page_empty"] = bool(EMPTY.search(raw)) or empty_data(result)
    if browser or generated or download:
        candidates = paths(req, result) | (paths(req, args) if browser or generated else set())
        if before is not None and generated:
            candidates.update(p for p, stamp in snapshot(req, tool).items() if before.get(p) != stamp)
        empty = (bool(EMPTY.search(json.dumps(args, default=str) + " " + raw))
                 or empty_data(args) or empty_data(result) or (browser and bool(s.get("page_empty"))))
        for p in candidates:
            sha = digest(p)
            if sha:
                s.setdefault("files", {})[p] = {"source": "browser" if browser else "generated" if generated else "download",
                                                "sha256": sha, "empty": empty, "notified": False,
                                                "image": browser or Path(p).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}}
    # A successful owner-facing tool response is evidence of disclosure, not a proposed message.
    if outbound and to_owner(req, manager, tool, args) and NOTICE.search(str(args.get("text") or args.get("body") or "")):
        if not any(w in raw.lower() for w in ("refused", "held", "could not", "nothing was sent", "unavailable")):
            pending = [(path, info) for path, info in s.get("files", {}).items()
                       if info.get("empty") and not info.get("notified")]
            notice = str(args.get("text") or args.get("body") or "")
            for path, info in pending:
                if len(pending) == 1 or Path(path).name in notice:
                    info["notified"] = True
    save(req, manager)
