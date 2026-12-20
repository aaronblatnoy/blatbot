"""A suggestion about an arriving item, as ONE structured record: what it is (FIELDS, as data), the code that
assembles it from the pieces the run and the store already keep (build), the check that returns every rule it
breaks (problems), and the data of its card, made from the record alone (card_data).

Until this record the parts of one suggestion lived in four places and nothing joined them: the arriving item's
decision (gate/arrive.py ITEM_FIELDS), the response to an email (gate/replydraft.py), the writes the run requested
and the permission hook held (the request's `confirm`, and each carried request's), with their reasons (askcard
WHY_SCHEMA), and who sent it (gate/mailwork.py). A card could then offer only a reply to an email that asked for
files to be sent, because nothing said that a suggestion whose item asks for work must carry the requested write for
it. So:

* The record is assembled by code, never written by a model: the model supplies only what it already supplies
  through its structured tools (the steps, each write's reason and changes, the response). It is kept on the request
  under one key of its status (KEY) by the code that lays its card out, and the console's request view returns it.
* Every write it names is a call actually held for that request, and every held call is in it (same fingerprint as
  gate/sendpress.py computes): the record names no write that is not held, and leaves out no held call. The reply's
  Send and Draft are two writes on the one held reply call (Draft saves that call as a draft).
* When the item asks for work beyond a reply (`work`, as code already decides it: replydraft.work_asked) and no write
  for that work is held, the record says why in one required plain line (`not_prepared`), built from the run's own
  refusals and requests (never guessed), and the card shows it under Will do.
* No field he reads holds an identifier (gate/cardids.py); a held call's tool and arguments are data, never shown.

The card about an email is built from this record only (cardspec.email_card), and the check of a card
(cardspec.validate) also checks the rendered card against the record.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

KEY = "suggestion"              # request status: the record (one key)
RUN = "run_record"              # prepare status: what the last runs refused and requested (prepare.finish)
RETRIED = "write_retried"       # prepare status: the run already went again for the missing write
REPLY_KINDS = ("send", "draft")  # the response's own writes: Send and Draft
NOT_PREPARED = "The work it asks for was not prepared: {why}"   # the same words as replydraft.WORK_NOT_DONE
NOT_PREPARED_START = NOT_PREPARED.split("{", 1)[0]
RETRY_LINE = "The item asks for {asked}; no write for it was requested."
NOTES_MAX = 2

# -- the record, as data ---------------------------------------------------------------------------------------

FIELDS: Dict[str, Dict[str, Any]] = {
    "about": {"type": "str", "required": True,
              "rule": "the header: what it is about and what happened, one line"},
    "source": {"type": "source", "required": True,
               "rule": "where it came from: the surface, who it is from, whether the sender was confirmed, when, the "
                       "line the card shows, and the address that opens the original"},
    "original": {"type": "original", "required": True,
                 "rule": "the arriving message's own fields (an email: from, to, cc, date, subject, body), why it is "
                         "missing when it could not be read, and the earlier messages the card replaces the card about"},
    "asked": {"type": "str", "required": True, "rule": "one line: what is being asked of him"},
    "work": {"type": "bool", "required": True,
             "rule": "what is asked is work beyond a reply (the decision's action as code keeps it, or the work the "
                     "checks in code found could not be done here)"},
    "did": {"type": "list[str]", "required": True,
            "rule": "the numbered steps already done (reads and drafting only), at least one"},
    "writes": {"type": "list[write]", "required": True,
               "rule": "every requested write in button order, each one a call held for this request, and every "
                       "held call in it"},
    "response": {"type": "response or null", "required": "when the suggestion rests on an email that is not his own",
                 "rule": "the reply as an email: from, to, cc, subject, body; its Send and Draft are writes of the "
                         "record"},
    "not_prepared": {"type": "str", "required": "when work is true and no write for the work is requested",
                     "rule": "one plain line starting 'The work it asks for was not prepared:' with the reason, from "
                             "the run's own refusals and requests, and what would let it be done when that is known"},
    "blocked": {"type": "list[str]", "required": False,
                "rule": "one plain line per hard write that was not prepared (gate/blockedwrites.py): what it was and "
                        "why, each its own block under Will do"},
    "sender_line": {"type": "str", "required": False,
                    "rule": "mailwork.SENDER_UNKNOWN when the record requests a write for an item whose sender was not "
                            "confirmed (gate/blockedwrites.py), else empty"},
    "done": {"type": "list[done]", "required": True,
             "rule": "what was carried out after his approval, one entry per write carried out"},
    "notes": {"type": "list[str]", "required": True, "rule": "at most two plain lines"},
    "open": {"type": "bool", "required": True, "rule": "it still waits on his tap"},
    "card": {"type": "str", "required": True, "rule": "the kind of card it is laid out as (cardspec.SPECS)"},
    "request": {"type": "int", "required": True, "rule": "the request it is kept on (data, never shown)"},
}
SOURCE_FIELDS: Dict[str, str] = {
    "surface": "str", "from": "str", "confirmed": "bool", "when": "str", "line": "str", "open": "str"}
ORIGINAL_FIELDS: Dict[str, str] = {"email": "message or null", "missing": "str", "earlier": "list[message]",
                                   "label": "str"}
RESPONSE_FIELDS: Dict[str, str] = {"from": "people", "to": "people", "cc": "people", "subject": "str", "body": "str"}
WRITE_FIELDS: Dict[str, Dict[str, Any]] = {
    "label": {"type": "str", "rule": "the button, from the one table of writes (gate/writekinds.py)"},
    "kind": {"type": "str", "rule": "the write kind (send and draft are the response's)"},
    "tool": {"type": "str", "rule": "the held call's tool, kept as data, never shown"},
    "arguments": {"type": "dict", "rule": "the held call's arguments, exactly, kept as data, never shown raw"},
    "to": {"type": "str", "rule": "whom it goes to, in words, \"\" when it goes to no one"},
    "channel": {"type": "str", "rule": "the channel or system it goes out on"},
    "items": {"type": "list[str]", "rule": "the files or records it hands over, by name"},
    "changes": {"type": "list[change]", "rule": "what it changes, from and to (only values the call itself sets)"},
    "why": {"type": "str", "rule": "the run's own reason for it (state_why)"},
    "does": {"type": "list[str]", "rule": "what it will do, in plain words (the card's Will do block); required for "
                                           "every write that is not the response's Send or Draft"},
    "request": {"type": "int", "rule": "the request that holds the call (data, never shown)"},
    "press": {"type": "str", "rule": "the button's data: the request and the choice a tap makes"},
    "open": {"type": "bool", "rule": "still waiting on his tap"},
    "fingerprint": {"type": "str", "rule": "the held call's fingerprint (sendpress.fingerprint)"},
}
DONE_FIELDS: Dict[str, str] = {"lines": "list[str]", "files": "list[str]", "write": "str"}
# The fields whose words he reads: none may hold an identifier.
SHOWN = ("about", "asked", "did", "not_prepared", "notes")
WRITE_SHOWN = ("label", "to", "channel", "items", "why", "does")

# Every rule the check returns, by name, with the words it says. tests/test_suggestion_record.py breaks each once.
RULES: Dict[str, str] = {
    "not a record": "not a record",
    "missing field": "no {field}",
    "unknown field": "an unknown field {field}",
    "wrong type": "{field} is not {type}",
    "about one line": "about is empty or more than one line",
    "source line": "no source line",
    "original": "no original email and no reason it is missing",
    "no step": "no step under did",
    "notes max": "more than 2 notes",
    "note one line": "a note that is not one plain line",
    "identifier": "an identifier in {field}",
    "write field": "write {n}: no {field}",
    "banned label": "write {n}: a Yes, No, Approve, Reject or Allow label",
    "fingerprint": "write {n} ({label}): its fingerprint is not its call's",
    "no does": "write {n} ({label}): no words for what it will do",
    "not held": "write {n} ({label}): no call held for it",
    "held left out": "a held call with no write in the record ({tool})",
    "twice": "two writes for one held call ({label})",
    "no response": "no response though it rests on an email",
    "bad response": "response: {problem}",
    "reply writes": "a response with neither Send nor Draft and no note saying why",
    "not prepared missing": "the item asks for work, no write for it is requested, and not_prepared does not say why",
    "not prepared form": "not_prepared does not start 'The work it asks for was not prepared:'",
    "not prepared extra": "not_prepared given though a write for the work is requested",
}


def rule(name: str, **kw: Any) -> str:
    return RULES[name].format(**kw)


def is_record(value: Any) -> bool:
    """A suggestion record (not the card data a card is laid out from)."""
    return isinstance(value, dict) and "about" in value and "writes" in value and "did" in value


# -- what the item asks for, and why no write for it was prepared -----------------------------------------------

def _p(req: Any) -> Dict[str, Any]:
    from . import readycard
    return readycard.prepared(req)


def _one(text: Any, limit: int = 0) -> str:
    from . import ownertext
    return ownertext.one_line(str(text or ""), limit)


def asked_of(req: Any) -> Tuple[str, bool]:
    """(what is asked of him in one line, whether it is work beyond a reply). Work beyond a reply is what code
    already decides it is (replydraft.work_asked: the decision's action kept on the request, or the work the checks in
    code found could not be done here), for an item about an email; never read from the words of the item."""
    from . import readycard, replydraft
    p = _p(req)
    mark = p.get(readycard.MARK) if isinstance(p.get(readycard.MARK), dict) else {}
    offer = mark.get("offer") if isinstance(mark.get("offer"), dict) else {}
    email = readycard.email_item(req)
    work = bool(email and replydraft.work_asked(p))
    asked = _one(p.get("action") or mark.get("asked") or offer.get("asked") or p.get("task") or "", 200)
    return asked, work


def wants_write(p: Dict[str, Any]) -> bool:
    """The item asks for work the run was told to request (its action), and no write for that work is held: only the
    reply, or nothing."""
    from . import prepare, readycard
    if not p.get(readycard.MARK) or not str(p.get("action") or "").strip():
        return False
    return not any(readycard.held_response(h) is None for h in prepare.holds_of(p))


def retry_line(p: Dict[str, Any]) -> str:
    """The one line the run goes again with when the item asks for work and no write for it was requested, once;
    "" when it does not need to (a write for the work is held, or it already went again)."""
    if p.get(RETRIED) or not wants_write(p):
        return ""
    asked = _one(p.get("action") or "", 200).rstrip(".")
    return RETRY_LINE.format(asked=asked[:1].lower() + asked[1:] if asked else "work")


def keep_run(p: Dict[str, Any], status: Dict[str, Any]) -> None:
    """What the run that just ended refused and requested (the executor's `denied` and `requested` lists), kept on the
    prepare status with the ones of the run before it: the reason a write could not be prepared comes from these."""
    old = p.get(RUN) if isinstance(p.get(RUN), dict) else {}
    denied = [d for d in (old.get("denied") or []) if isinstance(d, dict)]
    for d in status.get("denied") or []:
        if isinstance(d, dict) and d.get("tool"):
            entry = {"tool": str(d["tool"]), "reason": str(d.get("reason") or "")}
            if entry not in denied:
                denied.append(entry)
    requested = [r for r in (old.get("requested") or []) if isinstance(r, dict)]
    for r in status.get("requested") or []:
        if isinstance(r, dict) and r.get("tool") and {"tool": str(r["tool"])} not in requested:
            requested.append({"tool": str(r["tool"])})
    p[RUN] = {"denied": denied[-12:], "requested": requested[-12:], "ok": status.get("ok", True) is not False}


def _refusal(d: Dict[str, Any]) -> str:
    """One refusal of the run in plain words, with what would let it through when the refusal says it."""
    from . import cardtemplates, heldcall, scopes
    from inkbox_claude.instance import OWNER_FIRST
    tool, why = str(d.get("tool") or ""), str(d.get("reason") or "")
    what = heldcall.title_of(tool) or tool.rsplit("__", 1)[-1].replace("_", " ")
    if why == "scope":
        scope = scopes.scope_for_tool(tool) or ""
        place = scopes.LABELS.get(scope) or cardtemplates.connection_title(tool) or scope.replace("_", " ")
        return f"{what} needs access to {place}" if place else f"{what} is not open to this run"
    if why == "commander_only":
        return f"{what} is open only to {OWNER_FIRST} himself"
    if why == "secret":
        return f"{what} would have carried a secret"
    return f"{what} was refused"


def not_prepared_why(req: Any) -> str:
    """Why no write for the work was prepared, in one plain line, from what code knows and never guessed: the work
    the checks in code found could not be done here (and why), else the run's own refusals, else what the run did
    request, else how it ended."""
    from . import readycard, replydraft
    p = _p(req)
    mark = p.get(readycard.MARK) if isinstance(p.get(readycard.MARK), dict) else {}
    dropped = _one(mark.get("work_not_done") or (p.get("item") or {}).get(replydraft.WORK_KEY) or "", 200)
    if dropped:
        return NOT_PREPARED.format(why=dropped)
    run = p.get(RUN) if isinstance(p.get(RUN), dict) else {}
    refused = list(dict.fromkeys(_refusal(d) for d in run.get("denied") or []
                                 if isinstance(d, dict) and d.get("reason") != "stopped"))
    if refused:
        return NOT_PREPARED.format(why="; ".join(refused[:2]))
    asked = [str(r.get("tool") or "") for r in run.get("requested") or [] if isinstance(r, dict)]
    if asked and all(replydraft.is_send_tool(t) or _mail_draft(t) for t in asked):
        return NOT_PREPARED.format(why="the run requested only the reply")
    dc = p.get(readycard.DRAFT_CARD) if isinstance(p.get(readycard.DRAFT_CARD), dict) else {}
    why = _one(dc.get("why") or "", 160)
    if why and why != "the run held no write":
        return NOT_PREPARED.format(why=why)
    if run and run.get("ok") is False:
        return NOT_PREPARED.format(why="the run failed before it requested a write for it")
    return NOT_PREPARED.format(why="the run requested no write for it")


def _mail_draft(tool: str) -> bool:
    from . import askcard
    try:
        return bool(askcard.mail_draft(tool))
    except Exception:  # noqa: BLE001
        return False


# -- the held calls, and each requested write ---------------------------------------------------------------------

def fingerprint(tool: str, args: Optional[Dict[str, Any]]) -> str:
    """The fingerprint of a held call: the one the Send press is recorded for (gate/sendpress.py)."""
    from . import sendpress
    return sendpress.fingerprint(str(tool or ""), dict(args or {}))


def held_calls(req: Any, manager: Any = None) -> List[Dict[str, Any]]:
    """Every call held for this request: its own held call, and each one its card carries (each carried request's
    own held call, else the call kept when it was carried). [{"tool", "args", "request", "fingerprint"}]."""
    from . import readycard
    out: List[Dict[str, Any]] = []
    c = ((getattr(req, "status", None) or {}).get("confirm") or {}) if req is not None else {}
    rid = int(getattr(req, "id", 0) or 0)
    if c.get("tool"):
        out.append({"tool": str(c["tool"]), "args": dict(c.get("args") or {}), "request": rid})
    for entry in _p(req).get(readycard.CARRIES) or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        other = manager.store.get_request(int(entry["id"])) if manager is not None else None
        oc = ((other.status or {}).get("confirm") or {}) if other is not None else {}
        tool, args = (oc.get("tool"), oc.get("args")) if oc.get("tool") else (entry.get("tool"), entry.get("args"))
        out.append({"tool": str(tool or ""), "args": dict(args or {}), "request": int(entry["id"])})
    for h in out:
        h["fingerprint"] = fingerprint(h["tool"], h["args"])
    return out


def _to_and_channel(req: Any, w: Dict[str, Any], manager: Any) -> Tuple[str, str]:
    from . import cardtemplates, emailcard, outcomes, readycard, writekinds
    tool, args = str(w.get("tool") or ""), dict(w.get("args") or {})
    if tool == outcomes.SEND_TOOL:
        dest = readycard.send_dest(req, args, manager)
        who = "you" if dest.get("owner") else _one(dest.get("who") or args.get("to") or "", 80)
        return who, readycard._surface_word(dest.get("mode") or args.get("surface") or "")
    if tool == writekinds.CALL_TOOL:
        return readycard.call_who(req, args, manager), "phone"
    if readycard.held_response({"tool": tool, "args": args}) is not None:
        msg = emailcard.from_call(args)
        return ", ".join(n or a for n, a in msg.get("to") or []), "email"
    return "", cardtemplates.connection_title(tool)


def _write(req: Any, w: Dict[str, Any], manager: Any) -> Dict[str, Any]:
    """One requested write as the record keeps it, from the write a card offers (readycard.requested_writes)."""
    from . import cardids, readycard
    tool, args = str(w.get("tool") or ""), dict(w.get("args") or {})
    kind = str(w.get("kind") or "")

    def guard(text: Any) -> str:
        return cardids.guard(_one(text), req, tool=tool, args=args, where="suggestion record")
    ready = w.get(readycard.READY) if isinstance(w.get(readycard.READY), dict) else {}
    changes = [{"what": guard(c.get("what")), "from": guard(c.get("from")), "to": guard(c.get("to"))}
               for c in ready.get("changes") or [] if isinstance(c, dict) and readycard._sets(args, c.get("to"))]
    to, channel = _to_and_channel(req, w, manager)
    does: List[str] = []
    if kind not in REPLY_KINDS:
        does = [guard(x) for x in readycard.will_lines(req, w, manager) if str(x or "").strip()] or \
            [guard(w.get("label"))]
    return {"label": guard(w.get("label")), "kind": kind, "tool": tool, "arguments": args, "to": guard(to),
            "channel": guard(channel), "items": [guard(x) for x in readycard.file_names(args)], "changes": changes,
            "why": guard(w.get("why")), "does": does, "request": int(w.get("rid") or 0),
            "press": str(w.get("data") or ""), "open": bool(w.get("open")), "fingerprint": fingerprint(tool, args)}


# -- assembled by code ----------------------------------------------------------------------------------------------

def card_kind(req: Any) -> str:
    from . import readycard
    if readycard.email_item(req) and not readycard.schoolwork_of(req) and not readycard.is_fix(req):
        if readycard.reply_only_if_held(req) and not readycard.draft_card(req):
            return "email own"
        return "email draft" if readycard.draft_card(req) else "email ready"
    return "fix" if readycard.is_fix(req) else "ready"


def build(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> Dict[str, Any]:
    """THE record of a suggestion about an arriving item, assembled by code from the request's stored state: the
    run's declared fields (header, source, steps), the original as code read it, the requested writes (each a held
    call), the response, what was done after his approval, the notes, and why no write for the work was prepared
    when none was. Raises replydraft.MissingResponse for a card about an email that has no response (no such card is
    made). Never stores anything (current does)."""
    from . import askcard, cardids, cardspec, mailwork, readycard, replydraft
    p = _p(req)
    rid = int(getattr(req, "id", 0) or 0)
    c, d = readycard.call_of(req, confirm, manager)
    f = readycard.fields(req, c, d)
    kind = card_kind(req)
    email = kind.startswith("email ")
    own = kind == "email own"

    def guard(text: Any) -> str:
        return cardids.guard(_one(text), req, where="suggestion record")
    orig, missing = readycard.original_email(req)
    mail = readycard.card_mail(req, c, d, own=own) if email else None
    open_ = str(getattr(req, "state", "pending") or "pending") == "pending"
    writes = [_write(req, w, manager) for w in readycard.requested_writes(req, c, manager, open_=open_)]
    shown = [w for w in writes if w["open"]]
    asked, work = asked_of(req)
    work_writes = [w for w in writes if w["kind"] not in REPLY_KINDS]
    not_prepared = guard(not_prepared_why(req)) if work and not work_writes else ""
    notes = [str(n) for n in (readycard.card_notes(req, c) if email else []) if str(n).strip()]
    if not_prepared:
        # The reason is the card's Will do line now, never also a note.
        notes = [n for n in notes if not n.startswith(NOT_PREPARED_START)]
    why = [n for n in notes if n.startswith(cardspec.NO_WRITE_WHY)]
    rest = [n for n in notes if n not in why]
    reply_writes = [w for w in shown if w["kind"] in REPLY_KINDS]
    if email and open_ and (not shown or (mail is not None and not reply_writes)) and not why:
        # A card that shows a reply offers its Send and Draft, or one line says why not.
        line = readycard.no_write_line(req, c)
        why = [line] if line else []
    work_notes = [n for n in rest if n.startswith("The work it asks for")]
    others = [n for n in rest if n not in work_notes]
    changed = _one((p.get(readycard.MARK) or {}).get("changed") or "")
    notes = [guard(n) for n in why + work_notes + ([changed] if changed else []) + others][:NOTES_MAX]
    item = p.get("item") or {}
    rec = mailwork.record_of(p)
    by_print = {w["fingerprint"]: w["label"] for w in writes if w["kind"] != "draft"}
    done = []
    for e in readycard.done_entries(req):
        done.append({"lines": [guard(x) for x in readycard.done_lines(e)],
                     "files": [guard(x) for x in e.get("files") or []],
                     "write": by_print.get(str(e.get("fingerprint") or ""), "")})
    source = {"surface": readycard._surface(req), "from": guard(readycard._who(req)),
              "confirmed": bool(rec.get("proven")),
              "when": askcard.short_when(item.get("when")) if item.get("when") else "",
              "line": guard(f["source"]), "open": readycard.email_link_of(item) if email else ""}
    from . import blockedwrites
    blocked = [guard(x) for x in blockedwrites.not_prepared_lines(req)]
    sender_line = mailwork.SENDER_UNKNOWN if shown and blockedwrites.unconfirmed(req) else ""
    return {"about": guard(f["header"]), "source": source,
            "original": {"email": orig, "missing": str(missing or ""), "earlier": readycard.earlier_emails(req),
                         "label": readycard.original_label(req)},
            "asked": guard(asked), "work": work, "did": [guard(s) for s in f["plan"]], "writes": writes,
            "response": mail, "not_prepared": not_prepared, "blocked": blocked, "sender_line": sender_line,
            "done": done, "notes": notes, "open": open_,
            "card": kind, "request": rid}


def current(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> Dict[str, Any]:
    """The record of this request as it stands now, assembled by code (build), kept on the request under KEY when it
    changed, its rules checked (problems) and any broken one logged."""
    record = build(req, confirm, manager)
    broken = problems(record, held_calls(req, manager))
    if broken:
        logger.warning("[suggestion] #%s the record breaks its rules: %s", record["request"], "; ".join(broken))
    store = getattr(manager, "store", None) if manager is not None else None
    if store is not None and record["request"]:
        try:
            kept = ((getattr(req, "status", None) or {}).get(KEY))
            fresh = store.get_request(int(record["request"]))
            kept = ((fresh.status or {}).get(KEY)) if fresh is not None else kept
            if kept != record:
                store.put_status(int(record["request"]), KEY, record)
            if isinstance(getattr(req, "status", None), dict):
                req.status[KEY] = record
        except Exception as exc:  # noqa: BLE001 - the card still goes from the record it was built from
            logger.warning("[suggestion] #%s the record could not be kept (%s)", record["request"],
                           type(exc).__name__)
    return record


def stored(req: Any) -> Optional[Dict[str, Any]]:
    """The record kept on the request, or None."""
    got = ((getattr(req, "status", None) or {}).get(KEY)) if req is not None else None
    return got if is_record(got) else None


def keep(manager: Any, req: Any) -> Optional[Dict[str, Any]]:
    """The record assembled and kept now (the end of a prepared run). Never raises."""
    from . import readycard
    try:
        fresh = manager.store.get_request(int(req.id)) or req
        if not readycard.marked(fresh):
            return None
        return current(fresh, manager=manager)
    except Exception as exc:  # noqa: BLE001 - the card path assembles it again
        logger.info("[suggestion] #%s no record kept (%s)", getattr(req, "id", 0), type(exc).__name__)
        return None


# -- the card's data, from the record alone ---------------------------------------------------------------------

RECORD = "record"     # the card data's own copy of the record it was made from (the check reads it)


def card_data(record: Dict[str, Any]) -> Dict[str, Any]:
    """The data cardspec.email_card lays a card about an email out from, made from the record alone: the buttons are
    the record's open writes, each write that is not the response's Send or Draft has its Will do block (its `does`),
    and not_prepared is the Will do line when there is no write for the work."""
    writes = [w for w in record.get("writes") or [] if isinstance(w, dict) and w.get("open")]
    will = [list(w.get("does") or [w.get("label")]) for w in writes if w.get("kind") not in REPLY_KINDS]
    if record.get("not_prepared"):
        will.append([record["not_prepared"]])
    will += [[str(x)] for x in record.get("blocked") or [] if str(x or "").strip()]
    from . import ownertext, readycard
    orig = record.get("original") or {}
    source = record.get("source") or {}
    return {"kind": record.get("card") or "email ready", "rid": int(record.get("request") or 0),
            "header": record.get("about") or "", "source": source.get("line") or "",
            "original": orig.get("email"), "missing": orig.get("missing") or "", "earlier": list(orig.get("earlier") or []),
            "original_label": orig.get("label") or "",
            "partial": readycard.PARTIAL.format(why=ownertext.one_line(str(orig["missing"]), 80))
            if orig.get("email") and orig.get("missing") else "",
            "link": source.get("open") or "", "response": record.get("response"), "steps": list(record.get("did") or []),
            "done": [list(e.get("lines") or []) for e in record.get("done") or [] if isinstance(e, dict)],
            "will_do": will, "notes": list(record.get("notes") or []) + (
                [record["sender_line"]] if record.get("sender_line") else []),
            "writes": [{"label": w.get("label"), "data": w.get("press"), "kind": w.get("kind")} for w in writes],
            "suggested": record.get("card") in ("email ready", "email draft"), RECORD: record}


# -- the check --------------------------------------------------------------------------------------------------

_TYPES = {"str": str, "bool": bool, "int": int, "dict": dict}


def _type_ok(value: Any, kind: str) -> bool:
    if kind.endswith(" or null") and value is None:
        return True
    kind = kind.replace(" or null", "")
    if kind.startswith("list"):
        return isinstance(value, list)
    if kind in _TYPES:
        return isinstance(value, _TYPES[kind]) and not (kind == "int" and isinstance(value, bool))
    return isinstance(value, dict)


def _ids(text: Any) -> bool:
    from . import cardids
    return bool(cardids.find(str(text or "")))


def problems(record: Any, held: Optional[Sequence[Dict[str, Any]]] = None) -> List[str]:
    """Every rule of the record it breaks ([] when it keeps them all), each named (RULES). `held`: the calls held for
    the request (held_calls); with it, the record must name each of them and nothing else."""
    from . import replydraft, writekinds
    if not isinstance(record, dict):
        return [rule("not a record")]
    out: List[str] = []
    for name, spec in FIELDS.items():
        if name not in record:
            if spec["required"] is True:
                out.append(rule("missing field", field=name))
            continue
        if not _type_ok(record[name], spec["type"]):
            out.append(rule("wrong type", field=name, type=spec["type"]))
    for name in record:
        if name not in FIELDS:
            out.append(rule("unknown field", field=name))
    if out:
        return out
    about = str(record["about"])
    if not about.strip() or "\n" in about:
        out.append(rule("about one line"))
    source = record["source"]
    for name in source:
        if name not in SOURCE_FIELDS:
            out.append(rule("unknown field", field=f"source.{name}"))
    if not str(source.get("line") or "").strip():
        out.append(rule("source line"))
    orig = record["original"]
    for name in orig:
        if name not in ORIGINAL_FIELDS:
            out.append(rule("unknown field", field=f"original.{name}"))
    if not isinstance(orig.get("email"), dict) and not str(orig.get("missing") or "").strip():
        out.append(rule("original"))
    if not [s for s in record["did"] if str(s or "").strip()]:
        out.append(rule("no step"))
    notes = record["notes"]
    if len(notes) > NOTES_MAX:
        out.append(rule("notes max"))
    if any(not isinstance(n, str) or "\n" in n or not n.strip() for n in notes):
        out.append(rule("note one line"))
    for name in SHOWN:
        values = record[name] if isinstance(record[name], list) else [record[name]]
        if any(_ids(v) for v in values):
            out.append(rule("identifier", field=name))
    if _ids(source.get("line")) or _ids(source.get("from")):
        out.append(rule("identifier", field="source"))
    writes = record["writes"]
    for n, w in enumerate(writes, 1):
        if not isinstance(w, dict):
            out.append(rule("write field", n=n, field="anything"))
            continue
        for name, spec in WRITE_FIELDS.items():
            if name not in w or not _type_ok(w[name], spec["type"]):
                out.append(rule("write field", n=n, field=name))
        for name in w:
            if name not in WRITE_FIELDS:
                out.append(rule("unknown field", field=f"writes[{n}].{name}"))
        label = str(w.get("label") or "")
        if not label.strip():
            out.append(rule("write field", n=n, field="label"))
        if label.split(" ")[0] in writekinds.BANNED:
            out.append(rule("banned label", n=n))
        if str(w.get("fingerprint") or "") != fingerprint(str(w.get("tool") or ""), w.get("arguments")):
            out.append(rule("fingerprint", n=n, label=label))
        if w.get("kind") not in REPLY_KINDS and not [x for x in w.get("does") or [] if str(x or "").strip()]:
            out.append(rule("no does", n=n, label=label))
        for name in WRITE_SHOWN:
            values = w.get(name) if isinstance(w.get(name), list) else [w.get(name)]
            if any(_ids(v) for v in values):
                out.append(rule("identifier", field=f"writes[{n}].{name}"))
    if held is not None:
        prints = {str(h.get("fingerprint") or fingerprint(h.get("tool"), h.get("args"))): str(h.get("tool") or "")
                  for h in held}
        for n, w in enumerate(writes, 1):
            if isinstance(w, dict) and str(w.get("fingerprint") or "") not in prints:
                out.append(rule("not held", n=n, label=str(w.get("label") or "")))
        named = {str(w.get("fingerprint") or "") for w in writes if isinstance(w, dict)}
        for fp, tool in prints.items():
            if fp not in named:
                out.append(rule("held left out", tool=tool.rsplit("__", 1)[-1]))
    seen: Dict[str, str] = {}
    for w in writes:
        if not isinstance(w, dict) or w.get("kind") == "draft":
            continue                                   # Draft saves the held reply call as a draft: the same call
        fp = str(w.get("fingerprint") or "")
        if fp in seen:
            out.append(rule("twice", label=str(w.get("label") or "")))
        seen[fp] = str(w.get("label") or "")
    resp = record.get("response")
    if record["card"] in ("email ready", "email draft") and resp is None:
        out.append(rule("no response"))
    if isinstance(resp, dict):
        for problem in replydraft.problems(replydraft.from_message(resp)) if replydraft.from_message(resp) else \
                ["no To, Subject or body"]:
            out.append(rule("bad response", problem=problem))
        if _ids(resp.get("subject")):
            out.append(rule("identifier", field="response.subject"))
        from . import cardspec
        replies = [w for w in writes if isinstance(w, dict) and w.get("open") and w.get("kind") in REPLY_KINDS]
        why = any(str(nn).startswith(cardspec.NO_WRITE_WHY) for nn in notes)
        if record["open"] and not replies and not why:
            out.append(rule("reply writes"))
    work = [w for w in writes if isinstance(w, dict) and w.get("kind") not in REPLY_KINDS]
    line = str(record.get("not_prepared") or "")
    if record["work"] and not work and not line.strip():
        out.append(rule("not prepared missing"))
    if line and not line.startswith(NOT_PREPARED_START):
        out.append(rule("not prepared form"))
    if line and work:
        out.append(rule("not prepared extra"))
    if line and ("\n" in line or _ids(line)):
        out.append(rule("identifier", field="not_prepared") if _ids(line) else rule("note one line"))
    return out
