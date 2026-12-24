"""What a run prepared from an arriving email may use: the systems the work it asks for needs, as far as a proven,
trusted sender may use them, and never a way to send data out while it reads what someone else wrote.

The owner, 2026-12-18, about a card for an email that asked for work a tool of the assistant's does (a title changed
on a website) and that came without that write: "what happened to the suggested writes? that's a must have." A run
prepared from an arriving email had that mailbox's scopes and memory, stored files and the web (prepare.scopes_for),
so it could not hold the site's own call.

An email is written by someone else, and the run reads it before the owner has seen anything. Writes are held for
his tap, so the way data could leave is the web. The principle: a run that reads an email someone else wrote never
has both private reads and a way to fetch an address, unless the sender is proven and trusted. So:

* who sent it (`sender_of`): the From address. An automated sender or no address is nobody. His own address is one
  on his own people record or his own accounts (originals.owner_addresses) that is not the address of a mailbox the
  assistant watches (`watched_addresses`: those are shared inboxes other people send from). Anyone else is resolved
  exactly as an email to the assistant's own address is (a GateSession in email mode: store.trust_for on the
  address): a person who holds a role here. Anyone else whose message passes the check below is someone he has dealt
  with (`dealt_with`: a kept contact, someone he has written to, or someone he has a calendar event with), or not on
  record: nobody he has ever dealt with. (On 2026-12-23 a colleague he writes to and had met that afternoon was "not
  on record", because only holding a role here counted.) Having dealt with him opens no system and no web: it means
  their later email may replace the card waiting on their earlier one (`may_replace`), and that they are named.
* proven (`proven`, `check_auth`): his own address and a person on record count as that person only when the
  message itself passed the receiving mail system's own sender check for the From domain. The message's headers are
  read by code through the mailbox's own read tool (raw form), and only the topmost authentication result, the one
  the receiving provider added, is parsed: DMARC pass for the From domain, or DKIM pass for the From domain. No
  header, a fail, a soft result, a result from anyone but that provider, a pass for another domain, two From lines or
  a read error: not proven, treated as not on record.
* what the work needs (`needed`): the scope decision a chat request gets (GateSession.jev_scopes, strict: the scope
  tree on the work's words), on the work the one decision on the item named (its action, else the task of work that
  is not a plain reply). Asked only for a proven, trusted sender, and never with words that may concern patient
  information (arrive._withheld's rule).
* the run's scopes (`access`):
    - an unknown, unproven, not-on-record or automated sender, or one he has only dealt with: the mailbox's scopes, memory and stored files, and NO
      scope that can fetch an address (`fetching_scopes`, from the registry's own marks: the public web system's
      scopes and every scope with a web or browser tool); the executor also leaves the default web tools out
      (`cut_fetching`);
    - a proven sender on record (his own address or a person with roles) whose work needs nothing more, or whose
      roles cover none of it: today's set, web included;
    - the same whose work needs the web: not widened (the card's work button stays the generic hand-off, which runs
      after his tap under his authority, and says so in one line); today's set;
    - the same with something added: the mailbox's scopes plus what the work needs that they may use (his own
      address: all of it; a person: own_access "inside", exactly as if they had asked in chat), and no web for that
      run. Never an owner-only, explicit-only or no-automatic scope, nor the assistant's own settings, for anyone.
* nothing is written: every write the run makes is held (permhook) and is a button on the email's one card; the
  press rule for sends (gate/sendpress.py) is untouched. His own address, proven (`owner_asked`), is him asking: its
  run gets no reply drafted unless his email asks for one, and still carries out no write before his tap;
* the run is told who sent it, in one line from this record (`sender_line`).
* the record (KEY on the prepare status) and one log line say what was added and why, in plain words; a later message
  in the thread from another address takes the added scopes and the web away (`keep_on_fold`).
"""
from __future__ import annotations

import logging
import re
from email.utils import getaddresses, parseaddr
from typing import Any, Dict, List, Optional, Tuple

from . import ownertext

logger = logging.getLogger(__name__)

