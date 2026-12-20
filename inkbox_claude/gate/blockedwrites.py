"""A hard write a suggested run cannot make is never refused in silence: it is requested with its exact call.

The owner, 2026-12-18, of a run that ended quietly because the tool it needed was outside its access: "at some point
when it 'fails' to do the hard write, it needs to telegram me for permission for the hard write." His press only ever
approves an EXACT call (the tool and its arguments, as they are shown on the card): there is no approval of a described
write anywhere, so nothing he did not see can ride on a press.

Work done first for an arriving item (gate/readycard.py) carries out no hard write on its own. Every hard write it
attempts ends as one of these:

* inside the run's access: held with its exact call (permhook, store.hold_prepared_call), a button on the card;
* a write tool the run can see but was not given, the email send and draft tools included (`outside_why` == ""):
  held the same way, marked outside the run's access (RUN_ACCESS). His press carries out exactly that one call
  (manager.perform_confirmed); an email still goes only on his press of Send for its exact text (gate/sendpress.py).
  The request's own access is not changed;
* a connection the run cannot see at all: the run asks for it with request_access (one connection, what it would do
  with it). That ask never reaches him as a button: code rules on it (`rule_on_access_ask`) with the one rule that
  decides which connections an email's run may be given when it is prepared (mailwork.may_add, the rule mailwork.access
  uses). Allowed: the connection is added for that request alone, the web is cut for it (the record's no_web), and
  the run goes once more (at most once per request, ACCESS). In that run every hard write is held for his press with
  its exact call like any other. The connection comes off when that run ends, however it ends (`run_ended`, from the
  manager's `finally`). Not allowed: nothing is added, and the card says so in one plain line;
* not prepared (`NOT_PREPARED`): what was wanted is kept on the request (NOT_PREPARED_KEY) and the card carries one
  plain line under `Will do` saying so and why: the item's hold limit, a hold that could not be stored, a tool no card
  carries out (the assistant's own host, admin and connection tools), an unconfirmed sender, or a connection the
  sender has no access to.

Confirmed (`sender_confirmed`), for every source: the owner himself, or a known person with a role, identified by the
channel's own identity, never by words in the content. For an email that is the receiving mail system's sender check
(the record gate/mailwork.py keeps). No other source has such an identity in code (a chat item names its sender only
in its words), so every other item is unconfirmed. An unconfirmed item never yields a write outside the run's access
or an added connection, and every card that requests a write for one carries mailwork.SENDER_UNKNOWN (the card check
requires it: cardspec.validate `unconfirmed`).
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST  # noqa: F401

import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ACCESS_TOOL = "mcp__host__request_access"
RUN_ACCESS = "run_access"               # on a held entry: "inside" | "outside" the run's access
INSIDE, OUTSIDE = "inside", "outside"
NOT_PREPARED_KEY = "not_prepared"       # prepare status: the hard writes that were not prepared, and why
ACCESS = "access_added"                 # prepare status: the one connection code added for a continued run
# permhook's kind for each requested write; the executor's record lists these under "requested".
REQUESTED_KINDS = {"prepare": INSIDE, "prepare_outside": OUTSIDE}

NOT_PREPARED = "One more change was not prepared ({why}): {what}"
NOT_PREPARED_OPENING = NOT_PREPARED.split(" (", 1)[0]
WHY_SENDER = "the sender could not be confirmed"
WHY_LIMIT = "this item already holds the most changes it may"
WHY_UNSTORED = "it could not be kept for your tap"
WHY_NOT_CARDED = "it is not a change a card can carry out"
WHY_REFUSED = "you already refused that connection for it"
WHY_NO_ACCESS = "the sender has no access to that connection"
WHY_ONCE = "this item already had its one added connection"
CONTINUE_LINE = (
    "Code added {connection} to this item's work, for this run only, because you asked for it: {why} Do the work "
    "now. Every hard write is held for {owner}'s tap with its exact call, like any other. No web in this run. Then "
    "end with nothing_to_send.")
GRANTED = ("Access to {connection} is added for one more run of this work, which starts when you end. End now with "
           "nothing_to_send.")


def _prepared(req: Any) -> Dict[str, Any]:
    p = (getattr(req, "status", None) or {}).get("prepare")
    return p if isinstance(p, dict) else {}


# -- who sent it ---------------------------------------------------------------------------------------------------

def sender_confirmed(req: Any) -> bool:
    """An email whose record says its sender is the owner or a person on record, proven by the receiving mail system's
    check, and no later message in its thread came from anyone else (gate/mailwork.py). Every other item: no."""
    from . import mailwork, readycard
    try:
        if not readycard.email_item(req):
            return False                # no channel identity in code for this source: never by its words
    except Exception:  # noqa: BLE001 - unsure what it is: not confirmed
        return False
    rec = mailwork.record_of(_prepared(req))
    return mailwork.sender_line(rec) != mailwork.SENDER_UNKNOWN and rec.get("not_added") != mailwork.OTHER_SENDER


def authored_by_person(req: Any) -> bool:
    """The item was written by a person who could be someone else (prepare.PERSON_SOURCES), not made by his own
    systems (prepare.OWN_SYSTEM_SOURCES). A source in neither set counts as a person's (fail closed)."""
    from . import prepare
    return str((getattr(req, "status", None) or {}).get("feed_source") or "") not in prepare.OWN_SYSTEM_SOURCES


