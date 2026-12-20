"""MCP servers the owner adds on his Mac, mirrored here with no manual step.

The Mac's sync agent (deploy/mac/blatbot-sync) sends the user-scope `mcpServers` of Claude Code
(~/.claude.json and its settings files) to `inkbox-claude connections mac-sync` over ssh, whenever
they change. This module turns each one into a connection of this bot, the same way a connection
added from the console is (gate/connections.py): a read scope and a write scope in the scope tree,
tool names resolved by starting the server, launched live by a run. Nothing is edited by hand and
nothing is imported; a server removed on the Mac disappears here on the next sync.

Where things live (CONNECTIONS_HOME/mac, directory 0700):
  servers.json  one entry per server: its definition (secret values replaced by references), its
                status (connected, failed, skipped), the reason it is not connected, its resolved
                tools. No secret value.
  secrets.json  the referenced values, 0600. Never logged or printed.

Rules:
  - A server this bot already has (its registry, scopes.yaml, a console connection) is never
    replaced: the hand-set one keeps what is specific to this machine (command, paths, ports, its
    own extra tool groups and settings). When the Mac's definition of a hand-set registry server
    offers more, it GAINS that much and nothing else: the Mac's extra tool groups (`--tools ...`)
    and the sign-in it carries that this machine's lacks (credential env values and headers, kept
    in secrets.json). Nothing is ever removed from the hand-set server. The merged server must
    start here and offer every tool the hand-set one offered, or the hand-set one is kept as it
    is. The tools it gains are scoped like any synced server's (owner-only `conn_<name>_*`).
    A hand-set server the Mac adds nothing to is reported as kept.
  - Patient-data servers (AdvancedMD, Availity, the clinic's Google Workspace) are never taken in.
  - Mac paths are mapped to this machine's home. A server whose command, file or app only exists on
    the Mac is skipped with the reason, and tried again whenever its definition changes.
  - A server is connected only after it was started here and answered with its tools.
  - Its scopes are the default ones for a connection: `conn_<name>_read` (offered with the system)
    and `conn_<name>_write` (asked for), both explicit_only and in no role.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

NAME_OK = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
RETRY_FAILED_S = 3600          # a server that would not start is tried again after an hour, sooner if it changed
PROBE_TIMEOUT_S = 75
PROBE_CONCURRENCY = 4
_MAC_ONLY = re.compile(r"(^/Applications/|\.app/Contents/|^/System/|^/Library/|^/Volumes/)")

_cache: Dict[str, Any] = {"mtime": None, "data": None}


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def store_dir() -> Path:
    from . import connections
    return connections.home() / "mac"


def servers_path() -> Path:
    return store_dir() / "servers.json"


def secrets_path() -> Path:
    return store_dir() / "secrets.json"


def mtime() -> float:
    try:
        return os.stat(servers_path()).st_mtime
    except OSError:
        return 0.0


def load() -> Dict[str, Dict[str, Any]]:
    """name -> entry, as last synced. {} when nothing was ever synced or the file is damaged."""
    m = mtime()
    if _cache["data"] is not None and _cache["mtime"] == m:
        return _cache["data"]
    try:
        with open(servers_path(), encoding="utf-8") as fh:
            data = json.load(fh) or {}
        out = {str(k): dict(v) for k, v in (data.get("servers") or {}).items() if isinstance(v, dict)}
    except FileNotFoundError:
        out = {}
    except Exception as exc:  # noqa: BLE001 - a damaged file must never break the gate
        logger.warning("[macsync] could not read %s: %s", servers_path(), type(exc).__name__)
        out = {}
    _cache.update({"mtime": m, "data": out})
    return out


def _secrets() -> Dict[str, str]:
    try:
        with open(secrets_path(), encoding="utf-8") as fh:
            values = (json.load(fh) or {}).get("values") or {}
        return {str(k): str(v) for k, v in values.items()}
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[macsync] could not read %s: %s", secrets_path(), type(exc).__name__)
        return {}


def _save(entries: Dict[str, Dict[str, Any]], secrets: Dict[str, str]) -> None:
    from . import connections
    connections._write_private(secrets_path(), json.dumps({"version": 1, "values": secrets}, indent=1,
                                                         sort_keys=True) + "\n")
    connections._write_private(servers_path(), json.dumps({"version": 1, "servers": entries}, indent=1,
                                                         sort_keys=True) + "\n")
    _cache.update({"mtime": None, "data": None})


# ---------------------------------------------------------------------------
# What the rest of the gate reads
# ---------------------------------------------------------------------------


def names() -> List[str]:
    return sorted(load())


def entries() -> Dict[str, Dict[str, Any]]:
    """The connected servers shaped like gate/connections.py's entries (for its scope merge)."""
    out: Dict[str, Dict[str, Any]] = {}
    for name, e in load().items():
        tools = e.get("tools") or {}
        if e.get("status") != "connected" or not tools:
            continue
        out[name] = {"name": name, "title": e.get("title") or name.replace("-", " ").title(),
                     "about": e.get("about") or f"an MCP server from {_OWNER_FIRST}'s Mac setup ({len(tools)} tools)",
                     "tools": tools, "status": "connected", "source": "mac"}
    return out


