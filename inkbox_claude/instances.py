"""Create, list and remove gateway instances: one code path for the dashboard button and the CLI.

One codebase runs several assistants (Blatbot, Gondroid, ...). Gondroid was stood up by hand: a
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
credentials land in ~/<slug>/home/.claude and only that instance's runs use them.

Blatbot and Gondroid are listed too (as built in) but can never be created over or removed.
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

MARKER = ".blatbot-instance"
PORTS = [p for p in range(8781, 8800) if p != 8793]   # 8793 is the dashboard
UNIT_PREFIX = "blatbot-"
RESERVED = {"blatbot", "gondroid", "app", "home", "console", "admin", "root", "tmp", "logs", "config",
            "local", "share", "bin", "etc", "var", "new", "instance", "instances", "telegram-user",
            "gondroid-bridge", "blatbot-console", "agent-files"}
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
    from . import agents
    return sorted({k for d in agents.DRIVERS.values() for k in d["keys"]})


# -- where things live -------------------------------------------------------------------------

def user_home() -> Path:
    """The account's own home (password database), not $HOME: Gondroid's process has HOME set
    to ~/gondroid/home and must still find the real folders."""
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
    return (os.getenv("SERVER_NAME") or "").strip() or "black-sky"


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
    """A created bot's own graph group: never Blatbot's ("blatbot") or Gondroid's."""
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
    return {"memory": [{"key": k, **v, "available": k != "graph" or bool(graph_url()), "default": k == DEFAULT_MEMORY}
                       for k, v in MEMORY.items()],
            "agent": agents.options()}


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
    _check_secret(inst, name, value)
    _set_env_lines(Path(inst["folder"]) / ".env", {name: value or None})
    return _restart(inst, runner or _run, wait_s, health_fn or health)


def _check_secret(inst: Dict[str, Any], name: str, value: str) -> None:
    """Hook for secrets that must stay unique to one bot (contact identities)."""
    return None


def _restart(inst: Dict[str, Any], runner: Runner, wait_s: float, health_fn: Callable[[int], bool]) -> Dict[str, Any]:
    res = _systemctl(runner, "restart", inst["unit"])
    if res.returncode != 0:
        raise InstanceError(f"The service did not restart: {(res.stderr or res.stdout).strip()[:200]}")
    deadline = time.time() + wait_s
    while not health_fn(int(inst["port"])):
        if time.time() > deadline:
            raise InstanceError(f"{inst['title']} did not answer its health check in time.")
        time.sleep(1.0)
    _AUTH_CACHE.pop(inst["slug"], None)
    return status(find(inst["slug"]) or inst, runner)


def env_names(inst: Dict[str, Any]) -> List[str]:
    """Names (never values) in a bot's own env file."""
    try:
        from .profile import parse_env_file
        return [k for k, v in parse_env_file(str(Path(inst["folder"]) / ".env")) if v]
    except OSError:
        return []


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


