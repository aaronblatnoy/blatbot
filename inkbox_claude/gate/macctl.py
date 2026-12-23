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
the kernel, not just by a check of the command's words. Without sandbox-exec nothing runs. Output lines that may
concern patient data or look like secrets are withheld.

How far a command reaches is one of three levels (REACHES), and the kernel holds it there whatever the command's
words say. Nothing here tries to prove from its text that a command is harmless:
- look: nothing on this Mac can be changed but the command's own temp folder ($TMPDIR, one per task).
- folder: the same, plus writes inside one folder the same task made under ~/agent-files. The folder is checked by
  its device and inode, never through a link, and refused when a file in it is hard linked to somewhere else.
- home: writes anywhere in home, minus the refused places and ~/Documents.
look and folder are deny-by-default profiles (narrow_profile): no network, no sockets outside the temp folder, no
hard links, no talking to other programs or system services, and every process they start is ended when the command
ends. They come only through the "run_in" operation, which an older copy of this file does not know and refuses, so
a command asked to look only can never run wide; the answer names the level that was applied.

Stdlib only, so the same file runs inside the gateway (request side) and on the Mac (handle()).
"""

from __future__ import annotations
from inkbox_claude.instance import private as _private  # noqa: F401

import os
import re
import shutil
import secrets
import signal
import stat
import subprocess
import tempfile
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
OUTPUT_MAX_BYTES = 8_000_000            # read back from a narrow run's output file
RUN_TIMEOUT_DEFAULT = 60
RUN_TIMEOUT_MAX = 600
WAIT_S = RUN_TIMEOUT_MAX + 30
LOOK, FOLDER, HOME = "look", "folder", "home"
REACHES = (LOOK, FOLDER, HOME)
OWN_ROOT = "agent-files"                # a task's own folders are made in here, nowhere else
OWN_WALK_MAX = 100_000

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


def knows() -> Dict[str, Any]:
    """What this Mac says about itself with every heartbeat (ccsend.client): the levels it holds a command to, when
    changes are switched on here at all and there is a sandbox to hold them, and where home is."""
    if not consent() or not _sandbox_bin():
        return {}
    return {"reaches": list(REACHES), "home": str(macfiles._home())}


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

def _new_folder(p: Path) -> Optional[Path]:
    """The topmost folder under ~/agent-files that making folder `p` would bring into being, or None."""
    root = macfiles._home() / OWN_ROOT
    top = None
    for d in [p] + list(p.parents):
        if d == root or root not in d.parents:
            break
        if d.exists() or d.is_symlink():
            break
        top = d
    return top


def _made(top: Optional[Path]) -> Dict[str, Any]:
    """{"made": ...} for a folder this operation brought into being under ~/agent-files: its path from home and its
    device and inode, by which a later command in the same task may be let write in it (reach "folder")."""
    if top is None:
        return {}
    try:
        st = os.lstat(top)
    except OSError:
        return {}
    if not stat.S_ISDIR(st.st_mode):
        return {}
    return {"made": {"path": str(top.relative_to(macfiles._home())), "dev": st.st_dev, "ino": st.st_ino}}


def op_mkdir(args: Dict[str, Any]) -> Dict[str, Any]:
    p, why = _target(args.get("path"), "folder")
    if p is None:
        return {"ok": False, "reason": why}
    if p.exists():
        if p.is_dir():
            return {"ok": True, "text": f"{macfiles._show(p)} already exists."}
        return {"ok": False, "reason": f"{macfiles._show(p)} is a file, not a folder."}
    top = _new_folder(p)
    p.mkdir(parents=True)
    return {"ok": True, "text": f"Made the folder {macfiles._show(p)}.", **_made(top)}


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
    top = _new_folder(p.parent)
    p.parent.mkdir(parents=True, exist_ok=True)
    note = ""
    if p.exists() and not append:
        old = _to_trash(p)
        note = f" The previous version is in the Trash as {old.name}."
    with p.open("a" if append else "w", encoding="utf-8") as f:
        f.write(content)
    size = macfiles._size(p.stat().st_size)
    verb = "Added to" if append else "Wrote"
    return {"ok": True, "text": f"{verb} {macfiles._show(p)} ({size}).{note}", **_made(top)}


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
    # A folder something was moved into holds more than the task's own work: the gateway stops counting it as the
    # task's own (unless it came from that same folder).
    home = macfiles._home()
    return {"ok": True, "text": f"Moved {macfiles._show(src)} to {macfiles._show(dst)}.",
            "moved": {"from": str(src.relative_to(home)), "to": str(dst.relative_to(home))}}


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


def _refused_lines(home: str) -> List[str]:
    """The kernel's refusals every level shares: hidden folders in home and ~/Library, secret files, paths whose name
    may concern patient data, deny.txt. Written after the allows, so they win."""
    h = _esc(home)
    lines = [
        # Hidden folders in home and ~/Library: neither read nor written (git's own settings may be read).
        f'(deny file-read* file-write* (regex #"^{_rx(h)}/\\.") (subpath "{_q(home)}/Library"))',
        f'(allow file-read* (literal "{_q(home)}/.gitconfig") (literal "{_q(home)}/.CFUserTextEncoding"))',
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
    return lines


def _blocked_exec() -> str:
    blocked = sorted({str(Path(d) / c) for c in _BLOCKED_CMDS
                      for d in ("/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/local/bin", "/opt/homebrew/bin")})
    return "(deny process-exec " + " ".join(f'(literal "{_q(b)}")' for b in blocked) + ")"


_DEVICES = ('(literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty") (literal "/dev/dtracehelper") '
            '(regex #"^/dev/fd/")')


def sandbox_profile(tmp: str = "") -> str:
    """The kernel's rules for one run at the "home" level (later rules win in this language). `tmp` is the run's own
    temp folder: the only place whose sockets it may connect to."""
    home = str(macfiles._home())
    lines = [
        "(version 1)",
        "(allow default)",
        # Nothing goes out: no network, and no local socket but the run's own. A socket reaches a program that is not
        # in this sandbox (Docker, tmux, an ssh agent, an editor), which would do for the command what it may not.
        "(deny network-outbound)",
        *([f'(allow network-outbound (remote unix-socket (subpath "{_q(tmp)}")))'] if tmp else []),
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny job-creation)",
        "(deny signal (target others))",
        # Writes: home and the temp folders only.
        '(deny file-write* (subpath "/"))',
        f'(allow file-write* (subpath "{_q(home)}") (subpath "/private/tmp") (subpath "/private/var/folders") '
        f'{_DEVICES})',
    ]
    shared = _refused_lines(home)
    lines += shared[:2]
    lines.append(f'(allow file-read* file-write* (subpath "{_q(home)}/Library/Caches"))')
    # Documents: read is fine, nothing is ever written there.
    lines.append(f'(deny file-write* (subpath "{_q(home)}/Documents"))')
    lines += shared[2:]
    lines.append(_blocked_exec())
    return "\n".join(lines) + "\n"


# LibreOffice will not convert a document without these two services, even headless. Only its own signed program
# gets them, only at the "folder" level, never a script or anything else the command starts.
_OFFICE_PROGRAMS = ("/Applications/LibreOffice.app/Contents/MacOS/soffice",)
_OFFICE_SERVICES = ("com.apple.windowserver.active", "com.apple.coreservices.launchservicesd")


def _mark(token: str) -> Tuple[str, str]:
    """Two service names no program has: a narrow run may look up the first and not the second, which is how its
    processes are told from every other one on this Mac when it ends (_leftovers)."""
    return f"blatbot.run.{token}.a", f"blatbot.run.{token}.b"


def _parents(*paths: str) -> str:
    """The folders on the way to these paths, so a program can walk to them (their names and sizes, not what is in them)."""
    ups = sorted({str(d) for p in paths if p for d in Path(p).parents})
    return " ".join(f'(literal "{_q(d)}")' for d in ups)


def narrow_profile(tmp: str, folder: str = "", token: str = "") -> str:
    """The kernel's rules for a "look" run (no folder) or a "folder" run: everything is denied but what is listed."""
    home = str(macfiles._home())
    where = f'(subpath "{_q(tmp)}")' + (f' (subpath "{_q(folder)}")' if folder else "")
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow process-exec)",
        "(allow signal (target same-sandbox))",
        "(allow process-info* (target same-sandbox))",
        "(allow sysctl-read)",
        "(allow system-info)",
        # What mac_files may read, and the system's own files a program needs to start. Not other people's homes, other
        # disks, or the shared temp folders, where other programs leave their files.
        "(allow file-read*)",
        '(deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/tmp") (subpath "/private/var/tmp") '
        '(subpath "/private/var/folders"))',
        f'(allow file-read-metadata {_parents(home, tmp, folder)})',
        f'(allow file-read* (subpath "{_q(home)}") (subpath "{_q(tmp)}"))',
        f"(allow file-write* {where} {_DEVICES})",
        # Who a user id is: a lookup, nothing more.
        '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))',
        # Python's own locks and OpenMP's own registry, by their names; never another program's.
        '(allow ipc-posix-sem (ipc-posix-name-regex #"^/(mp-|loky-)"))',
        '(allow ipc-posix-shm* (ipc-posix-name-regex #"^/(psm_|__KMP_REGISTERED_LIB_)"))',
        # Sockets between the command's own processes, in its own temp folder. No network.
        f'(allow network-bind network-inbound (local unix-socket (subpath "{_q(tmp)}")))',
        f'(allow network-outbound (remote unix-socket (subpath "{_q(tmp)}")))',
    ]
    if folder:
        for prog in _OFFICE_PROGRAMS:
            for name in _OFFICE_SERVICES:
                lines.append(f'(allow mach-lookup (require-all (process-path "{_q(prog)}") (global-name "{name}")))')
    if token:
        lines.append(f'(allow mach-lookup (global-name "{_mark(token)[0]}"))')
    lines += _refused_lines(home)
    lines += [
        # Said again by name: macOS counts these apart from "default".
        "(deny nvram*)", "(deny system-privilege)", "(deny darwin-notification-post)",
        "(deny system-memorystatus-control)",
        # A hard link would be a second name for a file outside: writing to it would change that file.
        "(deny file-link)",
        # The two folders themselves stay where they are (what is inside them may come and go).
        f'(deny file-write-unlink file-write-create (literal "{_q(tmp)}")'
        + (f' (literal "{_q(folder)}")' if folder else "") + ")",
        f'(deny file-write* (subpath "{_q(home)}/Documents"))',
        _blocked_exec(),
    ]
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


