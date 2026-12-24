"""Fixed tool scopes. A scope is the only unit of capability the executor
accepts. The global deny list (executor workdir .claude/settings.json) is
applied by Claude Code on top of every scope and cannot be widened here."""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private
import os
import logging
from typing import Any, Dict, List, Optional

# Which Google accounts the workspace tools act as. Set in the environment; the
# defaults are placeholders so no real address lives in the source.
ORG_ACCOUNT = os.getenv("GATE_ORG_GOOGLE_ACCOUNT") or "org@example.org"
OWNER_ACCOUNT = os.getenv("GATE_OWNER_GOOGLE_ACCOUNT") or "owner@example.edu"

# ---------------------------------------------------------------------------
# The registry. scopes.yaml is the single source: systems (the Jev scope tree),
# scopes (name, description, read/write, tools). A scope lists its tools
# explicitly, or names a server plus include/exclude glob patterns that
# `inkbox-claude scopes sync` resolves against the live server into
# scopes.resolved.json (kept next to the registry, so runtime never connects to
# resolve). The owner's registry lives in the instance's private folder; the
# package ships only a starter one (gate/scopefile.py says which is read).
# ---------------------------------------------------------------------------

import fnmatch
import json
from pathlib import Path

import yaml

from . import scopefile as _scopefile

_HERE = Path(__file__).resolve().parent
REGISTRY_PATH = _scopefile.registry_path()
RESOLVED_PATH = _scopefile.resolved_path(REGISTRY_PATH)
ANNOTATIONS_PATH = _scopefile.annotations_path(REGISTRY_PATH)


