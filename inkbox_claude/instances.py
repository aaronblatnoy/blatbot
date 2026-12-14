"""Create, list and remove gateway instances: one code path for the dashboard button and the CLI.

One codebase runs several assistants. A second built-in one may be stood up by hand: a
profile, an env file, a state folder, a systemd user unit, a port and its own database. `create`
does all of that from one name:

    name "Ops Helper"  ->  slug ops-helper
    ~/ops-helper/                 state folder (0700): gate.db (its own SQLite database), exec/,
                                  logs/, home/ (the HOME its Claude Code runs see), scopes.yaml
    ~/ops-helper/.env             freshly generated secrets only, mode 600
    ~/.config/blatbot-instances/ops-helper.yaml   the instance profile (INSTANCE_PROFILE)
    ~/.config/systemd/user/blatbot-ops-helper.service   PartOf=blatbot.service, so every
                                  Blatbot deploy restarts it on the new code too
    a free port in 8781-8799

A new instance starts with the safe default scopes (deploy/instances/new/scopes.yaml), an empty
~/.claude.json (no MCP servers) and none of Blatbot's secrets, connections, memory or files. Its
long-term memory is its own and chosen at creation (`memory`): its own local store (the default),
its own group in the Graphiti service (bot_<slug>, never Blatbot's), or none; `configure`
changes it later. It
has no channel either: a Telegram bot token, email or phone is added afterwards through the
connections flow. The one step left for a person is signing the instance's agent in to its own
Claude account, which `login_command` names and `inkbox-claude instance login <slug>` performs:
it runs the bundled Claude Code CLI's own sign-in with HOME set to the instance's home, so the
credentials land in the .claude folder of ~/<slug>'s own home and only that instance's runs use them.

Blatbot and the second built-in instance (SECOND, from the private folder) are listed too (as built in)
but can never be created over or removed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .instance import OWNER_NAME, SERVER_NAME, private

# The second built-in instance's slug (its profile is <private folder>/deploy/instances/<slug>.yaml), or "".
SECOND = str(private("instances", "second_builtin", "") or "").strip().lower()

MARKER = ".blatbot-instance"
PORTS = [p for p in range(8781, 8800) if p != 8793]   # 8793 is the dashboard
UNIT_PREFIX = "blatbot-"
RESERVED = {"blatbot", "app", "home", "console", "admin", "root", "tmp", "logs", "config",
            "local", "share", "bin", "etc", "var", "new", "instance", "instances", "telegram-user",
            "blatbot-console", "agent-files"} | ({SECOND, SECOND + "-bridge"} if SECOND else set())
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,22}[a-z0-9]$")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 .'-]{1,39}$")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class InstanceError(ValueError):
    """A plain refusal or failure, worded for the person who pressed the button."""


# -- what each bot may be configured with -------------------------------------------------------
# Every bot keeps the same architecture (inbox, runs and sessions, permissions, memory, timers,
# outbox); these are the parts that are its own and chosen per bot. `logo` is the real
# organization's own domain, for its logo on the dashboard.

MEMORY: Dict[str, Dict[str, Any]] = {
    "local": {"title": "Own store", "logo": "sqlite.org"},
    "graph": {"title": "Own graph", "logo": "getzep.com"},
    "none": {"title": "None", "logo": ""},
}
DEFAULT_MEMORY = "local"

# Secrets a bot may be given from the dashboard, by name: its agent's keys (agents.py). Values
# go only into the bot's own env file (mode 600) and are never shown back.
def secret_names() -> List[str]:
    from . import agents, contacts
    return sorted({k for d in agents.DRIVERS.values() for k in d["keys"]} | set(contacts.SECRETS))


# -- where things live -------------------------------------------------------------------------

def user_home() -> Path:
    """The account's own home (password database), not $HOME: a second instance's process may have
    HOME set to a folder of its own and must still find the real folders."""
    from .profile import _user_home
    return Path(os.getenv("BLATBOT_INSTANCES_ROOT") or _user_home())


def registry_dir() -> Path:
    return Path(os.getenv("BLATBOT_INSTANCES_DIR") or user_home() / ".config" / "blatbot-instances")


def unit_dir() -> Path:
    return Path(os.getenv("BLATBOT_UNIT_DIR") or user_home() / ".config" / "systemd" / "user")


def app_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def cli_path() -> Path:
    return Path(sys.prefix) / "bin" / "inkbox-claude"


def claude_cli() -> str:
    """The Claude Code CLI the gateway's runs use (bundled with the agent SDK)."""
    try:
        import claude_agent_sdk
        bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
        if bundled.exists():
            return str(bundled)
    except Exception:  # noqa: BLE001
        pass
    return shutil.which("claude") or "claude"


def _server() -> str:
    return SERVER_NAME


def _dashboard_origins() -> str:
    """The dashboard's origin(s), so a new instance's console API answers it. Taken from this
    process, or else read by name from Blatbot's env file (never printed)."""
    got = (os.getenv("CONSOLE_ALLOWED_ORIGINS") or "").strip()
    if got:
        return got
    return _env_value(user_home() / "blatbot" / ".env", "CONSOLE_ALLOWED_ORIGINS")


def _env_value(path: Path, key: str) -> str:
    try:
        from .profile import parse_env_file
        for k, v in parse_env_file(str(path)):
            if k == key:
                return v
    except OSError:
        pass
    return ""


def _set_env_lines(path: Path, updates: Dict[str, Optional[str]]) -> None:
    """Set or (None) drop KEY=VALUE lines in an instance's private env file; mode stays 600."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in updates:
            seen.add(key)
            if updates[key] is not None:
                out.append(f"{key}={updates[key]}")
            continue
        out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in seen and v is not None]
    _write_private(path, "\n".join(out) + "\n")


def graph_url() -> str:
    """The Graphiti service Blatbot's memory uses (read by name, never printed); "" if none."""
    return (os.getenv("GRAPHITI_URL") or "").strip() or _env_value(user_home() / "blatbot" / ".env", "GRAPHITI_URL")


def graph_group(slug: str) -> str:
    """A created bot's own graph group: never Blatbot's ("blatbot") or the second built-in's."""
    return "bot_" + re.sub(r"[^a-z0-9]", "_", slug)


def _memory_env(choice: str, slug: str, folder: Path) -> Dict[str, Optional[str]]:
    """Profile env for a memory choice. Keys set to None are removed."""
    if choice not in MEMORY:
        raise InstanceError("No such memory choice.")
    if choice == "graph":
        if not graph_url():
            raise InstanceError("No graph service on this server.")
        return {"MEMORY_BACKEND": "graphiti", "GRAPHITI_GROUP": graph_group(slug), "MEMORY_LOCAL_PATH": None}
    if choice == "local":
        return {"MEMORY_BACKEND": "local", "MEMORY_LOCAL_PATH": f"{folder}/memory.db", "GRAPHITI_GROUP": None}
    return {"MEMORY_BACKEND": "none", "MEMORY_LOCAL_PATH": None, "GRAPHITI_GROUP": None}


def _memory_secret(choice: str) -> Dict[str, Optional[str]]:
    """What the bot's private env file needs for a memory choice (the graph's address)."""
    return {"GRAPHITI_URL": graph_url() if choice == "graph" else None}


def _agent_env(agent: str, model: str) -> "tuple[str, str, Dict[str, Optional[str]]]":
    from . import agents
    key = (agent or agents.DEFAULT).strip().lower()
    d = agents.get(key)
    if d is None:
        raise InstanceError("No such agent.")
    model = (model or d["default_model"]).strip()
    try:
        return key, model, agents.env(key, model)
    except ValueError as exc:
        raise InstanceError(str(exc)) from None