def unconfirmed(req: Any) -> bool:
    """Work done first for an item written by a person whose sender was not confirmed (its card says so when it
    requests a write). An item made by his own systems has no sender: never this."""
    from . import readycard
    try:
        return readycard.marked(req) and authored_by_person(req) and not sender_confirmed(req)
    except Exception:  # noqa: BLE001
        return True


# -- the call ------------------------------------------------------------------------------------------------------

def hard_write(name: str, args: Dict[str, Any], *, owner_handle: Any = None, protected: Any = ()) -> bool:
    """A hard write by the classifier the prepared block already uses: not a read by prepare.is_read, and not a read
    by callclass (permhook.classify), nor a browser step that only goes to a page or reads it, nor a web search."""
    from . import callclass, mailwork, permhook, prepare
    if name in permhook.HARNESS_TOOLS or name in permhook.FILE_READ_TOOLS or name in mailwork._BUILTIN_FETCH:
        return False
    if prepare.is_read(name, args or {}):
        return False
    try:
        verdict = permhook.classify(name, args or {}, owner_handle=owner_handle, protected=protected)
    except Exception:  # noqa: BLE001 - unsure: it is treated as a write (requested, never run)
        return True
    return not (verdict.read or callclass.browser_read_step(name, args or {}))


def outside_why(req: Any, name: str, args: Dict[str, Any], *, owner_handle: Any = None,
                protected: Any = ()) -> Optional[str]:
    """For a call outside the run's allowed tools: None when it stays refused as today (a read); "" when it is held
    with its exact call as a write outside the run's access; else why it is not prepared."""
    from . import mailwork, readycard
    from .scopes import OWNER_ONLY_SCOPES, scope_for_tool
    if not hard_write(name, args, owner_handle=owner_handle, protected=protected):
        return None
    if authored_by_person(req) and not sender_confirmed(req):
        return WHY_SENDER                # his own systems' items: held with the exact call, like any write
    if item_change(req, name, args):
        # A change to the item's own email in its own mailbox (Trash, archive, a label, read): requested on the card
        # with its exact call, whether or not any scope lists the tool (gate/writekinds.py MAILBOX_KINDS).
        return ""
    scope = scope_for_tool(name)
    if name.startswith(("mcp__host__", "mcp__inkbox__")) or scope is None or scope in mailwork.fetching_scopes():
        return WHY_NOT_CARDED
    if scope in set((getattr(req, "status", None) or {}).get("access_refused") or []):
        return WHY_REFUSED
    if scope in OWNER_ONLY_SCOPES and not readycard.own_email(req):
        return WHY_NO_ACCESS
    return ""


_ID_KEYS = ("message_id", "message_ids", "messageId", "messageIds", "id", "ids", "thread_id", "thread_ids", "threadId")


