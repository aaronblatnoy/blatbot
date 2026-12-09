"""Each bot's own registry of connections: every MCP server it can reach, independent of
the agent harness that runs it.

A bot's hand-set servers used to exist only as entries in Claude Code's config file
(~/.claude.json under the bot's HOME). The registry is the bot's own list of them, built per
bot: for each server, how it starts (a command or a URL), its title and logo, which of the
bot's scopes grant its tools, and where it came from. It never carries a secret value: only
the names of the env variables and headers a server is started with.

`entries()` is the list the console's Connections page and bot card read (GET
<api_base>/connections, under "registry"). Connections Aaron adds from the console or a chat
(gate/connections.py) are listed with it, marked "added".
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# Where a server's definition came from.
SOURCE_CLAUDE_CODE = "claude_code_config"   # Claude Code's own config, ~/.claude.json
SOURCE_ADDED = "added"                      # added by Aaron (gate/connections.py)

# In-process servers every run has; they are part of the gateway, not connections.
IN_PROCESS = ("inkbox", "host")


def claude_json_path() -> str:
    return os.path.expanduser("~/.claude.json")


def claude_json_servers() -> Dict[str, Dict[str, Any]]:
    """Claude Code's mcpServers for this bot's HOME, exactly as written. {} when absent or damaged."""
    path = claude_json_path()
    try:
        with open(path, encoding="utf-8") as fh:
            servers = (json.load(fh) or {}).get("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError("mcpServers is not an object")
        return dict(servers)
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001 - a damaged user config must never break the gate
        logger.warning("[registry] could not read MCP servers from %s: %s", path, exc)
        return {}


def transport(cfg: Dict[str, Any]) -> str:
    kind = str(cfg.get("type") or "").strip().lower()
    if kind:
        return kind
    return "http" if cfg.get("url") and not cfg.get("command") else "stdio"


def refused(name: str, cfg: Dict[str, Any]) -> bool:
    """Patient-data servers never enter this assistant (gate/connections.py's rule): judged by
    the name and how the server starts, never by its secret values."""
    from . import connections
    return connections.blocked(name, cfg.get("command"), cfg.get("args"), cfg.get("url"))


def scope_index() -> Dict[str, Dict[str, Any]]:
    """For each server named by this bot's scopes: the scopes that grant it and its tool names."""
    from . import scopes as sc
    out: Dict[str, Dict[str, Any]] = {}
    for scope, spec in sc.SCOPES.items():
        tools = [str(t) for t in (spec.get("tools") or [])]
        names = {t.split("__")[1] for t in tools if t.startswith("mcp__") and len(t.split("__")) >= 3}
        if spec.get("server"):
            names.add(str(spec["server"]))
        for srv in names:
            row = out.setdefault(srv, {"scopes": [], "tools": []})
            row["scopes"].append(scope)
            row["tools"].extend(t for t in tools if t.startswith(f"mcp__{srv}__"))
    for row in out.values():
        row["tools"] = list(dict.fromkeys(row["tools"]))
    return out


def _row(name: str, cfg: Dict[str, Any], source: str, index: Dict[str, Dict[str, Any]],
         meta: Dict[str, str]) -> Dict[str, Any]:
    granted = index.get(name) or {"scopes": [], "tools": []}
    kind = transport(cfg)
    return {
        "name": name,
        "title": meta.get("title") or name.replace("-", " ").title(),
        "logo": meta.get("logo", ""),
        "transport": kind,
        "source": source,
        "env_keys": sorted((cfg.get("env") or {}).keys()) if kind == "stdio" else [],
        "header_keys": sorted((cfg.get("headers") or {}).keys()) if kind != "stdio" else [],
        "scopes": sorted(granted["scopes"]),
        "tools": len(granted["tools"]),
        # Granted by a scope: a run can load it. Unscoped: defined, but no scope grants it yet.
        "status": "connected" if granted["tools"] else "unscoped",
    }


def entries() -> List[Dict[str, Any]]:
    """Every connection this bot has, for display. No secret values, only key names."""
    from . import connections
    index = scope_index()
    rows: List[Dict[str, Any]] = []
    for name, cfg in sorted(claude_json_servers().items()):
        if not isinstance(cfg, dict) or name in IN_PROCESS or refused(name, cfg):
            continue
        rows.append(_row(name, cfg, SOURCE_CLAUDE_CODE, index, connections.BUILTIN_META.get(name, {})))
    seen = {r["name"] for r in rows}
    for name, e in sorted(connections.load().items()):
        if name in seen:
            continue
        cfg = {"type": "http" if e.get("url") else "stdio", "url": e.get("url"), "command": e.get("command")}
        row = _row(name, cfg, SOURCE_ADDED, index, {"title": e.get("title") or name, "logo": e.get("logo") or ""})
        row["status"] = e.get("status") or row["status"]
        rows.append(row)
    return rows


def listing() -> Dict[str, Any]:
    """The registry as the connections API returns it."""
    rows = entries()
    return {"source": SOURCE_CLAUDE_CODE, "servers": rows,
            "counts": {"servers": len(rows), "connected": sum(1 for r in rows if r["status"] == "connected")}}
