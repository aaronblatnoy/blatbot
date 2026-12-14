"""Change the owner's Mac for Blatbot: make folders, write, move, copy and delete files, run a shell command, open a
file or an app in the background.

The owner, 2026-12-10: Blatbot may change his Mac and its files, within the rules below.

How it gets there: the same Mac link as macfiles.py (the Mac's launchd job keeps one ssh connection open to
the server; requests ride down it as {"kind": "control", ...} and one result comes back). The Mac takes these
requests only when its own switch file is there (~/.local/share/blatbot-ccsend/control.on, written by
install_ccsend.sh with CONTROL=1): the Mac's consent, apart from the gateway's.

What it never does:
- Read or write where mac_files refuses to read (macfiles.refused): outside home, hidden folders in home, ~/Library,
  secrets, anything whose name may concern patient data, deny.txt. PHI never enters Blatbot.
- Write anything in ~/Documents (sacred), inside a .git folder, or move/delete home or its standard folders.
- Destroy anything: delete moves to ~/.Trash, a write over an existing file moves the old one to ~/.Trash first,
  and move/copy never replace what is already at the destination.
- Touch a document Office has open (its ~$ lock file is beside it).
- Take the screen: open is always `open -g -j` (never brought to the front, started hidden). Nothing quits,
  kills or restarts an app; there is no such operation, and the shell cannot signal other processes.
- Send anything out: the shell has no network (only local sockets), cannot send Apple Events, and cannot run
  osascript, open, mail, curl, ssh, rm and the like.

The shell runs under sandbox-exec with a profile built here: reads and writes of the refused places are denied by
the kernel, not just by a check of the command's words; writes go only to home (minus the refused places and
~/Documents) and the temp folders. Without sandbox-exec nothing runs. Output lines that may concern patient data
or look like secrets are withheld.

Stdlib only, so the same file runs inside the gateway (request side) and on the Mac (handle()).
"""

from __future__ import annotations
from inkbox_claude.instance import private as _private  # noqa: F401

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from . import macfiles   # type: ignore[attr-defined]
except ImportError:   # on the Mac, beside ccsend.py
    import macfiles  # type: ignore[no-redef]

WRITE_MAX_CHARS = 5_000_000
WALK_MAX = 20_000
OUTPUT_MAX_CHARS = 40_000
RUN_TIMEOUT_DEFAULT = 60
RUN_TIMEOUT_MAX = 600
WAIT_S = RUN_TIMEOUT_MAX + 30

# Folders in home that are structure, not content: written into, never moved or deleted themselves.
_STANDARD = {"desktop", "downloads", "documents", "pictures", "movies", "music", "applications", "public",
             "agent-files"}

# Commands the shell never runs, by name (also denied at exec by the sandbox where they are a binary).
_BLOCKED_CMDS = {
    # destroying files: delete goes to the Trash through mac_files_write
    "rm", "rmdir", "unlink", "shred", "srm",
    # becoming someone else
    "sudo", "su", "doas", "login",
    # the screen, apps and the Mac's own settings
    "osascript", "open", "shortcuts", "automator", "screencapture", "say", "afplay", "pbcopy", "pbpaste",
    "killall", "kill", "pkill", "launchctl", "shutdown", "reboot", "halt", "pmset", "defaults", "security",
    "networksetup", "scutil", "systemsetup", "diskutil", "csrutil", "spctl", "tccutil", "dd", "crontab", "at",
    "lsappinfo", "caffeinate",
    # sending anything out
    "curl", "wget", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat", "telnet", "ftp", "mail", "mailx",
    "sendmail", "gh", "aws", "gcloud", "vercel", "npx", "ngrok", "tailscale",
}
_BLOCKED_PHRASES = [
    (re.compile(r"\bgit\s+(push|send-email|remote\s+add|clean)\b"), "it would send or destroy work (git push, clean)"),
    (re.compile(r"\bfind\b[^|;&]*\s-(delete|exec|execdir|ok|okdir)\b"), "find may not delete or run other commands"),
    (re.compile(r"base64\s+(-d|--decode|-D)\b"), "decoded text cannot be checked before it runs"),
]
# Words in command position: the start of the command or of a segment after ; & | && || ( $( ` or a new line.
_SEGMENT = re.compile(r"\$\(|&&|\|\||[;&|(`\n]")
_WRAPPERS = {"env", "nohup", "time", "command", "builtin", "nice", "timeout", "gtimeout", "stdbuf", "then", "do",
             "else", "if", "while", "until", "!", "{", "sh", "bash", "zsh", "-c"}