def load_registry() -> Dict[str, object]:
    with open(REGISTRY_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_resolved() -> Dict[str, List[str]]:
    """Server -> full tool names, as last synced. Empty when never synced."""
    return {k: list(v) for k, v in _load_resolved_raw().items()}


def _load_resolved_raw() -> Dict[str, Dict[str, str]]:
    """Server -> {tool name: description}. Accepts the older list-only format."""
    try:
        with open(RESOLVED_PATH, encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except FileNotFoundError:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for server, v in raw.items():
        out[server] = {t: "" for t in v} if isinstance(v, list) else {str(t): str(d or "") for t, d in v.items()}
    return out


# Tool descriptions captured at sync time, so a run can describe its tools to the
# planner without launching a single MCP server. Empty string = not captured.
TOOL_DESCRIPTIONS: Dict[str, str] = {t: d for srv in _load_resolved_raw().values() for t, d in srv.items() if d}


# The MCP annotations a server gave its tools (destructiveHint / readOnlyHint), captured at sync time
# next to the registry: {full tool name: {"destructiveHint": bool, "readOnlyHint": bool}}, only the
# hints the server stated. callclass.classify reads them: a destructive hint always holds the call.
HINT_KEYS = ("destructiveHint", "readOnlyHint")


def hints_of(annotations: Any) -> Dict[str, bool]:
    """The stated hints of one tool's annotations, whatever shape they came in (the SDK's model, with
    either attribute spelling, or a plain dict with the spec's or the Python names)."""
    if annotations is None:
        return {}
    if hasattr(annotations, "model_dump"):
        try:
            annotations = annotations.model_dump(by_alias=True, exclude_none=True)
        except Exception:  # noqa: BLE001
            annotations = {}
    if not isinstance(annotations, dict):
        annotations = {k: getattr(annotations, k, None) for k in
                       ("destructiveHint", "readOnlyHint", "destructive_hint", "read_only_hint")}
    out: Dict[str, bool] = {}
    for key, snake in (("destructiveHint", "destructive_hint"), ("readOnlyHint", "read_only_hint")):
        value = annotations.get(key)
        value = annotations.get(snake) if value is None else value
        if isinstance(value, bool):
            out[key] = value
    return out


def load_hints() -> Dict[str, Dict[str, bool]]:
    """Tool -> its stated hints, as last recorded. Empty when never recorded or unreadable."""
    try:
        with open(ANNOTATIONS_PATH, encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except (FileNotFoundError, ValueError, OSError):
        return {}
    out: Dict[str, Dict[str, bool]] = {}
    for server, tools in (raw.items() if isinstance(raw, dict) else []):
        for tool, h in (tools.items() if isinstance(tools, dict) else []):
            stated = hints_of(h)
            if stated:
                out[str(tool)] = stated
    return out


TOOL_HINTS: Dict[str, Dict[str, bool]] = load_hints()
if TOOL_HINTS:
    logging.getLogger(__name__).info("[scopes] %d tool marks loaded (%d destructive) from %s", len(TOOL_HINTS),
                                     sum(1 for h in TOOL_HINTS.values() if h.get("destructiveHint") is True),
                                     ANNOTATIONS_PATH.name)


def match_tools(server: str, available: List[str], include: List[str], exclude: List[str]) -> List[str]:
    """Resolve short-name glob patterns against a server's tool list; keeps order of `include`."""
    out: List[str] = []
    for pat in include:
        for t in available:
            short = t.split("__")[-1]
            if fnmatch.fnmatchcase(short, pat) and not any(fnmatch.fnmatchcase(short, ex) for ex in exclude or []) and t not in out:
                out.append(t)
    return out


def _expand(text: str) -> str:
    return (text or "").replace("{ORG_ACCOUNT}", ORG_ACCOUNT).replace("{OWNER_ACCOUNT}", OWNER_ACCOUNT)


def build_scopes(reg: Dict[str, object], resolved: Dict[str, List[str]]) -> Dict[str, Dict[str, object]]:
    out: Dict[str, Dict[str, object]] = {}
    for name, spec in (reg.get("scopes") or {}).items():  # type: ignore[union-attr]
        spec = dict(spec)
        tools = list(spec.get("tools") or [])
        if not tools and spec.get("server"):
            avail = resolved.get(str(spec["server"]), [])
            tools = match_tools(str(spec["server"]), avail, list(spec.get("include") or []), list(spec.get("exclude") or []))
        out[name] = {"description": _expand(str(spec.get("description") or name)), "tools": tools,
                     "read": bool(spec.get("read")), "server": spec.get("server"),
                     "include": list(spec.get("include") or []), "exclude": list(spec.get("exclude") or [])}
    return out


_REGISTRY = load_registry()


def _load_registry_scopes() -> Dict[str, Dict[str, object]]:
    """The scopes written in scopes.yaml (never the added connections)."""
    return {k: dict(v) for k, v in (_REGISTRY.get("scopes") or {}).items()}  # type: ignore[union-attr]


def _registry_systems() -> Dict[str, object]:
    return dict(_REGISTRY.get("systems") or {})  # type: ignore[arg-type]


SCOPES: Dict[str, Dict[str, object]] = build_scopes(_REGISTRY, load_resolved())
READ_SCOPES: List[str] = [k for k, v in SCOPES.items() if v.get("read")]

# Owner-facing labels and plain-language synonyms (schedprop.py), loaded straight
# from scopes.yaml so the one registry stays the single source for both the Jev
# scope tree and schedule proposal wording.
LABELS: Dict[str, str] = {
    name: str(spec["label"]) for name, spec in (_REGISTRY.get("scopes") or {}).items()  # type: ignore[union-attr]
    if spec.get("label")
}
SYNONYMS: Dict[str, List[str]] = {
    name: list(spec.get("synonyms") or []) for name, spec in (_REGISTRY.get("scopes") or {}).items()  # type: ignore[union-attr]
}
ASK: Dict[str, str] = {
    name: str(spec["ask"]) for name, spec in (_REGISTRY.get("scopes") or {}).items()  # type: ignore[union-attr]
    if spec.get("ask")
}
WHERE_THINGS_LIVE: List[str] = list(_REGISTRY.get("where_things_live") or [])  # type: ignore[arg-type]

# Scopes a registry entry marks `explicit_only: true`: never added by a blanket
# "permission for everything" grant or any other automatic widening, no matter
# how read-only their tools are (see wording.truly_read_only / manager's
# _blanket_grant_scopes). A scope lands here only when it reads something as
# broad and personal as an owner's own message history -- granted the same way
# any other scope is, just never for free.
EXPLICIT_ONLY_SCOPES: set = {
    name for name, spec in (_REGISTRY.get("scopes") or {}).items()  # type: ignore[union-attr]
    if spec.get("explicit_only")
}

# Capabilities that require a task-specific choice, including after a refusal.
NO_AUTOMATIC_SCOPES: set = {
    name for name, spec in (_REGISTRY.get("scopes") or {}).items()
    if spec.get("automatic") is False
}

# Scopes a registry entry marks `owner_only: true`: only the verified owner's own request may hold
# one. Never in a role, never granted by a blanket yes, never asked of him for anyone else's request
# (gate/manager.py handle_access_ask, gate/hosttools.py request_access).
OWNER_ONLY_SCOPES: set = {
    name for name, spec in (_REGISTRY.get("scopes") or {}).items()  # type: ignore[union-attr]
    if spec.get("owner_only")
}

# The Jev scope tree, derived from the registry's systems.
SCOPE_TREE_SYSTEMS: Dict[str, str] = {k: _expand(str(v.get("description") or k)) for k, v in (_REGISTRY.get("systems") or {}).items()}  # type: ignore[union-attr]
SCOPE_TREE_ALWAYS: Dict[str, List[str]] = {k: list(v.get("always") or []) for k, v in (_REGISTRY.get("systems") or {}).items()}  # type: ignore[union-attr]
SCOPE_TREE_LEAVES: Dict[str, Dict[str, object]] = {
    k: {leaf: (str(l.get("question") or leaf), list(l.get("grants") or [])) for leaf, l in (v.get("leaves") or {}).items()}
    for k, v in (_REGISTRY.get("systems") or {}).items()  # type: ignore[union-attr]
}
# The public-data tools this instance has a connection for: one read scope of the public web system, which anyone may use
# (gate/publicread.py). Made here from the tools the registry's own scopes already carry.
from . import publicread as _publicread  # noqa: E402
if "public_web" in SCOPE_TREE_SYSTEMS and _publicread.SCOPE not in SCOPES and _publicread.record_tools(SCOPES):
    SCOPES[_publicread.SCOPE] = {"description": _publicread.SCOPE_DESCRIPTION, "read": True, "server": None,
                                 "tools": _publicread.record_tools(SCOPES), "include": [], "exclude": []}
    READ_SCOPES.append(_publicread.SCOPE)
    LABELS[_publicread.SCOPE] = ASK[_publicread.SCOPE] = _publicread.SCOPE_LABEL
    SYNONYMS[_publicread.SCOPE] = ["public records", "public filings"]
    SCOPE_TREE_LEAVES["public_web"][_publicread.SCOPE] = (_publicread.LEAF_QUESTION, [_publicread.SCOPE])


# ---------------------------------------------------------------------------
# Purposes for tools without a hand-written line: a template that names WHERE the
# tool acts (which account, site or system) before what it does, since telling
# an organization's website admin from the public web, or a club's calendar from
# the owner's own, is the judgment that goes wrong when a tool is described only
# by its verb. Where each of the owner's own servers acts is his, read from the
# instance's private file (private/scopes.yaml, server_home); the code keeps only
# the homes every instance has.
# ---------------------------------------------------------------------------


def _owned(text: str) -> str:
    """A private template with the account placeholders filled from the environment."""
    return _expand(str(text or ""))


_SERVER_HOME = {
    "playwright": f"the PUBLIC WEB in a headless browser (only for things outside {_OWNER_FIRST}'s own systems)",
    "inkbox": f"{_ASSISTANT_UPPER}'s OWN INKBOX (its mailbox, phone line, iMessage and address book)",
    "host": f"the {_SERVER_NAME.upper()} SERVER itself",
}
_SERVER_HOME.update({str(k): _owned(v) for k, v in (_private("scopes", "server_home", {}) or {}).items()})
_VERBS = {
    "list": "LIST", "get": "READ ONE", "search": "SEARCH", "read": "READ", "create": "CREATE", "update": "CHANGE",
    "delete": "DELETE", "replace": "REPLACE", "modify": "CHANGE", "append": "ADD ROWS TO", "insert": "INSERT INTO",
    "send": "SEND", "publish": "PUBLISH", "stage": "STAGE (prepare, not yet public)", "check": "CHECK", "manage": "MANAGE",
    "query": "QUERY", "mark": "MARK", "submit": "SUBMIT", "post": "POST", "reply": "REPLY IN", "pin": "PIN",
    "dismiss": "DISMISS", "download": "DOWNLOAD", "deploy": "DEPLOY", "restart": "RESTART", "stop": "STOP",
    "diagnose": "DIAGNOSE", "find": "FIND", "validate": "VALIDATE", "archive": "ARCHIVE", "grant": "GRANT",
    "revoke": "REVOKE", "set": "SET", "import": "IMPORT", "copy": "COPY", "export": "EXPORT", "format": "FORMAT",
}
# Tool-name prefixes stripped before the verb is read; the owner's own servers add theirs first.
_PREFIXES = tuple(str(p) for p in (_private("scopes", "tool_prefixes", []) or [])) + ("bs_", "ga_", "ig_", "li_", "inkbox_")


def purpose_for(name: str) -> str:
    """The hand-written purpose, else a templated one naming the tool's home and verb,
    else the server's own description, else the name."""
    if name in TOOL_PURPOSE:
        return TOOL_PURPOSE[name]
    parts = name.split("__")
    server, short = (parts[1], parts[2]) if len(parts) >= 3 else ("", name)
    home = _SERVER_HOME.get(server)
    bare = short
    for p in _PREFIXES:
        if bare.startswith(p):
            bare = bare[len(p):]
            break
    words = bare.split("_")
    verb = _VERBS.get(words[0]) if words else None
    obj = " ".join(words[1:]) if verb else " ".join(words)
    desc = (TOOL_DESCRIPTIONS.get(name) or "").strip()
    desc = (desc[:160] + ("..." if len(desc) > 160 else "")) if desc else ""
    if home:
        head = f"{verb} {obj}".strip() if verb else short.replace("_", " ")
        return f"{head.upper() if verb else head}: on {home}." + (f" {desc}" if desc else "")
    return desc or name


def _scope_system() -> Dict[str, str]:
    m: Dict[str, str] = {}
    for sysname in SCOPE_TREE_SYSTEMS:
        for sc in SCOPE_TREE_ALWAYS.get(sysname, []):
            m.setdefault(sc, sysname)
        for _, (_, grants) in SCOPE_TREE_LEAVES.get(sysname, {}).items():
            for sc in grants:
                m.setdefault(sc, sysname)
    return m


SCOPE_SYSTEM: Dict[str, str] = _scope_system()

# What a system needs on this machine before the scope tree may offer it. Systems
# backed by an MCP server are offered when at least one of their scopes resolved to
# tools; `requires:` in the registry names a backend the gateway reaches itself.
SYSTEM_REQUIRES: Dict[str, str] = {k: str(v.get("requires") or "") for k, v in (_REGISTRY.get("systems") or {}).items()}  # type: ignore[union-attr]


def _backend_up(need: str) -> bool:
    if need == "graphiti":
        from . import graphmem
        return graphmem.enabled()
    if need == "mac_link":   # the owner's Mac files: the main instance only (hosttools.mac_files_enabled)
        import os as _os
        from . import ccsessions
        return ccsessions.enabled() and str(_os.environ.get("MAC_FILES_ENABLED", "1")).strip().lower() not in ("0", "false", "no", "off")
    if need == "mac_control_link":   # changing the owner's Mac: the main instance only (hosttools.mac_control_enabled)
        from .hosttools import mac_control_enabled
        return mac_control_enabled()
    if need == "mac_messages_link":   # the owner's Messages on his Mac: the main instance only, MAC_MESSAGES_ENABLED=1
        from .hosttools import mac_messages_enabled
        return mac_messages_enabled()
    if need == "skills":
        from .hosttools import skills_dir
        try:
            return skills_dir().is_dir() and any((d / "SKILL.md").is_file() for d in skills_dir().iterdir() if d.is_dir())
        except OSError:
            return False
    if need == "vault":
        from .vaultscopes import vault_dir
        root = vault_dir()
        try:
            return root.is_dir() and next(root.rglob("*.md"), None) is not None
        except OSError:
            return False
    return True


def system_available(sysname: str) -> bool:
    """Whether the scope tree may offer this system: its backend is there and at least
    one scope it grants has tools. A system Blatbot cannot reach is never picked, so a
    run is never handed a scope that resolves to nothing."""
    if not _backend_up(SYSTEM_REQUIRES.get(sysname, "")):
        return False
    grants = list(SCOPE_TREE_ALWAYS.get(sysname, []))
    for _, (_, g) in SCOPE_TREE_LEAVES.get(sysname, {}).items():
        grants += list(g)  # type: ignore[arg-type]
    return any(SCOPES.get(sc, {}).get("tools") for sc in grants)  # type: ignore[union-attr]


def available_systems() -> Dict[str, str]:
    """SCOPE_TREE_SYSTEMS limited to the systems Blatbot can reach right now."""
    from . import connections
    connections.apply()
    return {k: v for k, v in SCOPE_TREE_SYSTEMS.items() if system_available(k)}
TOOL_SYSTEM: Dict[str, str] = {}
for _sc, _v in SCOPES.items():
    for _t in _v["tools"]:  # type: ignore[union-attr]
        TOOL_SYSTEM.setdefault(_t, SCOPE_SYSTEM.get(_sc, "other"))


def tools_by_system(tools: List[str]) -> Dict[str, List[str]]:
    """Group tool names by the registry system they belong to (order preserved)."""
    out: Dict[str, List[str]] = {}
    for t in tools:
        out.setdefault(TOOL_SYSTEM.get(t, "other"), []).append(t)
    return out


def registry_problems() -> List[str]:
    """Consistency checks: every granted scope exists, every scope has tools."""
    problems: List[str] = []
    for sysname, leaves in SCOPE_TREE_LEAVES.items():
        for leaf, (_, grants) in leaves.items():
            for g in grants:
                if g not in SCOPES:
                    problems.append(f"system {sysname} leaf {leaf} grants unknown scope {g}")
        for g in SCOPE_TREE_ALWAYS.get(sysname, []):
            if g not in SCOPES:
                problems.append(f"system {sysname} always-grants unknown scope {g}")
    for name in SCOPES:
        if name not in SCOPE_SYSTEM:
            problems.append(f"scope {name} belongs to no system in the tree")
    for name, v in SCOPES.items():
        if not v["tools"]:
            problems.append(f"scope {name} has no tools" + (" (run `inkbox-claude scopes sync`)" if v.get("server") else ""))
    return problems



# ---------------------------------------------------------------------------
# Knowledge scopes: discovered from the vault's own folder structure (see
# vaultscopes.py), not a list typed here. Merged into SCOPES/SCOPE_SYSTEM so the
# existing role storage, console scope validation and the scopes breakdown
# endpoint carry them with no change of their own: a knowledge scope is a scope
# like any other, grouped under the system name "vault". vault_read (above)
# keeps meaning the whole vault and is unaffected by this.
# ---------------------------------------------------------------------------

VAULT_TOOLS = ["mcp__host__vault_search", "mcp__host__vault_read", "mcp__host__vault_list"]
VAULT_SYSTEM = "vault"


def refresh_vault_scopes(force: bool = False) -> None:
    """Recompute the knowledge scopes from the vault folder and merge them into
    SCOPES/SCOPE_SYSTEM in place (mutated, not reassigned, so every module that
    imported the dict already sees the update). Safe to call often: discovery
    itself is cached against the folder's own mtimes."""
    from . import vaultscopes
    try:
        discovered = vaultscopes.discover_cached(force=force)
    except Exception:
        return
    stale = [name for name, system in SCOPE_SYSTEM.items() if system == VAULT_SYSTEM and name not in discovered]
    for name in stale:
        SCOPES.pop(name, None)
        SCOPE_SYSTEM.pop(name, None)
        LABELS.pop(name, None)
        ASK.pop(name, None)
    for name, info in discovered.items():
        SCOPES[name] = {
            "description": info.description or info.title,
            "tools": list(VAULT_TOOLS),
            "read": True,
            "server": None,
            "include": [],
            "exclude": [],
            "vault_paths": list(info.prefixes),
            "vault_title": info.title,
        }
        SCOPE_SYSTEM[name] = VAULT_SYSTEM
        # Named by the folder itself, so an access ask or an approval says exactly which
        # of the owner's notes it opens ("read your notes in Projects / Acme"), never a
        # note's own first lines.
        from .knowledge import folder_title
        where = folder_title(name, SCOPES)
        LABELS[name] = f"read your notes in {where}"
        ASK[name] = f"read your notes in {where}"


refresh_vault_scopes()

ALWAYS_TOOLS = ["mcp__host__rows_where"]     # analysis over gathered results: granted with any scope


def tools_for(scopes: List[str]) -> List[str]:
    out: List[str] = []
    for s in scopes:
        for t in SCOPES.get(s, {"tools": []})["tools"]:  # type: ignore[union-attr,index]
            if t not in out:
                out.append(t)
    if out:
        out += [t for t in ALWAYS_TOOLS if t not in out]
        from .settings import get as get_setting
        try:
            if get_setting("GATE_FOLLOWUPS"):
                out += [t for t in ("mcp__host__set_followup", "mcp__host__cancel_followup", "mcp__host__wait_for",
                                    "mcp__host__change_schedule")
                        if t not in out]
            if get_setting("GATE_ACCESS_ASKS") and "mcp__host__request_access" not in out:
                out.append("mcp__host__request_access")
            # Every run with any scope can end the article's three ways: send a message,
            # decide nothing needs sending, or ask the owner (gate/outcomes.py).
            if get_setting("GATE_RUN_OUTCOMES"):
                out += [t for t in ("mcp__host__send_message", "mcp__host__nothing_to_send",
                                    "mcp__host__where_to_reach", "mcp__host__react_message") if t not in out]
            from .outcomes import ASK_TOOL
            from .settings import ASK_SETTING
            if get_setting(ASK_SETTING) and ASK_TOOL not in out:
                out.append(ASK_TOOL)
        except Exception as exc:
            logging.getLogger(__name__).warning("[gate] follow-up tools unavailable: %s", exc)
    return out


_SEND_TOOLS = ("inkbox_send_imessage", "inkbox_send_sms", "inkbox_send_email", "inkbox_send_whatsapp")


def _norm(v: str) -> str:
    v = (v or "").strip().lower()
    digits = "".join(ch for ch in v if ch.isdigit())
    return digits[-10:] if digits and "@" not in v and len(digits) >= 7 else v


def sends_to_requester(tool_name: str, args: dict, protected: list) -> bool:
    """True when a send tool is aimed at the person who asked (their address, phone
    or conversation). The gateway delivers results itself; an executor sending the
    answer as well means the requester gets it twice."""
    short = tool_name.split("__")[-1]
    if short not in _SEND_TOOLS:
        return False
    keys = {_norm(p) for p in protected if p}
    targets = []
    to = args.get("to")
    targets += to if isinstance(to, list) else ([to] if to else [])
    if args.get("conversation_id"):
        targets.append(args["conversation_id"])
    return any(_norm(str(t)) in keys for t in targets)


def blocks_requester_send(req, tool_name: str, args: dict, protected: list) -> bool:
    """True when a send must be refused because the gateway already delivers the result
    to that person. A scheduled run is exempt: the owner approved the schedule, its prompt and
    its send scopes, so a message it sends him is the job itself, not a duplicate answer."""
    if getattr(req, "schedule_id", None):
        return False
    return sends_to_requester(tool_name, args, list(protected) + [req.sender, req.chat_id])


# What each tool is FOR, in the words a task uses. Shown to the judgment that picks
# the next tool instead of the servers' own (often long, implementation-flavoured)
# descriptions. Tools not listed fall back to the server's description.
_OWNER_UPPER = _OWNER_FIRST.upper()
_SERVER_UPPER = _SERVER_NAME.upper()
TOOL_PURPOSE: Dict[str, str] = {
    "mcp__host__rows_where": "COUNT OR FILTER ROWS of a result ALREADY GATHERED (a sheet read, a calendar list, search hits) by a text they contain, optionally within one column. Exact counts; the matching rows come back. Use it after a read, never instead of one.",
    "mcp__host__memory_search": f"SEARCH {_ASSISTANT_UPPER}'S LONG-TERM MEMORY (a graph of dated facts from every past conversation, any channel): who someone is, what they asked for, what was agreed, decided or done, and when. Use it to look back past the recent conversation. Read-only; not {_OWNER_FIRST}'s written notes and not live state. A text {_OWNER_FIRST} asked to keep word for word is an episode of its own (t-<number>): these facts only summarize it, so read it whole with memory_episodes and quote it unchanged; when he says to save or remember an exact message or template, call saved_text_save with his words for the title.",
    "mcp__host__memory_episodes": f"READ WHAT WAS SAID, WORD FOR WORD, from {_ASSISTANT_UPPER}'S LONG-TERM MEMORY: whole episodes (each message, each day of a team Telegram chat, each ledger email, each text {_OWNER_FIRST} asked to keep word for word) with who, where and when; find by words, meaning, person, chat or date, or open one with the conversation around it. Use for 'what exactly did X say', to quote someone, or to read a conversation back; memory_search gives facts, this gives the words. Read-only.",
    "mcp__host__vault_search": f"SEARCH {_OWNER_UPPER}'S SECOND BRAIN (his Obsidian vault of notes) for notes containing every word of a query: what he has written down about a project, a person, a decision, a preference. Read-only.",
    "mcp__host__vault_read": "READ ONE VAULT NOTE IN FULL by the path vault_search or vault_list printed, or by title. Read-only.",
    "mcp__host__vault_list": f"LIST THE NOTES in {_OWNER_FIRST}'s vault, all or under one folder (Projects, Areas, Daily, Reference, Inbox, Archive). Read-only.",
    "mcp__host__skill_list": f"LIST {_OWNER_UPPER}'S SKILLS (his saved procedures for recurring jobs, mirrored from his Mac as he writes them), each with what it is for; give words to narrow. Read-only. Follow with skill_read.",
    "mcp__host__skill_read": "READ ONE SKILL IN FULL by name (its steps and rules), then carry it out with the tools this request holds; `file` reads another file in the skill. Read-only.",
    "mcp__host__render_image": "DRAW AN IMAGE AS SVG CODE AND RENDER IT TO PNG (logos, icons, diagrams, cards, contact sheets of variants), then look at it, fix it and send it with send_message images. No image model: you write the vector shapes.",
    "mcp__host__claude_sessions": f"WHAT {_OWNER_UPPER}'S CLAUDE CODE SESSIONS ARE UP TO, on his Mac and on {_SERVER_NAME}: machine, folder, last activity, working or idle, his latest ask, a short gist. Use for 'what's claude doing', 'what are my sessions up to'. Pass session=<id> for one in detail. Only reads them (claude_session_send passes a message in), {_OWNER_FIRST} only.",
    "mcp__host__claude_session_send": f"PASS {_OWNER_UPPER}'S MESSAGE INTO ONE OF HIS LIVE CLAUDE CODE SESSIONS (Mac or {_SERVER_NAME}) as its next message: 'tell the session that ...', 'tell that claude ...', 'pass this to the website session'. session = id prefix or words that pick out one open session; message = his words as given, nothing added. Says whether it was delivered and why not. {_OWNER_FIRST} only.",
    "mcp__host__change_mac_work": f"CHANGE A DECK, DOCUMENT OR SHEET {_OWNER_UPPER} MADE WITH CLAUDE ON HIS MAC from his bare words ('tighten slide 4 on the deck', 'make the pitch deck punchier') and have the new version and a preview texted to him when the session is done. Pass instruction = his words exactly; it finds the file and the session itself. {_OWNER_FIRST} only.",
    "mcp__host__get_mac_work": f"GET A DECK OR FILE {_OWNER_UPPER} MADE WITH CLAUDE ON HIS MAC, as it is, fetched with a slide preview, to attach with send_message files=[...]: 'circulate the deck', 'send the group the budget deck'. Look here before saying a deck is not in Drive. {_OWNER_FIRST} only.",
    "mcp__host__claude_session_read": f"READ ONE OF {_OWNER_UPPER}'S CLAUDE SESSIONS IN FULL: its replies and his asks after a point, and the files it wrote or changed. Read-only; {_OWNER_FIRST} only.",
    "mcp__host__mac_files_write": f"CHANGE FILES ON {_OWNER_UPPER}'S OWN MAC, live: make a folder, write or append a text file, move, rename, copy, delete to the Trash. Nothing is replaced or erased; refuses Documents, secrets and possible patient data; {_OWNER_FIRST} only.",
    "mcp__host__mac_shell": f"RUN A COMMAND ON {_OWNER_UPPER}'S OWN MAC (sandboxed: no network, writes only in his home) or open a file or app there in the background: for builds, tests, git status, conversions, counts. Never rm, kill, open -a, osascript or sends; {_OWNER_FIRST} only.",
    "mcp__host__mac_files": f"READ FILES ON {_OWNER_UPPER}'S OWN MAC, live (Desktop, Downloads, Documents, project folders): list a folder, find files by name or content, read one file's text. Read-only; refuses secrets and possible patient data; {_OWNER_FIRST} only.",
    "mcp__host__mac_messages": f"READ {_OWNER_UPPER}'S TEXTS (iMessage and SMS) ON HIS MAC, live: his recent chats, one chat's messages (by a contact's name, a group's name, a number or email), a search of his texts, a contact's numbers and emails. Read-only; patient data never shown; {_OWNER_FIRST} only.",
    "mcp__host__texts_brief": f"SHOW {_OWNER_UPPER} HIS TEXTS AS ONE CARD: after mac_messages action=brief, one lead sentence and one item per chat (who, the ask in a few words, reply or FYI); sent to him with Reply and Open buttons. The whole answer to 'see my messages'.",
    "mcp__host__imessage_send": f"SEND ONE TEXT AS {_OWNER_UPPER} from his own Messages to one chat (a contact's name, a group, a number or email). Always held for his yes on the exact words; complete text only.",
    "mcp__host__code_list": f"LIST {_OWNER_UPPER}'S CODE: the repositories, or the files under a folder of one. Start here to find where something lives. Read-only.",
    "mcp__host__code_search": f"SEARCH {_OWNER_UPPER}'S CODE for lines containing a text (a component, function, class, error message); omit repo for every repository. Read-only.",
    "mcp__host__code_read": f"READ ONE FILE OF {_OWNER_UPPER}'S CODE by the path code_list or code_search printed, a range of lines at a time. Read-only.",
    "mcp__host__code_log": f"RECENT COMMITS IN {_OWNER_UPPER}'S CODE, optionally only those touching one path: what changed lately and when. Read-only.",
    "mcp__host__host_status": f"WHAT IS RUNNING ON {_SERVER_UPPER} (the server {_ASSISTANT} runs on): containers, services, uptime, disk, memory, GPUs. Read-only.",
    # web
    "mcp__playwright__browser_search": f"SEARCH THE PUBLIC WEB (last resort for facts that live OUTSIDE {_OWNER_FIRST}'s own systems): a person's LinkedIn or employer, an outside organization's leadership, an article, a public page. Not for anything that lives in the owner's own sheets, forms, rosters, calendars or inboxes; use those tools first.",
    "mcp__playwright__browser_navigate": "OPEN A PUBLIC WEB PAGE by URL in the browser (a search result, a profile, an article). Only for things online; follow with browser_snapshot or browser_find to read it.",
    "mcp__playwright__browser_snapshot": "READ THE CURRENT PAGE: the full text and links of the page that is open.",
    "mcp__playwright__browser_find": "FIND TEXT ON THE CURRENT PAGE: locate a name, number or phrase on the open page and read around it.",
    "mcp__playwright__browser_wait_for": "WAIT for the page to finish loading or for text to appear (only after a page opened blank).",
    "mcp__playwright__browser_navigate_back": "GO BACK to the previous page.",
    "mcp__playwright__browser_click": "CLICK a button or link on the open page.",
    "mcp__playwright__browser_type": "TYPE into a field on the open page.",
    "mcp__playwright__browser_fill_form": "FILL a form's fields on the open page.",
    # Inkbox (Blatbot's own mailbox, phone, contacts)
    "mcp__inkbox__inkbox_get_contact": f"LOOK UP A CONTACT in {_ASSISTANT}'s address book by name, email or phone: returns their email, phone and notes. First stop for 'what is X's email / number'.",
    "mcp__inkbox__inkbox_list_contacts": f"LIST {_ASSISTANT}'s contacts (names, emails, phones).",
    "mcp__inkbox__inkbox_list_emails": f"LIST recent emails in {_ASSISTANT}'s own mailbox.",
    "mcp__inkbox__inkbox_send_email": f"SEND AN EMAIL from {_ASSISTANT}'s mailbox to someone else.",
    "mcp__inkbox__inkbox_send_sms": f"SEND A TEXT (SMS) from {_ASSISTANT}'s number to someone else.",
    "mcp__inkbox__inkbox_send_imessage": f"SEND AN IMESSAGE from {_ASSISTANT}'s line to someone else.",
    "mcp__inkbox__inkbox_send_whatsapp": f"SEND A WHATSAPP MESSAGE from {_ASSISTANT}'s WhatsApp line to someone who has written to it.",
    "mcp__inkbox__inkbox_list_whatsapp_conversations": f"LIST {_ASSISTANT}'s WhatsApp chats, direct and group, with their conversation ids.",
    "mcp__inkbox__inkbox_get_whatsapp_conversation": f"READ one of {_ASSISTANT}'s WhatsApp chats: recent messages by conversation id.",
}
# The purpose lines of the owner's own tools (his accounts, his code, his organizations' sites) and his
# own wording of a few general ones are his: read from private/scopes.yaml (tool_purpose), over the above.
TOOL_PURPOSE.update({str(k): _owned(v) for k, v in (_private("scopes", "tool_purpose", {}) or {}).items()})


def scope_for_tool(tool: str) -> Optional[str]:
    """The one permission to ask for when this tool was refused. Several scopes can carry
    the same tool (every notes folder carries the notes search, for one); asking for all
    of them is noise. A whole-system scope beats a folder-level one, and among those the
    narrowest, so the ask is the smallest grant that lets the tool run."""
    owners = [name for name, spec in SCOPES.items() if tool in (spec.get("tools") or [])]
    if not owners:
        return None
    return min(owners, key=lambda n: (":" in n, len(SCOPES[n].get("tools") or []), n))


# ---------------------------------------------------------------------------
# blatbot_admin: Blatbot's own settings (see gate/hosttools.py ADMIN_* tools).
# Deliberately NOT a key in scopes.yaml/SCOPES: add_role_scope/upsert_role
# validate scope names against SCOPES, so no role can ever be granted this
# scope through the console or any admin tool -- the owner's standing-scope
# grant in manager.py._standing_scopes (which appends BLATBOT_ADMIN_SCOPE only
# for the verified commander) is the one and only path to it. tools_for below
# is redefined, not edited in place, to keep this addition small and separate
# from the generated registry above.
# ---------------------------------------------------------------------------

BLATBOT_ADMIN_SCOPE = "blatbot_admin"
BLATBOT_ADMIN_TOOLS: List[str] = [
    "mcp__host__admin_list_settings",
    "mcp__host__admin_get_setting",
    "mcp__host__admin_set_setting",
    "mcp__host__admin_list_roles",
    "mcp__host__admin_set_role_scopes",
    "mcp__host__admin_create_role",
    "mcp__host__admin_set_person_role",
    "mcp__host__admin_schedule",
    "mcp__host__admin_set_chat_mode",
    "mcp__host__admin_set_person_access",
    "mcp__host__admin_show_access",
]
# The owner's other access tools offered under the same admin scope, named with what they act on: letting a role
# read one of the texts he asked to keep word for word (gate/savedtexts.py; always held for his yes,
# hosttools.OWN_CHANGES_ALWAYS_HELD).
ADMIN_SCOPE_TOOLS: List[str] = ["mcp__host__saved_text_share"]

_generated_tools_for = tools_for

# Reading the public web is every run's without asking (the owner's rule, 2026-11-28: on by
# default, with no ping each time): searching and reading
# public pages, never acting on them. Granted to every run whatever its judged scopes, and
# never on its own a reason to ask the owner. browser_act, sends, Drive, mail and the rest keep
# their approval rules.
DEFAULT_SCOPES: List[str] = [s for s in ("web", "browser_read") if s in SCOPES]
# Stored files are every run's too: on a team ledger instance (LEDGER_FILES) the files posted in the team's own
# chats, for the owner and the team role alike; on Blatbot every file received, where the tools
# themselves hold anyone but the owner to the files of the chat they asked in. Posting one goes only
# into the chat the request came from.
from . import ledgerfiles as _ledgerfiles  # noqa: E402
if _ledgerfiles.registered() and _ledgerfiles.SCOPE in SCOPES:
    DEFAULT_SCOPES.append(_ledgerfiles.SCOPE)
    TOOL_PURPOSE.update(_ledgerfiles.PURPOSE)


from . import savedtexts as _savedtexts  # noqa: E402
TOOL_PURPOSE.update(_savedtexts.PURPOSE)

# A Telegram group's photo, set through the owner's account or the bot (gate/tgphoto.py).
from . import tgphoto as _tgphoto  # noqa: E402
TOOL_PURPOSE[_tgphoto.TOOL] = _tgphoto.PURPOSE
from . import toolchat as _toolchat  # noqa: E402
TOOL_PURPOSE.update(_toolchat.PURPOSE)
from . import goaltools as _goaltools  # noqa: E402
TOOL_PURPOSE.update(_goaltools.PURPOSE)

# Deleting the assistant's own Telegram messages through its bot (gate/tgdelete.py).
from . import tgdelete as _tgdelete  # noqa: E402
TOOL_PURPOSE[_tgdelete.TOOL] = _tgdelete.PURPOSE

# A review of a proof, sent as a message into the session that sent the proof (gate/reviewsend.py).
from . import reviewsend as _reviewsend  # noqa: E402
TOOL_PURPOSE[_reviewsend.TOOL] = _reviewsend.PURPOSE

# A file the course site downloaded is read with the bot's own reader (gate/coursefiles.py).
from . import coursefiles as _coursefiles  # noqa: E402
TOOL_PURPOSE[_coursefiles.TOOL] = (
    "READ A FILE THE COURSE SITE DOWNLOADED (a rubric, the directions, a reading) by the path the bs_download "
    "tool returned: its text and pictures of a PDF's first pages. Read-only; only the course download folder.")


# A document a run made is looked at before it is described (gate/madedocs.py), and the Docs styling
# tools say their units on every Google connection (gate/docunits.py): their own descriptions do not
# say that line_spacing is a multiple, and a percent put one line on each page (2026-12-13).
from . import docunits as _docunits, madedocs as _madedocs  # noqa: E402
TOOL_PURPOSE[_madedocs.LOOK_TOOL] = (
    "LOOK AT A DOCUMENT THIS TASK MADE (a PDF it exported, a Doc or deck it created) before describing it to "
    "anyone: its real page count, the words on each page, blank or nearly blank pages, and pictures of the "
    "pages. Read-only; only files this task made.")
for _t in [t for t in TOOL_DESCRIPTIONS if _docunits.is_docs_tool(t)]:
    TOOL_PURPOSE.setdefault(_t, (
        "STYLE A GOOGLE DOC: " + ("change paragraph style (alignment, spacing, indents, headings) on a range. "
                                  if _t.endswith("__" + _docunits.PARAGRAPH_TOOL) else
                                  "several edits to one Doc in one call (insert, format, paragraph and page style). ")
        + _docunits.UNIT_WORDS))


def needs_asking(scopes: List[str]) -> List[str]:
    """The scopes in `scopes` that are not every run's by default."""
    return [s for s in (scopes or []) if s not in DEFAULT_SCOPES]


# Lookups anyone may ask for (the owner, 2026-12-17: "public records like linkedin shouldn't require permission"):
# read scopes that touch only public information. Any sender the assistant answers may use them without asking
# him, beside their own roles' reads. GATE_PUBLIC_SCOPES names them (comma separated; "none" for no lookups at
# all); blank means the read scopes of the registry's public web system, and none when it has no such system.
PUBLIC_SYSTEM = "public_web"
PUBLIC_KNOB = "GATE_PUBLIC_SCOPES"
_EVERY_RUNS_WEB = ("web", "browser_read")      # DEFAULT_SCOPES that read the web


def _public_setting() -> List[str]:
    try:
        from . import settings
        raw = str(settings.get(PUBLIC_KNOB) or "")
    except Exception:  # noqa: BLE001 - an unreadable setting is the default
        raw = ""
    return [x for x in (w.strip() for w in raw.replace(";", ",").split(",")) if x]


def public_scopes() -> List[str]:
    """The public set: the scopes GATE_PUBLIC_SCOPES names (registry scopes only), else the public web system's
    read scopes and the public-data tools this instance has (publicread.SCOPE)."""
    named = _public_setting()
    if any(n.lower() == "none" for n in named):
        return []
    if named:
        return [n for n in dict.fromkeys(named) if n in SCOPES]
    if PUBLIC_SYSTEM not in SCOPE_TREE_SYSTEMS:
        return []
    from .workscope import system_scopes
    return [s for s in system_scopes(PUBLIC_SYSTEM) if s in READ_SCOPES]


def free_for_anyone() -> List[str]:
    """What any sender may use without asking the owner, roles aside: the public set and every run's own stored
    files. With the setting left blank, every run's web reads too (as before it existed); once he names the set,
    only what he named."""
    base = list(DEFAULT_SCOPES) if not _public_setting() else [s for s in DEFAULT_SCOPES if s not in _EVERY_RUNS_WEB]
    return list(dict.fromkeys(public_scopes() + base))


def implied_for_anyone() -> List[str]:
    """The web reads every run carries whatever it asked for (tools_for), counted as asked for when the owner has
    named the public set himself and left web reading out of it altogether ("none", or only other scopes)."""
    public = public_scopes()
    if not _public_setting() or any(s in public for s in _EVERY_RUNS_WEB):
        return []
    return [s for s in DEFAULT_SCOPES if s in _EVERY_RUNS_WEB]


# Connections the owner added himself (gate/connections.py), merged into the dicts above in place.
from . import connections as _connections  # noqa: E402
_connections.apply()


# Owner-only scopes whose tools are held to his own requests even if some scope list names them.
OWNER_GATED_SCOPES = ("skills_read", "saved_texts_write")


def owner_gated_tools() -> List[str]:
    """Tools only the owner's own request may use even if some scope list names them: his skills and the
    servers mirrored from his Mac (gate/macsync.py). Checked again where a run is built and where a
    tool is called, beneath the owner-only scopes that stop anyone else being granted them."""
    _connections.apply()
    try:
        from . import macsync
        mac = set(macsync.names())
    except Exception:  # noqa: BLE001
        mac = set()
    out: List[str] = []
    for name, spec in SCOPES.items():
        if name in OWNER_GATED_SCOPES or (spec.get("connection") in mac):
            out += [t for t in spec["tools"] if t not in out]  # type: ignore[union-attr]
    return out


def tools_for(scopes: List[str]) -> List[str]:
    _connections.apply()
    scopes = list(scopes or []) + [s for s in DEFAULT_SCOPES if s not in (scopes or [])]
    out = _generated_tools_for(scopes)
    if BLATBOT_ADMIN_SCOPE in (scopes or []):
        out += [t for t in BLATBOT_ADMIN_TOOLS + ADMIN_SCOPE_TOOLS if t not in out]
    return out
