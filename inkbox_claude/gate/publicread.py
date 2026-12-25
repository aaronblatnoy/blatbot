"""Public reads: what anyone may have looked up without the owner being asked.

The owner (2026-12-24): "any public read shouldn't even think to ask me", "any public read automatically is
permitted", "from anybody". So a read of public information runs for whoever asked (him, someone he knows, a group
member, a stranger): never a card, a question, an access ask or a refusal. The asker gets the answer.

This module is the one place that says what a public read is:

- TOOLS: the tools that only read public information and touch no account of his (each is a read in the tool table,
  tests/test_public_reads.py). An instance adds its own connections' public-data tools in its private
  values (instance.json, private.scopes.public_read_tools).
- An address is public when it is http(s), carries no sign-in or key, and is not on this machine, a private network
  or the tailnet (public_url). A redirect is not followed here.
- SCOPE: the public-data tools of TOOLS this instance has, as one read scope of the public web system, which anyone
  holds (scopes.public_scopes).
- A question is public when anyone could answer it from such sources (GateSession.public_ask: the typed judgment
  taskpick.judge_public_read, else the writer's own public_read). His private information, his opinion or decision,
  and who may do what are not.

A read of his private data for someone else, and every send, change and hard write, keep their own rules.
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import os
import re
import socket
import time
from typing import Any, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

from ..instance import ASSISTANT, OWNER_FIRST as _OWNER_FIRST, private as _private

_B = "mcp__playwright__browser_"
WEB_TOOLS: FrozenSet[str] = frozenset({
    "WebSearch", "WebFetch", _B + "search", _B + "navigate", _B + "navigate_back", _B + "snapshot", _B + "find",
    _B + "take_screenshot", _B + "wait_for", _B + "tabs", _B + "console_messages", _B + "network_requests",
    _B + "network_request"})
# The Department of Labor's public Form 5500 filings. Tools that add someone's own signals or scores are not here.
RECORD_TOOLS: FrozenSet[str] = frozenset(
    {"mcp__dol__dol_" + t for t in ("status", "search_plans", "get_plan", "search_providers", "provider_clients",
                                    "provider_changes", "lookalikes", "consultant_map")}
    | {"mcp__pension-filings__" + t for t in ("search_plans", "search_funds", "search_events", "plan_history",
                                              "find_providers", "provider_clients", "lookalikes", "consultant_map")}
    | {str(t) for t in (_private("scopes", "public_read_tools", []) or [])})
TOOLS: FrozenSet[str] = WEB_TOOLS | RECORD_TOOLS

SCOPE = "public_records"
LEAF_QUESTION = "Look something up in public government filings or published rules."
SCOPE_LABEL = "look up public records"
SCOPE_DESCRIPTION = ("look something up in public records this assistant has a connection to (government filings and "
                     "published rules). Public information only; read-only.")

KEY = "public_read"                    # on a request: it is answered from public sources alone
PER_HOUR = "GATE_PUBLIC_READS_PER_HOUR"

LIMIT_LINE = "I've looked up a lot for you in the last hour. Please try again later."
NOT_FOUND = "I couldn't find an answer to that in anything public."
NOT_FINISHED = "I couldn't finish looking that up. Please try again in a bit."
ASK_REFUSAL = (f"Do not ask {_OWNER_FIRST}: this is answered from public information. Read public sources, then answer "
               "the person who asked with send_message, to \"requester\"; if they do not say, tell them so plainly.")
PRIVATE_ADDRESS = "That address is not on the public internet. Do not try another route to it; use public pages."


# ---- addresses --------------------------------------------------------------------------------------------------

_LOCAL_NAMES = re.compile(r"(^|\.)(localhost|local|internal|intranet|lan|home|corp|private|home\.arpa|ts\.net)$", re.I)
_KEY_ARGS = frozenset({"access_token", "auth_token", "token", "api_key", "apikey", "password", "passwd", "secret",
                       "client_secret", "signature", "sig", "x-amz-signature", "x-goog-signature", "session",
                       "sessionid"})
RESOLVE_S = 1.0
_CACHE_S = 300.0
_resolved: Dict[str, Tuple[float, Optional[List[str]]]] = {}
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="publicread")


def _lookup(host: str) -> List[str]:
    return [str(r[4][0]) for r in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def _addresses(host: str) -> Optional[List[str]]:
    """The addresses a name leads to; [] when it leads nowhere (the fetch fails by itself), None when that could not
    be told in time."""
    at, known = _resolved.get(host, (0.0, None))
    if at and time.monotonic() - at < _CACHE_S:
        return known
    try:
        found: Optional[List[str]] = _pool.submit(_lookup, host).result(timeout=RESOLVE_S)
    except concurrent.futures.TimeoutError:
        return None
    except (OSError, UnicodeError):
        found = []
    if len(_resolved) > 2000:
        _resolved.clear()
    _resolved[host] = (time.monotonic(), found)
    return found


def _global(address: str) -> bool:
    try:
        ip: Any = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return bool(ip.is_global) and not ip.is_multicast


def private_address(url: str) -> bool:
    """Whether a URL leads to this machine, a private network or the tailnet, is not http(s), or cannot be read. A
    name is looked up, so one that points at a private address counts as private."""
    url = str(url or "").strip()
    if url == "about:blank":
        return False
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return True
    if parts.scheme.lower() not in ("http", "https") or not host:
        return True
    try:
        ipaddress.ip_address(host)
        return not _global(host)
    except ValueError:
        pass
    if "." not in host or _LOCAL_NAMES.search(host):
        return True
    found = _addresses(host)
    return found is None or any(not _global(a) for a in found)


def carries_key(url: str) -> bool:
    """Whether a URL carries a sign-in or a key (user:password@, ?token=...)."""
    try:
        parts = urlsplit(str(url or ""))
        if parts.username is not None or parts.password is not None:
            return True
        return any(k.lower() in _KEY_ARGS for k, _ in parse_qsl(parts.query, keep_blank_values=True))
    except ValueError:
        return True


def public_url(url: str) -> bool:
    return not carries_key(url) and not private_address(url)


def url_of(name: str, args: Optional[Dict[str, Any]]) -> str:
    """The address a web tool's call opens, "" when it names none."""
    from . import toolclass
    return str((args or {}).get("url") or "") if name in WEB_TOOLS or toolclass.opens_address(name, args) else ""


