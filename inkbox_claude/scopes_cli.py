"""`inkbox-claude scopes ...`: list, check and sync the capability registry."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Dict, List


def _print_list() -> int:
    from .gate import scopes as sc
    for sysname, desc in sc.SCOPE_TREE_SYSTEMS.items():
        print(f"{sysname}: {desc[:90]}")
        for g in sc.SCOPE_TREE_ALWAYS.get(sysname, []):
            print(f"    always -> {g} ({len(sc.SCOPES[g]['tools'])} tools)")
        for leaf, (q, grants) in sc.SCOPE_TREE_LEAVES.get(sysname, {}).items():
            print(f"    {leaf}? -> {', '.join(grants)}")
    print()
    for name, v in sc.SCOPES.items():
        kind = "read " if v.get("read") else "write"
        src = f"server {v['server']} patterns {v['include']}" if v.get("server") and v.get("include") else "explicit"
        print(f"{kind} {name:24} {len(v['tools']):3} tools  [{src}]")
    return 0


def _print_check() -> int:
    from .gate import scopes as sc
    problems = sc.registry_problems()
    for p in problems:
        print("PROBLEM:", p)
    print("ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


async def _sync(servers: List[str], hints: Dict[str, Dict[str, Dict[str, bool]]] | None = None) -> Dict[str, Dict[str, str]]:
    """Each server's tools with their descriptions; each tool's stated MCP annotations go into `hints`
    (server -> tool -> {"destructiveHint": ..., "readOnlyHint": ...}) when given."""
    from .gate.jevagent import ToolBox, mcp_config_from_claude_json
    from .gate.scopes import hints_of
    cfg = mcp_config_from_claude_json()
    resolved: Dict[str, Dict[str, str]] = {}
    async with ToolBox(None, cfg) as box:
        for name in servers:
            if name not in cfg:
                print(f"FAIL {name}: not in this bot's connection registry (inkbox-claude connections import {name})", file=sys.stderr)
                continue
            from .gate import mcphttp
            if not mcphttp.is_launchable(cfg[name]):
                print(f"SKIP {name}: neither a command nor a url (type={cfg[name].get('type')})", file=sys.stderr)
                continue
            try:
                s = await asyncio.wait_for(box._session(name), 60)
                r = await asyncio.wait_for(s.list_tools(), 30)
                resolved[name] = {f"mcp__{name}__{t.name}": " ".join((t.description or "").split())[:400] for t in r.tools}
                if hints is not None:
                    hints[name] = {f"mcp__{name}__{t.name}": h for t in r.tools
                                   for h in [hints_of(getattr(t, "annotations", None))] if h}
                print(f"OK   {name}: {len(resolved[name])} tools"
                      + (f", {_hint_counts(hints[name])}" if hints is not None and hints.get(name) else ""))
            except Exception as exc:  # noqa: BLE001
                print(f"FAIL {name}: {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr)
    return resolved


def _hint_counts(tools: Dict[str, Dict[str, bool]]) -> str:
    d = sum(1 for h in tools.values() if h.get("destructiveHint") is True)
    r = sum(1 for h in tools.values() if h.get("readOnlyHint") is True)
    return f"{d} marked destructive, {r} marked read-only"


def _registry_servers(reg: Dict[str, Any]) -> List[str]:
    return sorted({str(v["server"]) for v in (reg.get("scopes") or {}).values() if v.get("server") and not v.get("tools")}
                  | {t.split("__")[1] for v in (reg.get("scopes") or {}).values() for t in (v.get("tools") or [])
                     if t.startswith("mcp__") and t.split("__")[1] not in ("inkbox", "host")})


def _write_hints(fresh: Dict[str, Dict[str, Dict[str, bool]]]) -> None:
    """Record the servers' annotations next to the registry; a server that could not be reached
    keeps what was recorded for it before."""
    from .gate import scopes as sc
    try:
        with open(sc.ANNOTATIONS_PATH, encoding="utf-8") as fh:
            kept = json.load(fh) or {}
    except (FileNotFoundError, ValueError, OSError):
        kept = {}
    kept = kept if isinstance(kept, dict) else {}
    kept.update(fresh)
    with open(sc.ANNOTATIONS_PATH, "w", encoding="utf-8") as fh:
        json.dump(kept, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"wrote {sc.ANNOTATIONS_PATH}")


def _do_annotations() -> int:
    """Only the tools' annotations: the resolved tool list is left exactly as it is."""
    from .gate import scopes as sc
    servers = _registry_servers(sc.load_registry())
    print("reading annotations from", ", ".join(servers))
    hints: Dict[str, Dict[str, Dict[str, bool]]] = {}
    asyncio.run(_sync(servers, hints))
    _write_hints(hints)
    return 0


def _do_sync(host_only: bool = False) -> int:
    from .gate import scopes as sc
    reg = sc.load_registry()
    servers = _registry_servers(reg)
    print("resolving", ", ".join(servers))
    hints: Dict[str, Dict[str, Dict[str, bool]]] = {}
    fresh = {} if host_only else asyncio.run(_sync(servers, hints))
    if not host_only:
        _write_hints(hints)
    from .gate.jevagent import VIRTUAL_TOOLS
    fresh['host'] = {name: 'Local host capability.' for spec in (reg.get('scopes') or {}).values()
                     for name in spec.get('tools') or [] if name.startswith('mcp__host__')}
    fresh['host']['mcp__host__telegram_send'] = VIRTUAL_TOOLS['mcp__host__telegram_send']['description']
    resolved: Dict[str, Any] = dict(sc._load_resolved_raw())
    resolved.update(fresh)
    with open(sc.RESOLVED_PATH, "w", encoding="utf-8") as fh:
        json.dump(resolved, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"wrote {sc.RESOLVED_PATH}")
    scopes = sc.build_scopes(reg, {k: list(v) for k, v in resolved.items()})
    rc = 0
    for name, v in scopes.items():
        if v.get("server") and not v["tools"]:
            print(f"PROBLEM: scope {name} resolved to no tools on {v['server']}", file=sys.stderr)
            rc = 1
        elif v.get("server"):
            print(f"{name:24} {len(v['tools']):3} tools: " + ", ".join(t.split('__')[-1] for t in v["tools"])[:200])
    # explicit tool lists: warn when the live server no longer exposes a tool
    for name, v in scopes.items():
        if v.get("tools") and not v.get("server"):
            for t in v["tools"]:
                srv = t.split("__")[1] if t.startswith("mcp__") else None
                if srv in resolved and t not in resolved[srv]:
                    print(f"WARN: scope {name} lists {t}, which {srv} does not expose", file=sys.stderr)
    return rc


def run(args: Any) -> int:
    if args.scopes_command == "list":
        return _print_list()
    if args.scopes_command == "check":
        return _print_check()
    if args.scopes_command == "sync":
        return _do_sync(host_only=getattr(args, "host_only", False))
    if args.scopes_command == "annotations":
        return _do_annotations()
    return 2
