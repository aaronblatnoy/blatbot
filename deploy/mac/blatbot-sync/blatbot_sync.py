#!/usr/bin/env python3
"""Mirror this Mac's Claude Code skills and MCP servers to Blatbot on its server (HOST).

Skills:  ~/.claude/skills/<name>/ -> <server>:~/.claude/skills/<name>/ (rsync over ssh)
         Blatbot lists and reads them live (host tools skill_list / skill_read) and its worker
         agents load the same folder, so a new skill needs no registration there.
MCP:     user-scope `mcpServers` of ~/.claude.json (and of ~/.claude/settings*.json) are sent over
         ssh, on stdin, to `inkbox-claude connections mac-sync` on the server, which maps them to
         that machine, starts each one, and gives it default scopes (gate/macsync.py).

It runs from launchd (deploy/mac/blatbot-sync/install.sh): at load, when ~/.claude/skills gains or
loses an entry, and every 30 seconds. A run does nothing unless something changed. When the server is
unreachable the change stays pending and the next run retries, so a Mac that was offline catches up
as soon as it reconnects.

Deleting a skill or server on the Mac deletes it on the server, but only what this sync put there
(its manifest, .mac-sync-manifest.json): skills that exist only on the server are never touched.
Nothing secret is written in a skill folder copy: files that look like credentials are left out,
and MCP secrets travel only inside the ssh session, into the server's own 0600 secret store.

Standard library only.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple



def _private(key: str, default: Any) -> Any:
    """A value that belongs to the owner, from private/blatbot_sync.yaml in the instance's private folder
    (GATE_INSTANCE_DIR, else ~/.config/blatbot/instance under the account's own home). Standard library
    only, so the file is read as YAML when PyYAML is there and as JSON (which is also YAML) otherwise."""
    base = os.environ.get("GATE_INSTANCE_DIR") or ""
    if not base:
        try:
            import pwd
            base = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "blatbot", "instance")
        except Exception:  # noqa: BLE001
            base = os.path.expanduser("~/.config/blatbot/instance")
    try:
        text = Path(base, "private", "blatbot_sync.yaml").read_text(encoding="utf-8")
    except OSError:
        return default
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text)
    except ImportError:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return default
    return data.get(key, default) if isinstance(data, dict) else default


HOST = os.environ.get("BLATBOT_SYNC_HOST") or str(_private("host", "server"))
HOME = Path.home()
SKILLS = Path(os.environ.get("BLATBOT_SYNC_SKILLS", HOME / ".claude" / "skills"))
REMOTE_SKILLS = ".claude/skills"
REMOTE_MANIFEST = f"{REMOTE_SKILLS}/.mac-sync-manifest.json"
REMOTE_APP = "blatbot/app"
STATE_DIR = Path(os.environ.get("BLATBOT_SYNC_STATE", HOME / ".local" / "share" / "blatbot-sync"))
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = STATE_DIR / "sync.log"
LOCK_FILE = STATE_DIR / "lock"

MCP_REFRESH_S = 6 * 3600     # re-send even when unchanged, so a server that failed earlier is tried again
MCP_RETRY_S = 300            # after a failed attempt (the server down, command not deployed yet)
MAX_REMOVE_FRACTION = 0.3    # never delete more than this share of what was synced in one run

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SKIP_NAMES = {"synced", "_none"}
# Patient-data servers: the products by name here, plus the owner's own names for his (private, "blocked_extra").
_BLOCKED_GENERIC = r"advanced[\s_-]*md|\bamd\b|amd-|availity"
_BLOCKED_EXTRA = str(_private("blocked_extra", "") or "")
BLOCKED = re.compile(_BLOCKED_GENERIC + ("|" + _BLOCKED_EXTRA if _BLOCKED_EXTRA else ""), re.I)
RSYNC_EXCLUDES = [".DS_Store", "__pycache__", "*.pyc", "node_modules", ".venv", ".git", ".env", ".env.*", "*.pem",
                  "*.key", "*.p12", "credentials*.json", "*secret*", "*token*.json", ".trash"]
SECRET_PATTERNS = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[0-9A-Z]{16}|xox[bap]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{30,}\.[A-Za-z0-9_-]{10,}\.|cb_[A-Za-z0-9_-]{30,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_-]{30,})")

# A unix socket path must stay under about 100 characters.
_CONTROL = f"{STATE_DIR}/cm-%C" if len(str(STATE_DIR)) < 40 else f"/tmp/bsync-{os.getuid()}-%C"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=3", "-o", "ControlMaster=auto", "-o", "ControlPersist=45",
            "-o", f"ControlPath={_CONTROL}"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def log(msg: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 512_000:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
    except OSError:
        pass
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg[:400]}"
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if sys.stdout.isatty():
        print(line)


def load_state() -> Dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: Dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def ssh(cmd: str, *, stdin: Optional[str] = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", *SSH_OPTS, HOST, cmd], input=stdin, capture_output=True, text=True, timeout=timeout)


def reachable() -> bool:
    try:
        return ssh("true", timeout=15).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


def eligible_skills() -> List[str]:
    out = []
    try:
        children = sorted(SKILLS.iterdir())
    except OSError:
        return out
    for d in children:
        if (d.name.startswith(".") or d.name in SKIP_NAMES or not NAME_OK.match(d.name) or BLOCKED.search(d.name)
                or d.is_symlink() or not d.is_dir() or not (d / "SKILL.md").is_file()):
            continue
        out.append(d.name)
    return out


def _skip_file(rel: str) -> bool:
    parts = rel.split("/")
    base = parts[-1]
    if any(p in (".git", "node_modules", ".venv", "__pycache__", ".trash") for p in parts) or base == ".DS_Store":
        return True
    return base.endswith((".pyc", ".pem", ".key", ".p12")) or base.startswith(".env")


def scan_skill(name: str, contents: bool = True) -> Tuple[str, List[str]]:
    """(fingerprint of what would be sent, relative paths left out because they look like credentials).
    contents=False only stats files (the cheap check every run makes); True also reads them for credentials."""
    root = SKILLS / name
    h = hashlib.sha256()
    leave_out: List[str] = []
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "node_modules", ".venv", "__pycache__", ".trash"))
        for f in sorted(files):
            p = Path(dirpath) / f
            rel = str(p.relative_to(root))
            if _skip_file(rel) or p.is_symlink():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
            if contents and st.st_size <= 1_000_000:
                try:
                    if SECRET_PATTERNS.search(p.read_text(encoding="utf-8", errors="ignore")):
                        leave_out.append(rel)
                except OSError:
                    pass
    return h.hexdigest(), leave_out


def read_remote_manifest() -> Optional[List[str]]:
    """Skill names this sync put on the server, or None when the server cannot be read."""
    try:
        r = ssh(f"mkdir -p {REMOTE_SKILLS} && cat {REMOTE_MANIFEST} 2>/dev/null || echo '{{}}'", timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    try:
        return [n for n in json.loads(r.stdout or "{}").get("names", []) if isinstance(n, str) and NAME_OK.match(n)]
    except ValueError:
        return []


def push_skill(name: str, leave_out: List[str]) -> bool:
    cmd = ["rsync", "-a", "--delete", "-e", "ssh " + " ".join(shlex.quote(o) for o in SSH_OPTS)]
    for pattern in RSYNC_EXCLUDES:
        cmd += ["--exclude", pattern]
    for rel in leave_out:
        cmd += ["--exclude", "/" + rel]
    cmd += [f"{SKILLS / name}/", f"{HOST}:{REMOTE_SKILLS}/{name}/"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (subprocess.TimeoutExpired, OSError) as exc:
        log(f"skills: {name}: rsync failed ({type(exc).__name__})")
        return False
    if r.returncode != 0:
        log(f"skills: {name}: rsync exit {r.returncode}: {r.stderr.strip()[:200]}")
        return False
    return True


def sync_skills(state: Dict[str, Any], force: bool, dry: bool) -> bool:
    """True when the server now matches the Mac (or nothing needed doing)."""
    names = eligible_skills()
    if not names:
        log("skills: no skills found on the Mac; leaving the server alone")
        return True
    fingerprints = {n: scan_skill(n, contents=False)[0] for n in names}
    done: Dict[str, str] = dict(state.get("skills") or {})
    pending = [n for n in names if force or done.get(n) != fingerprints[n]]
    known_removed = [n for n in done if n not in names]
    if not pending and not known_removed:
        return True
    prev = read_remote_manifest()
    if prev is None:
        log("skills: the server is not reachable; changes stay pending")
        return False
    gone = sorted((set(prev) | set(known_removed)) - set(names))
    if gone and len(gone) > max(3, int(len(prev) * MAX_REMOVE_FRACTION)):
        log(f"skills: refusing to remove {len(gone)} of {len(prev)} synced skills at once ({', '.join(gone[:6])}...)")
        gone = []
    if dry:
        print(f"skills: would push {pending or 'nothing'}; would remove {gone or 'nothing'}")
        return True
    ok = True
    for n in pending:
        _, leave_out = scan_skill(n)
        if push_skill(n, leave_out):
            done[n] = fingerprints[n]
            if leave_out:
                log(f"skills: {n}: left out {len(leave_out)} file(s) that look like credentials")
            log(f"skills: pushed {n}")
        else:
            ok = False
    if gone:
        quoted = " ".join(shlex.quote(n) for n in gone)
        r = ssh(f"cd {REMOTE_SKILLS} && rm -rf -- {quoted}", timeout=60)
        if r.returncode == 0:
            for n in gone:
                done.pop(n, None)
            log(f"skills: removed {', '.join(gone)}")
        else:
            ok = False
            log(f"skills: removal failed: {r.stderr.strip()[:200]}")
    for n in list(done):
        if n not in names and n not in gone:
            done.pop(n, None)
    manifest = json.dumps({"names": names, "at": int(time.time()), "from": socket.gethostname()})
    r = ssh(f"cat > {REMOTE_MANIFEST}", stdin=manifest, timeout=30)
    if r.returncode != 0:
        ok = False
        log(f"skills: could not write the manifest: {r.stderr.strip()[:200]}")
    state["skills"] = done
    return ok


# ---------------------------------------------------------------------------
# MCP servers
# ---------------------------------------------------------------------------


def mac_servers() -> Dict[str, Any]:
    """User-scope MCP servers: ~/.claude.json, then the settings files (the first definition of a name wins),
    then the servers of the plugins enabled in settings.json (a user-scope server of the same name wins)."""
    servers: Dict[str, Any] = {}
    settings_env: Dict[str, str] = {}
    enabled: Dict[str, Any] = {}
    for path in (HOME / ".claude.json", HOME / ".claude" / "settings.json", HOME / ".claude" / "settings.local.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found = data.get("mcpServers") if isinstance(data, dict) else None
        if isinstance(found, dict):
            for name, cfg in found.items():
                if isinstance(cfg, dict):
                    servers.setdefault(str(name), cfg)
        if isinstance(data, dict) and path.name.startswith("settings"):
            for k, v in (data.get("env") or {}).items():
                settings_env.setdefault(str(k), str(v))
            for k, v in (data.get("enabledPlugins") or {}).items():
                enabled.setdefault(str(k), v)
    for name, cfg in plugin_servers(enabled, settings_env).items():
        servers.setdefault(name, cfg)
    # Patient-data servers never leave the Mac (the server refuses them as well).
    return {n: c for n, c in servers.items() if not BLOCKED.search(n) and not BLOCKED.search(json.dumps(c))}


_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(value: Any, env: Dict[str, str]) -> Any:
    """${VAR} and ${VAR:-default} filled in the way Claude Code fills a plugin's .mcp.json."""
    if isinstance(value, str):
        return _VAR.sub(lambda m: env.get(m.group(1)) or (m.group(2) if m.group(2) is not None else m.group(0)), value)
    if isinstance(value, list):
        return [_expand(v, env) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v, env) for k, v in value.items()}
    return value