KEY = "work_scopes"              # prepare status: who sent it, proven or not, what was added, whether the web is cut
OWNER = "the owner's own address"
NOT_CONFIRMED = "the sender could not be confirmed"
NOT_ON_RECORD = "the sender is not on record"
HOLDS_NO_ROLE = "the sender holds no role here"
AUTOMATED = "an automated sender"
NO_ADDRESS = "no sender address"
NO_JUDGMENT = "the scope decision is not available"
NOTHING_MORE = "the work needs nothing beyond the mailbox"
NEEDS_WEB = "the work needs the web"
OTHER_SENDER = "a later message in the thread is from someone else"
WITHHELD = "its words may concern patient information, so they are not sent to the scope decision"
ROLES_SHORT = "{who}'s roles do not let them {what}"
# The receiving system whose sender check counts, by the mail tools a mailbox is read with. Only Google mailboxes are
# read by code today (gate/mailquote.py).
PROVIDER_CHECK = {"gmail": "mx.google.com"}


# -- the scopes that can fetch an address ------------------------------------------------------------------------

_BUILTIN_FETCH = ("WebSearch", "WebFetch")


def _fetching_tool(tool: str) -> bool:
    from .cardtemplates import is_web
    return str(tool or "") in _BUILTIN_FETCH or is_web(tool)


def fetching_scopes() -> List[str]:
    """Every scope that can fetch an address, from the registry's own marks: the scopes of the public web system
    (scopes.PUBLIC_SYSTEM: its always and leaf grants) and every scope that lists a web or browser tool."""
    from .scopes import PUBLIC_SYSTEM, SCOPES
    from .workscope import system_scopes
    out = [s for s in system_scopes(PUBLIC_SYSTEM) if s in SCOPES]
    out += [name for name, spec in SCOPES.items() if any(_fetching_tool(t) for t in spec.get("tools") or [])]
    return list(dict.fromkeys(out))


def no_web(req: Any) -> bool:
    rec = ((getattr(req, "status", None) or {}).get("prepare") or {}).get(KEY)
    return bool(isinstance(rec, dict) and rec.get("no_web"))


def cut_fetching(req: Any, tools: List[str]) -> List[str]:
    """The tools a prepared run is started with (executor): without any that can fetch an address when its record
    says so, the default web tools included (scopes.tools_for adds them to every run)."""
    if not no_web(req):
        return list(tools)
    cut = {t for s in fetching_scopes() for t in (_scope_tools(s))}
    return [t for t in tools if t not in cut and not _fetching_tool(t)]


def _scope_tools(scope: str) -> List[str]:
    from .scopes import SCOPES
    return list((SCOPES.get(scope) or {}).get("tools") or [])


# -- who sent it ---------------------------------------------------------------------------------------------------

def address_of(text: Any) -> str:
    _name, addr = parseaddr(str(text or ""))
    addr = addr.strip().lower()
    return addr if "@" in addr else ""


def watched_addresses() -> set:
    """The addresses of the mailboxes the assistant watches (feedspecs.MAIL_ACCOUNTS, their accounts resolved as
    feeds.accounts resolves them): shared inboxes other people also send from, never the owner by themselves."""
    out = set()
    try:
        from . import feeds, feedspecs
        from .scopes import ORG_ACCOUNT, OWNER_ACCOUNT
        known = {"owner": OWNER_ACCOUNT, "org": ORG_ACCOUNT}
        for a in feedspecs.MAIL_ACCOUNTS:
            if isinstance(a, dict):
                out.update(str(a.get(k) or "") for k in ("address", "email"))
                out.add(str(known.get(a.get("account"), a.get("account")) or ""))
        out.update(acct for _server, acct in feeds.accounts())
    except Exception:  # noqa: BLE001 - unreadable: every address of his is still checked against what was read
        logger.warning("[arrive] the watched mailboxes could not be read", exc_info=True)
    return {a.strip().lower() for a in out if "@" in str(a or "")}


def owner_personal(store: Any) -> set:
    """His own addresses that are not a watched mailbox's address (originals.owner_addresses less watched_addresses)."""
    from . import originals
    try:
        mine = originals.owner_addresses(store)
    except Exception:  # noqa: BLE001 - unreadable: nobody is taken for him
        logger.warning("[arrive] his own addresses could not be read", exc_info=True)
        return set()
    return set(mine) - watched_addresses()