def _env(home: Path, tmp: str = "") -> Dict[str, str]:
    path = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    conda = home / "miniconda3" / "bin"
    if conda.is_dir():
        path.insert(0, str(conda))
    env = {"HOME": str(home), "PATH": ":".join(path), "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8",
           "TMPDIR": tmp or os.environ.get("TMPDIR") or "/tmp", "USER": os.environ.get("USER") or home.name,
           "TERM": "dumb", "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat", "GIT_PAGER": "cat"}
    if tmp:
        # Where programs keep their caches and LibreOffice its settings and its socket: the run's own temp folder,
        # since their usual places in home are not writable from here. A command that names its own still wins.
        # Git reads without the owner's own settings, which may point into a folder refused here.
        env.update({"XDG_CACHE_HOME": f"{tmp}/cache", "MPLCONFIGDIR": f"{tmp}/mpl", "PYTHONPYCACHEPREFIX": f"{tmp}/pyc",
                    "npm_config_cache": f"{tmp}/npm", "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_GLOBAL": "/dev/null",
                    "OSL_SOCKET_PATH": tmp, "UserInstallation": f"file://{tmp}/office"})
    return env


def _sandbox_bin() -> str:
    """macOS's sandbox-exec, or "" (then nothing runs)."""
    return "/usr/bin/sandbox-exec" if Path("/usr/bin/sandbox-exec").exists() else ""


