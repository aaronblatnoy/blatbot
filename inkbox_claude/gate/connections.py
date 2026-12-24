"""Connections the owner adds to this assistant himself, from the console or in a chat.

A connection is one MCP server: a known service from CATALOG (Notion, Linear, ...) or a
custom one given by a command or a URL. Adding one does, in code, what the blatbot-add
procedure does by hand: register the server, give it a read scope and a write scope with
plain descriptions, put a system for it in the Jev scope tree, resolve its tool names, and
tell the action judgment it exists. Nothing needs a file edit or a restart: the registry
below is merged into gate/scopes.py's live dicts in place (as refresh_vault_scopes does).

Where things live (per instance, under CONNECTIONS_HOME, default <INKBOX_CLAUDE_HOME>/connections):
  connections.json      the registry: name, title, how it launches, auth kind, resolved tools.
                        Never a secret value.
  oauth/<name>.json     sign-in tokens for a service signed into with OAuth (0600).
  pending/<token>.json  one-time links for a sign-in or a secret (0600, 30 minutes, single use).
A typed secret (an API key) goes into the instance's env file (CONNECTIONS_ENV_FILE, else
INKBOX_CLAUDE_ENV_FILE, else <INKBOX_CLAUDE_HOME>/.env), the same file every other key of this
instance lives in, as CONN_<NAME>_SECRET. A run never sees it: the server is started through
gate/mcplaunch.py, which reads it at launch.

Hard rules (enforced here, whatever surface asked):
  - AdvancedMD, Availity and the clinic's google-workspace account are never added: patient data
    never enters this harness.
  - Only the verified owner may add, change or remove a connection (the callers check
    owner_asked / tailnet; every entry point here takes `by_owner` and refuses without it).
  - A connection's scopes are explicit_only and belong to no role, so adding one widens
    nothing for anyone else. Its write tools are a write scope (read: false), so the existing
    pause-for-yes rules (jevagent.is_destructive, permhook) apply to them unchanged.
  - An existing connection (the bot's registry, gate/registry.py, or scopes.yaml) is never changed or
    removed here.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME, private  # noqa: F401
import asyncio
import json
import logging
import os
import re
import secrets as _secrets
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Catalogue of common services. `url` = a hosted MCP server (streamable HTTP); `command` =
# a stdio server started on this machine. auth: "oauth" (a sign-in link), "secret" (an API
# key, entered on a one-time page), "none". `logo` is the service's own domain, which the
# console uses for its real logo.
# ---------------------------------------------------------------------------

CATALOG: Dict[str, Dict[str, Any]] = {
    "notion": {"title": "Notion", "url": "https://mcp.notion.com/mcp", "auth": "oauth", "logo": "notion.so",
               "about": f"{_OWNER_FIRST}'s Notion workspace: pages, databases, comments and search.",
               "aliases": ["notion"]},
    "linear": {"title": "Linear", "url": "https://mcp.linear.app/mcp", "auth": "oauth", "logo": "linear.app",
               "about": f"{_OWNER_FIRST}'s Linear: issues, projects, cycles, teams and comments.",
               "aliases": ["linear"]},
    "sentry": {"title": "Sentry", "url": "https://mcp.sentry.dev/mcp", "auth": "oauth", "logo": "sentry.io",
               "about": f"{_OWNER_FIRST}'s Sentry: errors, issues, releases and projects.", "aliases": ["sentry"]},
    "stripe": {"title": "Stripe", "url": "https://mcp.stripe.com", "auth": "secret", "logo": "stripe.com",
               "secret_label": "API key", "bearer": True,
               "about": f"{_OWNER_FIRST}'s Stripe account: customers, payments, invoices, products and balances.",
               "aliases": ["stripe"]},
    "github": {"title": "GitHub", "url": "https://api.githubcopilot.com/mcp/", "auth": "secret", "logo": "github.com",
               "secret_label": "Personal access token", "bearer": True,
               "about": f"{_OWNER_FIRST}'s own GitHub: repositories, issues, pull requests, code search." + private("connections", "github_note", ""),
               "aliases": ["github", "git hub"]},
    "huggingface": {"title": "Hugging Face", "url": "https://huggingface.co/mcp", "auth": "secret",
                    "logo": "huggingface.co", "secret_label": "Access token", "bearer": True,
                    "about": "Hugging Face: models, datasets, Spaces and papers.",
                    "aliases": ["hugging face", "huggingface", "hf"]},
    "airtable": {"title": "Airtable", "command": "npx", "args": ["-y", "airtable-mcp-server"], "auth": "secret",
                 "secret_env": "AIRTABLE_API_KEY", "secret_label": "Personal access token", "logo": "airtable.com",
                 "about": f"{_OWNER_FIRST}'s Airtable: bases, tables and records.", "aliases": ["airtable"]},
    "brave": {"title": "Brave Search", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-brave-search"],
              "auth": "secret", "secret_env": "BRAVE_API_KEY", "secret_label": "API key", "logo": "brave.com",
              "about": f"Brave web search and local search, through {_OWNER_FIRST}'s Brave Search API key.",
              "aliases": ["brave", "brave search"]},
    "context7": {"title": "Context7", "url": "https://mcp.context7.com/mcp", "auth": "none", "logo": "context7.com",
                 "about": "Up-to-date documentation and code examples for software libraries. Public, read-only.",
                 "aliases": ["context7", "context 7"]},
    "cloudflare-docs": {"title": "Cloudflare Docs", "url": "https://docs.mcp.cloudflare.com/mcp", "auth": "none",
                        "logo": "cloudflare.com", "about": "Cloudflare's public documentation. Read-only.",
                        "aliases": ["cloudflare docs"]},
}

# Patient data never enters this harness (the owner's standing rule): these are refused by name,
# alias, URL or command, whatever the surface. The generic names stay here; the names and addresses
# of the practice's own systems come from the instance's private file and are added to them.
_BLOCKED_RE = re.compile("|".join([r"advanced[\s_-]*md", r"\bamd\b", "amd-", "availity", r"google[\s_-]*workspace",
                                   *private("connections", "blocked_words", []), "dermatolog"]),
                         re.I)
_BLOCKED_ENDPOINTS = (*private("connections", "blocked_endpoints", []), "amd-mcp-wrapper", "amd-gw-")
BLOCKED_MESSAGE = "That one is never connected here: patient data never enters this assistant."

OWNER_ONLY_MESSAGE = f"Only {_OWNER_FIRST}, as the verified owner, can add, change or remove a connection."

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
# Secret values go into an env file sourced by systemd and by shell scripts: no quotes,
# spaces, dollar signs or backslashes.
SECRET_RE = re.compile(r"^[A-Za-z0-9._~+/=:@%-]{8,512}$")
LINK_TTL_S = 30 * 60

# Short-name verbs that only read. A tool whose name has no verb also counts as read when the server
# marks it readOnlyHint (and not destructiveHint). Everything else is the write scope.
_READ_VERBS = {"get", "list", "search", "read", "fetch", "query", "find", "retrieve", "describe", "view", "show",
               "lookup", "count", "whoami", "check", "status", "browse", "inspect", "preview", "resolve", "explain",
               "summarize", "recent", "info", "docs", "doc", "documentation", "lookup", "who", "me"}

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def home() -> Path:
    explicit = (os.getenv("CONNECTIONS_HOME") or "").strip()
    if explicit:
        return Path(os.path.expanduser(explicit))
    root = Path(os.path.expanduser(os.getenv("INKBOX_CLAUDE_HOME") or str(Path.home() / ".inkbox-claude")))
    return root / "connections"


def env_file() -> Path:
    for var in ("CONNECTIONS_ENV_FILE", "INKBOX_CLAUDE_ENV_FILE"):
        v = (os.getenv(var) or "").strip()
        if v:
            return Path(os.path.expanduser(v))
    root = Path(os.path.expanduser(os.getenv("INKBOX_CLAUDE_HOME") or str(Path.home() / ".inkbox-claude")))
    return root / ".env"


def registry_path() -> Path:
    return home() / "connections.json"


def _private_dir(name: str) -> Path:
    d = home() / name
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _write_private(path: Path, data: str) -> None:
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def load() -> Dict[str, Dict[str, Any]]:
    try:
        with open(registry_path(), encoding="utf-8") as fh:
            data = json.load(fh) or {}
        return {str(k): dict(v) for k, v in (data.get("connections") or {}).items()}
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001 - a damaged file must never break the gate
        logger.warning("[connections] could not read %s: %s", registry_path(), exc)
        return {}


def _save(entries: Dict[str, Dict[str, Any]]) -> None:
    _write_private(registry_path(), json.dumps({"connections": entries}, indent=1, sort_keys=True) + "\n")


def secret_var(name: str) -> str:
    return "CONN_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_SECRET"


def existing_servers() -> Dict[str, Dict[str, Any]]:
    """Servers this instance already had before any connection was added: its connection
    registry (gate/registry.py), or ~/.claude.json while it has none."""
    try:
        from . import registry
        return dict(registry.harness_config("claude_code"))
    except Exception:  # noqa: BLE001
        return {}


def _reserved_names() -> set:
    from . import scopes as sc
    names = set(existing_servers())
    names |= {str(v.get("server")) for v in sc._load_registry_scopes().values() if v.get("server")}
    names |= set(sc._registry_systems())
    names |= {"inkbox", "host", "playwright"}
    try:
        from . import macsync
        names |= set(macsync.names())
    except Exception:  # noqa: BLE001
        pass
    return names


# ---------------------------------------------------------------------------
# Hard rules
# ---------------------------------------------------------------------------


def blocked(*texts: Any) -> bool:
    for t in texts:
        if t is None:
            continue
        s = json.dumps(t) if not isinstance(t, str) else t
        if _BLOCKED_RE.search(s) or any(e in s for e in _BLOCKED_ENDPOINTS):
            return True
    return False


def _clean_name(raw: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (raw or "").strip().lower()).strip("-")
    return s[:30]


def find_catalog(words: str) -> Optional[str]:
    """The catalogue entry a phrase names ("notion", "the linear mcp", "hook up hugging face")."""
    text = " " + re.sub(r"[^a-z0-9]+", " ", (words or "").lower()) + " "
    best: Optional[Tuple[int, str]] = None
    for key, spec in CATALOG.items():
        for alias in [key, spec["title"]] + list(spec.get("aliases") or []):
            a = " " + re.sub(r"[^a-z0-9]+", " ", alias.lower()).strip() + " "
            if a.strip() and a in text and (best is None or len(a) > best[0]):
                best = (len(a), key)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# Launch configs (what a run starts). Secrets are never in these dicts: mcplaunch reads them.
# ---------------------------------------------------------------------------


def launch_config(name: str) -> Dict[str, Any]:
    env = {"CONNECTIONS_HOME": str(home()), "CONNECTIONS_ENV_FILE": str(env_file())}
    return {"command": sys.executable, "args": ["-m", "inkbox_claude.gate.mcplaunch", name], "env": env}


def mcp_servers() -> Dict[str, Dict[str, Any]]:
    """Launch configs for every added connection that is usable now, then the servers synced
    from the owner's Mac (gate/macsync.py), never shadowing one added here."""
    out = {n: launch_config(n) for n, e in load().items() if e.get("status") == "connected"}
    try:
        from . import macsync
        for n, cfg in macsync.mcp_servers().items():
            out.setdefault(n, cfg)
    except Exception:  # noqa: BLE001 - the Mac's servers must never break a run
        logger.exception("[connections] could not read the servers synced from the Mac")
    return out


