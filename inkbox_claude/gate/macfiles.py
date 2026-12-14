"""Read the owner's Mac files for Blatbot: list a folder, find files by name or content, read one.

The owner, 2026-12-07: Blatbot reads his Mac's files when asked.

How it gets there. The server never reaches into the Mac. The Mac already keeps one ssh connection open to
the server for ccsend.py (deploy/mac/install_ccsend.sh, a launchd KeepAlive job). A file request rides that same
link: the gateway queues {"kind": "files", ...}, ccsend's serve hands it down, the Mac's client runs handle()
here and sends back one result. Nothing is pushed from the Mac on its own and nothing is kept on the server
beyond the one result the run that asked reads.

What it never does: write, move or delete anything (there is no such operation); read outside the home folder;
read secrets (ssh keys, cloud credentials, .env files, keychains, browser and mail stores, token files); read
anything that may hold patient data. PHI never enters Blatbot (see the blatbot-add rules): every medical practice,
dermatology, billing, RCM, AdvancedMD, Availity, fax and patient folder or file is refused by name, and
~/.local/share/blatbot-ccsend/deny.txt can add more (one name or path per line).

Stdlib only, so the same file runs inside the gateway (request()) and on the Mac (handle()).
"""

from __future__ import annotations
from inkbox_claude.instance import private as _private  # noqa: F401

import json
import os
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

LIST_MAX = 200
FIND_MAX = 50
READ_MAX_CHARS = 40_000
READ_MAX_BYTES = 25 * 1024 * 1024
WAIT_S = 60

# Never opened, anywhere under home: every hidden folder or file directly in home (~/.ssh, ~/.aws,
# ~/.config with its tokens, ~/.claude and other agents' transcripts, ...) and all of ~/Library (keychains,
# mail, messages, browser profiles, app data). Deeper hidden files in a project (.github/) are fine, except
# the secret ones below.
_DENY_PARTS = {
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store", ".gcloud",
    ".credentials.json", ".netrc", ".pgpass", ".npmrc", ".pypirc", ".git-credentials", "telegram-user",
}
# File names that are secrets wherever they sit.
_SECRET_NAME = re.compile(
    r"^(\.env(\..*)?|.*\.(pem|key|p12|pfx|keychain|keychain-db|kdbx|ovpn)|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|"
    r".*credentials?.*|.*secrets?.*|.*tokens?(\.json|\.txt)?|.*api[-_]?keys?.*|.*\.session|known_hosts)$", re.I)
# Anything that may hold patient data. Matched against every part of the path, folders and file name.
# The generic words stay here; the owner's own practices and their systems are added from the private file
# (private/macfiles.yaml phi_words, the full ordered list). The refusal uses both, so it holds either way.
_PHI_GENERIC = [
    r"derm", r"rcm", r"advancedmd", r"availity", r"billing", r"\bfax", r"fax[-_ ]", r"patient",
    r"\bphi\b", r"hipaa", r"\beob\b", r"remit", r"\bera\b", r"claims?\b", r"insurance", r"eligibility",
    r"prior[-_ ]?auth", r"\bsrt\b", r"srt[-_]", r"medical", r"clinic", r"\bmrn\b", r"chart[-_ ]?notes?", r"superbill",
    r"cpt[-_ ]?code", r"icd[-_ ]?10", r"payer"]
_PHI_PRIVATE = [str(w) for w in (_private("macfiles", "phi_words", []) or [])]
_PHI = re.compile("|".join(_PHI_PRIVATE + [w for w in _PHI_GENERIC if w not in _PHI_PRIVATE]), re.I)

_TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".html", ".htm", ".css", ".scss", ".sh", ".zsh",
    ".bash", ".sql", ".xml", ".log", ".rb", ".go", ".rs", ".java", ".kt", ".swift", ".c", ".h", ".cpp", ".hpp",
    ".cs", ".php", ".r", ".tex", ".bib", ".srt", ".vtt", ".svg", ".gitignore", ".conf", ".plist",
}
# Build and package folders: never what he means by "my files", and they swamp a search.
_NOISE = {"node_modules", ".venv", "venv", "env", "site-packages", "dist-packages", ".git", "__pycache__", ".next",
          ".nuxt", "dist", "build", ".cache", ".npm", ".pnpm-store", "pods", ".tox", "target", ".gradle",
          ".terraform", "bower_components", ".mypy_cache", ".pytest_cache", "coverage", ".turbo", ".vercel"}


