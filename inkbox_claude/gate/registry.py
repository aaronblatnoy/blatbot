"""Each bot's own registry of connections: every MCP server it can reach, independent of
the agent harness that runs it.

A bot's hand-set servers used to exist only as entries in Claude Code's config file
(~/.claude.json under the bot's HOME). Each bot now keeps its own list, in its own instance
folder (CONNECTIONS_HOME, default <INKBOX_CLAUDE_HOME>/connections):

  servers.json   one definition per server: how it starts (a command with its args and env,
                 or a URL with its headers), its title and logo. Never a secret value: an env
                 value, header, argument or URL that carries a credential is a reference
                 {"secret": "<id>"}.
  secrets.json   the referenced values (0600). Never logged, printed, or sent anywhere but the
                 server's own launch.

A harness adapter turns the registry into what one harness launches: `claude_code` gives the
mcpServers shape Claude Code reads (the Jev agent's ToolBox reads the same shape). Another
harness adds an adapter to ADAPTERS; the registry does not change. A definition may carry
hints for one harness under its own key (`claude_code`: the exact keys and any extra fields
of the entry it was imported from).

Which source the harness is fed from (CONNECTION_REGISTRY):
  unset or "registry"  servers.json when it exists; a bot with no registry yet runs from
                       Claude Code's config exactly as before
  "claude_json"        Claude Code's config, the old path (the one-line fallback)

`inkbox-claude connections import` builds servers.json and secrets.json from Claude Code's
config (patient-data servers are never imported). `inkbox-claude connections check` builds
the old config and the new one and proves they are identical, comparing secret values by
hash, never printing them. Connections the owner adds from the console or a chat
(gate/connections.py, connections.json) are the bot's already and are listed here as "added".
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Where a server's definition came from.
SOURCE_REGISTRY = "registry"                # this bot's own servers.json
SOURCE_CLAUDE_CODE = "claude_code_config"   # Claude Code's own config, ~/.claude.json
SOURCE_ADDED = "added"                      # added by the owner (gate/connections.py)
SOURCE_MAC = "mac_sync"                     # mirrored from the owner's Mac (gate/macsync.py)

MODE_ENV = "CONNECTION_REGISTRY"

# In-process servers every run has; they are part of the gateway, not connections.
IN_PROCESS = ("inkbox", "host")

# The fields a definition describes for every harness. Anything else an imported entry had is
# kept for that harness alone (claude_code.extra).
_KNOWN = ("type", "command", "args", "env", "url", "headers")

_SECRET_KEY = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|ACCESS_?KEY|PRIVATE|AUTH|CREDENTIAL|BEARER|COOKIE|SESSION",
                         re.I)
_PLAIN_KEY = re.compile(r"(_PATH|_FILE|_DIR|_URL|_URI|_PORT|_HOST|_REGION|_PROFILES?)$", re.I)
_TOKENISH = re.compile(r"^[A-Za-z0-9._~+/=:-]{20,}$")
_SECRET_FLAG = re.compile(r"^--?[\w-]*(token|secret|passw|api-?key|access-?key|auth|bearer)[\w-]*$", re.I)


class MissingSecret(Exception):
    def __init__(self, ref: str) -> None:
        super().__init__(ref)
        self.ref = ref


# ---------------------------------------------------------------------------
# Paths and the switch
# ---------------------------------------------------------------------------


def home() -> Path:
    from . import connections
    return connections.home()


def servers_path() -> Path:
    return home() / "servers.json"


def secrets_path() -> Path:
    return home() / "secrets.json"


def claude_json_path() -> str:
    return os.path.expanduser("~/.claude.json")


def mode() -> str:
    raw = (os.getenv(MODE_ENV) or SOURCE_REGISTRY).strip().lower()
    return "claude_json" if raw in ("claude_json", "claude", "claude_code", "old", "0", "off", "false") \
        else SOURCE_REGISTRY


def source() -> str:
    """Where the harness is fed from right now."""
    if mode() == SOURCE_REGISTRY and definitions() is not None:
        return SOURCE_REGISTRY
    return SOURCE_CLAUDE_CODE


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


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


def definitions() -> Optional[Dict[str, Dict[str, Any]]]:
    """servers.json's definitions, or None when this bot has no registry (or it is unreadable,
    which is logged and treated as no registry, so the bot keeps running on the old path)."""
    path = servers_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        servers = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            raise ValueError("no servers object")
        return {str(k): dict(v) for k, v in servers.items() if isinstance(v, dict)}
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[registry] could not read %s (%s); using Claude Code's config", path, type(exc).__name__)
        return None


def _secrets() -> Dict[str, str]:
    path = secrets_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh) or {}
        values = data.get("values") if isinstance(data, dict) else None
        return {str(k): str(v) for k, v in (values or {}).items()}
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[registry] could not read %s (%s)", path, type(exc).__name__)
        return {}


def transport(cfg: Dict[str, Any]) -> str:
    kind = str(cfg.get("type") or cfg.get("transport") or "").strip().lower()
    if kind:
        return kind
    return "http" if cfg.get("url") and not cfg.get("command") else "stdio"


def refused(name: str, cfg: Dict[str, Any]) -> bool:
    """Patient-data servers never enter this assistant (gate/connections.py's rule): judged by
    the name and how the server starts, never by its secret values."""
    from . import connections
    parts = [name, cfg.get("command"), cfg.get("args"), cfg.get("url")]
    return connections.blocked(*[p for p in parts if not isinstance(p, dict)])


def _is_ref(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"secret"}


def resolve(defn: Dict[str, Any], secrets: Dict[str, str]) -> Dict[str, Any]:
    """The definition with every secret reference replaced by its value."""
    def one(value: Any) -> Any:
        if _is_ref(value):
            ref = str(value["secret"])
            if ref not in secrets:
                raise MissingSecret(ref)
            return secrets[ref]
        return value
    out = copy.deepcopy(defn)
    for key in ("command", "url"):
        if key in out:
            out[key] = one(out[key])
    if "args" in out:
        out["args"] = [one(a) for a in out.get("args") or []]
    for key in ("env", "headers"):
        if key in out:
            out[key] = {k: one(v) for k, v in (out.get(key) or {}).items()}
    return out


# ---------------------------------------------------------------------------
# Harness adapters
# ---------------------------------------------------------------------------


def to_claude_code(defn: Dict[str, Any]) -> Dict[str, Any]:
    """A resolved definition as a Claude Code mcpServers entry."""
    full: Dict[str, Any] = {"type": transport(defn)}
    for key in ("command", "args", "env", "url", "headers"):
        if key in defn:
            full[key] = copy.deepcopy(defn[key])
    hints = defn.get("claude_code") or {}
    for key, value in (hints.get("extra") or {}).items():
        full.setdefault(key, copy.deepcopy(value))
    keys = hints.get("keys")
    if isinstance(keys, list):
        return {k: full[k] for k in keys if k in full}
    return full


ADAPTERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {"claude_code": to_claude_code}


def registry_config(harness: str = "claude_code") -> Dict[str, Dict[str, Any]]:
    """The registry as one harness launches it, whatever the switch says. A server whose secret
    is missing is left out (named in the log, never its value)."""
    adapter = ADAPTERS[harness]
    secrets = _secrets()
    out: Dict[str, Dict[str, Any]] = {}
    for name, defn in sorted((definitions() or {}).items()):
        if name in IN_PROCESS or refused(name, defn):
            continue
        try:
            out[name] = adapter(resolve(defn, secrets))
        except MissingSecret as exc:
            logger.warning("[registry] %s left out: secret %s is missing from %s", name, exc.ref, secrets_path())
    return out


def harness_config(harness: str = "claude_code") -> Dict[str, Dict[str, Any]]:
    """The hand-set servers one harness is given: the registry when this bot has one (and the
    switch allows it), else Claude Code's config exactly as before. A hand-set server the Mac's
    definition adds tool groups or sign-in to is given with them (gate/macsync.py: never a removal)."""
    servers = registry_config(harness) if source() == SOURCE_REGISTRY else claude_json_servers()
    try:
        from . import macsync
        return macsync.apply_gains(servers)
    except Exception:  # noqa: BLE001 - the Mac's additions must never break the hand-set servers
        logger.exception("[registry] could not apply what the Mac adds to the hand-set servers")
        return servers


# ---------------------------------------------------------------------------
# Import from Claude Code's config
# ---------------------------------------------------------------------------


def _secret_value(key: str, value: Any) -> bool:
    if not isinstance(value, str) or not value or value.startswith("${"):
        return False
    if _SECRET_KEY.search(key) and not _PLAIN_KEY.search(key):
        return True
    return _tokenish(value)


def _tokenish(value: str) -> bool:
    """A long opaque string with no path or URL shape: an API key or token."""
    if value.startswith(("/", "~", "./", "http://", "https://", "${")):
        return False
    return bool(_TOKENISH.match(value)) and any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _url_secret(url: str) -> bool:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    return bool(parts.query or parts.username or parts.password)


def from_claude_code(name: str, cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """One Claude Code mcpServers entry as a registry definition plus the secret values it
    references. Env values and headers that carry credentials, token-like arguments and URLs
    with a query or a password become references."""
    secrets: Dict[str, str] = {}

    def ref(path: str, value: str) -> Dict[str, str]:
        rid = f"{name}.{path}"
        secrets[rid] = value
        return {"secret": rid}

    defn: Dict[str, Any] = {"transport": transport(cfg)}
    if "command" in cfg:
        defn["command"] = cfg["command"]
    if "args" in cfg:
        args = list(cfg.get("args") or [])
        out_args: List[Any] = []
        for i, a in enumerate(args):
            prev = args[i - 1] if i else ""
            flagged = isinstance(prev, str) and bool(_SECRET_FLAG.match(prev))
            inline = isinstance(a, str) and "=" in a and _secret_value(a.split("=", 1)[0], a.split("=", 1)[1])
            secret = isinstance(a, str) and (flagged or inline or _tokenish(a))
            out_args.append(ref(f"args.{i}", a) if secret else a)
        defn["args"] = out_args
    if "env" in cfg:
        defn["env"] = {k: (ref(f"env.{k}", v) if _secret_value(k, v) else v) for k, v in (cfg.get("env") or {}).items()}
    if "url" in cfg:
        url = cfg.get("url")
        defn["url"] = ref("url", url) if isinstance(url, str) and _url_secret(url) else url
    if "headers" in cfg:
        # Every header value is treated as a credential.
        defn["headers"] = {k: (ref(f"headers.{k}", v) if isinstance(v, str) and v else v)
                           for k, v in (cfg.get("headers") or {}).items()}
    extra = {k: v for k, v in cfg.items() if k not in _KNOWN}
    defn["claude_code"] = {"keys": sorted(cfg.keys())}
    if extra:
        defn["claude_code"]["extra"] = extra
    from . import connections
    meta = connections.BUILTIN_META.get(name, {})
    defn["title"] = meta.get("title") or name.replace("-", " ").title()
    defn["logo"] = meta.get("logo", "")
    defn["imported_from"] = SOURCE_CLAUDE_CODE
    defn["imported_at"] = int(time.time())
    return defn, secrets


def _extra_carries_secret(defn: Dict[str, Any]) -> bool:
    text = json.dumps((defn.get("claude_code") or {}).get("extra") or {})
    return any(_tokenish(t) for t in re.findall(r"[A-Za-z0-9._~+/=:-]{20,}", text))


def save(defs: Dict[str, Dict[str, Any]], secrets: Dict[str, str]) -> None:
    from . import connections
    connections._write_private(secrets_path(), json.dumps({"version": 1, "values": secrets}, indent=1,
                                                         sort_keys=True) + "\n")
    connections._write_private(servers_path(), json.dumps({"version": 1, "servers": defs}, indent=1,
                                                         sort_keys=True) + "\n")


def import_claude_json(names: Optional[List[str]] = None, *, replace: bool = False) -> Dict[str, Any]:
    """Copy servers from Claude Code's config into this bot's registry. Existing definitions are
    kept unless `replace`. Never imports a patient-data server or an in-process name."""
    return import_servers(claude_json_servers(), names, replace=replace)


def import_servers(source_servers: Dict[str, Any], names: Optional[List[str]] = None, *,
                   replace: bool = False) -> Dict[str, Any]:
    """Copy Claude Code-shaped server entries (name -> entry, from any of its config scopes) into
    this bot's registry, by the same rules as import_claude_json."""
    source_servers = dict(source_servers or {})
    defs = definitions() or {}
    secrets = _secrets()
    summary: Dict[str, Any] = {"imported": [], "kept": [], "refused": [], "skipped": [], "unknown": []}
    wanted = set(names or [])
    for name in sorted(wanted - set(source_servers)):
        summary["unknown"].append(name)
    for name, cfg in sorted(source_servers.items()):
        if wanted and name not in wanted:
            continue
        if not isinstance(cfg, dict) or name in IN_PROCESS:
            summary["skipped"].append(name)
            continue
        if refused(name, cfg):
            summary["refused"].append(name)
            continue
        if name in defs and not replace:
            summary["kept"].append(name)
            continue
        defn, values = from_claude_code(name, cfg)
        if _extra_carries_secret(defn):
            summary["skipped"].append(name)
            logger.warning("[registry] %s not imported: an unrecognised field looks like a credential", name)
            continue
        secrets = {k: v for k, v in secrets.items() if not k.startswith(name + ".")}
        secrets.update(values)
        defs[name] = defn
        summary["imported"].append(name)
    save(defs, secrets)
    summary["servers"] = len(defs)
    summary["secrets"] = len(secrets)
    return summary


# ---------------------------------------------------------------------------
# Equivalence: the old config against the new one
# ---------------------------------------------------------------------------


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _normal(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": transport(cfg), "command": cfg.get("command"), "args": list(cfg.get("args") or []),
            "env": dict(cfg.get("env") or {}), "url": cfg.get("url"), "headers": dict(cfg.get("headers") or {}),
            "extra": {k: v for k, v in cfg.items() if k not in _KNOWN}}


def differences(old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    """The fields in which two launch configs differ; values are compared by digest only."""
    a, b = _normal(old), _normal(new)
    out = []
    for key in ("type", "command", "url"):
        if _digest(a[key]) != _digest(b[key]):
            out.append(key)
    if len(a["args"]) != len(b["args"]) or _digest(a["args"]) != _digest(b["args"]):
        out.append("args")
    for key in ("env", "headers"):
        if sorted(a[key]) != sorted(b[key]):
            out.append(f"{key}_keys")
        elif any(_digest(a[key][k]) != _digest(b[key][k]) for k in a[key]):
            out.append(f"{key}_values")
    if _digest(a["extra"]) != _digest(b["extra"]):
        out.append("extra")
    return out


def scope_servers() -> Dict[str, List[str]]:
    """Each scope's MCP servers (by its tool names and its server field)."""
    from . import scopes as sc
    out: Dict[str, List[str]] = {}
    for scope, spec in sc.SCOPES.items():
        names = {str(t).split("__")[1] for t in (spec.get("tools") or [])
                 if str(t).startswith("mcp__") and len(str(t).split("__")) >= 3}
        if spec.get("server"):
            names.add(str(spec["server"]))
        names -= set(IN_PROCESS)
        if names:
            out[scope] = sorted(names)
    return out


def compare(old: Dict[str, Dict[str, Any]], new: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Whether `new` launches exactly the servers `old` launched. Patient-data servers in `old`
    are counted apart: the registry refuses them by rule, and no scope may name one."""
    refused_old = sorted(n for n, c in old.items() if isinstance(c, dict) and refused(n, c))
    old_live = {n: c for n, c in old.items() if n not in refused_old and n not in IN_PROCESS}
    new_live = {n: c for n, c in new.items() if n not in IN_PROCESS}
    differ = {n: differences(old_live[n], new_live[n]) for n in sorted(set(old_live) & set(new_live))}
    differ = {n: d for n, d in differ.items() if d}
    exact = sum(1 for n in set(old_live) & set(new_live) if old_live[n] == new_live[n])
    per_scope = scope_servers()
    scoped = sorted({s for names in per_scope.values() for s in names})
    scope_mismatch = sorted(scope for scope, names in per_scope.items()
                            if any((n in old_live) != (n in new_live) or n in differ for n in names))
    refused_in_scopes = sorted({n for names in per_scope.values() for n in names if n in refused_old})
    refused_in_new = sorted(n for n, c in new_live.items() if refused(n, c))
    report = {
        "old_servers": len(old_live), "new_servers": len(new_live),
        "identical": len(set(old_live) & set(new_live)) - len(differ), "exact": exact,
        "missing": sorted(set(old_live) - set(new_live)), "extra": sorted(set(new_live) - set(old_live)),
        "differ": differ, "refused_excluded": len(refused_old), "refused_in_new": refused_in_new,
        "scopes": len(per_scope), "scoped_servers": len([s for s in scoped if s in old_live or s in new_live]),
        "scoped_unavailable": sorted(s for s in scoped if s not in old_live and s not in new_live),
        "scope_mismatch": scope_mismatch, "refused_in_scopes": refused_in_scopes,
    }
    report["ok"] = not (report["missing"] or report["extra"] or differ or scope_mismatch or refused_in_new
                        or refused_in_scopes)
    return report


def check() -> Dict[str, Any]:
    """The old path (Claude Code's config) against this bot's registry, as the harness gets them."""
    report = compare(claude_json_servers(), registry_config("claude_code"))
    report["registry"] = definitions() is not None
    report["source"] = source()
    report["mode"] = mode()
    return report


# ---------------------------------------------------------------------------
# What the console shows
# ---------------------------------------------------------------------------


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


def _row(name: str, cfg: Dict[str, Any], source_name: str, index: Dict[str, Dict[str, Any]],
         meta: Dict[str, str]) -> Dict[str, Any]:
    granted = index.get(name) or {"scopes": [], "tools": []}
    kind = transport(cfg)
    return {
        "name": name,
        "title": meta.get("title") or name.replace("-", " ").title(),
        "logo": meta.get("logo", ""),
        "transport": kind,
        "source": source_name,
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
    where = source()
    defs = definitions() if where == SOURCE_REGISTRY else claude_json_servers()
    for name, cfg in sorted((defs or {}).items()):
        if not isinstance(cfg, dict) or name in IN_PROCESS or refused(name, cfg):
            continue
        meta = connections.BUILTIN_META.get(name, {})
        if where == SOURCE_REGISTRY:
            meta = {"title": cfg.get("title") or meta.get("title", ""), "logo": cfg.get("logo") or meta.get("logo", "")}
        rows.append(_row(name, cfg, where, index, meta))
    seen = {r["name"] for r in rows}
    for name, e in sorted(connections.load().items()):
        if name in seen:
            continue
        cfg = {"type": "http" if e.get("url") else "stdio", "url": e.get("url"), "command": e.get("command")}
        row = _row(name, cfg, SOURCE_ADDED, index, {"title": e.get("title") or name, "logo": e.get("logo") or ""})
        row["status"] = e.get("status") or row["status"]
        rows.append(row)
    seen |= {r["name"] for r in rows}
    try:
        from . import macsync
        for name, e in sorted(macsync.load().items()):
            if name in seen:
                continue
            defn = e.get("definition") or {}
            row = _row(name, defn, SOURCE_MAC, index, {"title": e.get("title") or name, "logo": ""})
            # The Mac's servers are scoped by default when they connect; a failed or skipped one says why.
            row["status"] = "connected" if e.get("status") == "connected" else (e.get("status") or "skipped")
            row["error"] = e.get("error") or ""
            rows.append(row)
    except Exception:  # noqa: BLE001 - the listing never fails on the Mac's servers
        logger.exception("[registry] could not list the servers synced from the Mac")
    return rows


def listing() -> Dict[str, Any]:
    """The registry as the connections API returns it."""
    rows = entries()
    return {"source": source(), "servers": rows,
            "counts": {"servers": len(rows), "connected": sum(1 for r in rows if r["status"] == "connected")}}