def _session(manager: Any, address: str) -> Any:
    """The sender as an email to the assistant's own address would make them: a GateSession in email mode. Email is
    never the approver's verified channel (GateSession.is_approver), so this can only ever be held to their roles."""
    from .manager import GateSession
    s = GateSession(f"mailwork:{address}", manager)
    s.mode = "email"
    s.reply_meta = {"sender": address}
    return s


def _claimed(manager: Any, item: Dict[str, Any]) -> Dict[str, Any]:
    """Who the From line says it is, before any proof: {"kind": "owner" | "person" | "unknown" | "nobody", ...}."""
    from . import peopleindex
    addr = address_of(item.get("detail") or item.get("from") or item.get("sender"))
    if not addr:
        return {"kind": "nobody", "address": "", "who": NO_ADDRESS}
    if peopleindex.is_automated_email(addr):
        return {"kind": "nobody", "address": addr, "who": AUTOMATED}
    if addr in owner_personal(manager.store):
        return {"kind": "owner", "address": addr, "who": OWNER}
    s = _session(manager, addr)
    trust = s.trust()
    person = ownertext.one_line(str(trust.get("person") or ""), 80)
    if not person:
        return {"kind": "unknown", "address": addr, "who": NOT_ON_RECORD}
    role = ownertext.one_line(str(trust.get("role") or ""), 80)
    return {"kind": "person", "address": addr, "who": f"{person} ({role})" if role else person,
            "person": person, "role": role, "session": s}


# -- someone he has dealt with ---------------------------------------------------------------------------------------

DEALT_DAYS = (365, 60)           # how far back and ahead a shared calendar event counts


async def dealt_with(manager: Any, item: Dict[str, Any], address: str, *, reader: Any = None) -> str:
    """How he has dealt with this address, in words, "" when he never has: a contact kept for a person; mail he sent to
    it (each of his mailboxes, the one this email came to first); a calendar event they share that he made or accepted
    (an invitation he never answered is only something a stranger sent). Read by code; a read that fails finds
    nothing."""
    from . import feeds, mailquote, mailthread, meetlinks
    import time
    from datetime import datetime, timezone
    address = str(address or "").strip().lower()
    if not address or not re.fullmatch(r"[^\s@\"'(){}<>:]+@[^\s@\"'(){}<>:]+", address):
        return ""
    if address in watched_addresses():
        return ""                    # a mailbox the assistant reads: whoever sends from it is not known by it
    contact = manager.store.find_contact("email", address)
    if contact and contact.get("person_id"):
        return "a contact"
    read = reader or _read_raw
    here = str(item.get("key") or "").partition(":")[0]
    try:
        boxes = sorted(feeds.accounts(), key=lambda a: a[0] != here)
        here_ref = mailquote.message_ref(item)
        if here_ref[0] and (here_ref[0], here_ref[1]) not in boxes:
            boxes.insert(0, (here_ref[0], here_ref[1]))
        calendars = sorted(feeds.accounts(calendar=True), key=lambda a: a[0] != here)
    except Exception:  # noqa: BLE001 - no mailbox to look in
        logger.warning("[arrive] his mailboxes could not be listed", exc_info=True)
        return ""
    for server, account in boxes:
        try:
            text = await read(f"mcp__{server}__search_gmail_messages", {
                "user_google_email": account, "query": f"in:sent to:{address}", "page_size": 5, "include_headers": True})
            rows = mailthread.sent_rows(str(text or ""))
        except Exception as exc:  # noqa: BLE001 - the next mailbox may answer
            logger.info("[arrive] %s: his sent mail could not be read (%s)", server, type(exc).__name__)
            continue
        # The whole address: one that only ends the same ("al@" in "sal@") is someone else's.
        if any(address == a.lower() for r in rows for _name, a in getaddresses([str(r.get("to") or "")])):
            return "he has written to them"
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
    now = time.time()
    for server, account in calendars:
        try:
            text = await read(f"mcp__{server}__get_events", {
                "user_google_email": account, "query": address, "time_min": iso(now - DEALT_DAYS[0] * 86400),
                "time_max": iso(now + DEALT_DAYS[1] * 86400), "max_results": 25, "detailed": True})
            events = meetlinks.parse(str(text or ""))
        except Exception as exc:  # noqa: BLE001
            logger.info("[arrive] %s: his calendar could not be read (%s)", server, type(exc).__name__)
            continue
        mine = account.lower()
        for ev in events:
            there = set(ev["responses"]) | set(ev["organizer"])
            if ev["status"] != "cancelled" and address in there and (
                    mine in ev["organizer"] or ev["responses"].get(mine) == "accepted"):
                return "they share a calendar event"
    return ""


