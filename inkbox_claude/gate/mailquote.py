"""The email that triggered a prepared ask, shown on its card.

The owner, 2026-12-09: a card for a held email reply shows the email that triggered it. The card's Why summarised what the person wrote; he wants to
read what they actually wrote, to judge the draft against it.

A mail feed item (feeds.py) carries only the subject, the sender and the date. When a prepared ask
comes from one (prepare.MAIL_SOURCES), the message itself is read once at ask time, with the same
connection the prepare run used for that account, and kept on the ask (status.prepare.email), so a
card edited after a tap, a revision or a dry render never reads it again. Only that one message is
shown: its sender, when, its subject when it differs from the card's, and its body with the earlier
quoted replies and a long signature taken off.

Read only (one content read per ask), and nothing that the mail ledger would leave out
(accountledger.excluded) is kept.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from html.parser import HTMLParser
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

READ_TIMEOUT = 30


# ---------------------------------------------------------------------------------------------
# the body: plain text, without the earlier replies or a long signature
# ---------------------------------------------------------------------------------------------

class _Text(HTMLParser):
    _BREAK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table"}
    _SKIP = {"style", "script", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


_HTML_RE = re.compile(r"<\s*(?:html|body|div|p|br|table|span|td)\b", re.I)


def html_text(value: str) -> str:
    """A plain-text rendering of an HTML body."""
    parser = _Text()
    try:
        parser.feed(value)
        parser.close()
    except Exception:
        return html.unescape(re.sub(r"<[^>]+>", " ", value))
    text = "".join(parser.out).replace("\xa0", " ")
    return "\n".join(" ".join(line.split()) for line in text.split("\n"))


# The line that opens a quoted earlier message, in the forms the common mail apps write.
_QUOTE_HEAD = [
    re.compile(r"(?im)^[ \t>]*On\b[^\n]{0,300}?\bwrote:[ \t]*$"),
    re.compile(r"(?im)^[ \t>]*On\b[^\n]{0,200}\n[^\n]{0,200}\bwrote:[ \t]*$"),   # wrapped over two lines
    re.compile(r"(?im)^[ \t]*-{2,}\s*Original Message\s*-{2,}"),
    re.compile(r"(?im)^[ \t]*-{2,}\s*Forwarded message\s*-{2,}"),
    re.compile(r"(?im)^[ \t]*_{10,}[ \t]*$"),
    re.compile(r"(?im)^[ \t]*From:[^\n]+\n[ \t]*(?:Sent|Date):[^\n]+\n"),       # Outlook's header block
    re.compile(r"(?im)^[ \t]*Le\b[^\n]{0,200}\ba écrit[ \t]*:[ \t]*$"),
    re.compile(r"(?im)^[ \t]*Am\b[^\n]{0,200}\bschrieb[^\n]{0,80}:[ \t]*$"),
]
_SIG_DELIM = re.compile(r"(?m)^-- ?$")
_SENT_FROM = re.compile(r"(?im)^[ \t]*(?:Sent from my|Get Outlook for)\b[^\n]*$")
_DISCLAIMER = re.compile(
    r"(?im)^[ \t]*(?:\**\s*)?(?:CONFIDENTIAL(?:ITY)?(?: NOTICE)?|DISCLAIMER|This (?:e-?mail|message|"
    r"communication)(?: and any (?:files|attachments)[^\n]*)? (?:is|are|may) (?:intended|confidential|"
    r"privileged)|The information (?:contained )?in this (?:e-?mail|message))")
_SIGN_OFF = re.compile(
    r"(?im)^[ \t]*(?:best|best regards|kind regards|warm regards|regards|thanks|thank you|many thanks|"
    r"thanks so much|cheers|sincerely|all the best|talk soon|warmly|yours|respectfully)[ \t]*[,.!]?[ \t]*$")
_ZERO_WIDTH = re.compile(r"[​‌‍⁠﻿­]")


# A link a mail filter rewrote to pass through its own checker: shown as the address it stands for.
_REWRITTEN_V2 = re.compile(r"https?://urldefense(?:\.proofpoint)?\.com/v[12]/url\?u=([^&\s>\"']+)[^\s>\"']*", re.I)
_REWRITTEN_V3 = re.compile(r"https?://urldefense\.com/v3/__(.+?)__;[^\s>\"']*", re.I)
_REWRITTEN_SAFE = re.compile(r"https?://[\w.-]*safelinks\.protection\.outlook\.com/\?url=([^&\s>\"']+)[^\s>\"']*", re.I)
_MEET_QUERY = re.compile(r"(https://meet\.google\.com/[a-z0-9-]+)\?[^\s>\"']*", re.I)


def unwrap_links(text: str) -> str:
    """The text with every link a mail filter rewrote put back as the address it leads to."""
    from urllib.parse import unquote

    def v2(m: "re.Match[str]") -> str:
        return unquote(m.group(1).replace("-", "%").replace("_", "/"))

    out = _REWRITTEN_V2.sub(v2, str(text or ""))
    out = _REWRITTEN_V3.sub(lambda m: m.group(1), out)
    out = _REWRITTEN_SAFE.sub(lambda m: unquote(m.group(1)), out)
    return _MEET_QUERY.sub(r"\1", out)


# A calendar invite's email: the calendar's own headings, and the lines it adds under every invite.
_INVITE_END = re.compile(r"(?im)^[ \t]*(?:~~//~~|Invitation from Google Calendar\b|You are receiving this (?:email|courtesy)"
                         r"|Forwarding this invitation\b)")
_INVITE_MARK = re.compile(r"(?im)^[ \t]*(?:Invitation from Google Calendar\b|Join with Google Meet[ \t]*$)")
_INVITE_DROP = re.compile(r"(?i)^(?:Join by phone|More phone numbers|Reply for .{0,200}|View all guest info|"
                          r"Your attendance is optional\.?|Meeting link|Join with Google Meet)$")
_URL_RE = re.compile(r"https?://[^\s>\"']+")


def invite_text(text: str) -> str:
    """A calendar invite's email as labelled lines (When, Join, Note, Organizer, Guests), without the dial-in numbers
    and the calendar's own closing lines; "" when the text is no invite."""
    text = str(text or "")
    if not _INVITE_MARK.search(text):
        return ""
    end = _INVITE_END.search(text)
    blocks = [[ln.strip() for ln in b.split("\n") if ln.strip()]
              for b in re.split(r"\n[ \t]*\n", text[:end.start()] if end else text)]
    blocks = [b for b in blocks if b]
    if not blocks:
        return ""
    rows: list[tuple[str, str]] = []
    first = blocks[0]
    if len(first) > 1:
        rows.append(("When", ", ".join(first[1:])))
    notes: list[str] = []
    for b in blocks[1:]:
        head = b[0]
        if head == "Join with Google Meet" or (head.lower().startswith("meeting link") and len(b) > 1):
            url = next((m.group(0) for ln in b[1:] for m in [_URL_RE.search(ln)] if m), "")
            if url:
                rows.append(("Join", url))
        elif head == "Organizer":
            if len(b) > 1:
                rows.append(("Organizer", b[1]))
        elif head == "Guests":
            guests = [ln for ln in b[1:] if not _INVITE_DROP.match(ln) and not _URL_RE.match(ln)]
            if guests:
                rows.append(("Guests", ", ".join(guests)))
        elif _INVITE_DROP.match(head) or head.startswith(("(", "PIN:")):
            continue
        else:
            words = " ".join(ln for ln in b if not _INVITE_DROP.match(ln) and not _URL_RE.match(ln))
            if words:
                notes.append(words)
    order = {"When": 0, "Join": 1, "Note": 2, "Organizer": 3, "Guests": 4}
    rows += [("Note", n) for n in notes]
    rows.sort(key=lambda r: order[r[0]])
    return "\n".join(f"{label}: {value}" for label, value in rows)


