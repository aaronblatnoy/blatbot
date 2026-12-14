"""In-process check of connections on a live instance (run on the server with the instance's env).

  python scripts/check_connections_live.py console <base-url> <origin>   add/remove through the console API
  python scripts/check_connections_live.py chat                           add/remove through the chat tools

Both add the throwaway server in tests/fixtures (two tools, no network), show it in the registry
with its tools resolved, call one of its tools the way a run does, and remove it again. Nothing
is sent to anyone.
"""

from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

FIXTURE = str(Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "throwaway_mcp.py")
NAME = "zz-throwaway-check"


def run_uses_it() -> str:
    from inkbox_claude.gate import connections, scopes as sc
    from inkbox_claude.gate.jevagent import ToolBox, mcp_config_from_claude_json, pool
    connections.apply(force=True)
    rd, wr = connections.scope_names(NAME)
    tools = sc.tools_for([rd, wr])
    sysname = f"conn_{NAME.replace('-', '_')}"

    async def go():
        box = ToolBox(None, mcp_config_from_claude_json())
        out = await box.call(f"mcp__{NAME}__lookup_note", {"title": "check"})
        await pool().drop(NAME)
        return out
    out = asyncio.run(go())
    return (f"scopes {rd}={sc.SCOPES[rd]['tools']} {wr}={sc.SCOPES[wr]['tools']} read={sc.SCOPES[rd]['read']}/{sc.SCOPES[wr]['read']}; "
            f"system {sysname} offered={sysname in sc.available_systems()}; tools_for has lookup="
            f"{f'mcp__{NAME}__lookup_note' in tools}; run call -> {str(out)[:80]!r}")


def console(base: str, origin: str) -> None:
    def call(path: str, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Origin": origin},
                                     method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read() or b"{}")
    res = call("/connections/add", {"name": NAME, "title": "Throwaway check", "command": sys.executable, "args": [FIXTURE]})
    print("console add ->", res["status"], res.get("tools"), "tools")
    row = next((c for c in call("/connections")["added"] if c["name"] == NAME), None)
    print("console listing ->", row and (row["status"], [t["name"] for t in row["tools"]]))
    print("run ->", run_uses_it())
    print("console test ->", call("/connections/test", {"name": NAME})["status"])
    print("console remove ->", call("/connections/remove", {"name": NAME})["status"])
    print("after remove, listed ->", any(c["name"] == NAME for c in call("/connections")["added"]))
    from inkbox_claude.gate import connections, scopes as sc
    connections.apply(force=True)
    print("after remove, scopes left ->", [s for s in connections.scope_names(NAME) if s in sc.SCOPES])


def chat() -> None:
    from inkbox_claude.gate import connections
    from inkbox_claude.gate.jevagent import ToolBox, mcp_config_from_claude_json
    box = ToolBox(None, mcp_config_from_claude_json(), is_commander=True, request=SimpleNamespace(id=None, chat_id=""))
    out = asyncio.run(box.call("mcp__host__connection_add", {"name": NAME, "title": "Throwaway check",
                                                              "command": f"{sys.executable} {FIXTURE}"}))
    print("chat add ->", str(out)[:120])
    print("registry ->", connections.load().get(NAME, {}).get("status"), sorted(connections.load().get(NAME, {}).get("tools") or {}))
    print("run ->", run_uses_it())
    stranger = ToolBox(None, mcp_config_from_claude_json(), is_commander=False,
                       manager=SimpleNamespace(_asked_by_owner=lambda r: False), request=SimpleNamespace(id=5, chat_id="tg:1"))
    print("someone else removes ->", str(asyncio.run(stranger.call("mcp__host__disconnect_connection", {"name": NAME})))[:90])
    print("blocked ->", str(asyncio.run(box.call("mcp__host__connection_add", {"service": "availity"})))[:90])
    print("chat list ->", str(asyncio.run(box.call("mcp__host__connections_list", {})))[:160].replace("\n", " | "))
    print("chat remove ->", str(asyncio.run(box.call("mcp__host__disconnect_connection", {"name": NAME})))[:90])
    from inkbox_claude.gate import scopes as sc
    connections.apply(force=True)
    print("after remove, in registry ->", NAME in connections.load(), "| scopes left ->",
          [s for s in connections.scope_names(NAME) if s in sc.SCOPES], "| server left ->", NAME in connections.mcp_servers())


if __name__ == "__main__":
    if sys.argv[1] == "console":
        console(sys.argv[2], sys.argv[3])
    else:
        chat()