def _noise(path: str) -> bool:
    return any(part.lower() in _NOISE for part in path.split("/"))


_TEXTUTIL_EXT = {".doc", ".rtf", ".rtfd", ".odt", ".wordml", ".webarchive"}


def _home() -> Path:
    return Path(os.path.expanduser("~")).resolve()


def _extra_denies() -> List[str]:
    f = _home() / ".local" / "share" / "blatbot-ccsend" / "deny.txt"
    try:
        return [ln.strip().lower() for ln in f.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    except OSError:
        return []


def refused(path: Path) -> str:
    """Why this path is never opened, or "" when it may be. Every part of the path is checked."""
    home = _home()
    try:
        rel = path.resolve().relative_to(home)
    except ValueError:
        return "it is outside your home folder"
    rel_s = str(rel).lower()
    parts = [p.lower() for p in rel.parts]
    if parts and parts[0].startswith("."):
        return "it is a hidden settings folder in your home (credentials, tokens and transcripts live there)"
    if parts and parts[0] == "library":
        return "it is the Mac's Library (keychains, mail, messages, browser profiles)"
    if any(p in _DENY_PARTS for p in parts):
        return "it holds passwords or keys"
    if parts and _SECRET_NAME.match(parts[-1]):
        return "it looks like a secret (a key, token or credentials file)"
    if any(_PHI.search(p) for p in parts):
        return "it may hold patient data, which never goes to Blatbot"
    for extra in _extra_denies():
        if extra in parts or rel_s == extra.strip("/") or rel_s.startswith(extra.strip("/") + "/"):
            return "it is on your Mac's do-not-share list"
    return ""


def _resolve(raw: str) -> Tuple[Optional[Path], str]:
    text = str(raw or "").strip() or "~"
    if text.startswith("~"):
        p = Path(os.path.expanduser(text))
    elif text.startswith("/"):
        p = Path(text)
    else:
        p = _home() / text
    try:
        p = p.resolve()
    except OSError:
        pass
    why = refused(p)
    if why:
        return None, f"Not opened: {_show(p)}, because {why}."
    return p, ""


def _show(p: Path) -> str:
    try:
        return "~/" + str(p.resolve().relative_to(_home())) if p.resolve() != _home() else "~"
    except ValueError:
        return str(p)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n} B"


def _when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


# ---------------------------------------------------------------------------
# the three operations (run on the Mac)
# ---------------------------------------------------------------------------

def op_list(args: Dict[str, Any]) -> Dict[str, Any]:
    p, why = _resolve(args.get("path") or "~")
    if p is None:
        return {"ok": False, "reason": why}
    if not p.exists():
        return {"ok": False, "reason": f"{_show(p)} does not exist."}
    if not p.is_dir():
        st = p.stat()
        return {"ok": True, "text": f"{_show(p)} is a file, {_size(st.st_size)}, modified {_when(st.st_mtime)}."}
    hidden = bool(args.get("show_hidden"))
    rows: List[Tuple[int, str, float, str]] = []
    held = 0
    try:
        entries = list(os.scandir(p))
    except PermissionError:
        return {"ok": False, "reason": f"macOS did not let the Mac link open {_show(p)} (Files and Folders or Full Disk Access is off for it)."}
    for e in entries:
        if e.name.startswith(".") and not hidden:
            continue
        if refused(Path(e.path)):
            held += 1
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        if e.is_dir():
            rows.append((0, e.name.lower(), st.st_mtime, f"{e.name}/  folder, modified {_when(st.st_mtime)}"))
        else:
            rows.append((1, e.name.lower(), st.st_mtime, f"{e.name}  {_size(st.st_size)}, modified {_when(st.st_mtime)}"))
    if str(args.get("sort") or "name") == "recent":
        rows.sort(key=lambda r: r[2], reverse=True)
    else:
        rows.sort(key=lambda r: (r[0], r[1]))
    shown = rows[:LIST_MAX]
    lines = [f"{_show(p)}: {len(rows)} item(s)" + (f", first {LIST_MAX} shown" if len(rows) > LIST_MAX else "")]
    lines += [r[3] for r in shown]
    if held:
        lines.append(f"({held} item(s) not listed: secrets or possible patient data.)")
    return {"ok": True, "text": "\n".join(lines)}


