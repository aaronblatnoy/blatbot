"""Where this instance's scope registry is read from.

The registry (scopes.yaml: which accounts and services the bot reaches and what each is for) belongs
to the owner, not to the program, so it lives in the instance's private folder. In order:

  1. GATE_SCOPES_FILE, when set (an instance that names its own file, as a second assistant does);
  2. scopes.yaml in the private folder (instance.instance_dir()), when that file exists;
  3. the starter registry that ships in this package: the public web, stored files, long-term
     memory and managing connections, nothing else.

The resolved tool list (scopes.resolved.json, written by `inkbox-claude scopes sync`) sits next to
whichever registry is used, and so do the tools' MCP annotations (scopes.annotations.json, written by
the same sync, or alone by `inkbox-claude scopes annotations`).

`python -m inkbox_claude.gate.scopefile` prints how many scopes the registry holds and its path,
without starting anything else.
"""

from __future__ import annotations

import os
from pathlib import Path

STARTER_PATH = Path(__file__).resolve().parent / "scopes.yaml"


def registry_path() -> Path:
    """The scope registry this process reads (see the module docstring for the order)."""
    explicit = os.getenv("GATE_SCOPES_FILE")
    if explicit:
        return Path(explicit)
    from inkbox_claude.instance import instance_dir
    own = instance_dir() / "scopes.yaml"
    if own.is_file():
        return own
    return STARTER_PATH


def resolved_path(registry: Path | None = None) -> Path:
    """The synced tool list that belongs to `registry` (default: the one in use)."""
    return (registry or registry_path()).with_name("scopes.resolved.json")


def annotations_path(registry: Path | None = None) -> Path:
    """The tools' MCP annotations (destructiveHint, readOnlyHint) recorded for `registry`."""
    return (registry or registry_path()).with_name("scopes.annotations.json")


def main() -> int:
    import yaml
    path = registry_path()
    with open(path, encoding="utf-8") as fh:
        reg = yaml.safe_load(fh) or {}
    kind = ("GATE_SCOPES_FILE" if os.getenv("GATE_SCOPES_FILE") else
            "starter" if path == STARTER_PATH else "private folder")
    print(f"{len(reg.get('scopes') or {})} scopes, {len(reg.get('systems') or {})} systems "
          f"from {path} ({kind}); resolved tools: {resolved_path(path)}"
          f"{'' if resolved_path(path).is_file() else ' (missing)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