def plugin_servers(enabled: Dict[str, Any], settings_env: Dict[str, str]) -> Dict[str, Any]:
    """MCP servers of the enabled plugins (installed_plugins.json + each plugin's .mcp.json or plugin.json),
    with ${CLAUDE_PLUGIN_ROOT} and ${VAR} filled in. A plugin that is not enabled is left out."""
    out: Dict[str, Any] = {}
    try:
        installed = json.loads((HOME / ".claude" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    plugins = installed.get("plugins", installed) if isinstance(installed, dict) else {}
    for key, entry in sorted(plugins.items()):
        if not enabled.get(key):
            continue
        entry = entry[0] if isinstance(entry, list) and entry else entry
        root = Path(str((entry or {}).get("installPath") or ""))
        if not root.is_dir():
            continue
        found: Dict[str, Any] = {}
        for rel in (".mcp.json", ".claude-plugin/plugin.json"):
            try:
                data = json.loads((root / rel).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            block = data.get("mcpServers", data if rel == ".mcp.json" else None) if isinstance(data, dict) else None
            if isinstance(block, str):
                try:
                    block = json.loads((root / block).read_text(encoding="utf-8")).get("mcpServers")
                except (OSError, ValueError, AttributeError):
                    block = None
            if isinstance(block, dict):
                for name, cfg in block.items():
                    if isinstance(cfg, dict) and ("command" in cfg or "url" in cfg):
                        found.setdefault(str(name), cfg)
        env = {**os.environ, **settings_env, "CLAUDE_PLUGIN_ROOT": str(root)}
        for name, cfg in found.items():
            out.setdefault(name, _expand(cfg, env))
    return out


def sync_mcp(state: Dict[str, Any], force: bool, dry: bool) -> bool:
    servers = mac_servers()
    payload = json.dumps({"servers": servers, "mac_home": str(HOME), "at": int(time.time())}, sort_keys=True)
    fingerprint = hashlib.sha256(json.dumps(servers, sort_keys=True).encode()).hexdigest()
    now = time.time()
    changed = fingerprint != state.get("mcp_fp")
    stale = now - float(state.get("mcp_at") or 0) > MCP_REFRESH_S
    if not (force or changed or stale):
        return True
    if not (force or changed) and now - float(state.get("mcp_failed_at") or 0) < MCP_RETRY_S:
        return True
    if changed and now - float(state.get("mcp_failed_at") or 0) < 20 and not force:
        return True
    if dry:
        print(f"mcp: would send {len(servers)} servers: {', '.join(sorted(servers))}")
        return True
    cmd = (f"cd {REMOTE_APP} && set -a && . ../.env && set +a && "
           "exec .venv/bin/inkbox-claude connections mac-sync")
    try:
        r = ssh(cmd, stdin=payload, timeout=420)
    except (subprocess.TimeoutExpired, OSError) as exc:
        state["mcp_failed_at"] = now
        log(f"mcp: the server did not answer ({type(exc).__name__}); will retry")
        return False
    if r.returncode != 0:
        state["mcp_failed_at"] = now
        tail = (r.stderr.strip() or r.stdout.strip()).splitlines()[-1:] or [""]
        log(f"mcp: sync failed (exit {r.returncode}): {tail[0][:200]}; will retry")
        return False
    for line in r.stdout.splitlines():
        log("mcp: " + line.strip())
    state.update(mcp_fp=fingerprint, mcp_at=now)
    state.pop("mcp_failed_at", None)
    return True


# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--force", action="store_true", help="send everything again")
    ap.add_argument("--skills-only", action="store_true")
    ap.add_argument("--mcp-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="say what would be sent; send nothing")
    ap.add_argument("--status", action="store_true", help="show the last state and exit")
    args = ap.parse_args()

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if args.status:
        state = load_state()
        print(json.dumps({"skills_synced": len(state.get("skills") or {}), "mcp_at": state.get("mcp_at"),
                          "offline": state.get("offline", False)}, indent=1))
        return 0
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0   # another run is in progress

    state = load_state()
    names = eligible_skills()
    fps = {n: scan_skill(n, contents=False)[0] for n in names}
    skills_dirty = args.force or any((state.get("skills") or {}).get(n) != fps[n] for n in names) \
        or any(n not in names for n in (state.get("skills") or {}))
    servers = mac_servers()
    mcp_dirty = args.force or hashlib.sha256(json.dumps(servers, sort_keys=True).encode()).hexdigest() != state.get("mcp_fp") \
        or time.time() - float(state.get("mcp_at") or 0) > MCP_REFRESH_S
    if not (skills_dirty or mcp_dirty) and not args.dry_run:
        return 0
    if not args.dry_run and not reachable():
        if not state.get("offline"):
            log("the server is not reachable; changes stay pending until it is")
        state["offline"] = True
        save_state(state)
        return 0
    if state.get("offline"):
        log("the server is reachable again; catching up")
    state["offline"] = False
    ok = True
    if not args.mcp_only:
        ok = sync_skills(state, args.force, args.dry_run) and ok
    if not args.skills_only:
        ok = sync_mcp(state, args.force, args.dry_run) and ok
    if not args.dry_run:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