async def sender_of(manager: Any, source: str, item: Dict[str, Any], *, reader: Any = None) -> Dict[str, Any]:
    """Who sent an arriving email: {"kind": "owner" | "person" | "known" | "unknown" | "nobody", "address", "who",
    "proven", "session" (for a person)}. His own address, a person on record and someone he has dealt with ("known") are
    proven by the message's own sender check (`proven`); not proven, they are not on record ("unknown")."""
    got = _claimed(manager, item)
    got["proven"] = False
    if got["kind"] == "nobody":
        return got
    if got["kind"] == "unknown":
        how = ""
        try:
            how = await dealt_with(manager, item, got["address"], reader=reader)
        except Exception:  # noqa: BLE001 - never a reason to lose the email: they stay not on record
            logger.warning("[arrive] whether he has dealt with a sender could not be read", exc_info=True)
        if not how:
            return got
        name = parseaddr(str(item.get("detail") or item.get("from") or item.get("sender") or ""))[0]
        name = ownertext.one_line(name, 80) or got["address"]
        got = {"kind": "known", "address": got["address"], "who": name, "person": name, "how": how, "proven": False}
    ok, why = await proven(item, got["address"], reader=reader)
    if not ok:
        logger.info("[arrive] %s: %s (%s)", str(item.get("key") or ""), NOT_CONFIRMED, why)
        return {"kind": "unknown", "address": got["address"], "who": NOT_CONFIRMED, "proven": False,
                "claimed": got["kind"]}
    got["proven"] = True
    return got


# -- the sender check ----------------------------------------------------------------------------------------------

_FIELD_RE = re.compile(r"^([!-9;-~]+):[ \t]?(.*)$")
_COMMENT_RE = re.compile(r"\([^()]*\)")
# The first header lines of a raw message as a receiving provider stores it.
_RAW_START = ("delivered-to", "received", "return-path", "arc-seal", "arc-message-signature",
              "arc-authentication-results", "authentication-results", "x-received", "x-google-smtp-source",
              "received-spf", "dkim-signature", "mime-version")


def raw_headers(text: str) -> List[Tuple[str, str]]:
    """The header fields of the raw message in a mail tool's answer, in order, folded lines joined: from the first
    line that starts a raw message's header block to the first blank line. [] when there is none."""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    start = next((i for i, ln in enumerate(lines) if (_FIELD_RE.match(ln) and
                                                      _FIELD_RE.match(ln).group(1).lower() in _RAW_START)), None)
    if start is None:
        return []
    out: List[Tuple[str, str]] = []
    for ln in lines[start:]:
        if not ln.strip():
            break
        if ln[:1] in (" ", "\t") and out:
            out[-1] = (out[-1][0], out[-1][1] + " " + ln.strip())
            continue
        m = _FIELD_RE.match(ln)
        if not m:
            break
        out.append((m.group(1), m.group(2).strip()))
    return out


def _results(value: str) -> Tuple[str, List[Dict[str, str]]]:
    """(authserv-id, [{"method", "result", <property>: <value>}]) of one Authentication-Results value."""
    text = str(value or "")
    for _ in range(5):
        text = _COMMENT_RE.sub(" ", text)
    parts = [p.strip() for p in text.split(";")]
    server = (parts[0].split() or [""])[0].lower() if parts else ""
    found = []
    for part in parts[1:]:
        words = part.split()
        if not words or "=" not in words[0]:
            continue
        method, _, result = words[0].partition("=")
        row = {"method": method.lower(), "result": result.lower()}
        for w in words[1:]:
            k, sep, v = w.partition("=")
            if sep:
                row[k.lower()] = v.strip().strip('"').lower()
        found.append(row)
    return server, found