_RUNS_TEXT = {"eval", "exec", "source", "."}


def _command_words(command: str) -> List[str]:
    """The program each segment of a command line runs (env assignments and wrappers skipped), lower case."""
    out: List[str] = []
    for seg in _SEGMENT.split(command):
        for word in seg.replace('"', " ").replace("'", " ").split():
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word) or word in _WRAPPERS or word.startswith("-"):
                continue
            out.append(word.rsplit("/", 1)[-1].lower())
            break
    return out
_SECRETISH = re.compile(r"\.ssh\b|\.aws\b|\.gnupg\b|\.kube\b|\.docker\b|\.netrc\b|\.pgpass\b|\.npmrc\b|\.pypirc\b|"
                        r"\.git-credentials\b|\bid_(rsa|dsa|ecdsa|ed25519)\b|keychain|\.env\b|credentials|"
                        r"client_secret|api[-_]?key|\.pem\b|\.p12\b|\.kdbx\b|telegram-user", re.I)
_EXEC_EXT = {".command", ".sh", ".zsh", ".bash", ".tool", ".terminal", ".workflow", ".scpt", ".scptd",
             ".applescript", ".pkg", ".mpkg", ".dmg", ".mobileconfig", ".app", ".shortcut", ".py", ".rb", ".pl",
             ".jar", ".url", ".webloc", ".inetloc", ".fileloc"}
_APP_DIRS = ("/Applications", "/System/Applications", "/System/Applications/Utilities", "/Applications/Utilities")
_APP_REFUSED = re.compile(r"terminal|iterm|warp|ghostty|alacritty|kitty|script editor|automator|shortcuts|"
                          r"system (settings|preferences)|keychain|activity monitor|disk utility|console|"
                          r"migration|boot camp|installer|messages|mail|facetime|phone", re.I)


def _dir() -> Path:
    return macfiles._home() / ".local" / "share" / "blatbot-ccsend"


def consent() -> bool:
    """The Mac's own switch: install_ccsend.sh with CONTROL=1 writes it, without it removes it."""
    return (_dir() / "control.on").exists()


# ---------------------------------------------------------------------------
# where a write may go
# ---------------------------------------------------------------------------

def write_refused(path: Path) -> str:
    """Why nothing may be written, moved or deleted at this path, or "". Everything mac_files refuses to read,
    plus ~/Documents, .git folders, and home and its standard folders themselves."""
    why = macfiles.refused(path)
    if why:
        return why
    home = macfiles._home()
    rel = path.resolve().relative_to(home)
    parts = [p.lower() for p in rel.parts]
    if not parts:
        return "it is your home folder itself"
    if parts[0] == "documents":
        return "nothing is ever written in your Documents folder"
    if ".git" in parts:
        return "it is inside a git repository's own records (.git)"
    return ""


def _whole_refused(path: Path) -> str:
    """write_refused, plus: a standard folder itself, or (for a folder) anything inside it that is refused."""
    why = write_refused(path)
    if why:
        return why
    rel = path.resolve().relative_to(macfiles._home())
    if len(rel.parts) == 1 and rel.parts[0].lower() in _STANDARD:
        return "it is one of your home's standard folders"
    if path.is_dir() and not path.is_symlink():
        seen = 0
        for dirpath, dirnames, filenames in os.walk(path):
            for name in dirnames + filenames:
                seen += 1
                if seen > WALK_MAX:
                    return f"it holds more than {WALK_MAX} items, too many to check one by one"
                inner = macfiles.refused(Path(dirpath) / name)
                if inner:
                    return f"something inside it is refused ({inner})"
    return ""


def _office_open(path: Path) -> bool:
    """Whether Office has this document open: Word, Excel and PowerPoint keep a ~$ lock file beside it."""
    if path.suffix.lower() not in (".docx", ".doc", ".xlsx", ".xls", ".xlsm", ".pptx", ".ppt"):
        return False
    stem = path.name
    for cand in (f"~${stem}", f"~${stem[2:]}" if len(stem) > 2 else "", f"~${stem[1:]}" if len(stem) > 1 else ""):
        if cand and (path.parent / cand).exists():
            return True
    return False


