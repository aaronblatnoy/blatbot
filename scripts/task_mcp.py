"""Blatbot's tasks from outside the gateway: read them and change them as the assistant's own runs do.

  MCP:  .venv/bin/python scripts/task_mcp.py --mcp                       (stdio; the tools below)
  CLI:  .venv/bin/python scripts/task_mcp.py task_read '{"task": "T12"}'  (one tool, its arguments as JSON)

The owner's coding harness on another machine reaches it over ssh, e.g. in ~/.claude.json:
  "blatbot-tasks": {"type": "stdio", "command": "ssh",
                    "args": ["<server>", "~/blatbot/app/.venv/bin/python ~/blatbot/app/scripts/task_mcp.py --mcp"]}

It holds no task logic and opens no database: every tool calls the running gateway's console API
(/console/api/tasks/...), so what listens for a change there (the to-do list, a task's card in memory) hears it, and
the change is recorded as the owner's. The gateway answers that API on its private network address only.

Where the gateway is: BLATBOT_CONSOLE_URL, else the dashboard's host and INKBOX_BRIDGE_PORT, from this process's
environment or by name from the gateway's own env file; else this machine and the default port.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TIMEOUT_S = 90.0        # the open list checks his mailboxes first, as it does for a run

_TASK = {"type": "string", "description": "the task: its T number (T12), its reference in the open list (E12), or the "
                                          "words of its title"}
_LINES = {"type": "array", "items": {"type": "string"}}
_PRIORITY = {"type": "string", "enum": ["urgent", "high", "normal", "low"]}


def _tool(name: str, description: str, properties: Dict[str, Any], *required: str) -> Dict[str, Any]:
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required)}}


TOOLS = [
    _tool("open_tasks", "List what is open on the owner's task lists right now, with each item's reference, deadline and "
          "priority. His mailboxes are checked first, so it can take half a minute.",
          {"workstream": {"type": "string", "description": "one of his lists by name; leave out for all of them"}}),
    _tool("task_read", "Read one task whole: where it came from, its state, deadline and priority, its progress note "
          "(what is done, what is left), its runs and its latest events.", {"task": _TASK}, "task"),
    _tool("task_update", "Change one task: keep its progress note (done, left), leave a note, set its deadline or "
          "priority, or close it on what shows it is finished or not his (state with why).", {
              "task": _TASK,
              "done": {**_LINES, "description": "what was finished, one short line each; added to the progress note"},
              "left": {**_LINES, "description": "everything still left, one short line each; replaces the list, [] when "
                                                "nothing is left"},
              "state": {"type": "string", "enum": ["done", "dropped", "open"],
                        "description": "done or dropped, with why; open puts back a list entry that has no task of its "
                                       "own (a task is reopened with task_reopen)"},
              "why": {"type": "string", "description": "for done or dropped: one line naming what shows it"},
              "note": {"type": "string", "description": "one line on where it stands"},
              "due": {"type": "string", "description": "'Friday', 'tomorrow' or '2027-01-04'; 'none' takes it off"},
              "priority": _PRIORITY}, "task"),
    _tool("task_make", "Make a new task on the owner's list. A deadline or priority said in the title is taken from it.", {
        "title": {"type": "string", "description": "what the task is, in plain words"},
        "due": {"type": "string", "description": "the day it is due, as 2027-01-04"},
        "priority": _PRIORITY}, "title"),
    _tool("task_close", "Close a task as done, on the owner's word. Its running work, waiting cards and timers are ended "
          "first.", {"task": _TASK}, "task"),
    _tool("task_drop", "Drop a task that will not be done, on the owner's word. Its running work, waiting cards and timers "
          "are ended first.", {"task": _TASK}, "task"),
    _tool("task_reopen", "Open a closed or dropped task again.", {"task": _TASK}, "task"),
]
_BY_NAME = {t["name"]: t for t in TOOLS}


def base_url() -> str:
    given = (os.getenv("BLATBOT_CONSOLE_URL") or "").strip().rstrip("/")
    if given:
        return given
    from inkbox_claude import instances
    from inkbox_claude.config import DEFAULT_PORT
    port = os.getenv("INKBOX_BRIDGE_PORT") or instances._env_value(
        instances.user_home() / "blatbot" / ".env", "INKBOX_BRIDGE_PORT") or DEFAULT_PORT
    return f"http://{instances._tailnet_host()}:{int(port)}"


def http(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One call to the console API: its JSON answer, or {"error": a plain line}. A change names the gateway's own
    origin, which is what the console's check on every change asks for."""
    base = base_url()
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Origin": base})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            return {"error": str(json.loads(exc.read())["error"])}
        except (ValueError, KeyError, TypeError):
            return {"error": f"The gateway refused the call ({exc.code})."}
    except (OSError, ValueError) as exc:
        late = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
        return {"error": "The gateway did not answer in time; read the task before trying a change again." if late
                else "The gateway could not be reached."}


def call(name: str, args: Dict[str, Any]) -> tuple[str, bool]:
    """(the answer as plain text, whether it went through) for one tool."""
    tool = _BY_NAME.get(name)
    if tool is None:
        return "Unknown tool.", False
    missing = [k for k in tool["inputSchema"]["required"] if not str(args.get(k) or "").strip()]
    if missing:
        return f"Say the {missing[0]}.", False
    args = {k: v for k, v in args.items() if k in tool["inputSchema"]["properties"] and v is not None}
    if name in ("open_tasks", "task_read"):
        got = http("GET", "/console/api/tasks/read" + ("?" + urlencode(args) if args else ""))
    elif name == "task_update":
        got = http("POST", "/console/api/tasks/update", args)
    elif name == "task_make":
        if "due" in args:
            args["due_at"] = args.pop("due")
        got = http("POST", "/console/api/tasks/create", args)
    else:
        got = http("POST", "/console/api/tasks/state", {"task": args["task"], "action": name.removeprefix("task_")})
    if got.get("error"):
        return str(got["error"]), False
    return str(got.get("said") or "The gateway gave no answer."), bool(got.get("ok"))


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def serve() -> None:
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue                      # notifications need no answer
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
            _send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": ver, "capabilities": {"tools": {}},
                "serverInfo": {"name": "blatbot-tasks", "version": "1"}}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            p = msg.get("params") or {}
            text, ok = call(str(p.get("name") or ""), p.get("arguments") or {})
            _send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": text}], **({} if ok else {"isError": True})}})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}})


if __name__ == "__main__":
    if sys.argv[1:] == ["--mcp"]:
        serve()
    elif sys.argv[1:2] and sys.argv[1] in _BY_NAME:
        print(call(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {})[0])
    else:
        print(__doc__)
