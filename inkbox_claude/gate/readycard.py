"""The ready card: an arriving item's work is done first, and its one card is the finished write with the ways it
can leave.

The owner, 2026-12-17, after a card for a colleague's email offered a plan with Yes / No and said "Started." on
his Yes: "again, the reply should already be ready", and "instead of yes, no, edit, give like a list of writes
that i can approve, like send, draft, skip, edit". The design he gave the night before: suggested actions are
acted on but hold no hard write ("emails shouldn't send, codes shouldn't merge"), and what the run needs to finish
reaches him as one structured card.

So every arriving item that earns a card is prepared first (gate/arrive.py, ARRIVE_WORK_FIRST), and its prepared
request carries the `arrive` mark (MARK). For such a request:

* the run's write is held, never performed (permhook): no Always rule lets it through and it sends him nothing
  while it works; it declares the card's fields (header, source, the plan saying what was done, `options`) with
  state_why right before the held write, or delivers a result that has no outgoing write (deliver_result);
* the card is built only from those fields, the held call itself and the files the work made, in the one order every
  card keeps (card): header, source line, the original's opening, the write exactly as it will go out, the numbered
  plan, one line per file, then the buttons; the files go with it as documents (attachments), never a text file of
  words the card shows;
* the buttons are the writes he can approve (options_for), from a fixed vocabulary (OPTIONS) that code knows how
  to carry out, labelled from the one table of writes (gate/writekinds.py), kept only when the held call can be
  carried out that way; Edit and Skip come last;
* each option is carried out by code from the stored call (manager.perform_confirmed for every write, the
  existing draft path for Draft); the card then says what was done (done_line); every tap is recorded with
  the option chosen (record_tap);
* an email card older than STALE_AFTER_S is checked against its thread before it is sent (thread_change);
* when the work cannot be prepared, the offer it would have been goes out instead, saying so (fallback_offer);
* work about an email never falls out into an offer without its reply: its card is a card about an email, built by
  the one builder of such cards from its data (email_data -> cardspec.email_card): the original and the response
  labelled and laid out as emails, the steps, at most two notes, and every suggested write as a button (card_writes:
  the work's own write carried from its own request, Send, Draft), then Edit and Skip; a write that cannot be offered
  is said in one line (no_write_line). When no held write can carry the reply (its mailbox allows no draft or send,
  the run failed or held nothing usable, its write failed the check, or it was never run) its one card is the draft
  card (DRAFT_CARD): the reply, its notes (gate/replydraft.py), and as its buttons the writes that mailbox allows
  (Send, Draft) carried out from the call code built from that reply (draft_card_call). A reply that still has a
  blank offers no Send and no Draft.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import ownertext

logger = logging.getLogger(__name__)

MARK = "arrive"                 # prepare status: this work came from an arriving item and was done first
READY = "ready"                 # the card's declared fields (on a held call, and the last ones on the prepare)
RESULT = "result"               # prepare status: a result for him with no outgoing write (deliver_result)
TAPS = "ready_taps"             # request status: every tap on a ready card, with the option chosen
DRAFT_CARD = "draft_card"       # prepare status: an email's card that carries its drafted reply and no held write
STALE_AFTER_S = 3600            # an email card older than this is checked against its thread before it goes
MAX_BUTTONS = 5

# The writes he can approve: what code carries out for each, and its button. Submit: a submission to the learning
# system (schoolwork.is_lms_submission), carried out by schoolwork.perform_assignment after its checks.
OPTIONS = ("send", "draft", "post", "merge", "open_pr", "save", "create", "submit")
# Each option's button: the one table of writes and their labels (gate/writekinds.py).
from .writekinds import LABELS  # noqa: E402
# The channels a card's files go on as files (the gateway's Telegram documents, iMessage media). On any other the
# card names each file and says how it went.
FILE_CHANNELS = ("telegram", "imessage")
NO_FILES_NOTE = " (sent as files with this card on Telegram or iMessage; this channel carries no files)"
# Every option but Draft carries out the held call itself (a tap is "yes"); Draft saves it in his drafts.
CHOICE = {o: ("draft" if o == "draft" else "yes") for o in OPTIONS}
COULD_NOT_PREPARE = "Tried to prepare this first; it could not be done"
SKIPPED = "Skipped."

_MERGE_RE = re.compile(r"(?:^|_)merge(?:_|$)")
_OPEN_PR_RE = re.compile(r"(?:^|_)(?:create|open)_(?:pull_request|pr)(?:_|$)")
_POST_RE = re.compile(r"(?:^|_)(?:post|publish)(?:_|$)")
_CREATE_RE = re.compile(r"(?:^|_)(?:create|add)_(?:calendar_)?(?:event|record|task|note|person|company|deal|"
                        r"opportunity|contact)s?(?:_|$)")
_SAVE_RE = re.compile(r"(?:^|_)(?:write|save|upload|create)_(?:drive_)?(?:file|doc|document)s?(?:_|$)|"
                      r"^mac_files_write$|^vault_write$")


# -- what a request is ----------------------------------------------------------------------------------------

def _status(req: Any) -> Dict[str, Any]:
    return (getattr(req, "status", None) or {}) if req is not None else {}


def prepared(req: Any) -> Dict[str, Any]:
    return _status(req).get("prepare") or {}


def marked(req: Any) -> bool:
    """Work done first for an arriving item (its prepare status carries MARK)."""
    return bool(prepared(req).get(MARK))


def on() -> bool:
    from . import settings
    return bool(settings.get("ARRIVE_WORK_FIRST"))


# -- the writes he can approve ------------------------------------------------------------------------------

def option_of_call(tool: str, args: Optional[Dict[str, Any]] = None, kind: str = "") -> str:
    """Which option of the vocabulary this held call IS ("" when none): what code does when that button is tapped
    is perform this exact call. `kind`: the confirm's kind ("send" for an outgoing message)."""
    from . import codework, schoolwork
    tool = str(tool or "")
    short = tool.rsplit("__", 1)[-1].lower()
    args = args or {}
    if schoolwork.is_lms_submission(tool):
        return "submit"
    if tool == codework.MERGE_TOOL or _MERGE_RE.search(short):
        return "merge"
    if _OPEN_PR_RE.search(short):
        return "open_pr"
    if _POST_RE.search(short):
        return "post"
    if kind == "send":
        return "send"
    if short == "manage_event":
        return "create" if str(args.get("action") or "").lower() in ("create", "add", "new") else ""
    if _CREATE_RE.search(short):
        return "create"
    if _SAVE_RE.search(short):
        return "save"
    return ""


def _confirm(req: Any) -> Dict[str, Any]:
    return _status(req).get("confirm") or {}


def can_draft(req: Any) -> bool:
    from . import askcard
    return askcard.offers_draft(req)


