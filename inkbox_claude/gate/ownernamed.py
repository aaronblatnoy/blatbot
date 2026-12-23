"""What the owner names in his own words reaches his own run.

The owner, 2026-12-12: when he names one of his own systems, his run already has access to it, and
the assistant has what his own Mac's sessions have; it never asks him to sign in to it.

Rules, all in code:

* named_reads(): the READ scopes whose own phrases ("my school email", "my school calendar", a
  connection's name) appear in his words. Never a write scope: a write still asks as it does today.
* Only for the owner's own request in his own chat (never someone else's, never a group). The
  callers check that; this module only reads words and scopes.
* add_to_run(): the scopes his answer to a run's question, or his follow-up to a running request,
  names are added to that run at once, recorded in status["owner_named_scopes"] so the run is
  continued with them (manager) and so mailbox_line() knows which mailbox he meant.
* signin_refusal(): a run may not ask him to sign in to, log in to, connect or grant a system the
  bot already has a connection for. The question is refused and the run is told to use the
  connection (request_access if it does not hold it yet). A system the bot has no connection for
  is still asked about, as one plain question.
* read_ask_refusal(): on his own request (and a request run on someone's roles), a run may not ask him
  whether to read something, or ask him to look something up in a system the bot is connected to. The
  run does the read (permhook grants his own reads in the run). A question about a change or a send is
  still asked.
* mailbox_line(): his own run is told which mailbox he named, to look there first and to name the mailbox an answer
  came from. It is never a refusal: a read of any of his connections runs, in every kind of run (2026-12-19). Until
  2026-12-23 it was one, read from the gateway's own prompt and the email inside it, and an app he has mail tools in
  counted as a mailbox: a run preparing a reply was refused the very mailbox the email had arrived in.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, List, Optional, Set

_SIGN_IN = re.compile(
    r"\b(?:sign(?:ing|ed)?[\s-]*(?:in|into|on)|log(?:ging|ged)?[\s-]*(?:in|into|on)|login|re-?connect|connect|"
    r"authori[sz]e|re-?auth\w*|grant\s+(?:me\s+)?access|give\s+(?:me\s+)?access|share\s+access|"
    r"open\s+(?:it\s+)?in\s+(?:a|your)\s+browser|link\s+(?:your|the)\s+account)\b", re.I)
_MAILBOX_SEARCH = re.compile(r"^search_(?:\w+_)?(?:gmail|emails?|mail|inbox)(?:_|$)", re.I)


def _scopes() -> Any:
    from . import scopes as sc
    try:
        from . import connections
        connections.apply()
    except Exception:  # noqa: BLE001 - the registry's own scopes still answer
        pass
    return sc


def named_scopes(text: str) -> List[str]:
    """Every scope (read or write) whose own phrase is in the words, as the schedules code reads them."""
    from .schedprop import _said_scopes
    try:
        return list(_said_scopes(text or ""))
    except Exception:  # noqa: BLE001
        return []


def named_reads(text: str) -> List[str]:
    """The read scopes his words name. Writes are never returned."""
    sc = _scopes()
    out: List[str] = []
    for name in named_scopes(text):
        spec = sc.SCOPES.get(name) or {}
        if name in sc.READ_SCOPES and spec.get("read", True) and name not in out:
            out.append(name)
    return out


def addable(names: Iterable[str]) -> List[str]:
    """Of these scopes, the ones a named-system grant may add: reads only."""
    sc = _scopes()
    return [n for n in names if n in sc.SCOPES and n in sc.READ_SCOPES]


def add_to_run(store: Any, req: Any, names: Iterable[str]) -> List[str]:
    """Add these read scopes to the request now; returns what was new. The request's status keeps
    them under owner_named_scopes (what he named, for the continuation and the mailbox rule)."""
    names = addable(names)
    have = list(getattr(req, "scopes", None) or [])
    status = dict(getattr(req, "status", None) or {})
    named = list(dict.fromkeys(list(status.get("owner_named_scopes") or []) + list(names)))
    new = [n for n in names if n not in have]
    if new:
        store.set_scopes(req.id, have + new)
    if named != list(status.get("owner_named_scopes") or []):
        fresh = store.get_request(req.id) or req
        status = dict(getattr(fresh, "status", None) or {})
        status["owner_named_scopes"] = named
        if new:
            status["owner_named_added"] = list(dict.fromkeys(list(status.get("owner_named_added") or []) + new))
        store.set_state(req.id, fresh.state, status=status)
    return new


def added_during(started: Any, fresh: Any) -> List[str]:
    """Scopes he named while this run was going that it did not start with."""
    start = set(getattr(started, "scopes", None) or [])
    added = list((getattr(fresh, "status", None) or {}).get("owner_named_added") or [])
    return [s for s in added if s not in start and s in (getattr(fresh, "scopes", None) or [])]


# ---------------------------------------------------------------------------
# Asking him to sign in to something the bot already has
# ---------------------------------------------------------------------------


def _loose_phrases() -> List[tuple]:
    """(phrase, scope) for every scope phrase, and the same phrase without a leading "my", so
    "sign into school email" is read as naming the scope "my school email" names."""
    sc = _scopes()
    out = []
    for name, syns in sc.SYNONYMS.items():
        for s in syns:
            s = str(s).lower().strip()
            if s:
                out.append((s, name))
                if s.startswith("my ") and len(s[3:].split()) >= 2:
                    # "school email" reads as "my school email"; a bare "calendar" names nothing.
                    out.append((s[3:], name))
    return sorted(out, key=lambda t: -len(t[0]))


def connected_systems(text: str) -> List[str]:
    """Scopes his question names whose tools this bot actually has (a connection in the registry)."""
    sc = _scopes()
    low = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    found: List[str] = []
    for phrase, name in _loose_phrases():
        if len(phrase) < 4:
            continue
        if re.search(r"(?<![\w])" + re.escape(phrase) + r"(?![\w])", low):
            spec = sc.SCOPES.get(name) or {}
            if spec.get("tools") and name not in found:
                found.append(name)
            low = low.replace(phrase, " ")
    for name in named_scopes(text):
        spec = sc.SCOPES.get(name) or {}
        if spec.get("tools") and name not in found:
            found.append(name)
    return found


def signin_refusal(question: str) -> str:
    """What the run is told when its question asks him to sign in to or connect a system this bot
    already has a connection for; "" when the question may be asked."""
    if not _SIGN_IN.search(question or ""):
        return ""
    names = connected_systems(question)
    if not names:
        return ""
    sc = _scopes()
    reads = [n for n in names if n in sc.READ_SCOPES] or names
    labels = ", ".join(sc.LABELS.get(n, n) for n in names)
    return ("Not asked. This assistant already has a connection for that (" + labels + "). Never ask him to "
            "sign in, log in, connect or grant it. Use its tools; if this run does not hold them yet, call "
            "request_access with " + ", ".join(reads) + " and carry on when it is granted. If the connection "
            "itself fails, say so in one plain line in your result.")


# ---------------------------------------------------------------------------
# Never asking him about a read (2026-12-15: "any read i want you should never ask for permission, you
# should just deliver it")
# ---------------------------------------------------------------------------

# "Should I check / may I read / want me to look through ...": permission for a read the run can just do.
_MAY_I_READ = re.compile(
    r"\b(?:(?:shall|should|may|can|could)\s+I|(?:do\s+you\s+)?want\s+me\s+to|(?:is\s+it\s+)?(?:okay|ok|alright|fine)"
    r"\s+(?:if\s+I|for\s+me\s+to|to))\s+(?:go\s+ahead\s+and\s+|first\s+)?(?:check|look|search|find|pull|read|open|"
    r"fetch|view|browse|scan|go\s+through|access|review|dig|grab)\b", re.I)
# "Can you check / forward / paste ...": him doing a read for the run in a system it is connected to.
_ASK_HIM_TO_READ = re.compile(
    r"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:check|look(?:\s+(?:at|in|up|through|for))?|search|find|"
    r"pull(?:\s+up)?|read|open|forward|paste|send\s+me|share|copy|dig\s+up|grab)\b", re.I)
# Words of a change or a send: a question that also asks about one of these is still asked.
_CHANGE_WORDS = re.compile(
    r"\b(?:send|sending|email\s+(?:him|her|them)|text|message|reply|post|publish|delete|remove|cancel|create|update|"
    r"change|edit|merge|deploy|schedule|book|pay|buy|purchase|invite\s+(?:him|her|them|everyone|the|a|an)|submit|"
    r"draft|write|make|add|move|rename|"
    r"approve|accept|decline|sign\s+up|order)\b", re.I)


def read_ask_refusal(question: str) -> str:
    """What the run is told when its question to the owner asks permission for a read, or asks him to look
    something up in a system this bot is connected to; "" when the question may be asked. A question that also
    asks about a change or a send is asked as before."""
    q = " ".join(str(question or "").split())
    if not q or _CHANGE_WORDS.search(q):
        return ""
    if _MAY_I_READ.search(q):
        return ("Not asked. A read never needs his yes: do it now with the tools this run holds. If it needs a "
                "system this run does not hold, call request_access with that system's read access and carry on "
                "when it is granted. Then answer with what you found.")
    if _ASK_HIM_TO_READ.search(q):
        names = connected_systems(q)
        if names:
            sc = _scopes()
            reads = [n for n in names if n in sc.READ_SCOPES] or names
            labels = ", ".join(sc.LABELS.get(n, n) for n in names)
            return ("Not asked. This assistant reads that itself (" + labels + "); never ask him to look it up. "
                    "Use its tools; if this run does not hold them yet, call request_access with "
                    + ", ".join(reads) + " and carry on when it is granted. If the connection itself fails, say so "
                    "in one plain line in your result.")
    return ""


# ---------------------------------------------------------------------------
# The mailbox he named
# ---------------------------------------------------------------------------


def named_mailboxes(req: Any) -> List[str]:
    """The names of the mailboxes his own words for this request named (his message, his answers and follow-ups): a
    connection whose own mail search it has, never an app that only mentions mail."""
    status = getattr(req, "status", None) or {}
    names = list(status.get("owner_named_scopes") or [])
    names += named_scopes(str(getattr(req, "original_message", "") or ""))
    sc = _scopes()
    return list(dict.fromkeys(sc.LABELS.get(n, n) for n in names if any(
        _MAILBOX_SEARCH.search(t.split("__", 2)[-1]) for t in (sc.SCOPES.get(n) or {}).get("tools") or [])))


def mailbox_line(req: Any) -> str:
    """For his own request's prompt: the mailbox he named, or "" when he named none."""
    named = named_mailboxes(req)
    if not named:
        return ""
    return (f"MAILBOX: he named {', '.join(named)}. Look there first. If it cannot be read, or an answer came from another "
            "mailbox, say so in one line, naming the mailbox.")


def owner_named_line(names: List[str]) -> Optional[str]:
    if not names:
        return None
    sc = _scopes()
    return "Added because he named it: " + ", ".join(sc.LABELS.get(n, n) for n in names) + "."