def _tmp_root() -> Path:
    return Path(f"/private/tmp/blatbot-{os.getuid()}")


def _task_tmp(key: str) -> Tuple[Optional[Path], str]:
    """The temp folder one task's commands share, readable and writable by this user only: (folder, why not)."""
    # Short: a socket's whole path may be 103 characters, and LibreOffice's own part of it is 61.
    name = re.sub(r"[^A-Za-z0-9_-]", "", str(key or ""))[:20] or secrets.token_hex(8)
    for d in (_tmp_root(), _tmp_root() / name):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        except OSError as exc:
            return None, f"its temp folder could not be made ({exc.strerror})"
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None, "its temp folder is not this link's own"
    return _tmp_root() / name, ""


def _own_folder(spec: Any) -> Tuple[Optional[Path], str]:
    """The folder a "folder" run may write in, checked on this Mac: (folder, why not). `spec` is what _made reported
    when the task made it. It must still be that very folder (device and inode), reached through no link, and hold no
    file that has a second name somewhere else (a hard link)."""
    spec = spec if isinstance(spec, dict) else {}
    raw = str(spec.get("path") or "")
    home = macfiles._home()
    root = home / OWN_ROOT
    p = home / raw
    if not raw or raw.startswith("/") or ".." in Path(raw).parts or root not in p.parents:
        return None, f"only a folder made in ~/{OWN_ROOT} can be written in this way"
    try:
        st = os.lstat(p)
    except OSError:
        return None, f"~/{raw} is not there"
    if p.resolve() != p or not stat.S_ISDIR(st.st_mode):
        return None, f"~/{raw} is a link to somewhere else"
    if (st.st_dev, st.st_ino) != (spec.get("dev"), spec.get("ino")):
        return None, f"~/{raw} is not the folder this task made"
    why = write_refused(p)
    if why:
        return None, why
    seen = 0
    for dirpath, dirnames, filenames in os.walk(p):
        for name in filenames:
            seen += 1
            if seen > OWN_WALK_MAX:
                return None, f"~/{raw} holds more than {OWN_WALK_MAX} files, too many to check"
            try:
                fst = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(fst.st_mode) and fst.st_nlink > 1:
                return None, f"a file in ~/{raw} is linked to a file elsewhere"
    return p, ""