def _expand(text: str) -> Path:
    if text.startswith("~"):
        return Path(os.path.expanduser(text))
    if text.startswith("/"):
        return Path(text)
    return macfiles._home() / text


def _is_link(raw: Any) -> bool:
    """Whether the path as given is itself a symbolic link (moving or deleting one would act on what it points to)."""
    text = str(raw or "").strip()
    return bool(text) and _expand(text).is_symlink()


def _target(raw: Any, label: str = "path") -> Tuple[Optional[Path], str]:
    text = str(raw or "").strip()
    if not text:
        return None, f"Say which {label}."
    p = _expand(text)
    try:
        p = p.resolve()
    except OSError:
        pass
    why = write_refused(p)
    if why:
        return None, f"Not changed: {macfiles._show(p)}, because {why}."
    return p, ""


def _to_trash(p: Path) -> Path:
    """Move a file or folder into ~/.Trash under a free name, as Finder does. Never deletes."""
    trash = macfiles._home() / ".Trash"
    trash.mkdir(exist_ok=True)
    dest = trash / p.name
    if dest.exists() or dest.is_symlink():
        stamp = time.strftime("%H.%M.%S")
        dest = trash / f"{p.stem} {stamp}{p.suffix}"
        n = 2
        while dest.exists():
            dest = trash / f"{p.stem} {stamp} {n}{p.suffix}"
            n += 1
    shutil.move(str(p), str(dest))
    return dest


# ---------------------------------------------------------------------------
# file operations (run on the Mac)
# ---------------------------------------------------------------------------

def op_mkdir(args: Dict[str, Any]) -> Dict[str, Any]:
    p, why = _target(args.get("path"), "folder")
    if p is None:
        return {"ok": False, "reason": why}
    if p.exists():
        if p.is_dir():
            return {"ok": True, "text": f"{macfiles._show(p)} already exists."}
        return {"ok": False, "reason": f"{macfiles._show(p)} is a file, not a folder."}
    p.mkdir(parents=True)
    return {"ok": True, "text": f"Made the folder {macfiles._show(p)}."}


def op_write(args: Dict[str, Any], append: bool = False) -> Dict[str, Any]:
    p, why = _target(args.get("path"), "file")
    if p is None:
        return {"ok": False, "reason": why}
    content = args.get("content")
    if content is None:
        return {"ok": False, "reason": "Give the content to write."}
    content = str(content)
    if len(content) > WRITE_MAX_CHARS:
        return {"ok": False, "reason": f"That is {len(content)} characters; the most one write takes is {WRITE_MAX_CHARS}."}
    if p.is_dir():
        return {"ok": False, "reason": f"{macfiles._show(p)} is a folder."}
    if p.exists() and _office_open(p):
        return {"ok": False, "reason": f"Not changed: {macfiles._show(p)} is open in Office right now."}
    for parent in [p.parent] + list(p.parent.parents):
        if parent == macfiles._home():
            break
        if parent.exists() and not parent.is_dir():
            return {"ok": False, "reason": f"{macfiles._show(parent)} is a file, so nothing can go inside it."}
    p.parent.mkdir(parents=True, exist_ok=True)
    note = ""
    if p.exists() and not append:
        old = _to_trash(p)
        note = f" The previous version is in the Trash as {old.name}."
    with p.open("a" if append else "w", encoding="utf-8") as f:
        f.write(content)
    size = macfiles._size(p.stat().st_size)
    verb = "Added to" if append else "Wrote"
    return {"ok": True, "text": f"{verb} {macfiles._show(p)} ({size}).{note}"}


_LINK = "it is a link to somewhere else, and acting on it would act on what it points to"


