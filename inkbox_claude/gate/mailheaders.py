"""A mail call's reply headers exactly as Gmail needs them.

2026-12-12: a held reply-all carried in_reply_to as "&lt;id@host&gt;", entity-escaped. The gateway
stores and performs held calls exactly as the run gave them (store.hold_prepared_call keeps the
arguments as JSON, and nothing between there and the mail tool changes them), and the Gmail MCP
prints Message-IDs with real angle brackets, so the run wrote it that way. A reply header with
entities in it threads nowhere. Before any mail call is performed or drafted, "&lt;", "&gt;" and
"&amp;" in in_reply_to and references are read as the characters they stand for, and a reply on a
thread that names no recipient is made reply all (thread_reply_all, 2026-12-21: what its card says);
nothing else in the call is touched (the body is the owner's words as he approved them).
"""

from __future__ import annotations

import re
from typing import Any, Dict

HEADER_KEYS = ("in_reply_to", "references")
_ENTITY_RE = re.compile(r"&(?:lt|gt|amp);", re.I)
_ENTITIES = {"&lt;": "<", "&gt;": ">", "&amp;": "&"}


def _mail_tool(tool: str) -> bool:
    short = str(tool or "").rsplit("__", 1)[-1].lower()
    return any(w in short for w in ("gmail", "mail", "email", "draft", "reply"))


def _unescape(value: Any) -> Any:
    if isinstance(value, str):
        # Repeatedly, so a doubly escaped "&amp;lt;" also ends as "<".
        prev = None
        while prev != value and _ENTITY_RE.search(value):
            prev, value = value, _ENTITY_RE.sub(lambda m: _ENTITIES[m.group(0).lower()], value)
        return value
    if isinstance(value, list):
        return [_unescape(v) for v in value]
    return value


# The mail tools that take reply_all: it derives the recipients from the thread (To the sender, Cc the others,
# never the account itself). Defaults to false.
REPLY_ALL_TOOLS = ("send_gmail_message", "draft_gmail_message")
_RECIPIENT_KEYS = ("to", "cc", "bcc", "recipients", "to_email")


def thread_reply_all(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The owner, 2026-12-21: "default should be reply all." A reply on a thread (thread_id, not a forward) that names
    no recipient at all is reply all: reply_all is set, so the call does what its card says ("reply all", from
    askcard.email_people). A call that names its own recipients is never changed: the server would add Cc people its
    card does not list. The same object when nothing changes."""
    if not isinstance(args, dict) or str(tool or "").rsplit("__", 1)[-1] not in REPLY_ALL_TOOLS:
        return args
    if not str(args.get("thread_id") or "").strip() or args.get("forward_message_id") or args.get("reply_all") is True:
        return args
    if any(str(args.get(k) or "").strip() for k in _RECIPIENT_KEYS):
        return args
    return {**args, "reply_all": True}


def clean(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The call's arguments with its reply headers unescaped, and a thread reply that names no one made reply all
    (thread_reply_all); the same object when nothing changes."""
    args = thread_reply_all(tool, args)
    if not isinstance(args, dict) or not _mail_tool(tool) or not any(k in args for k in HEADER_KEYS):
        return args
    fixed = {k: _unescape(args[k]) for k in HEADER_KEYS if k in args}
    if all(fixed[k] == args[k] for k in fixed):
        return args
    return {**args, **fixed}