# ---------------------------------------------------------------------------
# Secrets in the instance env file
# ---------------------------------------------------------------------------


def _read_env_lines() -> List[str]:
    try:
        return env_file().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []


def read_secret(name: str) -> str:
    var = secret_var(name)
    if os.environ.get(var):
        return os.environ[var]
    for line in _read_env_lines():
        if line.startswith(var + "="):
            return line.split("=", 1)[1].strip().strip("'\"")
    return ""


def _store_secret(name: str, value: str) -> None:
    var = secret_var(name)
    lines = [l for l in _read_env_lines() if not l.startswith(var + "=")]
    lines.append(f"{var}={value}")
    path = env_file()
    mode = 0o600
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        pass
    _write_private(path, "\n".join(lines) + "\n")
    os.chmod(path, mode or 0o600)
    os.environ[var] = value
    from .. import logredact
    logredact.add_secret(value)


def _drop_secret(name: str) -> None:
    var = secret_var(name)
    lines = _read_env_lines()
    kept = [l for l in lines if not l.startswith(var + "=")]
    if kept != lines:
        path = env_file()
        mode = os.stat(path).st_mode & 0o777
        _write_private(path, "\n".join(kept) + ("\n" if kept else ""))
        os.chmod(path, mode)
    os.environ.pop(var, None)