def _two(args: Dict[str, Any]) -> Tuple[Optional[Path], Optional[Path], str]:
    if _is_link(args.get("path")):
        return None, None, f"Not changed: {args.get('path')}, because {_LINK}."
    src, why = _target(args.get("path"), "file or folder to move")
    if src is None:
        return None, None, why
    if not src.exists():
        return None, None, f"{macfiles._show(src)} does not exist."
    why = _whole_refused(src)
    if why:
        return None, None, f"Not changed: {macfiles._show(src)}, because {why}."
    if _office_open(src):
        return None, None, f"Not changed: {macfiles._show(src)} is open in Office right now."
    raw_to = str(args.get("to") or "").strip()
    if not raw_to:
        return None, None, "Say where it goes (to)."
    if "/" not in raw_to and not raw_to.startswith("~"):
        raw_to = str(src.parent / raw_to)   # a bare name: a rename in the same folder
    dst, why = _target(raw_to, "destination")
    if dst is None:
        return None, None, why
    if dst.is_dir():
        dst = dst / src.name
        why = write_refused(dst)
        if why:
            return None, None, f"Not changed: {macfiles._show(dst)}, because {why}."
    if dst.exists() or dst.is_symlink():
        return None, None, f"Not changed: {macfiles._show(dst)} already exists, and nothing is replaced."
    if src.is_dir() and (dst == src or src in dst.parents):
        return None, None, "A folder cannot go inside itself."
    return src, dst, ""


def op_move(args: Dict[str, Any]) -> Dict[str, Any]:
    src, dst, why = _two(args)
    if src is None or dst is None:
        return {"ok": False, "reason": why}
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return {"ok": True, "text": f"Moved {macfiles._show(src)} to {macfiles._show(dst)}."}


def op_copy(args: Dict[str, Any]) -> Dict[str, Any]:
    src, dst, why = _two(args)
    if src is None or dst is None:
        return {"ok": False, "reason": why}
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(str(src), str(dst), symlinks=True)
    else:
        shutil.copy2(str(src), str(dst))
    return {"ok": True, "text": f"Copied {macfiles._show(src)} to {macfiles._show(dst)}."}


def op_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    if _is_link(args.get("path")):
        return {"ok": False, "reason": f"Not changed: {args.get('path')}, because {_LINK}."}
    p, why = _target(args.get("path"), "file or folder to delete")
    if p is None:
        return {"ok": False, "reason": why}
    if not p.exists() and not p.is_symlink():
        return {"ok": False, "reason": f"{macfiles._show(p)} does not exist."}
    why = _whole_refused(p)
    if why:
        return {"ok": False, "reason": f"Not changed: {macfiles._show(p)}, because {why}."}
    if _office_open(p):
        return {"ok": False, "reason": f"Not changed: {macfiles._show(p)} is open in Office right now."}
    dest = _to_trash(p)
    return {"ok": True, "text": f"Moved {macfiles._show(p)} to the Trash (as {dest.name}); it can be put back from there."}


# ---------------------------------------------------------------------------
# the shell (run on the Mac)
# ---------------------------------------------------------------------------

def _ci(word: str) -> str:
    """A word as a case-blind sandbox regex: derm -> [dD][eE][rR][mM]."""
    out = []
    for ch in word:
        if ch.isalpha():
            out.append(f"[{ch.lower()}{ch.upper()}]")
        elif ch in ".^$*+?()[]{}|\\":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


# The PHI words as path patterns the sandbox understands (macfiles._PHI is the source; short words are bounded so
# "general" is not "era"). Matched anywhere in a path under home, folders and file names.
# Generic words here; the owner's own practices come from private/macctl.yaml phi_any (the full ordered list).
# The sandbox refuses the union, so the protection holds with or without the private file.
_PHI_GENERIC = ["derm", "rcm", "advancedmd", "availity", "billing", "fax[-_ ]", "patient",
                "hipaa", "remit", "insurance", "eligibility", "prior[-_ ]?auth", "srt[-_]", "medical", "clinic",
                "chart[-_ ]?note", "superbill", "cpt[-_ ]?code", "icd[-_ ]?10", "payer"]
_PHI_PRIVATE = [str(w) for w in (_private("macctl", "phi_any", []) or [])]
_PHI_ANY = _PHI_PRIVATE + [w for w in _PHI_GENERIC if w not in _PHI_PRIVATE]
_PHI_END = ["claims?"]            # claims?\b: "claim", "claims", "claim-17", never "disclaimer"
_PHI_BOUNDED = [str(w) for w in (_private("macctl", "phi_bounded", []) or [])] + ["phi", "eob", "era", "srt", "mrn"]
# "\bfax" (a word starting fax): fax[-_ ] above, plus a fax word at a word start
_PHI_BOUNDED_START = ["fax"]
_SECRET_FILES = [r"/\.env(\.[^/]*)?$", r"\.(pem|p12|pfx|kdbx|ovpn|keychain|keychain-db)$",
                 r"/id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$", r"/credentials(\.json)?$", r"/client_secret[^/]*\.json$",
                 r"/token\.json$", r"/service[-_]account[^/]*\.json$", r"/\.(netrc|pgpass|npmrc|pypirc|git-credentials)$"]


