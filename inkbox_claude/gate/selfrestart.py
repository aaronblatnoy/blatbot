"""Restarting this instance's own service after an approved deploy, safely.

A deploy command that ends by restarting the service it runs in (`... && systemctl --user restart
<this unit>`) would stop the run doing the deploy, any other request running at that moment, and the
merge result line on its way to the owner. So that last step is never run inside the process: the
rest of the command runs, and the restart is handed to a transient user unit (outside this service,
the way instances._restart_soon restarts a built-in bot) that waits for two things:

1. the release mark, written only after the merge result has been handed to the owner
   (manager.perform_confirmed calls release());
2. an idle instance: /health reports inbox pending and running, and outbox queued and sending, all
   zero, read twice a second apart.

Then it restarts the unit. It never gives up on an idle instance; it gives up on the release mark
only after an hour, when the result could not be delivered (the instance restarted on its own).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

# The restart of a user service as the last step of a deploy command.
_LAST_RESTART_RE = re.compile(r"\s*(?:&&|;)\s*systemctl\s+--user\s+restart\s+([\w@.-]+?)(?:\.service)?\s*;?\s*$")
_ONLY_RESTART_RE = re.compile(r"^\s*systemctl\s+--user\s+restart\s+([\w@.-]+?)(?:\.service)?\s*;?\s*$")
_ANY_RESTART_RE = re.compile(r"systemctl\s+--user\s+(?:restart|stop|kill)\s+([\w@.-]+?)(?:\.service)?(?=[\s;&|]|$)")

MARK_WAIT_S = 3600
IDLE_POLL_S = 5.0


def own_unit() -> str:
    """The systemd user unit this process runs in ("" when it is not run by systemd)."""
    named = (os.getenv("INKBOX_SERVICE_UNIT") or "").strip()
    if named:
        return named.removesuffix(".service")
    try:
        text = Path("/proc/self/cgroup").read_text()
    except OSError:
        return ""
    for part in reversed(text.strip().split("/")):
        if part.endswith(".service"):
            return part.removesuffix(".service")
    return ""


def split(command: str, unit: str) -> Tuple[str, bool, bool]:
    """(the command without its own-service restart, whether it ended with one, whether it restarts or
    stops this unit anywhere else). Only a restart of `unit` itself is taken out."""
    if not unit:
        return command, False, False
    only = _ONLY_RESTART_RE.match(command)
    if only and only.group(1) == unit:
        return "", True, False
    last = _LAST_RESTART_RE.search(command)
    rest, ends = command, False
    if last and last.group(1) == unit:
        rest, ends = command[:last.start()], True
    elsewhere = any(m.group(1) == unit for m in _ANY_RESTART_RE.finditer(rest))
    return rest, ends, elsewhere


def mark_path(base: Path, unit: str, stamp: str) -> Path:
    return base / "restart" / f"{unit}-{stamp}.release"


def schedule(unit: str, mark: Path, port: int, env: Dict[str, str],
             runner: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None) -> Tuple[bool, str]:
    """Start the waiting restart as its own transient user unit. (started, plain reason when not)."""
    mark.parent.mkdir(parents=True, exist_ok=True)
    root = str(Path(__file__).resolve().parents[2])
    cmd = ["systemd-run", "--user", "--collect", f"--unit=restart-{unit}-{mark.stem.rsplit('-', 1)[-1]}",
           f"--setenv=PYTHONPATH={root}", sys.executable, "-m", "inkbox_claude.gate.selfrestart",
           str(mark), str(int(port)), unit]
    run = runner or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=30,
                                              env={**os.environ, **env}))
    try:
        res = run(cmd)
    except Exception:  # noqa: BLE001
        return False, "the restart could not be scheduled"
    if res.returncode != 0:
        return False, "the restart could not be scheduled"
    return True, ""


def release(mark: str) -> None:
    """The merge result has been handed to the owner: the waiting restart may go once idle."""
    if not mark:
        return
    try:
        path = Path(mark)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(time.time()))
    except OSError:
        pass


def idle(report: Dict[str, object]) -> bool:
    inbox = report.get("inbox") if isinstance(report.get("inbox"), dict) else None
    outbox = report.get("outbox") if isinstance(report.get("outbox"), dict) else None
    if inbox is None or outbox is None:
        return False
    try:
        return all(int(inbox.get(k) or 0) == 0 for k in ("pending", "running")) and \
            all(int(outbox.get(k) or 0) == 0 for k in ("queued", "sending"))
    except (TypeError, ValueError):
        return False


def _health(port: int) -> Dict[str, object]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=10) as resp:
            return json.loads(resp.read().decode())
    except Exception:  # noqa: BLE001 -- unreachable counts as busy
        return {}


def wait_and_restart(mark: Path, port: int, unit: str, *, read: Callable[[int], Dict[str, object]] = _health,
                     restart: Optional[Callable[[str], object]] = None, sleep: Callable[[float], None] = time.sleep,
                     mark_wait_s: float = MARK_WAIT_S) -> bool:
    """Wait for the release mark, then for two idle reads a second apart, then restart. True when restarted."""
    waited = 0.0
    while not mark.exists():
        if waited >= mark_wait_s:
            return False
        sleep(1.0)
        waited += 1.0
    while True:
        if idle(read(port)):
            sleep(1.0)
            if idle(read(port)):
                break
        sleep(IDLE_POLL_S)
    (restart or (lambda u: subprocess.run(["systemctl", "--user", "restart", u], check=False)))(unit)
    try:
        mark.unlink()
    except OSError:
        pass
    return True


if __name__ == "__main__":
    wait_and_restart(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
