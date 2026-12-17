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

Those per-module values may also live in ONE file, `instance.json`, beside private/:
{"format": "blatbot/1", "private": {"<module>": {"<key>": <value>}}}. When it exists the program reads
the values from it and opens no YAML file; when it does not, the YAML files are read as before. A file that
cannot be used (not JSON, wrong format, `private` not a map) is logged and the YAML files stay in use. The file
is looked at again at most once a second and a changed one takes effect without a restart; a changed file that
cannot be used leaves the last good content in place. `python -m inkbox_claude.instance to-json [--write]`
builds it from the YAML files and `python -m inkbox_claude.instance check` proves the two give the same values.

Other per-instance settings already come from the environment: INKBOX_IDENTITY, INKBOX_API_KEY,
INKBOX_BRIDGE_PORT, INKBOX_CLAUDE_HOME (state dir), GATE_DB_PATH / GATE_PG_URL (database),
GATE_SCOPES_FILE (scope registry), GATE_STANDING_PATH, GATE_EXEC_DIR, GRAPHITI_URL and
GRAPHITI_GROUP (long-term memory), TELEGRAM_BOT_TOKEN / TELEGRAM_BOT_NAME.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

JSON_NAME = "instance.json"
JSON_FORMAT = "blatbot/1"
_RECHECK_S = 1.0                  # how often a running program looks at instance.json again
_clock = time.monotonic           # replaced in tests


class _JsonState:
    """What this process knows about instance.json: the last good content and which file version it saw."""

    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.sig: Optional[Tuple[int, int]] = None      # (mtime_ns, size) of the version last looked at
        self.doc: Optional[Dict[str, Dict[str, Any]]] = None   # the last good private map; None = use the YAML files
        self.checked: Optional[float] = None            # clock reading of the last look
        self.logged: Any = None                         # the file version whose fault was already logged

    def reset(self, path: Optional[Path] = None) -> None:
        self.path, self.sig, self.doc, self.checked, self.logged = path, None, None, None, None


_J = _JsonState()
_LOCK = threading.RLock()


def json_path() -> Path:
    """Where this instance's single private-values file is (it may not exist)."""
    return instance_dir() / JSON_NAME


def _load_json_file(path: Path) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Optional[str]]:
    """(the `private` map, None) for a usable file, else (None, what is wrong with it). Never prints a value."""
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, "is not valid UTF-8 text"
    except OSError as exc:
        return None, f"cannot be read ({type(exc).__name__})"
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"cannot be parsed ({exc.msg} at line {exc.lineno} column {exc.colno})"
    except Exception as exc:  # noqa: BLE001 - e.g. nested too deep
        return None, f"cannot be parsed ({type(exc).__name__})"
    if not isinstance(doc, dict):
        return None, "is not a JSON object"
    if doc.get("format") != JSON_FORMAT:
        return None, f"does not say \"format\": \"{JSON_FORMAT}\""
    priv = doc.get("private")
    if not isinstance(priv, dict):
        return None, "has a \"private\" that is not a map"
    for module, values in priv.items():
        if not isinstance(values, dict):
            return None, f"has private.{module} that is not a map"
    return priv, None


def _yaml_files_exist() -> bool:
    folder = instance_dir() / "private"
    try:
        return folder.is_dir() and any(folder.glob("*.yaml"))
    except OSError:
        return False