_INVITE_SUBJECT = re.compile(r"(?i)^(?:updated[ \t]+)?invitation(?:[ \t]+with[ \t]+note)?:[ \t]*(.+?)(?:[ \t]+@[ \t].*)?$")


def invite_title(subject: str) -> str:
    """An invite's own title from its email subject: without the calendar's "Invitation:" opening and the time and
    address it adds after "@". The subject as it is when it is not an invite's."""
    subject = " ".join(str(subject or "").split())
    m = _INVITE_SUBJECT.match(subject)
    return m.group(1).strip() if m and m.group(1).strip() else subject


def invite_lines(text: str) -> list[tuple[str, str]]:
    """An invite's facts (invite_text) as (label, value) pairs, several notes joined; [] when the text is no invite."""
    rows: dict[str, str] = {}
    for line in invite_text(text).split("\n"):
        label, sep, value = line.partition(": ")
        if sep and value.strip():
            value = re.sub(r"[ \t]*[\u2013\u2014][ \t]*", " to ", value.strip()) if label == "When" else value.strip()
            rows[label] = (rows[label] + " " if label in rows else "") + value
    return list(rows.items())


def clean_body(body: str) -> str:
    """The new words of one email: no quoted earlier replies, no long signature or disclaimer."""
    text = _ZERO_WIDTH.sub("", str(body or "").replace("\r\n", "\n").replace("\r", "\n"))
    if _HTML_RE.search(text):
        text = html_text(text)
    text = unwrap_links(text)
    raw = text
    cut = len(text)
    for pat in _QUOTE_HEAD:
        m = pat.search(text)
        if m and m.start() < cut:
            cut = m.start()
    text = text[:cut]
    # Lines quoted with ">" are earlier messages too.
    text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith(">"))
    for pat in (_SIG_DELIM, _SENT_FROM, _DISCLAIMER):
        m = pat.search(text)
        if m and m.start() > 0:
            text = text[:m.start()]
    # A sign-off near the end keeps the name under it and drops a long block after that.
    lines = text.rstrip().split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if _SIGN_OFF.match(lines[i]) and i >= len(lines) - 25:
            tail = [ln for ln in lines[i + 1:] if ln.strip()]
            if len(tail) > 2:
                lines = lines[:i + 1] + tail[:1]
            break
    text = "\n".join(line.rstrip() for line in lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        # All of it looked quoted (a bare forward): the message as it came is better than nothing.
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(l.rstrip() for l in raw.split("\n"))).strip()
    return text          # whole: the card shows it whole (askcard), never a cut piece of it