def builtins() -> List[Dict[str, Any]]:
    """Blatbot and Gondroid, from their checked-in profiles. Never created over or removed."""
    out = [{"slug": "blatbot", "title": "Blatbot", "unit": "blatbot", "port": int(os.getenv("BLATBOT_PORT") or 8771),
            "folder": str(user_home() / "blatbot"), "builtin": True, "owner": "Aaron Blatnoy", "memory": "graph",
            "agent": "claude_code", "model": "opus"}]
    gondroid = app_dir() / "deploy" / "instances" / "gondroid.yaml"
    if gondroid.exists():
        try:
            from .profile import read
            env = read(str(gondroid)).get("env") or {}
            out.append({"slug": "gondroid", "title": str(env.get("ASSISTANT_NAME") or "Gondroid"), "unit": "gondroid",
                        "port": int(env.get("INKBOX_BRIDGE_PORT") or 8772), "folder": str(user_home() / "gondroid"),
                        "builtin": True, "owner": str(env.get("OWNER_NAME") or ""), "memory": "brain",
                        "agent": "claude_code", "model": str(env.get("CLAUDE_MODEL") or "sonnet")})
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
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            meta = dict(data.get("meta") or {})
            out.append({"slug": str(data.get("name") or path.stem), "title": str(meta.get("title") or path.stem),
                        "unit": str(meta.get("unit") or UNIT_PREFIX + path.stem), "port": int(meta.get("port") or 0),
                        "folder": str(meta.get("folder") or user_home() / path.stem), "builtin": False,
                        "owner": str(meta.get("owner") or ""), "created_at": float(meta.get("created_at") or 0),
                        "profile": str(path), "memory": str(meta.get("memory") or "none"),
                        "graph_used": bool(meta.get("graph_used")),
                        "agent": str(meta.get("agent") or "claude_code"), "model": str(meta.get("model") or "sonnet")})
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
    """Whether this instance's agent can sign in to Claude. Blatbot and Gondroid carry a token in
    their env files (checked by name only); a created instance is asked through the CLI itself,
    with HOME set to its home and no token or key of this process leaking in."""
    folder = Path(inst["folder"])
    env_file = folder / ".env"
    if _env_value(env_file, "CLAUDE_CODE_OAUTH_TOKEN") or _env_value(env_file, "ANTHROPIC_API_KEY"):
        return True
    if inst.get("builtin"):
        return (user_home() / ".claude" / ".credentials.json").exists() if inst["slug"] == "blatbot" else False
    from . import agents
    driver = agents.get(str(inst.get("agent") or agents.DEFAULT)) or {}
    if driver.get("signin") == "keys":
        return agents.keys_present(str(inst.get("agent")), env_names(inst))
    hit = _AUTH_CACHE.get(inst["slug"])
    if hit and time.time() - hit[0] < _AUTH_TTL:
        return hit[1]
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
    try:
        active = _systemctl(runner or _run, "is-active", inst["unit"]).stdout.strip()
    except Exception:  # noqa: BLE001
        active = "unknown"
    up = health(inst["port"]) if inst.get("port") else False  # looked up at call time (tests swap it)
    signed = signed_in(inst)
    out = {k: inst.get(k) for k in ("slug", "title", "unit", "port", "folder", "builtin", "owner", "created_at",
                                    "memory")}
    out["memory_title"] = (MEMORY.get(str(inst.get("memory") or "")) or {}).get("title") or \
        {"brain": "Team brain"}.get(str(inst.get("memory") or ""), "")
    from . import agents
    akey = str(inst.get("agent") or "claude_code")
    driver = agents.get(akey) or {}
    have = [] if inst.get("builtin") else env_names(inst)
    out.update({"agent": akey, "agent_title": driver.get("title") or akey, "model": inst.get("model") or "",
                "signin": driver.get("signin") or "claude",
                "missing": [k for k in driver.get("keys") or [] if k not in have] if not inst.get("builtin") else []})
    out.update({"unit_state": active or "unknown", "healthy": up, "signed_in": signed,
                "state": "ready" if (active == "active" and up and signed) else
                         "needs_login" if (active == "active" and up) else
                         "starting" if active in ("activating", "active") else "down",
                "login_command": "" if inst.get("builtin") or (agents_signin(inst) != "claude") else login_command(inst["slug"])})
    return out


def agents_signin(inst: Dict[str, Any]) -> str:
    from . import agents
    return str((agents.get(str(inst.get("agent") or agents.DEFAULT)) or {}).get("signin") or "claude")


def listing(runner: Optional[Runner] = None) -> List[Dict[str, Any]]:
    return [status(i, runner) for i in everyone()]


# -- create ------------------------------------------------------------------------------------