def options() -> Dict[str, Any]:
    """The choices the dashboard offers, each with whether it works on this server."""
    from . import agents
    memory = [{"key": k, **v, "available": k != "graph" or bool(graph_url()), "default": k == DEFAULT_MEMORY}
              for k, v in MEMORY.items()]
    # The team brain is the second built-in instance's own memory service: offered to it alone, never to a new bot.
    if SECOND:
        memory.append({"key": "brain", "title": "Team brain", "logo": "", "stamp": "memory", "only": SECOND,
                       "available": True, "default": False})
    return {"memory": memory,
            "agent": agents.options(), "machine": __import__("inkbox_claude.machines", fromlist=["options"]).options()}


def set_secret(slug: str, name: str, value: str, *, runner: Optional[Runner] = None, wait_s: float = 60.0,
               health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Put one named secret into a created bot's own env file and restart it. The value is
    never logged or returned; an empty value removes it."""
    inst = find(str(slug or "").strip())
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        raise InstanceError(f"{inst['title']} is built in; its secrets are managed by hand.")
    name = str(name or "").strip().upper()
    if name not in secret_names():
        raise InstanceError("That is not a setting this bot takes.")
    value = str(value or "").strip()
    if value and (len(value) < 8 or len(value) > 4000 or any(c in value for c in "\r\n")):
        raise InstanceError("That does not look like a key.")
    from . import contacts
    try:
        contacts.validate_secret(name, value)
    except ValueError as exc:
        raise InstanceError(str(exc)) from None
    _check_secret(inst, name, value)
    before = name in env_names(inst)
    _update_env(inst, {name: value or None})
    if name == "INKBOX_API_KEY":
        # With its own Inkbox identity the bot leaves offline mode; without one it goes back.
        _set_profile_env(inst, {"INKBOX_OFFLINE": "0" if value else "1"})
    try:
        return _restart(inst, runner or _run, wait_s, health_fn or health)
    except InstanceError:
        if name in contacts.SECRETS and value:
            # A new identity that keeps the bot from starting is taken out again.
            _update_env(inst, {name: None})
            if name == "INKBOX_API_KEY":
                _set_profile_env(inst, {"INKBOX_OFFLINE": "1"})
            _restart(inst, runner or _run, wait_s, health_fn or health)
            raise InstanceError("The bot did not come up with that; it was taken out again.") from None
        raise


def _identity_values(exclude: str) -> List[Dict[str, Any]]:
    """Every other bot's Telegram token and Inkbox handle (values stay in memory, compared by hash)."""
    out: List[Dict[str, Any]] = []
    benv = user_home() / "blatbot" / ".env"
    out.append({"title": "Blatbot", "TELEGRAM_BOT_TOKEN": _env_value(benv, "TELEGRAM_BOT_TOKEN"),
                "INKBOX_IDENTITY": _env_value(benv, "INKBOX_IDENTITY") or "blatbot"})
    try:
        from .profile import deploy_file, read
        if not SECOND:
            raise FileNotFoundError("no second built-in instance")
        g = read(str(deploy_file("instances", SECOND + ".yaml")))
        tok_file = str((g.get("secret_files") or {}).get("TELEGRAM_BOT_TOKEN") or "")
        tok = Path(tok_file.replace("~", str(user_home()), 1)).read_text(encoding="utf-8").strip() if tok_file else ""
        out.append({"title": str((g.get("env") or {}).get("ASSISTANT_NAME") or SECOND.capitalize()),
                    "TELEGRAM_BOT_TOKEN": tok,
                    "INKBOX_IDENTITY": str((g.get("env") or {}).get("INKBOX_IDENTITY") or SECOND)})
    except Exception:  # noqa: BLE001
        pass
    for inst in created():
        if inst["slug"] == exclude:
            continue
        try:
            pairs = dict(_env_pairs(_env_text(inst)))
        except Exception:  # noqa: BLE001
            pairs = {}
        out.append({"title": inst["title"], "TELEGRAM_BOT_TOKEN": pairs.get("TELEGRAM_BOT_TOKEN", ""),
                    "INKBOX_IDENTITY": str(_profile_doc(inst).get("env", {}).get("INKBOX_IDENTITY") or inst["slug"])})
    return out


def _check_secret(inst: Dict[str, Any], name: str, value: str) -> None:
    """A Telegram bot or Inkbox identity belongs to one bot only: never two pollers on one token."""
    if not value or name not in ("TELEGRAM_BOT_TOKEN", "INKBOX_IDENTITY"):
        return
    from . import contacts
    taken = contacts.owner_of(name, value, _identity_values(inst["slug"]))
    if taken:
        raise InstanceError(f"That already belongs to {taken}.")


def _profile_doc(inst: Dict[str, Any]) -> Dict[str, Any]:
    import yaml
    try:
        return yaml.safe_load(Path(inst["profile"]).read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def _set_profile_env(inst: Dict[str, Any], updates: Dict[str, Optional[str]]) -> None:
    """Change plain settings in a created bot's profile, here and on its machine."""
    import yaml
    doc = _profile_doc(inst)
    env = dict(doc.get("env") or {})
    for k, v in updates.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    doc["env"] = env
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    drv = driver_of(inst)
    if drv is not None:
        drv.write_file(f".config/blatbot-instances/{inst['slug']}.yaml", text, 0o644)
    _write_private(Path(inst["profile"]), text, 0o644)


def set_value(slug: str, name: str, value: str, *, runner: Optional[Runner] = None, wait_s: float = 60.0,
              health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """A bot's own contact names (its Inkbox handle, its Telegram bot's @name), into its profile."""
    from . import contacts
    inst = find(str(slug or "").strip())
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        raise InstanceError(f"{inst['title']} is built in; its identity is managed by hand.")
    name = str(name or "").strip().upper()
    if name not in contacts.VALUES:
        raise InstanceError("That is not a setting this bot takes.")
    try:
        value = contacts.validate_value(name, value)
    except ValueError as exc:
        raise InstanceError(str(exc)) from None
    _check_secret(inst, name, value)
    updates: Dict[str, Optional[str]] = {name: value or None}
    if name == "INKBOX_IDENTITY":
        updates[name] = value or inst["slug"]
    _set_profile_env(inst, updates)
    return _restart(find(inst["slug"]) or inst, runner or _run, wait_s, health_fn or health)


def contact_rows(inst: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The bot's own email, phone, iMessage, WhatsApp and Telegram, as values or missing items."""
    from . import contacts
    try:
        if inst.get("builtin"):
            if inst["slug"] == "blatbot":
                benv = user_home() / "blatbot" / ".env"
                key, handle = _env_value(benv, "INKBOX_API_KEY"), _env_value(benv, "INKBOX_IDENTITY")
                has_token = bool(_env_value(benv, "TELEGRAM_BOT_TOKEN"))
                log = user_home() / "blatbot" / "logs" / "gateway.log"
            else:
                key, handle, has_token = "", "", True
                log = Path(inst["folder"]) / "logs" / "gateway.log"
            return contacts.view(has_key=bool(key), has_token=has_token, handle=handle,
                                 tg_name=contacts._log_telegram_name(log), editable=False,
                                 ident=contacts.identity(key, handle, inst["slug"]))
        pairs = dict(_env_pairs(_env_text(inst)))
        env = dict(_profile_doc(inst).get("env") or {})
        key, handle = pairs.get("INKBOX_API_KEY", ""), str(env.get("INKBOX_IDENTITY") or "")
        return contacts.view(has_key=bool(key), has_token=bool(pairs.get("TELEGRAM_BOT_TOKEN")), handle=handle,
                             tg_name=str(env.get("TELEGRAM_BOT_NAME") or ""), editable=True,
                             ident=contacts.identity(key, handle, inst["slug"]))
    except Exception:  # noqa: BLE001
        return []


def _restart(inst: Dict[str, Any], runner: Runner, wait_s: float, health_fn: Callable[[int], bool]) -> Dict[str, Any]:
    drv = driver_of(inst)
    res = drv.restart(inst["slug"]) if drv is not None else _systemctl(runner, "restart", inst["unit"])
    if res.returncode != 0:
        raise InstanceError(f"The service did not restart: {(res.stderr or res.stdout).strip()[:200]}")
    deadline = time.time() + wait_s
    while not health_fn(int(inst["port"])):
        if time.time() > deadline:
            raise InstanceError(f"{inst['title']} did not answer its health check in time.")
        time.sleep(1.0)
    _AUTH_CACHE.pop(inst["slug"], None)
    return status(find(inst["slug"]) or inst, runner)


_ENV_CACHE: Dict[str, Any] = {}


def _env_text(inst: Dict[str, Any]) -> str:
    drv = driver_of(inst)
    if drv is not None:
        hit = _ENV_CACHE.get(inst["slug"])
        if hit and time.time() - hit[0] < 10.0:
            return hit[1]
        text = drv.read_file(f"{inst['slug']}/.env")
        _ENV_CACHE[inst["slug"]] = (time.time(), text)
        return text
    p = Path(inst["folder"]) / ".env"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _env_pairs(text: str) -> List[tuple]:
    out = []
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out.append((k.strip(), v.strip()))
    return out


def env_names(inst: Dict[str, Any]) -> List[str]:
    """Names (never values) in a bot's own env file, wherever the bot lives."""
    try:
        return [k for k, v in _env_pairs(_env_text(inst)) if v]
    except Exception:  # noqa: BLE001
        return []


def _update_env(inst: Dict[str, Any], updates: Dict[str, Optional[str]]) -> None:
    _ENV_CACHE.pop(inst["slug"], None)
    drv = driver_of(inst)
    if drv is None:
        _set_env_lines(Path(inst["folder"]) / ".env", updates)
        return
    lines, seen = [], set()
    for line in _env_text(inst).splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in updates:
            seen.add(key)
            if updates[key] is not None:
                lines.append(f"{key}={updates[key]}")
            continue
        lines.append(line)
    lines += [f"{k}={v}" for k, v in updates.items() if k not in seen and v is not None]
    drv.write_file(f"{inst['slug']}/.env", "\n".join(lines) + "\n", 0o600)
    _ENV_CACHE.pop(inst["slug"], None)


def _neo4j_container(runner: Runner) -> str:
    """The Neo4j container behind the graph service (the one paired with the container that
    publishes GRAPHITI_URL's port)."""
    from urllib.parse import urlsplit
    port = urlsplit(graph_url()).port
    if not port:
        return ""
    res = runner(["docker", "ps", "--format", "{{.Names}} {{.Ports}}"])
    for line in (res.stdout or "").splitlines():
        name, _, ports = line.partition(" ")
        if f":{port}->" in ports and "-" in name:
            twin = "neo4j-" + name.split("-", 1)[1]
            names = runner(["docker", "ps", "--format", "{{.Names}}"]).stdout.split()
            return twin if twin in names else ""
    return ""


def purge_graph(group: str, runner: Optional[Runner] = None) -> bool:
    """Delete everything a removed bot put in the graph. Only ever a bot_ group."""
    if not re.fullmatch(r"bot_[a-z0-9_]{2,40}", group or ""):
        return False
    runner = runner or _run
    try:
        box = _neo4j_container(runner)
        if not box:
            return False
        res = runner(["docker", "exec", box, "sh", "-c",
                      'cypher-shell -u neo4j -p "$NEO4J_PASSWORD" '
                      f'"MATCH (n) WHERE n.group_id = \'{group}\' DETACH DELETE n"'])
        return res.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _tailnet_host() -> str:
    from urllib.parse import urlsplit
    origin = _dashboard_origins().split(",")[0].strip()
    return (urlsplit(origin).hostname if origin else "") or "127.0.0.1"


# -- names -------------------------------------------------------------------------------------

def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
    return s[:24].strip("-")


def builtin_env_path(slug: str) -> Path:
    """Where the dashboard writes what it changes about a built-in bot: the env file Blatbot's
    unit loads, and the overrides file the second built-in's profile lists (profile.py `overrides`)."""
    return user_home() / slug / (".env" if slug == "blatbot" else "overrides.env")


def _team_brain() -> str:
    """The stored name of the team brain memory backend (gate/graphmem.py TEAM_BRAIN)."""
    from .gate.graphmem import TEAM_BRAIN
    return TEAM_BRAIN


def _memory_choice(backend: str, graph_url_set: bool) -> str:
    backend = (backend or "").strip().lower()
    if backend == _team_brain():
        return "brain"
    if backend == "local":
        return "local"
    if backend in ("", "graphiti"):
        return "graph" if graph_url_set else "none"
    return "none"


def builtins() -> List[Dict[str, Any]]:
    """Blatbot and the second built-in instance, from their profiles in the private folder and what the dashboard changed
    (builtin_env_path). Never created over or removed."""
    benv = user_home() / "blatbot" / ".env"

    def bval(key: str, default: str) -> str:
        # Non-secret settings, by name: the env file Blatbot's unit loads, then its profile.
        got = _env_value(benv, key)
        if got:
            return got
        try:
            from .profile import deploy_file, read
            return str((read(str(deploy_file("instances", "blatbot.yaml"))).get("env") or {}).get(key) or default)
        except Exception:  # noqa: BLE001
            return default
    from . import agents as _agents
    bexec = bval("GATE_EXECUTOR", "claude")
    owner = bval("OWNER_NAME", OWNER_NAME)
    out = [{"slug": "blatbot", "title": "Blatbot", "unit": "blatbot", "port": int(os.getenv("BLATBOT_PORT") or 8771),
            "folder": str(user_home() / "blatbot"), "builtin": True, "owner": owner,
            "memory": _memory_choice(bval("MEMORY_BACKEND", "graphiti"), bool(bval("GRAPHITI_URL", ""))),
            "agent": "jev" if bexec == "jev" else "claude_code",
            "model": bval("DEEPSEEK_MODEL", "deepseek-chat") if bexec == "jev" else bval("CLAUDE_MODEL", "sonnet"),
            "machine": SERVER_NAME}]
    from .profile import deploy_file
    second = deploy_file("instances", SECOND + ".yaml") if SECOND else None
    if second is not None and second.exists():
        try:
            from .profile import read
            env = read(str(second)).get("env") or {}
            over = builtin_env_path(SECOND)

            def gval(key: str) -> str:
                return _env_value(over, key) or str(env.get(key) or "")
            gexec = gval("GATE_EXECUTOR") or "claude"
            out.append({"slug": SECOND, "title": str(env.get("ASSISTANT_NAME") or SECOND.capitalize()), "unit": SECOND,
                        "port": int(env.get("INKBOX_BRIDGE_PORT") or 8772), "folder": str(user_home() / SECOND),
                        "builtin": True, "owner": gval("OWNER_NAME"),
                        "memory": "brain" if gval("MEMORY_BACKEND") == _team_brain() else
                                  _memory_choice(gval("MEMORY_BACKEND"), bool(graph_url())),
                        "agent": "jev" if gexec == "jev" else "claude_code",
                        "model": (gval("DEEPSEEK_MODEL") or "deepseek-chat") if gexec == "jev" else (gval("CLAUDE_MODEL") or "sonnet"),
                        "machine": SERVER_NAME})
        except Exception:  # noqa: BLE001
            pass
    return out


def created() -> List[Dict[str, Any]]:
    """Instances made by `create`, from their profiles in the registry folder."""
    out: List[Dict[str, Any]] = []
    d = registry_dir()
    if not d.is_dir():
        return out
    import yaml
    for path in sorted(d.glob("*.yaml")):
        if path.name == "machines.yaml":   # the machine list (machines.py), not a bot
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            meta = dict(data.get("meta") or {})
            out.append({"slug": str(data.get("name") or path.stem), "title": str(meta.get("title") or path.stem),
                        "unit": str(meta.get("unit") or UNIT_PREFIX + path.stem), "port": int(meta.get("port") or 0),
                        "folder": str(meta.get("folder") or user_home() / path.stem), "builtin": False,
                        "owner": str(meta.get("owner") or ""), "created_at": float(meta.get("created_at") or 0),
                        "profile": str(path), "memory": str(meta.get("memory") or "none"),
                        "graph_used": bool(meta.get("graph_used")),
                        "agent": str(meta.get("agent") or "claude_code"), "model": str(meta.get("model") or "sonnet"),
                        "machine": str(meta.get("machine") or SERVER_NAME)})
        except Exception:  # noqa: BLE001 - one bad file never hides the others
            continue
    return out


def everyone() -> List[Dict[str, Any]]:
    return builtins() + created()


def find(slug: str) -> Optional[Dict[str, Any]]:
    return next((i for i in everyone() if i["slug"] == slug), None)


def login_command(slug: str) -> str:
    return f"ssh -t {_server()} {cli_path()} instance login {slug}"


# -- running commands --------------------------------------------------------------------------

def _run(args: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(list(args), capture_output=True, text=True, timeout=60, env=env)


def _systemctl(runner: Runner, *args: str) -> "subprocess.CompletedProcess[str]":
    return runner(["systemctl", "--user", *args])


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def free_port(taken: Optional[Sequence[int]] = None, probe: Optional[Callable[[int], bool]] = None) -> int:
    probe = probe or _port_free
    used = set(taken or []) | {i["port"] for i in everyone()}
    for p in PORTS:
        if p not in used and probe(p):
            return p
    raise InstanceError("No free port is left for another instance.")


def health(port: int, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=timeout) as r:
            return r.status == 200 and bool(json.loads(r.read() or b"{}").get("ok"))
    except Exception:  # noqa: BLE001
        return False


_AUTH_CACHE: Dict[str, Any] = {}
_AUTH_TTL = 15.0


def signed_in(inst: Dict[str, Any], runner: Optional[Runner] = None) -> bool:
    """Whether this instance's agent can sign in to Claude. The built-in bots carry a token in
    their env files (checked by name only); a created instance is asked through the CLI itself,
    with HOME set to its home and no token or key of this process leaking in."""
    folder = Path(inst["folder"])
    env_file = folder / ".env"
    if inst.get("builtin") or driver_of(inst) is None:
        if _env_value(env_file, "CLAUDE_CODE_OAUTH_TOKEN") or _env_value(env_file, "ANTHROPIC_API_KEY"):
            return True
    elif {"CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"} & set(env_names(inst)):
        return True
    if inst.get("builtin"):
        # The CLI's own sign-in in the bot's HOME (the runner terminal can make one).
        home = user_home() if inst["slug"] == "blatbot" else folder / "home"
        return (home / ".claude" / ".credentials.json").exists()
    from . import agents
    driver = agents.get(str(inst.get("agent") or agents.DEFAULT)) or {}
    if driver.get("signin") == "keys":
        return agents.keys_present(str(inst.get("agent")), env_names(inst))
    hit = _AUTH_CACHE.get(inst["slug"])
    if hit and time.time() - hit[0] < _AUTH_TTL:
        return hit[1]
    drv = driver_of(inst)
    if drv is not None:
        try:
            ok = bool(drv.signed_in_probe(inst["slug"]))
        except Exception:  # noqa: BLE001
            ok = False
        _AUTH_CACHE[inst["slug"]] = (time.time(), ok)
        return ok
    home = folder / "home"
    ok = False
    if (home / ".claude" / ".credentials.json").exists():
        try:
            res = (runner or _auth_runner(home))([claude_cli(), "auth", "status", "--json"])
            ok = bool(json.loads(res.stdout or "{}").get("loggedIn"))
        except Exception:  # noqa: BLE001
            ok = False
    _AUTH_CACHE[inst["slug"]] = (time.time(), ok)
    return ok


def _clean_env(home: Path) -> Dict[str, str]:
    """The environment a created instance's Claude CLI sees: its own HOME, no inherited
    credentials of whichever process asked."""
    keep = {"PATH", "LANG", "LC_ALL", "TERM", "USER", "LOGNAME", "SHELL", "XDG_RUNTIME_DIR"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["HOME"] = str(home)
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _auth_runner(home: Path) -> Runner:
    def run(args: Sequence[str]) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(list(args), capture_output=True, text=True, timeout=20, env=_clean_env(home))
    return run


def status(inst: Dict[str, Any], runner: Optional[Runner] = None) -> Dict[str, Any]:
    """One instance as the dashboard shows it. No secret, no file content."""
    drv = driver_of(inst)
    try:
        active = drv.active(inst["slug"]) if drv is not None else \
            _systemctl(runner or _run, "is-active", inst["unit"]).stdout.strip()
    except Exception:  # noqa: BLE001
        active = "unknown"
    up = health(inst["port"]) if inst.get("port") else False  # looked up at call time (tests swap it)
    signed = signed_in(inst)
    out = {k: inst.get(k) for k in ("slug", "title", "unit", "port", "folder", "builtin", "owner", "created_at",
                                    "memory", "machine")}
    from . import machines as _machines
    out["machine"] = out.get("machine") or _machines.DEFAULT
    out["machine_title"] = (_machines.machines().get(out["machine"]) or {}).get("title") or out["machine"]
    out["memory_title"] = (MEMORY.get(str(inst.get("memory") or "")) or {}).get("title") or \
        {"brain": "Team brain"}.get(str(inst.get("memory") or ""), "")
    from . import agents
    akey = str(inst.get("agent") or "claude_code")
    driver = agents.get(akey) or {}
    have = [] if inst.get("builtin") else env_names(inst)
    out.update({"agent": akey, "agent_title": driver.get("title") or akey, "model": inst.get("model") or "",
                "signin": driver.get("signin") or "claude",
                "missing": [k for k in driver.get("keys") or [] if k not in have] if not inst.get("builtin") else []})
    out["contacts"] = contact_rows(inst)
    out["terminal"] = terminal_enabled(inst)
    out.update({"unit_state": active or "unknown", "healthy": up, "signed_in": signed,
                "state": "ready" if (active == "active" and up and signed) else
                         "needs_login" if (active == "active" and up) else
                         "starting" if active in ("activating", "active") else "down",
                "login_command": "" if inst.get("builtin") or (agents_signin(inst) != "claude") else
                                 (drv.login_command(inst["slug"]) if drv is not None else login_command(inst["slug"]))})
    return out


def terminal_enabled(inst: Dict[str, Any]) -> bool:
    """Whether this bot's runner terminal is switched on (CONSOLE_TERMINAL=1 in a file it loads)."""
    on = ("1", "true", "yes", "on")
    try:
        from .console.terminal import _env_files
        for path in _env_files(inst):
            got = _env_value(path, "CONSOLE_TERMINAL")
            if got:
                return got.strip().lower() in on
        if inst.get("profile"):
            env = (_profile_doc(inst).get("env") or {})
            return str(env.get("CONSOLE_TERMINAL") or "").strip().lower() in on
    except Exception:  # noqa: BLE001
        return False
    return False


def agents_signin(inst: Dict[str, Any]) -> str:
    from . import agents
    return str((agents.get(str(inst.get("agent") or agents.DEFAULT)) or {}).get("signin") or "claude")


def listing(runner: Optional[Runner] = None) -> List[Dict[str, Any]]:
    try:
        purge_removed(runner)
    except Exception:  # noqa: BLE001 - listing never fails on this
        pass
    return [status(i, runner) for i in everyone()]


# -- create ------------------------------------------------------------------------------------

def _profile_env(slug: str, title: str, owner: str, port: int, folder: Path, bind: str = "0.0.0.0") -> Dict[str, str]:
    f = str(folder)
    host = _tailnet_host()
    env = {
        "ASSISTANT_NAME": title, "ASSISTANT_EMAIL": "", "SERVER_NAME": _server(),
        "OWNER_NAME": owner, "OWNER_FIRST_NAME": owner.split()[0] if owner.split() else owner,
        # No Inkbox identity, mailbox, phone or tunnel until a channel is added.
        "INKBOX_MODE": "gate", "INKBOX_OFFLINE": "1", "INKBOX_IDENTITY": slug, "INKBOX_REALTIME_ENABLED": "0",
        "INKBOX_BRIDGE_HOST": bind, "INKBOX_BRIDGE_PORT": str(port),
        "INKBOX_CLAUDE_HOME": f, "INKBOX_CLAUDE_ENV_FILE": f"{f}/.env",
        "GATE_DB_PATH": f"{f}/gate.db", "GATE_EXEC_DIR": f"{f}/exec", "CLAUDE_PROJECT_DIR": f"{f}/exec",
        "GATE_STANDING_PATH": f"{f}/standing.md", "GATE_SCOPES_FILE": f"{f}/scopes.yaml",
        "BLATBOT_MEDIA_DIR": f"{f}/media/telegram", "BLATBOT_GENERATED_DIR": f"{f}/media/generated",
        "BLATBOT_VAULT_DIR": f"{f}/vault", "GATE_DEV_DIR": f"{f}/devwork",
        # Nothing of the owner's own: not his Telegram account, Claude sessions, account ledger
        # or feeds. Memory is the bot's own (MEMORY below): a local store, a graph group of
        # its own, or none; never Blatbot's graph group.
        "BLATBOT_TELEGRAM_USER_DIR": f"{f}/telegram-user", "CLAUDE_SESSIONS_ENABLED": "0", "ACCOUNT_LEDGER": "0",
        "GATE_FEEDS": "0",
        "TELEGRAM_POLL": "1",
        "CONNECTIONS_LINK_BASE": f"http://{host}:{port}",
        # Marks a dashboard-made bot: its graph memory, if any, must be a bot_ group of its own.
        "BLATBOT_CREATED_INSTANCE": "1",
    }
    origins = _dashboard_origins()
    if origins:
        env["CONSOLE_ALLOWED_ORIGINS"] = origins
    return env


def _unit_text(slug: str, title: str, profile: Path, folder: Path, *, cli: str = "", path_home: str = "",
               remote: bool = False) -> str:
    f = str(folder)
    cli = cli or str(cli_path())
    part = "" if remote else "PartOf=blatbot.service\n"
    after = "network-online.target" if remote else "network-online.target blatbot.service"
    wanted = "multi-user.target" if remote and path_home == "/root" else "default.target"
    return f"""[Unit]
Description={title} (a Blatbot instance, created from the dashboard)
After={after}
{part}
[Service]
Type=simple
WorkingDirectory={f}
Environment=HOME={f}/home
Environment=INSTANCE_PROFILE={profile}
Environment=PATH={path_home or user_home()}/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStartPre=/usr/bin/mkdir -p {f}/home {f}/logs {f}/exec
ExecStart={cli} run
Restart=always
RestartSec=5
TimeoutStopSec=20
KillMode=mixed
StandardOutput=append:{f}/logs/gateway.log
StandardError=append:{f}/logs/gateway.log

[Install]
WantedBy={wanted}
"""


def _write_private(path: Path, text: str, mode: int = 0o600) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)


def validate(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not NAME_RE.match(name):
        raise InstanceError("A name is 2 to 40 letters, digits or spaces, starting with a letter.")
    slug = slugify(name)
    if not SLUG_RE.match(slug):
        raise InstanceError("That name does not make a usable short name.")
    if slug in RESERVED or find(slug) is not None:
        raise InstanceError(f"{name} is taken.")
    if (user_home() / slug).exists() or (unit_dir() / f"{UNIT_PREFIX}{slug}.service").exists():
        raise InstanceError(f"{name} is taken.")
    return slug


def _fresh_secrets(owner: str, memory: str) -> List[str]:
    """Fresh secrets only. The owner's Telegram id is copied when the owner is Blatbot's own,
    so a bot token added later answers him; it is an id, not a secret."""
    lines = [f"TELEGRAM_WEBHOOK_SECRET={secrets.token_urlsafe(32)}", f"INSTANCE_SECRET={secrets.token_urlsafe(32)}"]
    blat_owner = OWNER_NAME.strip()
    approver = (os.getenv("GATE_APPROVER_TELEGRAM_ID") or "").strip() or \
        _env_value(user_home() / "blatbot" / ".env", "GATE_APPROVER_TELEGRAM_ID")
    if approver and owner.lower() == blat_owner.lower():
        lines.append(f"GATE_APPROVER_TELEGRAM_ID={approver}")
    lines += [f"{k}={v}" for k, v in _memory_secret(memory).items() if v is not None]
    return lines


def create(name: str, owner: str = "", *, memory: str = "", agent: str = "", model: str = "", machine: str = "",
           runner: Optional[Runner] = None, wait_s: float = 60.0,
           health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Make, start and check a new instance. Rolls everything back if it does not come up.
    Every choice left out takes its default: this server, Claude Code, own local memory."""
    runner = runner or _run
    health_fn = health_fn or health
    title = " ".join(str(name or "").split())
    slug = validate(title)
    memory = (memory or DEFAULT_MEMORY).strip().lower()
    mem_env = _memory_env(memory, slug, user_home() / slug)
    agent, model, agent_env = _agent_env(agent, model)
    owner = " ".join(str(owner or "").split()) or OWNER_NAME
    from . import machines
    machine = (machine or machines.DEFAULT).strip().lower()
    try:
        drv = machines.driver_for(machine)
    except machines.MachineError as exc:
        raise InstanceError(str(exc)) from None
    if drv.remote:
        return _create_remote(drv, slug, title, owner, memory, agent, model, agent_env, runner, wait_s, health_fn)
    port = free_port()
    folder = user_home() / slug
    profile = registry_dir() / f"{slug}.yaml"
    unit = f"{UNIT_PREFIX}{slug}"
    unit_file = unit_dir() / f"{unit}.service"
    made: List[Path] = []
    try:
        folder.mkdir(mode=0o700)
        made.append(folder)
        for sub in ("home", "logs", "exec", "media", "vault"):
            (folder / sub).mkdir(mode=0o700, exist_ok=True)
        (folder / MARKER).write_text(slug + "\n", encoding="utf-8")
        _write_private(folder / "home" / ".claude.json", json.dumps({"mcpServers": {}}) + "\n")
        shutil.copyfile(app_dir() / "deploy" / "instances" / "new" / "scopes.yaml", folder / "scopes.yaml")
        _write_private(folder / ".env", "\n".join(_fresh_secrets(owner, memory)) + "\n")
        env = _profile_env(slug, title, owner, port, folder)
        env.update({k: v for k, v in mem_env.items() if v is not None})
        env.update({k: v for k, v in agent_env.items() if v is not None})
        import yaml
        registry_dir().mkdir(parents=True, exist_ok=True)
        doc = {"name": slug, "description": f"{title}, created from the dashboard",
               "meta": {"title": title, "owner": owner, "port": port, "unit": unit, "folder": str(folder),
                        "created_at": round(time.time(), 3), "memory": memory, "agent": agent, "model": model,
                        "machine": SERVER_NAME},
               "env_files": [str(folder / ".env")], "env": env}
        _write_private(profile, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), 0o644)
        made.append(profile)
        unit_dir().mkdir(parents=True, exist_ok=True)
        unit_file.write_text(_unit_text(slug, title, profile, folder), encoding="utf-8")
        made.append(unit_file)
        for args in (("daemon-reload",), ("enable", "--now", unit)):
            res = _systemctl(runner, *args)
            if res.returncode != 0:
                raise InstanceError(f"The service did not start: {(res.stderr or res.stdout).strip()[:200]}")
        deadline = time.time() + wait_s
        while not health_fn(port):
            if time.time() > deadline:
                raise InstanceError(f"{title} did not answer its health check in time.")
            time.sleep(1.0)
    except Exception:
        _teardown(slug, folder, profile, unit, unit_file, runner, only=made)
        raise
    inst = find(slug) or {"slug": slug, "title": title, "unit": unit, "port": port, "folder": str(folder),
                          "builtin": False, "owner": owner}
    return status(inst, runner)


def link_unit_name(slug: str) -> str:
    return f"{UNIT_PREFIX}{slug}-link"


def _graph_port() -> int:
    from urllib.parse import urlsplit
    try:
        return int(urlsplit(graph_url()).port or 0)
    except ValueError:
        return 0


def graph_tunnel_port(port: int) -> int:
    """Where a remote bot with graph memory reaches the graph service: a port of its own on its
    machine, tunnelled back to this server by its link (two bots never share one)."""
    return int(port) + 10000


def _remote_graph_secret(memory: str, port: int) -> Dict[str, Optional[str]]:
    return {"GRAPHITI_URL": f"http://127.0.0.1:{graph_tunnel_port(port)}" if memory == "graph" else None}


def _write_link(drv: Any, slug: str, port: int, memory: str, runner: Runner) -> None:
    link = unit_dir() / f"{link_unit_name(slug)}.service"
    graph = memory == "graph" and _graph_port()
    link.write_text(drv.link_unit(slug, port, _graph_port() if graph else 0, graph_tunnel_port(port) if graph else 0),
                    encoding="utf-8")
    _systemctl(runner, "daemon-reload")
    _systemctl(runner, "enable", link_unit_name(slug))
    _systemctl(runner, "restart", link_unit_name(slug))


def _create_remote(drv: Any, slug: str, title: str, owner: str, memory: str, agent: str, model: str,
                   agent_env: Dict[str, Optional[str]], runner: Runner, wait_s: float,
                   health_fn: Callable[[int], bool]) -> Dict[str, Any]:
    """The same bot on another machine: its folder, profile and unit are written there by the
    machine's driver, its code installed there, and a link unit here makes its port answer on
    this server, so the dashboard and health checks reach it the same way as a local bot."""
    from . import machines
    import yaml
    try:
        drv.ensure_app()
        candidates = [p for p in PORTS if p not in {i["port"] for i in everyone()} and _port_free(p)]
        port = drv.free_port(candidates)
    except machines.MachineError as exc:
        raise InstanceError(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - worded for the dashboard, never a bare 500
        raise InstanceError(f"Setting up {drv.machine.get('title') or drv.key} failed: {type(exc).__name__}") from None
    root = drv.root()
    rfolder = Path(f"{root}/{slug}")
    rprofile = Path(f"{root}/.config/blatbot-instances/{slug}.yaml")
    env = _profile_env(slug, title, owner, port, rfolder, bind="127.0.0.1")
    env["CONSOLE_LINK_SOCKET"] = drv.link_socket(slug)
    env.update({k: v for k, v in _memory_env(memory, slug, rfolder).items() if v is not None})
    env.update({k: v for k, v in agent_env.items() if v is not None})
    meta = {"title": title, "owner": owner, "port": port, "unit": f"{UNIT_PREFIX}{slug}", "folder": str(rfolder),
            "created_at": round(time.time(), 3), "memory": memory, "agent": agent, "model": model,
            "machine": drv.key, "link_unit": link_unit_name(slug)}
    doc = {"name": slug, "description": f"{title}, created from the dashboard on {drv.machine.get('title') or drv.key}",
           "meta": meta, "env_files": [str(rfolder / ".env")], "env": env}
    prof_text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    scopes = (app_dir() / "deploy" / "instances" / "new" / "scopes.yaml").read_text(encoding="utf-8")
    spec = {"slug": slug, "unit": _unit_text(slug, title, rprofile, rfolder, cli=drv.app_cli(), path_home=root, remote=True),
            "files": {f"{slug}/{MARKER}": (slug + "\n", 0o644),
                      f"{slug}/.env": ("\n".join([l for l in _fresh_secrets(owner, memory) if not l.startswith("GRAPHITI_URL=")]
                                                 + [f"{k}={v}" for k, v in _remote_graph_secret(memory, port).items() if v])
                                       + "\n", 0o600),
                      "/".join((slug, "home", ".claude.json")): (json.dumps({"mcpServers": {}}) + "\n", 0o600),
                      f"{slug}/scopes.yaml": (scopes, 0o644),
                      f".config/blatbot-instances/{slug}.yaml": (prof_text, 0o644)}}
    local_profile = registry_dir() / f"{slug}.yaml"
    link_file = unit_dir() / f"{link_unit_name(slug)}.service"
    try:
        drv.install(spec)
        registry_dir().mkdir(parents=True, exist_ok=True)
        _write_private(local_profile, prof_text, 0o644)
        unit_dir().mkdir(parents=True, exist_ok=True)
        _write_link(drv, slug, port, memory, runner)
        if _systemctl(runner, "is-enabled", link_unit_name(slug)).returncode != 0:
            raise InstanceError("The link did not start.")
        deadline = time.time() + max(wait_s, 90.0)
        while not health_fn(port):
            if time.time() > deadline:
                raise InstanceError(f"{title} did not answer its health check in time.")
            time.sleep(1.0)
    except Exception:
        try:
            drv.remove(slug)
        except Exception:  # noqa: BLE001
            pass
        _remove_link(slug, runner)
        local_profile.unlink(missing_ok=True)
        raise
    return status(find(slug) or {**meta, "slug": slug, "builtin": False}, runner)


def _remove_link(slug: str, runner: Runner) -> None:
    try:
        _systemctl(runner, "disable", "--now", link_unit_name(slug))
    except Exception:  # noqa: BLE001
        pass
    (unit_dir() / f"{link_unit_name(slug)}.service").unlink(missing_ok=True)
    try:
        _systemctl(runner, "daemon-reload")
        _systemctl(runner, "reset-failed", link_unit_name(slug))
    except Exception:  # noqa: BLE001
        pass


def driver_of(inst: Dict[str, Any], runner: Optional[Runner] = None) -> Any:
    """The machine driver a created bot lives on (None for this server itself)."""
    from . import machines
    key = str(inst.get("machine") or machines.DEFAULT)
    if inst.get("builtin") or key == machines.DEFAULT:
        return None
    try:
        return machines.driver_for(key)
    except machines.MachineError:
        return None


# -- change a bot later ------------------------------------------------------------------------

def _builtin_updates(inst: Dict[str, Any], memory: str, agent: str, model: str, owner: str) -> Dict[str, Optional[str]]:
    """The env changes for a built-in bot's new memory, agent, model or owner. None drops a key,
    so the checked-in default shows through again."""
    out: Dict[str, Optional[str]] = {}
    slug = inst["slug"]
    memory = (memory or "").strip().lower()
    if memory and memory != inst.get("memory"):
        if memory == "brain":
            if not SECOND or slug != SECOND:
                raise InstanceError(f"The team brain is {SECOND.capitalize() or 'another bot'}'s own memory.")
            out.update({"MEMORY_BACKEND": _team_brain(), "GRAPHITI_GROUP": None, "MEMORY_LOCAL_PATH": None})
        elif memory == "graph":
            if not graph_url():
                raise InstanceError("No graph service on this server.")
            out.update({"MEMORY_BACKEND": "graphiti", "MEMORY_LOCAL_PATH": None,
                        "GRAPHITI_GROUP": None if slug == "blatbot" else graph_group(slug)})
            if slug != "blatbot":
                out["GRAPHITI_URL"] = graph_url()
        elif memory == "local":
            out.update({"MEMORY_BACKEND": "local", "MEMORY_LOCAL_PATH": f"{inst['folder']}/memory.db", "GRAPHITI_GROUP": None})
        elif memory == "none":
            out.update({"MEMORY_BACKEND": "none", "MEMORY_LOCAL_PATH": None, "GRAPHITI_GROUP": None})
        else:
            raise InstanceError("No such memory choice.")
    agent = (agent or "").strip().lower()
    model = (model or "").strip()
    if agent or model:
        new_agent = agent or str(inst.get("agent") or "claude_code")
        new_model = model or (str(inst.get("model") or "") if new_agent == inst.get("agent") else "")
        new_agent, new_model, a_env = _agent_env(new_agent, new_model)
        if (new_agent, new_model) != (inst.get("agent"), inst.get("model")):
            out.update(a_env)
    owner = " ".join(str(owner or "").split())
    if owner and owner != inst.get("owner"):
        if not NAME_RE.match(owner):
            raise InstanceError("That does not look like a name.")
        out.update({"OWNER_NAME": owner, "OWNER_FIRST_NAME": owner.split()[0]})
    return out


def _restart_soon(inst: Dict[str, Any], runner: Runner, delay: int = 3) -> None:
    """Restart a built-in bot a moment from now, from outside its own process: the request
    that asked for it (served by the bot itself, for Blatbot) is answered first."""
    res = runner(["systemd-run", "--user", "--collect", f"--unit=reload-{inst['slug']}-{int(time.time())}",
                  f"--on-active={delay}", "systemctl", "--user", "restart", inst["unit"]])
    if res.returncode != 0:
        raise InstanceError(f"The restart could not be scheduled: {(res.stderr or res.stdout).strip()[:200]}")


def _configure_builtin(inst: Dict[str, Any], memory: str, agent: str, model: str, owner: str,
                       runner: Runner) -> Dict[str, Any]:
    updates = _builtin_updates(inst, memory, agent, model, owner)
    if not updates:
        return status(inst, runner)
    path = builtin_env_path(inst["slug"])
    path.parent.mkdir(parents=True, exist_ok=True)
    _set_env_lines(path, updates)
    _restart_soon(inst, runner)
    row = status(find(inst["slug"]) or inst, runner)
    row["restarting"] = True
    return row


def configure(slug: str, *, memory: str = "", agent: str = "", model: str = "", machine: str = "", owner: str = "",
              runner: Optional[Runner] = None, wait_s: float = 60.0,
              health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Change a bot's choices and restart it on them. A memory change starts the new memory
    empty; the old one is kept until removal. A machine change moves the whole bot (move); a
    built-in bot stays on its own machine. Built-in bots keep their changes beside their own
    env file (builtin_env_path) and restart a moment after the answer."""
    runner = runner or _run
    health_fn = health_fn or health
    if machine:
        move(slug, machine, runner=runner, health_fn=health_fn)
        if not (memory or agent or model):
            return status(find(slug) or {"slug": slug}, runner)
    inst = find(str(slug or "").strip())
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        return _configure_builtin(inst, memory, agent, model, owner, runner)
    import yaml
    path = Path(inst["profile"])
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    meta, env = dict(doc.get("meta") or {}), dict(doc.get("env") or {})
    folder = Path(inst["folder"])
    secret: Dict[str, Optional[str]] = {}
    changed = False
    memory = (memory or "").strip().lower()
    if memory and memory != meta.get("memory"):
        for k, v in _memory_env(memory, inst["slug"], folder).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        secret.update(_memory_secret(memory))
        if meta.get("memory") == "graph":
            meta["graph_used"] = True
        meta["memory"] = memory
        changed = True
    agent = (agent or "").strip().lower()
    model = (model or "").strip()
    if agent or model:
        new_agent = agent or str(meta.get("agent") or "claude_code")
        # A new agent starts on its own default model unless one is named.
        new_model = model or (str(meta.get("model") or "") if new_agent == meta.get("agent") else "")
        new_agent, new_model, a_env = _agent_env(new_agent, new_model)
        if (new_agent, new_model) != (meta.get("agent"), meta.get("model")):
            for k, v in a_env.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
            meta["agent"], meta["model"] = new_agent, new_model
            changed = True
    owner = " ".join(str(owner or "").split())
    if owner and owner != meta.get("owner"):
        if not NAME_RE.match(owner):
            raise InstanceError("That does not look like a name.")
        meta["owner"] = owner
        env["OWNER_NAME"], env["OWNER_FIRST_NAME"] = owner, owner.split()[0]
        changed = True
    if not changed:
        return status(find(inst["slug"]) or inst, runner)
    drv_c = driver_of(inst)
    if drv_c is not None and memory:
        secret.update(_remote_graph_secret(memory, int(inst["port"])))
        _write_link(drv_c, inst["slug"], int(inst["port"]), memory, runner)
    if secret:
        _update_env(inst, secret)
    doc["meta"], doc["env"] = meta, env
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    drv = driver_of(inst)
    if drv is not None:
        drv.write_file(f".config/blatbot-instances/{inst['slug']}.yaml", text, 0o644)
    _write_private(path, text, 0o644)
    return _restart(find(inst["slug"]) or inst, runner, wait_s, health_fn)


def move(slug: str, machine: str, *, runner: Optional[Runner] = None, wait_s: float = 90.0,
         health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Move a created bot to another machine, whole: it is stopped, its folder (database, home,
    files, env file) copied to the new machine, its profile and unit written there for the new
    paths, started and checked; only then is the old copy removed. On any failure before that
    the old copy is started again and nothing is deleted."""
    import io
    import tarfile
    import yaml
    from . import machines
    runner = runner or _run
    health_fn = health_fn or health
    inst = find(str(slug or "").strip())
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        raise InstanceError(f"{inst['title']} is built in and cannot be moved here.")
    machine = (machine or "").strip().lower()
    if machine == str(inst.get("machine") or machines.DEFAULT):
        return status(inst, runner)
    try:
        dst = machines.driver_for(machine)
    except machines.MachineError as exc:
        raise InstanceError(str(exc)) from None
    src = driver_of(inst)
    if src is None and str(inst.get("machine") or machines.DEFAULT) != machines.DEFAULT:
        raise InstanceError("That bot's machine is not reachable.")
    doc = yaml.safe_load(Path(inst["profile"]).read_text(encoding="utf-8")) or {}
    meta = dict(doc.get("meta") or {})
    title, owner = str(meta.get("title") or slug), str(meta.get("owner") or "")
    if dst.remote:
        try:
            dst.ensure_app()
        except machines.MachineError as exc:
            raise InstanceError(str(exc)) from None
    # Stop the old copy and take its folder.
    if src is not None:
        src.stop(slug)
        data = src.export_folder(slug)
    else:
        _systemctl(runner, "stop", inst["unit"])
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            tf.add(str(user_home() / slug), arcname=slug)
        data = buf.getvalue()
    old_port = int(meta.get("port") or 0)
    try:
        if dst.remote:
            root, bind = dst.root(), "127.0.0.1"
            taken = {i["port"] for i in everyone() if i["slug"] != slug}
            port = dst.free_port([p for p in ([old_port] + PORTS) if p not in taken and (p == old_port or _port_free(p))])
        else:
            root, bind = str(user_home()), "0.0.0.0"
            if (user_home() / slug).exists():
                raise InstanceError(f"A folder with that name is already on {SERVER_NAME}.")
            taken = {i["port"] for i in everyone() if i["slug"] != slug}
            port = old_port if old_port and old_port not in taken and _port_free(old_port) else free_port()
        newf = Path(root) / slug
        env = _profile_env(slug, title, owner, port, newf, bind=bind)
        if dst.remote:
            env["CONSOLE_LINK_SOCKET"] = dst.link_socket(slug)
        env.update({k: v for k, v in _memory_env(str(meta.get("memory") or "none"), slug, newf).items() if v is not None})
        _, _, a_env = _agent_env(str(meta.get("agent") or ""), str(meta.get("model") or ""))
        env.update({k: v for k, v in a_env.items() if v is not None})
        meta.update({"port": port, "folder": str(newf), "machine": machine})
        meta.pop("link_unit", None)
        if dst.remote:
            meta["link_unit"] = link_unit_name(slug)
        doc.update({"meta": meta, "env": env, "env_files": [str(newf / ".env")]})
        if dst.remote:
            rprofile = Path(f"{root}/.config/blatbot-instances/{slug}.yaml")
            prof_text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
            dst.ssh(f"mkdir -p {root}/.config/blatbot-instances && tar -x -C {root}", input=data, timeout=1800)
            dst.install({"slug": slug, "files": {f".config/blatbot-instances/{slug}.yaml": (prof_text, 0o644)},
                         "unit": _unit_text(slug, title, rprofile, newf, cli=dst.app_cli(), path_home=root, remote=True)})
            _write_private(Path(inst["profile"]), prof_text, 0o644)
            moved = find(slug) or inst
            _update_env(moved, _remote_graph_secret(str(meta.get("memory") or ""), port))
            dst.restart(slug)
            _write_link(dst, slug, port, str(meta.get("memory") or ""), runner)
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tf:
                if any(m.name != slug and not m.name.startswith(slug + "/") for m in tf.getmembers()):
                    raise InstanceError("The copied folder held something outside the bot's own folder.")
                tf.extractall(str(user_home()), filter="data")
            os.chmod(newf, 0o700)
            profile = registry_dir() / f"{slug}.yaml"
            _write_private(profile, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), 0o644)
            _set_env_lines(newf / ".env", _memory_secret(str(meta.get("memory") or "")))
            (unit_dir() / f"{UNIT_PREFIX}{slug}.service").write_text(_unit_text(slug, title, profile, newf), encoding="utf-8")
            for args in (("daemon-reload",), ("enable", "--now", f"{UNIT_PREFIX}{slug}")):
                _systemctl(runner, *args)
        deadline = time.time() + wait_s
        while not health_fn(port):
            if time.time() > deadline:
                raise InstanceError(f"{title} did not answer its health check on the new machine.")
            time.sleep(1.0)
    except Exception:
        if src is not None:
            src.start(slug)
        else:
            _systemctl(runner, "start", inst["unit"])
        raise
    # The new copy answers: remove the old one (only what was made for it).
    if src is not None:
        src.remove(slug)
        if not dst.remote:
            _remove_link(slug, runner)
    else:
        _systemctl(runner, "disable", inst["unit"])
        (unit_dir() / f"{inst['unit']}.service").unlink(missing_ok=True)
        _systemctl(runner, "daemon-reload")
        _remove_folder(slug, user_home() / slug)
    _AUTH_CACHE.pop(slug, None)
    return status(find(slug) or inst, runner)


# -- remove ------------------------------------------------------------------------------------

def _teardown(slug: str, folder: Path, profile: Path, unit: str, unit_file: Path, runner: Runner,
              only: Optional[List[Path]] = None) -> None:
    if only is None or unit_file in only:
        try:
            _systemctl(runner, "disable", "--now", unit)
        except Exception:  # noqa: BLE001
            pass
        unit_file.unlink(missing_ok=True)
        try:
            _systemctl(runner, "daemon-reload")
            _systemctl(runner, "reset-failed", unit)
        except Exception:  # noqa: BLE001
            pass
    if only is None or profile in only:
        profile.unlink(missing_ok=True)
    if only is None or folder in only:
        _remove_folder(slug, folder)
    _AUTH_CACHE.pop(slug, None)


def _remove_folder(slug: str, folder: Path) -> None:
    """Only ever a folder this module made: directly in the home folder, named for the slug,
    holding the marker with that slug."""
    root = user_home().resolve()
    target = folder.resolve() if folder.exists() else folder
    if target.parent != root or target.name != slug or slug in RESERVED:
        raise InstanceError("Refusing to delete a folder this did not create.")
    marker = target / MARKER
    if not target.exists():
        return
    if not marker.exists() or marker.read_text(encoding="utf-8").strip() != slug:
        raise InstanceError("Refusing to delete a folder this did not create.")
    shutil.rmtree(target)


def remove(slug: str, *, runner: Optional[Runner] = None) -> Dict[str, Any]:
    """Stop and delete a created instance: unit, profile, folder (its database is in it)."""
    slug = str(slug or "").strip()
    inst = find(slug)
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        raise InstanceError(f"{inst['title']} is built in and cannot be removed here.")
    drv = driver_of(inst)
    if drv is not None:
        drv.remove(slug)
        _remove_link(slug, runner or _run)
        Path(inst["profile"]).unlink(missing_ok=True)
        _AUTH_CACHE.pop(slug, None)
    elif str(inst.get("machine") or SERVER_NAME) != SERVER_NAME:
        raise InstanceError("That bot's machine is not reachable; it was not removed.")
    else:
        _teardown(slug, Path(inst["folder"]), Path(inst["profile"]), inst["unit"],
                  unit_dir() / f"{inst['unit']}.service", runner or _run)
    out: Dict[str, Any] = {"removed": slug}
    if inst.get("memory") == "graph" or inst.get("graph_used"):
        out["graph_purged"] = purge_graph(graph_group(slug), runner)
        # Writes the graph service still has queued land after this; the group is purged
        # again on every later listing until a day has passed.
        _remember_purge(graph_group(slug))
    return out


def _purge_file() -> Path:
    return registry_dir() / "graph-purges.json"


def _remember_purge(group: str) -> None:
    try:
        data = json.loads(_purge_file().read_text(encoding="utf-8")) if _purge_file().exists() else {}
    except Exception:  # noqa: BLE001
        data = {}
    data[group] = time.time()
    _write_private(_purge_file(), json.dumps(data) + "\n")


_LAST_PURGE = [0.0]


def purge_removed(runner: Optional[Runner] = None, every_s: float = 600.0) -> None:
    """Purge removed bots' graph groups again (at most every ten minutes, for a day)."""
    if time.time() - _LAST_PURGE[0] < every_s or not _purge_file().exists():
        return
    _LAST_PURGE[0] = time.time()
    try:
        data = json.loads(_purge_file().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    live = {graph_group(i["slug"]) for i in created()}
    keep = {}
    for group, at in data.items():
        if group in live:
            continue
        purge_graph(group, runner)
        if time.time() - float(at) < 86400:
            keep[group] = at
    _write_private(_purge_file(), json.dumps(keep) + "\n")


# -- login (run by a person in a terminal) ----------------------------------------------------

def login(slug: str) -> int:
    """Sign the instance's agent in to its own Claude account, interactively, then confirm."""
    inst = find(slug)
    if inst is None:
        print(f"No instance named {slug}.")
        return 1
    if inst.get("builtin"):
        print(f"{inst['title']} is built in; its sign-in is managed by hand.")
        return 1
    home = Path(inst["folder"]) / "home"
    home.mkdir(parents=True, exist_ok=True)
    cli = claude_cli()
    rc = subprocess.call([cli, "auth", "login"], env=_clean_env(home))
    if rc != 0:
        print("Sign-in did not finish.")
        return rc
    _AUTH_CACHE.pop(slug, None)
    if signed_in(inst):
        print(f"{inst['title']} is signed in.")
        return 0
    print("Sign-in did not finish.")
    return 1


def cli(args: Any) -> int:
    cmd = args.instance_command
    try:
        if cmd == "create":
            res = create(" ".join(args.name), owner=args.owner or "", memory=args.memory or "",
                         agent=args.agent or "", model=args.model or "", machine=args.machine or "")
            print(f"{res['title']}: unit {res['unit']} {res['unit_state']}, port {res['port']}, "
                  f"health {'ok' if res['healthy'] else 'failing'}")
            if res["login_command"]:
                print(f"Sign in: {res['login_command']}")
            elif res.get("missing"):
                print("Keys to add on the dashboard: " + ", ".join(res["missing"]))
            return 0
        if cmd == "remove":
            if not args.yes:
                print(f"This stops {args.slug} and deletes its folder and database. Run again with --yes.")
                return 1
            remove(args.slug)
            print(f"{args.slug} removed.")
            return 0
        if cmd == "login":
            return login(args.slug)
        if cmd == "set":
            res = configure(args.slug, memory=args.memory or "", agent=args.agent or "", model=args.model or "",
                            machine=args.machine or "")
            print(f"{res['title']}: memory {res['memory']}, agent {res['agent']} ({res['model']}), unit {res['unit_state']}, "
                  f"health {'ok' if res['healthy'] else 'failing'}")
            return 0
        if cmd == "list":
            for s in listing():
                print(f"{s['slug']:<16} {s['state']:<12} port {s['port']:<5} memory {s.get('memory') or '-':<6} "
                      f"agent {s.get('agent') or '-':<12} machine {s.get('machine') or '-':<10} unit {s['unit']}")
            return 0
    except InstanceError as exc:
        print(str(exc))
        return 1
    return 2
