"""`inkbox-claude connections ...`: this bot's own connection registry (gate/registry.py).

  list             every server, where it is defined and which scopes grant it (no secret values)
  import [NAME..]  copy servers from Claude Code's config into the registry; --replace refreshes
                   ones already there
  mac-sync         take in the MCP servers the owner's Mac sends as JSON on stdin ({"servers": {...},
                   "mac_home": "<the Mac's home folder>"}); each becomes a connection of this bot (gate/macsync.py).
                   --status shows what the last sync left; --dry-run maps and checks without saving
  check [--live]   build the old config (Claude Code's) and the new one (the registry, through the
                   claude_code adapter) and prove they are identical; --live also starts every
                   scoped server both ways and compares the tool names it serves

Run it in the bot's own environment (its env file, HOME and INSTANCE_PROFILE), as the service
does. Output carries server names and counts, never a secret value.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Dict, List

LIVE_CONCURRENCY = 6


def _print_list() -> int:
    from .gate import registry
    data = registry.listing()
    print(f"source: {data['source']}  servers: {data['counts']['servers']}  connected: {data['counts']['connected']}")
    for row in data["servers"]:
        print(f"{row['status']:9} {row['name']:22} {row['transport']:6} {row['tools']:4} tools  [{row['source']}]")
    return 0


def _print_import(names: List[str], replace: bool) -> int:
    from .gate import registry
    summary = registry.import_claude_json(names or None, replace=replace)
    print(f"imported {len(summary['imported'])}, kept {len(summary['kept'])}, refused {len(summary['refused'])} "
          f"(patient data), skipped {len(summary['skipped'])}; registry now {summary['servers']} servers, "
          f"{summary['secrets']} secret references")
    for key in ("imported", "kept", "skipped", "unknown"):
        if summary[key]:
            print(f"  {key}: {', '.join(summary[key])}")
    print(f"wrote {registry.servers_path()} and {registry.secrets_path()}")
    return 1 if summary["unknown"] else 0


async def _tools(cfg: Dict[str, Dict[str, Any]], names: List[str]) -> Dict[str, Any]:
    """Start each named server from `cfg` and list its tool names (or why it could not)."""
    from .gate import mcphttp
    from .gate.jevagent import ToolBox, pool
    out: Dict[str, Any] = {}
    gate = asyncio.Semaphore(LIVE_CONCURRENCY)

    async def one(box: Any, name: str) -> None:
        if name not in cfg:
            out[name] = "absent"
            return
        if not mcphttp.is_launchable(cfg[name]):
            out[name] = "not launchable"
            return
        async with gate:
            try:
                session = await asyncio.wait_for(box._session(name), 90)
                listed = await asyncio.wait_for(session.list_tools(), 45)
                out[name] = sorted(t.name for t in listed.tools)
            except Exception as exc:  # noqa: BLE001 - reported, compared like any other outcome
                out[name] = f"failed ({type(exc).__name__})"

    async with ToolBox(None, cfg) as box:
        await asyncio.gather(*(one(box, n) for n in names))
    for name in names:
        try:
            await pool().drop(name)
        except Exception:  # noqa: BLE001
            pass
    return out


def _live(report: Dict[str, Any]) -> Dict[str, Any]:
    from .gate import registry
    old = {n: c for n, c in registry.claude_json_servers().items()}
    new = registry.registry_config("claude_code")
    names = sorted({s for group in registry.scope_servers().values() for s in group
                    if s in old or s in new})

    async def both() -> tuple:
        before = await _tools(old, names)
        after = await _tools(new, names)
        return before, after
    before, after = asyncio.run(both())
    rows = []
    for name in names:
        a, b = before.get(name), after.get(name)
        same = a == b
        rows.append({"name": name, "same": same,
                     "tools": len(a) if isinstance(a, list) else 0,
                     "outcome": "listed" if isinstance(a, list) else str(a),
                     "after": "listed" if isinstance(b, list) else str(b)})
    live = {"servers": len(rows), "same": sum(1 for r in rows if r["same"]),
            "tool_names": sum(r["tools"] for r in rows if r["same"]),
            "listed": sum(1 for r in rows if r["same"] and r["outcome"] == "listed"),
            "rows": rows}
    live["ok"] = live["same"] == live["servers"]
    return live


def _print_check(live: bool, as_json: bool) -> int:
    from .gate import registry
    report = registry.check()
    if live:
        report["live"] = _live(report)
        report["ok"] = report["ok"] and report["live"]["ok"]
    if as_json:
        print(json.dumps(report, indent=1, sort_keys=True))
        return 0 if report["ok"] else 1
    if not report["registry"]:
        print(f"no registry yet at {registry.servers_path()}: run `inkbox-claude connections import` first")
    print(f"old (Claude Code config): {report['old_servers']} servers (+{report['refused_excluded']} patient-data "
          f"servers the registry refuses by rule)")
    print(f"new (registry, claude_code adapter): {report['new_servers']} servers")
    print(f"identical: {report['identical']} (byte-for-byte {report['exact']}); missing {len(report['missing'])}; "
          f"extra {len(report['extra'])}; differing {len(report['differ'])}")
    print(f"scopes: {report['scopes']} naming {report['scoped_servers']} servers; scopes resolving differently: "
          f"{len(report['scope_mismatch'])}; patient-data servers named by a scope: {len(report['refused_in_scopes'])}")
    for key in ("missing", "extra", "scope_mismatch", "refused_in_scopes", "refused_in_new"):
        if report[key]:
            print(f"  {key}: {', '.join(report[key])}")
    for name, fields in report["differ"].items():
        print(f"  differs: {name}: {', '.join(fields)}")
    if live:
        lv = report["live"]
        print(f"live: {lv['servers']} scoped servers started both ways; same outcome for {lv['same']}; "
              f"{lv['listed']} listed tools, {lv['tool_names']} tool names identical")
        for row in lv["rows"]:
            mark = "same" if row["same"] else "DIFF"
            print(f"  {mark} {row['name']}: {row['tools']} tools" if row["outcome"] == "listed"
                  else f"  {mark} {row['name']}: {row['outcome']} / {row['after']}")
    print(f"source in use: {report['source']} (mode {report['mode']})")
    print("EQUIVALENT" if report["ok"] else "NOT EQUIVALENT")
    return 0 if report["ok"] else 1


def _mac_status() -> int:
    from .gate import macsync
    rows = macsync.load()
    print(f"{len(rows)} servers from the Mac in {macsync.servers_path()}")
    for name, e in sorted(rows.items()):
        detail = f"{len(e.get('tools') or {})} tools" if e.get("status") == "connected" else (e.get("error") or "")
        print(f"{e.get('status', '?'):9} {name:24} {detail}")
    return 0


def _mac_sync(dry_run: bool) -> int:
    from .gate import macsync
    try:
        payload = json.load(sys.stdin)
        servers = payload.get("servers") if isinstance(payload, dict) else None
        if not isinstance(servers, dict):
            raise ValueError("no servers object")
    except Exception as exc:  # noqa: BLE001
        print(f"mac-sync: could not read the servers from stdin ({type(exc).__name__})", file=sys.stderr)
        return 2
    if dry_run:
        from .gate import registry
        mac_home = str(payload.get("mac_home") or "")
        for name, cfg in sorted(servers.items()):
            if not isinstance(cfg, dict):
                continue
            if registry.refused(name, cfg):
                print(f"refused   {name} (patient data)")
                continue
            held = macsync._held_elsewhere(name)
            mapped, why = macsync._map_cfg(name, cfg, mac_home)
            base = macsync._hand_set(name) if held and name in (registry.definitions() or {}) else None
            gain = macsync._describe_gain(macsync._gain(base, cfg, mac_home)) if base else ""
            if held and gain:
                print(f"gains     {name} ({gain}, if it still starts with every tool it has)")
                continue
            print(f"kept      {name} ({held})" if held else (f"ok        {name}" if mapped else f"skipped   {name}: {why}"))
        return 0
    summary = macsync.ingest(servers, mac_home=str(payload.get("mac_home") or ""))
    print(f"mac-sync: {len(summary['connected'])} connected, {len(summary['unchanged'])} unchanged, "
          f"{len(summary['failed'])} failed, {len(summary['skipped'])} skipped, {len(summary['kept'])} kept "
          f"(already set up here), {len(summary['refused'])} refused (patient data), {len(summary['removed'])} removed, {len(summary['gained'])} gained from the Mac")
    for key in ("connected", "unchanged", "kept", "refused", "removed"):
        if summary[key]:
            print(f"  {key}: {', '.join(summary[key])}")
    for key in ("failed", "skipped", "gained"):
        for name, why in sorted(summary[key].items()):
            print(f"  {key}: {name}: {why}")
    return 0


def run(args: Any) -> int:
    cmd = args.connections_command
    if cmd == "mac-sync":
        return _mac_status() if getattr(args, "status", False) else _mac_sync(bool(getattr(args, "dry_run", False)))
    if cmd == "list":
        return _print_list()
    if cmd == "import":
        return _print_import(list(args.names or []), bool(args.replace))
    if cmd == "check":
        return _print_check(bool(args.live), bool(args.json))
    print(f"unknown command {cmd}", file=sys.stderr)
    return 2