def _sandbox_check() -> Any:
    """libSystem's sandbox_check(pid, operation, filter, ...): 0 when that process may, 1 when its sandbox says no."""
    import ctypes
    fn = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).sandbox_check
    fn.restype = ctypes.c_int
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]     # the name after these is variadic
    return fn


def _leftovers(token: str) -> List[int]:
    """The processes of this one narrow run that are still there, however they detached themselves: a sandbox is
    never shed, and only this run's lets the first marker name be looked up and not the second."""
    import ctypes
    fn = _sandbox_check()
    may, may_not = (n.encode() for n in _mark(token))
    global_name = 2 | 0x40000000            # SANDBOX_FILTER_GLOBAL_NAME, without a line in the system log
    out = subprocess.run(["/bin/ps", "-axo", "pid=,uid="], capture_output=True, text=True, timeout=10).stdout
    pids = [int(a) for a, u in (ln.split() for ln in out.splitlines() if len(ln.split()) == 2) if int(u) == os.getuid()]
    return [pid for pid in pids if pid != os.getpid()
            and fn(pid, b"mach-lookup", global_name, ctypes.c_char_p(may)) == 0
            and fn(pid, b"mach-lookup", global_name, ctypes.c_char_p(may_not)) == 1]


def _end_leftovers(token: str) -> bool:
    """End every process a narrow run left behind. True when none is left."""
    for _ in range(20):
        left = _leftovers(token)
        if not left:
            return True
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.05)
    return not _leftovers(token)


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


_WRITE_DENIED = re.compile(r"operation not permitted|permission denied|permissionerror|read-only file system|"
                           r"not writable|couldn.t communicate with a helper", re.I)


# Refusals every narrow run of these programs prints, with nothing missing from what it made.
_HARMLESS_DENIED = re.compile(r"^sandbox_extension_issue|nice\(\d+\) failed", re.I)


