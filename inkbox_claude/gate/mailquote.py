"""The email that triggered a prepared ask, shown on its card.

Aaron, 2026-12-09, with a card for a held email reply in front of him: "i'd like to see the email
when the proactive event is an email." The card's Why summarised what the person wrote; he wants to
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
KEEP = 6000          # the most of a body kept on an ask; a card shows far less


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


def clean_body(body: str) -> str:
    """The new words of one email: no quoted earlier replies, no long signature or disclaimer."""
    text = _ZERO_WIDTH.sub("", str(body or "").replace("\r\n", "\n").replace("\r", "\n"))
    if _HTML_RE.search(text):
        text = html_text(text)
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
    return text[:KEEP]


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