def op_find(args: Dict[str, Any]) -> Dict[str, Any]:
    query = " ".join(str(args.get("query") or "").split())
    if not query:
        return {"ok": False, "reason": "Say what to look for."}
    root, why = _resolve(args.get("path") or "~")
    if root is None:
        return {"ok": False, "reason": why}
    by = str(args.get("by") or "name")
    found: List[Path] = []
    if shutil.which("mdfind"):
        cmd = ["mdfind", "-onlyin", str(root)] + (["-name", query] if by == "name" else [query])
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=25).stdout
            found = [Path(x) for x in out.splitlines() if x.strip()]
        except (OSError, subprocess.TimeoutExpired):
            found = []
    if not found and by == "name":
        # Spotlight off or not indexed there: walk, shallow and bounded.
        want = query.lower()
        stop_at = time.time() + 15
        for dirpath, dirnames, filenames in os.walk(root):
            if time.time() > stop_at:
                break
            if refused(Path(dirpath)):
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in _NOISE and d != "Library"]
            for name in dirnames + filenames:
                if want in name.lower():
                    found.append(Path(dirpath) / name)
            if len(found) > FIND_MAX * 4:
                break
    kept: List[Tuple[float, str]] = []
    held = 0
    home_s = str(_home()) + "/"
    found = [f for f in found if not _noise(str(f)) and not str(f).startswith(home_s + "Library/")
             and not str(f)[len(home_s):].startswith(".")]
    for f in found[:5000]:
        if refused(f):
            held += 1
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        kind = "folder" if f.is_dir() else _size(st.st_size)
        kept.append((st.st_mtime, f"{_show(f)}  {kind}, modified {_when(st.st_mtime)}"))
    kept.sort(reverse=True)
    capped = len(found) > 5000
    lines = [f"{'more than ' if capped else ''}{len(kept)} match(es) for “{query}” in {_show(root)}" + (" (by content)" if by == "content" else "")
             + (f", newest {FIND_MAX} shown" if len(kept) > FIND_MAX else "")]
    lines += [k[1] for k in kept[:FIND_MAX]]
    if held:
        lines.append(f"({held} match(es) not shown: secrets or possible patient data.)")
    return {"ok": True, "text": "\n".join(lines)}