def _ci_regex(pattern: str) -> str:
    """Case-blind version of a small regex: letters outside brackets become [xX]."""
    out, i, depth = [], 0, 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch.isalpha() and depth == 0:
            out.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _q(s: str) -> str:
    """A plain string inside the profile."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _rx(s: str) -> str:
    """A regex inside #"...": taken as written (backslashes are the regex's own), so only a quote is refused."""
    if '"' in s:
        raise ValueError("a quote cannot go in a sandbox regex")
    return s


def _esc(s: str) -> str:
    return "".join("\\" + ch if ch in ".^$*+?()[]{}|\\" else ch for ch in s)


def sandbox_profile() -> str:
    """The kernel's rules for one shell run (later rules win in this language)."""
    home = str(macfiles._home())
    h = _esc(home)
    lines = [
        "(version 1)",
        "(allow default)",
        # Nothing goes out: no network but local sockets, no Apple Events, no signals to other processes.
        "(deny network-outbound)",
        "(allow network-outbound (remote unix-socket))",
        "(deny appleevent-send)",
        "(deny signal (target others))",
        # Writes: home and the temp folders only.
        '(deny file-write* (subpath "/"))',
        f'(allow file-write* (subpath "{_q(home)}") (subpath "/private/tmp") (subpath "/private/var/folders") '
        '(literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty") (literal "/dev/dtracehelper") '
        '(regex #"^/dev/fd/"))',
        # Hidden folders in home and ~/Library: neither read nor written (git's own settings may be read).
        f'(deny file-read* file-write* (regex #"^{_rx(h)}/\\.") (subpath "{_q(home)}/Library"))',
        f'(allow file-read* (literal "{_q(home)}/.gitconfig") (literal "{_q(home)}/.CFUserTextEncoding"))',
        f'(allow file-read* file-write* (subpath "{_q(home)}/Library/Caches"))',
        # Documents: read is fine, nothing is ever written there.
        f'(deny file-write* (subpath "{_q(home)}/Documents"))',
    ]
    secret = " ".join(f'(regex #"^{_rx(h)}/.*{_rx(_ci_regex(rx.lstrip("/")))}")' for rx in _SECRET_FILES)
    lines.append(f"(deny file-read* file-write* {secret})")
    phi = [f'(regex #"^{_rx(h)}/.*{_rx(_ci_regex(w))}")' for w in _PHI_ANY]
    phi += [f'(regex #"^{_rx(h)}/.*{_rx(_ci_regex(w))}([^a-zA-Z0-9].*)?$")' for w in _PHI_END]
    phi += [f'(regex #"^{_rx(h)}/(.*[^a-zA-Z0-9])?{_rx(_ci_regex(w))}([^a-zA-Z0-9].*)?$")' for w in _PHI_BOUNDED]
    phi += [f'(regex #"^{_rx(h)}/(.*[^a-zA-Z0-9])?{_rx(_ci_regex(w))}")' for w in _PHI_BOUNDED_START]
    lines.append(f"(deny file-read* file-write* {' '.join(phi)})")
    extra = []
    for e in macfiles._extra_denies():
        e = e.strip().strip("/")
        if not e or '"' in e:
            continue
        if "/" in e:   # a path under home (deny.txt is read lower case; the sandbox matches case exactly)
            extra.append(f'(regex #"^{_rx(h)}/{_rx(_ci_regex(_esc(e)))}(/.*)?$")')
        else:
            extra.append(f'(regex #"^{_rx(h)}/(.*/)?{_rx(_ci_regex(_esc(e)))}(/.*)?$")')
    if extra:
        lines.append(f"(deny file-read* file-write* {' '.join(extra)})")
    blocked = sorted({str(Path(d) / c) for c in _BLOCKED_CMDS
                      for d in ("/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/local/bin", "/opt/homebrew/bin")})
    lines.append("(deny process-exec " + " ".join(f'(literal "{_q(b)}")' for b in blocked) + ")")
    return "\n".join(lines) + "\n"


