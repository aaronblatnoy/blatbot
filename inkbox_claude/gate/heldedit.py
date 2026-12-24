"""His words after Edit on a held write's card change what the held call carries; his yes then carries out exactly that.

The owner, 2026-12-24: "i would also like an edit button fro approvals." Tapping Edit, the question that asks him what to
change, and tying his next message to the card are the suggested card's own flow (gate/cardedit.py, gate/editanswer.py,
gate/cardanswer.py). Its Decide step (manager.decide_request "edit") ends here for a held call:

* `apply` changes the call. One tool-less model turn is given the call's content fields and his words and hands back new
  values; code accepts only a change it can check (`problems`): fields the call has (or an email's or an event's usual
  optional ones), each of the same type, a time still a time, and no recipient that is neither already on the call nor in
  his own words. The tool, every identifier and every other argument stay as they were.
* The changed call replaces the held one everywhere it is kept: the card's call (`confirm`), and the call a paused run
  waits on (`deferred.input`), which is what a press of Send, every own tool's check and the card's hash are read from.
  The call the run's session will make again on its resume is kept beside it (ASKED), and `resumed` hands the executor's
  hook the changed one to carry out in its place. So a press before the change never lets the changed call go, and the
  unchanged one can never run after it.
* The card is laid out again in place, and one short line answers him on it. A card that takes several messages goes
  again as a new card, and the older one says it was replaced.

Before this, an edit left the held call as it was: his yes after it carried out the unchanged one.

`can_edit` says which cards carry Edit: those whose call has content this can change. None for a browser step, a command
or a script, a deletion or a cancelled event, a change to an email in its mailbox (Trash, archive, a label, read), a quiz's
submission (its answers are in the quiz itself), and who may read a kept text. Work prepared for an arriving item always
has it: his words run that work again (prepare.prompt_for), and so does a merge (codework.revise)."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

from . import outline, ownertext

logger = logging.getLogger(__name__)

ASKED = "asked_input"          # in status["deferred"]: the call as the paused run made it, once his words changed it
EDITS = "held_edits"           # request status: what he asked to change in its held call, in order
CHANGED = "Changed."           # the one line that answers him, a reply on the card laid out again
TRIES = 2

# An argument that says where the call goes or how the tool works, never its content.
_ROUTING_RE = re.compile(r"(?:^|_)(?:id|ids|uuid|uid|key|token|ref|refs|references|thread|chat|account|server|profile|region|"
                         r"confirm|action|surface|mode|format|timezone|calendar|in_reply_to|include_signature|"
                         r"user_google_email|files?|file_paths?|attachments?|attachment_paths?|images?|path|cwd|url|pr|repo)$",
                         re.I)
_RECIPIENTS = ("to", "cc", "bcc", "recipients", "to_email", "attendees", "attendee_emails")
_EMAIL_ADDS = {"cc": [], "bcc": [], "subject": ""}
_EVENT_ADDS = {"location": "", "description": "", "attendees": []}
_ADDRESS_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

SYSTEM = (
    "You change one held action before the owner approves it. You are given the action's content fields as JSON and the "
    "change the owner asked for in their own words. Return the fields that change, whole, with the change made and every "
    "other word of them kept exactly as written: never a summary, a comment or a placeholder. Keep each field's type and "
    "its format (a date and time keeps its exact format and offset; HTML stays HTML). Use only a recipient, name, figure or "
    "date that is already in the fields or in the owner's words; never invent one. When the owner asks for something these "
    "fields cannot carry (a different kind of action, a question, not doing it at all), say so instead. Reply with one JSON "
    "object only: {\"changes\": {field: new value}} or {\"cannot\": \"why, in a few words\"}.")
FILES = "files"
FILES_RULE = (
    " \"files\" is the list of files the message carries, by name. When the owner's words change which files go, or how many, "
    "give \"files\" whole: every file to send, each name copied exactly from \"files\" or from \"files that can be added\" "
    "(files the owner was shown lately; \"shows\" says what each one is). \"A few\", \"several\", \"multiple\" or \"more\" means "
    "every one of them that fits what the owner first asked for, at least two, and only the newest version of each. When "
    "they add one (\"also\"), keep the ones already there. When \"text\" names what the files are, change it so it is true "
    "of the new list.")


# -- which calls, and which of their fields ----------------------------------------------------------------------

def _content(value: Any) -> bool:
    if isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):         # a record's own fields ("fields": {"stage": "won"})
        return bool(value) and all(isinstance(x, (str, int, float, bool)) for x in value.values())
    return isinstance(value, list) and bool(value) and all(isinstance(x, (str, dict)) for x in value)


def fields(tool: str, args: Optional[Dict[str, Any]], d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The content of a held call his words can change: {argument: its value}, with an email's or an event's usual
    optional fields empty when the call has none. {} for a call with nothing to change."""
    from . import cardids, cardtemplates, heldcall, hosttools, outcomes, savedtexts, schoolwork, writekinds
    tool, args, d = str(tool or ""), dict(args or {}), d or {}
    kind = str(d.get("kind") or "")
    if (tool in (savedtexts.SHARE_TOOL, schoolwork.SUBMIT_TOOL, hosttools.MAC_SHELL_TOOL) or cardtemplates.is_web(tool)
            or heldcall.is_script(tool, args) or heldcall.is_command(tool)):
        return {}
    if kind == "message delete" or writekinds.of_call(tool, args) == "delete" or (
            writekinds.mailbox_kind(tool, args) in ("archive", "label", "mark_read")):
        return {}
    if kind == "calendar" and cardtemplates.calendar_action(args, d, tool) == "cancel":
        return {}
    if kind in ("submit", "school"):
        # Which work goes to which course is not his to retype here, and its file is made again by its own run.
        args = {k: v for k, v in args.items() if k in ("comment", "text")}
    if tool == outcomes.SEND_TOOL:
        # The assistant's own message: who it goes to is found again from their name, so only its words change here.
        args = {k: v for k, v in args.items() if k in ("text", "message", "subject")}
    out = {k: v for k, v in args.items() if not _ROUTING_RE.search(k) and _content(v)
           and not (isinstance(v, (str, int)) and not isinstance(v, bool) and cardids.opaque(v, k))}
    if not any(isinstance(v, (str, list, dict)) or (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in out.values()):
        return {}
    adds = _EMAIL_ADDS if kind == "email" else _EVENT_ADDS if kind == "calendar" and any(
        k in args for k in ("start_time", "start", "summary")) else {outline.FIELD: []} if kind == "agent" else {}
    return {**out, **{k: v for k, v in adds.items() if args.get(k) in (None, "", [])}}


def can_edit(req: Any, tool: str, args: Optional[Dict[str, Any]], d: Optional[Dict[str, Any]] = None) -> bool:
    """Whether a held call's card carries Edit: its content can be changed, or his words run its work again."""
    from . import codework, savedtexts
    if tool == savedtexts.SHARE_TOOL:
        return False
    if tool == codework.MERGE_TOOL or "prepare" in ((getattr(req, "status", None) or {}) if req is not None else {}):
        return True
    return bool(fields(tool, args, d))


def last_change(req: Any) -> str:
    """What he last asked to change on this card, for its note; "" when nothing was."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    p = status.get("prepare") or {}
    said = (status.get(EDITS) or [""])[-1] or (p.get("change") if p.get("revised") else "")
    return ownertext.one_line(str(said or ""))


# -- the change --------------------------------------------------------------------------------------------------

def _is_time(value: Any) -> bool:
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}", value.strip()):
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _said_people(value: Any) -> List[str]:
    """Every recipient a value names: its addresses, else its names."""
    out: List[str] = []
    for one in value if isinstance(value, (list, tuple)) else [value]:
        if isinstance(one, dict):
            one = one.get("email") or one.get("address") or one.get("name") or ""
        found = _ADDRESS_RE.findall(str(one or ""))
        out += found or [x.strip() for x in str(one or "").split(",") if x.strip()]
    return out


def problems(have: Dict[str, Any], changes: Any, words: str, args: Optional[Dict[str, Any]] = None) -> List[str]:
    """What is wrong with the values handed back for a held call ([] when every one can stand)."""
    if not isinstance(changes, dict) or not changes:
        return ["no field was changed"]
    known = " ".join(json.dumps(v, ensure_ascii=False, default=str) for v in (args or have).values()).casefold()
    known += " " + str(words or "").casefold()
    out: List[str] = []
    for key, new in changes.items():
        if key not in have:
            out.append(f"{key} is not a field of this action")
            continue
        old = have[key]
        same = isinstance(new, bool) == isinstance(old, bool) and (
            isinstance(new, (int, float)) if isinstance(old, (int, float)) else
            isinstance(new, str) if isinstance(old, str) else isinstance(new, dict) and set(new) == set(old)
            if isinstance(old, dict) else isinstance(new, list))
        if not same:
            # An email's people may be one string or a list, as the call had them.
            out.append(f"{key} must stay a {type(old).__name__}")
            continue
        if isinstance(old, list) and old and any(type(x) is not type(old[0]) for x in new):
            out.append(f"{key} must keep the form of its items")
        if isinstance(old, str) and old.strip() and not str(new).strip() and key not in _RECIPIENTS[1:3]:
            out.append(f"{key} cannot be empty")
        if _is_time(old) and not _is_time(new):
            out.append(f"{key} must stay a date and time in the same format")
        if key in _RECIPIENTS:
            if key in ("to", "recipients", "to_email") and not _said_people(new):
                out.append(f"{key} cannot be empty")
            out += [f"{who} is neither on the action nor in the owner's words" for who in _said_people(new)
                    if who.casefold() not in known]
    if not out and all(changes[k] == have[k] for k in changes):
        out.append("nothing changed")
    return out


def _with_caption(f: Any, shown: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """A file of the call with the caption it was sent to him with, when it was."""
    from . import sentmedia
    d = dict(f) if isinstance(f, dict) else {"path": str(f)}
    hit = next((s for s in shown or [] if s["path"] == sentmedia._path(f)), None)
    return {**d, "caption": hit["caption"]} if hit else d


async def revise(tool: str, args: Dict[str, Any], words: str, d: Optional[Dict[str, Any]] = None, *,
                 ask: Optional[Callable[[str, str], Awaitable[str]]] = None, rid: int = 0,
                 shown: Optional[List[Dict[str, Any]]] = None, first: str = "") -> Optional[Dict[str, Any]]:
    """The held call's arguments with his change made, checked by code; None when his words ask for something its
    fields cannot carry, or no change that holds came back. `shown`: the files he was sent lately (sentmedia.recent),
    which a message with files may carry too; `first`: what he first asked for, in his words."""
    from . import outcomes, sentmedia
    have = fields(tool, args, d)
    carried = args.get(FILES) if isinstance(args.get(FILES), list) else []
    by_name: Dict[str, Any] = {}
    if tool == outcomes.SEND_TOOL and (carried or shown):
        # The files of a message are changed by name; where each is stored is never shown to the model.
        by_name = dict(zip(sentmedia.names([_with_caption(f, shown) for f in carried]), carried))
        have = {**have, FILES: list(by_name)}
        paths = {sentmedia._path(f) for f in carried}
        for f in shown or []:
            if f["path"] not in paths:
                by_name.setdefault(f["name"], {"path": f["path"], "name": f["name"]})
    if not have:
        return None
    if ask is None:
        from . import prepare
        ask = prepare.ask_model
    more = [{"name": f["name"], "shows": " ".join(str(f.get("caption") or "").split())[:160]} for f in shown or []
            if f["name"] in by_name and f["name"] not in have.get(FILES, [])] if FILES in have else []
    prompt = json.dumps({"fields": have, "the owner's change": str(words or "").strip(),
                         **({"files that can be added": more} if more else {}),
                         **({"what the owner first asked for": first} if first and FILES in have else {})},
                        ensure_ascii=False, default=str)
    agent = "brief" in have and outline.FIELD in have
    system, said = SYSTEM + (outline.EDIT_RULE if agent else "") + (FILES_RULE if FILES in have else ""), ""
    for n in range(TRIES):
        try:
            raw = await ask(system, prompt + (f"\nYour last answer could not be used: {said}." if said else ""))
            found = re.search(r"\{.*\}", str(raw or ""), re.S)
            got = json.loads(found.group(0)) if found else {}
        except Exception as exc:  # noqa: BLE001 - no change that can be checked
            logger.warning("[edit] #%s the change to its held call could not be made (%s)", rid, type(exc).__name__)
            said = "it was not one JSON object"
            continue
        if isinstance(got, dict) and got.get("cannot"):
            logger.info("[edit] #%s his change is not one its held call can carry", rid)
            return None
        changes = got.get("changes") if isinstance(got, dict) else None
        wrong = problems(have, changes, words, args)
        if not wrong and FILES in changes:
            wrong = [f"{n!r} is not one of the files" for n in changes[FILES] if n not in by_name]
            if not changes[FILES]:
                wrong.append("files cannot be empty")
        if not wrong and agent:
            changes, wrong = outline.edited(have, changes, last=n == TRIES - 1)
        if not wrong:
            made = {**args, **{k: v for k, v in changes.items() if v != have[k]}}
            if FILES in changes and changes[FILES] != have[FILES]:
                made[FILES] = [by_name[n] if isinstance(by_name[n], dict) else {"path": str(by_name[n]), "name": n}
                               for n in dict.fromkeys(changes[FILES])]
            return made
        said = "; ".join(wrong)
        logger.warning("[edit] #%s a change to its held call was refused: %s", rid, said)
    return None


def changed_status(status: Dict[str, Any], args: Dict[str, Any], words: str) -> Dict[str, Any]:
    """A request's status with its held call's arguments replaced, wherever the call is kept."""
    out = dict(status)
    out["confirm"] = {**(out.get("confirm") or {}), "args": args}
    deferred = out.get("deferred") or {}
    if deferred.get("id"):
        out["deferred"] = {**deferred, "input": args, ASKED: deferred.get(ASKED, deferred.get("input"))}
    out[EDITS] = (list(out.get(EDITS) or []) + [" ".join(str(words or "").split())])[-12:]
    out.pop("card_edit_at", None)
    return out


def _changed_message(status: Dict[str, Any], args: Dict[str, Any], words: str) -> Dict[str, Any]:
    """The status of a held message with its words replaced: the ones that go, and the ones its fallback would carry."""
    held = dict(status.get("held_message") or {})
    held["text"] = str(args.get("text") or "")
    meta = dict(held.get("meta") or {})
    if isinstance(meta.get("_fallback"), dict):
        meta["_fallback"] = {**meta["_fallback"], "text": held["text"]}
    held["meta"] = meta
    out = {**status, "held_message": held, EDITS: (list(status.get(EDITS) or []) + [" ".join(str(words or "").split())])[-12:]}
    out.pop("card_edit_at", None)
    return out


def resumed(deferred: Dict[str, Any], args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The call to carry out when a paused run makes its held call again: the held call itself, or the one his words
    made of it. None when this is not that call."""
    if args != deferred.get(ASKED, deferred.get("input")):
        return None
    return dict(deferred.get("input") or {}) if ASKED in deferred else args


def told_run(result: Dict[str, Any], ran: Dict[str, Any], asked: Dict[str, Any]) -> Dict[str, Any]:
    """The hook's allow for a call his words changed: the changed input runs, and the run is told so, so what it says
    afterwards is about what was really done."""
    out = result.get("hookSpecificOutput") or {}
    if ran == asked or out.get("permissionDecision") != "allow":
        return result
    now = {k: v for k, v in ran.items() if asked.get(k) != v}
    note = (f"{_OWNER_FIRST} changed this call on its card before approving it. It runs with these values instead of "
            "yours: " + json.dumps(now, ensure_ascii=False, default=str))
    return {**result, "hookSpecificOutput": {**out, "updatedInput": ran, "additionalContext": note}}


async def apply(manager: Any, req: Any, words: str, *, by_owner: bool = True, quiet: bool = False
                ) -> Optional[Dict[str, Any]]:
    """His words change this request's held call and its card is laid out again. The answer decide_request gives, or
    None when his change is not one the call can carry (the caller then takes his words as instructions for the work).
    `quiet`: he is looking at the card (the console), so no line answers him."""
    from . import approvalcard, askcard
    rid = int(req.id)
    c = approvalcard.call_of(req)
    tool, args = str(c.get("tool") or ""), dict(c.get("args") or {})
    held = askcard.held_hash(tool, args)
    from . import outcomes, sentmedia
    shown = (sentmedia.recent(manager) if tool == outcomes.SEND_TOOL and by_owner
             and not (req.status or {}).get("held_message") else [])
    asked = " / ".join(x for x in [str(req.original_message or ""), *((req.status or {}).get(EDITS) or [])] if x)
    new = await revise(tool, args, words, askcard.describe(req, tool, args, manager=manager, about=c.get("about")), rid=rid,
                       shown=shown, first=asked[:1500])
    if new is None:
        return None
    return await put(manager, req, new, words, by_owner=by_owner, quiet=quiet, held=held)


async def put(manager: Any, req: Any, new: Dict[str, Any], words: str, *, by_owner: bool = True, quiet: bool = False,
              held: str = "") -> Dict[str, Any]:
    """The held call of this request becomes `new` everywhere it is kept, and its one card is laid out again. `held`:
    the hash of the call the change was made to; a call that has moved on since is left alone."""
    from . import approvalcard, askcard, draftcopy, learned
    from .store import EDIT_MARK
    store, rid = manager.store, int(req.id)
    c = approvalcard.call_of(req)
    tool, args = str(c.get("tool") or ""), dict(c.get("args") or {})
    held = held or askcard.held_hash(tool, args)
    fresh = store.get_request(rid) or req
    now = approvalcard.call_of(fresh)
    if fresh.state != "pending" or askcard.held_hash(str(now.get("tool") or ""), now.get("args") or {}) != held:
        return {"ok": False, "state": fresh.state, "error": manager.already_text(fresh)}
    before = await _messages(manager, fresh)
    if (fresh.status or {}).get("held_message"):
        status = _changed_message(fresh.status, new, words)
        prompt = json.dumps(status["held_message"], sort_keys=True, ensure_ascii=False)     # what its card is hashed from
    else:
        status = changed_status(fresh.status or {}, new, words)
        if by_owner:
            learned.stash_edit(status, c, words)
        prompt = str(fresh.prompt or "").split(f"\n\n{EDIT_MARK}")[0] + f"\n\n{EDIT_MARK}\n" + "\n".join(status[EDITS])
    store.revise_prompt(rid, prompt)
    store.set_state(rid, "pending", status=status)
    fresh = store.get_request(rid) or fresh
    try:
        await draftcopy.retire(manager, fresh, status)        # a draft saved of the call as it was goes to Trash
    except Exception:  # noqa: BLE001 - the card shows the changed call either way
        logger.debug("[edit] #%s its earlier saved draft was not retired", rid, exc_info=True)
    logger.info("[edit] #%s its held call was changed at his word (%s)", rid, ", ".join(
        k for k in new if new[k] != args.get(k)))
    await _show(manager, fresh, before, quiet=quiet)
    return {"ok": True, "state": "pending", "error": "", "revised": True}


# -- the card, again ---------------------------------------------------------------------------------------------

async def _messages(manager: Any, req: Any) -> int:
    """How many messages this request's card takes on Telegram."""
    from . import approvalcard, askcard, cardspec
    try:
        text = await askcard.held_card(manager, req, approvalcard.call_of(req))
        rest, _markup, _more, follow = askcard.render_card(text, int(req.id), "telegram", req=req, manager=manager)
        return len(cardspec.continued(rest) + follow)
    except Exception:  # noqa: BLE001 - not known to be one: a new card goes
        logger.debug("[edit] #%s its card could not be measured", getattr(req, "id", 0), exc_info=True)
        return 2


async def _show(manager: Any, req: Any, before: int, *, quiet: bool) -> None:
    """The card laid out again with the changed call: in place when it is one message, with one short reply on it; else
    as a new card, as which the older one says it was replaced (manager.send_to_approver)."""
    from . import approvalcard, askcard
    rid = int(req.id)
    if before == 1 and await _messages(manager, req) == 1:
        try:
            laid = await askcard.rerender(manager, rid)
        except Exception:  # noqa: BLE001 - the new card below says it
            logger.warning("[edit] #%s its card could not be laid out again in place", rid, exc_info=True)
            laid = {"error": "not laid out"}
        if not laid.get("error"):
            if quiet:
                return
            card = str((manager.store.newest_card(rid) or {}).get("provider_message_id") or "").rsplit(":", 1)[-1]
            await manager.send_to_approver(CHANGED, kind="reply", channel="telegram", exact=True, about=req,
                                           extra_meta={"telegram_reply_to": card} if card else None)
            return
    await manager.send_to_approver(await askcard.held_card(manager, req, approvalcard.call_of(req)),
                                   kind="approval", ask=rid, exact=True)