def op_run(args: Dict[str, Any], reach: str = HOME) -> Dict[str, Any]:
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
    tmp, why = _task_tmp(str(args.get("task") or ""))
    if tmp is None:
        return {"ok": False, "reason": f"Not run: {why}."}
    folder: Optional[Path] = None
    if reach == FOLDER:
        folder, why = _own_folder(args.get("folder"))
        if folder is None:
            return {"ok": False, "reason": f"Not run: {why}."}
    try:
        timeout = int(args.get("timeout") or RUN_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        timeout = RUN_TIMEOUT_DEFAULT
    timeout = max(1, min(timeout, RUN_TIMEOUT_MAX))
    started = time.time()
    timed_out, ended = False, True
    if reach == HOME:
        profile = sandbox_profile(str(tmp))
        proc = subprocess.Popen([sandbox, "-p", profile, "/bin/zsh", "-f", "-c", command],
                                cwd=str(cwd), env={**_env(macfiles._home()), "TMPDIR": str(tmp)}, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            out_b, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc.pid)
            out_b, _ = proc.communicate()
    else:
        token = secrets.token_hex(12)
        profile = narrow_profile(str(tmp), str(folder or ""), token)
        # To a file, not a pipe: a process it leaves behind must not keep this waiting before it is ended.
        with tempfile.TemporaryFile() as sink:
            proc = subprocess.Popen([sandbox, "-p", profile, "/bin/zsh", "-f", "-c", command],
                                    cwd=str(cwd), env=_env(macfiles._home(), str(tmp)), stdin=subprocess.DEVNULL,
                                    stdout=sink, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            _kill_group(proc.pid)
            ended = _end_leftovers(token)
            proc.wait()
            sink.seek(0)
            out_b = sink.read(OUTPUT_MAX_BYTES)
    out = out_b.decode("utf-8", "replace")
    out, held = _filter_output(out)
    cut = len(out) > OUTPUT_MAX_CHARS
    if cut:
        out = out[:OUTPUT_MAX_CHARS]
    secs = round(time.time() - started, 1)
    ok = not timed_out and proc.returncode == 0
    head = (f"Ran in {macfiles._show(cwd)} ({secs} s): " +
            (f"stopped after {timeout} s" if timed_out else f"exit {proc.returncode}"))
    tail = []
    if cut:
        tail.append(f"(output cut at {OUTPUT_MAX_CHARS} characters)")
    if held:
        tail.append(f"({held} line(s) withheld: possible patient data or secrets)")
    if not ended:
        tail.append("(a process it started could not be ended)")
    body = out if out.strip() else "(no output)"
    res = {"ok": ok, "text": "\n".join([head, "", body] + tail), "reason": "" if ok else head, "reach": reach}
    if reach != HOME and any(_WRITE_DENIED.search(ln) and not _HARMLESS_DENIED.search(ln) for ln in out.splitlines()):
        res["write_denied"] = True
    return res


def op_run_in(args: Dict[str, Any]) -> Dict[str, Any]:
    """A command at the level it names, never a wider one. A copy of this file from before the levels does not know
    this operation and refuses it."""
    reach = str(args.get("reach") or "")
    if reach not in REACHES:
        return {"ok": False, "reason": f"Not run: {reach or 'no level'} is not one of {', '.join(REACHES)}."}
    return op_run(args, reach)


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
       "copy": op_copy, "delete": op_delete, "run": op_run, "run_in": op_run_in, "open": op_open}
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
    return said(send(op, args))


def send(op: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """One operation to the Mac and its whole answer."""
    wait = WAIT_S if op in ("run", "run_in") else 90
    return macfiles.request(op, args, wait, kind="control",
                            offline="The Mac is not connected right now (asleep, offline or its link is not running), so nothing was changed on it.")


def said(res: Dict[str, Any]) -> str:
    """The Mac's answer as the run reads it: its text, or plainly why not."""
    text = str(res.get("text") or "")
    if res.get("ok"):
        return text
    reason = str(res.get("reason") or "The Mac could not do that.")
    return f"{reason}\n\n{text}" if text and text not in reason else reason