def command_refused(command: str) -> str:
    """Why this command is not run, from its words alone (the sandbox enforces the same underneath)."""
    if not command.strip():
        return "there is no command"
    if "\n" in command.strip() and len(command) > 4000:
        return "it is too long to check"
    for word in _command_words(command):
        if word in _RUNS_TEXT:
            return "it runs text as a command, which cannot be checked first"
        if word in _BLOCKED_CMDS:
            return (f"it uses {word}, which this link never runs (deleting goes to the Trash with mac_files_write; "
                    "nothing quits apps, takes the screen or sends anything out)")
    for rx, why in _BLOCKED_PHRASES:
        if rx.search(command):
            return why
    if macfiles._PHI.search(command):
        return "it names something that may hold patient data, which never goes to Blatbot"
    if _SECRETISH.search(command):
        return "it names a secret (keys, tokens, credentials, .env)"
    if re.search(r"(~|\$HOME|\$\{HOME\}|" + re.escape(str(macfiles._home())) + r")/(Library|\.)", command):
        return "it reaches into ~/Library or a hidden folder in your home"
    if re.search(r"(~|\$HOME|\$\{HOME\}|" + re.escape(str(macfiles._home())) + r")/Documents\b", command):
        return "it reaches into Documents (read files there with mac_files; nothing is written there)"
    return ""


def _filter_output(text: str) -> Tuple[str, int]:
    kept, held = [], 0
    for ln in text.splitlines():
        if macfiles._PHI.search(ln) or _SECRETISH.search(ln):
            held += 1
            continue
        kept.append(ln)
    return "\n".join(kept), held


def _env(home: Path) -> Dict[str, str]:
    path = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    conda = home / "miniconda3" / "bin"
    if conda.is_dir():
        path.insert(0, str(conda))
    tmp = os.environ.get("TMPDIR") or "/tmp"
    return {"HOME": str(home), "PATH": ":".join(path), "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8",
            "TMPDIR": tmp, "USER": os.environ.get("USER") or home.name, "TERM": "dumb", "NO_COLOR": "1",
            "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat", "GIT_PAGER": "cat"}


def _sandbox_bin() -> str:
    """macOS's sandbox-exec, or "" (then nothing runs)."""
    return "/usr/bin/sandbox-exec" if Path("/usr/bin/sandbox-exec").exists() else ""