def _item_ids(req: Any) -> set:
    """The identifiers of the item's own email in its mailbox: its message (the key's second part) and its thread."""
    item = _prepared(req).get("item") or {}
    key = str(item.get("key") or "")
    out = {key.split(":", 1)[1]} if ":" in key else set()
    for k in ("message_id", "id", "thread_id", "threadId"):
        if isinstance(item.get(k), str) and item[k].strip():
            out.add(item[k].strip())
    mail = item.get("mail") if isinstance(item.get("mail"), dict) else {}
    for k in ("message_id", "thread_id"):
        if isinstance(mail.get(k), str) and mail[k].strip():
            out.add(mail[k].strip())
    return {x for x in out if x}


def _call_ids(args: Dict[str, Any]) -> set:
    out = set()
    for k in _ID_KEYS:
        v = (args or {}).get(k)
        for x in v if isinstance(v, (list, tuple)) else [v] if v else []:
            if isinstance(x, (str, int)) and str(x).strip():
                out.add(str(x).strip())
    return out


def item_change(req: Any, name: str, args: Dict[str, Any]) -> str:
    """The change a call makes to this item's own email in its own mailbox (writekinds.MAILBOX_KINDS: Trash, archive,
    a label, read), or "": a call on another server, on other emails, or of any other kind is not one."""
    from . import readycard, replydraft, writekinds
    try:
        if not readycard.email_item(req):
            return ""
        kind = writekinds.mailbox_kind(name, args)
        if kind not in writekinds.MAILBOX_KINDS:
            return ""
        source = str((getattr(req, "status", None) or {}).get("feed_source") or "")
        server = replydraft._server_of(source, _prepared(req).get("item") or {})
        parts = str(name or "").split("__")
        if not server or len(parts) < 3 or parts[1] != server:
            return ""
        ids, own = _call_ids(args), _item_ids(req)
        return kind if ids and own and ids <= own else ""
    except Exception:  # noqa: BLE001 - unsure: not a change a card requests on these grounds
        return ""


def describe(req: Any, tool: str, args: Dict[str, Any], manager: Any = None) -> str:
    """What a call would do, in one plain line (the held-call describer)."""
    from . import ownertext, readycard
    if tool == ACCESS_TOOL:
        from .scopes import LABELS
        names = [str(n) for n in (args or {}).get("access") or [] if str(n or "").strip()]
        connection = ", ".join(LABELS.get(n) or n for n in names) or "a connection"
        why = " ".join(str((args or {}).get("why") or "").split()).rstrip(".")
        return ownertext.one_line(f"access to {connection}" + (f" to {why[0].lower() + why[1:]}" if why else ""), 160)
    from . import writekinds
    kind = writekinds.mailbox_kind(tool, args)
    if kind in writekinds.MAILBOX_KINDS and not item_change(req, tool, args):
        # A change to an email that is not this item's own: what it does, never a raw id.
        return writekinds.mailbox_sentence(kind, "another email")
    try:
        lines = readycard.will_lines(req, {"tool": tool, "args": dict(args or {})}, manager)
    except Exception:  # noqa: BLE001
        lines = []
    first = (lines or [tool.rsplit("__", 1)[-1].replace("_", " ")])[0]
    return ownertext.one_line(str(first), 160)


# -- what was not prepared -----------------------------------------------------------------------------------------