def oauth_path(name: str) -> Path:
    return home() / "oauth" / f"{name}.json"


# ---------------------------------------------------------------------------
# One-time links
# ---------------------------------------------------------------------------


def _pending_dir() -> Path:
    return _private_dir("pending")


def new_link(name: str, kind: str, extra: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> str:
    token = _secrets.token_urlsafe(32)
    rec = {"name": name, "kind": kind, "expires": (now or time.time()) + LINK_TTL_S}
    rec.update(extra or {})
    _write_private(_pending_dir() / f"{token}.json", json.dumps(rec))
    return token


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")


def read_link(token: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    if not _TOKEN_RE.match(token or ""):
        return None
    p = _pending_dir() / f"{token}.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    if float(rec.get("expires") or 0) < (now or time.time()):
        p.unlink(missing_ok=True)
        return None
    return rec


def use_link(token: str) -> Optional[Dict[str, Any]]:
    rec = read_link(token)
    if rec is not None:
        (_pending_dir() / f"{token}.json").unlink(missing_ok=True)
    return rec


def update_link(token: str, rec: Dict[str, Any]) -> None:
    _write_private(_pending_dir() / f"{token}.json", json.dumps(rec))


def link_base() -> str:
    v = (os.getenv("CONNECTIONS_LINK_BASE") or "").strip().rstrip("/")
    if v:
        return v
    from . import pages
    return pages.public_base()


def link_url(token: str) -> str:
    base = link_base()
    return f"{base}/c/{token}" if base else ""


def oauth_redirect_uri() -> str:
    base = link_base()
    return f"{base}/c/oauth/callback" if base else ""


# ---------------------------------------------------------------------------
# Tools: resolve, classify, test
# ---------------------------------------------------------------------------


async def list_tools(name: str, timeout: float = 90.0) -> Dict[str, Dict[str, Any]]:
    """Start the connection the way a run would and list its tools:
    {full tool name: {"description", "read"}}. Raises on failure."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    cfg = launch_config(name)
    params = StdioServerParameters(command=cfg["command"], args=list(cfg["args"]), env={**os.environ, **cfg["env"]})

    async def go() -> Dict[str, Dict[str, Any]]:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                out: Dict[str, Dict[str, Any]] = {}
                from .scopes import hints_of
                for t in listed.tools:
                    hints = hints_of(getattr(t, "annotations", None))
                    out[f"mcp__{name}__{t.name}"] = {
                        "description": " ".join((t.description or "").split())[:400],
                        "read": is_read_name(t.name, name) or _hinted_read(t.name, name, hints)}
                    if hints:
                        out[f"mcp__{name}__{t.name}"]["hints"] = hints
                return out
    return await asyncio.wait_for(go(), timeout)


def _hinted_read(short: str, server: str, hints: Dict[str, bool]) -> bool:
    """A server's readOnlyHint puts a tool in the read scope only when its name says neither read nor
    change (callclass decides the same way per call) and nothing marks it destructive."""
    if hints.get("readOnlyHint") is not True or hints.get("destructiveHint") is True:
        return False
    from . import callclass
    # Which scope a newly found tool joins (access) is decided here, when the connection is added; the tool's class
    # is the tool table's alone (gate/toolclass.py): unclassified, a hard write, until it is seeded or set.
    verdict = callclass.guess(f"mcp__{server}__{short}", {}, hints=hints)
    return verdict.read and verdict.kind == "hint"


def is_read_name(short: str, server: str = "") -> bool:
    words = [w for w in re.split(r"[-_.\s]+", (short or "").lower()) if w]
    skip = set(re.split(r"[-_]+", server.lower())) if server else set()
    words = [w for w in words if w not in skip] or words
    return bool(words) and words[0] in _READ_VERBS


# ---------------------------------------------------------------------------
# Merge into the live scope registry (gate/scopes.py), in place
# ---------------------------------------------------------------------------

_merged: Dict[str, List[str]] = {"scopes": [], "systems": [], "tools": []}
_applied_mtime: Optional[float] = None


def _mtime() -> float:
    """The newest change to anything apply() merges: the console's connections and the Mac's servers."""
    try:
        base = os.stat(registry_path()).st_mtime
    except OSError:
        base = 0.0
    try:
        from . import macsync
        return max(base, macsync.mtime())
    except Exception:  # noqa: BLE001
        return base


def scope_names(name: str) -> Tuple[str, str]:
    base = name.replace("-", "_")
    return f"conn_{base}_read", f"conn_{base}_write"


def _system_text(e: Dict[str, Any]) -> str:
    title = e.get("title") or e["name"]
    about = e.get("about") or ""
    if not about:
        shorts = [t.split("__")[-1] for t in (e.get("tools") or {})][:8]
        about = f"a service {_OWNER_FIRST} connected himself; its tools: {', '.join(shorts)}." if shorts else f"a service {_OWNER_FIRST} connected himself."
    return f"{title} ({about.rstrip('.')}). Added by {_OWNER_FIRST} as a connection. Not any other system."


def apply(force: bool = False) -> None:
    """Merge the connected entries into gate/scopes.py's dicts (mutated in place, so every
    module that imported them sees the change). Cheap when nothing changed."""
    global _applied_mtime
    m = _mtime()
    if not force and _applied_mtime is not None and m == _applied_mtime:
        return
    from . import scopes as sc
    if _applied_mtime is None:
        _register_known_secrets()
    for s in _merged["scopes"]:
        sc.SCOPES.pop(s, None)
        sc.SCOPE_SYSTEM.pop(s, None)
        sc.LABELS.pop(s, None)
        sc.ASK.pop(s, None)
        sc.SYNONYMS.pop(s, None)
        sc.EXPLICIT_ONLY_SCOPES.discard(s)
        sc.OWNER_ONLY_SCOPES.discard(s)
        while s in sc.READ_SCOPES:
            sc.READ_SCOPES.remove(s)
    for s in _merged["systems"]:
        sc.SCOPE_TREE_SYSTEMS.pop(s, None)
        sc.SCOPE_TREE_ALWAYS.pop(s, None)
        sc.SCOPE_TREE_LEAVES.pop(s, None)
        sc.SYSTEM_REQUIRES.pop(s, None)
    for t in _merged["tools"]:
        sc.TOOL_SYSTEM.pop(t, None)
        sc.TOOL_DESCRIPTIONS.pop(t, None)
        sc.TOOL_HINTS.pop(t, None)
    _merged.update({"scopes": [], "systems": [], "tools": []})
    try:
        from . import macsync
        mac_entries = macsync.entries()
    except Exception:  # noqa: BLE001
        mac_entries = {}
    for name, e in {**mac_entries, **load()}.items():
        tools = e.get("tools") or {}
        if e.get("status") != "connected" or not tools or name in sc.SCOPE_TREE_SYSTEMS:
            continue
        title = e.get("title") or name
        rd, wr = scope_names(name)
        read_tools = [t for t, v in tools.items() if v.get("read")]
        write_tools = [t for t, v in tools.items() if not v.get("read")]
        sysname = f"conn_{name.replace('-', '_')}"
        sc.SCOPE_TREE_SYSTEMS[sysname] = _system_text(e)
        sc.SCOPE_TREE_ALWAYS[sysname] = [rd] if read_tools else []
        sc.SCOPE_TREE_LEAVES[sysname] = ({"change": (f"Create, change or delete something in {title}.", [wr])}
                                         if write_tools else {})
        sc.SYSTEM_REQUIRES[sysname] = ""
        _merged["systems"].append(sysname)
        for scope, tl, is_read in ((rd, read_tools, True), (wr, write_tools, False)):
            if not tl:
                continue
            sc.SCOPES[scope] = {"description": (f"read {title}" if is_read else f"change {title} (needs {_OWNER_FIRST}'s yes for deletes)")
                                + f": {e.get('about') or 'a connection {_OWNER_FIRST} added'}",
                                "tools": list(tl), "read": is_read, "server": name, "include": [], "exclude": [],
                                "connection": name}
            if e.get("source") == "mac":
                # Servers mirrored from the owner's Mac are his alone: no role holds them, nobody else
                # is asked for them, and a request not written by him is refused them.
                sc.SCOPES[scope]["owner_only"] = True
                sc.OWNER_ONLY_SCOPES.add(scope)
            sc.SCOPE_SYSTEM[scope] = sysname
            sc.LABELS[scope] = f"{'read' if is_read else 'change things in'} your {title}"
            sc.ASK[scope] = sc.LABELS[scope]
            sc.SYNONYMS[scope] = [title.lower(), f"my {title.lower()}"]
            sc.EXPLICIT_ONLY_SCOPES.add(scope)
            if is_read:
                sc.READ_SCOPES.append(scope)
            _merged["scopes"].append(scope)
        for t, v in tools.items():
            sc.TOOL_SYSTEM[t] = sysname
            if v.get("description"):
                sc.TOOL_DESCRIPTIONS[t] = v["description"]
            if isinstance(v.get("hints"), dict) and v["hints"]:
                sc.TOOL_HINTS[t] = sc.hints_of(v["hints"])     # what its server says about it (callclass)
            _merged["tools"].append(t)
    _applied_mtime = m


def _register_known_secrets() -> None:
    """Every stored connection secret and sign-in token is masked in logs from the start."""
    from .. import logredact
    try:
        from . import macsync
        macsync.register_secrets()
    except Exception:  # noqa: BLE001
        pass
    try:
        for name in load():
            v = read_secret(name)
            if v:
                logredact.add_secret(v)
            try:
                tok = json.loads(oauth_path(name).read_text(encoding="utf-8"))
                for k in ("access_token", "refresh_token"):
                    if tok.get(k):
                        logredact.add_secret(tok[k])
            except (OSError, ValueError):
                pass
    except Exception:  # noqa: BLE001
        pass


def capability_lines() -> List[str]:
    """One line per connection for the action judgment's the_assistant_can list."""
    out = []
    for name, e in load().items():
        if e.get("status") == "connected" and e.get("tools"):
            out.append(f"{e.get('title') or name} (a connection {_OWNER_FIRST} added): {e.get('about') or 'its tools'}; "
                       f"read it, and change it with {_OWNER_FIRST}'s yes for anything destructive.")
    try:
        from . import macsync
        out.extend(macsync.capability_lines())
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------------------------------------------------------------------
# The operations (shared by the console, the chat tools and the one-time pages)
# ---------------------------------------------------------------------------


def _result(status: str, name: str = "", **kw: Any) -> Dict[str, Any]:
    out = {"status": status, "name": name}
    out.update(kw)
    return out


def _public(e: Dict[str, Any]) -> Dict[str, Any]:
    tools = e.get("tools") or {}
    return {"name": e["name"], "title": e.get("title") or e["name"], "logo": e.get("logo") or "",
            "status": e.get("status"), "auth": e.get("auth"), "kind": "url" if e.get("url") else "command",
            "where": e.get("url") or " ".join([e.get("command") or ""] + list(e.get("args") or [])).strip(),
            "added_at": e.get("added_at"), "tested_at": e.get("tested_at"), "error": e.get("error") or "",
            "tools": [{"name": t.split("__")[-1], "read": bool(v.get("read"))} for t, v in tools.items()],
            "catalog": e.get("catalog") or "", "removable": True}


def spec_from(request: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """A connection entry from what the caller gave: {service} for the catalogue, or
    {name, url} / {name, command, args} for a custom one; secret_env optional."""
    service = str(request.get("service") or "").strip()
    url = str(request.get("url") or "").strip()
    command = str(request.get("command") or "").strip()
    if service and not url and not command:
        key = service if service in CATALOG else find_catalog(service)
        if not key:
            return None, f"No known service called {service!r}. Give its MCP URL or command to add it as a custom connection."
        c = CATALOG[key]
        e = {"name": key, "title": c["title"], "logo": c.get("logo", ""), "about": c.get("about", ""),
             "auth": c["auth"], "catalog": key}
        for k in ("url", "command", "args", "secret_env", "bearer", "secret_label", "header"):
            if k in c:
                e[k] = c[k]
        return e, ""
    name = _clean_name(str(request.get("name") or service or ""))
    if not name and url:
        m = re.match(r"https?://(?:www\.|mcp\.|api\.)?([^./:]+)", url)
        name = _clean_name(m.group(1)) if m else ""
    if not NAME_RE.match(name or ""):
        return None, "Give the connection a short name (letters, digits, dashes)."
    if url:
        if not re.match(r"^https?://[^\s]+$", url):
            return None, "The URL must start with https:// (or http:// on this machine)."
        if url.startswith("http://") and not re.match(r"^http://(127\.0\.0\.1|localhost|100\.\d+\.\d+\.\d+)[:/]", url):
            return None, "A plain http:// URL is only allowed on this machine or the tailnet."
        auth = str(request.get("auth") or ("secret" if request.get("needs_secret") else "none"))
        e = {"name": name, "title": str(request.get("title") or name.replace("-", " ").title()), "url": url,
             "auth": auth if auth in ("none", "secret", "oauth") else "none", "bearer": True,
             "logo": re.sub(r"^https?://(?:www\.|mcp\.|api\.)?", "", url).split("/")[0].split(":")[0]}
        if request.get("header"):
            e["header"] = str(request["header"])
            e["bearer"] = bool(request.get("bearer", False))
        return e, ""
    if command:
        args = request.get("args")
        if isinstance(args, str):
            import shlex
            args = shlex.split(args)
        parts = [command] + [str(a) for a in (args or [])]
        if len(parts) == 1 and " " in command:
            import shlex
            parts = shlex.split(command)
        e = {"name": name, "title": str(request.get("title") or name.replace("-", " ").title()),
             "command": parts[0], "args": parts[1:], "logo": ""}
        env_name = str(request.get("secret_env") or "").strip()
        if env_name:
            if not re.match(r"^[A-Z][A-Z0-9_]{1,60}$", env_name):
                return None, "The secret's variable name must be upper case letters, digits and underscores."
            e["secret_env"] = env_name
            e["auth"] = "secret"
        else:
            e["auth"] = "none"
        return e, ""
    return None, "Name a known service, or give an MCP URL or a command."


async def add(request: Dict[str, Any], *, by_owner: bool, secret: str = "",
              origin: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Add a connection. Returns {"status": "connected" | "needs_secret" | "needs_signin" |
    "blocked" | "refused" | "error" | "exists", ...}; `link` is a one-time page for a secret
    or a sign-in. `secret`, when given (the console's own form), is stored, never returned."""
    if not by_owner:
        return _result("refused", message=OWNER_ONLY_MESSAGE)
    if blocked(request.get("service"), request.get("name"), request.get("url"), request.get("command"),
               request.get("args"), request.get("title")):
        logger.info("[connections] refused a blocked connection")
        return _result("blocked", message=BLOCKED_MESSAGE)
    e, err = spec_from(request)
    if e is None:
        return _result("error", message=err)
    if blocked(e):
        return _result("blocked", e["name"], message=BLOCKED_MESSAGE)
    name = e["name"]
    entries = load()
    if name in _reserved_names() and name not in entries:
        return _result("exists", name, message=f"{e['title']} is already one of this assistant's connections.")
    if name in entries and entries[name].get("status") == "connected":
        return _result("exists", name, message=f"{e['title']} is already connected.", connection=_public(entries[name]))
    e["added_at"] = time.time()
    e["status"] = "pending"
    entries[name] = e
    _save(entries)
    if e["auth"] == "secret":
        if secret:
            return await set_secret(name, secret, by_owner=True)
        token = new_link(name, "secret", origin)
        return _result("needs_secret", name, title=e["title"], link=link_url(token), token=token)
    if e["auth"] == "oauth":
        from . import connoauth
        try:
            auth_url, token = await connoauth.start(e, extra=origin)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[connections] %s sign-in could not start: %s", name, type(exc).__name__)
            return _fail(name, f"Sign-in could not start: {str(exc)[:160]}")
        return _result("needs_signin", name, title=e["title"], link=link_url(token), token=token, auth_url=auth_url)
    return await finish(name)


def _fail(name: str, message: str) -> Dict[str, Any]:
    entries = load()
    if name in entries:
        entries[name]["status"] = "failed"
        entries[name]["error"] = message[:300]
        _save(entries)
        apply(force=True)
    return _result("error", name, message=message)


async def set_secret(name: str, value: str, *, by_owner: bool) -> Dict[str, Any]:
    if not by_owner:
        return _result("refused", message=OWNER_ONLY_MESSAGE)
    entries = load()
    if name not in entries:
        return _result("error", name, message="No such connection.")
    value = (value or "").strip()
    if not SECRET_RE.match(value):
        return _result("error", name, message="That does not look like a key: no spaces or quotes, 8 to 512 characters.")
    _store_secret(name, value)
    return await finish(name)


async def finish(name: str) -> Dict[str, Any]:
    """Resolve the tools and make it usable now."""
    try:
        tools = await list_tools(name)
    except Exception as exc:  # noqa: BLE001
        msg = _error_text(exc)
        logger.warning("[connections] %s did not start: %s", name, msg)
        return _fail(name, f"It did not answer: {msg}")
    if not tools:
        return _fail(name, "It answered but offers no tools.")
    entries = load()
    e = entries.get(name)
    if e is None:
        return _result("error", name, message="It was removed meanwhile.")
    e.update({"status": "connected", "tools": tools, "tested_at": time.time(), "error": ""})
    _save(entries)
    apply(force=True)
    logger.info("[connections] %s connected: %d tools", name, len(tools))
    return _result("connected", name, title=e.get("title") or name, tools=len(tools),
                   read_tools=sum(1 for v in tools.values() if v.get("read")), connection=_public(e))


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, asyncio.TimeoutError):
        return "timed out"
    inner = getattr(exc, "exceptions", None)
    if inner:
        return _error_text(inner[0])
    text = f"{type(exc).__name__}: {exc}"
    from .. import logredact
    return logredact.redact(text)[:200]


async def test(name: str, *, by_owner: bool) -> Dict[str, Any]:
    if not by_owner:
        return _result("refused", message=OWNER_ONLY_MESSAGE)
    entries = load()
    if name not in entries:
        return _result("error", name, message="No such connection.")
    try:
        tools = await list_tools(name)
    except Exception as exc:  # noqa: BLE001
        entries = load()
        if name in entries:
            entries[name]["error"] = _error_text(exc)
            entries[name]["tested_at"] = time.time()
            _save(entries)
        return _result("error", name, message=f"It did not answer: {_error_text(exc)}")
    entries = load()
    e = entries[name]
    e.update({"tools": tools, "tested_at": time.time(), "error": "", "status": "connected"})
    _save(entries)
    apply(force=True)
    return _result("connected", name, tools=len(tools), connection=_public(e))


async def remove(name: str, *, by_owner: bool) -> Dict[str, Any]:
    if not by_owner:
        return _result("refused", message=OWNER_ONLY_MESSAGE)
    entries = load()
    if name not in entries:
        if name in _reserved_names():
            return _result("refused", name, message="That connection was set up by hand and is not removed from here.")
        return _result("error", name, message="No such connection.")
    title = entries[name].get("title") or name
    entries.pop(name)
    _save(entries)
    _drop_secret(name)
    oauth_path(name).unlink(missing_ok=True)
    for p in _pending_dir().glob("*.json"):
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("name") == name:
                p.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
    apply(force=True)
    try:
        from .jevagent import pool
        await pool().drop(name)
    except Exception:  # noqa: BLE001
        pass
    logger.info("[connections] %s removed", name)
    return _result("removed", name, title=title)


def listing() -> Dict[str, Any]:
    """What is connected (added here, and set up by hand) plus the catalogue."""
    from . import scopes as sc
    added = [_public(e) for e in sorted(load().values(), key=lambda x: x.get("added_at") or 0)]
    added_names = {a["name"] for a in added}
    builtin = []
    servers: Dict[str, List[str]] = {}
    for scope, spec in sc._load_registry_scopes().items():
        srv = spec.get("server")
        if not srv:
            tl = [t for t in (spec.get("tools") or []) if str(t).startswith("mcp__")]
            srv = tl[0].split("__")[1] if tl else None
        if srv and srv not in ("inkbox", "host") and srv not in added_names:
            servers.setdefault(str(srv), []).append(scope)
    for srv in sorted(servers):
        if blocked(srv):
            continue
        meta = BUILTIN_META.get(srv, {})
        tools = [t for s in servers[srv] for t in (sc.SCOPES.get(s, {}).get("tools") or [])]
        builtin.append({"name": srv, "title": meta.get("title") or srv.replace("-", " ").title(),
                        "logo": meta.get("logo", ""), "status": "connected" if tools else "unavailable",
                        "tools": [{"name": t.split("__")[-1], "read": any(t in (sc.SCOPES.get(s, {}).get("tools") or [])
                                   and sc.SCOPES.get(s, {}).get("read") for s in servers[srv])} for t in dict.fromkeys(tools)],
                        "removable": False})
    taken = added_names | _reserved_names()
    catalog = [{"key": k, "title": c["title"], "logo": c.get("logo", ""), "auth": c["auth"],
                "secret_label": c.get("secret_label", ""), "connected": k in taken}
               for k, c in CATALOG.items()]
    # The bot's whole connection registry (gate/registry.py): every server it has, scoped or
    # not, with where it is defined. Added beside the older keys, which keep their shape.
    from . import registry
    return {"added": added, "builtin": builtin, "catalog": catalog, "registry": registry.listing()}


# ---------------------------------------------------------------------------
# A key pasted into the chat anyway (the link is preferred): taken before it is kept anywhere
# ---------------------------------------------------------------------------

_BARE_KEY = re.compile(r"^[A-Za-z0-9._~+/=:@%-]{16,512}$")


def _owner_session(session: Any) -> bool:
    try:
        if session.is_approver():
            return True
        asked = getattr(session.m, "_asked_by_owner", None)
        sender = session._sender() if hasattr(session, "_sender") else ""
        fake = type("R", (), {"sender": sender, "mode": session.mode, "chat_id": session.chat_id,
                              "id": None, "schedule_id": None})()
        return bool(callable(asked) and asked(fake))
    except Exception:  # noqa: BLE001
        return False


async def capture_chat_secret(session: Any, body: str) -> Optional[Dict[str, str]]:
    """When the owner's message is nothing but a key and a key link for a connection he asked for in
    this same chat is still open, store it as that connection's key. Returns the note to keep in
    place of the message and the reply, or None to handle the message normally."""
    text = (body or "").strip()
    if not _BARE_KEY.match(text) or not re.search(r"\d", text) or not re.search(r"[A-Za-z]", text):
        return None
    open_links = []
    try:
        for p in _pending_dir().glob("*.json"):
            token = p.stem
            rec = read_link(token)
            if rec and rec.get("kind") == "secret" and rec.get("chat_id") == getattr(session, "chat_id", None):
                open_links.append((float(rec.get("expires") or 0), token, rec))
    except OSError:
        return None
    if not open_links or not _owner_session(session):
        return None
    _, token, rec = max(open_links)
    use_link(token)
    res = await set_secret(rec["name"], text, by_owner=True)
    title = (load().get(rec["name"]) or {}).get("title") or rec["name"]
    return {"note": f"[a key for {title} was sent here; it was stored and removed from this chat's history]",
            "reply": result_line(res, title)}


# ---------------------------------------------------------------------------
# Logos (a service's own icon, fetched once from its domain and kept locally)
# ---------------------------------------------------------------------------

LOGO_RE = re.compile(r"^(?=.{3,80}$)[a-z0-9-]+(\.[a-z0-9-]+)+$")


async def logo_bytes(domain: str) -> bytes:
    domain = (domain or "").lower()
    if not LOGO_RE.match(domain):
        return b""
    path = _private_dir("logos") / f"{domain}.png"
    try:
        return path.read_bytes()
    except FileNotFoundError:
        pass
    import httpx
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            r = await client.get("https://www.google.com/s2/favicons", params={"domain": domain, "sz": "64"},
                                 headers={"User-Agent": "inkbox-claude-connection/1.0"})
        if r.status_code != 200 or not r.content or len(r.content) > 200_000:
            return b""
        path.write_bytes(r.content)
        return r.content
    except Exception:  # noqa: BLE001
        return b""



def logo_of(server: str) -> str:
    """The logo domain of a connection by its server name: one added here, one set up by hand (BUILTIN_META), or
    one in the catalogue; "" when none names a domain. The console draws it through GET /connections/logo/<domain>."""
    server = str(server or "")
    for meta in ((load().get(server) or {}), BUILTIN_META.get(server) or {}, CATALOG.get(server) or {}):
        if meta.get("logo"):
            return str(meta["logo"])
    return ""


def title_of(server: str) -> str:
    """The name a connection goes by on screen, from the same places as logo_of; "" when none names it."""
    server = str(server or "")
    for meta in ((load().get(server) or {}), BUILTIN_META.get(server) or {}, CATALOG.get(server) or {}):
        if meta.get("title"):
            return str(meta["title"])
    return ""

# ---------------------------------------------------------------------------
# Closing the loop in the chat a connection was asked for in
# ---------------------------------------------------------------------------


def result_line(res: Dict[str, Any], title: str = "") -> str:
    title = title or res.get("title") or res.get("name") or "It"
    st = res.get("status")
    if st == "connected":
        return f"{title} is connected and ready to use."
    if st == "removed":
        return f"{title} is removed."
    if st in ("blocked", "refused", "exists"):
        return str(res.get("message") or "")
    msg = str(res.get("message") or "").rstrip(".")
    return f"{title} did not connect: {msg}." if msg else f"{title} did not connect."


async def report_back(manager: Any, rec: Dict[str, Any], res: Dict[str, Any]) -> None:
    """After a key or a sign-in from a link sent in a chat, say how it went in that chat.
    Never includes the key."""
    rid = rec.get("request_id")
    if not rid or manager is None:
        return
    from . import outcomes
    req = manager.store.get_request(int(rid))
    if req is None:
        return
    dest = outcomes._to_requester(manager, req, None)
    title = (load().get(rec.get("name") or "") or {}).get("title") or rec.get("name") or ""
    from . import destination
    await manager.send(dest["target"], result_line(res, title), dest["mode"],
                       {**dest["meta"], destination.TALK: True, destination.ABOUT: req.id}, chat_id=dest["record"],
                       record=True, kind="reply", hold_exempt=True)


# Names and logo domains for the connections set up by hand (gate/registry.py + scopes.yaml). The owner's
# own list, in its order, is in the instance's private file; these are the common services.
BUILTIN_META: Dict[str, Dict[str, str]] = dict(private("connections", "builtin_meta", None) or {
    "analytics-admin": {"title": "Google Analytics", "logo": "analytics.google.com"},
    "analytics-mcp": {"title": "Analytics reports", "logo": "analytics.google.com"},
    "apollo": {"title": "Apollo", "logo": "apollo.io"},
    "auth0": {"title": "Auth0", "logo": "auth0.com"},
    "dropbox": {"title": "Dropbox", "logo": "dropbox.com"},
    "github": {"title": "GitHub", "logo": "github.com"},
    "linear": {"title": "Linear", "logo": "linear.app"},
    "quickbooks": {"title": "QuickBooks", "logo": "quickbooks.intuit.com"},
    "brightspace": {"title": "Brightspace", "logo": "d2l.com"},
    "coolify": {"title": "Coolify", "logo": "coolify.io"},
    "playwright": {"title": "Web", "logo": "playwright.dev"},
    "pension-filings": {"title": "Pension filings", "logo": "dol.gov"},
    "dol": {"title": "Form 5500", "logo": "dol.gov"},
    "granola": {"title": "Granola", "logo": "granola.ai"},
    "aws-mcp": {"title": "AWS", "logo": "aws.amazon.com"},
    "runpod": {"title": "RunPod", "logo": "runpod.io"},
    "treg": {"title": "Treg", "logo": "treg.to"},
})
