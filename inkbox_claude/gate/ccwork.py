"""Change something a Claude Code session made, from one bare text of the owner's, and send him the result.

The owner's rule (2026-12-08): Blatbot iterates on what a session made and sends it back, and he texts only the
change (a short edit instruction); Blatbot works out the rest.

The round trip, one request:
  1. Which file. Every Claude Code transcript of the last two weeks is read for the files its session wrote or
     named (Write and Edit calls, paths in its commands, their output and its replies) that still exist, plus
     Spotlight's recently changed documents. His words are matched against the file names, their folders and
     the session titles. One clear match is used; a tie comes back as a short list for one question to him.
  2. Which session. The one that made or last touched that file. A live one gets the instruction passed in
     (ccsend's relay); a closed one is continued headlessly on its own machine with its own context
     (`claude --resume <id> -p ...` in its folder, in its own permission mode). A file no session touched gets
     a new headless session in the file's folder. Every pass-in is logged in sends.jsonl like other sends.
  3. Waiting. Nothing holds a run open: a small watcher in the gateway reads the session's new turns every
     few seconds (op "turns") until it has answered and gone idle, or an hour has passed. Watches are kept in
     <state dir>/work/watches.json, so a restart picks them up again.
  4. Back to him. The changed file is fetched to the server (op "fetch": binary, capped, only inside his home,
     the same refusals as mac_files), a deck gets slide previews (LibreOffice to PDF, then PNGs of the slides
     he named or the first ones), and the session's own answer goes to him with the file and previews on the
     channel he asked from, without being asked. Anything else he asked to do with it (email it to the team,
     post it) continues the same request, where every send to someone else is held for his "#N yes".

What never leaves a transcript: anything that looks like a secret (masked), any paragraph that may concern
patient data (withheld), and any session whose folder may hold patient data (refused outright). Logs carry
operations and outcomes only, never words or file contents.

Stdlib only: the same file runs in the gateway and, as ccsend's kind "work", on the Mac.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME
except ImportError:   # standalone on the Mac: the same values from the environment
    _OWNER_FIRST = ((os.getenv("OWNER_FIRST_NAME") or "").strip()
                    or ((os.getenv("OWNER_NAME") or "").split() or ["the owner"])[0])
    _SERVER_NAME = (os.getenv("SERVER_NAME") or "").strip() or "the server"

try:
    from . import ccsessions, macfiles
except ImportError:   # on the Mac, next to ccsend.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ccsessions  # type: ignore[no-redef]
    import macfiles  # type: ignore[no-redef]

LOOK_BACK_DAYS = 14
MAX_TRANSCRIPTS = 400
FETCH_MAX_BYTES = 20 * 1024 * 1024
ANSWER_CHARS = 6000
TURNS_CHARS = 16000
WAIT_LIMIT_S = 60 * 60
POLL_S = 15
PREVIEW_MAX = 3

# What counts as a thing a session made for him (not code).
DOC_EXT = {".pptx", ".ppt", ".key", ".pdf", ".docx", ".doc", ".pages", ".xlsx", ".xls", ".numbers", ".csv",
           ".md", ".html", ".png", ".jpg", ".jpeg", ".svg", ".txt", ".rtf", ".mp4", ".mov", ".gif"}
_EXT_ALT = "|".join(sorted((e[1:] for e in DOC_EXT), key=len, reverse=True))
# A path in a command, its output or a reply: under ~ or a home folder, quoted (spaces allowed) or bare.
_QUOTED_PATH = re.compile(r"""["'`]((?:~|/Users/|/home/)[^"'`\n]{1,300}?\.(?:%s))["'`]""" % _EXT_ALT, re.I)
_BARE_PATH = re.compile(r"""(?<![\w/])((?:~|/Users/|/home/)[^\s"'`<>|;,()\[\]{}]{1,300}?\.(?:%s))(?![\w])""" % _EXT_ALT, re.I)
_BARE_NAME = re.compile(r"""(?<![\w/.~-])([A-Za-z0-9][\w.\-/]{0,200}\.(?:pptx|key|docx|xlsx|pdf))(?![\w])""", re.I)
_QUOTED_REL = re.compile(r"""["'`]([A-Za-z0-9][^"'`\n]{0,200}?\.(?:pptx|key|docx|xlsx|pdf))["'`]""", re.I)
_WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
_WITHHELD = "[withheld: may concern patient data]"
# Writing a file and building it with a command are both making it; only naming it ranks lower.
_RANK = {"wrote": 2, "made": 2, "named": 1}
_SLIDE_RE = re.compile(r"\bslides?\s+(\d{1,3})(?:\s*(?:,|and|&|-|to)\s*(\d{1,3}))?", re.I)


def enabled() -> bool:
    """Blatbot only: on with his Claude sessions and Mac files (off for the other instance); MAC_WORK_ENABLED=0 turns it off."""
    return ccsessions.enabled() and str(os.environ.get("MAC_WORK_ENABLED", "1")).strip().lower() not in ("0", "false", "no", "off")


def _home() -> Path:
    return Path(os.path.expanduser("~")).resolve()


def _show(p: str) -> str:
    home = str(_home())
    return "~" + p[len(home):] if p.startswith(home + "/") else p


def _ts(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scrub(text: str) -> str:
    """Secrets masked, and any paragraph that may concern patient data withheld."""
    out = []
    for para in re.split(r"\n\s*\n", text or ""):
        out.append(_WITHHELD if macfiles._PHI.search(para) else ccsessions._SECRETS.sub("[masked]", para))
    return "\n\n".join(p for p in out if p.strip())


def _session_refused(cwd: str) -> str:
    if not cwd:
        return ""
    why = macfiles.refused(Path(cwd))
    # A session working in his home folder itself, or a hidden folder (~/.claude worktrees), is still his work;
    # only patient data and do-not-share folders refuse the session.
    return why if ("patient" in why or "do-not-share" in why) else ""


def _expand(raw: str, cwd: str) -> Optional[Path]:
    raw = raw.strip().strip(".,;:")
    if not raw:
        return None
    if raw.startswith("~"):
        return Path(os.path.expanduser(raw))
    if raw.startswith("/"):
        return Path(raw)
    return Path(cwd) / raw if cwd else None


def _paths_in(text: str, cwd: str) -> List[Path]:
    found: List[Path] = []
    for rx in (_QUOTED_PATH, _BARE_PATH):
        for m in rx.finditer(text or ""):
            p = _expand(m.group(1), cwd)
            if p is not None:
                found.append(p)
    if cwd:
        for m in list(_QUOTED_REL.finditer(text or "")) + list(_BARE_NAME.finditer(text or "")):
            p = _expand(m.group(1), cwd)
            if p is not None:
                found.append(p)
    return found


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or b.get("content") or "") if isinstance(b, dict) else str(b) for b in content)
    return ""


def _entry_paths(d: Dict[str, Any], cwd: str) -> List[Tuple[Path, str]]:
    """(path, how) for every file this transcript entry wrote or named."""
    out: List[Tuple[Path, str]] = []
    content = (d.get("message") or {}).get("content")
    if isinstance(content, str):
        return [(p, "named") for p in _paths_in(content, cwd)]
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "tool_use":
            inp = b.get("input") or {}
            key = _WRITE_TOOLS.get(str(b.get("name") or ""))
            if str(b.get("name") or "") in ("Read", "Glob", "Grep", "LS"):
                vals = [str(v) for v in inp.values() if isinstance(v, str)]
                out += [(p, "named") for p in _paths_in("\n".join(vals), cwd)]
            elif key and inp.get(key):
                p = _expand(str(inp[key]), cwd)
                if p is not None:
                    out.append((p, "wrote"))
            else:
                vals = [str(v) for v in inp.values() if isinstance(v, (str, int, float))]
                out += [(p, "made") for p in _paths_in("\n".join(vals), cwd)]
        elif t == "tool_result":
            out += [(p, "made") for p in _paths_in(_content_text(b.get("content")), cwd)]
        elif t == "text":
            out += [(p, "named") for p in _paths_in(str(b.get("text") or ""), cwd)]
    return out


def _doc(p: Path) -> bool:
    return p.suffix.lower() in DOC_EXT


# ---------------------------------------------------------------------------
# operations, run where the sessions live (the Mac over the link, or the server itself)
# ---------------------------------------------------------------------------

def op_outputs(args: Dict[str, Any]) -> Dict[str, Any]:
    """Files his sessions made or touched recently, newest first, each with the session that last touched it."""
    days = min(max(float(args.get("days") or LOOK_BACK_DAYS), 0.5), 60.0)
    since = time.time() - days * 86400
    reg = ccsessions._registry()
    transcripts = []
    for path in (ccsessions._claude_dir() / "projects").glob("*/*.jsonl"):
        try:
            mt = path.stat().st_mtime
        except OSError:
            continue
        if mt >= since:
            transcripts.append((mt, path))
    transcripts.sort(reverse=True)
    files: Dict[str, Dict[str, Any]] = {}
    held = 0
    cache = _load_cache()
    keep: Dict[str, Any] = {}
    for mt, path in transcripts[:MAX_TRANSCRIPTS]:
        sid = path.stem
        c = _scan(path, cache.get(str(path)))
        keep[str(path)] = c
        cwd, title, entry = c["cwd"], c["title"], c["entry"]
        rows = [(Path(p), how, at) for p, (how, at) in c["rows"].items()]
        if entry in ("sdk-py", "sdk-ts"):   # the assistant's own automated runs never count as his sessions
            continue
        if _session_refused(cwd):
            held += 1
            continue
        live = reg.get(sid) or {}
        for p, how, at in rows:
            try:
                rp = p.resolve()
                st = rp.stat()
            except OSError:
                continue
            if not rp.is_file() or macfiles.refused(rp) or "/node_modules/" in str(rp):
                continue
            key = str(rp)
            rank = _RANK[how]
            cur = files.get(key)
            if cur is None or (rank, at) > (cur["_rank"], cur["touched_at"]):
                files[key] = {"path": key, "show": _show(key), "name": rp.name, "ext": rp.suffix.lower(),
                              "size": st.st_size, "mtime": st.st_mtime, "touched_at": at, "how": how, "_rank": rank,
                              "session_id": sid, "session_cwd": cwd, "session_title": title,
                              "live": bool(live), "messaging": bool(live.get("messagingSocketPath"))}
    _save_cache(keep)
    # Documents changed recently that no session named: Spotlight, newest first (Mac only).
    if shutil.which("mdfind") and args.get("spotlight", True):
        q = ("kMDItemFSContentChangeDate >= $time.today(-%d) && (%s)" % (int(days), " || ".join(
            f'kMDItemFSName == "*{e}"c' for e in (".pptx", ".key", ".docx", ".xlsx", ".pdf"))))
        try:
            out = subprocess.run(["mdfind", "-onlyin", str(_home()), q], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        home = str(_home()) + "/"
        for line in out.splitlines()[:2000]:
            p = Path(line.strip())
            rel = str(p)[len(home):]
            if not str(p).startswith(home) or rel.startswith((".", "Library/")) or macfiles._noise(str(p)):
                continue
            if str(p) in files or macfiles.refused(p):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            files[str(p)] = {"path": str(p), "show": _show(str(p)), "name": p.name, "ext": p.suffix.lower(),
                             "size": st.st_size, "mtime": st.st_mtime, "touched_at": st.st_mtime, "how": "spotlight",
                             "_rank": 0, "session_id": "", "session_cwd": "", "session_title": "", "live": False,
                             "messaging": False}
    newest = sorted(files.values(), key=lambda r: max(r["mtime"], r["touched_at"]), reverse=True)
    rows = ([r for r in newest if r["how"] != "spotlight"][:300] + [r for r in newest if r["how"] == "spotlight"][:200])
    for r in rows:
        r.pop("_rank", None)
    return {"ok": True, "files": rows, "held_sessions": held}


def _cache_file() -> Path:
    d = Path(os.environ.get("CCWORK_JOBS_DIR") or (_home() / ".local/share/blatbot-ccsend/jobs")).parent
    d.mkdir(parents=True, exist_ok=True)
    return d / "outputs-cache.json"


def _load_cache() -> Dict[str, Any]:
    try:
        return json.loads(_cache_file().read_text())
    except (OSError, ValueError):
        return {}


def _save_cache(cache: Dict[str, Any]) -> None:
    """File paths and times only, never words: what each transcript wrote or named, and how far it was read."""
    try:
        tmp = _cache_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(cache))
        os.chmod(tmp, 0o600)
        os.replace(tmp, _cache_file())
    except OSError:
        pass


_DOC_HINTS = (".ppt", ".key", ".pdf", ".doc", ".pages", ".xls", ".numbers", ".csv", ".md", ".html", ".png", ".jpg",
              ".jpeg", ".svg", ".txt", ".rtf", ".mp4", ".mov", ".gif")


def _scan(path: Path, prev: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What one transcript wrote or named, read on from where the last scan stopped (transcripts only grow)."""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    c = prev if prev and prev.get("offset", 0) <= size else None
    c = dict(c) if c else {"offset": 0, "cwd": "", "title": "", "entry": "", "rows": {}}
    rows: Dict[str, Any] = dict(c["rows"])
    if c["offset"] >= size:
        return c
    try:
        with open(path, "rb") as fh:
            fh.seek(c["offset"])
            data = fh.read()
    except OSError:
        return c
    end = data.rfind(b"\n") + 1     # only whole lines; a line still being written is read next time
    for raw in data[:end].decode("utf-8", "replace").splitlines():
        if not c["cwd"] and '"cwd"' in raw:
            m = re.search(r'"cwd":\s*"([^"]+)"', raw)
            c["cwd"] = m.group(1) if m else ""
        if '"aiTitle"' in raw:
            m = re.search(r'"aiTitle":\s*"([^"]{1,200})"', raw)
            c["title"] = m.group(1) if m else c["title"]
        if not c["entry"] and '"entrypoint"' in raw:
            m = re.search(r'"entrypoint":\s*"([^"]+)"', raw)
            c["entry"] = m.group(1) if m else ""
        low = raw.lower()
        if not any(e in low for e in _DOC_HINTS):
            continue
        d = ccsessions._loads(raw)
        if not d or d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
            continue
        at = _ts(d.get("timestamp"))
        for p, how in _entry_paths(d, d.get("cwd") or c["cwd"]):
            if _doc(p):
                key = str(p)
                old = rows.get(key)
                rank = _RANK[how]
                if old is None or (rank, at) > (_RANK[old[0]], old[1]):
                    rows[key] = [how, at]
    c["offset"] += end
    c["rows"] = rows
    return c


def _job_file(sid: str) -> Path:
    d = Path(os.environ.get("CCWORK_JOBS_DIR") or (_home() / ".local/share/blatbot-ccsend/jobs"))
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{sid}.json"


def _job_alive(sid: str) -> bool:
    """Whether a headless continuation is still running. Its final result line in the job's output says it is
    done even while its process lingers unreaped (a zombie still answers kill(pid, 0))."""
    try:
        job = json.loads(_job_file(sid).read_text())
    except (OSError, ValueError):
        return False
    try:
        with open(_job_file(sid).with_suffix(".out"), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 65536))
            if b'"type":"result"' in fh.read():
                return False
    except OSError:
        pass
    return ccsessions._pid_alive(job.get("pid"))


def _transcript(sid: str) -> Optional[Path]:
    for p in (ccsessions._claude_dir() / "projects").glob(f"*/{sid}.jsonl"):
        return p
    return None


def op_turns(args: Dict[str, Any]) -> Dict[str, Any]:
    """The session's turns after `since` (epoch seconds): its answer, the files it touched, and whether it is done."""
    sid = str(args.get("session_id") or "")
    since = float(args.get("since") or 0)
    marker = str(args.get("marker") or "")
    asked = False
    if not re.fullmatch(r"[0-9a-f-]{36}", sid):
        return {"ok": False, "reason": "No such session."}
    path = _transcript(sid)
    live = ccsessions._registry().get(sid) or {}
    job = _job_alive(sid)
    if path is None:
        return {"ok": True, "state": "working" if (live or job) else "missing", "answer": "", "turns": [], "files": [],
                "process_alive": bool(live or job), "last_at": 0, "asked": False}
    cwd = ""
    turns: List[Dict[str, Any]] = []
    touched: Dict[str, str] = {}
    last_at = 0.0
    answer_parts: List[str] = []
    for raw in ccsessions._lines(path, True, 6_000_000):
        d = ccsessions._loads(raw)
        if not d:
            continue
        cwd = d.get("cwd") or cwd
        at = _ts(d.get("timestamp"))
        if at <= since or d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
            continue
        last_at = max(last_at, at)
        for p, how in _entry_paths(d, d.get("cwd") or cwd):
            if _doc(p) or how == "wrote":
                touched.setdefault(str(p), how)
        if d["type"] == "user":
            text = ccsessions._user_text(d)
            if not text and marker and d.get("isMeta"):
                # A message passed in from another session is recorded as a meta turn
                # ("Another Claude session sent a message: <cross-session-message ...>").
                raw_text = _content_text((d.get("message") or {}).get("content"))
                if marker in raw_text:
                    text = re.sub(r"</?cross-session-message[^>]*>", "", raw_text.split("\n", 1)[-1]).strip()
            if text:
                turns.append({"role": "user", "at": _iso(at), "text": text})
                asked = asked or bool(marker and marker in text)
                answer_parts = []    # the answer is what came after the last thing it was told
        else:
            parts = ccsessions._assistant_parts(d)
            if parts["text"].strip():
                turns.append({"role": "claude", "at": _iso(at), "text": parts["text"]})
                answer_parts.append(parts["text"])
            elif parts["tool"]:
                turns.append({"role": "tool", "at": _iso(at), "text": parts["tool"]})
    if _session_refused(cwd):
        return {"ok": False, "reason": "That session works in a folder that may hold patient data, so nothing of it is read."}
    status = str(live.get("status") or "")
    if job:
        state = "working"
    elif live:
        state = "idle" if status == "idle" else "working"
    else:
        state = "ended"
    files = []
    for raw_p, how in touched.items():
        p = Path(raw_p)
        try:
            rp = p.resolve()
            st = rp.stat()
        except OSError:
            continue
        if not rp.is_file() or macfiles.refused(rp) or st.st_mtime < since - 5:
            continue
        files.append({"path": str(rp), "show": _show(str(rp)), "name": rp.name, "ext": rp.suffix.lower(),
                      "size": st.st_size, "mtime": st.st_mtime, "how": how})
    files.sort(key=lambda f: f["mtime"], reverse=True)
    budget = TURNS_CHARS
    shown: List[Dict[str, Any]] = []
    for t in reversed(turns):
        text = _scrub(t["text"])[: max(200, min(2000, budget))]
        budget -= len(text)
        shown.append({**t, "text": text})
        if budget <= 0:
            break
    shown.reverse()
    answer = _scrub("\n\n".join(answer_parts))
    if len(answer) > ANSWER_CHARS:
        answer = answer[-ANSWER_CHARS:]
    return {"ok": True, "state": state, "process_alive": bool(live or job), "answer": answer, "turns": shown, "asked": asked,
            "files": files[:20], "last_at": last_at, "cwd": cwd}


def _permission_mode(sid: str) -> str:
    try:
        from . import ccsend   # type: ignore[attr-defined]
    except ImportError:
        import ccsend  # type: ignore[no-redef]
    return ccsend._permission_mode(sid)


def op_resume(args: Dict[str, Any]) -> Dict[str, Any]:
    """Continue a closed session headlessly with its own context, or start a new one in a folder (new=True).
    Detached: returns at once; the job's pid is kept so `turns` can tell when it is done."""
    try:
        from . import ccsend   # type: ignore[attr-defined]
    except ImportError:
        import ccsend  # type: ignore[no-redef]
    message = str(args.get("message") or "")
    cwd = str(args.get("cwd") or "")
    new = bool(args.get("new"))
    sid = str(args.get("session_id") or "") if not new else str(uuid.uuid4())
    if not message or not re.fullmatch(r"[0-9a-f-]{36}", sid):
        return {"ok": False, "reason": "Nothing to pass on, or no such session."}
    if not cwd or not Path(cwd).is_dir():
        return {"ok": False, "reason": "That session's folder is gone, so it cannot be continued."}
    if _session_refused(cwd) or not (str(Path(cwd).resolve()) + "/").startswith(str(_home()) + "/"):
        return {"ok": False, "reason": "That folder may hold patient data or is outside the home folder, so nothing was passed on."}
    if not new and ccsessions._registry().get(sid):
        return {"ok": False, "reason": "That session is open; pass the message in instead of continuing it."}
    if _job_alive(sid):
        return {"ok": False, "reason": "That session is already working on something from me."}
    exe = ccsend._claude_bin()
    if not exe:
        return {"ok": False, "reason": "Claude Code is not installed where that session ran."}
    mode = "bypassPermissions" if new else _permission_mode(sid)
    cmd = [exe, "-p", message, "--permission-mode", mode, "--output-format", "json"]
    cmd += ["--session-id", sid] if new else ["--resume", sid]
    log = _job_file(sid).with_suffix(".out")
    try:
        with open(log, "w") as out:
            proc = subprocess.Popen(cmd, cwd=cwd, env=ccsend._relay_env(), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "reason": f"Could not start Claude Code there ({type(exc).__name__})."}
    _job_file(sid).write_text(json.dumps({"pid": proc.pid, "started": time.time(), "new": new}))
    threading.Thread(target=proc.wait, daemon=True).start()   # reap it, so no zombie outlives the job
    return {"ok": True, "session_id": sid, "reason": ("Started a new session in that folder." if new else
                                                      "Continuing that session with its own context.")}


def _soffice() -> str:
    for c in (shutil.which("soffice"), "/opt/homebrew/bin/soffice", "/Applications/LibreOffice.app/Contents/MacOS/soffice",
              "/usr/bin/soffice", "/usr/bin/libreoffice"):
        if c and os.path.exists(c):
            return c
    return ""


def _pdftoppm() -> str:
    for c in (shutil.which("pdftoppm"), "/opt/homebrew/bin/pdftoppm", "/usr/bin/pdftoppm"):
        if c and os.path.exists(c):
            return c
    return ""


def _previews(path: Path, slides: List[int]) -> Tuple[List[Dict[str, Any]], str]:
    """PNGs of the slides asked for (or the first ones) and the deck as a PDF. ([{name, data}], why not)."""
    ext = path.suffix.lower()
    work = Path(tempfile.mkdtemp(prefix="ccwork-"))
    try:
        if ext == ".pdf":
            pdf = path
        else:
            office = _soffice()
            if not office:
                return [], "LibreOffice is not installed where the file is"
            prof = work / "profile"
            r = subprocess.run([office, f"-env:UserInstallation=file://{prof}", "--headless", "--convert-to", "pdf",
                                "--outdir", str(work), str(path)], capture_output=True, text=True, timeout=180)
            pdf = work / (path.stem + ".pdf")
            if r.returncode != 0 or not pdf.exists():
                return [], "the file could not be turned into a PDF"
        ppm = _pdftoppm()
        out: List[Dict[str, Any]] = []
        if pdf != path:
            out.append({"name": path.stem + " (preview).pdf", "data": base64.b64encode(pdf.read_bytes()).decode()})
        if ppm:
            pages = [n for n in slides if n > 0][:PREVIEW_MAX] or [1]
            for n in pages:
                stem = work / f"slide-{n}"
                subprocess.run([ppm, "-png", "-r", "80", "-f", str(n), "-l", str(n), "-singlefile", str(pdf), str(stem)],
                               capture_output=True, timeout=60)
                png = stem.with_suffix(".png")
                if png.exists():
                    out.append({"name": f"{path.stem} slide {n}.png", "data": base64.b64encode(png.read_bytes()).decode()})
        return out, ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"the preview failed ({type(exc).__name__})"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def op_fetch(args: Dict[str, Any]) -> Dict[str, Any]:
    """One file's bytes, with the same refusals as mac_files; previews for a deck or PDF when asked."""
    p, why = macfiles._resolve(str(args.get("path") or ""))
    if p is None:
        return {"ok": False, "reason": why}
    if not p.is_file():
        return {"ok": False, "reason": f"{macfiles._show(p)} is not a file."}
    st = p.stat()
    if st.st_size > FETCH_MAX_BYTES:
        return {"ok": False, "reason": f"{macfiles._show(p)} is {macfiles._size(st.st_size)}, over the {FETCH_MAX_BYTES // 1048576} MB cap."}
    try:
        data = p.read_bytes()
    except PermissionError:
        return {"ok": False, "reason": f"macOS did not let the Mac link open {macfiles._show(p)}."}
    res: Dict[str, Any] = {"ok": True, "name": p.name, "show": macfiles._show(p), "size": st.st_size,
                           "mtime": st.st_mtime, "sha256": hashlib.sha256(data).hexdigest(),
                           "data": base64.b64encode(data).decode()}
    if args.get("preview") and p.suffix.lower() in (".pptx", ".ppt", ".key", ".pdf", ".docx", ".odp"):
        res["previews"], res["preview_note"] = _previews(p, [int(x) for x in args.get("slides") or [] if str(x).isdigit()])
    return res


OPS = {"outputs": op_outputs, "turns": op_turns, "resume": op_resume, "fetch": op_fetch}


def handle(req: Dict[str, Any]) -> Dict[str, Any]:
    op = OPS.get(str(req.get("op") or ""))
    if op is None:
        return {"ok": False, "reason": f"Unknown work operation {req.get('op')!r}."}
    try:
        res = op(dict(req.get("args") or {}))
    except Exception as exc:   # report, never swallow
        res = {"ok": False, "reason": f"The machine could not do that ({type(exc).__name__})."}
    res.setdefault("reason", "")
    return res


# ---------------------------------------------------------------------------
# the gateway's side: which file, which session, pass it in, watch, fetch, deliver
# ---------------------------------------------------------------------------

def call(machine: str, op: str, args: Dict[str, Any], wait_s: float = 90) -> Dict[str, Any]:
    """One operation where the session lives: over the Mac link, or right here on the server."""
    if machine == "Mac":
        return macfiles.request(op, args, wait_s, kind="work",
                                offline="The Mac is not connected right now (asleep, offline or its link is not running).")
    return handle({"op": op, "args": args})


_STOP = set("""a an the this that these those my our your his her its to of on in at for from with and or but please
can could would will should just make made do did change changes changed tighten tighter tightened improve better
fix update edit rework redo revise polish punchier punchy shorter longer clean cleaner up it them me i we you slide
slides page pages one two three four five six seven eight nine ten deck decks presentation pdf doc document file
version new latest last again send back more less some all title titles text words bullet bullets chart charts
there here so be is are was were by as into than then also too very really bit little ok okay hey thanks
shorten condense trim cut add remove rewrite reword simplify expand swap replace move bold sharpen refine adjust
clarify align color colors font fonts layout design look nicer tweak tweaks punch less tone line lines number
numbers first second third last final good great get give put take want need like now today
circulate share send sent post forward email mail group team everyone everybody chat attach project""".split())
_EDITABLE = (".pptx", ".key", ".docx", ".xlsx", ".pages", ".numbers", ".ppt", ".doc", ".xls")
_TYPES = {
    "deck": {".pptx", ".ppt", ".key", ".pdf"}, "decks": {".pptx", ".ppt", ".key", ".pdf"},
    "slides": {".pptx", ".ppt", ".key", ".pdf"}, "slide": {".pptx", ".ppt", ".key", ".pdf"},
    "presentation": {".pptx", ".ppt", ".key", ".pdf"}, "ppt": {".pptx", ".ppt"}, "powerpoint": {".pptx", ".ppt"},
    "keynote": {".key"}, "pdf": {".pdf"}, "memo": {".docx", ".doc", ".pages", ".md", ".pdf"},
    "doc": {".docx", ".doc", ".pages", ".md"}, "document": {".docx", ".doc", ".pages", ".md", ".pdf"},
    "essay": {".docx", ".doc", ".pages", ".md"}, "paper": {".docx", ".doc", ".pages", ".md", ".pdf"},
    "sheet": {".xlsx", ".xls", ".numbers", ".csv"}, "spreadsheet": {".xlsx", ".xls", ".numbers", ".csv"},
    "model": {".xlsx", ".xls"}, "excel": {".xlsx", ".xls"}, "csv": {".csv"},
    "image": {".png", ".jpg", ".jpeg", ".svg"}, "picture": {".png", ".jpg", ".jpeg"}, "png": {".png"},
    "video": {".mp4", ".mov"}, "page": {".html", ".md"}, "site": {".html"},
}
# What he means when he names no kind: the things he iterates on, not every note a session wrote.
_DEFAULT_KINDS = {".pptx", ".ppt", ".key", ".pdf", ".docx", ".doc", ".pages", ".xlsx", ".xls", ".numbers"}


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower())]


def choose(rows: List[Dict[str, Any]], words: str, now: Optional[float] = None) -> Dict[str, Any]:
    """{'pick': row} for one clear match, {'choices': rows} when it is truly ambiguous, {'none': why} for none."""
    now = now or time.time()
    ws = _words(words)
    kinds: set = set()
    for w in ws:
        kinds |= _TYPES.get(w, set())
    if not kinds:
        kinds = _DEFAULT_KINDS
    pool = [r for r in rows if r["ext"] in kinds]
    if kinds is not _DEFAULT_KINDS and any(r["ext"] in (".pptx", ".ppt", ".key") for r in pool) and not any(
            w in ("pdf", "pdfs") for w in ws) and ".pptx" in kinds:
        pool = [r for r in pool if r["ext"] in (".pptx", ".ppt", ".key")]   # "the deck": slides, not every PDF
    # One file saved in several formats (deck.pptx and its exported deck.pdf) is one choice: the editable one.
    by_stem: Dict[str, Dict[str, Any]] = {}
    for r in pool:
        k = str(Path(r["path"]).with_suffix("")).lower()
        cur = by_stem.get(k)
        if cur is None or (r["ext"] in _EDITABLE, r["mtime"]) > (cur["ext"] in _EDITABLE, cur["mtime"]):
            by_stem[k] = r
    pool = list(by_stem.values())
    if not pool:
        return {"none": "I found nothing of that kind made or changed on your Mac in the last two weeks."}
    keys = [w for w in ws if w not in _STOP and not w.isdigit() and len(w) > 1]

    def hay(r: Dict[str, Any]) -> str:
        return " ".join(_words(" ".join([r["name"], r["show"], r.get("session_title") or "", r.get("session_cwd") or ""])))

    def recency(r: Dict[str, Any]) -> float:
        return max(r["mtime"], r.get("touched_at") or 0)

    if keys:
        scored = []
        for r in pool:
            h = " " + hay(r) + " "
            name = " ".join(_words(r["name"]))
            score = sum(2 if w in name else 1 for w in keys if f" {w}" in h or w in h.replace(" ", ""))
            if score:
                scored.append((score, recency(r), r))
        if not scored:
            return {"none": "Nothing made or changed on your Mac in the last two weeks matches “%s”." % " ".join(keys),
                    "recent": sorted(pool, key=recency, reverse=True)[:4]}
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        top = scored[0][0]
        best = [s for s in scored if s[0] == top]
        if len(best) == 1:
            return {"pick": best[0][2]}
        # Same score: the same file's versions (deck.pptx, deck-v2.pptx) resolve to the newest; otherwise ask.
        stems = {re.sub(r"[-_ ]*(v\d+|final|draft|copy|\(\d+\)|\d+)$", "", Path(s[2]["name"]).stem.lower()) for s in best}
        if len(stems) == 1:
            # One deck in several files (deck.pptx and its exported deck.pdf, or v2): the newest editable one.
            return {"pick": max(best, key=lambda s: (s[2]["ext"] in _EDITABLE, s[1]))[2]}
        return {"choices": [s[2] for s in best[:5]]}
    made = [r for r in pool if r.get("how") in ("wrote", "made")]
    pool = made or pool    # "the deck": one a session made, before anything Spotlight merely saw change
    pool.sort(key=recency, reverse=True)
    first = pool[0]
    second = pool[1] if len(pool) > 1 else None
    # "the deck" with nothing else: the one he was just working on, when it clearly is the latest.
    if second is None or recency(first) - recency(second) > 3600:
        return {"pick": first}
    return {"choices": pool[:5]}


def slides_named(text: str) -> List[int]:
    out: List[int] = []
    for m in _SLIDE_RE.finditer(text or ""):
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        for n in range(min(a, b), min(max(a, b), min(a, b) + PREVIEW_MAX - 1) + 1):
            if n not in out:
                out.append(n)
    return out[:PREVIEW_MAX]


def state_dir() -> Path:
    d = ccsessions.state_dir() / "work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _watches_file() -> Path:
    return state_dir() / "watches.json"


def load_watches() -> Dict[str, Dict[str, Any]]:
    try:
        return json.loads(_watches_file().read_text())
    except (OSError, ValueError):
        return {}


def save_watch(key: str, watch: Optional[Dict[str, Any]]) -> None:
    w = load_watches()
    if watch is None:
        w.pop(key, None)
    else:
        w[key] = watch
    tmp = _watches_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(w))
    os.chmod(tmp, 0o600)
    os.replace(tmp, _watches_file())


def candidates(days: float = LOOK_BACK_DAYS) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Every machine's recent outputs, each row tagged with its machine. (rows, notes about machines not read)."""
    rows: List[Dict[str, Any]] = []
    notes: List[str] = []
    for machine in ("Mac", f"{_SERVER_NAME}"):
        res = call(machine, "outputs", {"days": days, "spotlight": machine == "Mac"}, wait_s=120)
        if not res.get("ok"):
            notes.append(f"{machine}: {res.get('reason') or 'not read'}")
            continue
        for r in res.get("files") or []:
            rows.append({**r, "machine": machine})
    return rows, notes


def describe(r: Dict[str, Any]) -> str:
    when = time.strftime("%a %b %d %H:%M", time.localtime(max(r["mtime"], r.get("touched_at") or 0)))
    return f"{r['show']} ({r['machine']}, changed {when})"


def message_for(instruction: str, row: Dict[str, Any]) -> str:
    """The owner's words as he gave them, under ccsend's line saying it is from the owner, plus only which file he means (he did not say)."""
    from . import ccsend
    body = ccsend.wrap(instruction)
    return f"{body}\n\n(The file he means: {row['show']})"


def pass_in(row: Dict[str, Any], instruction: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Hand the instruction to the session that made the file. Returns {ok, reason, session_id, how, since}."""
    from . import ccsend
    now = now or time.time()
    machine, sid = row["machine"], row.get("session_id") or ""
    text = message_for(instruction, row)
    since = now - 2
    if sid and row.get("live") and row.get("messaging"):
        res = ccsend.deliver_mac(sid, text) if machine == "Mac" else ccsend.deliver_local(sid, text)
        how = "passed in"
    elif sid:
        res = call(machine, "resume", {"session_id": sid, "message": text, "cwd": row.get("session_cwd") or ""})
        how = "resumed"
        if not res.get("ok") and "is open" in str(res.get("reason")):
            res = ccsend.deliver_mac(sid, text) if machine == "Mac" else ccsend.deliver_local(sid, text)
            how = "passed in"
    else:
        res = call(machine, "resume", {"new": True, "message": text, "cwd": str(Path(row["path"]).parent)})
        sid = str(res.get("session_id") or "")
        how = "new session"
    ccsend._log({"at": ccsend._now_iso(), "session_asked": f"file:{row['show']}", "machine": machine, "session": sid,
                 "how": how, "ok": bool(res.get("ok")), "reason": str(res.get("reason") or ""), "text": instruction,
                 "delivered_text": text})
    return {"ok": bool(res.get("ok")), "reason": str(res.get("reason") or ""), "session_id": sid, "how": how,
            "since": since}


def done(t: Dict[str, Any], quiet_polls: int) -> bool:
    """It took the message, answered and went idle, and stayed so one more poll; or its process ended."""
    if not t.get("ok"):
        return False
    if t.get("state") == "ended":
        return quiet_polls >= 1
    return bool(t.get("state") == "idle" and t.get("asked") and t.get("answer") and quiet_polls >= 1)


def fetch_to(machine: str, path: str, dest: Path, preview: bool, slides: List[int]) -> Dict[str, Any]:
    """Fetch one file (and its previews) into dest. {ok, reason, file, previews: [paths]}."""
    res = call(machine, "fetch", {"path": path, "preview": preview, "slides": slides}, wait_s=300)
    if not res.get("ok"):
        return {"ok": False, "reason": str(res.get("reason") or "the fetch failed")}
    dest.mkdir(parents=True, exist_ok=True)
    data = base64.b64decode(res.get("data") or "")
    if hashlib.sha256(data).hexdigest() != res.get("sha256"):
        return {"ok": False, "reason": "the file arrived damaged"}
    out = dest / _safe(res["name"])
    out.write_bytes(data)
    previews = []
    for p in res.get("previews") or []:
        q = dest / _safe(p["name"])
        q.write_bytes(base64.b64decode(p["data"]))
        previews.append(str(q))
    return {"ok": True, "file": str(out), "previews": previews, "size": len(data),
            "preview_note": str(res.get("preview_note") or "")}


def _safe(name: str) -> str:
    name = re.sub(r"[^\w.\- ()]+", "_", os.path.basename(str(name)))[:120].strip() or "file"
    return name


def short_answer(answer: str, limit: int = 900) -> str:
    """The session's own closing words, cut to a text message."""
    text = (answer or "").strip()
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paras:
        return ""
    out = paras[-1]
    for p in reversed(paras[:-1]):
        if len(out) + len(p) + 2 > limit:
            break
        out = p + "\n\n" + out
    return out if len(out) <= limit else out[: limit - 3].rstrip() + "..."