def _json_private() -> Optional[Dict[str, Dict[str, Any]]]:
    """The private map from instance.json when it exists and has been usable, else None (the YAML files are
    read). Looks at the file at most once per _RECHECK_S; a changed file is read again, and when the new content
    cannot be used the last good content is kept and the fault is logged once."""
    path = json_path()
    with _LOCK:
        st = _J
        if st.path != path:
            st.reset(path)
        now = _clock()
        if st.checked is not None and now - st.checked < _RECHECK_S:
            return st.doc
        st.checked = now
        try:
            stat = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            if st.doc is not None:
                logger.info("[instance] %s is gone; the YAML files in the private folder are used", path)
            st.sig, st.doc, st.logged = None, None, None
            return None
        except OSError as exc:
            sig: Tuple[int, int] = (-1, -1)
            if st.logged != sig:
                st.logged = sig
                logger.error("[instance] %s cannot be looked at (%s); %s", path, type(exc).__name__,
                             "the last good content stays in use" if st.doc is not None
                             else "the YAML files in the private folder are used")
            return st.doc
        sig = (stat.st_mtime_ns, stat.st_size)
        if sig == st.sig:
            return st.doc
        st.sig = sig
        loaded, problem = _load_json_file(path)
        if problem is None:
            was = st.doc is not None
            st.doc, st.logged = loaded, None
            logger.info("[instance] %s %s", path, "reloaded after it changed" if was else "loaded; its values are used")
            return st.doc
        if st.logged != sig:
            st.logged = sig
            if st.doc is not None:
                tail = "the last good content stays in use"
            elif _yaml_files_exist():
                tail = "the YAML files in the private folder are used"
            else:
                tail = "the neutral defaults are used"
            logger.error("[instance] %s %s; %s", path, problem, tail)
        return st.doc


def private(module: str, key: str, default: Any = "") -> Any:
    """A value that belongs to the owner. It is read from instance.json in the instance's private folder when
    that file exists, else from private/<module>.yaml there. `default` is the neutral value the code uses when
    the folder has none. A key that is asked for and is absent while the module's own entry or file exists is
    logged once, because that private file is out of date."""
    held = _json_private()
    if held is not None:
        mod = held.get(module)
        if mod is not None and key in mod:
            return mod[key]
        if mod is not None and (module, key) not in _MISSED:
            _MISSED.add((module, key))
            logger.warning("[instance] %s private.%s has no %r; the neutral default is used", JSON_NAME, module, key)
        return default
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
    with _LOCK:
        _PRIVATE.clear()
        _MISSED.clear()
        _J.reset()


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


def source() -> str:
    """Where the private values are read from right now: "json" (instance.json) or "yaml" (private/*.yaml)."""
    return "json" if _json_private() is not None else "yaml"


def audit() -> Tuple[List[str], str]:
    """What this instance's private values lack: (lines, where they are read from). Where is the instance.json
    path when that file is in use, else the private folder. An instance with neither runs on the neutral defaults
    and lacks nothing. One that has them is someone's own instance: a module or a key the code asks for and the
    values do not hold means a list or a wording has silently fallen back to its neutral default, which for a list
    that blocks something is a protection lost."""
    held = _json_private()
    if held is not None:
        lines: List[str] = []
        for module, keys in asked_for().items():
            mod = held.get(module)
            if mod is None:
                lines.append(f"private.{module} is missing ({len(keys)} values: {', '.join(keys)})")
                continue
            missing = [k for k in keys if k not in mod]
            if missing:
                lines.append(f"private.{module} lacks {', '.join(missing)}")
        return lines, str(json_path())
    folder = instance_dir() / "private"
    if not folder.is_dir():
        return [], str(folder)
    import yaml
    lines = []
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
    """Said once when the program starts. It also looks at instance.json now, so a file that cannot be used is
    reported at start-up and not only when a value is first asked for."""
    lines, where = audit()
    from_json = source() == "json"
    label = f"instance.json {where}" if from_json else f"private folder {where} (YAML files)"
    for line in lines:
        logger.error("[instance] %s: %s", label, line)
    if not lines and (from_json or Path(where).is_dir()):
        logger.info("[instance] %s holds every value the code asks for", label)


# ---------------------------------------------------------------------------------------------------------
# instance.json <-> the YAML files: to-json, check
# ---------------------------------------------------------------------------------------------------------

