"""Every card, defined once, as data; the one builder of a card about an email; the one check every card passes
before it is sent.

The owner, 2026-12-18, about a card for an email that asked him for work, which came with no label on either email,
two blue quoted blocks, no write but Edit and Skip, and two text files under it: "these txt files are useless, stop
sending them", "what happened to the suggested writes? that's a must have", "what happened to formatting these
nicely and labelling what's a draft, what's the original email", "i really don't get why it's so hard for you to
format these nicely and have a deterministic enforcement mechanism for this", and "i don't like these blue things in
general". The card had been changed piecemeal by several changes, each dropping something another one added, because
nothing said what the card is. So:

* SPECS is what each kind of card is, as data: its sections in order, which are required, each one's exact label, and
  its rules. The owner, 2026-12-18, about a card whose numbered steps and draft had no heading: "i like the step by
  step whatever, but i do like for there to be some structure with like headings with what each thing is." So every
  section of a card about an email (an offer, a ready card, a draft card, a card about his own email, a result about
  an email, and the card after its write went out) has its heading, bold, spelled exactly, in this order:

      <bold> header: what it is about and what happened </bold>
      ↩ <who> · email · <when>

      <bold>Original email</bold>                ("Original message" for a message from a source that is not a mailbox)
      From: / To: / Cc: (only when there is one) / Date: / Subject:     (consecutive, labels bold, never "Sent";
                                                 From and To always: To is who or where it was sent)

      <the body as written; cut at a paragraph end when it does not fit, then a link "Open the email">
      <an earlier email on the same matter, when this card replaces the card about it: laid out the same way>

      <bold>What I did</bold>                   ("What I would do" on an offer, whose work is not done yet)
      <the numbered lines of what was done>

      <bold>Done</bold>                         (only after his tap approved a write and it was carried out)
      <one block per approved write carried out: what, to whom, on which channel, the files or records by name>

      <bold>Will do</bold>                      (one block per write button that is not Send or Draft, in button order)
      <the plain sentence of what the held call does, by the held-call describer; for a change, what it changes
       from and to ("Your position on the club site: Co-President → Grand Admiral")>
      <when the item asks for work and no write for it was requested: the one line saying why, "The work it asks
       for was not prepared: <the reason>" (gate/suggestionrecord.py not_prepared), its own block, for no button>

      <bold>Draft reply</bold>                  ("Reply sent" / "Draft saved" once it went out; none on a card about
      From: / To: / Cc: / Subject:               his own email unless he asked for a reply)

      <the reply, whole>

      <at most two plain lines about the draft, when they apply>

      buttons: every suggested write, named by the write, then Edit, then Skip. A Draft reply always has its Send and
      Draft, unless one plain line says why not ("This mailbox allows no send from here", a blank to fill).

  No quoted block and no collapsible block anywhere on any card, no "📎" line and no text file, no identifier, and
  every card fits one message. The other kinds of card are registered with the rules every card keeps (a header, no
  quoted block, no text file, no identifier, one message, at least one button when it asks him something).
* `email_card` is the ONE builder of a card about an email: from structured data (who and when, the original email's
  fields, the response's fields, the steps, the notes, the writes) to the card's text and buttons. Nothing else lays
  one out (tests/test_card_spec.py fails when another function does).
* A card about an email is laid out from the request's suggestion record (gate/suggestionrecord.py): one record
  assembled by code from the run's structured pieces, every write in it a call held for the request.
* `validate` is the check: pure code that parses a rendered card and its buttons and files (and, from the request's
  record, whether an approved write was carried out) and returns every rule it breaks: each heading that applies
  missing, not bold, misspelt or out of order; a write button with no `Will do` block; no `Done` block when the record
  says an approved write was carried out; a Draft reply with neither Send nor Draft and no line saying why. Given the
  suggestion record, it also checks the card against it (RECORD_RULES) and the record against its own rules. `checked` is
  where it runs, at the one place cards go out (manager.send_to_approver, and the in-place
  re-layout askcard.rerender): a card that fails is never sent as it is; it is built again by the builder from the
  request's stored data and checked again; if that fails too, the failure is logged with the rules broken
  ("[cards] #<request>: card refused: <rules>") and he gets the card built from what data there is, with one line
  saying what could not be shown. He is never sent a card the check rejected, and never nothing.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# -- the labels ------------------------------------------------------------------------------------------------

ORIGINAL = "Original email"
ORIGINAL_MESSAGE = "Original message"  # a person's message from a source that is not a mailbox (a contact form)
ORIGINAL_LABELS = (ORIGINAL, ORIGINAL_MESSAGE)
DRAFT = "Draft reply"
SENT = "Reply sent"
SAVED = "Draft saved"
RESPONSE_LABELS = (DRAFT, SENT, SAVED)
SETTLED_LABEL = {"sent": SENT, "saved": SAVED}
RESULT = "Result"                     # a result about an email: its words, under the reply
WHAT_I_DID = "What I did"             # the numbered steps of the work done
WHAT_I_WOULD_DO = "What I would do"   # an offer's steps: its work is not done yet
DONE = "Done"                         # an approved write, carried out (readycard.note_done); never before approval
WILL_DO = "Will do"                   # one block per held write that is not the reply's Send or Draft
SECTION_LABELS = (ORIGINAL, ORIGINAL_MESSAGE, WHAT_I_DID, WHAT_I_WOULD_DO, DONE, WILL_DO) + RESPONSE_LABELS + (RESULT,)
ARROW = "→"
HEADERS = ("From", "To", "Cc", "Date", "Subject")
# The lines every original on a card has, under either heading (the owner, 2026-12-19, of a card whose original read
# From and Date with nothing between: "Needs to be a 'To' under the from and above date."): who wrote it, and who or
# where it was sent to (an email's own To; a message from any other source, where it was sent: originals.sent_to).
ORIGINAL_MUST = ("From", "To")
DRAFT_HEADERS = ("From", "To", "Cc", "Subject")
OPEN_EMAIL = "Open the email"
COULD_NOT_SHOW = "Could not be shown: {what}"
NOTES_MAX = 2
SENDER_UNKNOWN = "The sender could not be confirmed."     # mailwork.SENDER_UNKNOWN, on the card
NOT_PREPARED_OPENING = "One more change was not prepared"  # blockedwrites.NOT_PREPARED's opening, under Will do
EDIT, SKIP = "Edit", "Skip"
CLIP = "📎"
# The one line under Will do when the item asks for work and no write for it was prepared (gate/suggestionrecord.py).
NOT_PREPARED_START = "The work it asks for was not prepared:"

# The one-line notes that say why a card about an email carries no write (each starts its line). The check accepts a
# card with no write only when one of these is on it.
NO_WRITE_WHY = (
    "This mailbox allows no",              # replydraft.NOT_ALLOWED
    "Left blank:",                         # replydraft.BLANK_LINE
    "This reply cannot go out from here:",  # readycard.no_write_line
    "Nothing to send yet:",                # an offer that needs his words first
    "Could not be shown:",                 # the card built from what data there is (its own line, not a note)
)
# Every note line a card about an email may carry under its steps (at most NOTES_MAX of them).
NOTE_STARTS = NO_WRITE_WHY + (
    "The records were not checked:",       # replydraft.NOT_CHECKED
    "Could not be verified:",              # replydraft.UNVERIFIED: the run's own reply, its check not passed
    "The work it asks for was not prepared:",   # replydraft.WORK_NOT_DONE
    "The work it asks for goes to an agent on Start:",   # mailwork.ON_START
    "A newer message from",                # readycard.thread_change
    "You already replied in this thread",
    SENDER_UNKNOWN,                        # mailwork.SENDER_UNKNOWN: a write requested for an unconfirmed sender
)

# -- the specification, as data ---------------------------------------------------------------------------------

def sections_of(steps_label: str = WHAT_I_DID, *, steps: bool = True, response: bool = True) -> tuple:
    """The sections of a card about an email, in order. `steps`: the steps heading is required (every card built
    from a prepared request has steps; an offer may have none). `response`: the Draft reply is required (a card about
    his own email has one only when he asked for a reply)."""
    return (
        {"name": "header", "required": True, "rule": "the first line, bold: what it is about and what happened"},
        {"name": "source", "required": True, "starts": "↩ ", "rule": "who · email · when"},
        {"name": "original", "required": True, "label": ORIGINAL, "headers": HEADERS, "must": ORIGINAL_MUST,
         "rule": "the header lines right under the label (From, then To: who or where it was sent, then Cc when there "
                 "is one, then Date), then one blank line, then the body as written; an earlier email this card "
                 "replaces the card about goes under it, laid out the same way"},
        {"name": "steps", "required": steps, "label": steps_label, "rule": "numbered lines of what was done"},
        {"name": "done", "required": "when the record says an approved write was carried out", "label": DONE,
         "rule": "one block per approved write carried out: what, to whom, on which channel, the files or records "
                 "by name; never before his approval"},
        {"name": "will_do", "required": "when a write button is not Send or Draft, or the item asks for work and "
                                        "no write for it was prepared", "label": WILL_DO,
         "rule": "one block per such write button, in button order: the plain sentence of what the held call does; "
                 "for a change, what it changes from and to; and when no write for the work was prepared, the one "
                 "line saying why"},
        {"name": "response", "required": response, "label": DRAFT, "headers": DRAFT_HEADERS, "must": ("To",),
         "rule": "the header lines right under the label (no Date), then one blank line, then the reply whole"},
        {"name": "result", "required": False, "label": RESULT, "rule": "a result about an email: its words, whole when "
         "they fit, else cut at a paragraph end with the rest in the messages under the card"},
        {"name": "notes", "required": False, "max": NOTES_MAX, "starts_any": NOTE_STARTS,
         "rule": "at most two plain lines about the draft"},
    )


_EMAIL_SECTIONS = sections_of()
_EVERY_CARD = ("header", "no quoted block", "no text file", "no identifier", "one message")
_WRITES = ("sections", "no clip line", "writes or why", "a Will do block per write", "Send and Draft for a reply")

SPECS: Dict[str, Dict[str, Any]] = {
    # An offer's work is not done: its steps say what it would do, and its soft writes (Draft, Save) need no Will do.
    "email offer": {"sections": sections_of(WHAT_I_WOULD_DO, steps=False), "response_label": DRAFT,
                    "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + tuple(r for r in _WRITES if r != "a Will do block per write")},
    "email ready": {"sections": _EMAIL_SECTIONS, "response_label": DRAFT, "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + _WRITES},
    "email draft": {"sections": _EMAIL_SECTIONS, "response_label": DRAFT, "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + _WRITES},
    # A card about his own email (gate/mailwork.py owner_asked): what waits on his tap, a reply only when the run held
    # one (his email asked for it), and after an approved write, what was done. "email own result": a result for him
    # alone about his own email, nothing to approve.
    "email own": {"sections": sections_of(response=False), "response_label": DRAFT,
                  "buttons": "writes, Edit, Skip", "rules": _EVERY_CARD + _WRITES},
    "email own result": {"sections": sections_of(response=False), "response_label": DRAFT, "buttons": "none",
                       "rules": _EVERY_CARD + ("sections", "no clip line")},
    "email result": {"sections": _EMAIL_SECTIONS, "response_label": DRAFT, "buttons": "none",
                     "rules": _EVERY_CARD + ("sections", "no clip line")},
    "email settled": {"sections": _EMAIL_SECTIONS, "response_label": SENT, "buttons": "none",
                      "rules": _EVERY_CARD + ("sections", "no clip line")},
}
OWN_KINDS = ("email own", "email own result")
# The other kinds of card: the rules every card keeps. Their sections are specified in a later change.
OTHER_KINDS = {
    "suggestion": "at least one button", "offers": "at least one button", "ready": "at least one button",
    "fix": "at least one button", "held": "at least one button", "question": "at least one button",
    "access": "at least one button", "start": "at least one button", "school": "at least one button",
    "result": "none", "notice": "none", "card": "none",
}
for _kind, _buttons in OTHER_KINDS.items():
    SPECS[_kind] = {"sections": (), "buttons": _buttons,
                    "rules": _EVERY_CARD + (("at least one button",) if _buttons != "none" else ())}
EMAIL_KINDS = tuple(k for k in SPECS if k.startswith("email "))

# An answer that shows emails (not a card: the run's own words, then each email it shows, laid out by the same code
# as an email on a card). It may continue in the messages under it, cut at paragraph ends; never a file.
ANSWER = "answer_with_email"
ROLES = ("original", "sent", "draft")
SPECS[ANSWER] = {
    "sections": (
        {"name": "words", "required": False, "rule": "the run's own words, about the emails, never their content"},
        {"name": "email", "required": True, "repeats": True, "headers": HEADERS,
         "rule": "a plain heading line saying what it is, then From / To / Cc (only when there is one) / Date / "
                 "Subject on consecutive lines, labels bold, never 'Sent', one blank line, the body as written"},
    ),
    "buttons": "none",
    "rules": ("no quoted block", "no text file", "no identifier", "heading line", "consecutive header lines",
              "Date never Sent", "a body"),
}


def is_email_kind(kind: str) -> bool:
    return str(kind or "") in EMAIL_KINDS


# -- marks ------------------------------------------------------------------------------------------------------

def _tg():
    from .. import telegram
    return telegram


def _bold(text: str, where: str) -> str:
    if where != "telegram":
        return text
    t = _tg()
    return t.BOLD[0] + text + t.BOLD[1]


def _italic(text: str, where: str) -> str:
    if where != "telegram":
        return text
    t = _tg()
    return t.ITALIC[0] + text + t.ITALIC[1]


def link(url: str, words: str, where: str = "telegram") -> str:
    """A link on a card: its words as the link on Telegram (the address is never shown), words and address on a
    channel with no links."""
    url = str(url or "").strip()
    if not url:
        return words
    if where != "telegram":
        return f"{words}: {url}"
    t = _tg()
    return t.LINK[0] + url + t.LINK[1] + words + t.LINK[2]


def _visible(text: str) -> str:
    return _tg().visible(str(text or ""))


def _size(text: str) -> int:
    t = _tg()
    return t._u16(t.visible(text))


# -- the builder ------------------------------------------------------------------------------------------------

def _header_block(msg: Dict[str, Any], names: Sequence[str], where: str, guard: Callable[[str], str]) -> List[str]:
    from . import emailcard
    out = []
    for name, value in emailcard.header_lines(msg, draft="Date" not in names):
        if name in names and value:
            out.append(_bold(f"{name}:", where) + " " + guard(value))
    return out


def _cut(body: str, room: int) -> str:
    from . import emailcard
    return emailcard._cut_at_paragraph(body, max(200, room))


def _body_of(msg: Dict[str, Any], *, draft: bool) -> str:
    from . import emailcard
    body, _folded = emailcard.body_text(msg.get("body"), newest_only=not draft)
    return body or ""


def email_card(data: Dict[str, Any], where: str = "telegram", *, req: Any = None) -> Tuple[str, Optional[list]]:
    """THE card about an email, from its structured data, as SPECS says: (its text on `where`, its buttons on
    Telegram, else None). `data`:

    * kind: one of EMAIL_KINDS; rid: the request the card asks about
    * header: what it is about and what happened; source: who · email · when (no ↩)
    * original: the original email (emailcard.message fields), None when it could not be read (then `missing`
      says why); link: the address of the email where it lives ("" when it has none); earlier: the earlier emails
      on the same matter (this card replaces the card about them), newest first, shown under the original
    * steps: what was done, in order, under its heading (What I did; an offer's: What I would do)
    * done: each approved write that was carried out, one block (a list of lines) each (Done)
    * will_do: one block (a list of lines) per write button that is not Send or Draft, in button order (Will do)
    * response: the response as an email (emailcard.message fields, From the mailbox it goes out from); None on a
      card about his own email with no reply
    * notes: at most two one-line notes
    * writes: [{"label", "data"}] every suggested write, in order (the work's write, Send, Draft)
    * settled: "" or "sent" / "saved" (the card after its write went out: the response's label says so)
    * result: a result about an email, its words under the reply; follow: a list that gets the words a card could
      not hold (the rest of a long reply or result), sent right under it

    Every value goes through the identifier guard (cardids.guard) before it is placed; the original is cut first,
    at a paragraph end, when the card would not fit one message.

    `data` may be the suggestion record itself (gate/suggestionrecord.py): the card is then laid out from the record
    alone (suggestionrecord.card_data)."""
    from . import askcard, cardids, cardrules, ownertext, suggestionrecord
    if suggestionrecord.is_record(data):
        data = suggestionrecord.card_data(data)

    def guard(text: str) -> str:
        return cardids.guard(str(text or ""), req, where="email card") if req is not None else str(text or "")

    kind = str(data.get("kind") or "email ready")
    rid = int(data.get("rid") or 0)
    head = guard(ownertext.one_line(str(data.get("header") or ""))) or "Email"
    source = guard(ownertext.one_line(str(data.get("source") or "")))
    steps = [guard(ownertext.one_line(cardrules.plain_value(s))) for s in (data.get("steps") or []) if str(s).strip()]
    notes: List[str] = []
    for n in data.get("notes") or []:
        line = guard(ownertext.one_line(str(n or "")))
        if line and line not in notes:
            notes.append(line)
    # The line saying the sender could not be confirmed is about the sender, not the draft: never one of the two.
    sender = [n for n in notes if n == SENDER_UNKNOWN]
    notes = [n for n in notes if n != SENDER_UNKNOWN][:NOTES_MAX] + sender
    label = SETTLED_LABEL.get(str(data.get("settled") or ""), DRAFT)

    orig = data.get("original") if isinstance(data.get("original"), dict) else None
    earlier = [e for e in (data.get("earlier") or []) if isinstance(e, dict)]
    resp = data.get("response") if isinstance(data.get("response"), dict) else None
    url = str(data.get("link") or "")
    own = kind in OWN_KINDS

    def blocks_part(title: str, blocks: Any) -> str:
        out = []
        for block in blocks or []:
            lines = [guard(ownertext.one_line(str(x))) for x in (block if isinstance(block, (list, tuple)) else [block])
                     if str(x or "").strip()]
            if lines:
                out.append("\n".join(lines))
        return "\n".join([_bold(title, where)] + ["\n\n".join(out)]) if out else ""

    top = [_bold(head, where)]
    if source:
        line = f"↩ {source}"
        top.append((ownertext.TRIGGER + _italic(line, where)) if where == "telegram" else line)
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    steps_part = "\n".join([_bold(WHAT_I_WOULD_DO if kind == "email offer" else WHAT_I_DID, where), numbered]) \
        if numbered else ""
    done_part = blocks_part(DONE, data.get("done"))
    will_part = blocks_part(WILL_DO, data.get("will_do"))
    middle = [x for x in (steps_part, done_part, will_part) if x]
    tail = ["\n".join(_italic(n, where) for n in notes)] if notes else []

    def response_part(room: int) -> str:
        if resp is None:
            return ""
        heads = _header_block(resp, DRAFT_HEADERS, where, guard)
        body = guard(_body_of(resp, draft=True))
        if room and _size(body) > room:
            # A reply too long for one card even beside a cut original: its opening here, cut at a paragraph end, and
            # the rest in the messages right under the card (`follow`), word for word. Never a file.
            whole = body
            body = _cut(body, room).rstrip()
            rest = whole[len(body):].strip() if whole.startswith(body) else ""
            if rest and isinstance(data.get("follow"), list):
                data["follow"].append(rest)
            body += "\n…"
        return "\n".join([_bold(label, where)] + heads) + "\n\n" + (body or "(no text)")

    def one_email(msg: Dict[str, Any], room: int, more_link: bool) -> str:
        heads = _header_block(msg, HEADERS, where, guard)
        body = guard(_body_of(msg, draft=False))
        more = ""
        if room and _size(body) > room:
            body = _cut(body, room).rstrip()
            more = link(url, OPEN_EMAIL, where) if (url and more_link) else "…"
        return "\n".join(heads) + "\n\n" + (body or "(no text)") + ("\n\n" + more if more else "")

    original_label = ORIGINAL_MESSAGE if data.get("original_label") == ORIGINAL_MESSAGE else ORIGINAL

    def original_part(room: int) -> str:
        if orig is None:
            return ""
        share = max(1, room // (1 + len(earlier))) if room else 0
        parts = [one_email(orig, share, True)] + [one_email(e, share, False) for e in earlier]
        return _bold(original_label, where) + "\n" + "\n\n".join(parts)

    result = guard(str(data.get("result") or "").strip())
    result_part = ""
    if result:
        words = result
        room_result = max(600, askcard.CARD_ROOM // 3)
        if _size(words) > room_result:
            words = _cut(words, room_result).rstrip()
            rest = result[len(words):].strip() if result.startswith(words) else ""
            if isinstance(data.get("follow"), list) and rest:
                data["follow"].append(rest)
            words += "\n…"
        result_part = _bold(RESULT, where) + "\n" + words
    room = askcard.CARD_ROOM
    fixed = sum(_size(p) + 2 for p in top + middle + tail) + (_size(result_part) + 2 if result_part else 0)
    reply = response_part(0)
    if _size(reply) + fixed + 600 > room:
        reply = response_part(max(400, room - fixed - 900))
    left = room - fixed - _size(reply) - 4
    quote = original_part(0)
    if _size(quote) > left:
        heads = _size(original_part(1)) - 1
        quote = original_part(max(200, left - heads - 40))
    missing = []
    if orig is not None and str(data.get("partial") or "").strip():
        missing.append(ownertext.one_line(str(data["partial"]), 120))
    if orig is None:
        missing.append("the " + original_label.lower() + (f" ({ownertext.one_line(str(data['missing']), 80)})"
                                                          if data.get("missing") else ""))
    if resp is None and not own:
        missing.append("the draft reply")
    if missing and not any(n.startswith("Could not be shown:") for n in notes):
        # What could not be shown is its own line, beside the notes about the draft (it is not one of them).
        tail_notes = notes + [COULD_NOT_SHOW.format(what=" and ".join(missing))]
        tail = ["\n".join(_italic(n, where) for n in tail_notes)]
    text = "\n\n".join(p for p in top + [quote] + middle + [reply, result_part] + tail if p)
    if where != "telegram":
        return text, None
    writes = [w for w in (data.get("writes") or []) if isinstance(w, dict) and w.get("label") and w.get("data")]
    row = [{"text": guard(str(w["label"])), "callback_data": str(w["data"])} for w in writes]
    if kind not in ("email settled", "email result", "email own result"):
        row.append({"text": EDIT, "callback_data": f"ask:{rid}:edit"})
        row.append({"text": SKIP, "callback_data": f"ask:{rid}:no"})
    buttons = [row[i:i + askcard.ROW_MAX] for i in range(0, len(row), askcard.ROW_MAX)] if row else None
    return text, buttons


def change_line(what: str, before: str, after: str) -> str:
    """What a change changes, from and to, in one line ("Your position on the club site: Co-President → Grand
    Admiral")."""
    from . import ownertext
    what, before, after = (ownertext.one_line(str(x or ""), 80) for x in (what, before, after))
    if not after:
        return ""
    return f"{what}: {before} {ARROW} {after}" if before else f"{what}: {ARROW} {after}"


def email_lines(msg: Dict[str, Any], where: str, *, draft: bool = False, limit: int = 0,
                whole: bool = False) -> str:
    """One email (an access ask's email, as it will go out; an email shown in an answer) as plain lines: its header
    lines (labels bold on Telegram), one blank line, its body. Never a quoted block. `whole`: the body exactly as
    written, earlier quoted messages kept (an answer shows the email as it is)."""
    from . import emailcard
    text, _cut = emailcard.render(msg, where, draft=draft, limit=limit, newest_only=not (draft or whole))
    return text


def outcome_of(line: str) -> str:
    """What a card's outcome line says went out: "sent" for a reply sent, "saved" for a draft saved, else ""."""
    from .referent import DRAFTED_LINE
    s = str(line or "").strip()
    if s == DRAFTED_LINE:
        return "saved"
    if s.startswith("Sent to ") or s == "Sent.":
        return "sent"
    return ""


def settled(text: str, outcome: str, line: str = "") -> str:
    """A card about an email once its write went out: the response's label says what happened ("Reply sent", "Draft
    saved") and the outcome line goes under it. Any other card: the outcome line under it, as before."""
    from . import ownertext
    label = SETTLED_LABEL.get(str(outcome or ""))
    out = str(text or "").rstrip()
    if label:
        t = _tg()
        out = out.replace(t.BOLD[0] + DRAFT + t.BOLD[1], t.BOLD[0] + label + t.BOLD[1], 1)
        out = re.sub(rf"(?m)^{re.escape(DRAFT)}$", label, out, count=1)
    return out + ("\n\n" + ownertext.one_line(line) if line else "")


# -- the check --------------------------------------------------------------------------------------------------

_HEADER_LINE_RE = re.compile(r"^([A-Z][A-Za-z-]{1,20}):(?:\s|$)")
_STEP_RE = re.compile(r"^(\d+)\.\s+\S")


def text_file(path: Any) -> bool:
    """A file of text the assistant wrote itself (an original, a draft, a result's words): never sent."""
    from pathlib import Path
    p = Path(str(path or ""))
    if p.suffix.lower() not in (".txt", ".text"):
        return False
    try:
        from . import originals
        base = originals.folder().resolve()
        return base in p.resolve().parents or p.resolve() == base
    except (OSError, RuntimeError):
        return True


def _labels(buttons: Any) -> List[str]:
    return [str(b.get("text") or "") for row in (buttons or []) if isinstance(row, list) for b in row
            if isinstance(b, dict)]


def _quote_marks(text: str) -> bool:
    t = _tg()
    s = str(text or "")
    return any(c in s for c in (t.QUOTE_START, t.QUOTE_END, t.BLOCK[0], t.BLOCK[1])) or bool(
        re.search(r"<\s*/?\s*blockquote\b", s, re.I))


def validate(kind: str, text: str, buttons: Any = None, files: Any = None, *, done: bool = False,
             record: Optional[Dict[str, Any]] = None, held: Optional[Sequence[Dict[str, Any]]] = None,
             unconfirmed: bool = False, reply: Optional[Dict[str, Any]] = None) -> List[str]:
    """Every rule of SPECS[kind] the rendered card breaks ([] when it keeps them all), each named. Pure code: it
    parses the card's text (Telegram markup or plain), its buttons and the files that go with it. `buttons` None: a
    channel with no buttons (the button rules do not apply); [] or rows: the card's buttons on Telegram. `done`: the
    request's record says an approved write was carried out (its card then has a Done block). `record`: the
    suggestion record the card was laid out from (gate/suggestionrecord.py): the card is checked against it (every
    open write of the record has its button and no other write button is there, every write that is not the reply's
    Send or Draft has its own Will do block, the response shown is the record's, and a card for an item that asks
    for work with no write for it says why under Will do), and the record against its own rules (with `held`, the
    calls held for the request, one to one). `unconfirmed`: the card is about work done first for an item whose sender
    was not confirmed (gate/blockedwrites.py): a card that requests a write then says so. `reply`: the reply the card
    suggests, from the request's structured record (reply_of; None when it suggests none): the reply rules
    (REPLY_RULES) then hold too, whatever kind of card it is."""
    from . import cardids, writekinds
    if str(kind or "") == ANSWER:
        return _answer_problems(str(text or ""), files)
    spec = SPECS.get(str(kind or "")) or SPECS["card"]
    raw = str(text or "")
    vis = _visible(raw)
    out: List[str] = []
    lines = vis.split("\n")
    raw_lines = raw.split("\n")
    tg = _tg().is_card(raw)
    if not vis.strip() or not lines[0].strip():
        out.append("no header")
    if _quote_marks(raw):
        out.append("a quoted block")
    for f in files or []:
        if text_file(f):
            out.append(f"a text file attached ({os.path.basename(str(f))})")
    if cardids.find(vis):
        out.append("an identifier")
    if _size(raw) > _tg().CARD_FIT:
        out.append("more than one message long")
    if reply is not None:
        out.extend(reply_problems(kind, raw, reply))
    labels = _labels(buttons)
    if buttons is not None and "at least one button" in spec["rules"] and not labels:
        out.append("no button")
    if not is_email_kind(kind):
        if unconfirmed and kind in ("ready", "fix") and [lb for lb in labels if lb not in (EDIT, SKIP) and not lb.startswith(
                ("More", "Hide"))] and not any(ln.strip() == SENDER_UNKNOWN for ln in lines):
            out.append(f"a write requested for an unconfirmed item without {SENDER_UNKNOWN!r}")
        return out
    if tg and lines[0].strip() and not raw_lines[0].lstrip().startswith(_tg().BOLD[0]):
        out.append("header not bold")
    if any(lb in writekinds.BANNED for lb in labels):
        out.append("a Yes, No, Approve, Reject or Allow button")
    # -- a card about an email ------------------------------------------------------------------------------
    if any(line.lstrip().startswith(CLIP) for line in lines):
        out.append("a 📎 line")
    found, problems = _email_sections(kind, lines, raw_lines, tg)
    out.extend(problems)
    if done and found.get("done") is None:
        out.append(f"no {DONE!r} block though an approved write was carried out")
    if spec["buttons"] != "none" and buttons is not None:
        out.extend(_email_buttons(labels, vis, found, will_do="a Will do block per write" in spec["rules"]))
        if unconfirmed and [lb for lb in labels if lb not in (EDIT, SKIP)] and \
                not any(ln.strip() == SENDER_UNKNOWN for ln in lines):
            out.append(f"a write requested for an unconfirmed sender's email without {SENDER_UNKNOWN!r}")
    if record is not None:
        out.extend(_against_record(kind, buttons, found, record, held))
    return out


# What the check says when a card is not the record it was laid out from (tests/test_suggestion_record.py breaks each).
RECORD_RULES = {
    "no button": "a write of the record with no button ({label})",
    "extra button": "a button the record does not name ({label})",
    "no will do": "a write of the record with no 'Will do' block of its own ({label})",
    "not prepared not shown": "the record's not_prepared line is not under 'Will do'",
    "reply only": "a card that offers only a reply to an item that asks for work, with no line saying why the work "
                  "was not prepared",
    "response not record": "the response shown is not the record's ({what})",
    "record": "the record: {problem}",
}


def _against_record(kind: str, buttons: Any, found: Dict[str, Any], record: Any,
                    held: Optional[Sequence[Dict[str, Any]]]) -> List[str]:
    """Every way the rendered card differs from its suggestion record, and every rule the record breaks."""
    from . import cardids, emailcard, ownertext, suggestionrecord as sr
    out = [RECORD_RULES["record"].format(problem=p) for p in sr.problems(record, held)]
    if not sr.is_record(record):
        return out
    writes = [w for w in record.get("writes") or [] if isinstance(w, dict)]
    shown = [w for w in writes if w.get("open")]
    if buttons is not None and SPECS[kind]["buttons"] != "none":
        pressed = [(str(b.get("text") or ""), str(b.get("callback_data") or "")) for row in (buttons or [])
                   if isinstance(row, list) for b in row if isinstance(b, dict) and b.get("text") not in (EDIT, SKIP)]
        want = [(str(w.get("label") or ""), str(w.get("press") or "")) for w in shown]
        for label, data in want:
            if (label, data) not in pressed:
                out.append(RECORD_RULES["no button"].format(label=label))
        for label, data in pressed:
            if (label, data) not in want:
                out.append(RECORD_RULES["extra button"].format(label=label))
    paras = [list(p) for p in found.get("will_do_paras") or []]
    blocks = [p for p in paras if not (p and p[0].startswith(sr.NOT_PREPARED_START))]
    for w in shown:
        if w.get("kind") in sr.REPLY_KINDS:
            continue
        lines = [ownertext.one_line(str(x)) for x in w.get("does") or [w.get("label")] if str(x or "").strip()]
        if lines not in blocks:
            out.append(RECORD_RULES["no will do"].format(label=str(w.get("label") or "")))
    said = [p[0] for p in paras if p and p[0].startswith(sr.NOT_PREPARED_START)]
    line = ownertext.one_line(str(record.get("not_prepared") or ""))
    if line and line not in said:
        out.append(RECORD_RULES["not prepared not shown"])
    if record.get("work") and not [w for w in writes if w.get("kind") not in sr.REPLY_KINDS] and not said:
        out.append(RECORD_RULES["reply only"])
    resp = record.get("response") if isinstance(record.get("response"), dict) else None
    at = found.get("response")
    could_not = "draft reply" in str(found.get("could_not") or "")
    if resp is None and at is not None:
        out.append(RECORD_RULES["response not record"].format(what="the record has no response"))
    elif resp is not None and at is None and not could_not and kind != "email own result":
        out.append(RECORD_RULES["response not record"].format(what="the record's response is not on the card"))
    elif resp is not None and at is not None:
        lines = list(found.get("response_lines") or [])
        subject = " ".join(str(resp.get("subject") or "").split())
        if subject and not cardids.find(subject) and f"Subject: {subject}" not in lines:
            out.append(RECORD_RULES["response not record"].format(what="its subject"))
        body, _folded = emailcard.body_text(resp.get("body"), newest_only=False)
        want = [ln.strip() for ln in str(body or "").split("\n") if ln.strip()]
        heads = 0
        while heads < len(lines) and _HEADER_LINE_RE.match(lines[heads]) and \
                _HEADER_LINE_RE.match(lines[heads]).group(1) in DRAFT_HEADERS + ("Sent",):
            heads += 1
        got = lines[heads:]
        if got and got[-1] == "…":
            got = got[:-1]                       # a reply too long for the card goes on under it, word for word
        if not cardids.find("\n".join(want)) and (not got or got != want[:len(got)]):
            out.append(RECORD_RULES["response not record"].format(what="its words"))
    return out


def _bold_line(raw: str, label: str) -> bool:
    t = _tg()
    return raw.strip() == t.BOLD[0] + label + t.BOLD[1]


def _heading(stripped: List[str], raw_lines: List[str], tg: bool, labels: Sequence[str], lo: int = 0,
             hi: Optional[int] = None) -> Tuple[Optional[int], bool]:
    """(where one of `labels` stands as a heading between lo and hi, whether it is bold): on Telegram a bold line
    first, else the plain line that should have been bold; (None, True) when there is none."""
    hi = len(stripped) if hi is None else hi
    span = range(max(0, lo), max(0, min(hi, len(stripped))))
    if tg:
        bold = [i for i in span if stripped[i] in labels and _bold_line(raw_lines[i], stripped[i])]
        if bold:
            return bold[0], True
    plain = [i for i in span if stripped[i] in labels]
    return (plain[0], not tg) if plain else (None, True)


def _paragraphs(stripped: List[str], start: int, stop: int) -> List[List[str]]:
    """The blocks of lines between start and stop, split at blank lines."""
    out: List[List[str]] = []
    cur: List[str] = []
    for ln in stripped[start:stop]:
        if ln:
            cur.append(ln)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _email_sections(kind: str, lines: List[str], raw_lines: List[str], tg: bool
                    ) -> Tuple[Dict[str, Optional[int]], List[str]]:
    """({section: the line its heading stands on, or None}, every rule of the sections broken). The headings are
    found where each may stand: the Original email, the steps and the Draft reply anywhere; Done and Will do between
    the steps (or the original) and the Draft reply; the Result after the reply."""
    out: List[str] = []
    spec = SPECS[kind]
    sections = {s["name"]: s for s in spec["sections"]}
    stripped = [ln.strip() for ln in lines]
    n = len(stripped)
    # source line
    src = next((i for i, ln in enumerate(stripped[1:], 1) if ln), None)
    if src is None or not stripped[src].startswith("↩ "):
        out.append("no source line")
    steps_label = sections["steps"]["label"]
    o, o_bold = _heading(stripped, raw_lines, tg, ORIGINAL_LABELS)
    r, r_bold = _heading(stripped, raw_lines, tg, RESPONSE_LABELS)
    w, w_bold = _heading(stripped, raw_lines, tg, (steps_label,))
    after = max(x for x in (o, w, -1) if x is not None) + 1
    before = r if r is not None and r >= after else n
    dn, dn_bold = _heading(stripped, raw_lines, tg, (DONE,), after, before)
    wd, wd_bold = _heading(stripped, raw_lines, tg, (WILL_DO,), (dn + 1) if dn is not None else after, before)
    if dn is None and r is not None:
        # One out of its place (after the reply) is still that section: the order rule names it.
        dn, dn_bold = _heading(stripped, raw_lines, tg, (DONE,), r + 1)
    if wd is None and r is not None:
        wd, wd_bold = _heading(stripped, raw_lines, tg, (WILL_DO,), r + 1)
    res, res_bold = _heading(stripped, raw_lines, tg, (RESULT,), (r + 1) if r is not None else after)
    found = {"original": o, "steps": w, "done": dn, "will_do": wd, "response": r, "result": res}
    could_not = " ".join(ln for ln in stripped if ln.startswith("Could not be shown:"))
    if o is None and "original email" not in could_not and "original message" not in could_not:
        out.append(f"no {ORIGINAL!r} label")
    if r is None and sections["response"]["required"] and "draft reply" not in could_not:
        out.append(f"no {DRAFT!r} label")
    if w is None and sections["steps"]["required"] and not could_not:
        out.append(f"no {steps_label!r} heading over the steps")
    want = spec["response_label"]
    allowed = (want,) if kind != "email settled" else (SENT, SAVED)
    if r is not None and stripped[r] not in allowed:
        out.append(f"the response labelled {stripped[r]!r}, not {' or '.join(repr(a) for a in allowed)}")
    bolds = [i for i in range(n) if stripped[i] in ORIGINAL_LABELS + RESPONSE_LABELS and (
        not tg or _bold_line(raw_lines[i], stripped[i]))]
    if len([i for i in bolds if stripped[i] in ORIGINAL_LABELS]) > 1 or len(
            [i for i in bolds if stripped[i] in RESPONSE_LABELS]) > 1:
        out.append("a section said twice")
    for at, bold in ((o, o_bold), (r, r_bold), (w, w_bold), (dn, dn_bold), (wd, wd_bold), (res, res_bold)):
        if at is not None and not bold:
            out.append(f"the {stripped[at]!r} label not bold")
    order = [(name, at) for name, at in (("source", src), ("original", o), ("steps", w), ("done", dn),
                                          ("will_do", wd), ("response", r), ("result", res)) if at is not None]
    if [at for _, at in order] != sorted(at for _, at in order):
        out.append("sections out of order")
    # the notes at the end
    end = n
    j = n - 1
    while j >= 0 and not stripped[j]:
        j -= 1
    k = j
    while k >= 0 and stripped[k] and stripped[k].startswith(NOTE_STARTS):
        k -= 1
    if k < j and (k < 0 or not stripped[k]):
        tail_notes = len([x for x in stripped[k + 1:j + 1] if not x.startswith("Could not be shown:")
                          and x != SENDER_UNKNOWN])
        if tail_notes > NOTES_MAX:
            out.append(f"more than {NOTES_MAX} note lines")
        end = k + 1
    heads = sorted(at for _, at in order if at is not None and at != src)

    def stop(at: int) -> int:
        return next((h for h in heads if h > at), end)
    if w is not None:
        rows = [ln for ln in stripped[w + 1:stop(w)] if ln]
        nums = [int(_STEP_RE.match(ln).group(1)) for ln in rows if _STEP_RE.match(ln)]
        if not rows or len(nums) != len(rows) or nums != list(range(1, len(nums) + 1)):
            out.append(f"the {steps_label!r} section is not numbered steps")
    for at, name in ((dn, DONE), (wd, WILL_DO)):
        if at is not None and not _paragraphs(stripped, at + 1, stop(at)):
            out.append(f"no words under the {name!r} heading")
    if res is not None and not any(stripped[res + 1:stop(res)]):
        out.append(f"no words under the {RESULT!r} label")
    if o is not None:
        out.extend(_block(stripped, raw_lines, o, stop(o), HEADERS, sections["original"]["must"], stripped[o], tg))
    if r is not None:
        out.extend(_block(stripped, raw_lines, r, stop(r), DRAFT_HEADERS, sections["response"]["must"], stripped[r],
                          tg))
    paras = _paragraphs(stripped, wd + 1, stop(wd)) if wd is not None else []
    found["will_do_paras"] = paras                                                                   # type: ignore
    # The line saying why no write for the work was prepared is a Will do block of its own, for no button.
    # A plain line saying a change was not prepared (gate/blockedwrites.py) is no write's block either.
    found["will_do_blocks"] = len([p for p in paras if not p[0].startswith(
        (NOT_PREPARED_START, NOT_PREPARED_OPENING))])                                                 # type: ignore
    found["response_lines"] = [ln for ln in stripped[r + 1:stop(r)] if ln] if r is not None else []  # type: ignore
    found["could_not"] = could_not.lower()                                                           # type: ignore
    return found, out


def _block(stripped: List[str], raw_lines: List[str], start: int, stop: int, names: Sequence[str],
           must: Sequence[str], name: str, tg: bool) -> List[str]:
    """One email block: the header lines right under its label, consecutive, known, bold, each of `must` there,
    then a blank line, then a body."""
    out: List[str] = []
    i = start + 1
    seen: List[str] = []
    while i < stop and stripped[i]:
        m = _HEADER_LINE_RE.match(stripped[i])
        if not m:
            break
        field = m.group(1)
        if field == "Sent":
            out.append(f"'Sent' used in the {name!r} block")
        elif field not in names:
            out.append(f"an unknown header line {field!r} in the {name!r} block")
        if tg and not raw_lines[i].lstrip().startswith(_tg().BOLD[0] + field + ":" + _tg().BOLD[1]):
            out.append(f"the {field!r} header not bold in the {name!r} block")
        seen.append(field)
        i += 1
    for field in ((must,) if isinstance(must, str) else tuple(must)):
        if field not in seen:
            out.append(f"no {field!r} line in the {name!r} block")
    order = [h for h in names if h in seen]
    if seen != order and not out:
        out.append(f"header lines out of order in the {name!r} block")
    if i < stop and stripped[i]:
        out.append(f"header lines not consecutive in the {name!r} block")
    body = [ln for ln in stripped[i:stop] if ln]
    first = _HEADER_LINE_RE.match(body[0]) if body else None
    if first and first.group(1) in tuple(names) + ("Sent",) and seen:
        # A header line right after the blank line: the block's header lines were split by a blank line.
        out.append(f"header lines not consecutive in the {name!r} block")
    if not body:
        out.append(f"no body in the {name!r} block")
    return out


def _email_buttons(labels: List[str], vis: str, found: Optional[Dict[str, Any]] = None, *,
                   will_do: bool = True) -> List[str]:
    from . import writekinds
    found = found or {}
    out: List[str] = []
    if labels[-2:] != [EDIT, SKIP] or labels.count(EDIT) != 1 or labels.count(SKIP) != 1:
        out.append("buttons not ending in Edit, Skip")
    writes = [lb for lb in labels if lb not in (EDIT, SKIP)]
    if any(lb in (writekinds.LABELS["send"], writekinds.LABELS["draft"]) for lb in writes):
        send, draft = writekinds.LABELS["send"], writekinds.LABELS["draft"]
        mail = [lb for lb in writes if lb in (send, draft)]
        if mail != [x for x in (send, draft) if x in mail]:
            out.append("Send not before Draft")
        last_other = max((i for i, lb in enumerate(writes) if lb not in (send, draft)), default=-1)
        first_mail = min(i for i, lb in enumerate(writes) if lb in (send, draft))
        if last_other > first_mail:
            out.append("the work's write not before Send and Draft")
    if any(lb.startswith(("More", "Hide")) for lb in labels):
        out.append("a More button on a card that shows everything")
    why = any(ln.strip().startswith(NO_WRITE_WHY) for ln in vis.split("\n"))
    if not writes and not why:
        out.append("no write among the buttons and no line saying why")
    send, draft = writekinds.LABELS["send"], writekinds.LABELS["draft"]
    if found.get("response") is not None and send not in writes and draft not in writes and not why:
        out.append("a Draft reply with no Send or Draft and no line saying why")
    work = [lb for lb in writes if lb not in (send, draft)] if will_do else []
    if not will_do:
        pass
    elif work and found.get("will_do") is None:
        out.append(f"a write button with no {WILL_DO!r} block ({', '.join(work)})")
    elif found.get("will_do") is not None and int(found.get("will_do_blocks") or 0) != len(work):
        out.append(f"{len(work)} write button(s) but {int(found.get('will_do_blocks') or 0)} {WILL_DO!r} block(s)")
    return out


def asks_of(buttons: Any, ask: int) -> List[int]:
    """The other requests a card's buttons decide (a card that carries the work's write beside its reply)."""
    out: List[int] = []
    for label in [b for row in (buttons or []) if isinstance(row, list) for b in row if isinstance(b, dict)]:
        m = re.match(r"^ask:(\d+):", str(label.get("callback_data") or ""))
        if m and int(m.group(1)) != int(ask) and int(m.group(1)) not in out:
            out.append(int(m.group(1)))
    return out


# -- which kind a card is ---------------------------------------------------------------------------------------

def kind_of(req: Any) -> str:
    """The kind of card a request's ask is (SPECS)."""
    if req is None:
        return "card"
    status = getattr(req, "status", None) or {}
    try:
        from . import readycard
        if readycard.marked(req) and readycard.email_item(req) and not readycard.schoolwork_of(req):
            if readycard.reply_only_if_held(req) and not readycard.draft_card(req):
                return "email own"
            return "email draft" if readycard.draft_card(req) else "email ready"
        from . import askcard as _ac
        if status.get("suggestion_id") and isinstance(status.get("offer"), dict) and not status.get(
                "suggestion_bundle") and _ac.offer_is_email(status["offer"]):
            return "email offer"
        if readycard.marked(req):
            return "fix" if readycard.is_fix(req) else "ready"
    except Exception:  # noqa: BLE001 - an unknown kind keeps the rules every card keeps
        logger.debug("[cards] no kind for #%s", getattr(req, "id", 0), exc_info=True)
    from . import askcard
    if status.get("suggestion_bundle"):
        return "offers"
    if status.get("suggestion_id"):
        return "suggestion"
    if status.get("confirm_start"):
        return "start"
    if status.get("access_request"):
        return "access"
    if askcard.waits_on_answer(req) or askcard.permission_question(req):
        return "question"
    if (status.get("confirm") or {}).get("tool"):
        return "held"
    return "card"


# -- the one place the check runs -------------------------------------------------------------------------------

def _rebuild(manager: Any, req: Any, kind: str, where: str) -> Optional[Tuple[str, Optional[list]]]:
    """The card built again by the builder from the request's stored data, or None when this kind has no builder."""
    try:
        if kind in ("email ready", "email draft", "email own"):
            from . import readycard
            return email_card(readycard.email_data(req, manager=manager), where, req=req)
        if kind == "email offer":
            from . import askcard
            return email_card(askcard.offer_email_data((req.status or {})["offer"], int(req.id), where, req=req),
                              where, req=req)
    except Exception as exc:  # noqa: BLE001 - the last-resort card below still goes
        logger.warning("[cards] #%s the card could not be built again (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
    return None


def _plain_parts(text: str) -> str:
    """A card's text with what the check refuses on every card taken out: quoted blocks become plain lines, "📎"
    lines go."""
    t = _tg()
    s = str(text or "")
    for c in (t.QUOTE_START, t.QUOTE_END, t.BLOCK[0], t.BLOCK[1]):
        s = s.replace(c, "")
    s = re.sub(r"<\s*/?\s*blockquote[^>]*>", "", s, flags=re.I)
    return "\n".join(ln for ln in s.split("\n") if not t.visible(ln).lstrip().startswith(CLIP))


def last_resort(manager: Any, req: Any, kind: str, where: str, problems: List[str]) -> Tuple[str, Optional[list]]:
    """The card built from what data there is when no built card keeps the rules: its header, its source, the parts
    that can be shown, and one line saying what could not be shown. It keeps every rule by construction."""
    from . import askcard, cardids, ownertext
    rid = int(getattr(req, "id", 0) or 0)
    what = ownertext.one_line("; ".join(problems), 200) or "the card"
    data: Dict[str, Any] = {}
    if is_email_kind(kind):
        try:
            from . import readycard
            if kind == "email offer":
                data = askcard.offer_email_data((req.status or {})["offer"], rid, where, req=req)
            else:
                data = readycard.email_data(req, manager=manager)
        except Exception:  # noqa: BLE001
            data = {}
        data = dict(data or {"kind": kind, "rid": rid})
        # The line saying the sender could not be confirmed stays with it (gate/blockedwrites.py).
        data["notes"] = [COULD_NOT_SHOW.format(what=what)] + [n for n in data.get("notes") or [] if n == SENDER_UNKNOWN]
        text, buttons = email_card(data, where, req=req)
        if not validate(kind, text, buttons, done=_carried_out(req), unconfirmed=_unconfirmed(req)):
            return text, buttons
        # Even that broke a rule (an identifier in the email, a body too long): the parts that cannot be shown go.
        data["original"] = None
        data["response"] = None
        data["missing"] = ""
        data["steps"] = []
        data["earlier"] = []
        text, buttons = email_card(data, where, req=req)
        if not validate(kind, text, buttons, done=_carried_out(req), unconfirmed=_unconfirmed(req)):
            return text, buttons
    head = ownertext.one_line(cardids.guard(getattr(req, "summary", "") or "", req, where="card") or "") or "A card"
    head = re.sub(r"#\d+", "", head).strip() or "A card"
    text = "\n\n".join([_bold(head, where), COULD_NOT_SHOW.format(what=what)])
    buttons = None
    if where == "telegram":
        buttons = [[{"text": EDIT, "callback_data": f"ask:{rid}:edit"},
                    {"text": SKIP, "callback_data": f"ask:{rid}:no"}]]
    return text, buttons


def _record_of(manager: Any, req: Any, kind: str) -> Tuple[Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
    """(the suggestion record a card about an email is laid out from, the calls held for its request), or (None,
    None) for any other card or when there is none (a card about an email with no response is never made)."""
    if req is None or kind not in ("email ready", "email draft", "email own"):
        return None, None
    try:
        from . import readycard, suggestionrecord
        if not readycard.email_card_kind(req):
            return None, None
        return readycard.suggestion(req, manager=manager), suggestionrecord.held_calls(req, manager)
    except Exception:  # noqa: BLE001 - the card is checked against its specification alone
        logger.debug("[cards] #%s no suggestion record", getattr(req, "id", 0), exc_info=True)
        return None, None


def _unconfirmed(req: Any) -> bool:
    """Whether the card is about work done first for an item whose sender was not confirmed (gate/blockedwrites.py)."""
    if req is None:
        return False
    try:
        from . import blockedwrites
        return blockedwrites.unconfirmed(req)
    except Exception:  # noqa: BLE001 - no record read: the rule does not apply
        return False


def _carried_out(req: Any) -> bool:
    """Whether the request's record says an approved write was carried out for it (readycard.done_entries)."""
    if req is None:
        return False
    try:
        from . import readycard
        return bool(readycard.done_entries(req))
    except Exception:  # noqa: BLE001 - no record read: the rule does not apply
        return False


def checked(manager: Any, req: Any, text: str, buttons: Any = None, files: Optional[List[str]] = None, *,
            where: str = "telegram", kind: str = "") -> Tuple[str, Any, List[str]]:
    """THE check every card passes before it is sent: (the card to send, its buttons, its files). A card that keeps
    every rule of its kind goes as it is. One that breaks any is never sent as it is: it is built again by the
    builder from the request's stored data and checked again; if that fails too, the failure is logged with the
    rules broken and the card built from what data there is goes, with one line saying what could not be shown.
    Text files never go."""
    kind = kind or kind_of(req)
    rid = int(getattr(req, "id", 0) or 0)
    kept_files = [f for f in (files or []) if not text_file(f)]
    if len(kept_files) != len(files or []):
        logger.warning("[cards] #%s text files not sent: %s", rid,
                       ", ".join(os.path.basename(str(f)) for f in files or [] if text_file(f)))
    if not is_email_kind(kind) and req is not None and str(getattr(req, "state", "") or "") not in (
            "pending", "suggested", "goal_asked", "asked"):
        kind = "card"           # an ask already answered (a drafted card goes out settled): no button to tap
    marks = (buttons or []) if where == "telegram" else None
    done = _carried_out(req) if is_email_kind(kind) else False
    record, held = _record_of(manager, req, kind)
    unsure = _unconfirmed(req) if is_email_kind(kind) or kind in ("ready", "fix") else False
    reply = reply_of(manager, req)
    problems = validate(kind, text, marks, files, done=done, record=record, held=held, unconfirmed=unsure,
                        reply=reply)
    if not problems:
        return text, buttons, kept_files
    logger.warning("[cards] #%s card broke its rules (%s): built again", rid, "; ".join(problems))
    again = _rebuild(manager, req, kind, where) if req is not None else None
    if again is None and not is_email_kind(kind) and reply is None:
        # No builder for this kind yet: the parts every card refuses are taken out of it.
        again = (_plain_parts(text), buttons if where == "telegram" else None)
    if again is not None:
        second = validate(kind, again[0], (again[1] or []) if where == "telegram" else None, kept_files, done=done,
                          record=record, held=held, unconfirmed=unsure, reply=reply)
        if not second:
            return again[0], (again[1] if where == "telegram" else buttons), kept_files
        problems = second
    logger.warning("[cards] #%s: card refused: %s", rid, "; ".join(problems))
    text2, buttons2 = last_resort(manager, req, kind, where, problems)
    if reply is not None:
        # A card that suggests a reply goes with its draft and its original, or not at all: the card built from what
        # data there is goes only when it still shows both and keeps every reply rule (never the plan to write it
        # that once reached him in its place).
        broken = reply_problems(kind, text2, reply)
        if broken:
            refuse(manager, req, broken, where=where)
    return text2, (buttons2 if where == "telegram" else None), kept_files


# -- a card that suggests a reply ---------------------------------------------------------------------------------
#
# The owner, 2026-12-19, after a card about a contact-form message offered "Draft an email reply ... Show you the draft
# here" behind a Draft button, with no draft on it: "When you suggest to reply to an email, the draft has to be in the
# message. This needs to be a deterministic structured feature, that the bot is INCAPABLE of serving me a suggestion to
# respond to an email without actually drafting the response." And: "And it doesn't say the original message." So:
#
# * Whether a card suggests a reply is read from the request's structured record, never from the card's words
#   (reply_of): an offer whose kind is a reply, that ends in a send, or that rests on an email or a person's message
#   (replydraft.suggests_reply); work done first for an email or a person's message (readycard.email_card_kind), or
#   whose held write is a reply to a person by email (readycard.held_response). His own email is not one (a reply to
#   it only when he asked for it, under its own rules), and neither is a chat's ready card, whose held write is the
#   exact message as it will go.
# * Such a card keeps every REPLY_RULES rule, whatever kind of card it is: the record carries the complete reply
#   (replydraft.problems: real words, never empty, a placeholder or a plan to write it) and the original message
#   whole; the card shows the original under its heading (Original email, or Original message for a message from
#   any other source) with a From line naming who wrote it by their own name and a Date line (when its record says
#   when it was sent, as every email and form message does), a To line right under From and above Date naming who or
#   where it was sent to (an email's own To; a message from any other source, where it was sent: originals.sent_to;
#   a record that names no recipient is refused, "no recipient", never shown without the line or with a made-up one),
#   and the reply under
#   Draft reply, in the record's words; no step says the work could not be prepared; it is never one of several
#   offers on one card.
# * A card that breaks one is built again by the one builder; if that breaks one too it is refused (refuse): logged
#   "[cards] #<request>: reply suggestion refused: <rules>", kept on the request (REFUSED), and nothing is sent. The
#   check runs where cards are made (checked: manager.send_to_approver, askcard.rerender) and once more at the one
#   place every message to him is written out (reply_gate: manager._send), so no other path can send one
#   (tests/test_reply_needs_draft.py holds every path to that place).

REPLY_RULES: Dict[str, str] = {
    "no draft": "a reply suggestion with no draft reply in its record",
    "bad draft": "the draft reply is not a reply ({problem})",
    "no original": "a reply suggestion with no original message in its record",
    "bundled": "a reply suggestion on a card with other offers",
    "not a reply card": "a reply suggestion laid out as a {kind!r} card, not with its original and its draft reply",
    "no original shown": "the original is not shown under its heading",
    "original label": "the original labelled {got!r}, not {want!r}",
    "generic sender": "the original's sender is a generic word ({who!r}), not who wrote it",
    "no sender": "the original's From line does not name {who!r}",
    "no when": "the original does not say when it was sent, though its record does",
    "no recipient": "the original does not say who or where it was sent to, and its record names no one",
    "to line": "the original's To line is not right under its From line and above its Date line",
    "original words": "the original's words are not under its heading",
    "no draft shown": "the draft reply is not shown under its heading",
    "draft words": "the draft reply on the card is not the record's",
    "could not prepare": "a step saying the work could not be prepared, on a card that suggests a reply",
}
REFUSED = "reply_refused"        # request status: the rules the last refused reply card broke, and when
# Words that name no one: a sender shown as one of these is not who wrote it.
GENERIC_SENDERS = ("an update", "someone", "the sender", "sender", "unknown", "a person", "the organizer", "nobody",
                   "message", "email", "contact form")
COULD_NOT_PREPARE = "Tried to prepare this first"     # readycard.COULD_NOT_PREPARE's opening


class ReplyRefused(ValueError):
    """A card that suggests a reply broke a reply rule: it is not sent."""

    def __init__(self, rid: int, problems: Sequence[str]):
        super().__init__(f"#{rid}: " + "; ".join(problems))
        self.rid = int(rid or 0)
        self.problems = list(problems)


def reply_rule(name: str, **kw: Any) -> str:
    return REPLY_RULES[name].format(**kw)


def _norm_words(text: Any) -> str:
    return " ".join(re.findall(r"[\w'’@.-]+", str(text or "").casefold()))


def _first_line(text: Any) -> str:
    for ln in str(text or "").split("\n"):
        if ln.strip():
            return ln.strip()
    return ""


def _sender_name(value: Any) -> str:
    """The name in a From value ("Sam Ortiz <sam@example.org>" gives "Sam Ortiz"; an address alone stays)."""
    from email.utils import parseaddr
    v = " ".join(str(value or "").split())
    if "<" in v:
        return v.split("<", 1)[0].strip().strip('"') or parseaddr(v)[1]
    return v


def generic_sender(who: Any) -> bool:
    w = " ".join(str(who or "").split()).casefold()
    return not w or w in GENERIC_SENDERS


def reply_of(manager: Any, req: Any) -> Optional[Dict[str, Any]]:
    """The reply a request's card suggests, read from its structured record (never from the card's words); None when
    its card suggests no reply. {"label": the original's heading, "from": who wrote it, "to": who or where it was sent
    to ("" when its record names no one), "when": when, "original": its words, "response": the reply as the record keeps it (None when there is none), "bundled": it is one of several
    offers on one card}. Never raises: a record that cannot be read is a reply with nothing in it, so its card is
    refused rather than sent without its draft."""
    if req is None:
        return None
    status = getattr(req, "status", None) or {}
    try:
        from . import replydraft
        if status.get("suggestion_id"):
            bundle = [b for b in status.get("suggestion_bundle") or [] if isinstance(b, dict)]
            if len(bundle) > 1 and any(replydraft.suggests_reply(b) for b in bundle):
                return {"label": ORIGINAL_MESSAGE, "from": "", "to": "", "when": "", "original": "", "response": None,
                        "bundled": True}
            offer = status.get("offer")
            if isinstance(offer, dict) and replydraft.suggests_reply(offer):
                return _offer_reply(offer)
            return None
        from . import readycard
        if not readycard.marked(req) or readycard.schoolwork_of(req) or readycard.reply_only_if_held(req):
            return None
        # Work done first for an email or a person's message, or whose held write is a reply to a person by email. A
        # chat's ready card is not one: its held write is the exact message he would send, shown as it will go.
        held = [h for h in [status.get("confirm") or {}] if isinstance(h, dict) and h.get("tool")]
        if not (readycard.email_card_kind(req) or any(readycard.held_response(h) for h in held)):
            return None
        return _prepared_reply(req)
    except Exception:  # noqa: BLE001 - read as a reply with nothing in it: refused, never sent bare
        logger.warning("[cards] #%s its reply could not be read from its record", getattr(req, "id", 0), exc_info=True)
        return {"label": ORIGINAL, "from": "", "to": "", "when": "", "original": "", "response": None,
                "bundled": False}


def _offer_reply(offer: Dict[str, Any]) -> Dict[str, Any]:
    from . import emailcard, originals, replydraft
    atts = [a for a in offer.get("attachments") or [] if isinstance(a, dict)]
    orig = next((a for a in atts if a.get("kind") == "original"), None)
    first = next((f for f in offer.get("sources") or [] if isinstance(f, dict)), {})
    msg = orig.get("email") if orig is not None and isinstance(orig.get("email"), dict) else None
    words = ""
    if msg is not None:
        words = str(msg.get("body") or "")
    elif orig is not None and not orig.get("missing"):
        words = originals.text_of(orig)
    if not words.strip():
        words = str(first.get("says") or "")         # its opening, as the decision read it (askcard.offer_email_data)
    who = _sender_name(emailcard.people(msg.get("from") or [])) if msg else ""
    who = who or str(first.get("from") or offer.get("from") or "")
    when = str((msg or {}).get("date") or first.get("when") or "")
    resp = offer.get(replydraft.FIELD) if isinstance(offer.get(replydraft.FIELD), dict) else None
    if not who.strip() and first.get("from"):
        who = str(first["from"])
    from . import askcard
    to = emailcard.people((originals.with_recipient(msg or {}, *askcard.offer_place(offer)) or {}).get("to") or [])
    return {"label": ORIGINAL if replydraft.offer_on_mail(offer) else ORIGINAL_MESSAGE, "from": who, "to": to,
            "when": when, "original": words, "response": resp, "bundled": False}


def _prepared_reply(req: Any) -> Dict[str, Any]:
    from . import emailcard, originals, prepare, readycard
    status = getattr(req, "status", None) or {}
    source = str(status.get("feed_source") or "")
    item = readycard.prepared(req).get("item") or {}
    msg, _missing = readycard.original_email(req)
    words = str((msg or {}).get("body") or "")
    who = _sender_name(emailcard.people(msg.get("from") or [])) if msg else ""
    who = who or prepare.item_who(item, source)
    when = str((msg or {}).get("date") or item.get("when") or "")
    resp = readycard.card_response(req)
    mail = source in prepare.MAIL_SOURCES or originals.about_email(source, item)
    to = emailcard.people((msg or {}).get("to") or []) or originals.sent_to(source, item)
    return {"label": ORIGINAL if mail else ORIGINAL_MESSAGE, "from": who, "to": to, "when": when, "original": words,
            "response": resp, "bundled": False}


def _section(lines: List[str], labels: Sequence[str]) -> Tuple[Optional[int], int]:
    """(where one of `labels` stands as its own line, where its section ends: the next section heading or the end)."""
    at = next((i for i, ln in enumerate(lines) if ln in labels), None)
    if at is None:
        return None, len(lines)
    heads = set(SECTION_LABELS)
    stop = next((j for j in range(at + 1, len(lines)) if lines[j] in heads), len(lines))
    return at, stop


def _body_lines(text: str) -> str:
    from . import emailcard
    body, _folded = emailcard.body_text(text, newest_only=True)
    return body or str(text or "")


def _to_under_from(block: List[str]) -> bool:
    """Whether an original's header lines have a To line with a value right under its From line, and its Date line
    (when there is one) below it (a Cc line may stand between To and Date)."""
    heads: List[str] = []
    for ln in block:
        m = _HEADER_LINE_RE.match(ln)
        if not m:
            break
        heads.append(m.group(1) if ln[len(m.group(1)) + 1:].strip() else "")
    if "From" not in heads or "To" not in heads:
        return False
    f, t = heads.index("From"), heads.index("To")
    return t == f + 1 and ("Date" not in heads or heads.index("Date") > t)


def reply_problems(kind: str, text: str, reply: Dict[str, Any]) -> List[str]:
    """Every reply rule (REPLY_RULES) a card that suggests a reply breaks, from its rendered text and the reply its
    record carries (reply_of). Pure code."""
    from . import replydraft
    if reply.get("bundled"):
        return [reply_rule("bundled")]
    out: List[str] = []
    resp = reply.get("response")
    body = str((resp or {}).get("body") or "") if isinstance(resp, dict) else ""
    if not body.strip():
        out.append(reply_rule("no draft"))
    else:
        out.extend(reply_rule("bad draft", problem=p) for p in replydraft.problems(resp, name="draft"))
    original = str(reply.get("original") or "")
    if not original.strip():
        out.append(reply_rule("no original"))
    recipient = " ".join(str(reply.get("to") or "").split())
    if not recipient:
        out.append(reply_rule("no recipient"))
    if not is_email_kind(kind):
        out.append(reply_rule("not a reply card", kind=str(kind or "card")))
        return out
    lines = [ln.strip() for ln in _visible(str(text or "")).split("\n")]
    if any(ln.lstrip("0123456789. ").startswith(COULD_NOT_PREPARE) for ln in lines):
        out.append(reply_rule("could not prepare"))
    o, o_end = _section(lines, ORIGINAL_LABELS)
    want = str(reply.get("label") or ORIGINAL)
    if o is None:
        out.append(reply_rule("no original shown"))
    else:
        if lines[o] != want:
            out.append(reply_rule("original label", got=lines[o], want=want))
        block = lines[o + 1:o_end]
        who = " ".join(str(reply.get("from") or "").split())
        from_line = next((ln for ln in block if ln.startswith("From:")), "")
        shown = _sender_name(from_line[len("From:"):]) if from_line else ""
        if generic_sender(who) or (from_line and generic_sender(shown)):
            out.append(reply_rule("generic sender", who=shown or who))
        elif not from_line or _norm_words(who) not in _norm_words(from_line):
            out.append(reply_rule("no sender", who=who))
        if str(reply.get("when") or "").strip() and not any(ln.startswith("Date:") and ln[len("Date:"):].strip()
                                                             for ln in block):
            out.append(reply_rule("no when"))
        if recipient and not _to_under_from(block):
            out.append(reply_rule("to line"))
        first = _norm_words(_first_line(_body_lines(original)))[:60]
        if first and first not in _norm_words(" ".join(block)):
            out.append(reply_rule("original words"))
    r, r_end = _section(lines, RESPONSE_LABELS)
    if r is None:
        out.append(reply_rule("no draft shown"))
    elif body.strip():
        first = _norm_words(_first_line(body))[:60]
        if first and first not in _norm_words(" ".join(lines[r + 1:r_end])):
            out.append(reply_rule("draft words"))
    return out


def refuse(manager: Any, req: Any, problems: Sequence[str], *, where: str = "") -> None:
    """A card that suggests a reply and breaks a reply rule: logged, kept on the request, and never sent
    (raises ReplyRefused)."""
    rid = int(getattr(req, "id", 0) or 0)
    logger.warning("[cards] #%s: reply suggestion refused%s: %s", rid, f" ({where})" if where else "",
                   "; ".join(problems))
    store = getattr(manager, "store", None) if manager is not None else None
    if store is not None and rid:
        try:
            import time as _time
            store.put_status(rid, REFUSED, {"rules": list(problems)[:12], "at": _time.time()})
        except Exception:  # noqa: BLE001 - the refusal stands
            logger.debug("[cards] #%s the refusal could not be kept", rid, exc_info=True)
    raise ReplyRefused(rid, problems)


def reply_gate(manager: Any, text: str, mode: str, meta: Dict[str, Any]) -> List[str]:
    """THE reply rules at the one place every message to him is written out (manager._send): a card for a request
    (meta's ask) whose record suggests a reply, checked on the very words that go out. [] when they keep every rule
    or it suggests none; else the rules broken (logged and kept by refuse), and the caller sends nothing. Its iMessage
    fallback, when it has one, is checked too and dropped when it breaks one. The pieces sent right under a card
    (`card_piece`: the rest of a long email) are not cards."""
    rid = int((meta or {}).get("ask_request_id") or 0)
    if not rid or (meta or {}).get("card_piece") or manager is None:
        return []
    try:
        req = manager.store.get_request(rid)
    except Exception:  # noqa: BLE001
        req = None
    reply = reply_of(manager, req)
    if reply is None:
        return []
    kind = kind_of(req)
    problems = reply_problems(kind, text, reply)
    if problems:
        try:
            refuse(manager, req, problems, where=f"{mode} send")
        except ReplyRefused:
            pass
        return problems
    fb = (meta or {}).get("_fallback")
    if isinstance(fb, dict) and fb.get("text") and reply_problems(kind, str(fb["text"]), reply):
        logger.warning("[cards] #%s its iMessage form broke a reply rule: no fallback", rid)
        meta.pop("_fallback", None)
    return []


# -- an email shown in an answer --------------------------------------------------------------------------------
#
# The owner, 2026-12-18, about an answer to "show me the full reply" that showed two emails two different ways
# (blank lines between the header lines, "Sent" where every card says "Date", the signature told in a sentence, the
# second email a quote with no headers): "there needs to be consistency with formatting here btw." So an email in an
# answer is handed back by the run as data (send_message's `emails`, ANSWER_EMAIL_SCHEMA) and laid out here, by the
# same code as an email on a card:
#
#     Your reply to Dana Reyes, sent Fri, Dec 18, 3:18 PM        (one plain heading line: what it is)
#     From: / To: / Cc: (only when there is one) / Date: / Subject:     (consecutive, labels bold)
#
#     <the body as written, signature included>
#
# Every email of an answer the same way. The check (validate(ANSWER, ...)) runs at the one place an answer is sent
# (outcomes.send_message, through answer_checked); an email the run wrote into its text by hand is found by code and
# laid out again the same way (relay), never a header invented and never a word of its body changed.

LONG_ORIGINAL = 1500       # an original longer than this ends with its "Open the email" link, when it has one
NOTE_MAX = 160
ANSWER_EMAIL_SCHEMA = {
    "type": "array",
    "description": "Every email this answer shows (one you read, one that was sent, a draft), as data, whole and "
                   "exactly as written: it is laid out under your text the way an email is on a card. Your text "
                   "refers to these emails and never repeats their content.",
    "items": {"type": "object", "required": ["role", "to", "body"], "properties": {
        "role": {"type": "string", "enum": list(ROLES),
                 "description": "original: an email someone sent; sent: one that went out; draft: not sent yet"},
        "from": {"type": "string", "description": "Name <address>, as the email has it"},
        "to": {"type": "array", "items": {"type": "string"}, "description": "Name <address>, each as the email has it"},
        "cc": {"type": "array", "items": {"type": "string"}, "description": "Name <address>, empty when none"},
        "date": {"type": "string", "description": "when it was sent or received, as the email has it (none for a draft)"},
        "subject": {"type": "string"},
        "body": {"type": "string", "description": "the email exactly as written, signature included, never a summary"},
        "note": {"type": "string", "description": "at most one short line about this email, only when needed"},
        "link": {"type": "string", "description": "the address of the email where it lives, when you have it"}}},
}
ANSWER_RULE = (
    "Show an email only in send_message emails, whole and as written.\n"
    "Never describe part of a shown email in a sentence.\n")


def _strs(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value] if value.strip() else []
    return [" ".join(str(v).split()) for v in (value or []) if isinstance(v, (str, int)) and str(v).strip()]


def answer_emails(value: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(the emails an answer shows, cleaned; what is wrong with them) from send_message's `emails`."""
    if value in (None, "", []):
        return [], []
    if not isinstance(value, list):
        return [], ["emails must be a list of emails"]
    out: List[Dict[str, Any]] = []
    problems: List[str] = []
    for n, item in enumerate(value, 1):
        if not isinstance(item, dict):
            problems.append(f"email {n} is not an object")
            continue
        role = str(item.get("role") or "").strip()
        body = str(item.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        note = " ".join(str(item.get("note") or "").split())
        if role not in ROLES:
            problems.append(f"email {n}: role must be one of {', '.join(ROLES)}")
        if not body.strip():
            problems.append(f"email {n}: body is missing: give the email exactly as written, signature included")
        if not _strs(item.get("to")) and not str(item.get("from") or "").strip():
            problems.append(f"email {n}: give who it is from and who it went to")
        if len(note) > NOTE_MAX:
            problems.append(f"email {n}: note must be one short line, at most {NOTE_MAX} characters")
        out.append({"role": role, "from": " ".join(str(item.get("from") or "").split()), "to": _strs(item.get("to")),
                    "cc": _strs(item.get("cc")), "date": " ".join(str(item.get("date") or "").split()),
                    "subject": " ".join(str(item.get("subject") or "").split()), "body": body, "note": note,
                    "link": str(item.get("link") or "").strip()})
    return (out if not problems else []), problems


def _message_of(item: Dict[str, Any]) -> Dict[str, Any]:
    from . import emailcard
    return emailcard.message(frm=item.get("from") or None, to=item.get("to") or None, cc=item.get("cc") or None,
                             date=item.get("date") or "", subject=item.get("subject") or "", body=item.get("body") or "")


def _names(people: Sequence[Sequence[str]]) -> str:
    named = [str((list(p) + ["", ""])[0] or (list(p) + ["", ""])[1]).strip() for p in people or []]
    named = [n for n in named if n]
    if len(named) <= 2:
        return " and ".join(named)
    return f"{named[0]} and {len(named) - 1} others"


def answer_heading(item: Dict[str, Any]) -> str:
    """The one plain line over an email in an answer, from its fields: what it is, to or from whom, and when."""
    from . import emailcard
    msg = _message_of(item)
    reply = str(msg.get("subject") or "").lower().startswith(("re:", "re :"))
    what = "reply" if reply else "email"
    when = emailcard.date_line(msg.get("date"))
    role = item.get("role")
    if role == "original":
        who = _names(msg.get("from") or [])
        head = "Email" + (f" from {who}" if who else "")
        return head + (f", {when}" if when else "")
    who = _names(msg.get("to") or [])
    if role == "draft":
        return f"Draft {what}" + (f" to {who}" if who else "")
    return f"Your {what}" + (f" to {who}" if who else "") + (f", sent {when}" if when else "")


def answer_email(item: Dict[str, Any], where: str) -> str:
    """One email of an answer: its heading line, its header lines and body laid out by email_lines (the email layout
    every card uses), its note, and, for a long original, its "Open the email" link."""
    from . import ownertext
    msg = _message_of(item)
    lines = email_lines(msg, where, draft=item.get("role") == "draft", whole=True)
    out = answer_heading(item) + "\n" + lines
    if item.get("role") == "original" and item.get("link") and len(str(item.get("body") or "")) > LONG_ORIGINAL:
        out += "\n\n" + link(str(item["link"]), OPEN_EMAIL, where)
    if item.get("note"):
        out += "\n\n" + _italic(ownertext.one_line(str(item["note"]), NOTE_MAX), where)
    return out


_TAG_MARKS = (("b", 0), ("strong", 0), ("i", 1), ("em", 1))


def _own_words(text: str, where: str) -> str:
    """The run's own words in an answer, in the marks the email layout uses: <b> and ** as bold, <i> as italic (plain
    words elsewhere), and no quoted block (a "> " line and a <blockquote> are plain lines)."""
    s = str(text or "").replace("\r\n", "\n").strip()
    t = _tg()
    pairs = (t.BOLD, t.ITALIC) if where == "telegram" else (("", ""), ("", ""))
    for tag, which in _TAG_MARKS:
        a, b = pairs[which]
        s = re.sub(rf"<\s*{tag}\s*>(.*?)<\s*/\s*{tag}\s*>", lambda m: a + m.group(1) + b, s, flags=re.I | re.S)
    s = re.sub(r"\*\*([^*\n]+?)\*\*", lambda m: pairs[0][0] + m.group(1) + pairs[0][1], s)
    s = re.sub(r"<\s*/?\s*blockquote[^>]*>", "", s, flags=re.I)
    s = _plain_parts(s)
    return "\n".join(re.sub(r"^\s*>\s?", "", ln) for ln in s.split("\n"))


# A header line an email written by hand starts with: its name at a line start, a colon, a value.
_HAND_NAMES = ("From", "To", "Cc", "CC", "Date", "Sent", "Subject")
_HAND_RE = re.compile(r"^\s*(?:\*\*|__)?(" + "|".join(_HAND_NAMES) + r")\s*:(?:\*\*|__)?\s*(\S.*?)\s*$")


def _hand_header(line: str) -> Optional[Tuple[str, str]]:
    t = _tg()
    bare = str(line or "")
    for c in t.BOLD + t.ITALIC:
        bare = bare.replace(c, "")
    m = _HAND_RE.match(bare)
    if not m:
        return None
    name = {"CC": "Cc", "Sent": "Date"}.get(m.group(1), m.group(1))
    return name, m.group(2).strip().strip("*_").strip()


def relay(text: str, where: str) -> Tuple[str, int]:
    """(the text with every email written into it by hand laid out again, how many). A block is an email when two or
    more different header lines (From, To, Cc, Subject, Date or Sent) start lines, with only blank lines between them,
    and words follow: its header lines go right under the line before it, consecutive, in the one order, "Sent"
    becomes "Date", then one blank line, then the body exactly as written. A header it does not have is never added;
    a sentence that only mentions "Subject:" is left alone."""
    from . import emailcard
    lines = str(text or "").split("\n")
    out: List[str] = []
    count = 0
    i = 0
    while i < len(lines):
        if _hand_header(lines[i]) is None:
            out.append(lines[i])
            i += 1
            continue
        j = i
        heads: List[Tuple[str, str]] = []
        while j < len(lines) and (not lines[j].strip() or _hand_header(lines[j]) is not None):
            if lines[j].strip():
                heads.append(_hand_header(lines[j]))      # type: ignore[arg-type]
            j += 1
        names = {n for n, _ in heads}
        if len(names) < 2 or j >= len(lines):
            out.extend(lines[i:j])
            i = j
            continue
        fields: Dict[str, str] = {}
        for name, value in heads:
            fields[name] = fields[name] + ", " + value if name in fields and name in ("To", "Cc") else \
                fields.get(name, value)
        msg = emailcard.message(frm=fields.get("From"), to=fields.get("To"), cc=fields.get("Cc"),
                                date=fields.get("Date", ""), subject=fields.get("Subject", ""))
        block = [_bold(f"{name}:", where) + " " + value
                 for name, value in emailcard.header_lines(msg, draft="Date" not in fields)]
        while out and not out[-1].strip():
            out.pop()
        out.extend(block)
        out.append("")
        count += 1
        i = j
    return "\n".join(out), count


def _compose(own: str, emails: Sequence[Dict[str, Any]], where: str) -> str:
    parts = [p for p in [own.strip()] + [answer_email(e, where) for e in emails] if p]
    text = "\n\n".join(parts)
    return (_tg().ANSWER + text) if where == "telegram" else text


def _answer_problems(raw: str, files: Any = None) -> List[str]:
    """Every rule of an answer that shows emails it breaks ([] when none)."""
    from . import cardids
    out: List[str] = []
    vis = _visible(raw)
    if _quote_marks(raw) or any(ln.lstrip().startswith(">") for ln in vis.split("\n")):
        out.append("a quoted block")
    for f in files or []:
        if text_file(f):
            out.append(f"a text file attached ({os.path.basename(str(f))})")
    if cardids.find(vis):
        out.append("an identifier")
    t = _tg()
    tg = t.is_card(raw)
    raw_lines = raw.replace(t.ANSWER, "").split("\n")
    lines = [_visible(ln) for ln in raw_lines]
    i = 0
    n = 0
    while i < len(lines):
        m = _HEADER_LINE_RE.match(lines[i].strip())
        if not m or m.group(1) not in HEADERS + ("Sent",):
            i += 1
            continue
        j = i
        seen: List[int] = []
        while j < len(lines) and (not lines[j].strip() or (
                _HEADER_LINE_RE.match(lines[j].strip()) and
                _HEADER_LINE_RE.match(lines[j].strip()).group(1) in HEADERS + ("Sent",))):
            if lines[j].strip():
                seen.append(j)
            j += 1
        if len(seen) < 2:
            i = j
            continue
        n += 1
        name = f"email {n}"
        if i == 0 or not lines[i - 1].strip():
            out.append(f"no heading line over {name}")
        if seen != list(range(seen[0], seen[-1] + 1)):
            out.append(f"header lines not consecutive in {name}")
        for k in seen:
            field = _HEADER_LINE_RE.match(lines[k].strip()).group(1)
            if field == "Sent":
                out.append(f"'Sent' used in {name}")
            if tg and not raw_lines[k].lstrip().startswith(t.BOLD[0] + field + ":" + t.BOLD[1]):
                out.append(f"the {field!r} header not bold in {name}")
        after = seen[-1] + 1
        if after >= len(lines) or lines[after].strip() or after + 1 >= len(lines) or not lines[after + 1].strip():
            out.append(f"no body after one blank line in {name}")
        i = j
    return out


def answer_checked(text: str, emails: Optional[Sequence[Dict[str, Any]]], where: str, *, rid: int = 0,
                   req: Any = None) -> Optional[Tuple[str, str]]:
    """THE check of an answer that shows emails, at the one place an answer is sent: (the answer as it goes on
    `where`, the same answer in plain words), or None when it shows no email (it goes the usual way). The run's own
    words come first, then each email laid out by answer_email. An email the run wrote into its words by hand is laid
    out again (relay), logged "[email] #<request>: an email written by hand was laid out again". An answer that still
    breaks a rule is laid out again from its emails alone with the run's words guarded, and it is never not sent."""
    from . import cardids
    emails = list(emails or [])
    kind = "telegram" if where == "telegram" else "plain"
    own, relaid = relay(_own_words(text, kind), kind)
    if relaid:
        logger.info("[email] #%s: an email written by hand was laid out again", rid)
    if not emails and not relaid:
        return None
    plain_own = relay(_own_words(text, "plain"), "plain")[0]
    out, plain = _compose(own, emails, kind), _compose(plain_own, emails, "plain")
    problems = validate(ANSWER, out)
    if problems and emails:
        logger.warning("[email] #%s: the answer broke its rules (%s): laid out again from its emails", rid,
                       "; ".join(problems))
        own = cardids.guard(own, req, where="answer") if req is not None else own
        if any(p.startswith("no heading line") or p.startswith("header lines not") for p in problems):
            own = ""            # its words carried an email of their own: the emails handed back stand alone
        out, plain = _compose(own, emails, kind), _compose(own and _visible(own), emails, "plain")
        problems = validate(ANSWER, out)
    if problems:
        logger.warning("[email] #%s: answer sent with what could not be fixed: %s", rid, "; ".join(problems))
    return out, plain


def outbound(text: str, mode: str, meta: Dict[str, Any], *, rid: int = 0) -> Tuple[str, Dict[str, Any], bool]:
    """THE guard at the one place every message is written out (manager._send): (the text, its meta, whether it
    was laid out). Whatever way a run ended (send_message, its closing text, an acknowledgement, an open ask's
    reply, a schedule's result, a late result, a follow-up), an email written into its words by hand is laid out
    again here by answer_checked, and the message then goes as laid out (exact: never reshaped, folded or have its
    signature stripped), with the plain form as its fallback on another channel. A card (built by the card builder),
    words he approved exactly, and a call are left alone."""
    meta = dict(meta or {})
    t = _tg()
    if (meta.get("_prepared_exact") or meta.get("ask_request_id") or mode == "voice" or t.is_card(text)
            or t.ANSWER in str(text or "")):
        return text, meta, False
    laid = answer_checked(str(text or ""), [], "telegram" if mode == "telegram" else "plain", rid=rid)
    if laid is None:
        return text, meta, False
    meta.pop("_owner_reply", None)
    meta["_prepared_exact"] = True
    meta["_reply_shaped"] = True
    fb = meta.get("_fallback")
    if isinstance(fb, dict) and fb.get("text"):
        meta["_fallback"] = {**fb, "text": laid[1]}
    return laid[0], meta, True