def check_auth(headers: List[Tuple[str, str]], address: str, provider: str) -> Tuple[bool, str]:
    """Whether a message's own headers prove it is from `address`: exactly one From line, that address; the topmost
    authentication result is the receiving provider's own (`provider`); and in it DMARC passed for the From domain,
    or DKIM passed for the From domain. A result further down was written before the provider received it (by the
    sender, or on the way) and proves nothing; the receiving provider removes any it is handed that claims to be its
    own (RFC 8601 section 5), so the topmost one with its name is the one it added. (ok, why in plain words)."""
    froms = [v for k, v in headers if k.lower() == "from"]
    if len(froms) != 1:
        return False, "the message does not have exactly one sender line"
    pairs = getaddresses([froms[0]])
    if len(pairs) != 1 or address_of(froms[0]) != str(address or "").strip().lower():
        return False, "the message's sender line is another address"
    domain = address_of(froms[0]).rsplit("@", 1)[-1]
    results = [v for k, v in headers if k.lower() == "authentication-results"]
    if not results:
        return False, "the receiving mail system recorded no sender check"
    server, found = _results(results[0])
    if not provider or server != provider.lower():
        return False, "the topmost sender check is not the receiving mail system's"
    for row in found:
        if row["result"] != "pass":
            continue
        if row["method"] == "dmarc" and row.get("header.from") == domain:
            return True, "the sender's domain passed the receiving mail system's check"
        if row["method"] == "dkim":
            signed = row.get("header.d") or row.get("header.i", "").rsplit("@", 1)[-1]
            if signed == domain:
                return True, "the message was signed by the sender's domain"
    return False, "the sender check did not pass for the sender's domain"


async def _read_raw(tool: str, args: Dict[str, Any]) -> str:
    from . import mailquote
    return await mailquote._read(tool, args)


async def proven(item: Dict[str, Any], address: str, *, reader: Any = None) -> Tuple[bool, str]:
    """Whether the arriving message passed the receiving mail system's own sender check for `address`'s domain, read
    by code from its raw headers through the mailbox's read tool. A read that fails is not proven."""
    from . import mailquote
    try:
        server, account, mid = mailquote.message_ref(item)
    except Exception:  # noqa: BLE001
        server = account = mid = ""
    if not server:
        return False, "the message could not be found in its mailbox"
    tool = f"mcp__{server}__get_gmail_messages_content_batch"
    try:
        text = await (reader or _read_raw)(tool, {"user_google_email": account, "message_ids": [mid],
                                                  "format": "full", "body_format": "raw"})
    except Exception as exc:  # noqa: BLE001
        return False, f"the message's headers could not be read ({type(exc).__name__})"
    headers = raw_headers(str(text or ""))
    if not headers:
        return False, "the message's headers could not be read"
    return check_auth(headers, address, PROVIDER_CHECK["gmail"])


# -- what the work needs -------------------------------------------------------------------------------------------

def _never() -> set:
    """Scopes never added to a prepared mail run, whoever sent the email."""
    from .scopes import BLATBOT_ADMIN_SCOPE, EXPLICIT_ONLY_SCOPES, NO_AUTOMATIC_SCOPES, OWNER_ONLY_SCOPES
    return set(OWNER_ONLY_SCOPES) | set(EXPLICIT_ONLY_SCOPES) | set(NO_AUTOMATIC_SCOPES) | {BLATBOT_ADMIN_SCOPE}


def _addable(scope: str, base: List[str]) -> bool:
    from .scopes import SCOPES
    return scope in SCOPES and scope not in base and scope not in _never() and not scope.startswith("vault:")


def work_words(row: Dict[str, Any]) -> str:
    """The work the one decision on the item named: its action (the work an email asks for beside the reply), else
    the task of work that is not a plain reply. "" for a plain reply: it needs only the mailbox."""
    action = " ".join(str(row.get("action") or "").split())
    if action:
        return action
    if str(row.get("kind") or "") in ("reply", ""):
        return ""
    return " ".join(str(row.get("task") or "").split())


async def needed(manager: Any, session: Any, words: str, base: List[str]) -> Dict[str, Any]:
    """What the work needs, by the scope decision a chat request gets (GateSession.jev_scopes, strict), and what this
    sender may use of it (GateSession.own_access): {"judged": the scopes the decision named, "access": own_access}."""
    from .router import RouterOutput, RouterRequest
    from .scopes import SCOPES
    fetch = set(fetching_scopes())
    # The run's own web is not handed in as the router's list: the web counts only when the decision itself names it.
    start = [s for s in base if s in SCOPES and s not in fetch] or ["memory_read"]
    out = RouterOutput(request=RouterRequest(prompt=words, summary=ownertext.one_line(words, 200), scopes=start))
    await session.jev_scopes(out, strict=True)
    judged = [s for s in (session._judged_scopes or []) if s in SCOPES]
    return {"judged": judged, "access": session.own_access(out.request.scopes)}


