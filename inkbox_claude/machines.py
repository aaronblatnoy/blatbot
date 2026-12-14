"""Where a bot lives and runs: one driver interface, one driver per kind of machine.

Every bot is the same gateway process (inbox, runs and sessions, permissions, memory, timers,
outbox) with its own folder: database, home, env file, scopes. What differs per machine is how
that folder gets there and how the process is kept running. A driver does exactly that:

    install(spec)       put the bot's files on the machine and start it under the init system
    start / stop / restart, active(), logs(n)
    login_command()     the command a person runs to sign the bot's agent in, on that machine
    signed_in_probe()   ask the machine whether the agent's sign-in is there
    remove()            stop it and delete its unit and folder there (only what it made)

Machines are named in ~/.config/blatbot-instances/machines.yaml (created with the defaults on
first use):

    machines:
      <server>:  {driver: local, title: <server>, logo: archlinux.org}   (<server> = SERVER_NAME)
      sandbox:   {driver: ssh, title: Sandbox, host: 127.0.0.1, port: 2222, user: root,
                  key: ~/.ssh/blatbot_machines, logo: ubuntu.com}
      aws:       {driver: ssh, title: AWS, host: "", logo: aws.amazon.com}
      vercel:    {driver: vercel, title: Vercel, logo: vercel.com}

Drivers that exist:
  local   this server itself: systemd user units, the bot's folder in the account's home (what
          instances.py has always done).
  ssh     any Linux host reached over ssh with a key: the gateway's code is copied from this
          server's checkout (git archive of HEAD) and installed into one venv on the host
          (~/.blatbot/venv) with this server's exact package versions, and the bot runs as
          a systemd unit there (a system unit when the ssh user is root, a user unit otherwise).
          The dashboard and health checks reach it through a link unit on this server
          (blatbot-<slug>-link: an ssh tunnel to the bot's port, and back to this server's graph
          service for a bot with graph memory), so a remote bot answers on the same server
          address as a local one and the bot switcher works unchanged.

Named, not implemented as drivers:
  aws     an EC2 or Lightsail Linux host is an ssh machine: give `aws` a host and key and the ssh
          driver runs the whole bot there. The container image (deploy/container/Dockerfile)
          also runs a bot on ECS, App Runner or any container host. Nothing creates AWS
          resources from here.
  vercel  Vercel runs request-scoped functions with time limits; the gateway is one long-running
          process (pollers, timers, an event stream), so Vercel can host at most the dashboard
          or short run steps, never the bot. Listed so the choice is visible; refused on create.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .instance import SERVER_NAME

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]

DEFAULT_MACHINES: Dict[str, Dict[str, Any]] = {
    SERVER_NAME: {"driver": "local", "title": SERVER_NAME, "logo": "archlinux.org"},
    "sandbox": {"driver": "ssh", "title": "Sandbox", "host": "127.0.0.1", "port": 2222, "user": "root",
                "key": "~/.ssh/blatbot_machines", "logo": "ubuntu.com"},
    "aws": {"driver": "ssh", "title": "AWS", "host": "", "user": "ubuntu", "key": "", "logo": "aws.amazon.com"},
    "vercel": {"driver": "vercel", "title": "Vercel", "logo": "vercel.com"},
}
DEFAULT = SERVER_NAME
# What each kind of target can hold, for the README and the dashboard's expand.
FIT = {"local": "whole bot", "ssh": "whole bot", "vercel": "runs only (not implemented)"}


class MachineError(ValueError):
    pass


def _home() -> Path:
    from .instances import user_home
    return user_home()


def config_path() -> Path:
    from .instances import registry_dir
    return registry_dir() / "machines.yaml"


def machines() -> Dict[str, Dict[str, Any]]:
    import yaml
    p = config_path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump({"machines": DEFAULT_MACHINES}, sort_keys=False), encoding="utf-8")
    try:
        data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("machines") or {}
    except Exception:  # noqa: BLE001
        data = {}
    out = {k: dict(v) for k, v in DEFAULT_MACHINES.items()}
    for k, v in data.items():
        out[str(k)] = {**out.get(str(k), {}), **dict(v or {})}
    return out


def available(m: Dict[str, Any]) -> bool:
    d = m.get("driver")
    if d == "local":
        return True
    if d == "ssh":
        key = str(m.get("key") or "")
        return bool(m.get("host")) and (not key or Path(os.path.expanduser(key.replace("~", str(_home()), 1))).exists())
    return False


def options() -> List[Dict[str, Any]]:
    return [{"key": k, "title": m.get("title") or k, "logo": m.get("logo") or "", "driver": m.get("driver"),
             "fit": FIT.get(str(m.get("driver")), ""), "available": available(m), "default": k == DEFAULT,
             "host": str(m.get("host") or ""), "user": str(m.get("user") or ""),
             "settable": m.get("driver") == "ssh"}
            for k, m in machines().items()]


def public_key() -> str:
    """The public half of the key this server reaches machines with (a value to paste into a host's
    authorized_keys), made once if missing. The private half never leaves this server."""
    path = _home() / ".ssh" / "blatbot_machines"
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "blatbot-machines", "-f", str(path)],
                       capture_output=True, timeout=30)
    try:
        return (path.with_suffix(".pub")).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def set_machine(key: str, host: str, user: str = "", port: int = 0) -> Dict[str, Any]:
    """Point an ssh machine (aws, sandbox, or a new name) at a host. The local server and vercel are fixed."""
    import re
    import yaml
    key = str(key or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,23}", key):
        raise MachineError("A machine name is a short lowercase word.")
    current = machines().get(key) or {"driver": "ssh", "title": key.title(), "logo": ""}
    if current.get("driver") != "ssh":
        raise MachineError(f"{current.get('title') or key} is not set up over ssh.")
    host = str(host or "").strip()
    user = str(user or "").strip() or str(current.get("user") or "root")
    if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise MachineError("That host or user does not look right.")
    p = config_path()
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    mach = dict(data.get("machines") or {})
    entry = {**current, "host": host, "user": user, "key": current.get("key") or "~/.ssh/blatbot_machines"}
    if port:
        entry["port"] = int(port)
    mach[key] = entry
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump({"machines": mach}, sort_keys=False), encoding="utf-8")
    public_key()
    return entry


def get(key: str) -> Dict[str, Any]:
    m = machines().get(str(key or DEFAULT))
    if m is None:
        raise MachineError("No such machine.")
    return m


def driver_for(key: str, runner: Optional[Runner] = None) -> "Driver":
    m = get(key)
    if m.get("driver") == "local":
        return LocalDriver(key, m, runner)
    if m.get("driver") == "ssh":
        if not available(m):
            raise MachineError(f"{m.get('title') or key} has no host set up yet.")
        return SshDriver(key, m, runner)
    raise MachineError(f"{m.get('title') or key} cannot host a bot: it runs short functions only, "
                       "and the bot is one long-running process.")


def _run(args: Sequence[str], *, input: Optional[bytes] = None, timeout: int = 60) -> "subprocess.CompletedProcess[str]":
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    if input is not None:
        res = subprocess.run(list(args), input=input, capture_output=True, timeout=timeout, env=env)
        return subprocess.CompletedProcess(res.args, res.returncode, res.stdout.decode("utf-8", "replace"),
                                           res.stderr.decode("utf-8", "replace"))
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, env=env)


class Driver:
    """The interface every machine driver has. Paths in a spec are on the target machine."""
    key = ""
    remote = False

    def __init__(self, key: str, machine: Dict[str, Any], runner: Optional[Runner] = None):
        self.key, self.machine, self.runner = key, machine, runner

    # where things go on the target
    def root(self) -> str: raise NotImplementedError
    def app_cli(self) -> str: raise NotImplementedError
    def unit_name(self, slug: str) -> str: return f"blatbot-{slug}"

    def install(self, spec: Dict[str, Any]) -> None: raise NotImplementedError
    def systemctl(self, *args: str) -> "subprocess.CompletedProcess[str]": raise NotImplementedError
    def start(self, slug: str): return self.systemctl("start", self.unit_name(slug))
    def stop(self, slug: str): return self.systemctl("stop", self.unit_name(slug))
    def restart(self, slug: str): return self.systemctl("restart", self.unit_name(slug))
    def active(self, slug: str) -> str:
        try:
            return self.systemctl("is-active", self.unit_name(slug)).stdout.strip() or "unknown"
        except Exception:  # noqa: BLE001
            return "unknown"
    def logs(self, slug: str, n: int = 50) -> str: raise NotImplementedError
    def login_command(self, slug: str) -> str: raise NotImplementedError
    def signed_in_probe(self, slug: str) -> bool: raise NotImplementedError
    def remove(self, slug: str) -> None: raise NotImplementedError


class LocalDriver(Driver):
    """This server itself. instances.py does the file work here directly (its long-standing path);
    this class gives the same verbs for the dashboard and for moving a bot."""

    def root(self) -> str:
        return str(_home())

    def app_cli(self) -> str:
        from .instances import cli_path
        return str(cli_path())

    def systemctl(self, *args: str):
        from .instances import _run as irun
        return (self.runner or irun)(["systemctl", "--user", *args])

    def logs(self, slug: str, n: int = 50) -> str:
        try:
            lines = (_home() / slug / "logs" / "gateway.log").read_text(errors="replace").splitlines()
            return "\n".join(lines[-n:])
        except OSError:
            return ""

    def login_command(self, slug: str) -> str:
        from .instances import login_command
        return login_command(slug)


class SshDriver(Driver):
    remote = True

    def _target(self) -> List[str]:
        m = self.machine
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new"]
        if m.get("port"):
            args += ["-p", str(int(m["port"]))]
        if m.get("key"):
            args += ["-i", os.path.expanduser(str(m["key"]).replace("~", str(_home()), 1))]
        args.append(f"{m.get('user') or 'root'}@{m['host']}" if m.get("user") else str(m["host"]))
        return args

    def ssh(self, script: str, *, input: Optional[bytes] = None, timeout: int = 60) -> "subprocess.CompletedProcess[str]":
        args = self._target() + ["bash", "-lc", shlex.quote(script)]
        if self.runner is not None:
            return self.runner(args)
        return _run(args, input=input, timeout=timeout)

    def is_root(self) -> bool:
        return str(self.machine.get("user") or "root") == "root"

    def root(self) -> str:
        return "/root" if self.is_root() else f"/home/{self.machine.get('user')}"

    def venv(self) -> str:
        return f"{self.root()}/.blatbot/venv"

    def app_cli(self) -> str:
        return f"{self.venv()}/bin/inkbox-claude"

    def systemctl(self, *args: str):
        user = [] if self.is_root() else ["--user"]
        return self.ssh(" ".join(shlex.quote(a) for a in ["systemctl", *user, *args]))

    def unit_dir(self) -> str:
        return "/etc/systemd/system" if self.is_root() else f"{self.root()}/.config/systemd/user"

    # -- the app ------------------------------------------------------------------------
    def ensure_app(self, log: Callable[[str], None] = lambda s: None) -> str:
        """Bring the machine's one gateway install up to this server's commit: its code at HEAD,
        installed into one venv there with this server's exact package versions. Like this server,
        every bot on a machine runs the installed code from its next restart. Returns the commit."""
        from .instances import app_dir
        here = str(app_dir())
        commit = subprocess.run(["git", "-C", here, "rev-parse", "--short=12", "HEAD"], capture_output=True,
                                text=True, timeout=20).stdout.strip()
        if not commit:
            raise MachineError("This server's gateway checkout has no commit to copy.")
        base, venv = f"{self.root()}/.blatbot", self.venv()
        if self.ssh(f"test -x {venv}/bin/inkbox-claude && test \"$(cat {venv}/.commit 2>/dev/null)\" = {commit}").returncode == 0:
            return commit
        log("copying the gateway code")
        dest = f"{base}/src"
        tar = subprocess.run(["git", "-C", here, "archive", "--format=tar", "HEAD"], capture_output=True, timeout=120).stdout
        res = self.ssh(f"rm -rf {dest} && mkdir -p {dest} && tar -x -C {dest}", input=tar, timeout=300)
        if res.returncode != 0:
            raise MachineError(f"Copying the code failed: {res.stderr.strip()[:200]}")
        # This server's exact package versions (its venv may have no pip: read them directly).
        from importlib import metadata
        own = {"claude-code-plugin", "claude_code_plugin"}
        pins = "\n".join(sorted({f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions()
                                 if d.metadata.get("Name") and d.metadata["Name"] not in own}))
        self.ssh(f"cat > {dest}/requirements.lock", input=pins.encode(), timeout=60)
        log("installing the gateway")
        res = self.ssh(f"cd {dest} && (test -x {venv}/bin/pip || python3 -m venv {venv}) && "
                       f"{venv}/bin/pip install -q --upgrade pip && "
                       f"({venv}/bin/pip install -q -r requirements.lock || true) && "
                       f"{venv}/bin/pip install -q --no-deps --force-reinstall . && {venv}/bin/pip install -q . && "
                       f"echo {commit} > {venv}/.commit && rm -rf {base}/app-*", timeout=1800)
        if res.returncode != 0:
            raise MachineError(f"Installing the gateway failed: {(res.stderr or res.stdout).strip()[-300:]}")
        return commit

    # -- one bot ------------------------------------------------------------------------
    def free_port(self, wanted: List[int]) -> int:
        res = self.ssh("ss -Htln | awk '{print $4}'")
        used = {int(x.rsplit(":", 1)[-1]) for x in res.stdout.split() if x.rsplit(":", 1)[-1].isdigit()}
        for p in wanted:
            if p not in used:
                return p
        raise MachineError("No free port on that machine.")

    def install(self, spec: Dict[str, Any]) -> None:
        """spec: slug, files {relative path under root: (text, mode)}, unit (text)."""
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, (text, mode) in spec["files"].items():
                data = text.encode("utf-8")
                info = tarfile.TarInfo(rel)
                info.size, info.mode = len(data), mode
                tf.addfile(info, io.BytesIO(data))
        slug = spec["slug"]
        res = self.ssh(f"set -e; umask 077; mkdir -p {self.root()}/{slug}/home {self.root()}/{slug}/logs "
                       f"{self.root()}/{slug}/exec {self.root()}/{slug}/media {self.root()}/{slug}/vault "
                       f"{self.root()}/.config/blatbot-instances {self.unit_dir()}; tar -x -C {self.root()}",
                       input=buf.getvalue(), timeout=120)
        if res.returncode != 0:
            raise MachineError(f"Writing the bot's files failed: {res.stderr.strip()[:200]}")
        unit = spec["unit"]
        res = self.ssh(f"cat > {self.unit_dir()}/{self.unit_name(slug)}.service", input=unit.encode(), timeout=60)
        if res.returncode != 0:
            raise MachineError("Writing the unit failed.")
        if not self.is_root():
            self.ssh("loginctl enable-linger \"$USER\" 2>/dev/null || true")
        for args in (("daemon-reload",), ("enable", "--now", self.unit_name(slug))):
            res = self.systemctl(*args)
            if res.returncode != 0:
                raise MachineError(f"The service did not start there: {(res.stderr or res.stdout).strip()[:200]}")

    def logs(self, slug: str, n: int = 50) -> str:
        return self.ssh(f"tail -n {int(n)} {self.root()}/{slug}/logs/gateway.log").stdout

    def read_file(self, rel: str) -> str:
        res = self.ssh(f"cat {self.root()}/{rel}")
        if res.returncode != 0:
            raise MachineError("Reading the bot's settings there failed.")
        return res.stdout

    def write_file(self, rel: str, text: str, mode: int = 0o600) -> None:
        res = self.ssh(f"umask 077; cat > {self.root()}/{rel}.tmp && chmod {mode:o} {self.root()}/{rel}.tmp && "
                       f"mv {self.root()}/{rel}.tmp {self.root()}/{rel}", input=text.encode("utf-8"))
        if res.returncode != 0:
            raise MachineError("Writing the bot's settings there failed.")

    def export_folder(self, slug: str) -> bytes:
        """The bot's whole folder as a tar stream (database, home, files), the bot stopped first."""
        res = subprocess.run(self._target() + ["bash", "-lc", shlex.quote(f"tar -c -C {self.root()} {slug}")],
                             capture_output=True, timeout=1800)
        if res.returncode != 0:
            raise MachineError("Copying the bot's folder off that machine failed.")
        return res.stdout

    def login_command(self, slug: str) -> str:
        from .instances import _server
        inner = " ".join(shlex.quote(a) for a in self._target()[:-1] + ["-t", self._target()[-1], self.app_cli(),
                                                                          "instance", "login", slug])
        return f"ssh -t {_server()} {inner}"

    def signed_in_probe(self, slug: str) -> bool:
        bot_home = f"{self.root()}/{slug}/home"
        res = self.ssh(f"test -f {bot_home}/.claude/.credentials.json && "
                       f"HOME={bot_home} {self.venv()}/lib/python3*/site-packages/claude_agent_sdk/_bundled/claude auth status --json")
        return '"loggedIn": true' in (res.stdout or "") or '"loggedIn":true' in (res.stdout or "")

    def remove(self, slug: str) -> None:
        self.systemctl("disable", "--now", self.unit_name(slug))
        marker = f"{self.root()}/{slug}/.blatbot-instance"
        self.ssh(f"rm -f {self.unit_dir()}/{self.unit_name(slug)}.service {self.root()}/.config/blatbot-instances/{slug}.yaml; "
                 f"if [ \"$(cat {marker} 2>/dev/null)\" = {shlex.quote(slug)} ]; then rm -rf {self.root()}/{slug}; fi")
        self.systemctl("daemon-reload")

    # -- the link on this server ----------------------------------------------------------
    def link_socket(self, slug: str) -> str:
        return f"{self.root()}/{slug}/console.sock"

    def link_unit(self, slug: str, port: int, graph_port: int = 0, graph_remote_port: int = 0) -> str:
        t = self._target()
        # To the bot's link socket (the only way in its console trusts), not its loopback port.
        fwd = ["-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
               "-L", f"0.0.0.0:{port}:{self.link_socket(slug)}"]
        if graph_port and graph_remote_port:
            # Only a bot with graph memory gets the graph, on a port of its own on that machine.
            fwd += ["-R", f"127.0.0.1:{graph_remote_port}:127.0.0.1:{graph_port}"]
        cmd = " ".join(shlex.quote(a) for a in t[:-1] + fwd + [t[-1]])
        return f"""[Unit]
Description=Link to the bot {slug} on {self.machine.get('title') or self.key} (dashboard, health, graph)
After=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/{cmd}
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""