def _same(a: Any, b: Any) -> bool:
    """Equal in value AND in kind (1 is not true, 1 is not 1.0, a list is not a tuple), all the way down."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _roundtrips(value: Any) -> bool:
    try:
        return _same(json.loads(json.dumps(value, allow_nan=False)), value)
    except (TypeError, ValueError, RecursionError):
        return False


def read_yaml_modules(folder: Path) -> Tuple[Dict[str, Dict[str, Any]], List[str], List[str]]:
    """Every private/<module>.yaml that is a map, read the way the program reads it: ({module: map}, the
    modules skipped because their file is not a map, the files that could not be read). Names only."""
    import yaml
    modules: Dict[str, Dict[str, Any]] = {}
    skipped: List[str] = []
    unreadable: List[str] = []
    for path in sorted(folder.glob("*.yaml")):
        if not path.is_file():
            continue
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            unreadable.append(f"{path.name} cannot be read ({type(exc).__name__})")
            continue
        if isinstance(loaded, dict):
            modules[path.stem] = loaded
        else:
            skipped.append(path.stem)
    return modules, skipped, unreadable


def build_document(folder: Path) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """(the instance.json content built from the YAML files, modules skipped, problems that stop a conversion).
    A value JSON cannot hold exactly as the YAML had it (a date, a set, a key that is not text, a number that is
    not finite) is a problem, never a quiet change."""
    modules, skipped, problems = read_yaml_modules(folder)
    private_map: Dict[str, Dict[str, Any]] = {}
    for module, data in modules.items():
        out: Dict[str, Any] = {}
        for key, value in data.items():
            if not isinstance(key, str):
                problems.append(f"{module}.yaml has a key that is not text ({type(key).__name__})")
            elif not _roundtrips(value):
                problems.append(f"{module}.yaml {key} cannot be written as JSON unchanged")
            else:
                out[key] = value
        private_map[module] = out
    return {"format": JSON_FORMAT, "private": private_map}, skipped, problems


def _counts(private_map: Dict[str, Dict[str, Any]]) -> Tuple[int, int]:
    return len(private_map), sum(len(v) for v in private_map.values())


def diff_sources(json_map: Dict[str, Dict[str, Any]], yaml_map: Dict[str, Dict[str, Any]]) -> List[str]:
    """Where the two sources give different values, by module and key name only (never a value)."""
    out: List[str] = []
    for module in sorted(set(json_map) | set(yaml_map)):
        j, y = json_map.get(module), yaml_map.get(module)
        if y is None:
            out.append(f"{module}: the module is only in {JSON_NAME}")
            continue
        if j is None:
            out.append(f"{module}: the module is only in the YAML files")
            continue
        for key in sorted(set(j) | set(y), key=str):
            if key not in y:
                out.append(f"{module} {key}: only in {JSON_NAME}")
            elif key not in j:
                out.append(f"{module} {key}: only in the YAML files")
            elif not _same(j[key], y[key]):
                out.append(f"{module} {key}: the values differ")
    return out


def check_sources() -> Tuple[List[str], List[str], str]:
    """Load instance.json and the YAML files from disk and compare them: (differences, gaps, one summary line).
    A difference is a module or key the two sources do not give identically (or a file that cannot be used); a
    gap is a value the code asks for that a source does not hold. Lines carry module and key names only."""
    path = json_path()
    if not path.is_file():
        return [f"{path} does not exist"], [], ""
    json_map, problem = _load_json_file(path)
    if problem is not None or json_map is None:
        return [f"{JSON_NAME} {problem}"], [], ""
    folder = instance_dir() / "private"
    has_yaml = folder.is_dir() and any(folder.glob("*.yaml"))
    problems: List[str] = []
    gaps: List[str] = []
    if has_yaml:
        yaml_map, _skipped, unreadable = read_yaml_modules(folder)
        problems.extend(unreadable)
        problems.extend(diff_sources(json_map, yaml_map))
    for module, keys in asked_for().items():              # identical sources: what the JSON lacks the YAML lacks too
        missing = [k for k in keys if k not in json_map.get(module, {})]
        if missing:
            gaps.append(f"{module}: asked for by the code and not in {JSON_NAME}: {', '.join(missing)}")
    modules, keys_n = _counts(json_map)
    if has_yaml:
        summary = (f"{JSON_NAME} and the YAML files give identical values ({modules} modules, {keys_n} keys); "
                   f"every value the code asks for is there" if not gaps else
                   f"{JSON_NAME} and the YAML files give identical values ({modules} modules, {keys_n} keys)")
    else:
        summary = (f"no YAML files to compare with; {JSON_NAME} alone holds every value the code asks for "
                   f"({modules} modules, {keys_n} keys)")
    return problems, gaps, summary


def _write_json_file(path: Path, document: Dict[str, Any]) -> Optional[Path]:
    """Write the document with owner-only permissions, first copying an existing file to <name>.bak-<time>.
    Returns the backup's path when there was one."""
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    backup: Optional[Path] = None
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        n = 1
        while backup.exists():
            backup = path.with_name(f"{path.name}.bak-{stamp}-{n}")
            n += 1
        shutil.copy2(path, backup)
        os.chmod(backup, 0o600)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)             # a running program never sees half a file
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return backup