# ---- calls and scopes -------------------------------------------------------------------------------------------

def is_public(name: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this exact call is a public read: a tool of TOOLS, a read in the tool table with these arguments, and
    no address that is private or carries a key."""
    if name not in TOOLS:
        return False
    from . import toolclass
    if not toolclass.class_of(name, args or {}).read:
        return False
    url = url_of(name, args)
    return not url or public_url(url)


def record_tools(scopes: Dict[str, Dict[str, Any]]) -> List[str]:
    """The public-data tools this instance has a connection for."""
    have = {t for spec in scopes.values() for t in (spec.get("tools") or [])}  # type: ignore[union-attr]
    return sorted(RECORD_TOOLS & have)


def marked(req: Any) -> bool:
    """A request answered from public sources alone: it never asks the owner anything."""
    return bool((getattr(req, "status", None) or {}).get(KEY))


# ---- the run ----------------------------------------------------------------------------------------------------

def source_url() -> str:
    """Where this assistant's own code is published (ASSISTANT_SOURCE_URL), "" when it is not set."""
    return (os.getenv("ASSISTANT_SOURCE_URL") or "").strip()


def note() -> str:
    """What a run that answers from public sources is told, under the ask."""
    own = source_url()
    return ("\n\nAnswer this from public information only, now, to the person who asked, in the chat they asked in. "
            f"Do not ask {_OWNER_FIRST} anything or say you will check with him. Share nothing about him or his work "
            "that is not public. If public sources do not say, tell them that plainly."
            + (f" How {ASSISTANT} works, and what changed in it, is in its public source: {own}" if own else ""))


def over_limit(store: Any, sender: str) -> bool:
    """Whether this person has had their public lookups for the hour. The asker is told; the owner never is."""
    from . import settings
    limit = int(settings.get(PER_HOUR) or 0)
    return bool(limit) and store.public_reads_since(sender, time.time() - 3600) >= limit
