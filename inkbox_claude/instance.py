"""Who this running instance is, from the environment and from its private folder.

One codebase runs more than one assistant. Nothing about a real person, organization, account or
machine is written in this repository: every such value comes from the environment or from the
instance's private folder, which is never in git. An instance that sets nothing gets the neutral
defaults below.

  ASSISTANT_NAME     the name it signs and introduces itself with   (default "Blatbot")
  ASSISTANT_EMAIL    its own mailbox address                        (default "assistant@example.com")
  SERVER_NAME        the machine it runs on, as people call it      (default "the server")
  OWNER_NAME         the full name of the person it works for       (default "the owner")
  OWNER_FIRST_NAME   what it calls him                              (default: the first word of OWNER_NAME)
  GATE_INSTANCE_DIR  the private folder                             (default: $INKBOX_CLAUDE_HOME/instance,
                                                                     else ~/.config/blatbot/instance)

The private folder holds what belongs to the owner and not to the program: his registry of connections
(scopes.yaml), and one file per module under private/ for the words, names and examples that module
needs about his life (private("module", "key")). A module asks for a value by key and gets its neutral
default when the folder has none, so the code runs for anyone and reads as it did for him.

Other per-instance settings already come from the environment: INKBOX_IDENTITY, INKBOX_API_KEY,
INKBOX_BRIDGE_PORT, INKBOX_CLAUDE_HOME (state dir), GATE_DB_PATH / GATE_PG_URL (database),
GATE_SCOPES_FILE (scope registry), GATE_STANDING_PATH, GATE_EXEC_DIR, GRAPHITI_URL and
GRAPHITI_GROUP (long-term memory), TELEGRAM_BOT_TOKEN / TELEGRAM_BOT_NAME.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)

ASSISTANT = (os.getenv("ASSISTANT_NAME") or "").strip() or "Blatbot"
ASSISTANT_UPPER = ASSISTANT.upper()
ASSISTANT_EMAIL = (os.getenv("ASSISTANT_EMAIL") or "").strip() or "assistant@example.com"
SERVER_NAME = (os.getenv("SERVER_NAME") or "").strip() or "the server"
_OWNER = (os.getenv("OWNER_NAME") or "").strip()
OWNER_NAME = _OWNER or "the owner"
OWNER_FIRST = (os.getenv("OWNER_FIRST_NAME") or "").strip() or (_OWNER.split()[0] if _OWNER else "the owner")
GRAPHITI_GROUP = (os.getenv("GRAPHITI_GROUP") or "").strip() or "blatbot"


def instance_dir() -> Path:
    """The private folder of this instance (never in git)."""
    explicit = (os.getenv("GATE_INSTANCE_DIR") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = (os.getenv("INKBOX_CLAUDE_HOME") or "").strip()
    if home:
        return Path(home).expanduser() / "instance"
    return Path.home() / ".config" / "blatbot" / "instance"


_PRIVATE: Dict[str, Dict[str, Any]] = {}
_MISSED: set = set()


def private(module: str, key: str, default: Any = "") -> Any:
    """A value that belongs to the owner, read from private/<module>.yaml in the instance's private folder.
    `default` is the neutral value the code uses when the folder has none. A key that is asked for and is
    absent while the module's file exists is logged once, because that is a private file out of date."""
    data = _PRIVATE.get(module)
    if data is None:
        path = instance_dir() / "private" / f"{module}.yaml"
        data = {}
        try:
            import yaml
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = dict(loaded)
                data["__file__"] = str(path)
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 - an unreadable private file must not stop the program
            logger.warning("[instance] private file for %s could not be read (%s)", module, type(exc).__name__)
        _PRIVATE[module] = data
    if key in data:
        return data[key]
    if "__file__" in data and (module, key) not in _MISSED:
        _MISSED.add((module, key))
        logger.warning("[instance] private/%s.yaml has no %r; the neutral default is used", module, key)
    return default


def reset_private() -> None:
    """Forget what was read (tests, and after the private folder changes)."""
    _PRIVATE.clear()
    _MISSED.clear()


_ASKED = re.compile(r"""\b_?private\(\s*["']([A-Za-z0-9_]+)["']\s*,\s*["']([A-Za-z0-9_]+)["']""")


def asked_for() -> Dict[str, List[str]]:
    """Every private value the code asks for, read from the source: {module: [key, ...]}."""
    out: Dict[str, set] = {}
    for path in Path(__file__).resolve().parent.rglob("*.py"):
        if path == Path(__file__).resolve():
            continue                                   # this file only shows the call in its own words
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for module, key in _ASKED.findall(text):
            out.setdefault(module, set()).add(key)
    return {m: sorted(k) for m, k in sorted(out.items())}


def audit() -> Tuple[List[str], str]:
    """What this instance's private folder lacks: (lines, folder). An instance with no private folder at all
    runs on the neutral defaults and lacks nothing. One that has a folder is someone's own instance: a file or a
    key the code asks for and the folder does not hold means a list or a wording has silently fallen back to its
    neutral default, which for a list that blocks something is a protection lost."""
    folder = instance_dir() / "private"
    if not folder.is_dir():
        return [], str(folder)
    import yaml
    lines: List[str] = []
    for module, keys in asked_for().items():
        path = folder / f"{module}.yaml"
        if not path.is_file():
            lines.append(f"{module}.yaml is missing ({len(keys)} values: {', '.join(keys)})")
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            lines.append(f"{module}.yaml cannot be read ({type(exc).__name__})")
            continue
        missing = [k for k in keys if not isinstance(data, dict) or k not in data]
        if missing:
            lines.append(f"{module}.yaml lacks {', '.join(missing)}")
    return lines, str(folder)


def log_audit() -> None:
    """Said once when the program starts."""
    lines, folder = audit()
    for line in lines:
        logger.error("[instance] private folder %s: %s", folder, line)
    if not lines and Path(folder).is_dir():
        logger.info("[instance] private folder %s holds every value the code asks for", folder)


if __name__ == "__main__":
    import sys
    _lines, _folder = audit()
    if not Path(_folder).is_dir():
        print(f"no private folder at {_folder}: the neutral defaults are used")
        sys.exit(0)
    _asked = asked_for()
    print(f"private folder {_folder}: {len(_asked)} modules ask for {sum(len(v) for v in _asked.values())} values; "
          f"{len(_lines)} missing")
    for _l in _lines:
        print("  MISSING:", _l)
    sys.exit(1 if _lines else 0)