def _cmd_to_json(write: bool) -> int:
    folder = instance_dir() / "private"
    if not folder.is_dir():
        print(f"no private folder at {folder}: nothing to convert")
        return 1
    document, skipped, problems = build_document(folder)
    modules, keys_n = _counts(document["private"])
    path = json_path()
    print(f"{modules} modules, {keys_n} keys from {folder}")
    if skipped:
        print(f"left out (not a map): {', '.join(skipped)}")
    if problems:
        for line in problems:
            print(f"cannot convert: {line}")
        print("nothing written")
        return 1
    if not write:
        print(f"would write {path} (nothing written)")
        return 0
    backup = _write_json_file(path, document)
    if backup is not None:
        print(f"the earlier file was copied to {backup}")
    print(f"wrote {path} (owner-only)")
    return _cmd_check(gaps_fail=False)


def _cmd_check(gaps_fail: bool = True) -> int:
    """Exit 0 only when the two sources give identical values and every value the code asks for is there.
    (After a conversion a value the YAML files never held is reported but is not the conversion's fault.)"""
    problems, gaps, summary = check_sources()
    for line in problems + gaps:
        print(line)
    if problems or (gaps and gaps_fail):
        print(f"{len(problems) + len(gaps)} problem(s)")
        return 1
    print(summary)
    if gaps:
        print(f"{len(gaps)} module(s) lack a value the code asks for; `check` lists them")
    return 0


def _report() -> int:
    _lines, _where = audit()
    if source() == "yaml" and not Path(_where).is_dir():
        print(f"no private folder at {_where}: the neutral defaults are used")
        return 0
    _asked = asked_for()
    print(f"private values from {_where}: {len(_asked)} modules ask for {sum(len(v) for v in _asked.values())} values; "
          f"{len(_lines)} missing")
    for _l in _lines:
        print("  MISSING:", _l)
    return 1 if _lines else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m inkbox_claude.instance",
                                     description="The instance's private values: instance.json and the YAML files.")
    parser.add_argument("--dir", help="the instance folder (default: GATE_INSTANCE_DIR, else the usual place)")
    sub = parser.add_subparsers(dest="command")
    conv = sub.add_parser("to-json", help="build instance.json from the YAML files (prints a summary only without --write)")
    conv.add_argument("--write", action="store_true", help="write instance.json (owner-only; an existing one is copied first)")
    sub.add_parser("check", help="exit 0 only when instance.json and the YAML files give identical values")
    args = parser.parse_args(argv)
    if args.dir:
        os.environ["GATE_INSTANCE_DIR"] = args.dir
    reset_private()
    if args.command == "to-json":
        return _cmd_to_json(args.write)
    if args.command == "check":
        return _cmd_check()
    return _report()


if __name__ == "__main__":
    sys.exit(main())
