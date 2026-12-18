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
* the card is built only from those fields, the held call itself and the attachments code built (gate/originals.py),
  in the one order every card keeps (card): header, source line, the original's opening, the write exactly as it
  will go out, the numbered plan, one line per attachment, then the buttons; the original, the draft and the files go
  with it as documents (attachments);
* the buttons are the writes he can approve (options_for), from a fixed vocabulary (OPTIONS) that code knows how
  to carry out, labelled from the one table of writes (gate/writekinds.py), kept only when the held call can be
  carried out that way; Edit and Skip come last;
* each option is carried out by code from the stored call (manager.perform_confirmed for every write, the
  existing draft path for Draft); the card then says what was done (done_line); every tap is recorded with
  the option chosen (record_tap);
* an email card older than STALE_AFTER_S is checked against its thread before it is sent (thread_change);
* when the work cannot be prepared, the offer it would have been goes out instead, saying so (fallback_offer).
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
    the call itself can do, so a held write is never left without its approval."""
    c = confirm if confirm is not None else _confirm(req)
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


def _surface(req: Any) -> str:
    from . import askcard
    return askcard._surface_of(str(_status(req).get("feed_source") or "")) or "message"


def code_source(req: Any) -> str:
    """The source line made by code: who, on what, when ("Dana Lee · email · 12:05 PM")."""
    from . import askcard
    item = prepared(req).get("item") or {}
    when = askcard.short_when(item.get("when")) if item.get("when") else ""
    return " · ".join(x for x in (_who(req), _surface(req), when) if x)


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
        made = f"{title} is ready" if title else f"Your {word} to {_who(req)} is ready"
        header = cardrules.fixed_header(made, summary=title or str(p.get("task") or ""), outcome="is ready",
                                        kind="ready", where="ready card")
    source = ownertext.one_line(str(got.get("source") or "")) or code_source(req)
    plan = got.get("plan")
    if not isinstance(plan, list) or cardrules.plan_problems(plan, title=header):
        plan = [cardrules.step(f"Read {_who(req)}'s {_surface(req)}"),
                cardrules.step(f"Wrote the {word} shown above")]
    return {"header": header, "source": source, "plan": cardrules.clean_plan(plan)}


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
_ID_RE = re.compile(r"^-?\d{6,}$|^[0-9a-f]{16,}$", re.I)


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
        # A call no card layout knows: its own fields, each on its line, and its longest words as the write.
        shown = {k: v for k, v in args.items() if k not in _HIDDEN_ARGS and isinstance(v, (str, int, float))
                 and str(v).strip()}
        long_key = next((k for k in _WORDS_ARGS if isinstance(shown.get(k), str) and shown[k].strip()), "")
        content = str(shown.pop(long_key, "")) if long_key else ""
        lines.extend(f"{k.replace('_', ' ').capitalize()}: {ownertext.one_line(str(v), 160)}"
                     for k, v in shown.items() if len(str(v)) <= 160 and not _ID_RE.match(str(v)))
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
    """The card's attachments in their fixed order, built by code: the original, the draft (the words exactly as
    they will go out), each file the work made."""
    from . import originals
    orig = original_of(req)
    if orig is None and originals.about_email(str(_status(req).get("feed_source") or ""), prepared(req).get("item") or {}):
        orig = originals.missing("email", "it was not read when the work started")
    word = "Draft reply" if prepared(req).get("kind") in ("reply", "") and str(_status(req).get("feed_source") or "") \
        else "Draft"
    mail = None
    try:
        from . import askcard
        c = confirm if confirm is not None else _confirm(req)
        d = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {}, about=c.get("about"))
        mail = draft_email(req, c, d, content)
    except Exception:  # noqa: BLE001 - the words alone still go
        mail = None
    draft = originals.draft(content, name=word, email=mail) if content else None
    return originals.built(orig, draft, promised_files(req, confirm))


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
    """(the card at rest, the card opened for More or "") of a ready write, built only from its fields, the held
    call and the attachments code built, in the one order every card keeps: the header, the source line, the
    original's opening in an expandable quote, the write exactly as it will go out (who it is to, then its words as
    normal text, shortened at a sentence end and whole behind More), the numbered plan, one line per attachment."""
    from . import askcard, cardrules, cardtemplates, originals
    c = confirm if confirm is not None else _confirm(req)
    d = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {}, manager=manager, about=c.get("about"))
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
    mail = draft_email(req, c, d, content)
    if mail is not None:
        # An email reply or message laid out like an email (gate/emailcard.py): the original and the draft share the
        # room one card has; what does not fit is cut at a paragraph end and is whole in the attached files.
        orig = original_of(req)
        emails = 1 + int(bool(orig and isinstance(orig.get("email"), dict)))
        room = askcard.email_room(head, source, steps, clips, changed, shares=emails)
        quote = askcard.original_part(orig, where, limit=room)
        block = askcard.email_draft_part(mail, where, limit=room)
        if where != "telegram":
            return "\n\n".join(x for x in (head, changed, f"{cardtemplates.TRIGGER_MARK} {source}" if source else "",
                                             quote, block, steps, clips) if x), ""
        trig = (ownertext.TRIGGER + askcard._i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source else ""
        note = askcard._i(changed) if changed else ""
        rest = "\n\n".join(x for x in (askcard._b(head), note, trig, quote, block, steps, clips) if x)
        whole = askcard.email_draft_part(mail, where)
        full = "\n\n".join(x for x in (askcard._b(head), note, trig, askcard.original_part(orig, where), whole,
                                         steps, clips) if x)
        return rest, (full if full != rest else "")
    quote = askcard.original_part(original_of(req), where)
    if where != "telegram":
        write = "\n".join(lines + ([askcard.draft_part(content, where, whole=True)] if content else []))
        return "\n\n".join(x for x in (head, changed, f"{cardtemplates.TRIGGER_MARK} {source}" if source else "",
                                         quote, write, steps, clips) if x), ""
    trig = (ownertext.TRIGGER + askcard._i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source else ""
    short = askcard.draft_part(content, where) if content else ""

    def write_part(whole: bool) -> str:
        words = short
        if whole and content and askcard.draft_part(content, where, whole=True) != short:
            words = askcard._q(askcard.draft_part(content, where, whole=True), expandable=True)
        return "\n".join(lines + ([words] if words else []))
    note = askcard._i(changed) if changed else ""
    rest = "\n\n".join(x for x in (askcard._b(head), note, trig, quote, write_part(False), steps, clips) if x)
    full = "\n\n".join(x for x in (askcard._b(head), note, trig, quote, write_part(True), steps, clips) if x)
    return rest, (full if full != rest else "")


def text(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> str:
    """The card as one text (the ask's text; askcard.render_card lays it out again from the request)."""
    rest, full = card(req, confirm, "plain", manager=manager)
    return rest


def render(req: Any, rid: int, where: str, manager: Any = None) -> Tuple[str, Optional[list], str, List[str]]:
    """(the card as it goes out on `where`, its buttons, the card opened, the messages under it)."""
    from . import askcard
    c = _confirm(req)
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
    verb = "" if opts else askcard.action_verb(req, rest, held=True)
    return rest, buttons(rid, opts, verb=verb, more=more), full, []


# -- the work product: every ready card and result card carries it ------------------------------------------------
#
# The owner, 2026-12-17: "with all of these suggestions, the workproduct needs to be attached, so in case of emails
# the content of the draft, or in the context of homework, the assignment itself." So, for every ready card and
# result card, from any source: its words as they will go out are on the card (behind More when long) and, when too
# long for the card, also attached as a text file; its files go to him as documents with the card, in the same send
# (manager.send_to_approver -> the gateway: the card with its one row of buttons, then each file under it). A card
# that promises a file is never sent without it: the work goes down the could-not-be-prepared path instead.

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


def words_dir() -> "Any":
    import os
    from pathlib import Path
    base = os.getenv("BLATBOT_GENERATED_DIR") or str(Path.home() / "blatbot" / "media" / "generated")
    return Path(base) / "cards"


def words_file(req: Any, content: str, header: str = "") -> str:
    """The whole of a write's words as a text file (for a card whose words are too long to show at rest), or ""."""
    if not str(content or "").strip():
        return ""
    name = re.sub(r"[^\w .,'()-]+", "", ownertext.one_line(header or "Draft", 70)).strip() or "Draft"
    folder = words_dir() / str(int(getattr(req, "id", 0) or 0))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name} (full text).txt"
        path.write_text(str(content).strip() + "\n", encoding="utf-8")
        return str(path)
    except OSError as exc:
        logger.warning("[ready] #%s its words could not be kept as a file (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
        return ""


def attachments(req: Any, confirm: Optional[Dict[str, Any]] = None, *, manager: Any = None) -> List[str]:
    """What goes to him as documents with this ready card (gate/originals.py): the original in full, the draft as it
    will go out, and the files the work made that are there, in that order."""
    from . import askcard, originals
    c = confirm if confirm is not None else _confirm(req)
    try:
        d = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {}, manager=manager, about=c.get("about"))
        _lines, content, _clip = _write_lines(req, c, d)
    except Exception as exc:  # noqa: BLE001 - the files still go
        logger.warning("[ready] #%s its words could not be read for a file (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
        content = ""
    atts = card_attachments(req, c, content, fields(req, c).get("header") or "")
    atts = [a for a in atts if a.get("kind") != "file" or _readable(str(a.get("path") or ""))]
    return originals.files(atts, f"r{int(getattr(req, 'id', 0) or 0)}")


# -- a result with no outgoing write ----------------------------------------------------------------------------

# Markup a run may copy into its result's words (a source's HTML). A card shows words, never tags.
_RESULT_TAG_RE = re.compile(r"</?(?:b|strong|i|em|u|s|code|pre|p|span|div|a|ul|ol|li|h[1-6])(?:\s[^<>]*)?/?>", re.I)
RESULT_FILE = "Full result"


def result_words(result: Dict[str, Any]) -> str:
    """The result's own words, whole, as plain text: tags the run copied in are taken out, line breaks kept."""
    from . import askcard, cardrules
    body = askcard._verbatim(cardrules.plain_value(result.get("result") or "")).strip()
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
    return _RESULT_TAG_RE.sub("", body).strip()


def result_text(req: Any, result: Dict[str, Any], *, whole: Optional[List[str]] = None) -> str:
    """A result for him alone (a write-up, a lookup, a study plan): its header, source and what was done, then the
    result and the files that go with it. No button: there is nothing to approve.

    The result's words go on the card whole when the card then fits one message. A result too long for that (a
    two-part write-up ran to 6,500 characters and the channel refused the card whole) is shown up to the end of
    the last paragraph that fits, and the whole of it is attached as a file; its path is added to `whole`."""
    from .. import telegram
    from . import askcard, cardrules, cardtemplates, emailcard
    from . import originals
    f = fields(req, {READY: result})
    body = result_words(result)
    trig = f"{cardtemplates.TRIGGER_MARK} {askcard.no_ids(f['source'])}" if f["source"] else ""
    steps = cardrules.numbered([askcard.no_ids(ownertext.one_line(s)) for s in f["plan"]])
    head = askcard._b(askcard.no_ids(f["header"]))
    quote = askcard.original_part(original_of(req), "telegram")

    def laid(words: str, extra: List[str]) -> str:
        clips = "\n".join(originals.lines(result_attachments(req, extra)))
        return "\n\n".join(x for x in (head, askcard._i(trig) if trig else "", quote, words, steps, clips) if x)

    def size(text: str) -> int:
        return telegram._u16(telegram.visible(text))

    text = laid(body, [])
    if size(text) <= askcard.CARD_ROOM:
        return text
    path = words_file(req, body, RESULT_FILE)
    extra = [path] if path else []
    room = askcard.CARD_ROOM - size(laid("", extra)) - 8
    shown = emailcard._cut_at_paragraph(body, max(200, room))
    if shown != body:
        shown = shown.rstrip() + "\n\n…"
    if whole is not None:
        whole.extend(extra)
    return laid(shown, extra)


def result_attachments(req: Any, extra: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """A result card's attachments: the original, then each file the work made, then the result's whole words
    when they were too long for the card (`extra`)."""
    from . import originals
    return originals.built(original_of(req), None, result_files(req) + [p for p in (extra or []) if p])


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
    missing = missing_files(shown, result=True)
    if missing:
        logger.warning("[ready] #%s its result's file is missing, empty or unreadable (%s)", req.id, ", ".join(missing))
        manager.store.set_state(req.id, "done", status=status)
        prepare.record(manager.store, req.id, "dropped")
        manager.store.set_thread(req.chat_id, "idle")
        await fallback_offer(manager, shown, "its file was missing, empty or unreadable")
        return True
    try:
        from . import originals
        whole: List[str] = []
        card_text = result_text(shown, result, whole=whole)
        sent_files = originals.files(result_attachments(shown, whole), f"r{int(req.id)}")
        await send_files(manager, card_text, sent_files, kind="proactive", exact=True,
                         extra_meta={"origin": dict((p.get(MARK) or {}).get("origin") or {}),
                                     "ready_result": int(req.id)})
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
    check twice): the offer it would have been goes out now, saying so, so the item is never lost. Once."""
    from . import suggestions
    from datetime import datetime
    suggestions._ensure(manager.store)
    fresh = manager.store.get_request(int(req.id)) or req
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
    return {"send": f"Sent to {who}." if who else "Sent.", "post": "Posted.", "merge": "Merged.",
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