def note_not_prepared(manager: Any, req: Any, tool: str, args: Dict[str, Any], why: str) -> None:
    """Keep on the request what was wanted and why it was not prepared (its card says it under Will do). Never
    raises: with no store, the run's own record (the executor's denied list) is all there is."""
    if manager is None:
        return
    entry = {"tool": tool, "what": describe(req, tool, args, manager), "why": why, "at": time.time()}

    def add(p: Dict[str, Any]) -> None:
        rows = [e for e in p.get(NOT_PREPARED_KEY) or [] if isinstance(e, dict)]
        if not any(e.get("tool") == entry["tool"] and e.get("what") == entry["what"] for e in rows):
            rows.append(entry)
        p[NOT_PREPARED_KEY] = rows[-6:]
    try:
        manager.store.edit_prepared(int(req.id), add)
        logger.info("[prepare] #%s not prepared (%s): %s", req.id, why, entry["what"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[prepare] #%s what was not prepared could not be kept (%s)", getattr(req, "id", "?"),
                       type(exc).__name__)


def not_prepared(req: Any) -> List[Dict[str, Any]]:
    return [e for e in _prepared(req).get(NOT_PREPARED_KEY) or [] if isinstance(e, dict)]


def not_prepared_lines(req: Any) -> List[str]:
    return [NOT_PREPARED.format(why=e.get("why") or WHY_UNSTORED, what=e.get("what") or "a change")
            for e in not_prepared(req)]


def not_prepared_blocks(req: Any) -> List[List[str]]:
    """The card's plain lines under Will do, one block each."""
    return [[line] for line in not_prepared_lines(req)]


def card_lines(req: Any, has_write: bool) -> List[str]:
    """The plain lines a ready card that is not about an email carries: the sender line when it requests a write for an
    unconfirmed item, then what was not prepared."""
    from . import mailwork
    return ([mailwork.SENDER_UNKNOWN] if has_write and unconfirmed(req) else []) + not_prepared_lines(req)


def fallback_why(req: Any) -> str:
    """Why work done first ended with nothing held, when a change was not prepared ("" otherwise)."""
    rows = not_prepared(req)
    if not rows:
        return ""
    e = rows[-1]
    return f"its change was not prepared, {e.get('why') or WHY_UNSTORED}: {e.get('what') or 'a change'}"


def refusal(why: str) -> str:
    """What the run is told when a hard write outside its access is not prepared."""
    return (f"That tool is outside this prepared task's scope and {why}: it is not prepared, and the card says so. "
            "Do not retry it or try another route. End with nothing_to_send.")


# -- a connection the run cannot see: decided by code, never a button -----------------------------------------------

def ask_problem(req: Any, args: Dict[str, Any]) -> str:
    """Why an access ask from work done first cannot be decided as it is ("" when it can)."""
    from . import hosttools, readycard
    names = (args or {}).get("access")
    if not isinstance(names, list) or len(names) != 1 or not isinstance(names[0], str):
        return "Ask for exactly one access name: the one connection the work needs."
    if names[0] not in hosttools.access_choices(req, readycard.own_email(req)):
        return hosttools.NO_SUCH_ACCESS
    if not " ".join(str((args or {}).get("why") or "").split()):
        return "Say in one sentence what you would do with that connection."
    return ""


def rule_on_access_ask(manager: Any, req: Any, args: Dict[str, Any]) -> tuple:
    """An access ask from work done first, decided by code with mailwork.may_add (never asked of him): ("granted",
    scope) when the connection is added for one more run; ("not_prepared", why) otherwise, kept on the request."""
    from . import mailwork, prepare
    scope = str(args["access"][0])
    p = _prepared(manager.store.get_request(int(req.id)) or req)
    if p.get(ACCESS):
        return "not_prepared", WHY_ONCE
    if scope in set((getattr(req, "status", None) or {}).get("access_refused") or []):
        return "not_prepared", WHY_REFUSED
    who = mailwork.who_of(mailwork.record_of(p))
    words = " ".join([prepare.item_words(p.get("item") or {}), str(args.get("why") or "")])
    added, _left, why = mailwork.may_add(manager, who, [scope], list(getattr(req, "scopes", None) or []), words=words)
    if scope not in added:
        logger.info("[prepare] #%s access to %s not added: %s", req.id, scope, why)
        return "not_prepared", WHY_NO_ACCESS
    grant = {"scope": scope, "why": " ".join(str(args.get("why") or "").split()), "rule": "mailwork.may_add",
             "state": "granted", "at": time.time()}

    def keep(pp: Dict[str, Any]) -> bool:
        if pp.get(ACCESS):
            return False
        pp[ACCESS] = grant
        return True
    if not manager.store.edit_prepared(int(req.id), keep):
        return "not_prepared", WHY_ONCE
    logger.info("[prepare] #%s access to %s added by the rule for one more run", req.id, scope)
    return "granted", scope


async def continue_with_access(manager: Any, req: Any, saved: Dict[str, Any]) -> bool:
    """The end of a run whose access ask was granted (prepare.finish, after any newer message was folded in): the
    connection joins this request, the web is cut for it, and the work runs once more. True when that run was
    started."""
    from . import mailwork, prepare
    from .scopes import LABELS
    p = saved.get("prepare") or {}
    grant = p.get(ACCESS)
    if not isinstance(grant, dict) or grant.get("state") != "granted":
        return False
    fresh = manager.store.get_request(int(req.id)) or req
    scope = str(grant["scope"])
    added = [] if scope in (fresh.scopes or []) else [scope]
    grant = {**grant, "state": "continued", "added": added}
    p[ACCESS] = grant
    rec = dict(mailwork.record_of(p))
    if rec or mailwork.KEY in p:
        rec["no_web"] = True                     # the web and private reads never share a run that reads an item
        p[mailwork.KEY] = rec
    else:
        p[mailwork.KEY] = {"no_web": True, "proven": False}
    for stale in ("held", "more", "check", "check_retried", "work"):
        p.pop(stale, None)
    saved["prepare"] = p
    saved.pop("confirm", None)
    fetch = set(mailwork.fetching_scopes())
    manager.store.set_scopes(int(fresh.id), [s for s in list(fresh.scopes or []) + added if s not in fetch])
    connection = LABELS.get(scope) or scope
    prepare._reprepare(manager, fresh, saved, update=CONTINUE_LINE.format(
        connection=connection, why=grant.get("why") or "", owner=_OWNER_FIRST))
    return True


def run_started(manager: Any, req: Any) -> None:
    """A run of a request is starting (manager.execute): the continued run of a granted access is under way."""
    try:
        fresh = manager.store.get_request(int(req.id))
        grant = _prepared(fresh).get(ACCESS) if fresh is not None else None
        if isinstance(grant, dict) and grant.get("state") == "continued":
            manager.store.edit_prepared(int(req.id), lambda p: p[ACCESS].__setitem__("state", "running"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[prepare] #%s its continued run could not be marked (%s)", getattr(req, "id", "?"),
                       type(exc).__name__)


def run_ended(manager: Any, req: Any, *, stopped: bool = False) -> None:
    """A run of a request ended, however it ended (manager.execute's `finally`: its normal end, his Stop, an error),
    or was stopped before its continued run began (`stopped`): the connection code added for that continued run comes
    off the request. Never raises."""
    try:
        fresh = manager.store.get_request(int(req.id))
        grant = _prepared(fresh).get(ACCESS) if fresh is not None else None
        if not isinstance(grant, dict) or grant.get("state") not in (("running", "continued") if stopped
                                                                      else ("running",)):
            return
        added = list(grant.get("added") or [])
        if added:
            manager.store.set_scopes(int(fresh.id), [s for s in (fresh.scopes or []) if s not in added])

        def done(p: Dict[str, Any]) -> None:
            p[ACCESS] = {**p[ACCESS], "state": "removed", "removed_at": time.time()}
        manager.store.edit_prepared(int(fresh.id), done)
        logger.info("[prepare] #%s the connection added for its continued run came off (%s)", fresh.id,
                    ", ".join(added) or "none")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[prepare] #%s the added connection could not be taken off (%s)", getattr(req, "id", "?"),
                       type(exc).__name__)


def added_scopes(req: Any) -> List[str]:
    """The connection code added for a continued run of this request (never carried to another request)."""
    grant = _prepared(req).get(ACCESS)
    return list(grant.get("added") or []) if isinstance(grant, dict) else []


def shown_call_matches(store: Any, req: Any, confirm: Dict[str, Any]) -> bool:
    """A write carried on another request's card is carried out only as that card shows it: the call stored on this
    request must be exactly the one the card lists for it (the tool and its arguments, by fingerprint). A request that
    is its card's own ask is checked by the card's own fingerprint when it is pressed (askcard.card_hash)."""
    from . import askcard, readycard
    holder_id = _prepared(req).get(readycard.CARRIED_BY)
    if not holder_id or int(holder_id) == int(getattr(req, "id", 0) or 0):
        return True
    holder = store.get_request(int(holder_id))
    if holder is None:
        return False
    want = askcard.held_hash(str(confirm.get("tool") or ""), confirm.get("args"))
    return any(isinstance(e, dict) and int(e.get("id") or 0) == int(req.id)
               and askcard.held_hash(str(e.get("tool") or ""), e.get("args")) == want
               for e in _prepared(holder).get(readycard.CARRIES) or [])


# Kept off a new request made from this one (readycard.replay_card).
NOT_COPIED = (NOT_PREPARED_KEY, ACCESS)