def ready_fields(req: Any, confirm: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The fields the run declared for this write (on its held call), else the last ones kept on the prepare."""
    c = confirm if confirm is not None else _confirm(req)
    got = c.get(READY) if isinstance(c.get(READY), dict) else None
    return dict(got or prepared(req).get(READY) or {})


def options_for(req: Any, confirm: Optional[Dict[str, Any]] = None, *, more: bool = False) -> List[str]:
    """The options his card offers, in the vocabulary's order: the run's declared options that this held call can
    be carried out as (the call itself, or Draft when an exact draft of it can be saved). Code never adds one the
    run did not declare; when the run declared none (or none of its options fit the call), the card offers what
    the call itself can do, so a held write is never left without its approval. A draft card offers the writes its
    mailbox allows for the call code built from its reply (draft_card_options)."""
    c = confirm if confirm is not None else _confirm(req)
    if draft_card(req):
        return draft_card_options(req, c)
    own = option_of_call(str(c.get("tool") or ""), c.get("args") or {}, str(c.get("kind") or ""))
    can = {own} - {""}
    if can_draft(req):
        can.add("draft")
    declared = [o for o in (ready_fields(req, c).get("options") or []) if o in OPTIONS]
    kept = [o for o in OPTIONS if o in declared and o in can]
    dropped = [o for o in declared if o not in can]
    if dropped:
        logger.info("[ready] #%s options its connections cannot carry out were dropped: %s",
                    getattr(req, "id", 0), ", ".join(dropped))
    if not kept:
        kept = [o for o in OPTIONS if o in can] if not declared else ([own] if own else [])
    room = MAX_BUTTONS - 2 - (1 if more else 0)       # Edit and Skip always, More when part of it is folded
    return kept[:max(1, room)]


def buttons(rid: int, options: List[str], *, verb: str = "", more: str = "") -> list:
    """The card's buttons: one per option, then Edit and Skip, then More when part of it is folded. A held call
    no option names (an agent start, a submission) keeps its own verb as its one approval."""
    from . import askcard, cardtemplates
    row = [{"text": LABELS[o], "callback_data": f"ask:{int(rid)}:{CHOICE[o]}"} for o in options]
    if not options and verb:
        row.append({"text": verb, "callback_data": f"ask:{int(rid)}:yes"})
    row.append({"text": cardtemplates.EDIT, "callback_data": f"ask:{int(rid)}:edit"})
    row.append({"text": cardtemplates.SKIP, "callback_data": f"ask:{int(rid)}:no"})
    if more:
        row.append({"text": more, "callback_data": f"ask:{int(rid)}:{'less' if more == cardtemplates.HIDE else 'more'}"})
    return [row[i:i + askcard.ROW_MAX] for i in range(0, len(row), askcard.ROW_MAX)]


def perform_option(req: Any) -> str:
    """The option a "yes" on this card carries out (the held call's own), "" when it is none of the vocabulary."""
    c = _confirm(req)
    return option_of_call(str(c.get("tool") or ""), c.get("args") or {}, str(c.get("kind") or ""))


# -- the card ---------------------------------------------------------------------------------------------------

def _who(req: Any) -> str:
    from . import prepare
    p = prepared(req)
    return prepare.item_who(p.get("item") or {}, str(_status(req).get("feed_source") or ""))


def _no_person(req: Any) -> bool:
    """An item from a system, not from a person, on a feed source with no word of its own (a hosting system's
    report): prepare.item_who found no one."""
    from . import askcard, prepare
    source = str(_status(req).get("feed_source") or "")
    return not askcard._surface_of(source) and \
        prepare.item_who(prepared(req).get("item") or {}, source) == prepare.NO_ONE


def _surface(req: Any) -> str:
    from . import askcard
    return askcard._surface_of(str(_status(req).get("feed_source") or "")) or "message"


def system_label(source: str) -> str:
    """The label of the system a feed source reads, from the registry ("Coolify"), else the source's own title."""
    from . import cardtemplates, feedspecs
    spec = feedspecs.by_name().get(str(source or ""))
    if spec is not None:
        return cardtemplates.connection_title(f"mcp__{spec.server}__{spec.tool}") or str(spec.title or "")
    return " ".join(w.capitalize() for w in re.split(r"[-_]", str(source or "")) if w)


def item_words(req: Any) -> str:
    """The item's own kind and state in words ("application stopped"), "" when it says neither."""
    from . import cardids
    kind, state = cardids.item_kind(prepared(req).get("item") or {})
    return " ".join(x for x in (kind, state) if x)


def code_source(req: Any) -> str:
    """The source line made by code: who, on what, when ("Dana Lee · email · 12:05 PM"). An item from a system on a
    source with no word of its own: the system's label and the item's own kind in words ("Coolify · application
    stopped"), never "An update · message"."""
    from . import askcard
    item = prepared(req).get("item") or {}
    when = askcard.short_when(item.get("when")) if item.get("when") else ""
    if _no_person(req):
        label = system_label(str(_status(req).get("feed_source") or ""))
        return " · ".join(x for x in (label, item_words(req), when) if x)
    return " · ".join(x for x in (_who(req), _surface(req), when) if x)


def read_step(req: Any) -> str:
    """The plan's first step made by code: "Read Dana Lee's email"; for a system's item, what the system
    reported about it ("Read what Coolify reported about ledger-api")."""
    from . import cardids
    if _no_person(req):
        label = system_label(str(_status(req).get("feed_source") or ""))
        title = ownertext.one_line(str((prepared(req).get("item") or {}).get("title") or ""), 60)
        about = f" about {title}" if title and not cardids.opaque(title) else ""
        return f"Read what {label} reported{about}" if label else f"Read the report{about}"
    return f"Read {_who(req)}'s {_surface(req)}"


def _write_word(req: Any, d: Optional[Dict[str, Any]]) -> str:
    kind = str((d or {}).get("kind") or "")
    if kind == "email":
        return "reply" if prepared(req).get("kind") in ("reply", "") else "email"
    return {"merge": "merge", "agent": "agent brief", "Telegram": "reply"}.get(kind, "change")


def fields(req: Any, confirm: Optional[Dict[str, Any]] = None, d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """{header, source, plan}: the run's declared fields where they keep the card rules, each one made by code
    from the item and the held call where they do not."""
    from . import cardrules, schoolwork
    got = ready_fields(req, confirm)
    p = prepared(req)
    if schoolwork.school_of(req).get("kind") in (schoolwork.ASSIGNMENT, schoolwork.PLAN):
        return school_fields(req, got, confirm)
    offer = (p.get(MARK) or {}).get("offer") or {}
    word = _write_word(req, d)
    header = ownertext.one_line(str(got.get("header") or ""))
    if not header or cardrules.header_problem(header):
        title = ownertext.one_line(str(offer.get("title") or ""))
        made = f"{title} is ready" if title else (f"Your {word} to {_who(req)} is ready" if not _no_person(req) else
                                                    f"Your {word} for {system_label(str(_status(req).get('feed_source') or ''))} is ready")
        header = cardrules.fixed_header(made, summary=title or str(p.get("task") or ""), outcome="is ready",
                                        kind="ready", where="ready card")
    source = ownertext.one_line(str(got.get("source") or "")) or code_source(req)
    plan = got.get("plan")
    if not isinstance(plan, list) or cardrules.plan_problems(plan, title=header):
        plan = [cardrules.step(read_step(req)), cardrules.step(f"Wrote the {word} shown above")]
    out = {"header": header, "source": source, "plan": cardrules.clean_plan(plan)}
    if is_fix(req):
        out.update(found=fix_found(got), will_do=ownertext.one_line(str(got.get("will_do") or "")))
    return out


# -- a prepared fix: what was found and what the button will do --------------------------------------------------
#
# The owner, 2026-12-18, about a fix's card that showed a deploy's raw inputs and "1. Read An update's message 2. Wrote
# the change shown above": "no uuids ever". A prepared fix (prepare kind "fix") hands back what it found and what it
# will do as fields of its state_why (hosttools.ready_inputs checks them); its card shows, in this order: the header,
# the source line, the item, Found (the cause in one or two sentences), Will do (what the held call does, said by
# code from the call: heldcall.call_said), the buttons. No plan lines.

CAUSE_NOT_FOUND = "Cause not found"
FOUND, WILL_DO = "Found", "Will do"


def is_fix(req: Any) -> bool:
    return str(prepared(req).get("kind") or "") == "fix"


def fix_found(got: Dict[str, Any]) -> str:
    """The fix's finding in one or two sentences, or "Cause not found" when it gave none."""
    from . import askcard
    found = ownertext.one_line(str((got or {}).get("found") or ""))
    return askcard.whole_sentences(found, 320) if found else CAUSE_NOT_FOUND


_PAGES_RE = re.compile(r"\b\d+(?:\s*(?:-|to)\s*\d+)?\s*-?\s*pages?\b", re.I)


def school_fields(req: Any, got: Dict[str, Any], confirm: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """{header, source, plan} of a school card (gate/schoolwork.py), made by code from the item: "<assignment> for
    <course> is ready to submit" or "Study plan for <exam> in <course> is ready", the course with the due date or
    the exam's date, and the run's plan with its last step the file made, its page count read from the file."""
    import os
    from . import askcard, cardrules, schoolwork
    s = schoolwork.school_of(req)
    plan_card = s.get("kind") == schoolwork.PLAN
    item = prepared(req).get("item") or {}
    title = ownertext.one_line(str(item.get("title") or item.get("name") or ""), 90) or \
        ("the exam" if plan_card else "the assignment")
    course = ownertext.one_line(str(item.get("course_name") or item.get("detail") or ""), 80)
    when = askcard.when_text(schoolwork.due_at(item) or s.get("due_at") or "")
    if plan_card:
        heads = ([f"Study plan for {title} in {course} is ready"] if course else []) + \
            [f"Study plan for {title} is ready", "Your study plan for the exam is ready"]
        source = " · ".join(x for x in (course, f"exam {when}" if when else "") if x)
        files = result_files(req)
        first = f"Read what the course site says about {title}"
    else:
        heads = ([f"{title} for {course} is ready to submit"] if course else []) + \
            [f"{title} is ready to submit", "Your assignment is ready to submit"]
        source = " · ".join(x for x in (course, f"due {when}" if when else "") if x)
        c = confirm if confirm is not None else _confirm(req)
        files = schoolwork.submission_files(c.get("args") or {}) or promised_files(req, c)
        first = f"Read the directions and the rubric for {title}"
    header = next((h for h in heads if not cardrules.header_problem(h)), "") or \
        cardrules.fixed_header(heads[0], kind="ready", where="school card")
    made = ""
    if files:
        name = os.path.basename(files[0])
        pages = schoolwork.page_count(files[0])
        made = cardrules.step(f"Made {name}" + (f" ({pages} page{'s' if pages != 1 else ''})" if pages else ""))
    run = got.get("plan") if isinstance(got.get("plan"), list) else []
    names = [os.path.basename(f).casefold() for f in files]
    # The run's steps, less any that names the file or a page count (the file step says those, read from the file).
    steps = [cardrules.step(x) for x in run if isinstance(x, str) and x.strip() and not _PAGES_RE.search(x)
             and not any(n and n in x.casefold() for n in names)]
    steps = steps[:cardrules.PLAN_MAX - (1 if made else 0)] + ([made] if made else [])
    if len(steps) < cardrules.PLAN_MIN:
        steps = [cardrules.step(first)] + steps
    if cardrules.plan_problems(steps, title=header):
        steps = [cardrules.step(first), made or cardrules.step("Made the file attached below")]
    return {"header": header, "source": source or code_source(req), "plan": cardrules.clean_plan(steps)}


_HIDDEN_ARGS = {"user_google_email", "thread_id", "in_reply_to", "references", "message_id", "reply_to_message_id",
                "attachments", "attachment_paths", "files", "file_paths", "confirm"}
_WORDS_ARGS = ("body", "content", "text", "message", "description", "brief", "summary")


def _write_lines(req: Any, confirm: Dict[str, Any], d: Optional[Dict[str, Any]]) -> Tuple[List[str], str, str]:
    """(the lines that say where the write goes, its exact words, the attachments line)."""
    from . import askcard, prepare
    args = confirm.get("args") or {}
    lines: List[str] = []
    content = ""
    if d:
        who = ownertext.one_line(askcard._unmark(str(d.get("who") or "")))
        kind = str(d.get("kind") or "")
        if kind == "email":
            short = str(confirm.get("tool") or "").rsplit("__", 1)[-1]
            try:
                people = askcard.email_people(req, args, short, threaded=bool(args.get("thread_id")))
                who = ownertext.one_line(people.get("to_name") or "") or who
            except Exception:  # noqa: BLE001 - the address is shown instead
                pass
            lines.append(f"To: {who}" if who else "")
            cc = [n or a for n, a in askcard._addresses(args.get("cc"))]
            if cc:
                lines.append("Cc: " + ownertext.one_line(", ".join(cc)))
        elif kind in askcard._MESSAGE_KINDS:
            lines.append(f"To: {who}" if who else "")
        elif who and kind != "school":          # a school card's course is on its source line already
            lines.append(who)
        subject = str(d.get("subject") or askcard.text_of_subject(args) or "")
        if kind == "email" and subject.strip():
            lines.append(f"Subject: {ownertext.one_line(subject)}")
        content = askcard.email_body(d.get("content")) if kind == "email" else str(d.get("content") or "")
    else:
        # A call no card layout knows: what it will do in plain words, the things it acts on by name, the inputs that
        # change what happens (heldcall.call_said), and its longest words as the write. Never its raw inputs.
        from . import heldcall
        long_key = next((k for k in _WORDS_ARGS if isinstance(args.get(k), str) and args[k].strip()), "")
        content = str(args.get(long_key) or "") if long_key else ""
        rest = {k: v for k, v in args.items() if k != long_key}
        lines.extend(heldcall.plain_lines(str(confirm.get("tool") or ""), rest, req))
    content = askcard._unmark(content).strip()
    import os
    files = list(dict.fromkeys(prepare.attachment_names(args) +
                               [os.path.basename(f) for f in promised_files(req, confirm)]))
    clip = ("📎 " + ", ".join(ownertext.one_line(f) for f in files)) if files else ""
    return [x for x in lines if x], content, clip


def original_of(req: Any) -> Optional[Dict[str, Any]]:
    """The original the card's work was done from, as code read it when the work started (gate/originals.py)."""
    got = prepared(req).get("original")
    return got if isinstance(got, dict) else None


def card_attachments(req: Any, confirm: Optional[Dict[str, Any]] = None, content: str = "",
                     header: str = "") -> List[Dict[str, Any]]:
    """The card's attachments, built by code: each file the work made. The original and the draft are on the card
    itself, never sent again as text files (gate/cardspec.py)."""
    from . import originals
    return originals.built(None, None, promised_files(req, confirm))


def draft_email(req: Any, confirm: Dict[str, Any], d: Optional[Dict[str, Any]], content: str
                ) -> Optional[Dict[str, Any]]:
    """The held email as a message (gate/emailcard.py): From the account it goes out from, its To and Cc by name
    where the call names them, its Subject, its words. None for a write that is not an email."""
    from . import emailcard
    if not content or str((d or {}).get("kind") or "") != "email":
        return None
    args = confirm.get("args") or {}
    msg = emailcard.from_call(args)
    if len(msg["to"]) == 1 and not msg["to"][0][0]:
        # One recipient given by address alone: his name from the people the card already knows.
        try:
            from . import askcard
            name = askcard.email_people(req, args, str(confirm.get("tool") or "").rsplit("__", 1)[-1],
                                        threaded=bool(args.get("thread_id"))).get("to_name") or ""
            if name and "@" not in name:
                msg["to"] = [[str(name), msg["to"][0][1]]]
        except Exception:  # noqa: BLE001 - the address alone stands
            pass
    if not msg["to"]:
        try:
            from . import askcard
            people = askcard.email_people(req, args, str(confirm.get("tool") or "").rsplit("__", 1)[-1],
                                          threaded=bool(args.get("thread_id")))
            msg["to"] = emailcard._person(people.get("to_name") or "")
        except Exception:  # noqa: BLE001 - no To line rather than an invented one
            pass
    msg["body"] = content
    return msg


def _subject_in(header: str, subject: str) -> bool:
    from . import cardrules
    bare = " ".join(re.findall(r"\w+", cardrules.bare_subject(subject).casefold()))
    return bool(bare) and bare in " ".join(re.findall(r"\w+", str(header or "").casefold()))


def card(req: Any, confirm: Optional[Dict[str, Any]] = None, where: str = "telegram",
         manager: Any = None) -> Tuple[str, str]:
    """(the card at rest, the card opened for More or "") of a ready write (laid_out), with no identifier left on
    either (cardids.guard, the last step of every card renderer)."""
    from . import cardids
    rest, full = laid_out(req, confirm, where, manager)
    c, _d = call_of(req, confirm, manager)
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    return (cardids.guard(rest, req, tool=tool, args=args, where="ready card"),
            cardids.guard(full, req, tool=tool, args=args, where="ready card") if full else "")


def fix_parts(f: Dict[str, Any], lines: List[str], content: str, where: str) -> Tuple[str, str]:
    """A prepared fix's Found and Will do (what the held call does, said by code; the run's own words only when
    code has nothing to say)."""
    from . import askcard
    found = f"{FOUND}: {f.get('found') or CAUSE_NOT_FOUND}"
    will = list(lines) or ([str(f.get("will_do"))] if f.get("will_do") else [])
    if content and not lines:
        will.append(askcard.draft_part(content, where))
    if not will:
        return found, ""
    return found, "\n".join([f"{WILL_DO}: {will[0]}"] + will[1:])


def laid_out(req: Any, confirm: Optional[Dict[str, Any]] = None, where: str = "telegram",
             manager: Any = None) -> Tuple[str, str]:
    """(the card at rest, the card opened for More or "") of a ready write, built only from its fields, the held
    call and the attachments code built, in the one order every card keeps: the header, the source line, the
    original's opening as plain lines, the write exactly as it will go out (who it is to, then its words as normal
    text, shortened at a sentence end and whole behind More), the numbered plan, its one-line notes, one line per
    file the work made. A card about an email is built by the one builder of such cards (gate/cardspec.py)."""
    from . import askcard, cardrules, cardtemplates, originals
    c, d = call_of(req, confirm, manager)
    if email_card_kind(req):
        # A card about an email: the one builder lays it out from its data (gate/cardspec.py).
        from . import cardspec
        text_, _buttons = cardspec.email_card(email_data(req, c, manager), where, req=req)
        return text_, ""
    f = fields(req, c, d)
    head = askcard.no_ids(f["header"])
    source = askcard.no_ids(f["source"])
    steps = cardrules.numbered([askcard.no_ids(ownertext.one_line(s)) for s in f["plan"]], room=askcard.CARD_ROOM // 2)
    lines, content, _clip = _write_lines(req, c, d)
    lines = [x for x in lines if not (x.startswith("Subject: ") and _subject_in(head, x[len("Subject: "):]))]
    atts = card_attachments(req, c, content, head)
    clips = "\n".join(originals.lines(atts))
    changed = ownertext.one_line(str((prepared(req).get(MARK) or {}).get("changed") or ""))
    if clips and promised_files(req, c) and where not in FILE_CHANNELS + ("plain",):
        clips += NO_FILES_NOTE
    notes = "\n".join(askcard._i(n) if where == "telegram" else n for n in card_notes(req, c))
    quote = askcard.original_part(original_of(req), where)
    if is_fix(req):
        found, will = fix_parts(f, lines, content, where)
        if where != "telegram":
            return "\n\n".join(x for x in (head, changed, f"{cardtemplates.TRIGGER_MARK} {source}" if source else "",
                                             quote, found, will, clips) if x), ""
        trig = (ownertext.TRIGGER + askcard._i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source else ""
        note = askcard._i(changed) if changed else ""
        return "\n\n".join(x for x in (askcard._b(head), note, trig, quote, found, will, clips) if x), ""
    if where != "telegram":
        write = "\n".join(lines + ([askcard.draft_part(content, where, whole=True)] if content else []))
        return "\n\n".join(x for x in (head, changed, f"{cardtemplates.TRIGGER_MARK} {source}" if source else "",
                                       quote, write, steps, notes, clips) if x), ""
    trig = (ownertext.TRIGGER + askcard._i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source else ""
    short = askcard.draft_part(content, where) if content else ""

    def write_part(whole: bool) -> str:
        words = short
        if whole and content and askcard.draft_part(content, where, whole=True) != short:
            words = askcard._q(askcard.draft_part(content, where, whole=True), expandable=True)
        return "\n".join(lines + ([words] if words else []))
    note = askcard._i(changed) if changed else ""
    rest = "\n\n".join(x for x in (askcard._b(head), note, trig, quote, write_part(False), steps, notes, clips) if x)
    full = "\n\n".join(x for x in (askcard._b(head), note, trig, quote, write_part(True), steps, notes, clips) if x)
    return rest, (full if full != rest else "")


# -- an email's card: its response, and the card with no held write ----------------------------------------------

def email_item(req: Any) -> bool:
    """The work is about an email (gate/replydraft.py): its card shows the response."""
    from . import replydraft
    return replydraft.about_email(str(_status(req).get("feed_source") or ""), prepared(req).get("item") or {})


def draft_card(req: Any) -> bool:
    """An email's draft card (DRAFT_CARD): its reply drafted when no prepared run held a write for it. Its one held
    call, when there is one, is the call code built from that reply (draft_card_call)."""
    return marked(req) and isinstance(prepared(req).get(DRAFT_CARD), dict)


def draft_only(req: Any) -> bool:
    """A draft card that holds no write at all (its mailbox allows neither, or the reply still has a blank): Edit and
    Skip only."""
    return draft_card(req) and not _confirm(req).get("tool")


# -- a draft card's held call: built by code from its reply ----------------------------------------------------
#
# The owner, 2026-12-18: "whenever it suggests i respond to an email, i want the response to already be drafted and
# attached in the message like a respond with", and of sending: "dont send without my approval ever", "like i have to
# hit the button", "and this needs to be like enforced in code". So a draft card whose mailbox can send or save a draft
# offers those writes: the call is built here, by code, from the reply the card shows (never by a model), and stored as
# the request's held call (the confirm a prepared run's held send is stored as). From there the one existing path
# carries it out: Send records his press for exactly that call (askcard._tap, sendpress.record) and the call runs only
# on that unused press (sendpress.guard at every carrying out); Draft saves it through referent.make_draft. Rendering
# the card carries out nothing.

def draft_card_call(req: Any, resp: Dict[str, Any], tools: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """The held call of a draft card, made by code from its reply: the mailbox's own send tool (else its draft tool)
    with exactly the reply's To, Cc, Subject and body, from the account the email arrived on, in the email's thread
    (replydraft.call_args). None when the mailbox allows neither, the account is not known, the reply still has a
    blank, or a person on it has no address: then nothing a tap could carry out is held."""
    from . import prepare, replydraft
    tool = str((tools or {}).get("send") or (tools or {}).get("draft") or "")
    if not tool or not replydraft.valid(resp) or replydraft.has_blank(resp):
        return None
    item = prepared(req).get("item") or {}
    try:
        server, account = prepare.account_for(item)
    except Exception:  # noqa: BLE001 - no account known: nothing is held rather than a guessed sender
        server, account = "", ""
    if not account or not server or not tool.startswith(f"mcp__{server}__"):
        return None
    orig = (original_of(req) or {}).get("email") or {}
    known = [list(p) for k in ("from", "to", "cc") for p in (orig.get(k) or []) if isinstance(p, (list, tuple))]
    args = replydraft.call_args(resp, account=account, thread=str(item.get("thread") or ""), known=known)
    if args is None:
        return None
    return {"tool": tool, "args": args}


def draft_card_options(req: Any, confirm: Optional[Dict[str, Any]] = None) -> List[str]:
    """A draft card's writes, in the vocabulary's order: Send when its held call is the mailbox's own send, Draft
    when the mailbox carries its draft-save tool and the held call is that draft or an exact draft of it can be saved
    there. None for a draft card that holds no call, or whose reply still has a blank."""
    from . import referent, replydraft
    c = confirm if confirm is not None else _confirm(req)
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    dc = prepared(req).get(DRAFT_CARD) or {}
    tools = dc.get("tools") if isinstance(dc.get("tools"), dict) else {}
    resp = dc.get("response")
    if not tool or not replydraft.valid(resp) or replydraft.has_blank(resp):
        return []
    if draft_card_call(req, resp, tools) != {"tool": tool, "args": dict(args)}:
        # Only the call code built from the reply the card shows is ever offered as its write.
        logger.warning("[ready] #%s its held call is not the one built from its reply: no write offered",
                       getattr(req, "id", 0))
        return []
    out = []
    if tool == tools.get("send") and replydraft.is_send_tool(tool):
        out.append("send")
    draft_tool = str(tools.get("draft") or "")
    if draft_tool and (tool == draft_tool or (can_draft(req) and referent.draft_call(tool, args)[0] == draft_tool)):
        out.append("draft")
    return out


def _account(req: Any) -> Any:
    """Who a response goes out from: the item's account, else the one mailbox its original was sent to (never
    guessed: nothing when it went to more than one)."""
    from . import prepare
    try:
        account = prepare.account_for(prepared(req).get("item") or {})[1]
    except Exception:  # noqa: BLE001 - no From line rather than a guessed one
        account = ""
    if account:
        return account
    orig = original_of(req) or {}
    to = (orig.get("email") or {}).get("to") if isinstance(orig.get("email"), dict) else None
    return to if isinstance(to, list) and len(to) == 1 else ""


def held_response(held: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A held email (a send or its draft) as a response, or None for any other write."""
    from . import askcard, emailcard, replydraft
    tool = str((held or {}).get("tool") or "")
    if not tool or not (replydraft.is_send_tool(tool) or askcard.mail_draft(tool)):
        return None
    got = replydraft.from_message(emailcard.from_call((held or {}).get("args") or {}))
    return replydraft.clean(got) if got and replydraft.valid(got) else got


def keep_held_response(p: Dict[str, Any], held: Optional[Dict[str, Any]]) -> None:
    from . import replydraft
    replydraft.keep(p, held_response(held))


def card_response(req: Any, confirm: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The response an email's card shows: its draft card's, the held email's, else the one kept on the request."""
    from . import replydraft
    if draft_card(req):
        got = (prepared(req).get(DRAFT_CARD) or {}).get("response")
        return replydraft.clean(got) if replydraft.valid(got) else None
    c = confirm if confirm is not None else _confirm(req)
    got = held_response(c) if c.get("tool") else None
    if got and replydraft.valid(got):
        return got
    return replydraft.stored(prepared(req))


def call_of(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None
            ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """(the call the card shows, its description): the held call (for a draft card, the one code built from its
    reply), or for a draft card that holds none its reply as an email that no button sends (no tool: nothing can
    carry it out)."""
    from . import askcard
    if draft_only(req) and not (confirm or {}).get("tool"):
        dc = prepared(req).get(DRAFT_CARD) or {}
        resp = dc.get("response") or {}
        args = {"to": list(resp.get("to") or []), "cc": list(resp.get("cc") or []),
                "subject": str(resp.get("subject") or ""), "body": str(resp.get("body") or "")}
        account = _account(req)
        if isinstance(account, str) and account:
            args["user_google_email"] = account
        elif account:
            args["from"] = account
        c = {"tool": "", "args": args, READY: dict(dc.get("ready") or {})}
        who = ", ".join(str(x) for x in args["to"]) or _who(req)
        return c, {"kind": "email", "who": who, "fields": [], "content": args["body"], "subject": args["subject"]}
    c = confirm if confirm is not None else _confirm(req)
    return c, askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {}, manager=manager, about=c.get("about"))


def card_notes(req: Any, confirm: Optional[Dict[str, Any]] = None) -> List[str]:
    """The one-line notes of an email's card: a draft card's own; on a held write, its blank and work not done here."""
    from . import replydraft
    if draft_card(req):
        return [str(n) for n in (prepared(req).get(DRAFT_CARD) or {}).get("notes") or [] if str(n).strip()]
    if not email_item(req):
        return []
    item = prepared(req).get("item") or {}
    out = replydraft.notes_for(card_response(req, confirm), work_not_done=str(item.get(replydraft.WORK_KEY) or ""))
    # The work's write is the generic hand-off because nothing could be added for who sent it (gate/mailwork.py).
    from . import mailwork
    c = confirm if confirm is not None else _confirm(req)
    line = mailwork.card_note(prepared(req), [str(c.get("tool") or "")] + [str(e.get("tool") or "")
                                                                           for e in carried(req)])
    return out + ([line] if line and line not in out else [])


def text(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> str:
    """The card as one text (the ask's text; askcard.render_card lays it out again from the request)."""
    rest, full = card(req, confirm, "plain", manager=manager)
    return rest


def render(req: Any, rid: int, where: str, manager: Any = None) -> Tuple[str, Optional[list], str, List[str]]:
    """(the card as it goes out on `where`, its buttons, the card opened, the messages under it)."""
    from . import askcard
    c = _confirm(req)
    if email_card_kind(req):
        # A card about an email: text and buttons from the one builder (gate/cardspec.py); every suggested write is
        # a button (card_writes), then Edit and Skip.
        from . import cardspec
        data = email_data(req, c, manager)
        if getattr(req, "state", "") == "drafted":
            from .referent import DRAFTED_LINE
            data.update(kind="email settled", settled="saved", writes=[])
            shown, _ = cardspec.email_card(data, where, req=req)
            return shown + "\n\n" + DRAFTED_LINE, None, "", []
        data["follow"] = []
        shown, markup = cardspec.email_card(data, where, req=req)
        follow = [x for rest in data["follow"] for x in pieces(rest)] if where == "telegram" else []
        return shown, (markup if where == "telegram" else None), "", follow
    if where != "telegram":
        shown, _ = card(req, c, where, manager=manager)
        if getattr(req, "state", "") == "drafted":
            from .referent import DRAFTED_LINE
            shown += "\n\n" + DRAFTED_LINE
        return shown, None, "", []
    rest, full = card(req, c, "telegram", manager=manager)
    if getattr(req, "state", "") == "drafted":
        from .referent import DRAFTED_LINE
        return rest + "\n\n" + DRAFTED_LINE, None, "", []
    more = askcard.more_label(rest) if full else ""
    opts = options_for(req, c, more=bool(more))
    # A draft card's buttons are only the writes its mailbox allows (draft_card_options): never a verb of its own.
    verb = "" if opts or draft_card(req) else askcard.action_verb(req, rest, held=True)
    return rest, buttons(rid, opts, verb=verb, more=more), full, []


# -- a card about an email: its data, for the one builder (gate/cardspec.py) --------------------------------------
#
# The owner, 2026-12-18, about a card for an email asking him for work that had only Edit and Skip: "what happened to
# the suggested writes? that's a must have." So a card about an email always carries its suggested writes, in this
# order: the work the email asks for when a held call does it (carried on this card from its own request, CARRIES),
# Send, Draft; then Edit and Skip. A write that truly cannot be offered is said in one line (no_write_line).

CARRIES = "carries"          # prepare status: the other writes of the same work, each its own request, on this card
CARRIED_BY = "carried_by"    # prepare status of such a write: the request whose card carries it


def email_card_kind(req: Any) -> bool:
    """A request whose card is a card about an email (work done first for an arriving email, not school work)."""
    return marked(req) and email_item(req) and not schoolwork_of(req) and not is_fix(req)


def email_link_of(item: Dict[str, Any]) -> str:
    """The address of an email in the mailbox it lives in, built from the item's own identifiers (its account and its
    thread or message), "" when it has none there."""
    from urllib.parse import quote
    from . import mailquote
    try:
        _server, account, mid = mailquote.message_ref(item or {})
    except Exception:  # noqa: BLE001 - no address rather than a guessed one
        return ""
    if not account or not mid:
        return ""
    where = str((item or {}).get("thread") or mid)
    return f"https://mail.google.com/mail/u/{quote(account)}/#all/{quote(where)}"


def original_email(req: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """(the original email as its fields, why it is not there when it is not)."""
    from . import emailcard, originals
    att = original_of(req)
    if isinstance(att, dict) and isinstance(att.get("email"), dict):
        return att["email"], ""
    if isinstance(att, dict) and not att.get("missing") and originals.text_of(att).strip():
        _head, words = originals.opening(att)
        return emailcard.message(frm=_who(req), subject=(prepared(req).get("item") or {}).get("title") or "",
                                 body=originals.text_of(att) or words), ""
    if isinstance(att, dict) and att.get("missing"):
        return None, str(att.get("reason") or "it could not be read")
    return None, "it was not read when the work started"


def carried(req: Any, manager: Any = None) -> List[Dict[str, Any]]:
    """The other writes of the same work this card carries, still open: [{"id", "tool", "args", "kind"}]."""
    out = []
    for entry in prepared(req).get(CARRIES) or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        if manager is not None:
            other = manager.store.get_request(int(entry["id"]))
            if other is None or other.state != "pending":
                continue
        out.append(entry)
    return out


def card_writes(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> List[Dict[str, str]]:
    """Every suggested write on a card about an email, in order: the work's own write (each carried request, by
    the write table), then the reply's (Send, Draft), else the held call's own write when no option names it."""
    from . import writekinds
    c = confirm if confirm is not None else _confirm(req)
    rid = int(getattr(req, "id", 0) or 0)
    out: List[Dict[str, str]] = []
    for entry in carried(req, manager):
        tool, args = str(entry.get("tool") or ""), entry.get("args") or {}
        kind = writekinds.of_call(tool, args, str(entry.get("kind") or ""))
        label = writekinds.button_label(kind, tool=tool, args=args)
        out.append({"label": label, "data": f"ask:{int(entry['id'])}:yes", "kind": kind or "run"})
    opts = options_for(req, c)
    for o in opts:
        out.append({"label": LABELS[o], "data": f"ask:{rid}:{CHOICE[o]}", "kind": o})
    if not opts and c.get("tool") and not draft_card(req):
        tool, args = str(c.get("tool") or ""), c.get("args") or {}
        kind = writekinds.of_call(tool, args, str(c.get("kind") or ""))
        out.insert(len(out) - len(opts), {"label": writekinds.button_label(kind, tool=tool, args=args, req=req),
                                          "data": f"ask:{rid}:yes", "kind": kind or "run"})
    return out


NO_WRITE = "This reply cannot go out from here: {why}"


def no_write_line(req: Any, confirm: Optional[Dict[str, Any]] = None) -> str:
    """Why a card about an email offers no write, in one line ("" when a note already says it)."""
    from . import replydraft
    resp = card_response(req, confirm)
    if resp is not None and replydraft.has_blank(resp):
        return replydraft.BLANK_LINE.format(what=replydraft.blank_of(resp) or "a part that needs your words")
    if draft_card(req):
        dc = prepared(req).get(DRAFT_CARD) or {}
        tools = dc.get("tools") if isinstance(dc.get("tools"), dict) else {}
        if not (tools or {}).get("send") and not (tools or {}).get("draft"):
            writes = replydraft.mailbox_writes(str(_status(req).get("feed_source") or ""), prepared(req).get("item") or {})
            return replydraft.not_allowed_line(writes) or NO_WRITE.format(
                why="this mailbox's send and draft are not ones code can carry out")
        return NO_WRITE.format(why="the address it goes to or the mailbox it goes out from is not known")
    return NO_WRITE.format(why="its held write is not one a button can carry out")


def email_data(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> Dict[str, Any]:
    """The structured data of a card about an email (gate/cardspec.py email_card): who and when, the original email's
    fields, the response's fields, the steps, the notes and the writes, all from the request's stored state."""
    from . import cardspec
    c, d = call_of(req, confirm, manager)
    f = fields(req, c, d)
    orig, missing = original_email(req)
    _lines, content, _clip = _write_lines(req, c, d)
    mail = draft_email(req, c, d, content)
    if mail is None:
        # A write that is not the email (an agent's start, the work's own change) for an email: its response.
        resp = card_response(req, c)
        from . import replydraft
        mail = replydraft.as_message(resp, frm=_account(req)) if resp else None
    elif not mail.get("from"):
        from . import emailcard
        mail["from"] = emailcard._person(_account(req))
    from . import replydraft
    # No card about an email without its response (gate/replydraft.py): MissingResponse, logged, no card.
    replydraft.require(replydraft.from_message(mail) if mail else None, "ready card",
                       str((prepared(req).get(MARK) or {}).get("ref") or ""))
    writes = card_writes(req, c, manager)
    notes = [str(n) for n in card_notes(req, c) if str(n).strip()]
    why = [n for n in notes if n.startswith(cardspec.NO_WRITE_WHY)]
    rest = [n for n in notes if n not in why]
    if not writes and not why:
        line = no_write_line(req, c)
        why = [line] if line else []
    work = [n for n in rest if n.startswith("The work it asks for")]
    others = [n for n in rest if n not in work]
    changed = ownertext.one_line(str((prepared(req).get(MARK) or {}).get("changed") or ""))
    notes = why + work + ([changed] if changed else []) + others
    return {"kind": "email draft" if draft_card(req) else "email ready", "rid": int(getattr(req, "id", 0) or 0),
            "header": f["header"], "source": f["source"], "original": orig, "missing": missing,
            "link": email_link_of(prepared(req).get("item") or {}), "response": mail, "steps": f["plan"],
            "notes": notes[:cardspec.NOTES_MAX], "writes": writes}


# -- the work product: every ready card and result card carries it ------------------------------------------------
#
# The owner, 2026-12-17: "with all of these suggestions, the workproduct needs to be attached, so in case of emails
# the content of the draft, or in the context of homework, the assignment itself." So, for every ready card and
# result card, from any source: its words as they will go out are on the card; its files go to him as documents with
# the card, in the same send (manager.send_to_approver -> the gateway: the card with its one row of buttons, then each
# file under it). A card that promises a file is never sent without it: the work goes down the could-not-be-prepared
# path instead. Never a text file of words the card shows (the owner, 2026-12-18: "these txt files are useless, stop
# sending them").

_ATTACH_KEYS = ("attachments", "attachment_paths", "attachment_file_paths", "attachment_path", "files",
                "file_paths", "file_path", "attachment")


def _local(entry: Any) -> str:
    if isinstance(entry, dict):
        entry = entry.get("path") or entry.get("file_path") or entry.get("local_path") or ""
    entry = str(entry or "")
    return entry if entry.startswith("/") else ""


def promised_files(req: Any, confirm: Optional[Dict[str, Any]] = None) -> List[str]:
    """The local files this card hands him: the held call's own attachments (a path on this machine, not a Drive id
    or an address) and the files its file work made."""
    c = confirm if confirm is not None else _confirm(req)
    args = c.get("args") or {}
    out: List[str] = []
    for key in _ATTACH_KEYS:
        value = args.get(key)
        for entry in value if isinstance(value, list) else [value] if value else []:
            path = _local(entry)
            if path and path not in out:
                out.append(path)
    for path in result_files(req):
        if path not in out:
            out.append(path)
    return out


def result_files(req: Any) -> List[str]:
    """The files the run's file work made (prepare "work"), in its order."""
    work = prepared(req).get("work") or {}
    return [str(f) for f in work.get("files") or [] if _local(f)]


def _readable(path: str) -> bool:
    try:
        from pathlib import Path
        p = Path(path)
        if p.is_symlink() or not p.is_file() or p.stat().st_size <= 0:
            return False
        with p.open("rb") as fh:
            return bool(fh.read(1))
    except OSError:
        return False


def missing_files(req: Any, confirm: Optional[Dict[str, Any]] = None, *, result: bool = False) -> List[str]:
    """The names of the files this card promises that are missing, empty or unreadable now ([] when all are there).
    `result`: a result card (only the files its work made)."""
    import os
    paths = result_files(req) if result else promised_files(req, confirm)
    return [os.path.basename(p) for p in paths if not _readable(p)]


def attachments(req: Any, confirm: Optional[Dict[str, Any]] = None, *, manager: Any = None) -> List[str]:
    """What goes to him as documents with this ready card: the files the work made that are there. Never a text file
    of something the card shows (the original, the draft, its words: gate/cardspec.py)."""
    return [p for p in promised_files(req, confirm) if _readable(p)]


# -- a result with no outgoing write ----------------------------------------------------------------------------

# Markup a run may copy into its result's words (a source's HTML). A card shows words, never tags.
_RESULT_TAG_RE = re.compile(r"</?(?:b|strong|i|em|u|s|code|pre|p|span|div|a|ul|ol|li|h[1-6])(?:\s[^<>]*)?/?>", re.I)
def result_words(result: Dict[str, Any]) -> str:
    """The result's own words, whole, as plain text: tags the run copied in are taken out, line breaks kept."""
    from . import askcard, cardrules
    body = askcard._verbatim(cardrules.plain_value(result.get("result") or "")).strip()
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
    return _RESULT_TAG_RE.sub("", body).strip()


def pieces(text: str, room: int = 0) -> List[str]:
    """Words too long for one message as the messages that carry them, each cut at a paragraph end."""
    from . import askcard, emailcard
    room = room or askcard.CARD_ROOM
    out: List[str] = []
    rest = str(text or "").strip()
    while rest:
        part = emailcard._cut_at_paragraph(rest, room)
        if not part.strip():
            part = rest[:room]
        out.append(part.strip())
        rest = rest[len(part):].strip()
    return out


def result_text(req: Any, result: Dict[str, Any], *, whole: Optional[List[str]] = None) -> str:
    """A result for him alone (a write-up, a lookup, a study plan): its header, source and what was done, then the
    result and the files that go with it. No button: there is nothing to approve.

    The result's words go on the card whole when the card then fits one message. A result too long for that (a
    two-part write-up ran to 6,500 characters and the channel refused the card whole) is shown up to the end of
    the last paragraph that fits, and the rest goes in the messages right under it, cut at paragraph ends: `whole`
    gets those messages. Never a text file. A result about an email is a card about an email (gate/cardspec.py)
    with the result's words under it."""
    from .. import telegram
    from . import askcard, cardids, cardrules, cardtemplates, emailcard, originals
    f = fields(req, {READY: result})
    body = cardids.guard(result_words(result), req, where="result card")
    if email_item(req):
        # A result about an email carries its response too, through the one builder of email cards.
        from . import cardspec, replydraft
        resp = replydraft.require(replydraft.stored(prepared(req)), "result card")
        orig, missing = original_email(req)
        data = {"kind": "email result", "rid": int(getattr(req, "id", 0) or 0), "header": f["header"],
                "source": f["source"], "original": orig, "missing": missing,
                "link": email_link_of(prepared(req).get("item") or {}),
                "response": replydraft.as_message(resp, frm=_account(req)), "steps": f["plan"], "notes": [],
                "writes": [], "result": body, "follow": []}
        text_, _ = cardspec.email_card(data, "telegram", req=req)
        if whole is not None:
            for rest in data["follow"]:
                whole.extend(pieces(rest))
        return text_
    trig = f"{cardtemplates.TRIGGER_MARK} {askcard.no_ids(f['source'])}" if f["source"] else ""
    steps = cardrules.numbered([askcard.no_ids(ownertext.one_line(s)) for s in f["plan"]])
    head = askcard._b(askcard.no_ids(f["header"]))
    quote = askcard.original_part(original_of(req), "telegram")
    clips = "\n".join(originals.lines(originals.built(None, None, result_files(req))))

    def laid(words: str) -> str:
        return "\n\n".join(x for x in (head, askcard._i(trig) if trig else "", quote, words, steps, clips) if x)

    def size(text: str) -> int:
        return telegram._u16(telegram.visible(text))

    text = laid(body)
    if size(text) <= askcard.CARD_ROOM:
        return cardids.guard(text, req, where="result card")
    room = askcard.CARD_ROOM - size(laid("")) - 8
    shown = emailcard._cut_at_paragraph(body, max(200, room))
    rest = body[len(shown):].strip() if body.startswith(shown) else ""
    if whole is not None and rest:
        whole.extend(pieces(rest))
    return cardids.guard(laid(shown), req, where="result card")


async def deliver_result(manager: Any, req: Any, status: Dict[str, Any]) -> bool:
    """Send the run's result card, with the files its work made as documents in the same send, and close the work.
    A result card is the card the decision gave, never a muted heads-up. False when it could not be sent; a file it
    promises that is missing, empty or unreadable sends nothing and gives the could-not-be-prepared path."""
    from . import prepare, schoolwork
    from .workactions import send_files
    p = (status.get("prepare") or {})
    result = p.get(RESULT) or {}
    shown = manager.store.get_request(int(req.id)) or req
    shown.status = status
    if isinstance(result.get("reply"), dict) and email_item(shown):
        # A reply its mailbox allows no draft or send of (gate/replydraft.py): the run's reply, on the draft card.
        from . import replydraft
        writes = replydraft.mailbox_writes(str(status.get("feed_source") or ""), p.get("item") or {})
        manager.store.set_state(int(req.id), "running", status=status)
        await draft_card_after(manager, shown, replydraft.not_allowed_line(writes) or "the run held no write",
                               response=result["reply"], checked=True, ready=result)
        return True
    missing = missing_files(shown, result=True)
    if missing:
        logger.warning("[ready] #%s its result's file is missing, empty or unreadable (%s)", req.id, ", ".join(missing))
        manager.store.set_state(req.id, "done", status=status)
        prepare.record(manager.store, req.id, "dropped")
        manager.store.set_thread(req.chat_id, "idle")
        await fallback_offer(manager, shown, "its file was missing, empty or unreadable")
        return True
    try:
        whole: List[str] = []
        card_text = result_text(shown, result, whole=whole)
        sent_files = [f for f in result_files(shown) if _readable(f)]
        meta = {"origin": dict((p.get(MARK) or {}).get("origin") or {}), "ready_result": int(req.id)}
        await send_files(manager, card_text, sent_files, kind="proactive", exact=True, extra_meta=meta)
        for piece in whole:
            # The rest of a long result, in the messages right under its card (never a text file).
            await manager.send_to_approver(piece, kind="proactive", exact=True, extra_meta=meta)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s its result could not be sent (%s)", req.id, type(exc).__name__)
        return False
    manager.store.set_state(req.id, "done", status=status)
    prepare.record(manager.store, req.id, "delivered")
    manager.store.set_thread(req.chat_id, "idle")
    _record_item(manager.store, p, "result", "the work was done first: its result", int(req.id))
    schoolwork.delivered(manager.store, shown)
    return True


# -- when the work cannot be done first -------------------------------------------------------------------------

def _record_item(store: Any, p: Dict[str, Any], outcome: str, why: str, card: Optional[int]) -> None:
    """The arriving item's one recorded outcome, moved on from "prepared" to what he got in the end."""
    from . import suggestions
    ref = str((p.get(MARK) or {}).get("ref") or "")
    if not ref:
        return
    try:
        suggestions._write(store, "UPDATE suggestion_items SET outcome=?, why=?, card_request_id=COALESCE(?, "
                                  "card_request_id), decided_at=? WHERE key=?",
                           (outcome, ownertext.one_line(why, 300), card, time.time(), ref[:500]))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] %s: its outcome could not be recorded (%s)", ref, exc)


def offer_with_note(offer: Dict[str, Any]) -> Dict[str, Any]:
    """The offer as it goes out after its work could not be prepared: one short first step saying so."""
    from . import cardrules
    out = dict(offer)
    plan = [str(s) for s in (out.get("plan") or []) if str(s).strip()]
    out["plan"] = [COULD_NOT_PREPARE] + plan[:cardrules.PLAN_MAX - 1]
    return out


async def fallback_offer(manager: Any, req: Any, why: str) -> Optional[int]:
    """The work could not be done first (the run failed, timed out, ended with nothing, or its write failed the
    check twice): the offer it would have been goes out now, saying so, so the item is never lost. Once. Work about
    an email never falls back to an offer without its reply: its card is the draft card (draft_card_after)."""
    from . import suggestions
    from datetime import datetime
    suggestions._ensure(manager.store)
    fresh = manager.store.get_request(int(req.id)) or req
    if email_item(fresh) and not schoolwork_of(fresh):
        return await draft_card_after(manager, fresh, why)
    status = dict(_status(fresh))
    p = dict(status.get("prepare") or {})
    mark = dict(p.get(MARK) or {})
    if mark.get("fallback") is not None:
        return mark.get("fallback") or None
    offer = mark.get("offer")
    mark["fallback"] = 0
    p[MARK] = mark
    status["prepare"] = p
    manager.store.put_status(int(req.id), "prepare", p)
    from . import schoolwork
    if schoolwork.school_of(fresh):
        # School work done first has no offer: its row says why, and the 36-hour notice tells him (gate/schoolwork.py).
        logger.info("[ready] #%s school work could not be done first (%s)", req.id, why)
        try:
            await schoolwork.unprepared(manager, fresh, why)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ready] #%s the school routine could not be told (%s)", req.id, type(exc).__name__)
        _record_item(manager.store, p, "nothing", f"school work that could not be prepared ({why})", None)
        return None
    logger.info("[ready] #%s the work could not be done first (%s); its offer goes out", req.id, why)
    if not isinstance(offer, dict) or not offer.get("text"):
        _record_item(manager.store, p, "nothing", f"the work could not be prepared ({why}) and had no offer", None)
        return None
    if not mark.get("direct") and not suggestions.enabled():
        _record_item(manager.store, p, "kept", "an offer, kept on the console: suggestions are off", None)
        return None
    slot = "arrive-" + datetime.fromtimestamp(time.time(), suggestions.TZ).strftime("%Y-%m-%dT%H:%M:%S") + \
        f"-r{int(req.id)}"
    sent: List[int] = []
    try:
        out_offer = offer_with_note(offer)
        if original_of(fresh) is not None and out_offer.get("attachments") is None:
            # The original read when the work started goes on the offer as it is (never read twice).
            out_offer["attachments"] = [dict(original_of(fresh))]
        sent = await suggestions._deliver(manager, slot, [out_offer], together=True,
                                          origin=mark.get("origin") or None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s its offer could not be sent (%s)", req.id, type(exc).__name__)
    card_id = sent[0] if sent else None
    mark["fallback"] = int(card_id or 0)
    p[MARK] = mark
    manager.store.put_status(int(req.id), "prepare", p)
    _record_item(manager.store, p, "card" if card_id else "failed",
                 "the work could not be prepared first: its offer instead", card_id)
    return card_id


def schoolwork_of(req: Any) -> bool:
    from . import schoolwork
    return bool(schoolwork.school_of(req))


def _log_not_first(p: Dict[str, Any], rid: int, why: str) -> None:
    ref = str((p.get(MARK) or {}).get("ref") or f"#{rid}")
    logger.info("[arrive] %s: not prepared first: %s", ref, ownertext.one_line(why, 200))


async def draft_card_after(manager: Any, req: Any, why: str, *, response: Optional[Dict[str, Any]] = None,
                           checked: bool = False, ready: Optional[Dict[str, Any]] = None,
                           log: bool = True) -> Optional[int]:
    """An email's work that could not end in a held write (the run failed, timed out, held nothing usable, its write
    failed the check, its mailbox allows no draft or send, or it was never run): the one card still carries the
    reply. The reply is the run's own when it made one (`response`, `checked`: it read the records), else the one
    kept on the request (drafted from the email alone), else ONE direct tool-less draft from the original email and
    its thread (gate/replydraft.py). Only when there is none does a short notice say the reply could not be drafted.
    Once per request; nothing is sent and no draft is saved."""
    from . import replydraft
    import hashlib
    fresh = manager.store.get_request(int(req.id)) or req
    p = dict(prepared(fresh))
    mark = dict(p.get(MARK) or {})
    # Once per run: an edit re-runs it with a new prompt, and its ending gets its own card.
    key = hashlib.sha256(str(getattr(fresh, "prompt", "") or "").encode()).hexdigest()[:16]
    if mark.get("fallback") is not None and mark.get("fallback_key", key) == key:
        return mark.get("fallback") or None
    mark.update(fallback=0, fallback_key=key)
    p[MARK] = mark
    manager.store.put_status(int(fresh.id), "prepare", p)
    fresh = manager.store.get_request(int(fresh.id)) or fresh
    resp = response if replydraft.valid(response) else None
    if resp is None:
        if log:
            _log_not_first(p, int(fresh.id), why)
    else:
        logger.info("[arrive] %s: prepared first, with no held write: %s", str(mark.get("ref") or f"#{fresh.id}"),
                    ownertext.one_line(why, 200))
    if resp is None:
        checked = False
        resp = replydraft.stored(p)
        if resp is not None and replydraft.work_asked(p) and replydraft.promises_work(resp):
            # The draft card carries no write for the work: its reply must not promise it (gate/replydraft.py).
            logger.info("[ready] #%s the reply drafted so far promised the work; drafted again", fresh.id)
            resp = None
    if resp is None:
        resp = await replydraft.direct(replydraft.email_of_original(original_of(fresh), {}),
                                       ask=_ask_model(), where=str(mark.get("ref") or f"#{fresh.id}"),
                                       work_asked=replydraft.work_asked(p))
    if resp is None:
        await _not_drafted(manager, fresh, why)
        return None
    card_id = await send_draft_card(manager, fresh, resp, why=why, checked=checked, ready=ready)
    mark = dict(prepared(manager.store.get_request(int(fresh.id)) or fresh).get(MARK) or mark)
    mark["fallback"] = int(card_id or 0)
    p2 = dict(prepared(manager.store.get_request(int(fresh.id)) or fresh))
    p2[MARK] = mark
    manager.store.put_status(int(fresh.id), "prepare", p2)
    return card_id


def _ask_model() -> Any:
    from . import prepare
    return prepare.ask_model


DRAFT_PLAN = ("Read {who}'s email", "Drafted the reply below from the email alone")


async def send_draft_card(manager: Any, req: Any, resp: Dict[str, Any], *, why: str, checked: bool,
                          ready: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """The draft card: the request waits on him, its reply kept on it (DRAFT_CARD, and the item's response so far),
    and its one card goes out with the original and the reply attached: header, source line, the original and the
    reply laid out as emails, what was done, its one-line notes (the write its mailbox does not allow, records not
    checked, the blank, work not done), the attachments, then the writes its mailbox allows (Send, Draft), Edit and
    Skip. The one write it holds is the call code built from the reply (draft_card_call), stored as the request's held
    call; with none (the mailbox allows neither, or the reply still has a blank) it holds nothing a tap could carry
    out."""
    from . import prepare, replydraft
    from .store import THREAD_AWAITING_OWNER
    from .workactions import send_files
    fresh = manager.store.get_request(int(req.id)) or req
    status = dict(_status(fresh))
    p = dict(status.get("prepare") or {})
    source = str(status.get("feed_source") or "")
    item = p.get("item") or {}
    resp = replydraft.clean(resp)
    writes = replydraft.mailbox_writes(source, item)
    notes = replydraft.notes_for(resp, writes=writes, checked=checked,
                                 work_not_done=str(item.get(replydraft.WORK_KEY) or ""))
    fields_ = dict(ready or {})
    if not fields_.get("plan"):
        fields_["plan"] = [DRAFT_PLAN[0].format(who=_who(fresh)), DRAFT_PLAN[1] if not checked else
                           "Wrote the reply below"]
    card_fields = {k: v for k, v in fields_.items() if k in ("header", "source", "plan")}
    tools = replydraft.mailbox_tools(source, item)
    p[DRAFT_CARD] = {"response": resp, "notes": notes, "why": ownertext.one_line(why, 200), "checked": bool(checked),
                     "ready": card_fields, "tools": tools}
    replydraft.keep(p, resp)
    for stale in ("held", "more", RESULT):
        p.pop(stale, None)
    status["prepare"] = p
    status.pop("confirm", None)
    shaped = None
    try:
        fresh.status = status
        shaped = draft_card_call(fresh, resp, tools)
    except Exception as exc:  # noqa: BLE001 - no held call: the card offers Edit and Skip, as with no write
        logger.warning("[ready] #%s its reply could not be made a call (%s)", fresh.id, type(exc).__name__)
    if shaped is not None:
        # The reply as its mailbox's call, held exactly as a prepared run's held write is (prepare.confirm_for): what
        # Send or Draft carries out, and nothing else.
        status["confirm"] = {**prepare.confirm_for(shaped, item), READY: dict(card_fields)}
    manager.store.set_state(int(fresh.id), "pending", status=status)
    manager.store.set_thread(fresh.chat_id, THREAD_AWAITING_OWNER)
    shown = manager.store.get_request(int(fresh.id)) or fresh
    try:
        text_ = text(shown, manager=manager)
        files = attachments(shown, manager=manager)
    except replydraft.MissingResponse:
        await _not_drafted(manager, shown, why)
        return None
    try:
        await send_files(manager, text_, files, kind="approval", ask=int(fresh.id), exact=True,
                         extra_meta={"origin": dict((p.get(MARK) or {}).get("origin") or {}), "draft_card": True})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s its draft card could not be sent (%s)", fresh.id, type(exc).__name__)
        _record_item(manager.store, p, "failed", f"its draft card could not be sent ({why})", None)
        return None
    prepare.record(manager.store, int(fresh.id), "pending")
    offered = draft_card_options(shown)
    logger.info("[ready] #%s the draft card went out (%s)%s; its writes: %s", fresh.id, ownertext.one_line(why, 160),
                "" if checked else "; the records were not checked", ", ".join(offered) or "none")
    _record_item(manager.store, p, "card", (f"its reply, drafted, on a card offering {' and '.join(offered)} ({why})"
                                            if offered else f"its reply, drafted, on a card with no write ({why})"),
                 int(fresh.id))
    return int(fresh.id)


NOT_DRAFTED = "Reply to {who} about {what} could not be drafted"


async def _not_drafted(manager: Any, req: Any, why: str) -> None:
    """Neither the run nor the one direct draft gave a reply that holds: one short notice says so (never an email
    card without its reply), and the item's record says why."""
    p = prepared(req)
    item = p.get("item") or {}
    what = ownertext.one_line(str(item.get("title") or item.get("subject") or "the email"), 80)
    line = NOT_DRAFTED.format(who=_who(req), what=what)
    logger.warning("[ready] #%s %s (%s)", getattr(req, "id", 0), line, why)
    manager.store.set_state(int(req.id), "done")
    _record_item(manager.store, p, "failed", f"the reply could not be drafted ({why})", None)
    try:
        from . import askcard, cardtemplates
        await manager.send_to_approver(askcard._b(line) + "\n\n" + askcard._i(f"{cardtemplates.TRIGGER_MARK} "
                                                                                f"{code_source(req)}"),
                                       kind="proactive", channel="telegram",
                                       extra_meta={"origin": dict((p.get(MARK) or {}).get("origin") or {})})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s the notice could not be sent (%s)", getattr(req, "id", 0), type(exc).__name__)


async def draft_card_for_item(manager: Any, source: str, d: Dict[str, Any], *, why: str,
                              mark: Dict[str, Any]) -> Optional[int]:
    """The draft card for an arriving email whose work was not prepared first (over the replies' hourly budget, or the
    checks in code dropped its work): a request of its own that holds no write and is never run until he taps Edit
    (then it is prepared with his words), its draft the response drafted with the decision from the email alone. None
    when there is no response that holds, or the item is already in hand."""
    from . import originals, prepare, replydraft, suggestions
    resp = d.get("response") if replydraft.valid(d.get("response")) else None
    if resp is None:
        return None
    item = {**dict(d["item"]), replydraft.ITEM_KEY: replydraft.clean(resp)}
    if mark.get("work_not_done"):
        item[replydraft.WORK_KEY] = str(mark["work_not_done"])
    offer = d.get("first_offer") if isinstance(d.get("first_offer"), dict) else {}
    task = (" ".join(str((d.get("verdict") or {}).get("task") or "").split()) or
            " ".join(str(offer.get("task") or "").split()) or f"Reply to {prepare.item_who(item, source)}.")
    try:
        att = await originals.read(source, item, store=manager.store, facts=d.get("facts"))
    except Exception as exc:  # noqa: BLE001 - read() never raises; the last guard
        att = originals.missing("item", f"the read failed ({type(exc).__name__})")
    original = (originals.stored([att], originals.ref_folder(str(item.get("key") or ""))) or [att])[0]
    rows = suggestions._rows(manager.store, "SELECT id FROM tasks WHERE title=? ORDER BY id LIMIT 1",
                             ("Prepared actions",))
    task_id = rows[0]["id"] if rows else manager.store.create_task("Prepared actions", [])["id"]
    req, result = manager.store.create_prepared_request(
        source=source, item=item, task=task, kind="reply",
        prompt=prepare.prompt_for(source, item, task, kind="reply", ready=True, original=originals.for_prompt(att)),
        scopes=prepare.scopes_for(source, item), task_id=task_id,
        limit=10 ** 9,              # never run before his tap: it holds a card, not work (its budget was the point)
        prepare_extra={MARK: dict(mark), "original": original})
    if req is None:
        logger.info("[ready] %s: no draft card (%s)", d.get("ref"), result)
        return None
    return await draft_card_after(manager, req, why, response=None, checked=False, log=False)


async def not_drafted_notice(manager: Any, source: str, d: Dict[str, Any], *,
                             origin: Optional[Dict[str, Any]] = None) -> None:
    """No reply that holds could be drafted for an arriving email (the decision's and the direct draft both failed):
    one short notice says so. Never an email card without its reply."""
    from . import askcard, cardtemplates, prepare
    item = d.get("item") or {}
    f = d.get("facts") or {}
    who = ownertext.one_line(str(f.get("from") or prepare.item_who(item, source)), 80)
    what = ownertext.one_line(str(f.get("subject") or item.get("title") or "the email"), 80)
    line = NOT_DRAFTED.format(who=who, what=what)
    logger.warning("[ready] %s: %s", d.get("ref"), line)
    when = askcard.short_when(item.get("when")) if item.get("when") else ""
    trig = " · ".join(x for x in (who, "email", when) if x)
    try:
        await manager.send_to_approver(askcard._b(line) + "\n\n" + askcard._i(f"{cardtemplates.TRIGGER_MARK} {trig}"),
                                       kind="proactive", channel="telegram", extra_meta={"origin": dict(origin or {})})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] %s: the notice could not be sent (%s)", d.get("ref"), type(exc).__name__)


# -- the tap ----------------------------------------------------------------------------------------------------

def tapped_option(req: Any, choice: str) -> str:
    """The option a tap chose: the held call's own for a yes, draft, edit or skip."""
    if choice == "yes":
        return perform_option(req) or "approve"
    return {"draft": "draft", "edit": "edit", "no": "skip"}.get(choice, choice)


def record_tap(store: Any, rid: int, option: str, *, by: str = "telegram card") -> None:
    """Every tap on a ready card, with the option chosen, kept on the request (the later tuning reads them)."""
    try:
        req = store.get_request(int(rid))
        taps = list((_status(req).get(TAPS) or [])) if req is not None else []
        taps.append({"option": option, "at": time.time(), "by": by})
        store.put_status(int(rid), TAPS, taps[-20:])
        logger.info("[ready] #%s tapped: %s", rid, option)
    except Exception as exc:  # noqa: BLE001 - the tap itself still counts
        logger.warning("[ready] #%s its tap could not be recorded (%s)", rid, type(exc).__name__)


def done_line(req: Any) -> str:
    """What the card says once its write went out, by the option carried out."""
    c = _confirm(req)
    d = None
    try:
        from . import askcard
        d = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {})
    except Exception:  # noqa: BLE001
        d = None
    who = ownertext.one_line(str((d or {}).get("who") or "")) or _who(req)
    if (d or {}).get("kind") == "email":
        try:
            from . import askcard
            args = c.get("args") or {}
            who = askcard.email_people(req, args, str(c.get("tool") or "").rsplit("__", 1)[-1],
                                       threaded=bool(args.get("thread_id"))).get("to_name") or who
        except Exception:  # noqa: BLE001
            pass
    option = perform_option(req)
    # An email names the mailbox it went out from too ("Sent to Dana Lee from your Work email.").
    from . import referent
    box = referent.mailbox_name(d) if (d or {}).get("kind") == "email" else ""
    sent = (f"Sent to {who}" if who else "Sent") + (f" from your {box} email." if box else ".")
    return {"send": sent, "post": "Posted.", "merge": "Merged.",
            "open_pr": "Opened the PR.", "save": "Saved.", "create": "Created.",
            "submit": "Submitted."}.get(option, "Done.")


def _thread_of(req: Any) -> str:
    c = _confirm(req)
    args = c.get("args") or {}
    item = prepared(req).get("item") or {}
    return str(item.get("thread") or args.get("thread_id") or "")


def is_email(req: Any) -> bool:
    from . import askcard, prepare
    if str(_status(req).get("feed_source") or "") not in prepare.MAIL_SOURCES:
        return False
    c = _confirm(req)
    d = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {})
    return bool(d) and d.get("kind") == "email"


async def thread_change(manager: Any, req: Any, *, reader: Any = None) -> Optional[Dict[str, str]]:
    """One read of the email's thread before an old card's email goes out: {"line", "newest"} when a newer message
    arrived in the thread after the one it answers, or he already replied there; None when nothing changed or the
    thread cannot be read (then the card does what he tapped, as before)."""
    from . import draftcopy, mailquote
    from .. import mailledger
    item = prepared(req).get("item") or {}
    server, account, mid = mailquote.message_ref(item)
    thread = _thread_of(req)
    if not (server and account and mid and thread):
        return None
    try:
        raw = await (reader or mailquote._read)(f"mcp__{server}__get_gmail_thread_content",
                                                {"user_google_email": account, "thread_id": thread})
        rows = mailledger.content_rows(str(raw or ""))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s its thread could not be read (%s)", getattr(req, "id", 0), type(exc).__name__)
        return None
    ids = [str(r.get("id") or r.get("message_id") or "").strip() for r in rows]
    if mid not in ids:
        return None
    own_copy = {str(v) for v in (_status(req).get(draftcopy.KEY) or {}).values() if isinstance(v, str)}
    newer = [r for r, i in zip(rows[ids.index(mid) + 1:], ids[ids.index(mid) + 1:]) if i and i not in own_copy]
    if not newer:
        return None
    last = newer[-1]
    newest = str(last.get("id") or last.get("message_id") or "")
    if any(account.lower() in str(r.get("from") or "").lower() for r in newer):
        line = "You already replied in this thread. Nothing was sent."
    else:
        from email.utils import parseaddr
        name, addr = parseaddr(str(last.get("from") or ""))
        who = ownertext.one_line(name or addr or "someone", 60)
        line = f"A newer message from {who} arrived in this thread. Nothing was sent."
    return {"line": line, "newest": newest}


async def check_before_send(manager: Any, req: Any, sent_at: float, *, reader: Any = None,
                            now: Optional[float] = None) -> Optional[str]:
    """Before an option goes out on an email card older than STALE_AFTER_S: the line saying what changed in its
    thread (the card is laid out again with it, nothing is sent), or None to go ahead. A change he has already
    been shown does not stop his next tap."""
    now = time.time() if now is None else now
    if not sent_at or now - float(sent_at) < STALE_AFTER_S or not is_email(req):
        return None
    change = await thread_change(manager, req, reader=reader)
    if change is None:
        return None
    p = dict(prepared(manager.store.get_request(int(req.id)) or req))
    mark = dict(p.get(MARK) or {})
    if mark.get("thread_seen") == change["newest"]:
        return None
    mark.update(changed=change["line"], thread_seen=change["newest"])
    p[MARK] = mark
    manager.store.put_status(int(req.id), "prepare", p)
    return change["line"]
