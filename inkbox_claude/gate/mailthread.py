"""An email conversation as its mailbox shows it: which messages it has, in order, who wrote each one, when, and which
are only drafts.

Two reads give the facts, and each gives what the other lacks:

* a search with headers names each message's own id, its conversation's id and its labels, so "sent" is the mailbox's
  own label and never a guess (search_rows, sent_rows);
* the conversation read has every message in order, with its words, and marks the ones that are drafts, but carries no
  message ids (rows). A message is found in it by its Date and its sender (find), which the mailbox writes the same way
  in both reads.

A draft in a conversation looks exactly like a sent message (his name, a date, the words): anything that asks whether he
answered must leave drafts out, which is why this is one place.
"""
from __future__ import annotations

import re
from email.utils import getaddresses, parsedate_to_datetime
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

SAYS_MAX = 6000         # a message's own words, quotes and signature off: whole for almost every one
CUT = " [the rest is not shown]"

_HEAD = re.compile(r"(?m)^=== Message (\d+)([^\n]*?)===[ \t]*$")
_DRAFT = re.compile(r"\bDRAFT\b", re.I)
_SEARCH_FIELD = re.compile(r"^\s*(Subject|From|To|Cc|Date|Labels|Snippet|Thread ID)\s*:[ \t]*(.*)$", re.I)
_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg|tr)\s*(?:\[\d+\])?\s*:\s*)+", re.I)


