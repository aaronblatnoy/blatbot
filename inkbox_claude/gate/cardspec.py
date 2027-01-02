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

      <bold>Suggested task: <the action></bold>     (a suggested task; a card about his own email: what it is about
      ↩ <who> · email · <when>                       and what happened)

      <bold>Original email</bold>                ("Original message" for a message from a source that is not a mailbox)
      From: / To: / Cc: (only when there is one) / Date: / Subject:     (consecutive, labels bold, never "Sent";
                                                 From and To always: To is who or where it was sent)

      Message:
      <the body as written, whole; a long one then has a link "Open the email">
      <an earlier email on the same matter, when this card replaces the card about it: laid out the same way>

      (no steps on a suggested task's card: "you can honestly cut that section", the owner, 2026-12-19; they stay
       in its record. A card about his own email keeps them, numbered, under "What I did".)

      <bold>Done</bold>                         (only after his tap approved a write and it was carried out)
      <one block per approved write carried out: what, to whom, on which channel, the files or records by name>

      <bold>I would reply</bold>                ("Reply sent" / "Draft saved" once it went out; none on a card about
      From: / To: / Cc: / Subject:               his own email unless he asked for a reply)

      Message:
      <the reply, whole>

      Note: <at most two lines about the draft, when they apply>

      buttons: every suggested write, named by the write, then Edit, then Skip. A reply always has its Send and
      Draft, unless one note says why not ("This mailbox allows no send from here", a blank to fill).

  One task per card (the owner, 2026-12-23, of a card that held a reply and a piece of work: "why does each message have
  two tasks? wouldn't it make more sense to have one suggested task per message?"). A card carries exactly one thing
  for him to approve, and its header names that one thing. An email that needs a reply and work gets two cards: the
  reply's ("I would reply", the whole reply, with its Send and Draft) and the work's (the same email, then what would
  be done under that write's own phrase, whole: task_card). There is no heading for a second write; a card with a
  second write, or with the old heading for one, fails the check. A card never says that preparing something failed:
  it shows only what would be done (the record and the log keep why).

  Every piece has a label ("Things should honestly be labelled. Bare text doesn't make a huge amount of sense."):
  words under "Message:", a note as "Note: ...", the lines of what a write does under "What:". The phrase over what the
  work would do is the write table's (gate/writekinds.py WOULD). Every other suggested task is laid out the same way
  by task_card below.
  No quoted block and no collapsible block anywhere on any card, no "📎" line and no text file, no identifier, and
  nothing on a card is cut: one too long for one message goes on over several, its buttons on the last (continued). The other kinds of card are registered with the rules every card keeps (a header, no
  quoted block, no text file, no identifier, one message, at least one button when it asks him something).
* `email_card` is the ONE builder of a card about an email: from structured data (who and when, the original email's
  fields, the response's fields, the steps, the notes, the writes) to the card's text and buttons. Nothing else lays
  one out (tests/test_card_spec.py fails when another function does).
* A card about an email is laid out from the request's suggestion record (gate/suggestionrecord.py): one record
  assembled by code from the run's structured pieces, every write in it a call held for the request.
* `validate` is the check: pure code that parses a rendered card and its buttons and files (and, from the request's
  record, whether an approved write was carried out) and returns every rule it breaks: each heading that applies
  missing, not bold, misspelt or out of order; a second task; no `Done` block when the record
  says an approved write was carried out; a Draft reply with neither Send nor Draft and no line saying why. Given the
  suggestion record, it also checks the card against it (RECORD_RULES) and the record against its own rules. `checked` is
  where it runs, at the one place cards go out (manager.send_to_approver, and the in-place
  re-layout askcard.rerender): a card that fails is never sent as it is; it is built again by the builder from the
  request's stored data and checked again; if that fails too, the failure is logged with the rules broken
  ("[cards] #<request>: card refused: <rules>") and he gets the held call itself said in plain words, with its own
  buttons (last_resort). He is never sent a card the check rejected, never nothing, never the check's own words
  (check_words), and never an approval he cannot approve (the owner, 2026-12-24).
"""
from __future__ import annotations

import functools
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# -- the labels ------------------------------------------------------------------------------------------------

from . import channels  # noqa: E402 - what differs by channel, defined once


def original_label(ch: Optional[channels.Channel]) -> str:
    """The heading of an original from this channel: "Original email", "Original message", "Original text"."""
    return "Original " + (ch or channels.CHAT).thing


ORIGINAL = original_label(channels.EMAIL)
ORIGINAL_MESSAGE = original_label(channels.FORM)  # a person's message from a source that is not a mailbox
ORIGINAL_LABELS = tuple(dict.fromkeys(original_label(c) for c in channels.CHANNELS.values()))
DRAFT = "Draft reply"                 # the name of a draft kept as an attachment (gate/originals.py), not a heading
SENT = "Reply sent"
SAVED = "Draft saved"
from .writekinds import WOULD  # noqa: E402 - the phrase per kind of write, defined once
REPLY_HEADING = WOULD["reply"]        # the reply he would send, on his yes: "I would reply"
RESPONSE_LABELS = (REPLY_HEADING, SENT, SAVED)
SETTLED_LABEL = {"sent": SENT, "saved": SAVED}
RESULT = "Result"                     # a result about an email: its words, under the reply
WHAT_I_DID = "What I did"             # the numbered steps of the work done
WHAT_I_WOULD_DO = "What I would do"   # an offer's steps: its work is not done yet
DONE = "Done"                         # an approved write, carried out (readycard.note_done); never before approval
ALSO = "I would also"                 # the heading of a second write, on cards before 2026-12-23: no card has one now
# Every piece of a card has a label (the owner, 2026-12-19: "Things should honestly be labelled. Bare text doesn't make
# a huge amount of sense."): the words of an email or a message under "Message:", a note as "Note: <text>", a file
# that goes with the card as "File: <name>", the lines of what a write does under "What:" (then "Detail:").
MESSAGE = "Message"
NOTE = "Note"
FILE = "File"
WHAT = "What"
DETAIL = "Detail"
WILL_DO = "Will do"                   # an agent's work at rest: a short list (gate/outline.py)
BRIEF = "Brief"                       # behind More: the whole brief the agent is given
RUNS = "Runs"                         # behind More: what the action runs, as Edit would change it
SHORT_LABELLED = 80                   # content this short, on one line, goes on its label's own line
SECTION_LABELS = ORIGINAL_LABELS + (WHAT_I_DID, WHAT_I_WOULD_DO, DONE) + RESPONSE_LABELS + (
    RESULT,) + tuple(WOULD.values())
ARROW = "→"
HEADERS = channels.EMAIL.original           # every header line is from the one table of channels (gate/channels.py)
# The lines every original on a card has, under either heading (the owner, 2026-12-19, of a card whose original read
# From and Date with nothing between: "Needs to be a 'To' under the from and above date."): who wrote it, and who or
# where it was sent to (an email's own To; a message from any other source, where it was sent: originals.sent_to).
ORIGINAL_MUST = channels.EMAIL.original_must
DRAFT_HEADERS = tuple(h for h in channels.EMAIL.draft if h != "Bcc")
OPEN_EMAIL = "Open the email"
COULD_NOT_SHOW = "Could not be shown: {what}"
NOTES_MAX = 2
SENDER_UNKNOWN = "The sender could not be confirmed."     # mailwork.SENDER_UNKNOWN, on the card
# What no card says: that something was not prepared (suggestionrecord.NOT_PREPARED, blockedwrites.NOT_PREPARED,
# readycard.COULD_NOT_PREPARE), or how the work was handed on.
NEVER_SAID = ("The work it asks for was not prepared", "One more change was not prepared", "Tried to prepare this first",
              "The work it asks for goes to an agent on Start")
EDIT, SKIP = "Edit", "Skip"
CLIP = "📎"

# The one-line notes that say why a card about an email carries no write (each starts its line). The check accepts a
# card with no write only when one of these is on it.
NO_WRITE_WHY = (
    "This mailbox allows no",              # replydraft.NOT_ALLOWED
    "Left blank:",                         # replydraft.BLANK_LINE
    "This reply cannot go out from here:",  # readycard.no_write_line
    "Nothing to send yet:",                # an offer that needs his words first
    "Could not be shown:",                 # a part that could not be read (its own line, not a note)
)
# Every note line a card about an email may carry under its steps (at most NOTES_MAX of them).
NOTE_STARTS = NO_WRITE_WHY + (
    "The records were not checked:",       # replydraft.NOT_CHECKED
    "Could not be verified:",              # replydraft.UNVERIFIED: the run's own reply, its check not passed
    "A newer message from",                # readycard.thread_change
    "You already replied in this thread",
    SENDER_UNKNOWN,                        # mailwork.SENDER_UNKNOWN: a write requested for an unconfirmed sender
    "Your change:",                        # his last edit of an offer (suggestions.edit): what he changed, at rest
)
YOUR_CHANGE = "Your change: {words}"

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
        {"name": "work", "required": "when its one write is not a reply (a card about his own email)",
         "labels": tuple(v for k, v in WOULD.items() if k != "reply"),
         "rule": "that write under its own phrase: the plain sentence of what the held call does; for a change, what "
                 "it changes from and to. Never beside a reply: that is a second task"},
        {"name": "response", "required": response, "label": REPLY_HEADING, "headers": DRAFT_HEADERS, "must": channels.EMAIL.draft_must,
         "rule": "the header lines right under the label (no Date), then one blank line, then the reply whole"},
        {"name": "result", "required": False, "label": RESULT, "rule": "a result about an email: its words, whole when "
         "they fit, else cut at a paragraph end with the rest in the messages under the card"},
        {"name": "notes", "required": False, "max": NOTES_MAX, "starts_any": NOTE_STARTS,
         "rule": "at most two plain lines about the draft"},
    )


_EMAIL_SECTIONS = sections_of()
_EVERY_CARD = ("header", "no quoted block", "no text file", "no identifier", "one message", "one task",
               "never what was not prepared")
_WRITES = ("sections", "no clip line", "writes or why", "its write shown", "Send and Draft for a reply")

# A suggested task about an email (an offer, work done first): its header is "Suggested task: " and the action, and
# its steps are not on the card at rest (the owner, 2026-12-19: "you can honestly cut that section"); they stay in its
# record. A card about his own email (he asked) keeps its steps.
_SUGGESTED_EMAIL = sections_of(WHAT_I_DID, steps=False)
SUGGESTED_EMAIL_KINDS = ("email offer", "email ready", "email draft")
_TASK_HEADER = ("Suggested task header", "no steps at rest")
SPECS: Dict[str, Dict[str, Any]] = {
    # An offer's actions must derive from its outgoing write and channel (writekinds.record_buttons).
    # No invented Draft or bare Save; a chat Send requires its exact words. Internal work runs first.
    "email offer": {"sections": _SUGGESTED_EMAIL, "response_label": REPLY_HEADING, "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + _TASK_HEADER + tuple(r for r in _WRITES if r != "its write shown")},
    "email ready": {"sections": _SUGGESTED_EMAIL, "response_label": REPLY_HEADING, "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + _TASK_HEADER + _WRITES},
    "email draft": {"sections": _SUGGESTED_EMAIL, "response_label": REPLY_HEADING, "buttons": "writes, Edit, Skip",
                    "rules": _EVERY_CARD + _TASK_HEADER + _WRITES},
    # A card about his own email (gate/mailwork.py owner_asked): what waits on his tap, a reply only when the run held
    # one (his email asked for it), and after an approved write, what was done. "email own result": a result for him
    # alone about his own email, nothing to approve.
    "email own": {"sections": sections_of(response=False), "response_label": REPLY_HEADING,
                  "buttons": "writes, Edit, Skip", "rules": _EVERY_CARD + _WRITES},
    "email own result": {"sections": sections_of(response=False), "response_label": REPLY_HEADING, "buttons": "none",
                       "rules": _EVERY_CARD + ("sections", "no clip line")},
    "email result": {"sections": _EMAIL_SECTIONS, "response_label": REPLY_HEADING, "buttons": "none",
                     "rules": _EVERY_CARD + ("sections", "no clip line")},
    "email settled": {"sections": sections_of(steps=False), "response_label": SENT, "buttons": "none",
                      "rules": _EVERY_CARD + ("sections", "no clip line")},
}
OWN_KINDS = ("email own", "email own result")
# The other kinds of card: the rules every card keeps. Their sections are specified in a later change.
OTHER_KINDS = {
    "suggestion": "at least one button", "offers": "at least one button", "ready": "at least one button",
    "fix": "at least one button", "question": "at least one button",
    "access": "at least one button", "start": "at least one button", "school": "at least one button",
    "result": "none", "notice": "none", "card": "none",
}
for _kind, _buttons in OTHER_KINDS.items():
    SPECS[_kind] = {"sections": (), "buttons": _buttons,
                    "rules": _EVERY_CARD + (("at least one button",) if _buttons != "none" else ())}
# Every other message to him, each a declared kind with the rules all of them keep (gate/ownergate.py).
from . import ownergate  # noqa: E402 - one table of the kinds of message, defined once

for _kind, _what in ownergate.KINDS.items():
    SPECS[_kind] = {"sections": ownergate.SECTIONS, "buttons": "at least one button" if _what.get("buttons") else "none",
                    "rules": _EVERY_CARD + ownergate.UNIVERSAL + (("at least one button",) if _what.get("buttons") else ())}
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

def labelled(label: str, text: str, where: str) -> str:
    """Content under its label: on the label's own line when it is short and one line, else on the lines under it."""
    text = str(text or "").strip()
    head = _bold(f"{label}:", where)
    if not text:
        return ""
    if "\n" not in text and _size(text) <= SHORT_LABELLED:
        return f"{head} {text}"
    return f"{head}\n{text}"


def note_line(text: str) -> str:
    """A note on a card: "Note: <text>"; a line saying what could not be shown keeps its own label."""
    t = str(text or "").strip()
    if not t or t.startswith(("Could not be shown:", NOTE + ":")):
        return t
    return f"{NOTE}: {t}"


def _unnote(line: str) -> str:
    s = str(line or "")
    stripped = s.strip()
    return stripped[len(NOTE) + 2:] if stripped.startswith(NOTE + ": ") else s


def write_lines(block: Sequence[str]) -> List[str]:
    """The lines of what a write does, each labelled: the first is What it does; a line that already
    names what it says ("Your title: Captain → Commodore") stays; any other is a Detail."""
    out: List[str] = []
    for i, x in enumerate(block):
        x = str(x or "").strip()
        if not x:
            continue
        if i == 0:
            out.append(f"{WHAT}: {x}")
        elif _LABELLED_RE.match(x):
            out.append(x)
        else:
            out.append(f"{DETAIL}: {x}")
    return out


def _unlabel_write(line: str) -> str:
    s = str(line or "").strip()
    for lb in (WHAT, DETAIL):
        if s.startswith(lb + ": "):
            return s[len(lb) + 2:]
    return s


_LABELLED_RE = re.compile(r"^[A-Z][\w'’ -]{0,40}:\s\S")
_LABEL_ALONE_RE = re.compile(r"^[A-Z][\w'’ -]{0,40}:$")

def _header_block(msg: Dict[str, Any], names: Sequence[str], where: str, guard: Callable[[str], str]) -> List[str]:
    from . import emailcard
    out = []
    draft = "Date" not in names
    values = dict(emailcard.header_lines(msg, draft=draft))
    if draft and channels.EMAIL.has_subject:
        values.setdefault("Subject", emailcard.NO_SUBJECT)      # an email always says its subject, or that it has none
    for name in names:
        if values.get(name):
            out.append(_bold(f"{name}:", where) + " " + guard(values[name]))
    return out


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
    * will_do: what the card's one write does (a list of lines, in a list), when it is not a reply (a card about his own
      email that holds no reply); nothing beside a response
    * response: the response as an email (emailcard.message fields, From the mailbox it goes out from); None on a
      card about his own email with no reply
    * notes: at most two one-line notes
    * writes: [{"label", "data"}] the card's one write as its buttons (a reply's Send and Draft, else the write's own)
    * settled: "" or "sent" / "saved" (the card after its write went out: the response's label says so)
    * result: a result about an email, its words under the reply

    Every value goes through the identifier guard (cardids.guard) before it is placed. Nothing is cut: a card too
    long for one message goes on over several (continued).

    `data` may be the suggestion record itself (gate/suggestionrecord.py): the card is then laid out from the record
    alone (suggestionrecord.card_data)."""
    from . import askcard, cardids, cardrules, ownertext, suggestionrecord
    if suggestionrecord.is_record(data):
        data = suggestionrecord.card_data(data)

    def guard(text: str) -> str:
        return cardids.guard(str(text or ""), req, where="email card") if req is not None else str(text or "")

    kind = str(data.get("kind") or "email ready")
    rid = int(data.get("rid") or 0)
    suggested = kind in SUGGESTED_EMAIL_KINDS or bool(data.get("suggested"))
    head = guard(ownertext.one_line(str(data.get("header") or ""))) or "Email"
    if suggested:
        # A suggested task: "Suggested task: " and the action (cardtemplates.task_header), never "... is ready".
        head = guard(task_header({"header": data.get("header"), "actions": data.get("actions") or [],
                                  "quiet": data.get("quiet")}, req))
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
    label = SETTLED_LABEL.get(str(data.get("settled") or ""), REPLY_HEADING)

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

    def write_block(title: str, block: Any) -> str:
        lines = write_lines([guard(ownertext.one_line(str(x))) for x in (
            block if isinstance(block, (list, tuple)) else [block]) if str(x or "").strip()])
        return "\n".join([_bold(title, where)] + lines) if lines else ""

    all_writes = [w for w in (data.get("writes") or []) if isinstance(w, dict) and w.get("label") and w.get("data")]
    # One task: the reply's own buttons when it has them, else the card's one write.
    writes = [w for w in all_writes if _reply_write(w)] if resp is not None and any(
        _reply_write(w) for w in all_writes) else all_writes
    will_blocks = [b for b in (data.get("will_do") or []) if b][:1] if resp is None else []

    top = [_bold(head, where)]
    if source:
        line = f"↩ {source}"
        top.append((ownertext.TRIGGER + _italic(line, where)) if where == "telegram" else line)
    # The steps of a suggested task stay in its record, never on the card at rest (the owner, 2026-12-19).
    numbered = "" if suggested else "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    steps_part = "\n".join([_bold(WHAT_I_WOULD_DO if kind == "email offer" else WHAT_I_DID, where), numbered]) \
        if numbered else ""
    done_part = blocks_part(DONE, data.get("done"))
    work_parts = [x for x in (write_block(phrase_of(str((writes or [{}])[0].get("kind") or ""), str(
        (writes or [{}])[0].get("label") or "")), b) for b in will_blocks) if x]
    middle = [x for x in (steps_part, done_part) if x] + work_parts
    tail = ["\n".join(_italic(note_line(n), where) for n in notes)] if notes else []

    # Every part whole: a card too long for one message goes on over several (continued), nothing on it is cut.
    def response_part() -> str:
        if resp is None:
            return ""
        heads = _header_block(resp, DRAFT_HEADERS, where, guard)
        body = guard(_body_of(resp, draft=True))
        return "\n".join([_bold(label, where)] + heads) + "\n\n" + labelled(MESSAGE, body or "(no text)", where)

    def one_email(msg: Dict[str, Any]) -> str:
        heads = _header_block(msg, HEADERS, where, guard)
        body = guard(_body_of(msg, draft=False))
        return "\n".join(heads) + "\n\n" + labelled(MESSAGE, body or "(no text)", where)

    heading = ORIGINAL_MESSAGE if data.get("original_label") == ORIGINAL_MESSAGE else ORIGINAL

    def original_part() -> str:
        if orig is None:
            return ""
        whole = _bold(heading, where) + "\n" + "\n\n".join(one_email(m) for m in [orig] + earlier)
        return whole + ("\n\n" + _bold("Link:", where) + " " + link(url, OPEN_EMAIL, where)
                        if url and _size(whole) > LONG_ORIGINAL else "")

    result = guard(str(data.get("result") or "").strip())
    if result:
        result = ownergate.result_list(result) or result
        result = result if where == "telegram" else ownergate.plain_form(result)
    result_part = _bold(RESULT, where) + "\n" + result if result else ""
    reply = response_part()
    quote = original_part()
    missing = []
    if orig is not None and str(data.get("partial") or "").strip():
        missing.append(ownertext.one_line(str(data["partial"])))
    if orig is None:
        missing.append("the " + heading.lower() + (f" ({ownertext.one_line(str(data['missing']))})"
                                                          if data.get("missing") else ""))
    if resp is None and not own:
        missing.append("the draft reply")
    if missing and not any(n.startswith("Could not be shown:") for n in notes):
        # What could not be shown is its own line, beside the notes about the draft (it is not one of them).
        tail_notes = notes + [COULD_NOT_SHOW.format(what=" and ".join(missing))]
        tail = ["\n".join(_italic(note_line(n), where) for n in tail_notes)]
    blocks = [x for x in (steps_part, done_part) if x] + [reply] + work_parts
    text = "\n\n".join(p for p in top + [quote] + blocks + [result_part] + tail if p)
    if where != "telegram":
        return text, None
    row = [{"text": guard(str(w["label"])), "callback_data": str(w["data"])} for w in writes]
    if kind not in ("email settled", "email result", "email own result"):
        row.append({"text": EDIT, "callback_data": f"ask:{rid}:edit"})
        row.append({"text": SKIP, "callback_data": f"ask:{rid}:no"})
    buttons = _tg().fit_rows([row]) if row else None
    return text, buttons


# -- every suggested task: one layout ----------------------------------------------------------------------------
#
# The owner, 2026-12-19, shown the card above for an email it had answered first: "So I think this is perfect. I want
# this to be a 'generic' format for things that aren't just emails though. The top is in bold the action (my one
# gripe is I'd like for this to say 'Suggested task: {do X action}') each time. Then the stimulus, the original email,
# the action, etc etc etc." Then, of the template: the original's header lines "should be its own header lines as
# opposed to a hard From / To / Date / Subject", and of the steps: "I don't care to figure out the exact steps of
# [the assistant's] read, you can honestly cut that section. The rest is fine." So every suggested task (work nobody
# asked for: the arrive decision's offers, the suggestion sweep's, a goal's, and work done first on an arriving item)
# is laid out by task_card from its record, in this order (task_sections), and checked by the same validate:
#
#     <bold>Suggested task: <the action, in the imperative></bold>       (cardtemplates.task_header)
#     ↩ <who> · <where> · <when>                    (what set it off; a goal says what it is)
#
#     <bold>Original <thing></bold>                  (ORIGINALS: the thing's own header lines, by what it is)
#     <its header lines>
#
#     <its own words, whole; a long one then has its link>
#
#     <bold><what the work produced></bold>          (PRODUCTS: Draft message, Change, Event, Finished work, Draft <it>)
#     <its own header lines>
#
#     <the work product, whole>
#
#     <bold><what the write would do></bold>         (WOULD: instead of a product, a write that is only a change:
#     What: <the held write in plain words>           the held call in plain words)
#
#     <at most two plain lines>
#
#     buttons: the writes by name, Edit, Skip, More (More unfolds the steps and what the action runs)
#
# The steps stay in the record (its plan) and behind More; they are never on the card at rest. A card about an email
# is the same layout with its own order kept (email_card above: the reply he called perfect).

TASK_KINDS = ("suggestion", "ready", "fix", "school")
# A held write that waits for his yes, whoever asked for the work. The owner, 2026-12-24: "for the approvals use the same
# format as for suggested, but obv the header would be differen.t" and "i would also like an edit button fro approvals."
# So it is one more kind of the same card: laid out by task_card from its record (gate/approvalcard.py), the same sections
# in the same order under the same rules, its header opened by APPROVAL_NEEDED. Its buttons at rest: the write by its own
# name (an email's Send and Draft), Edit when its call has content to change (gate/heldedit.py), Skip, and More when the
# opened card shows more (the conversation it came from, a whole script, Always allow).
HELD = "held"
CARD_TASK_KINDS = TASK_KINDS + (HELD,)
OFFERS = "offers"                  # several suggested tasks on one card, before 2026-12-23: read, never made or sent now
ORIGINAL_OPENING = "Original "
# The kinds of original, each with its own header lines in their fixed order and the ones it must have. One table:
# the builder places only these lines (each with a value the record carries) and the check holds a card to them.
ORIGINALS: Dict[str, Dict[str, Any]] = {
    # What people write is laid out as its channel is (gate/channels.py). A chat has no header lines: each message is one
    # line, who wrote it and when, then their words; its heading is its own channel's ("Original text").
    "email": {"thing": channels.EMAIL.thing, "headers": channels.EMAIL.original, "must": channels.EMAIL.original_must,
              "words": "Message"},
    "form": {"thing": channels.FORM.thing, "headers": channels.FORM.original, "must": channels.FORM.original_must,
             "words": "Message"},
    "chat": {"thing": channels.CHAT.thing, "headers": (), "must": (), "words": "", "talk": True},
    "meeting note": {"thing": "meeting note", "headers": ("Meeting", "With", "Date"), "must": ("Meeting",),
                     "words": "Note"},
    "assignment": {"thing": "assignment", "headers": ("Course", "Assignment", "Due"), "must": ("Assignment",),
                   "words": "Instructions"},
    "pull request": {"thing": "pull request", "headers": ("Repository", "Pull request", "By", "Date"),
                     "must": ("Pull request",), "words": "Description"},
    # A calendar's invite email is the event it invites to, never the calendar's own email around it.
    "invite": {"thing": "invite", "headers": ("Event", "When", "Join", "Organizer", "Guests", "Note"),
               "must": ("Event",), "words": "Description"},
    "event": {"thing": "event", "headers": ("Event", "When", "Where", "With"), "must": ("Event",),
              "words": "Description"},
    "alert": {"thing": "alert", "headers": ("System", "What failed", "When"), "must": ("System", "What failed"),
              "words": "Description"},
    "task": {"thing": "task", "headers": ("System", "Task", "From", "Due"), "must": ("System", "Task"),
             "words": "Description"},
    "deadline": {"thing": "deadline", "headers": ("What", "Due"), "must": ("What", "Due"), "words": "Description"},
    "item": {"thing": "item", "headers": ("Source", "From", "Date"), "must": ("Source",), "words": "Description"},
}
# The original's words are not required for these (an alert or an event may be only its header lines).
WORDS_OPTIONAL = ("event", "invite", "alert", "deadline", "task")
# What the work produced, headed by what the assistant would do with it on his yes (writekinds.WOULD): its header
# lines, which it must have, the label its content goes under ("" when each content line is its own labelled line:
# a change's "Title: Captain → Commodore", a file's "File: <name>"), and whether content is required.
PRODUCTS: Dict[str, Dict[str, Any]] = {
    WOULD["reply"]: {"headers": ("From", "To", "Cc", "Bcc", "Subject"), "must": ("To",), "words": MESSAGE,
                     "body": True},
    WOULD["message"]: {"headers": ("From", "To", "Cc", "Bcc", "In", "On", "Subject"), "must": ("To",),
                       "words": MESSAGE, "body": True},
    WOULD["post"]: {"headers": ("To", "On", "Subject"), "must": ("To",), "words": MESSAGE, "body": True},
    WOULD["submit"]: {"headers": ("Course", "Assignment", "Due", "On"), "must": ("On",), "words": "", "body": True},
    WOULD["merge"]: {"headers": ("Repository", "Branch", "Pull request", "Title", "Method"), "must": ("Repository",),
                     "words": "Summary", "body": False},
    # An agent's work: a short list at rest, its whole brief behind More (rested).
    WOULD["start"]: {"headers": ("Repository", "Model"), "must": (), "words": WILL_DO, "body": True},
    WOULD["save"]: {"headers": ("From", "To", "Cc", "Bcc", "On", "Subject"), "must": (), "words": "", "body": True},
    WOULD["share"]: {"headers": ("To", "On"), "must": (), "words": "", "body": True},
    WOULD["create"]: {"headers": ("Event", "When", "Where", "Guests", "Meet", "On"), "must": ("Event",),
                      "words": "Description", "body": False},
    WOULD["change"]: {"headers": ("Record", "On"), "must": (), "words": "", "body": True},
}
# Long free text that is not a message someone will receive (an agent's brief, a task's description, a plan) is never on a
# card at rest (the owner, 2026-12-24: "this is too much text slop"): it is shown as a short list under its label, and is
# whole behind More. The words that go out (a reply, a message, a post, a submission, a file or text saved or shared, an
# event's description) stay whole at rest: the blocks they are in, and the labels they stand under in any other block.
SENT_BLOCKS = tuple(WOULD[k] for k in ("reply", "message", "post", "submit", "save", "share"))
SENT_LABELS = (MESSAGE, "Text", "Body", "Content", "Comment", "Answers", "Draft", "Document", "Caption", "Subject", FILE)
LONG_TEXT = 40                         # words of one unbroken paragraph
SHORT_LINE = 14                        # words a line of the short list may take on the card (outline.WORDS_MAX as written)
TASK_NOTE_STARTS = NOTE_STARTS + ("Nothing to send yet", "Could not be shown:")
WORK_PHRASES = tuple(v for k, v in WOULD.items() if k != "reply")
STEPS_LABELS = (WHAT_I_DID, WHAT_I_WOULD_DO)

from .cardrules import APPROVAL_NEEDED, SUGGESTED_TASK as SUGGESTED_TASK_OPENING  # noqa: E402 - defined once


def opening_for(kind: str) -> str:
    """The fixed opening of the header of this kind of card: an approval's, else a suggested task's."""
    return APPROVAL_NEEDED if str(kind or "") == HELD else SUGGESTED_TASK_OPENING


def task_sections(opening: str = SUGGESTED_TASK_OPENING) -> tuple:
    """The sections of a suggested task's card at rest, in order (no steps: they are behind More); an approval's are
    the same under its own `opening`."""
    return (
        {"name": "header", "required": True, "starts": opening,
         "rule": f"the first line, bold: {opening!r} and the action, in the imperative"},
        {"name": "source", "required": True, "starts": "↩ ", "rule": "who · where · when: what set it off"},
        {"name": "original", "required": "when it rests on something that came in", "label_starts": ORIGINAL_OPENING,
         "kinds": ORIGINALS,
         "rule": "the label, the thing's own header lines (ORIGINALS), one blank line, then its own words"},
        {"name": "product", "required": "when the work produced something", "labels": tuple(PRODUCTS),
         "rule": "headed by what I would do with it (writekinds.WOULD), its header lines, its content under its label; "
                 "an agent's brief, or other long text nobody will receive, as a short list, whole behind More (rested)"},
        {"name": "change", "required": "when its one write produced nothing to show (a change)", "labels": WORK_PHRASES,
         "rule": "the held write in plain words under its own phrase; for a change, from what to what"},
        {"name": "notes", "required": False, "max": NOTES_MAX, "rule": "at most two plain lines"},
    )


_TASK_RULES = _EVERY_CARD + ("task sections", "no steps at rest", "at least one button", "Edit and Skip",
                             "a write or why", "no long work at rest")
for _kind in TASK_KINDS:
    SPECS[_kind] = {"sections": task_sections(), "buttons": "writes, Edit, Skip, More", "rules": _TASK_RULES}
SPECS[HELD] = {"sections": task_sections(APPROVAL_NEEDED), "buttons": "writes, Edit, Skip, More", "rules": _TASK_RULES}
SPECS[OFFERS] = {"sections": task_sections(), "repeats": True, "buttons": "one per offer, Skip",
                 "rules": _EVERY_CARD + ("task sections", "no steps at rest", "at least one button")}


def is_task_kind(kind: str) -> bool:
    return str(kind or "") in CARD_TASK_KINDS + (OFFERS,)


# -- the original of a suggested task, by what it is ------------------------------------------------------------

def original_kind(source: str, item: Optional[Dict[str, Any]] = None, att: Optional[Dict[str, Any]] = None,
                  thing: str = "") -> str:
    """Which kind of original (ORIGINALS) an arriving item is: from what code read of it (gate/originals.py) and the
    registry's own word for its source (gate/feedspecs.py), never from its words."""
    from . import feedspecs, prepare
    att = att or {}
    of = str(att.get("of") or "")
    source = str(source or "")
    if of == "email" or source in prepare.MAIL_SOURCES:
        return "email"
    if of == "chat" or source in prepare.CHAT_SOURCES:
        return "chat"
    if of == "note":
        return "meeting note"
    if of == "assignment":
        return "assignment"
    spec = feedspecs.by_name().get(source)
    if isinstance(att.get("email"), dict) or (spec is not None and spec.name_f):
        return "form"
    if spec is not None:
        if spec.meeting_notes or spec.group == "Meetings":
            return "meeting note"
        if spec.group == "School":
            return "assignment"
        if spec.group == "Calendar" or source == "calendar":
            return "event"
        if spec.group == "Code" and "pull" in spec.tool:
            return "pull request"
        if spec.icon == "system" or spec.group in ("Deploys", "Compute"):
            return "alert"
        if spec.icon == "chat":
            return "chat"
        if spec.icon in ("tasks", "files"):
            return "task"
    if source == "calendar":
        return "event"
    if thing == "due":
        return "deadline"
    return "item"


def _system_of(source: str) -> str:
    from . import readycard
    return readycard.system_label(source) if source else ""


def original_of(source: str, item: Optional[Dict[str, Any]] = None, att: Optional[Dict[str, Any]] = None,
                fact: Optional[Dict[str, Any]] = None, *, thing: str = "", link_: str = "") -> Optional[Dict[str, Any]]:
    """The original of a suggested task as its card shows it: {"kind", "lines": [(name, value)] its own header lines
    (ORIGINALS, only those with a value), "body": its own words, "link"}, from what code read of it (`att`), the
    item and the facts the decision was given (`fact`). None when there are no words of it at all."""
    from . import askcard, emailcard, mailquote, originals
    item, att, fact = dict(item or {}), dict(att or {}), dict(fact or {})
    kind = original_kind(source, item, att, thing)
    msg = att.get("email") if isinstance(att.get("email"), dict) else None
    text = originals.text_of(att) if att and not att.get("missing") else ""
    body = ""
    if msg is not None:
        body = emailcard.body_text(msg.get("body"), newest_only=True)[0] or str(msg.get("body") or "")
    elif text.strip():
        body = text
        if kind in ("meeting note", "assignment") and "\n\n" in text:
            body = text.split("\n\n", 1)[1]      # its own header lines are the lines above (originals.note_original)
    if not body.strip() and not att.get("labelled"):
        body = str(fact.get("says") or "")
    if not body.strip() and kind not in ("event", "alert", "deadline") and not att.get("labelled"):
        return None
    who = " ".join(str(fact.get("from") or item.get("from") or "").split())
    when = str(fact.get("when") or item.get("when") or "")
    title = " ".join(str(item.get("title") or fact.get("subject") or "").split())
    labelled_item = bool(att.get("labelled"))
    if labelled_item:
        # Code already chose what of this item is real (originals.item_original): its sender, and words of its own.
        who = str(att.get("sender") or "")
        body = str(att.get("note") or "") or ("" if kind == "task" else title)
    system = _system_of(source)
    v: Dict[str, str] = {}
    facts = mailquote.invite_lines(emailcard.body_text(msg.get("body"), newest_only=False)[0]) if kind == "email" and msg is not None else []
    if facts:
        kind, body = "invite", ""
        v = {"Event": mailquote.invite_title(msg.get("subject") or title), **dict(facts)}
    elif kind == "email" and msg is not None:
        v = {n: val for n, val in emailcard.header_lines(msg)}
        if not v.get("Date") and when:
            v["Date"] = emailcard.date_line(when)
    elif kind in ("email", "form"):
        addr = str(fact.get("from_address") or item.get("from_address") or "")
        sender = emailcard.people((msg or {}).get("from") or []) if msg else ""
        v = {"From": sender or (f"{who} <{addr}>" if who and addr and "@" not in who else who or addr),
             "To": emailcard.people((msg or {}).get("to") or []) if msg else "",
             "Date": emailcard.date_line((msg or {}).get("date") or when),
             "Subject": " ".join(str((msg or {}).get("subject") or fact.get("subject") or "").split())}
        if not v["To"]:
            # Who or where it was sent: originals.sent_to (the item's own place, the form's name, his account).
            v["To"] = originals.sent_to(source, item) or str(fact.get("mailbox") or "") or system
    elif kind == "chat":
        ch = channels.of(source, item, fact)
        said = att.get("messages") or channels.kept_talk(body, who, when)
        return chat_original(ch, said, link_=link_)
    elif kind == "meeting note":
        people = fact.get("attendees") or item.get("attendees") or []
        v = {"Meeting": title, "With": ", ".join(str(x) for x in people if str(x).strip()),
             "Date": askcard.short_when(when)}
    elif kind == "assignment":
        v = {"Course": " ".join(str(item.get("course_name") or item.get("detail") or "").split()),
             "Assignment": " ".join(str(item.get("title") or item.get("name") or fact.get("subject") or "").split()),
             "Due": askcard.when_text(item.get("due_date") or item.get("due_at") or fact.get("deadline") or "")}
    elif kind == "pull request":
        v = {"Repository": " ".join(str(item.get("repo") or item.get("repository") or item.get("detail") or "").split()),
             "Pull request": title, "By": who, "Date": askcard.short_when(when)}
    elif kind == "event":
        people = item.get("attendees") or fact.get("attendees") or []
        v = {"Event": title, "When": askcard.when_text(item.get("start") or when) or askcard.short_when(when),
             "Where": " ".join(str(item.get("location") or "").split()),
             "With": ", ".join(str(x) for x in people if str(x).strip()) or who}
    elif kind == "alert":
        from . import cardids
        state = " ".join(str(y) for y in cardids.item_kind(item) if y)
        what = " · ".join(x for x in (title, state) if x)
        v = {"System": system, "What failed": what or title, "When": askcard.short_when(when)}
    elif kind == "task":
        v = {"System": system, "Task": title, "From": who,
             "Due": askcard.when_text(item.get("due") or item.get("due_date") or fact.get("deadline") or "")}
    elif kind == "deadline":
        v = {"What": title or " ".join(str(fact.get("asked") or "").split()),
             "Due": " ".join(str(fact.get("deadline") or "").split()) or askcard.short_when(when)}
    else:
        v = {"Source": system, "From": who, "Date": askcard.short_when(when)}
    lines = [(n, " ".join(str(v.get(n) or "").split())) for n in ORIGINALS[kind]["headers"]
             if " ".join(str(v.get(n) or "").split())]
    return {"kind": kind, "lines": lines, "body": str(body or "").strip(), "link": str(link_ or "")}


def chat_original(ch: Optional[channels.Channel], messages: Sequence[Dict[str, Any]], *, link_: str = ""
                  ) -> Optional[Dict[str, Any]]:
    """The original of something said in a chat, as its card shows it: each message ({sender, when, text}, `when` a
    moment or already in words) as one line, who, when and their words. None when nothing was said."""
    said = channels.talk(messages)
    if not said:
        return None
    return {"kind": "chat", "channel": (ch or channels.CHAT).key, "lines": [], "talk": said,
            "body": "\n".join(t for _w, _a, t in said), "link": str(link_ or "")}


def original_block(orig: Optional[Dict[str, Any]], where: str = "telegram") -> str:
    """An original (original_of) as the block every card shows: its heading, its own header lines, then its words
    under their label; what was said in a chat as one labelled line a message. "" when there is none."""
    from . import cardrules, ownertext
    if not isinstance(orig, dict):
        return ""

    def one(text: Any) -> str:
        return ownertext.one_line(cardrules.plain_value(text))
    spec = ORIGINALS.get(str(orig.get("kind") or "item")) or ORIGINALS["item"]
    if spec.get("talk"):
        said = [_bold(f"{one(', '.join(x for x in (who, when) if x))}:", where) + " " + str(text or "")
                for who, when, text in orig.get("talk") or []]
        return "\n".join([_bold(original_heading(orig), where)] + said) if said else ""
    body = str(orig.get("body") or "").strip()
    head_lines = [_bold(f"{n}:", where) + " " + one(v) for n, v in orig.get("lines") or [] if str(v or "").strip()]
    words = labelled(spec["words"], body, where)
    if not head_lines and not words:
        return ""
    return "\n".join([_bold(ORIGINAL_OPENING + spec["thing"], where)] + head_lines) + ("\n\n" + words if words else "")


def _too_long(line: Any) -> str:
    """The label of a labelled line whose text is long free text that nobody receives, else ""."""
    label, _, words = str(line or "").partition(": ")
    return label if label not in SENT_LABELS and len(words.split()) > LONG_TEXT else ""


def rested(data: Dict[str, Any]) -> Dict[str, Any]:
    """A task card's data with its long work as it is at rest: an agent's brief becomes the product's "short" (the lines
    shown under Will do), any other long text that nobody receives a (label, lines) item in its place, and each whole text
    goes first in `behind`, what More opens. The same data comes back when there is nothing long (and when given twice)."""
    from . import cardrules, outline, ownertext
    prod = data.get("product") if isinstance(data.get("product"), dict) else None
    behind: List[Tuple[str, str]] = []
    if prod is None:
        block = next(iter(data.get("will_do") or []), None)
        said = [ownertext.one_line(cardrules.plain_value(x)) for x in (
            block if isinstance(block, (list, tuple)) else [block]) if str(x or "").strip()]
        if not any(_too_long(x) for x in write_lines(said)):
            return data
        w = next((w for w in data.get("writes") or [] if isinstance(w, dict) and not w.get("own")), {})
        prod = {"heading": phrase_of(str(w.get("kind") or ""), str(w.get("label") or "")), "items": write_lines(said)}
    heading, body = str(prod.get("heading") or ""), str(prod.get("body") or "").strip()
    if heading in SENT_BLOCKS:
        return data
    new = dict(prod)
    if heading == WOULD["start"]:
        if body:
            new.update(body="", short=outline.shown(prod.get("outline"), body))
            behind.append((BRIEF, body))
    elif heading != WOULD["create"] and any(len(p.split()) > LONG_TEXT for p in body.split("\n")):
        label = str((PRODUCTS.get(heading) or {}).get("words") or DETAIL)
        new.update(body="", short=_short_lines(body))
        behind.append((f"Whole {label.lower()}", body))
    items: List[Any] = []
    for x in prod.get("items") or []:
        label = _too_long(x) if isinstance(x, str) else ""
        if label:
            words = x[len(label) + 2:]
            behind.append((f"Whole {label.lower()}" if label not in (WHAT, DETAIL) else "Whole text", words))
            x = (label, _short_lines(words))
        items.append(x)
    if not behind:
        return data
    return {**data, "product": {**new, "items": items}, "will_do": [], "behind": behind + list(data.get("behind") or [])}


def _short_lines(text: str) -> List[str]:
    from . import outline
    return outline.split(text, work=False, most=SHORT_LINE) or [f"{len(text.split())} words"]


def task_card(data: Dict[str, Any], where: str = "telegram", *, req: Any = None
              ) -> Tuple[str, Optional[list], str]:
    """THE card of a suggested task, from its record, as task_sections says: (its text on `where`, its buttons on
    Telegram else None, the card opened by More or ""). `data`:

    * kind: one of TASK_KINDS; rid: the request the card asks about
    * actions: the candidates for the action it names, best first (the record's title, then what else names it): the
      header is cardtemplates.task_header of them
    * source: who · where · when, or what set it off (no ↩)
    * rests_on: it rests on something that came in (its original is then required); missing: why it could not be read
    * original: original_of's {"kind", "lines", "body", "link"} or None
    * done: its work is done; steps: the record's plan (behind More, never on the card at rest)
    * product: {"heading": PRODUCTS or "Draft <it>", "lines": [[name, value]], "body": the work, whole, "items":
      labelled lines, "words" and "text": a value of several lines and its label, "link": the pull request's} or None
    * will_do: what its one write does (a list of lines, in a list), when there is no product to show
      Long work in either is a short list at rest and whole behind More (rested); an agent's product carries the run's own
      "outline" (gate/outline.py).
    * notes: at most two plain lines
    * writes: [{"label", "data", "own"}] every write, in order
    * edit: Edit is offered (default True); more: what the action runs (More unfolds it under the steps)
    * settled: an approval whose write was already made (a draft saved the moment it was held): its header is the
      action alone. behind: what only the opened card of an approval shows, [(label, text)] (the conversation it came
      from, why its goal needs it, a whole script)

    Every value goes through the identifier guard (cardids.guard) before it is placed."""
    from . import askcard, cardids, cardtemplates
    data = rested(data)
    text, full = _task_text(data, where, req=req)
    rid = int(data.get("rid") or 0)
    if where != "telegram":
        return text, None, ""

    def guard(value: str) -> str:
        return cardids.guard(str(value or ""), req, where="task card") if req is not None else str(value or "")
    writes = [w for w in (data.get("writes") or []) if isinstance(w, dict) and w.get("label") and w.get("data")]
    row = [{"text": guard(str(w["label"])), "callback_data": str(w["data"])} for w in writes]
    if data.get("edit", True):
        row.append({"text": EDIT, "callback_data": f"ask:{rid}:edit"})
    row.append({"text": SKIP, "callback_data": f"ask:{rid}:no"})
    if full and full != text:
        row.append({"text": cardtemplates.MORE, "callback_data": f"ask:{rid}:more"})
    else:
        full = ""
    return text, _tg().fit_rows([row]), full


def task_header(data: Dict[str, Any], req: Any = None) -> str:
    from . import cardtemplates
    actions = [a for a in (data.get("actions") or []) if str(a or "").strip()]
    head = str(data.get("header") or "")
    if head:
        # A header already made as a suggested task's goes first; any other is the last thing to name it by.
        actions = [head] + actions if head.startswith(SUGGESTED_TASK_OPENING) else actions + [head]
    from . import cardrules
    if str(data.get("kind") or "") == HELD:
        made = cardtemplates.task_header(*actions, req=req, log=not bool(data.get("quiet")), kind="approval")
        return cardrules.task_action(made) if data.get("settled") else made
    made = cardtemplates.task_header(*actions, req=req, log=not bool(data.get("quiet")))
    replaced = cardrules._REPLACES_RE.search(head)
    # A card that replaces the earlier card about the same matter says so after its action (readycard.replaced_header).
    return made + replaced.group(0) if replaced and not cardrules._REPLACES_RE.search(made) else made


def _task_text(data: Dict[str, Any], where: str, *, req: Any = None) -> Tuple[str, str]:
    """(the text of one suggested task at rest, the same opened by More (the steps and what the action runs) or "")."""
    from . import askcard, cardids, cardrules, emailcard, outline, ownertext
    data = rested(data)
    call = data.get("call") if isinstance(data.get("call"), dict) else {}

    def guard(text: Any) -> str:
        # Every identifier named by what the held call says it is (cardids.guard), else counted.
        return cardids.guard(str(text or ""), req, tool=str(call.get("tool") or ""), args=call.get("args"),
                             where="task card") if req is not None else str(text or "")

    def one(text: Any) -> str:
        return guard(ownertext.one_line(cardrules.plain_value(text)))
    head = guard(task_header(data, req))
    source = one(data.get("source"))
    top = [_bold(head, where)]
    if source:
        line = f"↩ {source}"
        top.append((ownertext.TRIGGER + _italic(line, where)) if where == "telegram" else line)
    blocks = []
    for block in ([] if isinstance(data.get("product"), dict) else (data.get("will_do") or [])[:1]):
        lines = [one(x) for x in (block if isinstance(block, (list, tuple)) else [block]) if str(x or "").strip()]
        if lines:
            blocks.append("\n".join(write_lines(lines)))
    # A card's one write with nothing made to show (a change): what it does, under its own phrase.
    waiting = next((w for w in data.get("writes") or [] if isinstance(w, dict) and not w.get("own")), {})
    will_part = "".join(_bold(phrase_of(str(waiting.get("kind") or ""), str(waiting.get("label") or "")), where) +
                        "\n\n" + b for b in blocks)
    notes: List[str] = []
    for n in data.get("notes") or []:
        line = one(_unnote(n))
        if line and line not in notes:
            notes.append(line)
    # What could not be shown and that the sender could not be confirmed are never one of the two.
    apart = [n for n in notes if n == SENDER_UNKNOWN or n.startswith("Could not be shown:")]
    notes = [n for n in notes if n not in apart][:NOTES_MAX] + apart
    orig = data.get("original") if isinstance(data.get("original"), dict) else None
    if data.get("rests_on") and orig is None and not any(n.startswith("Could not be shown:") for n in notes):
        why = ownertext.one_line(str(data.get("missing") or "it could not be read"))
        notes.append(COULD_NOT_SHOW.format(what=f"the original ({why})"))

    def lines_of(pairs: Sequence[Sequence[str]]) -> List[str]:
        return [_bold(f"{n}:", where) + " " + one(v) for n, v in pairs if str(v or "").strip()]

    def original_part() -> str:
        if orig is None:
            return ""
        spec = ORIGINALS.get(str(orig.get("kind") or "item")) or ORIGINALS["item"]
        if spec.get("talk"):
            said = [_bold(f"{one(', '.join(x for x in (who, when) if x))}:", where) + " " + guard(text)
                    for who, when, text in orig.get("talk") or []]
            url = str(orig.get("link") or "")
            return "\n".join([_bold(original_heading(orig), where)] + said) + (
                "\n" + _bold("Link:", where) + " " + link(url, "Open the message", where)
                if url and _size("".join(said)) > LONG_ORIGINAL else "")
        body = guard(str(orig.get("body") or "").strip())
        url = str(orig.get("link") or "")
        more = link(url, f"Open the {spec['thing']}", where) if url and _size(body) > LONG_ORIGINAL else ""
        head_lines = lines_of(orig.get("lines") or [])
        words = labelled(spec["words"], body, where)
        return "\n".join([_bold(ORIGINAL_OPENING + spec["thing"], where)] + head_lines) + (
            "\n\n" + words if words else "") + ("\n" + _bold("Link:", where) + " " + more if more else "")

    prod = data.get("product") if isinstance(data.get("product"), dict) else None

    def product_part() -> str:
        if prod is None:
            return ""
        heading = ownertext.one_line(str(prod.get("heading") or WOULD["change"]), 40)
        spec = PRODUCTS.get(heading) or PRODUCTS[WOULD["change"]]
        body = guard(str(prod.get("body") or "").strip())
        def listed(label: str, lines: Sequence[str]) -> str:
            return "\n".join([_bold(f"{label}:", where)] + [outline.BULLET + one(x) for x in lines])
        items = [one(x) if isinstance(x, str) else listed(*x) for x in prod.get("items") or [] if x and str(x).strip()]
        if str(data.get("kind") or "") == HELD:
            items = [re.sub(r"^([A-Z][\w'’ -]{0,40}:)(?=\s)", lambda m: _bold(m.group(1), where), x) for x in items]
        # A value of several lines under a label of its own (a draft's words, the answers of a quiz).
        whole = guard(str(prod.get("text") or "").strip())
        short = [listed(spec["words"] or DETAIL, prod["short"])] if prod.get("short") else []
        content = "\n".join(short + ([labelled(spec["words"], body, where)] if spec["words"] and body else []) + items + (
            [labelled(str(prod.get("words") or DETAIL), whole, where)] if whole else []))
        pairs = [(n, v) for n, v in prod.get("lines") or [] if str(v or "").strip()]
        named = [n for n, _v in pairs]
        dch = _draft_channel(heading, [f"{n}: {v}" for n, v in pairs], prod)
        if dch is not None and "Subject" in dch.draft_must and "Subject" not in named:
            pairs.append(("Subject", emailcard.NO_SUBJECT))     # an email always says its subject, or that it has none
        heads = lines_of(pairs)
        if prod.get("link"):
            # A pull request by its number, which opens it.
            heads = [_bold("Pull request:", where) + " " + link(str(prod["link"]), "Number " + one(v), where)
                     if n == "Pull request" else h for (n, v), h in zip(
                         [(n, v) for n, v in prod.get("lines") or [] if str(v or "").strip()], heads)]
        part = "\n".join([_bold(heading, where)] + heads)
        return part + ("\n\n" + content if content else "")

    files = [one(f) for f in data.get("files") or [] if str(f or "").strip()]
    tail = (["\n".join(_bold(f"{FILE}:", where) + " " + f for f in files)] if files else []) + (
        ["\n".join(_italic(note_line(n), where) for n in notes)] if notes else [])
    quote, product = original_part(), product_part()
    text = "\n\n".join(p for p in top + [quote, product, will_part] + tail if p)
    # Behind More, where More unfolds what the action runs (an offer): its steps (kept in the record, never at rest)
    # and what the action runs. A card with no More keeps its steps in its record alone.
    steps = [one(s) for s in (data.get("steps") or []) if str(s or "").strip()] if str(
        data.get("more") or "").strip() else []
    label = WHAT_I_DID if data.get("done") else WHAT_I_WOULD_DO
    whole = [p for p in (labelled(name, guard(words), where) for name, words in data.get("behind") or []) if p]
    if whole and where != "telegram" and not steps:
        text = "\n\n".join([text] + whole)          # a channel with no More: what it would open follows the card
        return text, ""
    more = [p for p in (
        "\n".join([_bold(label, where)] + [f"{i}. {s}" for i, s in enumerate(steps, 1)]) if steps else "",
        labelled(RUNS, one(data["more"]), where) if str(data.get("more") or "").strip() else "",
        *whole) if p]
    full = (text + "\n\n" + "\n\n".join(more)) if more else ""
    return text, full


def offers_card(datas: Sequence[Dict[str, Any]], rid: int, where: str = "telegram", *, req: Any = None,
                rows: Optional[list] = None) -> Tuple[str, Optional[list], str]:
    """Several suggested tasks that came up together, on one card: each laid out by the same builder (_task_text),
    one after the other, its own header first; then `rows` (one button per task), Skip, and More (each task's
    steps)."""
    from . import askcard, cardtemplates
    datas = [d for d in datas if isinstance(d, dict)]
    laid = [_task_text(d, where, req=req) for d in datas]
    text = "\n\n".join(t for t, _f in laid if t)
    if where != "telegram":
        return text, None, ""
    opened = "\n\n".join((f or t) for t, f in laid if t)
    full = opened if opened != text and _size(opened) <= askcard.CARD_ROOM else ""
    last = [{"text": cardtemplates.SKIP, "callback_data": f"ask:{int(rid)}:no"}]
    if full:
        last.append({"text": cardtemplates.MORE, "callback_data": f"ask:{int(rid)}:more"})
    return text, [list(r) for r in rows or []] + [last], full


# -- a write's phrase --------------------------------------------------------------------------------------------

# A write kind's phrase (writekinds.WOULD): the key of its phrase there.
_PHRASE_OF = {"send": "message", "post": "post", "merge": "merge", "open_pr": "merge", "save": "save",
              "draft": "save", "create": "create", "submit": "submit", "delete": "delete", "pay": "pay",
              "start": "start", "share": "share", "archive": "archive", "label": "label", "mark_read": "mark_read",
              "trash": "delete"}


def phrase_of(kind: str, label: str = "") -> str:
    """The phrase over a write of this kind (writekinds.WOULD), else of the write its button names ("Send on
    iMessage": a send); a change to a record for any other."""
    key = _PHRASE_OF.get(str(kind or ""), "")
    if not key:
        first = (str(label or "").split() or [""])[0].casefold()
        key = _PHRASE_OF.get({"add": "create", "book": "create", "open": "open_pr"}.get(first, first), "")
    return WOULD.get(key, WOULD["change"])


def _reply_write(w: Dict[str, Any]) -> bool:
    """A reply's own write (its Send or Draft), by its kind when the record gives it, else by its label."""
    from . import writekinds
    kind = str(w.get("kind") or "")
    if kind:
        return kind in ("send", "draft") and str(w.get("label") or "") in (writekinds.LABELS["send"],
                                                                          writekinds.LABELS["draft"])
    return str(w.get("label") or "") in (writekinds.LABELS["send"], writekinds.LABELS["draft"])


def tasks_on(buttons: Any, kind: str = "") -> int:
    """How many things a card's buttons ask him to approve: the different asks its write buttons decide, a reply's Send
    and Draft being one, and the answers to one question being one. Only on a card of offers is each numbered button a
    task of its own."""
    asks = set()
    for row in buttons or []:
        for b in row if isinstance(row, list) else []:
            m = re.match(r"^ask:(\d+):(yes|draft|w_[a-z_]+|o\d)$", str((b or {}).get("callback_data") or ""))
            if m and str(b.get("text") or "") not in (EDIT, SKIP):
                asks.add((m.group(1), m.group(2) if kind == OFFERS and m.group(2).startswith("o") else ""))
    return len(asks)


def change_line(what: str, before: str, after: str) -> str:
    """What a change changes, from and to, in one line ("Your position on the club site: Co-President → Grand
    Admiral")."""
    from . import ownertext
    what, before, after = (ownertext.one_line(str(x or "")) for x in (what, before, after))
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
    if s in (DRAFTED_LINE, "In your drafts. Not sent."):        # the second: how cards settled before 2027-01-02 say it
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
        lines = out.split("\n")
        at = _response_heading(lines)
        if at is not None:
            was = t.visible(lines[at]).strip()
            lines[at] = lines[at].replace(was, label, 1)
        out = "\n".join(lines)
    return out + ("\n\n" + ownertext.one_line(line) if line else "")


# -- the check --------------------------------------------------------------------------------------------------

_HEADER_LINE_RE = re.compile(r"^([A-Z][A-Za-z-]{1,20}(?: [a-z][A-Za-z-]{1,12})?):(?:\s|$)")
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


_NO_NAME_RE = re.compile(rf"^(?:{FILE}:|{CLIP})\s*(?:\.\w{{1,5}})?\s*(?:\([^)]*\))?$")
_WOULD_LEAD_RE = re.compile(r"^(?!It would use:)\w+ would\b", re.I)      # "It would use:" is the access, said as that


def _access_words() -> List[str]:
    """Every phrase that names what a run may use (scopes.LABELS and their short forms), longest first."""
    from . import schedprop
    from .scopes import LABELS
    said = {" ".join(str(x).split()).casefold().strip(" .") for s in LABELS for x in (LABELS[s], schedprop.short_label(s))}
    return sorted((x for x in said if x), key=len, reverse=True)


def permission_blocks(lines: Sequence[str]) -> List[Tuple[int, int]]:
    """Where the card says, as the work it would do, only what the run may read or use: [(first line, one past the
    last)]. The work is what a call does ("send three files to the team"), never the access it runs with."""
    stripped = [str(ln).strip() for ln in lines]
    out: List[Tuple[int, int]] = []
    words: List[str] = []
    for at, head in enumerate(stripped):
        if not _WOULD_LEAD_RE.match(head):
            continue
        end = at + 1
        while end < len(stripped) and (stripped[end].startswith("•") or not stripped[end] and end + 1 < len(stripped)
                                       and stripped[end + 1].startswith("•")):
            end += 1
        rest = " ".join([_WOULD_LEAD_RE.sub("", head)] + [x.lstrip("• ") for x in stripped[at + 1:end]]).casefold()
        words = words or _access_words()
        found = False
        for phrase in words:
            if phrase in rest:
                found, rest = True, rest.replace(phrase, " ")
        if found and not re.sub(r"\band\b|[\W_]+", "", rest):
            out.append((at, end))
    return out


def tg_form(raw: str, kind: str, buttons: Any) -> bool:
    """The form with marks, whose headings and labels can be read: what goes out on Telegram."""
    return buttons is not None or _tg().is_card(raw)


def validate(kind: str, text: str, buttons: Any = None, files: Any = None, *, done: bool = False,
             record: Optional[Dict[str, Any]] = None, held: Optional[Sequence[Dict[str, Any]]] = None,
             unconfirmed: bool = False, reply: Optional[Dict[str, Any]] = None,
             task: Optional[Dict[str, Any]] = None) -> List[str]:
    """Every rule of SPECS[kind] the rendered card breaks ([] when it keeps them all), each named. Pure code: it
    parses the card's text (Telegram markup or plain), its buttons and the files that go with it. `buttons` None: a
    channel with no buttons (the button rules do not apply); [] or rows: the card's buttons on Telegram. `done`: the
    request's record says an approved write was carried out (its card then has a Done block). `record`: the
    suggestion record the card was laid out from (gate/suggestionrecord.py): the card is checked against it (every
    open write of the record has its button and no other write button is there, what a write that is not the reply's
    would do is shown, and the response shown is the record's), and the record against its own rules (with `held`, the
    calls held for the request, one to one). `unconfirmed`: the card is about work done first for an item whose sender
    was not confirmed (gate/blockedwrites.py): a card that requests a write then says so. `reply`: the reply the card
    suggests, from the request's structured record (reply_of; None when it suggests none): the reply rules
    (REPLY_RULES) then hold too, whatever kind of card it is. `task`: the record a suggested task's card is laid out
    from (task_card's data): its original is then required when it rests on something that came in, and what its one
    write made or would do (task_sections)."""
    from . import cardids, writekinds
    if str(kind or "") == ANSWER:
        return _answer_problems(str(text or ""), files)
    spec = SPECS.get(str(kind or "")) or SPECS["card"]
    raw = str(text or "")
    vis = _visible(raw)
    out: List[str] = []
    noted = vis.split("\n")
    # A note is "Note: <text>" (note_line); the rules about notes read the text after its label.
    lines = [_unnote(ln) for ln in noted]
    vis = "\n".join(lines)
    raw_lines = raw.split("\n")
    task = rested(task) if task is not None else None
    if task is not None and task.get("behind") and (str(kind or "") == HELD or buttons is None):
        # On a channel with no More, what it opens follows the card: the rules hold the card itself.
        first = str(task["behind"][0][0]) + ":"
        at = next((i for i in range(len(lines) - 1, 0, -1) if lines[i].startswith(first) and not lines[i - 1].strip()), 0)
        if at:
            lines, noted, raw_lines = lines[:at], noted[:at], raw_lines[:at]
    tg = _tg().is_card(raw)
    if not vis.strip() or not lines[0].strip():
        out.append("no header")
    if _quote_marks(raw):
        out.append("a quoted block")
    for f in files or []:
        if text_file(f):
            out.append(f"a text file attached ({os.path.basename(str(f))})")
    nameless = next((ln.strip() for ln in lines if _NO_NAME_RE.match(ln.strip())), None)
    if nameless is not None:
        out.append(task_rule("unnamed file", line=nameless))
    for at, _stop in permission_blocks(lines)[:1]:
        out.append(task_rule("permissions", line=" ".join(" ".join(lines[at:_stop]).split())[:60]))
    if task is not None and str(kind or "") == HELD:
        if task.get("to_himself"):
            out.append(task_rule("to himself"))
        if task.get("unasked_reaction"):
            out.append(task_rule("reaction"))
        shown = sum(1 for ln in lines if ln.strip().startswith(f"{FILE}: "))
        if len(task.get("files") or []) > shown:
            out.append(task_rule("missing file", n=shown, of=len(task["files"])))
    if cardids.find(vis):
        out.append("an identifier")
    if check_words(raw):
        out.append(SHOWN_CHECK)
    if _size(raw) > _tg().CARD_FIT:
        out.append(TOO_LONG)
    out.extend(channel_problems(lines, task=task, reply=reply))
    if spec["rules"] and "nothing bare" in spec["rules"] and tg_form(raw, kind, buttons):
        out.extend(ownergate.problems(str(kind), raw, buttons))
    elif str(kind or "") not in ownergate.KINDS and buttons and tg_form(raw, kind, buttons):
        out.extend(ownergate.card_problems(raw))
    if reply is not None:
        out.extend(reply_problems(kind, raw, reply))
    if tasks_on(buttons, str(kind or "")) > 1 or any(ln.strip() == ALSO for ln in lines):
        out.append(task_rule("one task"))
    if any(ln.strip().startswith(NEVER_SAID) or _STEP_RE.match(ln.strip()) and NEVER_SAID[2] in ln for ln in lines):
        out.append(task_rule("not prepared"))
    labels = _labels(buttons)
    if (is_task_kind(kind) or kind == "email offer") and "Save" in labels:
        out.append("a bare Save action has no outgoing destination")
    if buttons is not None and "at least one button" in spec["rules"] and not labels:
        out.append("no button")
    from . import cardrules
    if str(kind or "") != HELD and lines and lines[0].strip().startswith(APPROVAL_NEEDED.rstrip()):
        out.append(task_rule("not an approval"))
    if not is_email_kind(kind):
        if unconfirmed and kind in ("ready", "fix", "school") and [lb for lb in labels if lb not in (EDIT, SKIP) and not lb.startswith(
                ("More", "Hide"))] and not any(ln.strip() == SENDER_UNKNOWN for ln in lines):
            out.append(f"a write requested for an unconfirmed item without {SENDER_UNKNOWN!r}")
        if is_task_kind(kind):
            out.extend(_task_problems(kind, lines, raw_lines, tg, buttons, labels, task, noted))
            out.extend(_note_label_problems(noted, TASK_NOTE_STARTS))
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
    out.extend(_note_label_problems(noted, NOTE_STARTS + ("Nothing to send yet",)))
    if "Suggested task header" in spec["rules"]:
        head = lines[0].strip() if lines else ""
        if not head.startswith(SUGGESTED_TASK_OPENING):
            out.append(task_rule("header"))
        elif cardrules.header_problem(head):
            out.append(task_rule("header rule", why=cardrules.header_problem(head)))
    if "no steps at rest" in spec["rules"] and found.get("steps") is not None:
        out.append(task_rule("steps", label=str(lines[found["steps"]]).strip()))
    if done and found.get("done") is None:
        out.append(f"no {DONE!r} block though an approved write was carried out")
    if spec["buttons"] != "none" and buttons is not None:
        out.extend(_email_buttons(labels, vis, found, shown="its write shown" in spec["rules"]))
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
    "not shown": "what the record's write does is not on the card ({label})",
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
    blocks = [[_unlabel_write(x) for x in p] for p in found.get("work_paras") or []]
    for w in shown:
        if w.get("kind") in sr.REPLY_KINDS:
            continue
        lines = [ownertext.one_line(str(x)) for x in w.get("does") or [w.get("label")] if str(x or "").strip()]
        if lines not in blocks:
            out.append(RECORD_RULES["not shown"].format(label=str(w.get("label") or "")))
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
        got = _unlabel_message(lines[heads:])
        if not cardids.find("\n".join(want)) and (not got or got != want[:len(got)]):
            out.append(RECORD_RULES["response not record"].format(what="its words"))
    return out


def _unlabel_message(lines: List[str]) -> List[str]:
    """A block's content lines with its "Message:" label taken off (its own line, or the start of its first)."""
    got = list(lines)
    if got and got[0] == MESSAGE + ":":
        return got[1:]
    if got and got[0].startswith(MESSAGE + ": "):
        return [got[0][len(MESSAGE) + 2:]] + got[1:]
    return got


def blocks_of(text: str) -> List[Tuple[str, List[str], bool]]:
    """A card's work blocks in order, read from its text: (the heading, its lines, whether it is the reply). The reply
    is the block under its own heading (I would reply, Reply sent, Draft saved), or on a card from before 2026-12-23
    under "I would also" over From / To; every other block is a write's."""
    vis = [_tg().visible(str(ln)).strip() for ln in str(text or "").split("\n")]
    heads = WORK_PHRASES + (ALSO,) + RESPONSE_LABELS
    out: List[Tuple[str, List[str], bool]] = []
    cur: Optional[List[Any]] = None
    for i, ln in enumerate(vis):
        if ln in heads and (i == 0 or not vis[i - 1]):
            reply = ln in RESPONSE_LABELS or (ln == ALSO and i + 1 < len(vis) and _draft_head(vis[i + 1]))
            cur = [ln, [], reply]
            out.append(cur)                                                              # type: ignore[arg-type]
            continue
        if cur is None:
            continue
        if ln.startswith((NOTE + ": ", "Could not be shown:")) or ln in (RESULT, DONE):
            cur = None
            continue
        cur[1].append(ln)
    return [(h, [x for x in lines if x], r) for h, lines, r in out]


def _draft_head(line: str) -> bool:
    m = _HEADER_LINE_RE.match(str(line or "").strip())
    return bool(m) and m.group(1) in DRAFT_HEADERS


def _response_heading(lines: Sequence[str]) -> Optional[int]:
    """Where a card's reply stands: its own heading (I would reply, Reply sent, Draft saved), or, on a card in his chat
    from before 2026-12-23, "I would also" with the reply's header lines right under it."""
    vis = [_tg().visible(str(ln)).strip() for ln in lines]
    for i, ln in enumerate(vis):
        if ln in RESPONSE_LABELS:
            return i
        if ln == ALSO and i + 1 < len(vis) and _draft_head(vis[i + 1]):
            return i
    return None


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
    found where each may stand: the Original email, the steps and the the block of its one write
    anywhere; Done between the steps (or the original) and that block; the Result after it."""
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
    w, w_bold = _heading(stripped, raw_lines, tg, (steps_label,) if sections["steps"]["required"] else STEPS_LABELS)
    after = max(x for x in (o, w, -1) if x is not None) + 1
    # The block of the card's one write: the reply (I would reply, Reply sent, Draft saved), else a write's own phrase.
    phrases = WORK_PHRASES
    blocks: List[Tuple[int, bool]] = []
    for i in range((src + 1) if src is not None else 1, n):
        if stripped[i] in phrases + RESPONSE_LABELS and (not tg or _bold_line(raw_lines[i], stripped[i]) or (
                stripped[i] in RESPONSE_LABELS and (i == 0 or not stripped[i - 1]))):
            blocks.append((i, not tg or _bold_line(raw_lines[i], stripped[i])))
    reply_at = [(i, b) for i, b in blocks if stripped[i] in RESPONSE_LABELS]
    r, r_bold = reply_at[0] if reply_at else (None, True)
    work = [(i, b) for i, b in blocks if (i, b) not in reply_at]
    first_block = blocks[0][0] if blocks else None
    dn, dn_bold = _heading(stripped, raw_lines, tg, (DONE,), after, first_block if first_block is not None else n)
    if dn is None and first_block is not None:
        # One out of its place (after the work) is still that section: the order rule names it.
        dn, dn_bold = _heading(stripped, raw_lines, tg, (DONE,), first_block + 1)
    last_block = blocks[-1][0] if blocks else after
    res, res_bold = _heading(stripped, raw_lines, tg, (RESULT,), last_block + 1)
    if len(blocks) > 1:
        out.append(task_rule("one task"))
    found = {"original": o, "steps": w, "done": dn, "work": work[0][0] if work else None, "response": r, "result": res}
    could_not = " ".join(ln for ln in stripped if ln.startswith("Could not be shown:"))
    if o is None and "original email" not in could_not and "original message" not in could_not:
        out.append(f"no {ORIGINAL!r} label")
    if r is None and sections["response"]["required"] and "draft reply" not in could_not:
        out.append(f"no {REPLY_HEADING!r} label")
    if w is None and sections["steps"]["required"] and not could_not:
        out.append(f"no {steps_label!r} heading over the steps")
    want = spec["response_label"]
    allowed = (want,) if kind != "email settled" else (SENT, SAVED)
    if r is not None and stripped[r] not in allowed:
        out.append(f"the response labelled {stripped[r]!r}, not {' or '.join(repr(a) for a in allowed)}")
    bolds = [i for i in range(n) if stripped[i] in ORIGINAL_LABELS and (not tg or _bold_line(raw_lines[i],
                                                                                            stripped[i]))]
    if len(bolds) > 1 or len(reply_at) > 1:
        out.append("a section said twice")
    for at, bold in [(o, o_bold), (w, w_bold), (dn, dn_bold), (res, res_bold)] + blocks:
        if at is not None and not bold:
            out.append(f"the {stripped[at]!r} label not bold")
    order = [(name, at) for name, at in (("source", src), ("original", o), ("steps", w), ("done", dn),
                                          ("work", first_block), ("result", res)) if at is not None]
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
    heads = sorted({at for _, at in order if at is not None and at != src} | {i for i, _b in blocks})

    def stop(at: int) -> int:
        return next((h for h in heads if h > at), end)
    if w is not None:
        rows = [ln for ln in stripped[w + 1:stop(w)] if ln]
        nums = [int(_STEP_RE.match(ln).group(1)) for ln in rows if _STEP_RE.match(ln)]
        if not rows or len(nums) != len(rows) or nums != list(range(1, len(nums) + 1)):
            out.append(f"the {steps_label!r} section is not numbered steps")
    for at in [dn] + [i for i, _b in work]:
        if at is not None and not _paragraphs(stripped, at + 1, stop(at)):
            out.append(f"no words under the {stripped[at]!r} heading")
    if res is not None and not any(stripped[res + 1:stop(res)]):
        out.append(f"no words under the {RESULT!r} label")
    if o is not None:
        out.extend(_block(stripped, raw_lines, o, stop(o), HEADERS, sections["original"]["must"], stripped[o], tg))
        out.extend(_content_problems(stripped, o, stop(o), MESSAGE, stripped[o]))
    if r is not None:
        out.extend(_block(stripped, raw_lines, r, stop(r), DRAFT_HEADERS, sections["response"]["must"], stripped[r],
                          tg))
        out.extend(_content_problems(stripped, r, stop(r), MESSAGE, stripped[r]))
    paras = [p for i, _b in work for p in _paragraphs(stripped, i + 1, stop(i))]
    found["work_paras"] = paras                                                                      # type: ignore
    found["response_lines"] = [ln for ln in stripped[r + 1:stop(r)] if ln] if r is not None else []  # type: ignore
    found["could_not"] = could_not.lower()                                                           # type: ignore
    return found, out


def _block(stripped: List[str], raw_lines: List[str], start: int, stop: int, names: Sequence[str], must: Any,
           name: str, tg: bool, *, body: bool = True) -> List[str]:
    """One block: the header lines right under its label, consecutive, known, bold, each of `must` there, then a
    blank line, then a body (`body`: required)."""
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
    for m in ((must,) if isinstance(must, str) else tuple(must or ())):
        if m not in seen:
            out.append(f"no {m!r} line in the {name!r} block")
    order = [h for h in names if h in seen]
    if seen != order and not out:
        out.append(f"header lines out of order in the {name!r} block")
    if i < stop and stripped[i]:
        out.append(f"header lines not consecutive in the {name!r} block")
    words = [ln for ln in stripped[i:stop] if ln]
    first = _HEADER_LINE_RE.match(words[0]) if words else None
    if first and first.group(1) in tuple(names) + ("Sent",) and seen:
        # A header line right after the blank line: the block's header lines were split by a blank line.
        out.append(f"header lines not consecutive in the {name!r} block")
    if not words and (body or not seen):
        out.append(f"no body in the {name!r} block")
    return out


def _email_buttons(labels: List[str], vis: str, found: Optional[Dict[str, Any]] = None, *,
                   shown: bool = True) -> List[str]:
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
        if [lb for lb in writes if lb not in (send, draft)]:
            out.append(task_rule("one task"))
    if any(lb.startswith(("More", "Hide")) for lb in labels):
        out.append("a More button on a card that shows everything")
    why = any(ln.strip().startswith(NO_WRITE_WHY) for ln in vis.split("\n"))
    if not writes and not why:
        out.append("no write among the buttons and no line saying why")
    send, draft = writekinds.LABELS["send"], writekinds.LABELS["draft"]
    if found.get("response") is not None and send not in writes and draft not in writes and not why:
        out.append("a Draft reply with no Send or Draft and no line saying why")
    work = [lb for lb in writes if lb not in (send, draft)] if shown else []
    if work and found.get("work") is None:
        out.append(f"a write button with nothing saying what it does ({', '.join(work)})")
    elif shown and found.get("work") is not None and not work:
        out.append("what a write would do, with no button for it")
    return out


# What the check says of a suggested task's card (tests/test_suggested_task_format.py breaks each).
TASK_RULES: Dict[str, str] = {
    "unnamed file": "a file with no name ({line!r})",
    "missing file": "{n} of the {of} files its call carries are named on the card",
    "permissions": "a list of what the run may use shown as its work ({line!r})",
    "to himself": "it asks him whether to send something to himself",
    "reaction": "a reaction nobody asked for, put to him to approve",
    "header": "the header is not 'Suggested task: ' and the action",
    "header rule": "the header breaks the header rule ({why})",
    "approval header": "the header is not 'Approval needed: ' and the action",
    "not an approval": "an approval's header on a card that is not one",
    "no work": "what its write would do is not under its own phrase",
    "no original": "it rests on something that came in, but no 'Original ...' block",
    "original kind": "the original is labelled {got!r}, not {want!r}",
    "steps": "a steps section ({label!r}) on the card at rest: the steps are behind More",
    "no product": "the work it produced is not shown under its heading",
    "not shown": "what its write would do is not on the card",
    "one task": "more than one thing for him to approve on one card",
    "not prepared": "a line saying that something was not prepared",
    "no write": "a write of the record with no button ({label})",
    "edit skip": "buttons not ending in Edit, Skip",
    "skip": "no Skip button",
    "no write or why": "no write among the buttons and no line saying why",
    "free text": "free text between blocks, under no heading",
    "no label": "the content of the {block!r} block has no label ({want!r})",
    "brief at rest": "an agent's brief on the card at rest: it is behind More, its work a short list under 'Will do:'",
    "long text": "a paragraph of {n} words under {label!r} at rest: a short list there, the whole of it behind More",
    "short list": "the list under {label!r} is not {most} short lines at most ({line!r})",
    "unlabelled line": "a line in the {block!r} block with no label ({line!r})",
    "note label": "a note with no 'Note:' label ({line!r})",
}


def task_rule(name: str, **kw: Any) -> str:
    return TASK_RULES[name].format(**kw)


def _task_heading(stripped: List[str], raw_lines: List[str], tg: bool, test: Callable[[str], bool], lo: int,
                  hi: int) -> Tuple[Optional[int], bool]:
    """(where a heading `test` accepts stands between lo and hi, whether it is bold): a bold line first on Telegram;
    else a plain line right after a blank line."""
    span = range(max(0, lo), max(0, min(hi, len(stripped))))
    if tg:
        bold = [i for i in span if stripped[i] and test(stripped[i]) and _bold_line(raw_lines[i], stripped[i])]
        if bold:
            return bold[0], True
    plain = [i for i in span if stripped[i] and test(stripped[i]) and (i == 0 or not stripped[i - 1])]
    return (plain[0], not tg) if plain else (None, True)


_ORIGINAL_LABELS = {ORIGINAL_OPENING + k["thing"] for k in ORIGINALS.values()} | set(ORIGINAL_LABELS)


def original_heading(orig: Dict[str, Any]) -> str:
    """The heading of an original by its record: its channel's word, else its kind's."""
    ch = channels.get(orig.get("channel"))
    if ch is not None:
        return original_label(ch)
    return ORIGINAL_OPENING + (ORIGINALS.get(str(orig.get("kind") or "item")) or ORIGINALS["item"])["thing"]


def _is_original_label(line: str) -> bool:
    return line in _ORIGINAL_LABELS


def _is_product_label(line: str) -> bool:
    return line in PRODUCTS or line in WORK_PHRASES


def _task_problems(kind: str, lines: List[str], raw_lines: List[str], tg: bool, buttons: Any, labels: List[str],
                   task: Optional[Dict[str, Any]], noted: Optional[List[str]] = None) -> List[str]:
    """Every rule of task_sections a suggested task's card or an approval breaks (an offers card: each of its tasks).
    `noted`: the lines as they stand, a note with its label."""
    stripped = [ln.strip() for ln in lines]
    if kind == OFFERS:
        starts = [i for i, ln in enumerate(stripped) if ln.startswith(SUGGESTED_TASK_OPENING)]
        out: List[str] = []
        if not starts or starts[0] != 0:
            out.append(task_rule("header"))
        for n, at in enumerate(starts):
            stop = starts[n + 1] if n + 1 < len(starts) else len(stripped)
            sub = _task_block_problems(stripped[at:stop], raw_lines[at:stop], tg, None)
            out.extend(f"task {n + 1}: {p}" for p in sub)
        if buttons is not None and SKIP not in labels:
            out.append(task_rule("skip"))
        return out
    out = _task_block_problems(stripped, raw_lines, tg, task, kind=kind, noted=noted)
    if buttons is None:
        return out
    from . import cardtemplates
    folds = ("More", "Hide") + ((cardtemplates.ALWAYS,) if kind == HELD else ())      # behind More at rest
    writes = [lb for lb in labels if lb not in (EDIT, SKIP) and not lb.startswith(folds)]
    plain = [lb for lb in labels if not lb.startswith(folds)]
    edit = task.get("edit", True) if task is not None else EDIT in labels
    if edit and plain[-2:] != [EDIT, SKIP]:
        out.append(task_rule("edit skip"))
    elif not edit and plain[-1:] != [SKIP]:
        out.append(task_rule("skip"))
    from . import writekinds
    if any(lb in writekinds.BANNED for lb in writes):
        out.append("a Yes, No, Approve, Reject or Allow button")
    why = any(ln.startswith(NO_WRITE_WHY + ("Nothing to send yet",)) for ln in stripped)
    if not writes and not why:
        out.append(task_rule("no write or why"))
    if task is not None:
        if isinstance(task.get("action_record"), dict):
            allowed = {(b["text"], b["callback_data"]) for b in writekinds.record_buttons(
                task["action_record"], int(task.get("rid") or 0))}
            if any((b.get("text"), b.get("callback_data")) not in allowed for row in buttons for b in row
                   if b.get("text") in writes):
                out.append("action button is not derived from this record")
        pressed = [(str(b.get("text") or ""), str(b.get("callback_data") or "")) for row in (buttons or [])
                   if isinstance(row, list) for b in row if isinstance(b, dict)]
        for w in task.get("writes") or []:
            if isinstance(w, dict) and w.get("label") and (str(w["label"]), str(w.get("data") or "")) not in pressed:
                out.append(task_rule("no write", label=str(w["label"])))
    return out


def _task_block_problems(stripped: List[str], raw_lines: List[str], tg: bool, task: Optional[Dict[str, Any]], *,
                         kind: str = "", noted: Optional[List[str]] = None) -> List[str]:
    """The sections of one suggested task (its lines from its header to the next task or the end), or of an approval
    (`kind` HELD: its own opening, and its work block always)."""
    from . import cardrules
    out: List[str] = []
    n = len(stripped)
    head = stripped[0] if stripped else ""
    if not head.startswith(opening_for(kind)):
        out.append(task_rule("approval header" if kind == HELD else "header"))
    else:
        why = cardrules.header_problem(head)
        if why:
            out.append(task_rule("header rule", why=why))
    if tg and head and not raw_lines[0].lstrip().startswith(_tg().BOLD[0]):
        out.append("header not bold")
    src = next((i for i in range(1, n) if stripped[i]), None)
    if src is None or not stripped[src].startswith("↩ "):
        out.append("no source line")
    after = (src + 1) if src is not None else 1
    o, o_bold = _task_heading(stripped, raw_lines, tg, _is_original_label, after, n)
    p, p_bold = _task_heading(stripped, raw_lines, tg, _is_product_label, (o + 1) if o is not None else after, n)
    writes_said = [i for i in range(after, n) if _is_product_label(stripped[i]) and (
        _bold_line(raw_lines[i], stripped[i]) if tg else not stripped[i - 1])]
    if len(writes_said) > 1:
        out.append(task_rule("one task"))
    st, _st_bold = _task_heading(stripped, raw_lines, tg, lambda ln: ln in STEPS_LABELS, after, n)
    if st is not None:
        out.append(task_rule("steps", label=stripped[st]))
    could_not = " ".join(ln for ln in stripped if ln.startswith("Could not be shown:")).lower()
    rests = bool(task.get("rests_on") or task.get("original")) if task is not None else False
    if o is None and rests and "original" not in could_not:
        out.append(task_rule("no original"))
    if task is not None and isinstance(task.get("product"), dict) and p is None:
        out.append(task_rule("no product"))
    for at, bold in ((o, o_bold), (p, p_bold)):
        if at is not None and not bold:
            out.append(f"the {stripped[at]!r} label not bold")
    order = [at for at in (src, o, p) if at is not None]
    if order != sorted(order):
        out.append("sections out of order")
    # the notes at the end
    end = n
    j = n - 1
    while j >= 0 and not stripped[j]:
        j -= 1
    k = j
    while k >= 0 and stripped[k] and (stripped[k].startswith(TASK_NOTE_STARTS) or (
            noted is not None and noted[k].strip().startswith(NOTE + ": "))):
        k -= 1
    if k < j and (k < 0 or not stripped[k]):
        if len([x for x in stripped[k + 1:j + 1] if not x.startswith("Could not be shown:")
                and x != SENDER_UNKNOWN]) > NOTES_MAX:
            out.append(f"more than {NOTES_MAX} note lines")
        end = k + 1
    heads = sorted({at for at in (o, p, st) if at is not None} | set(writes_said))

    def stop(at: int) -> int:
        return next((h for h in heads if h > at), end)
    if o is not None:
        out.extend(_original_block(stripped, raw_lines, o, stop(o), tg, task))
    if p is not None:
        plain = {"headers": (), "must": (), "words": "", "body": True}
        spec = PRODUCTS.get(stripped[p]) or plain
        if kind != HELD and stripped[p] == WOULD["post"]:
            spec = plain             # a suggested post is said as a change ("What: ..."); a held one has its own words
        got = _block(stripped, raw_lines, p, stop(p), spec["headers"], spec["must"], stripped[p], tg,
                     body=spec["body"]) if spec["must"] or spec["body"] else []
        out.extend(got)
        if not any(stripped[p + 1:stop(p)]):
            out.append(f"no words under the {stripped[p]!r} heading")
        out.extend(_content_problems(stripped, p, stop(p), spec["words"], stripped[p]))
        out.extend(_long_problems(stripped, p, stop(p)))
    first_head = min([h for h in (o, p) if h is not None], default=end)
    if any(stripped[(src + 1) if src is not None else 1:first_head]):
        out.append(task_rule("free text"))
    if task is not None and not isinstance(task.get("product"), dict) and [b for b in task.get("will_do") or [] if b] \
            and p is None:
        out.append(task_rule("not shown"))
    if kind == HELD and p is None:
        out.append(task_rule("no work"))
    return out


def _content_problems(stripped: List[str], at: int, stop: int, label: str, block: str) -> List[str]:
    """A block's content is labelled: its first line after the header lines is `label` (then the content on it or
    under it); with no label for the block, every content line names what it is ("File: ...", "Title: a → b")."""
    i = at + 1
    while i < stop and stripped[i] and _HEADER_LINE_RE.match(stripped[i]):
        i += 1
    rows = [ln for ln in stripped[i:stop] if ln]
    if not rows:
        return []
    if label:
        if rows[0] != f"{label}:" and not rows[0].startswith(f"{label}: "):
            return [task_rule("no label", block=block, want=f"{label}:")]
        return []
    # A label alone on its line ("Answers:") opens a value of several lines: what follows is its content.
    opened = next((n for n, ln in enumerate(rows) if _LABEL_ALONE_RE.match(ln)), len(rows))
    bad = [ln for ln in rows[:opened] if not _LABELLED_RE.match(ln)]
    return [task_rule("unlabelled line", block=block, line=bad[0][:60])] if bad else []


def _long_problems(stripped: List[str], at: int, stop: int) -> List[str]:
    """A work block at rest holds no long free text nobody will receive (rested): no Brief under an agent's block, only its
    short list; no paragraph over LONG_TEXT words in any other that is not a message, a post, a submission or a text."""
    from . import outline
    block = stripped[at]
    rows = [ln for ln in stripped[at + 1:stop] if ln]
    if block == WOULD["start"]:
        if any(ln.startswith(BRIEF + ":") for ln in rows):
            return [task_rule("brief at rest")]
        first = next((i for i, ln in enumerate(rows) if ln.startswith(WILL_DO + ":")), None)
        if first is None:
            return []                   # said by the label's own rule
        bad = [ln for ln in rows[first:] if ln != WILL_DO + ":" and (
            not ln.startswith(outline.BULLET) or len(ln.split()) - 1 > SHORT_LINE)]
        if bad or len(rows) - first - 1 > outline.LINES_MAX:
            return [task_rule("short list", label=WILL_DO, most=outline.LINES_MAX, line=(bad or rows)[0][:60])]
        return []
    if block in SENT_BLOCKS:
        return []
    label = ""
    for ln in rows:
        m = re.match(r"^([A-Z][\w'’ -]{0,40}):(?:\s|$)", ln)
        label = m.group(1) if m else label
        n = len((ln[m.end():] if m else ln).split())
        if n > LONG_TEXT and label not in SENT_LABELS and not (block == WOULD["create"] and label == "Description"):
            return [task_rule("long text", n=n, label=label or block)]
    return []


def _note_label_problems(noted: List[str], starts: Sequence[str]) -> List[str]:
    """Every note at the end of a card carries its label ("Note: ..."; a line saying what could not be shown keeps
    its own)."""
    out: List[str] = []
    j = len(noted) - 1
    while j >= 0 and not noted[j].strip():
        j -= 1
    run: List[str] = []
    while j >= 0 and noted[j].strip() and _unnote(noted[j]).strip().startswith(tuple(starts)):
        run.append(noted[j].strip())
        j -= 1
    if j >= 0 and noted[j].strip():
        return []               # the lines are a block's own (under its heading), not the notes at the card's end
    for line in run:
        if not line.startswith((NOTE + ": ", "Could not be shown:")):
            out.append(task_rule("note label", line=line[:60]))
    return out


_TIME = r"(?:[A-Z][a-z]{2} \d{1,2}/\d{1,2} )?\d{1,2}:\d{2} [AP]M"        # askcard.short_when
_TALK_RE = re.compile(rf"^(?P<who>[^:\n]{{1,160}}?)(?:, {_TIME})?: \S")
_RAW_TIME_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")

# What the check says when a card is not what its channel is (gate/channels.py). It runs on every card, whatever its kind.
CHANNEL_RULES: Dict[str, str] = {
    "label": "the original labelled {got!r}, not {want!r}: it came by {channel}",
    "forbidden": "a {field!r} line in the {block!r} block: {channel} has none",
    "missing": "no {field!r} line in the {block!r} block: {channel} has one",
    "talk": "a chat message not shown as who, when and their words ({line!r})",
    "raw time": "a raw timestamp on the card ({line!r})",
    "bare": "a line of the original with no label ({line!r})",
}

# The originals code makes from an item's own fields: every line under the heading is one of its labelled fields.
_FIELD_ORIGINALS = tuple(ORIGINAL_OPENING + ORIGINALS[k]["thing"] for k in ("task", "item"))


def _original_faults(stripped: Sequence[str]) -> List[Tuple[int, str]]:
    """(line, rule) for every line that no original may show: under the heading of an original made from an item's
    fields, a line with no label or with a raw timestamp; and, in the block right after the ↩ line (where an original
    with no heading would stand), a line that is nothing but a raw timestamp."""
    out: List[Tuple[int, str]] = []
    for i, ln in enumerate(stripped):
        headed = ln in _FIELD_ORIGINALS and (i == 0 or not stripped[i - 1])
        sourced = ln.startswith("↩")
        if not headed and not sourced:
            continue
        j = i + 1
        while sourced and j < len(stripped) and not stripped[j]:
            j += 1
        start = j
        while j < len(stripped) and stripped[j]:
            if headed and not (_LABELLED_RE.match(stripped[j]) or _LABEL_ALONE_RE.match(stripped[j])):
                out.append((j, "bare"))
            elif headed and _RAW_TIME_RE.search(stripped[j]):
                out.append((j, "raw time"))
            elif sourced and j >= start and _RAW_TIME_RE.fullmatch(stripped[j]):
                out.append((j, "raw time"))
            j += 1
    return out


def channel_rule(name: str, **kw: Any) -> str:
    return CHANNEL_RULES[name].format(**kw)


def _talk_problems(stripped: List[str], at: int, stop: int) -> List[str]:
    """An original from a chat: right under its heading, one line per message, never an email's header lines."""
    line = stripped[at + 1] if at + 1 < stop else ""
    m = _TALK_RE.match(line)
    if not m or m.group("who") in channels.FIELDS + (MESSAGE,):
        return [channel_rule("talk", line=line[:60])]
    return []


def _head_fields(stripped: List[str], at: int, stop: int) -> List[str]:
    out = []
    for ln in stripped[at + 1:stop]:
        m = _HEADER_LINE_RE.match(ln)
        if not m or m.group(1) not in channels.FIELDS:
            break
        out.append(m.group(1))
    return out


def _draft_channel(heading: str, block: List[str], product: Dict[str, Any]) -> Optional[channels.Channel]:
    """The channel a draft on a card goes out on: the record's, else what its own lines name (On; an email's own)."""
    if channels.get(product.get("channel")):
        return channels.get(product["channel"])
    on = next((ln[3:].strip() for ln in block if ln.startswith("On:")), "")
    if on:
        return channels.by_on(on)
    return channels.EMAIL if heading in RESPONSE_LABELS else None


def channel_problems(lines: Sequence[str], *, task: Optional[Dict[str, Any]] = None,
                     reply: Optional[Dict[str, Any]] = None) -> List[str]:
    """Every way a card's original and its draft are not what their channels are: a wrong heading, a header line the
    channel does not have, one it needs, a chat laid out as an email, and a raw timestamp for when it was said.
    `lines`: the card as he sees it; the channels are read from the record (`task`, `reply`)."""
    out: List[str] = []
    stripped = [str(ln).strip() for ln in lines]
    heads = set(SECTION_LABELS) | set(PRODUCTS) | _ORIGINAL_LABELS
    at = [i for i, ln in enumerate(stripped) if ln in heads and (i == 0 or not stripped[i - 1])]

    def stop(i: int) -> int:
        return next((h for h in at if h > i), len(stripped))
    orig = (task or {}).get("original") if isinstance((task or {}).get("original"), dict) else {}
    prod = (task or {}).get("product") if isinstance((task or {}).get("product"), dict) else {}
    ch = channels.get(orig.get("channel")) or channels.get((reply or {}).get("channel"))
    o = next((i for i in at if stripped[i] in _ORIGINAL_LABELS), None)
    if o is not None and ch is not None:
        want = original_label(ch)
        if stripped[o] != want:
            out.append(channel_rule("label", got=stripped[o], want=want, channel=ch.word))
        fields = _head_fields(stripped, o, stop(o))
        if ch.talk:
            out.extend(channel_rule("forbidden", field=f, block=stripped[o], channel=ch.word) for f in fields)
            out.extend(_talk_problems(stripped, o, stop(o)))
        else:
            out.extend(channel_rule("forbidden", field=f, block=stripped[o], channel=ch.word)
                       for f in fields if f not in ch.original)
            out.extend(channel_rule("missing", field=f, block=stripped[o], channel=ch.word)
                       for f in ch.original_must if f not in fields)
    for i in at:
        if stripped[i] not in RESPONSE_LABELS + (WOULD["message"],):
            continue
        block = stripped[i + 1:stop(i)]
        dch = _draft_channel(stripped[i], block, prod if prod.get("heading") == stripped[i] else {})
        if dch is None:
            continue
        fields = _head_fields(stripped, i, stop(i))
        out.extend(channel_rule("forbidden", field=f, block=stripped[i], channel=dch.word)
                   for f in fields if f in dch.draft_never)
        out.extend(channel_rule("missing", field=f, block=stripped[i], channel=dch.word)
                   for f in dch.draft_must if f not in fields)
    out.extend(channel_rule(rule, line=stripped[i][:60]) for i, rule in _original_faults(stripped))
    # A raw timestamp is refused where the card itself says when something was said: its ↩ line and the frame of its
    # original. Someone's own words, and what a held call carries, may hold one.
    own = " ".join(str(x or "") for x in (orig.get("body"), (reply or {}).get("original")))
    for i, ln in enumerate(stripped):
        m = _RAW_TIME_RE.search(ln)
        if m and (ln.startswith("↩") or (o is not None and o < i < stop(o) and m.group(0) not in own and
                                         _FRAME_RE.match(ln[:m.start()]))):
            out.append(channel_rule("raw time", line=ln[:60]))
            break
    return list(dict.fromkeys(out))


_FRAME_RE = re.compile(r"^(?:(?:Date|When|Due): *|[^:\n]{1,80}[(,] *)$")     # up to a time the card itself says


def _original_block(stripped: List[str], raw_lines: List[str], at: int, stop: int, tg: bool,
                    task: Optional[Dict[str, Any]]) -> List[str]:
    """The original's block held to its own kind's header lines (ORIGINALS): the record's kind when the record is
    given, else any kind its label can be."""
    label = stripped[at]
    want = None
    orig = (task or {}).get("original") if isinstance((task or {}).get("original"), dict) else None
    if orig is not None:
        want = str(orig.get("kind") or "item")
        if want in ORIGINALS and label != original_heading(orig):
            return [task_rule("original kind", got=label, want=original_heading(orig))]
    kinds = [want] if want in ORIGINALS else [k for k, v in ORIGINALS.items() if ORIGINAL_OPENING + v["thing"] == label
                                              or (v.get("talk") and label in ORIGINAL_LABELS and label != ORIGINAL)]
    first: List[str] = []
    for k in kinds:
        spec = ORIGINALS[k]
        if spec.get("talk"):
            got = _talk_problems(stripped, at, stop)
            if not got:
                return []
            first = first or got
            continue
        got = _block(stripped, raw_lines, at, stop, spec["headers"], spec["must"], label, tg,
                     body=k not in WORDS_OPTIONAL) + _content_problems(stripped, at, stop, spec["words"], label)
        if not got:
            return []
        first = first or got
    return first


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
        if readycard.work_card(req):
            return "ready"              # the work an email asks for: a suggested task of its own (task_card)
        if readycard.marked(req) and readycard.email_item(req) and not readycard.schoolwork_of(req):
            if readycard.reply_only_if_held(req) and not readycard.draft_card(req):
                return "email own"
            return "email draft" if readycard.draft_card(req) else "email ready"
        from . import askcard as _ac
        if status.get("suggestion_id") and isinstance(status.get("offer"), dict) and not status.get(
                "suggestion_bundle") and _ac.offer_is_email(status["offer"]):
            return "email offer"
        if readycard.marked(req):
            if readycard.schoolwork_of(req):
                return "school"
            return "fix" if readycard.is_fix(req) else "ready"
    except Exception:  # noqa: BLE001 - an unknown kind keeps the rules every card keeps
        logger.debug("[cards] no kind for #%s", getattr(req, "id", 0), exc_info=True)
    from . import askcard
    if len([b for b in status.get("suggestion_bundle") or [] if isinstance(b, dict)]) > 1:
        return "offers"
    if status.get("suggestion_id") or status.get("goal_proposal"):
        return "suggestion"
    if status.get("confirm_start"):
        return "start"
    if status.get("access_request"):
        return "access"
    if askcard.waits_on_answer(req) or askcard.permission_question(req):
        return "question"
    if (status.get("confirm") or {}).get("tool") or status.get("held_message"):
        return HELD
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
        if kind == OFFERS:
            from . import askcard
            got = askcard.offers_card(list((req.status or {}).get("suggestion_bundle") or []), int(req.id), where,
                                      req=req)
            return got[0], got[1]
        if kind in CARD_TASK_KINDS:
            data = task_data(manager, req, kind, where)
            if data is not None:
                return task_card(data, where, req=req)[:2]
    except Exception as exc:  # noqa: BLE001 - the last-resort card below still goes
        logger.warning("[cards] #%s the card could not be built again (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
    return None


def task_data(manager: Any, req: Any, kind: str = "", where: str = "telegram") -> Optional[Dict[str, Any]]:
    """The record a suggested task's card is laid out from (task_card's data), assembled by code from the request's
    stored state: an offer's validated fields (askcard.offer_task_data) or work done first (readycard.task_data).
    None when there is none (an offers card is checked task by task, from its text)."""
    if req is None:
        return None
    kind = kind or kind_of(req)
    try:
        if kind == "suggestion":
            from . import askcard
            return askcard.offer_task_data(req, where)
        if kind in ("ready", "fix", "school"):
            from . import readycard
            return readycard.task_data(req, manager=manager, where=where)
        if kind == HELD:
            from . import approvalcard
            return approvalcard.data(req, manager=manager, where=where)
    except Exception:  # noqa: BLE001 - the card is checked against its specification alone
        logger.debug("[cards] #%s no task record", getattr(req, "id", 0), exc_info=True)
    return None


def _plain_parts(text: str) -> str:
    """A card's text with what the check refuses on every card taken out: quoted blocks become plain lines, "📎"
    lines go."""
    t = _tg()
    s = str(text or "")
    for c in (t.QUOTE_START, t.QUOTE_END, t.BLOCK[0], t.BLOCK[1]):
        s = s.replace(c, "")
    s = re.sub(r"<\s*/?\s*blockquote[^>]*>", "", s, flags=re.I)
    rows = s.split("\n")
    for at, stop in reversed(permission_blocks([t.visible(ln) for ln in rows])):
        del rows[at:stop + 1]
    for i in sorted({i for i, _rule in _original_faults([t.visible(ln).strip() for ln in rows])}, reverse=True):
        del rows[i]
    s = "\n".join(rows)
    return "\n".join(ln for ln in s.split("\n") if not t.visible(ln).lstrip().startswith(CLIP))


# -- the card when no built card keeps the rules -------------------------------------------------------------------
#
# The owner, 2026-12-24, of an approval whose body was the check's own sentence, with Edit and Skip and no way to approve
# it: "legitimately what am i supposed to do with this?" So what the check says goes to the log only. The card that
# stands in is built by code from the held call itself (approvalcard.plain_call): what would be done in plain words and its
# arguments as labelled lines, with the write's own button, Edit and Skip.

# What the check says that is not in a table of rules (TASK_RULES, REPLY_RULES, RECORD_RULES), "{}" for a value.
# tests/test_refused_card_usable.py holds this to every sentence the check's functions can say.
CHECK_SAYS = (
    "no header", "a quoted block", "a text file attached ({})", "an identifier", "more than one message long", "no button",
    "a write requested for an unconfirmed item without {}", "a write requested for an unconfirmed sender's email without {}",
    "header not bold", "a Yes, No, Approve, Reject or Allow button", "a 📎 line",
    "no {} block though an approved write was carried out", "no source line", "no {} label",
    "no {} heading over the steps", "the response labelled {}, not {}", "a section said twice", "the {} label not bold",
    "sections out of order", "more than {} note lines", "the {} section is not numbered steps",
    "no words under the {} heading", "no words under the {} label", "'Sent' used in the {} block",
    "an unknown header line {} in the {} block", "the {} header not bold in the {} block", "no {} line in the {} block",
    "header lines out of order in the {} block", "header lines not consecutive in the {} block", "no body in the {} block",
    "buttons not ending in Edit, Skip", "Send not before Draft", "a More button on a card that shows everything",
    "no write among the buttons and no line saying why", "a Draft reply with no Send or Draft and no line saying why",
    "a write button with nothing saying what it does ({})", "what a write would do, with no button for it",
    "a bare Save action has no outgoing destination", "action button is not derived from this record",
)
SHOWN_CHECK = "the check's own words on the card"


@functools.lru_cache(maxsize=1)
def _check_says_re() -> "re.Pattern[str]":
    says = CHECK_SAYS + (SHOWN_CHECK,) + tuple(TASK_RULES.values()) + tuple(REPLY_RULES.values()) + tuple(
        RECORD_RULES.values())
    return re.compile("(?:task \\d+: )?(?:" + "|".join(
        ".+?".join(re.escape(p) for p in re.split(r"\{[^{}]*\}", x)) for x in says) + ")")


def check_words(text: Any) -> List[str]:
    """The lines of a card that are the check's own words ("no 'Repository' line in the 'I would merge' block"), alone,
    as a note or after "Could not be shown:". A person's words that quote one mid-line are not."""
    out = []
    for line in _visible(str(text or "")).split("\n"):
        said = re.sub(r"^(?:Could not be shown|Note):\s*", "", line.strip())
        if said and _check_says_re().fullmatch(said.split("; ")[0].strip()):
            out.append(line.strip())
    return out


def _writes_of(data: Dict[str, Any], buttons: Any, req: Any, rid: int, call: Dict[str, Any], kind: str
               ) -> List[Dict[str, str]]:
    """The buttons that carry out what a card asks: its record's, else the ones it came with, else its held call's own,
    else its offer's. Never a fold (More), Edit or Skip."""
    from . import askcard, writekinds
    offer = (getattr(req, "status", None) or {}).get("offer")
    if kind in ("suggestion", "email offer"):
        return writekinds.record_buttons(offer or {}, rid)
    if kind in ("ready", "fix", "school") and req is not None:
        return writekinds.record_buttons({}, rid, req=req)
    got = [{"text": str(w["label"]), "callback_data": str(w["data"])} for w in data.get("writes") or []
           if isinstance(w, dict) and w.get("label") and w.get("data")]
    if not got or kind == OFFERS:           # several offers: each one's own button, as the card came
        got = [b for row in buttons or [] if isinstance(row, list) for b in row if isinstance(b, dict) and b.get("text")
               and str(b["text"]) not in (EDIT, SKIP) and not str(b["text"]).startswith(("More", "Hide"))
               and (kind in ("access", "question", "start") or str(b["text"]) not in writekinds.BANNED)] or got
    if not got and call:
        try:
            label = askcard.action_verb(req, held=True, call=call)
        except Exception:  # noqa: BLE001 - the write's own name, else Run
            label = writekinds.label(writekinds.of_call(str(call.get("tool") or ""), call.get("args") or {}))
        got = [{"text": label if label and label not in writekinds.BANNED else "Run", "callback_data": f"ask:{rid}:yes"}]
    if not got and SPECS.get(kind, {}).get("buttons") != "none" and kind != "question":
        offer = (getattr(req, "status", None) or {}).get("offer") or {}
        kinds = askcard.offer_actions(offer) if offer else []
        got = writekinds.action_buttons(rid, kinds) or [{"text": writekinds.LABELS["start"],
                                                         "callback_data": f"ask:{rid}:yes"}]
    return got


def last_resort(manager: Any, req: Any, kind: str, where: str, problems: List[str], *, text: str = "",
                buttons: Any = None) -> Tuple[str, Optional[list]]:
    """The card when no built card keeps the rules, so he can always tell what he is asked and answer it: for a held call,
    what it would do in plain words and its arguments as labelled lines (approvalcard.plain_call); for any other card, its
    own words with what may not be shown left out. Its own write buttons, then Edit and Skip. What the check found wrong is
    in the log only, never here. `text`, `buttons`: the card that was refused."""
    from . import approvalcard, askcard, cardids, cardrules, cardtemplates, ownertext
    rid = int(getattr(req, "id", 0) or 0)

    def guard(value: Any) -> str:
        return cardids.guard(str(value or ""), req, where="card") if req is not None else str(value or "")

    def masked(value: Any) -> str:
        # Never a line gone without a word: an identifier no name stands for is said as one.
        out_ = guard(value)
        for at, stop, _id in reversed(cardids.find(out_)):
            out_ = out_[:at] + "(an internal reference)" + out_[stop:]
        return out_

    def clean(value: str) -> bool:
        return bool(_visible(value).strip()) and not cardids.find(_visible(value)) and not check_words(value)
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
        for change in ({}, {"original": None, "response": None, "missing": "", "steps": [], "earlier": []}):
            data.update(change)
            try:
                made, row = email_card(data, where, req=req)
            except Exception:  # noqa: BLE001 - the held call still says what it is
                break
            writes = [b for r in row or [] for b in r if b.get("text") not in (EDIT, SKIP)]
            if not validate(kind, made, row, done=_carried_out(req), unconfirmed=_unconfirmed(req)) and (
                    writes or where != "telegram" or SPECS[kind]["buttons"] == "none"):
                return made, row
    elif is_task_kind(kind):
        data = task_data(manager, req, kind if kind != OFFERS else "suggestion", where) or {}
    call: Dict[str, Any] = {}
    said: Dict[str, Any] = {}
    if req is not None and kind not in ("card", "result", "notice", "question", "start", "access"):
        call = approvalcard.call_of(req)
        said = approvalcard.plain_call(req, call, manager) if call else {}
    summary = re.sub(r"#\d+", "", ownertext.one_line(guard(getattr(req, "summary", "")))).strip()
    parts: List[str] = []
    if said or is_task_kind(kind) or kind in SUGGESTED_EMAIL_KINDS:
        named = [a for a in (said.get("actions") or []) + list(data.get("actions") or []) + [
            (getattr(req, "status", None) or {}).get("offer_title") or "", summary] if clean(guard(a))]
        head = guard(cardtemplates.task_header(*named, req=req, kind="approval" if kind == HELD else "suggested task"))
        if cardrules.header_problem(head) or not clean(head):
            head = opening_for(kind) + "Review this change"
        action = head[len(opening_for(kind)):]
        head = action if kind in OWN_KINDS else head         # a card about his own email: no opening of its own
        parts = [_bold(head, where)]
        source = guard(ownertext.one_line(str(data.get("source") or "")))
        if not source and call:
            try:
                source = guard(approvalcard.came_from(req, call, manager)["source"])
            except Exception:  # noqa: BLE001 - what set it off is left out
                source = ""
        line = f"↩ {source if source and clean(source) else approvalcard.FALLBACK_SOURCE}"
        parts.append((ownertext.TRIGGER + _italic(line, where)) if where == "telegram" else line)
        lines = said.get("lines") or write_lines([ownertext.one_line(str(x)) for b in data.get("will_do") or []
                                                  for x in (b if isinstance(b, (list, tuple)) else [b])]) or [
            f"{WHAT}: {ownertext.one_line(str(named[0] if named else action))}"]
        phrase = ""
        try:
            from . import writekinds
            phrase = phrase_of(writekinds.of_call(str(call.get("tool") or ""), call.get("args") or {},
                                                  str(call.get("kind") or ""))) if call else ""
        except Exception:  # noqa: BLE001
            logger.debug("[cards] #%s no phrase", rid, exc_info=True)
        phrase = phrase or WOULD["change"]
        body = []
        for x in (masked(x) for x in lines):
            if not clean(x):
                continue
            label, _, words = x.partition(": ")
            if _too_long(x):
                from . import outline
                body += [_bold(f"{label}:", where)] + [outline.BULLET + s for s in _short_lines(words)]
            else:
                body.append(_bold(f"{label}:", where) + " " + words)
        parts.append(_bold(phrase, where) + "\n\n" + "\n".join(body or [_bold(f"{WHAT}:", where) + " " + action]))
        files = [f for f in map(masked, said.get("files") or list(data.get("files") or [])) if clean(f)]
        if files:
            parts.append("\n".join(_bold(f"{FILE}:", where) + " " + f for f in files))
        if _unconfirmed(req):
            parts.append(_italic(note_line(SENDER_UNKNOWN), where))
    else:
        # A question, an access ask, a result: its own words, without the lines that may not be shown.
        rows = [masked(ln) for ln in _plain_parts(text).split("\n")]
        kept = re.sub(r"\n{3,}", "\n\n", "\n".join(ln for ln in rows if not _visible(ln).strip() or clean(ln))).strip("\n")
        asked = ownertext.one_line(masked(askcard.asked_question(req))) if kind == "question" and req is not None else ""
        head = next((x for x in (asked, summary) if x and clean(x)), "A card")
        parts = [kept] if _visible(kept).strip() else [_bold(head, where)]
    out = "\n\n".join(parts)
    if where != "telegram":
        return out, None
    if SPECS.get(kind, SPECS["card"])["buttons"] == "none":
        return out, [list(r) for r in buttons] if buttons else None
    row = _writes_of(data, buttons, req, rid, call, kind)
    row += [{"text": EDIT, "callback_data": f"ask:{rid}:edit"}] if data.get("edit", True) else []
    row += [{"text": SKIP, "callback_data": f"ask:{rid}:no"}]
    return out, _tg().fit_rows([row])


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


TOO_LONG = "more than one message long"


def continued(text: str, room: int = 0) -> List[str]:
    """A card as the messages it takes, in order: one, else cut between blocks, else between lines, else between
    sentences, every word in one of them. Its buttons go on the last (manager.send_to_approver). Never shortened."""
    from . import askcard, ownertext, plainout
    room = room or askcard.CARD_ROOM
    if _size(text) <= room:
        return [text]

    # Each bit with what stood before it: a block, a line of a block too long for one message, a sentence of such a line.
    bits: List[Tuple[str, str]] = []
    for block in str(text).split("\n\n"):
        lines = [block] if _size(block) <= room else block.split("\n")
        for n, line in enumerate(lines):
            whole = [line] if _size(line) <= room else [
                x for s in ownertext.split_outside_quotes(ownertext._SENTENCE_END_RE, line)
                for x in ([s] if _size(s) <= room else askcard._pieces(s, room))]
            bits += [(" " if k else "\n" if n else "\n\n", x) for k, x in enumerate(whole)]
    out: List[str] = []
    for join, bit in bits:
        if out and _size(out[-1] + join + bit) <= room:
            out[-1] += join + bit
        else:
            out.append(bit)
    # The last message, the one with the buttons, says something: the block before it comes along when it is a scrap.
    while len(out) > 1 and _size(out[-1]) < 300 and "\n\n" in out[-2]:
        out[-2], _, moved = out[-2].rpartition("\n\n")
        if _size(moved + "\n\n" + out[-1]) > room:
            out[-2] += "\n\n" + moved
            break
        out[-1] = moved + "\n\n" + out[-1]
    return [x for x in (plainout._balanced(p).strip("\n") for p in out) if _visible(x).strip()]


def action_problems(req: Any, buttons: Any, manager: Any = None) -> List[str]:
    """A suggestion's actions must be derivable from its own record, never renderer defaults."""
    from . import readycard, writekinds
    status = getattr(req, "status", None) or {}
    if req is None or not buttons or getattr(req, "state", "") not in ("pending", "suggested"):
        return []
    offer = status.get("offer")
    bundle = status.get("suggestion_bundle") or []
    if bundle:
        for row in buttons:
            for b in row:
                if b.get("text") in (EDIT, SKIP) or str(b.get("text") or "").startswith(("More", "Hide")):
                    continue
                match = re.fullmatch(r"ask:" + str(int(req.id)) + r":o(\d+)", b.get("callback_data") or "")
                index = int(match[1]) if match else len(bundle)
                actions = writekinds.record_buttons(bundle[index], int(req.id)) if index < len(bundle) else []
                if not actions or not str(b.get("text") or "").startswith(actions[0]["text"] + ": "):
                    return ["action button is not derived from this record"]
        return []
    if isinstance(offer, dict):
        expected = writekinds.record_buttons(offer, int(req.id))
    elif status.get("suggestion_id") and not status.get("goal_proposal"):
        expected = writekinds.record_buttons({}, int(req.id))
    elif readycard.marked(req) and not readycard.email_item(req):
        expected = writekinds.record_buttons({}, int(req.id), req=req, manager=manager)
    else:
        return []
    allowed = {(b["text"], b["callback_data"]) for b in expected}
    return ["action button is not derived from this record" for row in buttons for b in row
            if b.get("text") not in (EDIT, SKIP) and not str(b.get("text") or "").startswith(("More", "Hide"))
            and (b.get("text"), b.get("callback_data")) not in allowed]



def derived_only(req: Any, buttons: Any, manager: Any = None) -> Any:
    """The card's buttons with every action its own record does not derive taken off (action_problems), so no
    default or leftover action is ever sent. The card itself still goes, with its derived actions, Edit and Skip: a
    card is never lost to this check. Several offers on one card keep only the rows their own records derive."""
    if not buttons or not action_problems(req, buttons, manager):
        return buttons
    rid = int(getattr(req, "id", 0) or 0)
    kept = []
    for row in buttons:
        if not isinstance(row, list):
            kept.append(row)
            continue
        left = [b for b in row if not isinstance(b, dict) or not action_problems(req, [[b]], manager)]
        if left:
            kept.append(left)
    taken = [str(b.get("text") or "") for row in buttons if isinstance(row, list) for b in row
             if isinstance(b, dict) and not any(b is k for r in kept if isinstance(r, list) for k in r)]
    logger.warning("[cards] #%s action button(s) its record does not derive were taken off: %s", rid,
                   ", ".join(taken))
    return kept

def as_sent(req: Any, text: str, buttons: Any) -> str:
    """The words of a card the console shows, as the check sends them: a kind laid out again from its own words
    (gate/ownergate.py) reads the same there as on Telegram."""
    kind = kind_of(req)
    if kind not in ownergate.KINDS or str(getattr(req, "state", "") or "") not in (
            "pending", "suggested", "goal_asked", "asked", "goal_proposed"):
        return text
    return text if not validate(kind, text, buttons or []) else ownergate.relay(text, kind, buttons=buttons)


def checked(manager: Any, req: Any, text: str, buttons: Any = None, files: Optional[List[str]] = None, *,
            where: str = "telegram", kind: str = "") -> Tuple[str, Any, List[str]]:
    """THE check every card passes before it is sent: (the card to send, its buttons, its files). A card that keeps
    every rule of its kind goes as it is. One that breaks any is never sent as it is: it is built again by the
    builder from the request's stored data and checked again; if that fails too, the failure is logged with the
    rules broken and what the card asks is said from the held call itself, with its own buttons (last_resort).
    Text files never go."""
    kind = kind or kind_of(req)
    rid = int(getattr(req, "id", 0) or 0)
    kept_files = [f for f in (files or []) if not text_file(f)]
    if len(kept_files) != len(files or []):
        logger.warning("[cards] #%s text files not sent: %s", rid,
                       ", ".join(os.path.basename(str(f)) for f in files or [] if text_file(f)))
    if not is_email_kind(kind) and req is not None and str(getattr(req, "state", "") or "") not in (
            "pending", "suggested", "goal_asked", "asked", "goal_proposed"):
        kind = "card"           # an ask already answered (a drafted card goes out settled): no button to tap
    buttons = derived_only(req, buttons, manager) if where == "telegram" else buttons
    marks = (buttons or []) if where == "telegram" else None
    done = _carried_out(req) if is_email_kind(kind) else False
    record, held = _record_of(manager, req, kind)
    unsure = _unconfirmed(req) if is_email_kind(kind) or kind in ("ready", "fix", "school") else False
    reply = reply_of(manager, req)
    task = task_data(manager, req, kind, where) if is_task_kind(kind) and kind != OFFERS else None
    problems = validate(kind, text, marks, files, done=done, record=record, held=held, unconfirmed=unsure,
                        reply=reply, task=task)
    problems = [p for p in problems if p != TOO_LONG]       # it goes on over several messages (continued)
    if req is None and kind not in ownergate.KINDS:
        problems = [p for p in problems if p not in ownergate.card_problems(text)]      # words with no request: sent exact
    if problems and where == "telegram" and set(problems) == set(ownergate.card_problems(text)) and \
            kind not in ownergate.KINDS:
        # Only a line that stands bare, a long value or a direction: that line is put right, and the card is its own.
        tidy = ownergate.card_tidied(text)
        left = validate(kind, tidy, marks, files, done=done, record=record, held=held, unconfirmed=unsure, reply=reply,
                        task=task)
        if not [p for p in left if p != TOO_LONG]:
            logger.info("[cards] #%s lines put right: %s", rid, "; ".join(problems))
            return tidy, buttons, kept_files
    if not problems:
        return text, buttons, kept_files
    never = [p for p in problems if p in (TASK_RULES["to himself"], TASK_RULES["reaction"])]
    if never:
        # No layout makes this a card he should see: it is not sent at all (gate/ownchat.py).
        logger.warning("[cards] #%s card refused: %s", rid, "; ".join(never))
        raise CardRefused(rid, never)
    logger.warning("[cards] #%s card broke its rules (%s): built again", rid, "; ".join(problems))
    again = _rebuild(manager, req, kind, where) if req is not None else None
    if again is None and kind in ownergate.KINDS and where == "telegram":
        # A kind of message with no record of its own to build from: laid out again from its own words, every one kept.
        again = (ownergate.relay(text, kind, buttons=buttons), buttons)
    if again is None and not is_email_kind(kind) and reply is None:
        # No builder for this kind yet: the parts every card refuses are taken out of it.
        again = (_plain_parts(text), buttons if where == "telegram" else None)
    if again is not None:
        second = validate(kind, again[0], (again[1] or []) if where == "telegram" else None, kept_files, done=done,
                          record=record, held=held, unconfirmed=unsure, reply=reply, task=task)
        second = [p for p in second if p != TOO_LONG]
        if not second:
            return again[0], (derived_only(req, again[1], manager) if where == "telegram" else buttons), kept_files
        problems = second
    logger.warning("[cards] #%s: card refused: %s", rid, "; ".join(problems))
    text2, buttons2 = last_resort(manager, req, kind, where, problems, text=text, buttons=buttons)
    buttons2 = derived_only(req, buttons2, manager) if where == "telegram" else buttons2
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


class CardRefused(ValueError):
    """A card that is never shown, whatever its layout: what it asks is not his to be asked."""
    def __init__(self, rid: int, problems: Sequence[str]) -> None:
        super().__init__(f"card refused for request {rid}: {'; '.join(problems)}")
        self.rid, self.problems = rid, list(problems)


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
    ch = channels.of_offer(offer)
    if channels.is_chat(ch):
        said = [m for m in (orig or {}).get("messages") or [] if isinstance(m, dict)]
        words = "\n".join(str(m.get("text") or "") for m in said) or str(first.get("says") or words)
        return {"label": original_label(ch), "channel": ch.key, "from": who, "to": to or who, "when": when,
                "original": words, "response": channels.fit(ch, resp), "bundled": False}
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


def _chat_reply_problems(ch: channels.Channel, text: str, reply: Dict[str, Any], body: str) -> List[str]:
    """The reply rules of a card that answers a chat message, in its channel's own form: the original under its heading,
    who wrote it and when on its lines, and the message whole under what I would do with it."""
    out = [reply_rule("bad draft", problem=p) for p in channels.form_problems(ch, reply.get("response"), "draft")]
    lines = [ln.strip() for ln in _visible(str(text or "")).split("\n")]
    if any(ln.lstrip("0123456789. ").startswith(COULD_NOT_PREPARE) for ln in lines):
        out.append(reply_rule("could not prepare"))
    o, o_end = _section(lines, ORIGINAL_LABELS)
    if o is None:
        out.append(reply_rule("no original shown"))
    else:
        block = lines[o + 1:o_end]
        who = " ".join(str(reply.get("from") or "").split())
        if lines[o] != original_label(ch):
            out.append(reply_rule("original label", got=lines[o], want=original_label(ch)))
        said = next((m.group("who") for m in map(_TALK_RE.match, block) if m), "")
        if generic_sender(who) or generic_sender(said):
            out.append(reply_rule("generic sender", who=said or who))
        elif not any(_norm_words(n) in _norm_words(who) for n in [said]):
            out.append(reply_rule("no sender", who=who))
        if str(reply.get("when") or "").strip() and not re.match(rf"^[^:\n]*, {_TIME}: ", block[0] if block else ""):
            out.append(reply_rule("no when"))
        first = _norm_words(_first_line(reply.get("original")))[:60]
        if first and first not in _norm_words(" ".join(block)):
            out.append(reply_rule("original words"))
    r, r_end = _section(lines, (WOULD[ch.answer],))
    if r is None:
        out.append(reply_rule("no draft shown"))
    elif body.strip():
        first = _norm_words(_first_line(body))[:60]
        if first and first not in _norm_words(" ".join(lines[r + 1:r_end])):
            out.append(reply_rule("draft words"))
    return out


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
        out.extend(reply_rule("bad draft", problem=p) for p in replydraft.problems(
            resp, name="draft", channel=channels.get(reply.get("channel"))))
    original = str(reply.get("original") or "")
    if not original.strip():
        out.append(reply_rule("no original"))
    recipient = " ".join(str(reply.get("to") or "").split())
    if not recipient:
        out.append(reply_rule("no recipient"))
    ch = channels.get(reply.get("channel"))
    if channels.is_chat(ch) and str(kind or "") in TASK_KINDS:
        return out + _chat_reply_problems(ch, text, reply, body)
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
    r = _response_heading(lines)
    r_end = next((j for j in range(r + 1, len(lines)) if lines[j] in set(SECTION_LABELS)), len(lines)) \
        if r is not None else len(lines)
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
    # A card that takes several messages is checked whole: the one with its buttons is its last part.
    problems = reply_problems(kind, str((meta or {}).get("_card_text") or text), reply)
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