def _profile_env(slug: str, title: str, owner: str, port: int, folder: Path) -> Dict[str, str]:
    f = str(folder)
    host = _tailnet_host()
    env = {
        "ASSISTANT_NAME": title, "ASSISTANT_EMAIL": "", "SERVER_NAME": _server(),
        "OWNER_NAME": owner, "OWNER_FIRST_NAME": owner.split()[0] if owner.split() else owner,
        # No Inkbox identity, mailbox, phone or tunnel until a channel is added.
        "INKBOX_MODE": "gate", "INKBOX_OFFLINE": "1", "INKBOX_IDENTITY": slug, "INKBOX_REALTIME_ENABLED": "0",
        "INKBOX_BRIDGE_HOST": "0.0.0.0", "INKBOX_BRIDGE_PORT": str(port),
        "INKBOX_CLAUDE_HOME": f, "INKBOX_CLAUDE_ENV_FILE": f"{f}/.env",
        "GATE_DB_PATH": f"{f}/gate.db", "GATE_EXEC_DIR": f"{f}/exec", "CLAUDE_PROJECT_DIR": f"{f}/exec",
        "GATE_STANDING_PATH": f"{f}/standing.md", "GATE_SCOPES_FILE": f"{f}/scopes.yaml",
        "BLATBOT_MEDIA_DIR": f"{f}/media/telegram", "BLATBOT_GENERATED_DIR": f"{f}/media/generated",
        "BLATBOT_VAULT_DIR": f"{f}/vault", "GATE_DEV_DIR": f"{f}/devwork",
        # Nothing of Aaron's own: not his Telegram account, Claude sessions, account ledger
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


def _unit_text(slug: str, title: str, profile: Path, folder: Path) -> str:
    f = str(folder)
    return f"""[Unit]
Description={title} (a Blatbot instance, created from the dashboard)
After=network-online.target blatbot.service
PartOf=blatbot.service

[Service]
Type=simple
WorkingDirectory={f}
Environment=HOME={f}/home
Environment=INSTANCE_PROFILE={profile}
Environment=PATH={user_home()}/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStartPre=/usr/bin/mkdir -p {f}/home {f}/logs {f}/exec
ExecStart={cli_path()} run
Restart=always
RestartSec=5
TimeoutStopSec=20
KillMode=mixed
StandardOutput=append:{f}/logs/gateway.log
StandardError=append:{f}/logs/gateway.log

[Install]
WantedBy=default.target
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


def create(name: str, owner: str = "", *, memory: str = "", agent: str = "", model: str = "",
           runner: Optional[Runner] = None, wait_s: float = 60.0,
           health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Make, start and check a new instance. Rolls everything back if it does not come up.
    Every choice left out takes its default: own local memory."""
    runner = runner or _run
    health_fn = health_fn or health
    title = " ".join(str(name or "").split())
    slug = validate(title)
    memory = (memory or DEFAULT_MEMORY).strip().lower()
    mem_env = _memory_env(memory, slug, user_home() / slug)
    agent, model, agent_env = _agent_env(agent, model)
    owner = " ".join(str(owner or "").split()) or (os.getenv("OWNER_NAME") or "").strip() or "Aaron Blatnoy"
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
        # Fresh secrets only. The owner's Telegram id is copied when the owner is Blatbot's own,
        # so a bot token added later answers him; it is an id, not a secret.
        lines = [f"TELEGRAM_WEBHOOK_SECRET={secrets.token_urlsafe(32)}", f"INSTANCE_SECRET={secrets.token_urlsafe(32)}"]
        blat_owner = (os.getenv("OWNER_NAME") or "Aaron Blatnoy").strip()
        approver = (os.getenv("GATE_APPROVER_TELEGRAM_ID") or "").strip() or \
            _env_value(user_home() / "blatbot" / ".env", "GATE_APPROVER_TELEGRAM_ID")
        if approver and owner.lower() == blat_owner.lower():
            lines.append(f"GATE_APPROVER_TELEGRAM_ID={approver}")
        lines += [f"{k}={v}" for k, v in _memory_secret(memory).items() if v is not None]
        _write_private(folder / ".env", "\n".join(lines) + "\n")
        env = _profile_env(slug, title, owner, port, folder)
        env.update({k: v for k, v in mem_env.items() if v is not None})
        env.update({k: v for k, v in agent_env.items() if v is not None})
        import yaml
        registry_dir().mkdir(parents=True, exist_ok=True)
        doc = {"name": slug, "description": f"{title}, created from the dashboard",
               "meta": {"title": title, "owner": owner, "port": port, "unit": unit, "folder": str(folder),
                        "created_at": round(time.time(), 3), "memory": memory, "agent": agent, "model": model},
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


# -- change a bot later ------------------------------------------------------------------------

def configure(slug: str, *, memory: str = "", agent: str = "", model: str = "", runner: Optional[Runner] = None,
              wait_s: float = 60.0, health_fn: Optional[Callable[[int], bool]] = None) -> Dict[str, Any]:
    """Change a created bot's choices and restart it on them. Built-in bots are never changed
    here. A memory change starts the new memory empty; the old one is kept until removal."""
    runner = runner or _run
    health_fn = health_fn or health
    inst = find(str(slug or "").strip())
    if inst is None:
        raise InstanceError("No such instance.")
    if inst.get("builtin"):
        raise InstanceError(f"{inst['title']} is built in and cannot be changed here.")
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
    if not changed:
        return status(find(inst["slug"]) or inst, runner)
    if secret:
        _set_env_lines(folder / ".env", secret)
    doc["meta"], doc["env"] = meta, env
    _write_private(path, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), 0o644)
    return _restart(find(inst["slug"]) or inst, runner, wait_s, health_fn)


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
    _teardown(slug, Path(inst["folder"]), Path(inst["profile"]), inst["unit"],
              unit_dir() / f"{inst['unit']}.service", runner or _run)
    out: Dict[str, Any] = {"removed": slug}
    if inst.get("memory") == "graph" or inst.get("graph_used"):
        out["graph_purged"] = purge_graph(graph_group(slug), runner)
    return out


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
                         agent=args.agent or "", model=args.model or "")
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
            res = configure(args.slug, memory=args.memory or "", agent=args.agent or "", model=args.model or "")
            print(f"{res['title']}: memory {res['memory']}, agent {res['agent']} ({res['model']}), unit {res['unit_state']}, "
                  f"health {'ok' if res['healthy'] else 'failing'}")
            return 0
        if cmd == "list":
            for s in listing():
                print(f"{s['slug']:<16} {s['state']:<12} port {s['port']:<5} memory {s.get('memory') or '-':<6} unit {s['unit']}")
            return 0
    except InstanceError as exc:
        print(str(exc))
        return 1
    return 2
