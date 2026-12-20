"""No tracked file carries a personal detail: the repository is public.

A line fails when it holds an email address on a real domain (example.com, example.org, example.net,
example.edu and the .example, .test, .invalid and .localhost names are not real), a phone number outside the
555 range on a line about phones, a private or tailnet IP address, or a home folder path with a real-looking
user name; and, when a private term list exists on this machine (BLATBOT_PERSONAL_TERMS, default
~/.config/blatbot/personal-terms.txt: one regular expression per line), a line that matches any of its terms.
A key or token in a real provider's shape fails unless it says it is made up (FAKE, TESTONLY, a run of the
alphabet), and so does a machine name on a private network (a tailnet name). File and folder names are held
to the same rules as lines. A failure names the file, the line number and the kind, never what matched.

A third-party line that only looks like one of these (a hash in the lock file, a path in an upstream README,
an action version in CI) is listed in personal_details_allowlist.txt by file, kind and a hash of the line.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = Path(__file__).resolve().parent / "personal_details_allowlist.txt"

OK_DOMAIN = re.compile(r"(^|\.)(example\.(com|org|net|edu)|[a-z0-9-]+\.(example|test|invalid|localhost)"
                       r"|example|test|invalid|localhost)$", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
PHONE = re.compile(r"(?<![\d.])(?:\+?1[ .-]?)?\(?([2-9]\d{2})\)?[ .-]?(\d{3})[ .-]?(\d{4})(?![\d.])")
ABOUT_PHONES = re.compile(r"phone|tel|sms|\+1|call|text|whatsapp|imessage|number", re.I)
IP = re.compile(r"\b(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|192\.168|10\.\d{1,3})\.\d{1,3}\.\d{1,3}\b")
HOME = re.compile(r"/(?:Users|home)/(?!USER\b|user\b|you\b|me\b|runner\b|example\b|\$|\{|<|\*|~)[A-Za-z0-9._-]+")
# A key or token in the shape a real provider issues; a made-up one says so (FAKE, TESTONLY, a run of the alphabet).
SECRET = re.compile(r"(?<![A-Za-z0-9])(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|sk_live_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{30,}"
                    r"|github_pat_[A-Za-z0-9_]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"
                    r"|\d{8,10}:AA[A-Za-z0-9_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
MADE_UP = re.compile(r"fake|testonly|example|abcdefgh|1234567890|0000000000|x{8}", re.I)
# A machine's name on a private network (a tailnet name).
HOST = re.compile(r"\b[a-z0-9-]+\.(?:tail[0-9a-f]{4,}\.)?ts\.net\b", re.I)


def _terms() -> list:
    path = Path(os.path.expanduser(os.getenv("BLATBOT_PERSONAL_TERMS") or "~/.config/blatbot/personal-terms.txt"))
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(re.compile(line, re.I))
    return out


def _allowed() -> set:
    out = set()
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) == 3:
            out.add(tuple(parts))
    return out


def line_hash(line: str) -> str:
    return hashlib.sha1(line.strip().encode("utf-8")).hexdigest()[:12]


def kinds(line: str, terms: list) -> list:
    """What a line holds (term, email, phone, ip, home path), without saying what matched."""
    line = re.sub(r"\\[ntr]", " ", line)          # a word written right after an escaped line break
    out = []
    if any(t.search(line) for t in terms):
        out.append("term")
    if any(not OK_DOMAIN.search(m.group(1)) for m in EMAIL.finditer(line)):
        out.append("email")
    if ABOUT_PHONES.search(line) and any("555" not in (m.group(1), m.group(2)) for m in PHONE.finditer(line)):
        out.append("phone")
    if IP.search(line):
        out.append("ip")
    if HOME.search(line):
        out.append("home-path")
    if any(not MADE_UP.search(m.group(0)) for m in SECRET.finditer(line)):
        out.append("secret")
    if HOST.search(line):
        out.append("host")
    return out


def _tracked() -> list:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [f for f in out.decode("utf-8").split("\0") if f]


def test_no_tracked_file_holds_a_personal_detail():
    terms, allowed, found = _terms(), _allowed(), []
    for rel in _tracked():
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        for number, line in enumerate(text.split("\n"), 1):
            for kind in kinds(line, terms):
                if (rel, kind, line_hash(line)) not in allowed:
                    found.append(f"{rel}:{number}: {kind}")
    assert not found, "personal details in tracked files:\n" + "\n".join(found)


def test_no_tracked_file_name_holds_a_personal_detail():
    # A file or folder name is published like a line of text: a person's name in a path fails the same way.
    terms = _terms()
    found = [f"{rel}: {kind}" for rel in _tracked() for kind in kinds(rel, terms)]
    assert not found, "personal details in tracked file names:\n" + "\n".join(found)


def test_the_rules_catch_what_they_are_for():
    # Made-up values only; each built from parts so this file holds none of them whole.
    at = "@"
    assert kinds("write to sam" + at + "acme.co", []) == ["email"]
    assert kinds("write to sam" + at + "acme.example", []) == []
    assert kinds("phone +1 212 " + "736 4410", []) == ["phone"]
    assert kinds("phone +1 212 555 0100", []) == []
    assert kinds("peer " + "100.101" + ".2.3", []) == ["ip"]
    assert kinds("cwd /" + "Users/sam/project", []) == ["home-path"]
    assert kinds("cwd /" + "Users/user/project", []) == []
    assert kinds("hello\\nSam Rivera", [re.compile(r"(?<![A-Za-z])Sam Rivera")]) == ["term"]
    assert kinds("key sk-ant-" + "api03-Q7vR2mLk9TzW4pXs8NbY1cHd", []) == ["secret"]
    assert kinds("key sk-ant-" + "FAKEfakeFAKEfake0000", []) == []
    assert kinds("token 71234" + "56789:AAH3kq9ZtLm2Xw8RvB7nP4sY1cD6fG0jKeQ", []) == ["secret"]
    assert kinds("ssh sam-mini.tail1a2b3c" + ".ts" + ".net", []) == ["host"]
    assert kinds("Areas/People/Sam Rivera.md", [re.compile(r"(?<![A-Za-z])Sam Rivera")]) == ["term"]


def test_every_allowlisted_line_still_exists():
    # An entry whose line changed or went away is removed, so the list never covers a new line by accident.
    present = set()
    for rel, kind, digest in _allowed():
        path = ROOT / rel
        if path.is_file():
            for line in path.read_text(encoding="utf-8").split("\n"):
                if line_hash(line) == digest and kind in kinds(line, []):
                    present.add((rel, kind, digest))
    assert present == _allowed()