def _labels(scopes: List[str]) -> str:
    from .scopes import LABELS
    words = [str(LABELS.get(s) or s.replace("_", " ")) for s in scopes]
    return " or ".join(dict.fromkeys(words))


def record_for(who: Dict[str, Any]) -> Dict[str, Any]:
    """The record of who sent an arriving email (KEY on the prepare status), from sender_of's answer, before any
    scope is decided."""
    rec: Dict[str, Any] = {"sender": who["address"], "who": who["who"], "proven": bool(who.get("proven")),
                           "needed": [], "added": [], "left_out": [], "not_added": "", "no_web": False}
    if who.get("person"):
        rec.update(person=who["person"], role=who.get("role") or "")
    if who.get("kind") == "known":
        # Someone he has dealt with, who holds no role here: named, but no system and no web is opened for them.
        rec.update(known=str(who.get("how") or "known"), no_web=True)
    return rec


def may_replace(who: Optional[Dict[str, Any]], card_sender: str) -> bool:
    """Whether a newer email may replace a pending card (gate/arrive.py tied_card): its sender passed the receiving
    mail system's own check (sender_of: proven), and is the owner's own personal address, or the very address the
    pending card's own email came from when that is a person on record or someone he has dealt with. Anyone else never
    closes a card he was about to approve."""
    if not isinstance(who, dict) or not who.get("proven") or who.get("kind") not in ("owner", "person", "known"):
        return False
    return who["kind"] == "owner" or (bool(card_sender) and str(who.get("address") or "") == address_of(card_sender))


async def access(manager: Any, source: str, item: Dict[str, Any], row: Dict[str, Any], base: List[str], *,
                 ref: str = "", widen: bool = True, reader: Any = None,
                 who: Optional[Dict[str, Any]] = None) -> Tuple[List[str], Dict[str, Any]]:
    """(the scopes of the run prepared from an arriving email, the record of why). `widen`: work done first, the
    only run whose access may be widened (anywhere else a held write could go out under an "Always" rule). `who`:
    sender_of's answer for this item when it was already had (the check is made once per item)."""
    ref = ref or str(item.get("key") or "")
    base = list(dict.fromkeys(base))
    if not isinstance(who, dict):
        who = await sender_of(manager, source, item, reader=reader)
    trusted = who["kind"] in ("owner", "person") and who.get("proven")
    rec = record_for(who)
    fetch = set(fetching_scopes())
    words = work_words(row)

    def kept(scopes: List[str], why: str, *, cut: bool) -> Tuple[List[str], Dict[str, Any]]:
        rec["not_added"] = why
        rec["no_web"] = cut
        if words or cut:
            logger.info("[arrive] %s: no work scopes: %s%s", ref, why, "; no web" if cut else "")
        return ([s for s in scopes if s not in fetch] if cut else scopes), rec

    if not trusted:
        return kept(base, HOLDS_NO_ROLE if who["kind"] == "known" else who["who"], cut=True)
    if not words or not widen:
        return kept(base, NOTHING_MORE, cut=False)
    if getattr(manager, "task_picker", None) is None:
        return kept(base, NO_JUDGMENT, cut=False)
    item_words = " ".join([words] + [str(item.get(k) or "") for k in ("title", "subject", "gist", "detail")])
    from . import episodes
    if episodes.phi(item_words):
        # The rule every Jev call that reads his material follows (arrive._withheld): never sent to the decision.
        return kept(base, WITHHELD, cut=False)
    session = who.get("session") or _session(manager, who["address"] or "owner")
    try:
        got = await needed(manager, session, words, base)
    except Exception as exc:  # noqa: BLE001 - no decision: the run is as it was
        logger.warning("[arrive] %s: the scope decision failed (%s)", ref, type(exc).__name__)
        return kept(base, NO_JUDGMENT, cut=False)
    rec["needed"] = list(dict.fromkeys([s for s in got["judged"] if _addable(s, base)]
                                       + [s for s in got["judged"] if s in fetch]))
    added, left_out, why = may_add(manager, who, got["judged"], base, words=item_words, access=got["access"])
    if why == NEEDS_WEB:
        # The web and private reads never go together in a run that reads an email: the work goes to an agent on his
        # tap, under his own authority, instead.
        rec["left_out"] = list(rec["needed"])
        return kept(base, NEEDS_WEB, cut=False)
    if why == NOTHING_MORE:
        return kept(base, NOTHING_MORE, cut=False)
    rec["added"] = added
    rec["left_out"] = left_out
    if not added:
        return kept(base, why, cut=False)
    rec["no_web"] = True
    logger.info("[arrive] %s: work scopes %s for %s; no web%s", ref, ", ".join(added), who["who"],
                f" (left out: {', '.join(rec['left_out'])})" if rec["left_out"] else "")
    return [s for s in list(dict.fromkeys(base + added)) if s not in fetch], rec