# "On Fri, Dec 11, 2026 at 4:02 PM Name <addr> wrote:" (the time ends the date), else "On <date>, Name wrote:".
_WROTE_TIMED_RE = re.compile(r"(?is)^[ \t>]*On\s+(?P<when>.{3,200}?\d{1,2}:\d{2}(?:\s*[AP]\.?M\.?)?)[,\s]+"
                             r"(?P<who>.{0,200}?)\s*wrote:\s*$")
_WROTE_RE = re.compile(r"(?is)^[ \t>]*On\s+(?P<when>.{3,200}?),?\s+(?P<who>[^,\n]{0,200}?)\s*wrote:\s*$")
_ADDR_RE = re.compile(r"<?([\w.+-]+@[\w-]+(?:\.[\w-]+)+)>?")


def quoted_part(body: str) -> Dict[str, str]:
    """The earlier email a reply quotes, from its body: {"words", "name", "address", "when"} ("" for any part
    not there). The words are the quoted email's own, without the ">" marks and without what it in turn
    quoted; who and when come from its "On <when>, <name> <address> wrote:" line when there is one."""
    text = _ZERO_WIDTH.sub("", str(body or "").replace("\r\n", "\n").replace("\r", "\n"))
    if _HTML_RE.search(text):
        text = html_text(text)
    out = {"words": "", "name": "", "address": "", "when": ""}
    head = None
    for pat in _QUOTE_HEAD:
        m = pat.search(text)
        if m and (head is None or m.start() < head.start()):
            head = m
    if head is not None:
        rest = text[head.end():]
        line = head.group(0).replace("\n", " ").strip()
        wrote = _WROTE_TIMED_RE.match(line) or _WROTE_RE.match(line)
        if wrote:
            out["when"] = " ".join(wrote.group("when").split())
            who = " ".join(wrote.group("who").split())
            addr = _ADDR_RE.search(who)
            if addr:
                out["address"] = addr.group(1)
                who = _ADDR_RE.sub("", who).strip(" <>\"'")
            out["name"] = who.strip(" \"'")
    else:
        quoted = [ln for ln in text.split("\n") if ln.lstrip().startswith(">")]
        if not quoted:
            return out
        rest = "\n".join(quoted)
    lines = []
    for line in rest.split("\n"):
        stripped = line.lstrip()
        if stripped.startswith(">"):
            stripped = stripped[1:]
            if stripped.startswith(" "):
                stripped = stripped[1:]
        lines.append(stripped.rstrip())
    words = "\n".join(lines).strip()
    # Only the quoted email itself, not what it in turn quoted.
    out["words"] = clean_body(words) if words else ""
    return out


