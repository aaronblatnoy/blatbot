"""An email on a card, laid out like an email: the one function every card that shows an email uses.

The owner, 2026-12-17, about a suggestion card that showed an arriving email as a subject line and one quoted
sentence: "i want the email formatted like an actual email with the to from subjects proper spacing all that shit."
So an email on a card (the original a card is about, and the draft a card offers to send) is laid out as

    From: Name <address>
    To: Name <address>, Name <address>
    Cc: Name <address>            (only when there is one)
    Date: Wed, Dec 17, 5:37 PM    (the owner's time zone)
    Subject: The subject

    The body, its paragraphs and line breaks as written.

one header per line (header names bold where the channel has bold), one blank line before the body. Every value
comes from the message's own fields as the connection gave them (`message`), never parsed back out of prose; a field
that is not there is left out, never invented. A thread shows its newest message only, with a last line saying how
many earlier messages are in the attached file. A draft has the same layout, From the account it goes out from and no
Date. When the email does not fit the card, the headers and the body up to the limit go on the card, cut at a
paragraph end, and the whole of it is in the attached file (`file_text`, the same layout, plain).

`render` gives the lines; `block` gives the card part: one expandable quote on Telegram, plain text elsewhere.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import channels

HEADERS = channels.EMAIL.original     # from the one table of channels
NO_SUBJECT = "(no subject)"           # what a card shows for an email draft that has none: the line is always there
BODY_MAX = 20_000          # characters of the newest body kept in a card's status (the whole is in its file)
CUT_LINE = "…"           # the last line of a body cut to fit (no file carries the rest: gate/cardspec.py)


# -- the message, as structured fields -------------------------------------------------------------------------

def _person(value: Any) -> List[List[str]]:
    """[[name, address], ...] from a field that is a string, a person object, a pair, or a list of them."""
    from email.utils import getaddresses
    out: List[List[str]] = []
    items = value if isinstance(value, list) else [value] if value not in (None, "") else []
    for v in items:
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (str, type(None))) for x in v):
            name, addr = str(v[0] or ""), str(v[1] or "")
            if name or addr:
                out.append([" ".join(name.split()), addr.strip()])
        elif isinstance(v, dict):
            inner = v.get("emailAddress") if isinstance(v.get("emailAddress"), dict) else v
            name = str(inner.get("name") or inner.get("display_name") or inner.get("displayName") or "")
            addr = str(inner.get("address") or inner.get("email") or inner.get("value") or "")
            if name or addr:
                out.append([" ".join(name.split()), addr.strip()])
        elif str(v or "").strip() and "@" not in str(v):
            out.append([" ".join(str(v).split()), ""])          # a name alone ("Dana Lee")
        elif str(v or "").strip():
            out.extend([" ".join(n.split()), a.strip()] for n, a in getaddresses([str(v)]) if n or a)
    return out


def message(*, frm: Any = None, to: Any = None, cc: Any = None, date: Any = "", subject: Any = "",
            body: Any = "") -> Dict[str, Any]:
    """One email as the fields a card shows, each from the message itself."""
    return {"from": _person(frm), "to": _person(to), "cc": _person(cc), "date": str(date or ""),
            "subject": " ".join(str(subject or "").split()), "body": str(body or "")}


def people(value: Sequence[Sequence[str]]) -> str:
    """"Name <address>, Name <address>" (a name alone, or an address alone, when that is all there is)."""
    out = []
    for p in value or []:
        name, addr = (list(p) + ["", ""])[:2]
        name, addr = str(name or "").strip(), str(addr or "").strip()
        if name and addr and name.casefold() != addr.casefold():
            out.append(f"{name} <{addr}>")
        elif name or addr:
            out.append(name or addr)
    return ", ".join(out)


def date_line(value: Any) -> str:
    """A message's date in the owner's time zone, as cards print times: "Wed, Dec 17, 5:37 PM". A date that cannot
    be read is shown as it came; none gives ""."""
    from email.utils import parsedate_to_datetime
    from .askcard import TZ
    if value in (None, ""):
        return ""
    dt: Optional[datetime] = None
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value) / (1000.0 if float(value) > 1e11 else 1.0), timezone.utc)
        else:
            s = str(value).strip()
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                dt = parsedate_to_datetime(s)
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError, IndexError):
        dt = None
    if dt is None:
        return " ".join(str(value).split())
    local = dt.astimezone(TZ)
    clock = local.strftime("%I:%M %p").lstrip("0")
    return f"{local.strftime('%a, %b')} {local.day}, {clock}"


def body_text(body: Any, *, newest_only: bool = True) -> Tuple[str, bool]:
    """(the body as written: paragraphs and line breaks kept, trailing spaces and runs of blank lines tidied,
    whether quoted earlier messages were folded away). `newest_only`: quoted earlier replies are folded (they are in
    the attached file)."""
    from . import cardrules, mailquote
    raw = cardrules.unescape(str(body or "")).replace("\r\n", "\n").replace("\r", "\n")
    if mailquote._HTML_RE.search(raw):
        raw = mailquote.html_text(raw)
    raw = mailquote.unwrap_links(raw)
    whole = re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in raw.split("\n"))).strip()
    if not newest_only:
        return whole, False
    invite = mailquote.invite_text(whole)
    if invite:
        # A calendar invite: its own facts as labelled lines, never the calendar's whole email.
        return invite, False
    newest = mailquote.clean_body(raw)
    folded = bool(newest) and len(newest) < len(whole) and any(p.search(raw) for p in mailquote._QUOTE_HEAD) or \
        any(line.lstrip().startswith(">") for line in raw.split("\n"))
    return (newest or whole), folded


# -- the layout ---------------------------------------------------------------------------------------------------

def header_lines(msg: Dict[str, Any], *, draft: bool = False) -> List[Tuple[str, str]]:
    """(name, value) of each header the message has, in the fixed order; a draft has no Date."""
    values = {"From": people(msg.get("from") or []), "To": people(msg.get("to") or []),
              "Cc": people(msg.get("cc") or []), "Date": "" if draft else date_line(msg.get("date")),
              "Subject": " ".join(str(msg.get("subject") or "").split())}
    return [(h, values[h]) for h in HEADERS if values[h]]


def _bold(name: str, where: str) -> str:
    if where != "telegram":
        return f"{name}:"
    from .. import telegram
    return telegram.BOLD[0] + f"{name}:" + telegram.BOLD[1]


def _cut_at_paragraph(body: str, room: int) -> str:
    """The body up to `room` characters, cut at the end of a paragraph (else of a line, else of a sentence or word)."""
    from . import cardrules
    if len(body) <= room:
        return body
    paragraphs = body.split("\n\n")
    kept: List[str] = []
    for p in paragraphs:
        if len("\n\n".join(kept + [p])) > room:
            break
        kept.append(p)
    if kept:
        return "\n\n".join(kept)
    lines: List[str] = []
    for line in paragraphs[0].split("\n"):
        if len("\n".join(lines + [line])) > room:
            break
        lines.append(line)
    if lines:
        return "\n".join(lines)
    return cardrules.shorten(paragraphs[0], max(40, room))[0]


def render(msg: Dict[str, Any], where: str = "plain", *, draft: bool = False, earlier: int = 0,
           limit: int = 0, newest_only: bool = True) -> Tuple[str, bool]:
    """(the email laid out for a card, whether its body was cut to fit `limit` characters). `earlier`: how many
    earlier messages of its thread are in the attached file (said on its last line)."""
    heads = [f"{_bold(h, where)} {v}" for h, v in header_lines(msg, draft=draft)]
    body, folded = body_text(msg.get("body"), newest_only=newest_only)
    cut = False
    if limit:
        room = limit - sum(len(h) + 1 for h in heads) - 160
        shown = _cut_at_paragraph(body, max(200, room))
        cut = shown != body
        body = shown
    tail: List[str] = []
    if cut:
        tail.append(CUT_LINE)
    parts = ["\n".join(heads)] if heads else []
    parts.append(body or "(no text)")
    if tail:
        parts.append("\n".join(tail))
    return "\n\n".join(parts), cut


def block(msg: Dict[str, Any], where: str, **kw: Any) -> str:
    """The email as one card part, as plain lines (header names bold on Telegram): never a quoted block."""
    text, _ = render(msg, where, **kw)
    return text


def file_text(msg: Dict[str, Any], earlier: Optional[List[Dict[str, Any]]] = None, *, draft: bool = False,
              most: int = 200_000) -> str:
    """The whole email as it is attached, in the same layout (plain): the message with its full body as received,
    then each earlier message of its thread, newest first."""
    text, _ = render(msg, "plain", draft=draft, newest_only=False)
    rest = [m for m in (earlier or []) if m]
    if rest:
        text += "\n\n\n---- Earlier in this thread, newest first ----"
        for m in rest:
            part = "\n\n\n" + render(m, "plain", newest_only=False)[0]
            if len(text) + len(part) > most:
                text += "\n\n(older messages left out)"
                break
            text += part
    return text[:most]


def kept(msg: Dict[str, Any]) -> Dict[str, Any]:
    """The message as a card's status keeps it (its body within BODY_MAX: the whole is in the attached file)."""
    out = dict(msg)
    out["body"] = str(out.get("body") or "")[:BODY_MAX]
    return out