def may_add(manager: Any, who: Dict[str, Any], want: List[str], base: List[str], *, words: str = "",
            access: Optional[Dict[str, Any]] = None) -> Tuple[List[str], List[str], str]:
    """THE rule for which connections a run prepared from an arriving email may be given beyond its own: `access` uses
    it on the scopes the work's decision named, and an access ask from work done first uses it on the one connection
    the run asked for (gate/blockedwrites.py). (added, left out, why nothing was added: "" when something was).

    * only for a sender proven to be the owner or a person on record (`sender_of`);
    * never with words that may concern patient information (the rule every Jev call follows);
    * never a scope that can fetch an address (the web and private reads never share a run that reads an email);
    * never an owner-only, explicit-only or no-automatic scope, the assistant's own settings or a vault folder
      (`_addable`);
    * the owner's own address: all the rest; a person on record: only what their roles let them use (own_access
      "inside", exactly as if they had asked in chat)."""
    trusted = isinstance(who, dict) and who.get("kind") in ("owner", "person") and who.get("proven")
    if not trusted:
        return [], list(want), str((who or {}).get("who") or NOT_CONFIRMED)
    from . import episodes
    if words and episodes.phi(words):
        return [], list(want), WITHHELD
    fetch = set(fetching_scopes())
    if any(s in fetch for s in want):
        return [], list(want), NEEDS_WEB
    wanted = [s for s in want if _addable(s, base)]
    if not wanted:
        return [], [], NOTHING_MORE
    if who["kind"] == "owner":
        return wanted, [], ""
    if access is None:
        session = who.get("session") or _session(manager, who.get("address") or "")
        try:
            access = session.own_access(list(wanted))
        except Exception:  # noqa: BLE001 - their roles cannot be read: nothing is added
            access = {}
    inside = set(access.get("inside") or []) if access.get("allowed") else set()
    added = [s for s in wanted if s in inside]
    left = [s for s in wanted if s not in added]
    if added:
        return added, left, ""
    return [], left, ROLES_SHORT.format(who=who.get("person") or who.get("who") or "the sender", what=_labels(left))