# ---------------------------------------------------------------------------------------------
# reading the message
# ---------------------------------------------------------------------------------------------

def message_ref(item: Dict[str, Any]) -> tuple[str, str, str]:
    """(server, account, message id) of the newest message of a mail item, or empty strings."""
    from . import prepare
    key = str(item.get("key") or "")
    server, _, mid = key.partition(":")
    if not server or not mid:
        return "", "", ""
    known, account = prepare.account_for(item)
    if known != server or not account:
        return "", "", ""
    return server, account, mid


async def _read(tool: str, args: dict) -> str:
    import os
    if os.environ.get("PYTEST_CURRENT_TEST"):
        # The unit suite never reads a real mailbox (tests pass their own reader).
        raise RuntimeError("no live mail read under the test suite")
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
        return str(await asyncio.wait_for(box.call(tool, args), READ_TIMEOUT))


async def fetch(item: Dict[str, Any], source: str, *, reader: Any = None) -> Optional[Dict[str, Any]]:
    """The newest message of a mail item: {"key", "from", "when", "subject", "body"}, or None when
    it cannot be read (the card then shows no email, as before)."""
    from .. import accountledger, mailledger
    server, account, mid = message_ref(item)
    if not server:
        return None
    tool = f"mcp__{server}__get_gmail_messages_content_batch"
    try:
        text = await (reader or _read)(tool, {"user_google_email": account, "message_ids": [mid],
                                                "format": "full", "body_format": "text"})
        rows = mailledger.content_rows(text)
    except Exception as exc:
        logger.warning("[mailquote] could not read the email for %s (%s)", source, type(exc).__name__)
        return None
    row = next((r for r in rows if str(r.get("id") or r.get("message_id") or "") == mid), rows[0] if rows else None)
    if not row or row.get("error"):
        return None
    sender = str(row.get("from") or item.get("detail") or "")
    subject = str(row.get("subject") or item.get("title") or "")
    body = clean_body(str(row.get("body") or ""))
    if accountledger.excluded("\n".join((sender, subject, body))):
        logger.info("[mailquote] the email for %s is not shown (excluded)", source)
        return None
    return {"key": str(item.get("key") or ""), "from": sender[:300],
            "when": str(row.get("date") or item.get("when") or "")[:80], "subject": subject[:300], "body": body}


async def attach(prepared: Dict[str, Any], source: str, *, reader: Any = None) -> Optional[Dict[str, Any]]:
    """Read the item's email once and keep it on the ask (prepared["email"]); a later card for the
    same message (an edit, a revision) reuses it. A child card of a several-write job gets none."""
    from . import prepare
    if source not in prepare.MAIL_SOURCES or prepared.get("parent"):
        return None
    item = prepared.get("item") or {}
    have = prepared.get("email") or {}
    if have and have.get("key") == str(item.get("key") or ""):
        return have
    email = await fetch(item, source, reader=reader)
    if email:
        prepared["email"] = email
    else:
        prepared.pop("email", None)
    return email