# -- a draft ---------------------------------------------------------------------------------------------------

def from_call(args: Dict[str, Any], *, account: str = "") -> Dict[str, Any]:
    """A held email call's draft as a message: From the account it goes out from, its To, Cc, Subject and body."""
    args = args or {}
    sender = args.get("from") or args.get("from_address") or args.get("user_google_email") or account
    body = args.get("body") or args.get("content") or args.get("text") or args.get("message") or ""
    if not body:
        # A tool that takes its words as HTML only (askcard.HTML_BODY_ARGS): the text they read as.
        from . import askcard
        body = askcard.html_text(next((args[k] for k in askcard.HTML_BODY_ARGS if isinstance(args.get(k), str)
                                       and args[k].strip()), ""))
    return message(frm=sender, to=args.get("to") or args.get("recipients"), cc=args.get("cc"),
                   subject=args.get("subject") or "", body=body)


def reply_to(original: Dict[str, Any], body: str) -> Dict[str, Any]:
    """A proposed reply to an email, as a message: to its sender, Re: its subject, from the one mailbox it was sent
    to (left out when it went to more than one, never guessed)."""
    from . import cardrules
    subject = cardrules.bare_subject(original.get("subject") or "")
    to = list(original.get("to") or [])
    return message(frm=to if len(to) == 1 else None, to=original.get("from"), subject=f"Re: {subject}" if subject
                   else "", body=body)