def mcp_servers() -> Dict[str, Dict[str, Any]]:
    """Launch configs (secrets resolved) of every connected server, as a Claude Code mcpServers entry."""
    from . import registry
    secrets = _secrets()
    out: Dict[str, Dict[str, Any]] = {}
    for name, e in load().items():
        if e.get("status") != "connected" or not e.get("tools") or not e.get("definition"):
            continue
        try:
            out[name] = registry.to_claude_code(registry.resolve(e["definition"], secrets))
        except registry.MissingSecret as exc:
            logger.warning("[macsync] %s left out: secret %s is missing", name, exc.ref)
    return out


def register_secrets() -> None:
    """Every stored value is masked in logs from the start."""
    try:
        from .. import logredact
        for v in _secrets().values():
            if v:
                logredact.add_secret(v)
    except Exception:  # noqa: BLE001
        pass


def apply_gains(servers: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The hand-set launch configs (a harness's mcpServers) with what the Mac's definitions add to
    them merged in (_merge): tool groups and sign-in only, never a removal. Every other server, and
    every hand-set server the Mac adds nothing to, is returned exactly as it came."""
    from . import registry
    gained = {n: e for n, e in load().items() if e.get("augments") and e.get("status") == "connected"}
    if not gained:
        return servers
    secrets = _secrets()
    out = dict(servers)
    for name, e in gained.items():
        if name not in out:
            continue
        try:
            out[name] = _merge(out[name], _resolve_gain(e.get("gain") or {}, secrets))
        except registry.MissingSecret as exc:
            logger.warning("[macsync] %s keeps its hand-set config: secret %s is missing", name, exc.ref)
    return out


def capability_lines() -> List[str]:
    return [f"{e['title']} (a server from {_OWNER_FIRST}'s Mac setup): {e['about']}; read it, and change it with {_OWNER_FIRST}'s "
            "yes for anything destructive." for e in entries().values()]


# ---------------------------------------------------------------------------
# Mapping a Mac server entry onto this machine
# ---------------------------------------------------------------------------


def _service_path() -> str:
    home = str(Path.home())
    return os.pathsep.join([os.environ.get("PATH", ""), f"{home}/.local/bin", f"{home}/bin", "/usr/local/bin"])


def _map_text(text: str, mac_home: str) -> str:
    if mac_home and mac_home in text:
        text = text.replace(mac_home, str(Path.home()))
    return text


def _is_path_like(value: str) -> bool:
    return value.startswith("/") and "\n" not in value and " " not in value.strip()


def _map_cfg(name: str, cfg: Dict[str, Any], mac_home: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The entry as it would start on this machine, or (None, why not). Pure: nothing is started."""
    out = json.loads(json.dumps(cfg))
    kind = str(out.get("type") or ("http" if out.get("url") and not out.get("command") else "stdio")).lower()
    if kind in ("http", "sse"):
        url = str(out.get("url") or "")
        if not url:
            return None, "no url"
        return out, ""
    command = _map_text(str(out.get("command") or ""), mac_home)
    if not command:
        return None, "no command"
    if _MAC_ONLY.search(command):
        return None, f"a Mac application ({os.path.basename(command)})"
    args = [_map_text(str(a), mac_home) if isinstance(a, str) else a for a in (out.get("args") or [])]
    if os.path.basename(command) == "ssh" and any(_SERVER_NAME in str(a) for a in args):
        return None, f"it reaches {_SERVER_NAME} over ssh, which is this machine"
    path = _service_path()
    if os.path.isabs(command):
        if not os.path.exists(command):
            base = os.path.basename(command)
            # A Homebrew or system path on the Mac: the same program on this machine's PATH.
            if command.startswith(("/opt/homebrew/", "/usr/local/", "/usr/bin/")) and shutil.which(base, path=path):
                command = base
            else:
                return None, f"its program is not on this machine ({command})"
    elif not shutil.which(command, path=path):
        return None, f"its program is not installed on this machine ({command})"
    for a in args:
        if isinstance(a, str) and _is_path_like(a) and a.startswith(str(Path.home())) and not os.path.exists(a):
            return None, f"a file it needs is not on this machine ({a})"
    env = {}
    for k, v in (out.get("env") or {}).items():
        v = _map_text(str(v), mac_home) if isinstance(v, str) else v
        if isinstance(v, str) and _is_path_like(v) and v.startswith(str(Path.home())) and not os.path.exists(v):
            return None, f"a file it needs is not on this machine ({v})"
        env[k] = v
    out["command"], out["args"] = command, args
    if env or "env" in out:
        out["env"] = env
    return out, ""


# ---------------------------------------------------------------------------
# What the Mac's definition adds to a hand-set one
# ---------------------------------------------------------------------------

# Flags whose following words name tool groups (workspace-mcp's `--tools drive sheets gmail ...`).
GROUP_FLAGS = ("--tools", "--toolsets", "--tool-groups")


def _groups(args: List[Any]) -> Dict[str, List[str]]:
    """flag -> the words after it, up to the next flag."""
    out: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for a in args or []:
        if not isinstance(a, str):
            current = None
            continue
        if a.startswith("-"):
            current = a if a in GROUP_FLAGS else None
            if current is not None:
                out.setdefault(current, [])
            continue
        if current is not None:
            out[current].append(a)
    return out


def _is_credential(key: str, value: Any) -> bool:
    """A sign-in value the sync can carry: a credential by its key or its shape, never a file path
    (a credential file is not carried; the server keeps its own)."""
    from . import registry
    if not isinstance(value, str) or not value or value.startswith(("/", "~", "${")):
        return False
    return registry._secret_value(key, value)


def _gain(base: Dict[str, Any], mac: Dict[str, Any], mac_home: str) -> Dict[str, Any]:
    """What the Mac's definition has that the hand-set one lacks: tool groups and sign-in. {} when
    nothing (or when the two start a different way, so neither can be read against the other).
    Pure: compares definitions, starts nothing."""
    from . import registry
    if not isinstance(base, dict) or not isinstance(mac, dict):
        return {}
    if registry.transport(base) != registry.transport(mac):
        return {}
    gain: Dict[str, Any] = {}
    if registry.transport(base) == "stdio":
        have = _groups(base.get("args") or [])
        extra: Dict[str, List[str]] = {}
        for flag, words in _groups([_map_text(a, mac_home) if isinstance(a, str) else a
                                    for a in (mac.get("args") or [])]).items():
            # A hand-set server without the flag already starts with every group: nothing to add.
            if flag in have:
                more = [w for w in words if w not in have[flag]]
                if more:
                    extra[flag] = list(dict.fromkeys(more))
        if extra:
            gain["groups"] = extra
        env = {k: v for k, v in (mac.get("env") or {}).items()
               if k not in (base.get("env") or {}) and _is_credential(k, v)}
        if env:
            gain["env"] = env
    else:
        held = {str(k).lower() for k in (base.get("headers") or {})}
        headers = {k: v for k, v in (mac.get("headers") or {}).items()
                   if str(k).lower() not in held and isinstance(v, str) and v and not v.startswith("${")}
        if headers:
            gain["headers"] = headers
    return gain


def _merge(base: Dict[str, Any], gain: Dict[str, Any]) -> Dict[str, Any]:
    """The hand-set launch config with the gain added. Nothing in it is changed or removed: the new
    groups go after the server's own, and only keys it does not have are added."""
    out = json.loads(json.dumps(base))
    if gain.get("groups"):
        args = list(out.get("args") or [])
        for flag, more in gain["groups"].items():
            if flag not in args:
                continue
            i = args.index(flag) + 1
            while i < len(args) and isinstance(args[i], str) and not args[i].startswith("-"):
                i += 1
            have = _groups(args).get(flag, [])
            add = [w for w in more if w not in have]
            args[i:i] = add
        out["args"] = args
    for key in ("env", "headers"):
        if gain.get(key):
            merged = dict(out.get(key) or {})
            lower = {str(k).lower() for k in merged} if key == "headers" else set(merged)
            for k, v in gain[key].items():
                if (str(k).lower() if key == "headers" else k) not in lower:
                    merged[k] = v
            out[key] = merged
    return out


def _store_gain(name: str, gain: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """The gain with every sign-in value replaced by a reference (values go to secrets.json)."""
    values: Dict[str, str] = {}
    stored: Dict[str, Any] = {}
    if gain.get("groups"):
        stored["groups"] = gain["groups"]
    for key in ("env", "headers"):
        if gain.get(key):
            stored[key] = {}
            for k, v in gain[key].items():
                ref = f"{name}.gain.{key}.{k}"
                values[ref] = str(v)
                stored[key][k] = {"secret": ref}
    return stored, values


def _resolve_gain(stored: Dict[str, Any], secrets: Dict[str, str]) -> Dict[str, Any]:
    from . import registry
    out: Dict[str, Any] = {}
    if stored.get("groups"):
        out["groups"] = stored["groups"]
    for key in ("env", "headers"):
        if stored.get(key):
            out[key] = registry.resolve({key: stored[key]}, secrets)[key]
    return out


def _describe_gain(gain: Dict[str, Any]) -> str:
    parts = []
    for words in (gain.get("groups") or {}).values():
        parts.append("tool groups " + ", ".join(words))
    if gain.get("env") or gain.get("headers"):
        parts.append("sign-in")
    return "; ".join(parts)


def _hand_set(name: str) -> Optional[Dict[str, Any]]:
    """The registry's launch config for a hand-set server (secrets resolved), or None."""
    from . import registry
    try:
        return (registry.registry_config("claude_code") or {}).get(name)
    except Exception:  # noqa: BLE001
        return None


def _had_tools(name: str) -> set:
    """Tools the hand-set server is already known for: its resolved list and every scope naming it."""
    from . import scopes as sc
    had = set((sc._load_resolved_raw().get(name) or {}).keys())
    for spec in sc.SCOPES.values():
        if spec.get("connection"):
            continue
        had |= {t for t in (spec.get("tools") or []) if str(t).startswith(f"mcp__{name}__")}
    return had


# ---------------------------------------------------------------------------
# Taking in a sync
# ---------------------------------------------------------------------------


def _fingerprint(cfg: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _held_elsewhere(name: str) -> str:
    """Why this name is not the Mac's to define, or ''."""
    from . import connections, registry
    from . import scopes as sc
    if name in registry.IN_PROCESS or name == "playwright":
        return "built in"
    if name in (registry.definitions() or {}):
        return "set up by hand on this machine"
    if name in connections.load():
        return "added from the console"
    if name in {str(v.get("server")) for v in sc._load_registry_scopes().values() if v.get("server")}:
        return "set up by hand on this machine"
    if name in sc._registry_systems():
        return "set up by hand on this machine"
    return ""


async def _probe(name: str, cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Start the server as a run would and list its tools: {full tool name: {description, read}}."""
    from . import connections
    from .jevagent import pool
    try:
        worker = await asyncio.wait_for(pool().get(name, cfg), PROBE_TIMEOUT_S)
        tools = {}
        for full, spec in worker.schemas.items():
            short = full.split("__", 2)[-1]
            tools[full] = {"description": " ".join(str(spec.get("description") or "").split())[:400],
                           "read": connections.is_read_name(short, name)}
        return tools
    finally:
        try:
            await pool().drop(name)
        except Exception:  # noqa: BLE001
            pass


def _error_text(exc: BaseException) -> str:
    from . import connections
    return connections._error_text(exc)


async def _ingest(servers: Dict[str, Any], mac_home: str, *, probe: bool, now: float) -> Dict[str, Any]:
    from . import connections, registry
    previous = load()
    secrets = _secrets()
    entries_out: Dict[str, Dict[str, Any]] = {}
    summary: Dict[str, Any] = {"connected": [], "unchanged": [], "failed": {}, "skipped": {}, "refused": [],
                               "kept": [], "removed": [], "gained": {}}
    todo: Dict[str, Dict[str, Any]] = {}
    gains: Dict[str, Dict[str, Any]] = {}
    for name, raw in sorted((servers or {}).items()):
        if not isinstance(raw, dict):
            summary["skipped"][name] = "not a server entry"
            continue
        if registry.refused(name, raw):
            summary["refused"].append(name)
            continue
        why = _held_elsewhere(name)
        if why:
            base = _hand_set(name) if name in (registry.definitions() or {}) else None
            gain = _gain(base, raw, mac_home) if base else {}
            if not gain:
                summary["kept"].append(name)
                continue
            fp = _fingerprint({"mac": raw, "base": base})
            old = previous.get(name) or {}
            if old.get("augments") and old.get("fingerprint") == fp and old.get("status") == "connected":
                entries_out[name] = old
                summary["unchanged"].append(name)
                continue
            gains[name] = {"base": base, "gain": gain, "fp": fp,
                           "title": connections.BUILTIN_META.get(name, {}).get("title")
                           or name.replace("-", " ").title()}
            continue
        if not NAME_OK.match(name):
            summary["skipped"][name] = "its name is not a lowercase word with dashes"
            continue
        cfg, reason = _map_cfg(name, raw, mac_home)
        fp = _fingerprint(raw)
        old = previous.get(name) or {}
        title = connections.BUILTIN_META.get(name, {}).get("title") or name.replace("-", " ").title()
        if cfg is None:
            entries_out[name] = {"title": title, "status": "skipped", "error": reason, "fingerprint": fp,
                                 "tried_at": now}
            summary["skipped"][name] = reason
            continue
        if old.get("fingerprint") == fp and old.get("status") == "connected" and old.get("tools"):
            entries_out[name] = old
            summary["unchanged"].append(name)
            continue
        if (old.get("fingerprint") == fp and old.get("status") == "failed"
                and now - float(old.get("tried_at") or 0) < RETRY_FAILED_S):
            entries_out[name] = old
            summary["failed"][name] = old.get("error") or "did not start"
            continue
        todo[name] = {"cfg": cfg, "fp": fp, "title": title}
    for name in sorted(set(previous) - set(servers or {})):
        summary["removed"].append(name)
    # New or changed definitions: secrets are split out by the registry's own rules, then the
    # server is started here and must answer with its tools before it counts as connected.
    fresh: Dict[str, Dict[str, str]] = {}
    gate = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def one(name: str, item: Dict[str, Any]) -> None:
        defn, values = registry.from_claude_code(name, item["cfg"])
        if registry._extra_carries_secret(defn):
            entries_out[name] = {"title": item["title"], "status": "skipped", "fingerprint": item["fp"],
                                 "tried_at": now, "error": "an unrecognised field looks like a credential"}
            summary["skipped"][name] = entries_out[name]["error"]
            return
        entry: Dict[str, Any] = {"title": item["title"], "definition": defn, "fingerprint": item["fp"],
                                 "tried_at": now}
        fresh[name] = values
        resolved = registry.to_claude_code(registry.resolve(defn, values))
        if not probe:
            entry.update(status="failed", error="not started (dry run)")
        else:
            async with gate:
                try:
                    tools = await _probe(name, resolved)
                except Exception as exc:  # noqa: BLE001 - reported with the reason, never raised
                    reason = _error_text(exc)
                    entry.update(status="failed", error=f"it did not start here: {reason}")
                    summary["failed"][name] = entry["error"]
                    logger.warning("[macsync] %s did not start: %s", name, reason)
                    tools = None
            if tools is not None:
                if not tools:
                    entry.update(status="failed", error="it started but offers no tools")
                    summary["failed"][name] = entry["error"]
                else:
                    shorts = [t.split("__", 2)[-1] for t in list(tools)[:6]]
                    entry.update(status="connected", error="", tools=tools, connected_at=now,
                                 about=f"an MCP server from {_OWNER_FIRST}'s Mac setup: {', '.join(shorts)}"
                                       + (" and more" if len(tools) > 6 else ""))
                    summary["connected"].append(name)
        entries_out[name] = entry

    async def gain_one(name: str, item: Dict[str, Any]) -> None:
        # The hand-set server keeps everything it has; the merged one must start here and offer every
        # tool the hand-set one offers, or the hand-set one stays exactly as it is.
        merged = _merge(item["base"], item["gain"])
        if not probe:
            summary["kept"].append(name)
            return
        async with gate:
            try:
                before = await _probe(name, item["base"])
            except Exception:  # noqa: BLE001 - a hand-set server that does not start here gains nothing
                before = {}
            try:
                after = await _probe(name, merged)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[macsync] %s kept as set up here: with the Mac's additions it did not start (%s)",
                               name, _error_text(exc))
                summary["kept"].append(name)
                return
        if not after or not set(before) <= set(after):
            summary["kept"].append(name)
            return
        had = set(before) | _had_tools(name)
        new_tools = {t: v for t, v in after.items() if t not in had}
        stored, values = _store_gain(name, item["gain"])
        fresh[name] = values
        what = _describe_gain(item["gain"])
        shorts = [t.split("__", 2)[-1] for t in list(new_tools)[:6]]
        entries_out[name] = {"title": item["title"], "status": "connected", "augments": True, "gain": stored,
                             "fingerprint": item["fp"], "tried_at": now, "connected_at": now, "error": "",
                             "tools": new_tools,
                             "about": (f"what {_OWNER_FIRST}'s Mac setup adds to this server ({what})"
                                       + (f": {', '.join(shorts)}" + (" and more" if len(new_tools) > 6 else "")
                                          if shorts else ""))}
        summary["gained"][name] = what

    await asyncio.gather(*(one(n, i) for n, i in todo.items()), *(gain_one(n, i) for n, i in gains.items()))
    kept_secrets: Dict[str, str] = {}
    for name in entries_out:
        if name in fresh:
            kept_secrets.update(fresh[name])
        else:
            kept_secrets.update({k: v for k, v in secrets.items() if k.startswith(name + ".")})
    _save(entries_out, kept_secrets)
    register_secrets()
    connections.apply(force=True)
    return summary


def ingest(servers: Dict[str, Any], *, mac_home: str = "", probe: bool = True) -> Dict[str, Any]:
    """Take in the Mac's mcpServers (name -> Claude Code entry). Returns names and reasons only."""
    summary = asyncio.run(_ingest(servers, mac_home, probe=probe, now=time.time()))
    for name in summary["removed"]:
        logger.info("[macsync] %s removed (gone from the Mac)", name)
    return summary


def forget(name: str) -> bool:
    entries_now = load()
    if name not in entries_now:
        return False
    secrets = {k: v for k, v in _secrets().items() if not k.startswith(name + ".")}
    entries_now.pop(name)
    _save(entries_now, secrets)
    from . import connections
    connections.apply(force=True)
    return True