def who_of(rec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """sender_of's answer as the record kept it (KEY), for may_add on a later decision about the same item."""
    rec = rec if isinstance(rec, dict) else {}
    if not rec.get("proven") or rec.get("not_added") == OTHER_SENDER:
        return {"kind": "unknown", "address": str(rec.get("sender") or ""), "who": NOT_CONFIRMED, "proven": False}
    if rec.get("who") == OWNER:
        return {"kind": "owner", "address": str(rec.get("sender") or ""), "who": OWNER, "proven": True}
    if rec.get("known"):
        return {"kind": "known", "address": str(rec.get("sender") or ""), "who": HOLDS_NO_ROLE,
                "person": rec.get("person") or "", "how": rec["known"], "proven": True}
    if rec.get("person"):
        return {"kind": "person", "address": str(rec.get("sender") or ""), "who": rec.get("who") or rec["person"],
                "person": rec["person"], "role": rec.get("role") or "", "proven": True}
    return {"kind": "unknown", "address": str(rec.get("sender") or ""), "who": NOT_ON_RECORD, "proven": False}


# -- who the run is told sent it -----------------------------------------------------------------------------------
#
# The owner, 2026-12-18, of a run that called him "not one of your known accounts" in its final status although the
# record said his own address, proven: the run is told who sent the email, in one line, from this record, so its
# reply and its status agree with it. His own address, proven, is him asking (owner_asked): no reply to it unless it
# asks for one; every hard write is still requested and held for his tap.

SENDER_OWNER = "This email is from the owner himself, confirmed."
SENDER_PERSON = "This email is from {person}, {role}, confirmed."
SENDER_PERSON_NO_ROLE = "This email is from {person}, confirmed."
SENDER_UNKNOWN = "The sender could not be confirmed."


def record_of(prepared: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rec = (prepared or {}).get(KEY)
    return rec if isinstance(rec, dict) else {}


def owner_asked(prepared: Optional[Dict[str, Any]]) -> bool:
    """The email is from the owner's own personal address, proven by the receiving mail system's sender check: he is
    the one asking. Read from the record only (`access`); a later message from anyone else in the thread ends it
    (keep_on_fold)."""
    rec = record_of(prepared)
    return bool(rec.get("proven")) and rec.get("who") == OWNER and rec.get("not_added") != OTHER_SENDER


def sender_line(rec: Optional[Dict[str, Any]]) -> str:
    """The one line a prepared run is told about who sent the email, from the record."""
    rec = rec if isinstance(rec, dict) else {}
    if not rec.get("proven"):
        return SENDER_UNKNOWN
    if rec.get("who") == OWNER:
        return SENDER_OWNER
    person = ownertext.one_line(str(rec.get("person") or ""), 80)
    role = ownertext.one_line(str(rec.get("role") or ""), 80)
    if not person:
        return SENDER_UNKNOWN
    return SENDER_PERSON.format(person=person, role=role) if role else SENDER_PERSON_NO_ROLE.format(person=person)


def carried_over(prepared: Dict[str, Any], scopes: List[str]) -> Tuple[List[str], Dict[str, Any]]:
    """A later run for the same email (the follow-up reply once the started work finished): never more than its first
    run had: no work scopes, and no web when the first run had none."""
    rec = prepared.get(KEY) if isinstance(prepared.get(KEY), dict) else {}
    if not rec:
        return list(scopes), {}
    out = {**rec, "added": [], "not_added": rec.get("not_added") or NOTHING_MORE, "no_web": bool(rec.get("no_web"))}
    if out["no_web"]:
        fetch = set(fetching_scopes())
        return [s for s in scopes if s not in fetch], out
    return list(scopes), out


# -- a later message in the same thread ----------------------------------------------------------------------------

def senders(source: str, item: Dict[str, Any]) -> List[str]:
    """Every address among the item's messages (a thread's later messages fold into one item, prepare.merge_items)."""
    from . import prepare
    out = [address_of(m.get("sender")) for m in prepare._messages(source, item)]
    first = address_of(item.get("detail") or item.get("from") or item.get("sender"))
    return list(dict.fromkeys([a for a in [first] + out if a] or [""]))


def keep_on_fold(manager: Any, req: Any, p: Dict[str, Any], source: str) -> bool:
    """Before the work is prepared again with later messages (prepare.fold, prepare.finish): the scopes added for the
    first sender, and the web, stay only while every message in it is from that same address; otherwise both are
    taken off the request and the record says why. Returns whether anything was taken off."""
    rec = p.get(KEY) if isinstance(p.get(KEY), dict) else {}
    if not rec:
        return False
    if senders(source, p.get("item") or {}) == [str(rec.get("sender") or "")]:
        return False
    added = list(rec.get("added") or [])
    if not added and rec.get("no_web"):
        return False
    fresh = manager.store.get_request(int(req.id)) or req
    fetch = set(fetching_scopes())
    kept = [s for s in (fresh.scopes or []) if s not in added and s not in fetch]
    manager.store.set_scopes(int(req.id), kept)
    req.scopes = kept
    p[KEY] = {**rec, "added": [], "withdrawn": added, "not_added": OTHER_SENDER, "no_web": True}
    ref = str((p.get("arrive") or {}).get("ref") or (p.get("item") or {}).get("key") or req.id)
    logger.info("[arrive] %s: work scopes withdrawn (%s) and no web: %s", ref, ", ".join(added) or "none",
                OTHER_SENDER)
    return True