def epoch(value: Any) -> float:
    """A Date header (or an ISO time) as epoch seconds; 0.0 when it is not a time."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            at = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return 0.0
    try:
        return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
    except (OverflowError, ValueError):
        return 0.0


def addresses(*values: Any) -> List[str]:
    """The addresses in these headers (a string, or a list of them), lower case, each once, in order."""
    flat: List[str] = []
    for v in values:
        flat += [str(x) for x in v] if isinstance(v, (list, tuple, set)) else [str(v or "")]
    out = [a.strip().lower() for _, a in getaddresses(flat) if "@" in a]
    return list(dict.fromkeys(out))


def subject_key(subject: Any) -> str:
    """A subject without its Re: and Fwd: prefixes, for telling whether two are the same."""
    return " ".join(_PREFIX.sub("", str(subject or "")).split()).casefold()


def _opening(body: str) -> str:
    from . import mailquote
    return clip(" ".join(mailquote.clean_body(body).split()), SAYS_MAX)


def clip(text: str, limit: int) -> str:
    """Words cut at a limit say so: what was left out may be what matters."""
    return text if len(text) <= limit else text[:limit].rstrip() + CUT


def rows(text: str) -> List[Dict[str, Any]]:
    """The messages of a conversation read, oldest first: {"id" ("" when the read gives none), "from" (address),
    "name", "at", "draft", "says"}. Raises ValueError when it is not a conversation: an answer that cannot be read is
    never taken as "nothing new"."""
    text = str(text or "").replace("\r\n", "\n")
    heads = list(_HEAD.finditer(text))
    out: List[Dict[str, Any]] = []
    if not heads:
        # The older rendering (and a JSON answer): one block per message, each with its own id.
        from .. import mailledger
        for r in mailledger.content_rows(text):
            labels = r.get("labels") or r.get("labelIds") or []
            names, addrs = _who(r.get("from"))
            out.append({"id": str(r.get("id") or r.get("message_id") or "").strip(), "from": addrs, "name": names,
                        "at": epoch(r.get("date")), "draft": "DRAFT" in str(labels).upper(),
                        "says": _opening(str(r.get("body") or ""))})
        return out
    declared = re.search(r"(?m)^Messages:\s*(\d+)\s*$", text[:heads[0].start()])
    # Only the numbered heads count: a line in a body that looks like one is not the next message.
    kept, want = [], 1
    for m in heads:
        if int(m.group(1)) == want:
            kept.append(m)
            want += 1
    if declared and int(declared.group(1)) != len(kept):
        raise ValueError("a conversation with messages missing")
    for i, m in enumerate(kept):
        block = text[m.end():kept[i + 1].start() if i + 1 < len(kept) else len(text)].lstrip("\n")
        head, _, body = block.partition("\n\n")
        field = {k.lower(): v.strip() for k, v in re.findall(r"(?m)^([A-Za-z-]+):[ \t]*([^\n]*)$", head)}
        if not field.get("from") or not epoch(field.get("date")):
            raise ValueError("a message without its sender or date")
        body = body.split("\n--- ATTACHMENTS ---\n", 1)[0]
        name, addr = _who(field["from"])
        out.append({"id": "", "from": addr, "name": name, "at": epoch(field["date"]),
                    "draft": bool(_DRAFT.search(m.group(2))), "says": _opening(body)})
    return out


def _who(header: Any) -> tuple:
    name, addr = next(iter(getaddresses([str(header or "")])), ("", ""))
    return " ".join(name.replace('"', "").split()), addr.strip().lower()


def find(conversation: List[Dict[str, Any]], *, mid: str = "", at: float = 0.0, who: str = "") -> Optional[int]:
    """Where one message is in a conversation: by its id, else by its exact time and sender. None when it is not there
    or more than one fits."""
    if mid:
        hit = [i for i, r in enumerate(conversation) if r["id"] == mid]
        if len(hit) == 1:
            return hit[0]
    if not at or not who:
        return None
    hit = [i for i, r in enumerate(conversation) if not r["draft"] and r["from"] == who.lower()
           and abs(r["at"] - at) < 1.0]
    return hit[0] if len(hit) == 1 else None


def search_rows(text: str) -> List[Dict[str, Any]]:
    """The messages of a search answer with headers: {"id", "thread_id", "subject", "from", "to", "date", "labels",
    "snippet"}. [] for an answer that says there are none; ValueError for one that cannot be read."""
    text = str(text or "")
    if re.match(r"\s*no messages", text, re.I) or re.search(r"found 0 messages", text, re.I):
        return []
    if text.lstrip().startswith(("{", "[")):
        from . import feeds
        out = []
        for m in feeds.rows(text, "messages"):
            labels = m.get("labels") or m.get("labelIds") or m.get("label_ids") or []
            out.append({"id": str(m.get("id") or m.get("message_id") or ""),
                        "thread_id": str(m.get("thread_id") or m.get("threadId") or ""),
                        "labels": [str(x).upper() for x in (labels if isinstance(labels, list)
                                                            else str(labels).split(","))],
                        **{k: str(m.get(k) or "") for k in ("subject", "from", "to", "date", "snippet")}})
    else:
        out = []
        for block in re.split(r"(?m)^\s*(?:\d+\.\s*)?Message ID:[ \t]*", text)[1:]:
            mid, _, rest = block.partition("\n")
            row: Dict[str, Any] = {"id": mid.strip(), "thread_id": "", "labels": [], "subject": "", "from": "",
                                   "to": "", "date": "", "snippet": ""}
            for line in rest.splitlines():
                m = _SEARCH_FIELD.match(line)
                if not m:
                    continue
                key, value = m.group(1).lower().replace("thread id", "thread_id"), m.group(2).strip()
                if key == "labels":
                    row["labels"] = [x.strip().upper() for x in value.split(",") if x.strip()]
                elif not row.get(key):
                    row[key] = value
            out.append(row)
    if not out or any(not r["id"] for r in out):
        raise ValueError("mail search has no identifiers")
    return out


def sent_rows(text: str) -> List[Dict[str, Any]]:
    """The messages of a search answer the mailbox itself labels sent. A draft, a scheduled message (Gmail labels it
    neither sent nor draft until it goes) and a message whose labels are not given are left out."""
    return [r for r in search_rows(text) if "SENT" in r["labels"] and "DRAFT" not in r["labels"]
            and "SCHEDULED" not in r["labels"]]