def op_run(args: Dict[str, Any]) -> Dict[str, Any]:
    command = str(args.get("command") or "")
    why = command_refused(command)
    if why:
        return {"ok": False, "reason": f"Not run, because {why}."}
    cwd, why = macfiles._resolve(args.get("cwd") or "~")
    if cwd is None:
        return {"ok": False, "reason": why}
    if not cwd.is_dir():
        return {"ok": False, "reason": f"{macfiles._show(cwd)} is not a folder."}
    sandbox = _sandbox_bin()
    if not sandbox:
        return {"ok": False, "reason": "Not run: this Mac has no sandbox-exec, and a command never runs without it."}
    try:
        timeout = int(args.get("timeout") or RUN_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        timeout = RUN_TIMEOUT_DEFAULT
    timeout = max(1, min(timeout, RUN_TIMEOUT_MAX))
    started = time.time()
    proc = subprocess.Popen([sandbox, "-p", sandbox_profile(), "/bin/zsh", "-f", "-c", command],
                            cwd=str(cwd), env=_env(macfiles._home()), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    timed_out = False
    try:
        out_b, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out_b, _ = proc.communicate()
    out = out_b.decode("utf-8", "replace")
    out, held = _filter_output(out)
    cut = len(out) > OUTPUT_MAX_CHARS
    if cut:
        out = out[:OUTPUT_MAX_CHARS]
    secs = round(time.time() - started, 1)
    head = (f"Ran in {macfiles._show(cwd)} ({secs} s): " +
            (f"stopped after {timeout} s" if timed_out else f"exit {proc.returncode}"))
    tail = []
    if cut:
        tail.append(f"(output cut at {OUTPUT_MAX_CHARS} characters)")
    if held:
        tail.append(f"({held} line(s) withheld: possible patient data or secrets)")
    body = out if out.strip() else "(no output)"
    return {"ok": not timed_out and proc.returncode == 0, "text": "\n".join([head, "", body] + tail),
            "reason": "" if (not timed_out and proc.returncode == 0) else head}


def _bare(name: str) -> str:
    name = name.strip().lower()
    return name[:-4] if name.endswith(".app") else name


def _find_app(name: str) -> Optional[Path]:
    want = _bare(name)
    for d in _APP_DIRS + (str(macfiles._home() / "Applications"),):
        try:
            for e in os.scandir(d):
                if e.name.endswith(".app") and _bare(e.name) == want:
                    return Path(e.path)
        except OSError:
            continue
    return None


def op_open(args: Dict[str, Any]) -> Dict[str, Any]:
    """Open a file in its app, or start an app, always in the background: never brought to the front."""
    app = str(args.get("app") or "").strip()
    raw = str(args.get("path") or "").strip()
    if not app and not raw:
        return {"ok": False, "reason": "Say which file (path) or which app to open."}
    if re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I):
        return {"ok": False, "reason": "Not opened: links are not opened on the Mac."}
    cmd = ["/usr/bin/open", "-g", "-j"]
    shown = ""
    if app:
        if _APP_REFUSED.search(app):
            return {"ok": False, "reason": f"Not opened: {app} is never started from here."}
        found = _find_app(app)
        if found is None:
            return {"ok": False, "reason": f"No app called {app} in Applications."}
        cmd += ["-a", str(found)]
        shown = found.name
    if raw:
        p, why = macfiles._resolve(raw)
        if p is None:
            return {"ok": False, "reason": why}
        if not p.exists():
            return {"ok": False, "reason": f"{macfiles._show(p)} does not exist."}
        if p.suffix.lower() in _EXEC_EXT or (p.is_file() and os.access(p, os.X_OK)):
            return {"ok": False, "reason": f"Not opened: {macfiles._show(p)} is a program or script, and opening it would run it."}
        if p.is_dir():
            return {"ok": False, "reason": f"Not opened: {macfiles._show(p)} is a folder (a Finder window would come to the front); list it with mac_files."}
        cmd.append(str(p))
        shown = macfiles._show(p) + (f" in {shown}" if shown else "")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return {"ok": False, "reason": f"macOS could not open {shown} ({(r.stderr or '').strip()[:200]})."}
    return {"ok": True, "text": f"Opened {shown} in the background (not brought to the front)."}


OPS = {"mkdir": op_mkdir, "write": op_write, "append": lambda a: op_write(a, append=True), "move": op_move,
       "copy": op_copy, "delete": op_delete, "run": op_run, "open": op_open}
FILE_OPS = ("mkdir", "write", "append", "move", "copy", "delete")
SHELL_OPS = ("run", "open")


def handle(req: Dict[str, Any]) -> Dict[str, Any]:
    """The Mac's answer to one request: {"ok", "reason"} plus "text" when it worked."""
    if not consent():
        return {"ok": False, "reason": "This Mac has not switched on changes from Blatbot (install_ccsend.sh with CONTROL=1)."}
    op = OPS.get(str(req.get("op") or ""))
    if op is None:
        return {"ok": False, "reason": f"Unknown operation {req.get('op')!r}."}
    try:
        res = op(dict(req.get("args") or {}))
    except PermissionError:
        res = {"ok": False, "reason": "macOS did not let the Mac link do that (Files and Folders or Full Disk Access is off for it)."}
    except Exception as exc:   # report, never swallow
        res = {"ok": False, "reason": f"The Mac could not do that ({exc})."}
    res.setdefault("reason", "")
    return res


# ---------------------------------------------------------------------------
# the gateway's side (the server)
# ---------------------------------------------------------------------------

def report(args: Dict[str, Any], allowed_ops: Tuple[str, ...]) -> str:
    """What a tool returns to the run: the Mac's text, or plainly why not."""
    args = dict(args or {})
    op = str(args.pop("action", "") or args.pop("op", "") or "").strip().lower()
    if op not in allowed_ops:
        return f"Say which action: {', '.join(allowed_ops)}."
    wait = WAIT_S if op == "run" else 90
    res = macfiles.request(op, args, wait, kind="control",
                           offline="The Mac is not connected right now (asleep, offline or its link is not running), so nothing was changed on it.")
    text = str(res.get("text") or "")
    if res.get("ok"):
        return text
    reason = str(res.get("reason") or "The Mac could not do that.")
    return f"{reason}\n\n{text}" if text and text not in reason else reason
