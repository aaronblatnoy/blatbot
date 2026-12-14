"""Read the owner's own code: the repositories the instance lists, read-only.

Each repository is a bare clone under GATE_CODE_DIR (default ~/blatbot/code), made with
the GitHub credentials the server already has. Every call fetches first (at most once a
minute per repository), then reads the default branch straight from git: no working tree,
nothing is ever written to the repository, and no path can leave it (git is asked for
`<branch>:<path>`, never the file system).

Tools (in-process, `mcp__host__code_*`):
    code_list    repositories, or the files under a folder of one
    code_search  lines matching a text (git grep), with file and line number
    code_read    one file, a range of lines at a time
    code_log     recent commits, optionally for one path
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME, private  # noqa: F401
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Which repositories, and how the tools name them, are the instance's own settings.
DEFAULT_REPOS = private("coderead", "repos", "")
_REPO_PREFIX = private("coderead", "repo_prefix", "")
_REPOS_ALL = private("coderead", "repos_all", "the configured repositories")
_REPOS_LISTED = private("coderead", "repos_listed", "the configured repositories")
_REPO_ONE = private("coderead", "repo_one", "a configured repository")
FETCH_EVERY_S = 60
TIMEOUT_S = 120
MAX_OUT = 24000

TOOLS = ["mcp__host__code_list", "mcp__host__code_search", "mcp__host__code_read", "mcp__host__code_log"]

_locks: Dict[str, threading.Lock] = {}
_fetched: Dict[str, float] = {}
_guard = threading.Lock()


def code_dir() -> Path:
    return Path(os.getenv("GATE_CODE_DIR") or (Path.home() / "blatbot" / "code"))


def repos() -> Dict[str, str]:
    """short name -> owner/name, from GATE_CODE_REPOS (comma separated owner/name)."""
    out: Dict[str, str] = {}
    for item in (os.getenv("GATE_CODE_REPOS") or DEFAULT_REPOS).split(","):
        full = item.strip().strip("/")
        if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full):
            out[full.split("/", 1)[1]] = full
    return out


def _git(args: List[str], cwd: Optional[Path] = None, timeout: int = TIMEOUT_S) -> Tuple[int, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"}
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, capture_output=True,
                           text=True, timeout=timeout, env=env, errors="replace")
        return p.returncode, (p.stdout or "") + (("\n" + p.stderr) if p.returncode and p.stderr else "")
    except subprocess.TimeoutExpired:
        return 124, "git timed out"
    except FileNotFoundError:
        return 127, "git is not installed"


def _resolve(name: Any) -> Optional[str]:
    """A repository the caller named (its short name, the full name, or owner/name)."""
    known = repos()
    n = str(name or "").strip().lower().strip("/")
    if not n:
        return None
    n = n.split("/")[-1]
    for short in known:
        if n == short.lower():
            return short
    for short in known:
        if short.lower().endswith("-" + n) or (_REPO_PREFIX and short.lower() == _REPO_PREFIX + n):
            return short
    hits = [s for s in known if n in s.lower()]
    return hits[0] if len(hits) == 1 else None


def ensure(short: str, *, force: bool = False) -> Tuple[Optional[Path], str]:
    """The bare clone for a repository, fetched within the last minute. (path, "") or (None, why)."""
    full = repos().get(short)
    if not full:
        return None, f"{short} is not one of the repositories here."
    with _guard:
        lock = _locks.setdefault(short, threading.Lock())
    with lock:
        path = code_dir() / f"{short}.git"
        url = f"https://github.com/{full}.git"
        if not (path / "HEAD").exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            rc, out = _git(["clone", "--bare", "--quiet", url, str(path)], timeout=600)
            if rc:
                logger.warning("[code] clone of %s failed: %s", full, out.strip()[:300])
                return None, f"{short} could not be fetched from GitHub."
            _git(["config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*"], cwd=path)
            _fetched[short] = time.time()
            return path, ""
        if force or time.time() - _fetched.get(short, 0) >= FETCH_EVERY_S:
            rc, out = _git(["fetch", "--quiet", "--prune", "origin", "+refs/heads/*:refs/heads/*"], cwd=path)
            if rc:
                logger.warning("[code] fetch of %s failed: %s", full, out.strip()[:300])
                if not _fetched.get(short):
                    # Still readable, but say it may be behind.
                    return path, "stale"
            else:
                _fetched[short] = time.time()
        return path, ""


def _branch(path: Path, ref: Any) -> str:
    want = str(ref or "").strip()
    if want and re.fullmatch(r"[A-Za-z0-9_./-]+", want) and ".." not in want:
        rc, _ = _git(["rev-parse", "--verify", "--quiet", want], cwd=path)
        if rc == 0:
            return want
    rc, out = _git(["symbolic-ref", "--short", "HEAD"], cwd=path)
    return out.strip() if rc == 0 and out.strip() else "main"


def _clean_path(p: Any) -> str:
    s = str(p or "").strip().replace("\\", "/").lstrip("/")
    parts = [x for x in s.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        return "\0"
    return "/".join(parts)


def _cap(text: str) -> str:
    return text if len(text) <= MAX_OUT else text[:MAX_OUT] + "\n... (cut; narrow the path or the query)"


def _stale_note(why: str) -> str:
    return "\n(GitHub could not be reached just now; this is the last fetched copy.)" if why == "stale" else ""


def code_list(args: Dict[str, Any]) -> str:
    short = _resolve(args.get("repo"))
    if not args.get("repo"):
        return "Repositories: " + ", ".join(sorted(repos())) + ". Give repo and an optional path to list files."
    if not short:
        return f"No repository called {args.get('repo')!r}. Repositories: " + ", ".join(sorted(repos()))
    path, why = ensure(short)
    if path is None:
        return why
    branch = _branch(path, args.get("branch"))
    sub = _clean_path(args.get("path"))
    if sub == "\0":
        return "That path leaves the repository."
    rc, out = _git(["ls-tree", "-r", "--name-only", branch] + (["--", sub] if sub else []), cwd=path)
    if rc:
        return f"Could not list {short}: {out.strip()[:200]}"
    files = [f for f in out.splitlines() if f]
    if not files:
        return f"Nothing under {sub or '/'} in {short} ({branch})."
    skip = ("node_modules/", "dist/", "build/", ".next/", "vendor/")
    files = [f for f in files if not any(s in f for s in skip)]
    head = f"{short} ({branch}), {len(files)} files" + (f" under {sub}" if sub else "") + ":\n"
    return _cap(head + "\n".join(files[:1500])) + _stale_note(why)


def code_search(args: Dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "Give a query: the text to look for."
    names = [_resolve(args.get("repo"))] if args.get("repo") else sorted(repos())
    if args.get("repo") and not names[0]:
        return f"No repository called {args.get('repo')!r}. Repositories: " + ", ".join(sorted(repos()))
    sub = _clean_path(args.get("path"))
    if sub == "\0":
        return "That path leaves the repository."
    flags = ["grep", "-n", "-I", "--full-name", "--max-count", "20"]
    if not args.get("case_sensitive"):
        flags.append("-i")
    flags += ["-E" if args.get("regex") else "-F", "-e", query]
    lines: List[str] = []
    notes = ""
    for short in names:
        path, why = ensure(short)
        if path is None:
            notes += f"\n{why}"
            continue
        notes += _stale_note(why)
        branch = _branch(path, args.get("branch"))
        rc, out = _git(flags + [branch, "--"] + ([sub] if sub else ["."]), cwd=path)
        if rc not in (0, 1):
            notes += f"\nCould not search {short}: {out.strip()[:200]}"
            continue
        for ln in out.splitlines():
            ln = ln[len(branch) + 1:] if ln.startswith(branch + ":") else ln
            if "node_modules/" in ln or ln.split(":", 1)[0].endswith((".lock", "package-lock.json")):
                continue
            lines.append(f"{short}/{ln[:400]}")
            if len(lines) >= 300:
                break
    if not lines:
        return f"No matches for {query!r}." + notes
    return _cap(f"{len(lines)} matching lines (repo/file:line:text):\n" + "\n".join(lines)) + notes


def code_read(args: Dict[str, Any]) -> str:
    short = _resolve(args.get("repo"))
    if not short:
        return "Give repo (one of: " + ", ".join(sorted(repos())) + ") and path."
    sub = _clean_path(args.get("path"))
    if not sub or sub == "\0":
        return "Give the file's path inside the repository, as code_list or code_search printed it."
    path, why = ensure(short)
    if path is None:
        return why
    branch = _branch(path, args.get("branch"))
    rc, out = _git(["show", f"{branch}:{sub}"], cwd=path)
    if rc:
        return f"No file {sub} in {short} ({branch})."
    lines = out.splitlines()
    try:
        start = max(1, int(args.get("start_line") or 1))
    except (TypeError, ValueError):
        start = 1
    try:
        count = max(1, min(800, int(args.get("lines") or 400)))
    except (TypeError, ValueError):
        count = 400
    chunk = lines[start - 1:start - 1 + count]
    body = "\n".join(f"{start + i:>5}  {ln[:500]}" for i, ln in enumerate(chunk))
    more = (f"\n... {len(lines) - (start - 1 + len(chunk))} more lines; read on with start_line="
            f"{start + len(chunk)}") if start - 1 + len(chunk) < len(lines) else ""
    return _cap(f"{short}/{sub} ({branch}), lines {start}-{start + len(chunk) - 1} of {len(lines)}:\n{body}{more}") \
        + _stale_note(why)


def code_log(args: Dict[str, Any]) -> str:
    short = _resolve(args.get("repo"))
    if not short:
        return "Give repo (one of: " + ", ".join(sorted(repos())) + ")."
    sub = _clean_path(args.get("path"))
    if sub == "\0":
        return "That path leaves the repository."
    path, why = ensure(short)
    if path is None:
        return why
    branch = _branch(path, args.get("branch"))
    try:
        n = max(1, min(60, int(args.get("count") or 20)))
    except (TypeError, ValueError):
        n = 20
    rc, out = _git(["log", f"-n{n}", "--date=short", "--format=%h %ad %an: %s", branch]
                   + (["--stat=120", "--", sub] if sub and args.get("stat") else (["--", sub] if sub else [])), cwd=path)
    if rc:
        return f"Could not read the history of {short}: {out.strip()[:200]}"
    return _cap(f"{short} ({branch}) recent commits" + (f" touching {sub}" if sub else "") + ":\n" + out.strip()) \
        + _stale_note(why)


_REPO_PROP = {"type": "string", "description": private("coderead", "repo_hint", "the repository's short name")}
_BRANCH_PROP = {"type": "string", "description": "a branch; omit for the default branch"}

LIST_DESCRIPTION = (f"LIST {_OWNER_FIRST.upper()}'S CODE: {_REPOS_LISTED}, "
                    "or every file under a folder of one. Always the latest on GitHub. Read-only.")
LIST_SCHEMA = {"type": "object", "properties": {
    "repo": _REPO_PROP, "path": {"type": "string", "description": "a folder inside the repository; omit for all"},
    "branch": _BRANCH_PROP}}
SEARCH_DESCRIPTION = (f"SEARCH {_OWNER_FIRST.upper()}'S CODE ({_REPOS_ALL}) for lines containing a text: a component, a "
                      "function, a class name, an error message. Gives repo/file:line:text. Omit repo for all of "
                      "them. Read-only.")
SEARCH_SCHEMA = {"type": "object", "required": ["query"], "properties": {
    "query": {"type": "string", "description": "the text to find (plain text unless regex is true)"},
    "repo": _REPO_PROP, "path": {"type": "string", "description": "limit to a folder or file"},
    "regex": {"type": "boolean"}, "case_sensitive": {"type": "boolean"}, "branch": _BRANCH_PROP}}
READ_DESCRIPTION = (f"READ ONE FILE OF {_OWNER_FIRST.upper()}'S CODE ({_REPO_ONE}) by the path code_list or code_search "
                    "printed, a range of lines at a time, with line numbers. Read-only.")
READ_SCHEMA = {"type": "object", "required": ["repo", "path"], "properties": {
    "repo": _REPO_PROP, "path": {"type": "string", "description": "the file's path inside the repository"},
    "start_line": {"type": "integer", "description": "first line to read (default 1)"},
    "lines": {"type": "integer", "description": "how many lines (default 400, at most 800)"},
    "branch": _BRANCH_PROP}}
LOG_DESCRIPTION = (f"RECENT COMMITS IN {_OWNER_FIRST.upper()}'S CODE ({_REPO_ONE}), optionally only those touching one path: "
                   "who changed what, when. Read-only.")
LOG_SCHEMA = {"type": "object", "required": ["repo"], "properties": {
    "repo": _REPO_PROP, "path": {"type": "string", "description": "only commits touching this file or folder"},
    "count": {"type": "integer", "description": "how many (default 20, at most 60)"},
    "stat": {"type": "boolean", "description": "with path: also list the files each commit changed"},
    "branch": _BRANCH_PROP}}

SPECS = {
    "mcp__host__code_list": (LIST_DESCRIPTION, LIST_SCHEMA, code_list),
    "mcp__host__code_search": (SEARCH_DESCRIPTION, SEARCH_SCHEMA, code_search),
    "mcp__host__code_read": (READ_DESCRIPTION, READ_SCHEMA, code_read),
    "mcp__host__code_log": (LOG_DESCRIPTION, LOG_SCHEMA, code_log),
}