def _zip_text(path: Path) -> str:
    """Text of a .docx, .pptx or .xlsx: the words in its XML parts, in order."""
    out: List[str] = []
    with zipfile.ZipFile(path) as z:
        names = sorted(z.namelist())
        if path.suffix.lower() == ".docx":
            parts = [n for n in names if n.startswith("word/") and n.endswith(".xml")
                     and ("document" in n or "header" in n or "footer" in n)]
        elif path.suffix.lower() == ".pptx":
            parts = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                           key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
        else:
            parts = [n for n in names if n == "xl/sharedStrings.xml" or re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
        for n in parts:
            xml = z.read(n).decode("utf-8", "replace")
            xml = re.sub(r"</(w:p|a:p|row|si)>", "\n", xml)
            xml = re.sub(r"<(w:tab|c )[^>]*/?>", "\t", xml)
            text = re.sub(r"<[^>]+>", "", xml)
            if path.suffix.lower() == ".pptx":
                out.append(f"--- slide {len(out) + 1} ---")
            out.append(text)
    return "\n".join(out)


def _text_of(path: Path) -> Tuple[str, str]:
    """(text, how) for a file, or ("", why not)."""
    ext = path.suffix.lower()
    if ext in _TEXT_EXT or path.name.lower() in ("makefile", "dockerfile", "readme", "license"):
        return path.read_text("utf-8", "replace"), "text"
    if ext == ".pdf":
        tool = shutil.which("pdftotext") or ("/opt/homebrew/bin/pdftotext" if Path("/opt/homebrew/bin/pdftotext").exists() else "")
        if not tool:
            return "", "it is a PDF and pdftotext is not installed on the Mac"
        r = subprocess.run([tool, "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
        return r.stdout, "pdf"
    if ext in (".docx", ".pptx", ".xlsx"):
        return _zip_text(path), ext[1:]
    if ext in _TEXTUTIL_EXT or ext == ".pages":
        r = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout, ext[1:]
        return "", f"it is a {ext[1:]} file macOS could not turn into text"
    head = path.open("rb").read(4096)
    if b"\x00" not in head:
        return path.read_text("utf-8", "replace"), "text"
    return "", f"it is a binary file ({ext[1:] or 'no extension'}), not text"


def op_read(args: Dict[str, Any]) -> Dict[str, Any]:
    p, why = _resolve(args.get("path") or "")
    if p is None:
        return {"ok": False, "reason": why}
    if not p.exists():
        return {"ok": False, "reason": f"{_show(p)} does not exist."}
    if p.is_dir():
        return op_list({"path": str(p)})
    st = p.stat()
    if st.st_size > READ_MAX_BYTES:
        return {"ok": False, "reason": f"{_show(p)} is {_size(st.st_size)}, too large to read whole."}
    try:
        text, how = _text_of(p)
    except PermissionError:
        return {"ok": False, "reason": f"macOS did not let the Mac link open {_show(p)} (Files and Folders or Full Disk Access is off for it)."}
    except (OSError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        return {"ok": False, "reason": f"Could not read {_show(p)} ({exc})."}
    if not text and how not in ("text", "pdf", "docx", "pptx", "xlsx"):
        return {"ok": False, "reason": f"{_show(p)} has no readable text: {how}."}
    offset = max(0, int(args.get("offset") or 0))
    chunk = text[offset:offset + READ_MAX_CHARS]
    more = len(text) > offset + len(chunk)
    head = (f"{_show(p)}  {_size(st.st_size)}, modified {_when(st.st_mtime)}, {len(text)} characters"
            + (f"; showing {offset}-{offset + len(chunk)}, call again with offset={offset + len(chunk)} for more" if more or offset else ""))
    return {"ok": True, "text": head + "\n\n" + (chunk if chunk.strip() else "(no text in it)")}


OPS = {"list": op_list, "find": op_find, "read": op_read}


def handle(req: Dict[str, Any]) -> Dict[str, Any]:
    """The Mac's answer to one request: {"ok", "reason"} plus "text" when it worked."""
    op = OPS.get(str(req.get("op") or ""))
    if op is None:
        return {"ok": False, "reason": f"Unknown file operation {req.get('op')!r}."}
    try:
        res = op(dict(req.get("args") or {}))
    except Exception as exc:   # report, never swallow
        res = {"ok": False, "reason": f"The Mac could not do that ({exc})."}
    res.setdefault("reason", "")
    return res


# ---------------------------------------------------------------------------
# the gateway's side (the server): queue one request on the Mac link, wait for its answer
# ---------------------------------------------------------------------------

def request(op: str, args: Dict[str, Any], wait_s: float = WAIT_S, *, kind: str = "files",
            extra: Optional[Dict[str, Any]] = None, offline: str = "") -> Dict[str, Any]:
    """One request on the Mac link (files here; Messages in macmessages.py) and its one answer."""
    from . import ccsend
    if not ccsend.mac_connected():
        return {"ok": False, "reason": offline or "The Mac is not connected right now (asleep, offline or its link is not running), so its files cannot be read."}
    rid = uuid.uuid4().hex
    pending = ccsend._qdir("pending") / f"{rid}.json"
    ccsend._write_json(pending, {**(extra or {}), "id": rid, "kind": kind, "op": op, "args": args})
    result = ccsend._qdir("results") / f"{rid}.json"
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if result.exists():
            try:
                data = json.loads(result.read_text())
                result.unlink()
                return data
            except (OSError, ValueError):
                pass
        time.sleep(0.2)
    try:
        pending.unlink()
        return {"ok": False, "reason": "The Mac did not answer in time."}
    except OSError:
        return {"ok": False, "reason": "The Mac took the request but did not answer in time."}


def report(args: Dict[str, Any]) -> str:
    """What the tool returns to the run: the Mac's text, or plainly why not."""
    args = dict(args or {})
    op = str(args.pop("action", "") or args.pop("op", "") or "").strip().lower()
    if op not in OPS:
        op = "read" if args.get("path") and not args.get("query") and "." in Path(str(args["path"])).name else (
            "find" if args.get("query") else "list")
    res = request(op, args)
    if res.get("ok"):
        return str(res.get("text") or "")
    return str(res.get("reason") or "The Mac could not do that.")
