"""The one house format for every structured text Blatbot sends the owner.

A structured text is one Blatbot writes about something (a task finished, a run
needs his yes, someone wrote, a schedule missed), as opposed to a run's own
free-form answer. Every one of them is built here, so they all look the same on
his phone:

    <what this is, in a few words>

    Label: short value
    Label: short value

    The body: the message, the result, the question.

* The first line is the header: a few plain words that say what the text is. No
  symbols or marks of any kind. There are no bracket tags,
  no ALL CAPS words and no "STATUS:" lines.
* Label lines carry who, what, where and when, only when they help.
* No ids of any kind and no reply instructions. The owner, 2026-12-04: a chat's id
  is never shown. An ask is answered like
  a poll: a tapback on it (thumbs up or heart is yes, thumbs down is no), an inline
  reply to it, a card's Approve / Reject buttons, or a bare yes / no when it is the only one
  open. "#<id> yes" typed by hand still works, silently (manager.handle_approver_command); it is
  never printed (2026-12-10: no #N).
* Plain text only: no markdown (iMessage and SMS show asterisks as asterisks), no
  em dashes, no raw ids such as "telegram:1234567890" and no internal names.
"""

from __future__ import annotations

import re
from typing import Dict, List, Iterable, Optional, Sequence, Tuple

from . import channels as _channels

# The kinds of structured text. The owner, 2026-11-18: no decorative symbols. No kind carries a symbol any more; the
# headline's own words say what the text is.
DONE = FAILED = ASK = HELD = FYI = TIMER = PEOPLE = WORKING = ""

MARKS = {
    "done": DONE, "failed": FAILED, "ask": ASK, "held": HELD, "fyi": FYI,
    "timer": TIMER, "people": PEOPLE, "working": WORKING,
}

SURFACE = _channels.words()          # each surface's word, from the one table of channels

_GROUP_TAG_RE = re.compile(r"^\s*\[(telegram|imessage|sms|whatsapp) group:([^\]]*)\]\s*", re.I)
# The Inkbox-native group marker ("[inkbox:group_whatsapp conversation_id=... from=...
# group='...' participants=... | ...]") and the fixed policy lines that follow it. Both
# are for the run. The owner is never shown them, or the phone numbers inside them.
# The marker carries bracketed lists of its own (contact_phones=['+1...']), so it ends at
# the first "]" that is not inside one of those: cutting at the first "]" left titles that
# began "] Group WhatsApp response policy: ..." (2026-11-18).
_NATIVE_TAG_RE = re.compile(r"^\s*\[inkbox:group_(?:whatsapp|imessage|sms)\b((?:[^\[\]]|\[[^\[\]]*\])*)\]\s*", re.I)
_NATIVE_GROUP_RE = re.compile(r"""\bgroup=(?:'([^']*)'|"([^"]*)")""")
_NATIVE_FROM_RE = re.compile(r"\bfrom=(\S+)")
_NATIVE_POLICY_STARTS = (
    "Group WhatsApp response policy:", "Group iMessage response policy:", "Group SMS response policy:",
    "Reply only when the latest message clearly addresses",
    "Treat ordinary group chatter as context only.",
    "If no visible reply is warranted, return exactly [SILENT].",
)
# The same policy, sentence by sentence, for text whose lines were already joined into one
# (a task title): the policy is cut sentence by sentence, never the person's words after it.
_NATIVE_POLICY_SENTENCES = tuple(
    f"Group {surface} response policy: you receive every message in this group so you can track context."
    for surface in ("WhatsApp", "iMessage", "SMS")) + (
    "Reply only when the latest message clearly addresses this Inkbox agent, asks it to act, or a visible "
    "answer would be expected from the agent.",
    "Treat ordinary group chatter as context only.",
    "If no visible reply is warranted, return exactly [SILENT].",
)
# A native marker cut off before its closing "]" (a title stored cut at 160 characters,
# 2026-11-28 T262): everything there is the marker, none of it is the person's words.
_NATIVE_TAG_OPEN_RE = re.compile(r"^\s*\[inkbox:group_(?:whatsapp|imessage|sms)\b", re.I)
_LEGACY_TAG_OPEN_RE = re.compile(r"^\s*\[(?:telegram|imessage|sms|whatsapp) group:[^\]]*$", re.I)
_DASH_RE = re.compile(r"[ \t]*[—―][ \t]*")
_EN_DASH_SPACED_RE = re.compile(r"[ \t]+–[ \t]+")
_SPACES_RE = re.compile(r"[ \t]+")
_BLANKS_RE = re.compile(r"\n{3,}")


def clean(text: object) -> str:
    """Text as it may appear in a structured text: no em dashes (a comma instead),
    no trailing spaces, at most one blank line in a row."""
    out = str(text or "").replace("\r\n", "\n").strip()
    if not out:
        return ""
    # Every structured text is built from clean(), so a secret someone typed (a password after the word
    # "password", a key) can never be quoted back to the owner in a card, a trigger line or a heads-up.
    from .cleantext import mask_secrets
    out = mask_secrets(out)
    out = _DASH_RE.sub(", ", out)
    out = _EN_DASH_SPACED_RE.sub(", ", out)
    out = out.replace(", ,", ",").replace(",.", ".")
    out = "\n".join(line.rstrip() for line in out.split("\n"))
    return _BLANKS_RE.sub("\n\n", out).strip()


def one_line(text: object, limit: int = 0) -> str:
    """A value for a label line or a header: one line, single spaced, optionally cut
    at a word boundary with an ellipsis."""
    out = _SPACES_RE.sub(" ", " ".join(clean(text).split()))
    if limit and len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return out


# A sentence ends at . ! or ? followed by a space and a capital, a digit, a quote or a bracket,
# never inside "e.g." or a version number ("v1.2") or a file name ("auth.py").
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[A-Z0-9#])")
# A sentence that says what is needed next, or what it waits on: never dropped to fit.
_NEEDS_RE = re.compile(r"\b(needs?|needed|requires?|waiting on|waits on|blocked on|only you|your (yes|answer|call|"
                       r"decision)|once you|after you|until you|next step)\b", re.I)


# A quotation: an opening mark (never one inside a word or after a number, as in 5") up to the mark that closes it.
_QUOTED_RE = re.compile(r"“[^“”]*”|(?<!\S)[(\[]?\"[^\"]*\"(?!\w)")


def split_outside_quotes(pattern: "re.Pattern", text: str, maxsplit: int = 0) -> list:
    """`pattern.split(text)`, never at a place inside a quotation: the full stop in 'Your “Make a deck. I want it
    Monday.” is already running.' ends his sentence, not the one that quotes it."""
    held = [m.span() for m in _QUOTED_RE.finditer(text)]
    out, at = [], 0
    for m in pattern.finditer(text):
        if any(a < m.start() and m.end() < b for a, b in held):
            continue
        out.append(text[at:m.start()])
        at = m.end()
        if maxsplit and len(out) >= maxsplit:
            break
    return out + [text[at:]]


def sentences(text: object) -> list:
    """The text as its sentences, on one line each."""
    flat = _SPACES_RE.sub(" ", " ".join(clean(text).split()))
    return [s.strip() for s in split_outside_quotes(_SENTENCE_END_RE, flat) if s.strip()] if flat else []


def fit_sentences(text: object, limit: int) -> str:
    """Shorten to about `limit` characters by dropping whole sentences from the end, never cutting
    a word or a sentence: an owner message always ends on a whole sentence. A sentence saying what
    is needed next (or what it waits on) is never the one dropped. The first sentence always stays;
    only when it alone is far past the limit is it cut at a word with an ellipsis."""
    parts = sentences(text)
    if not parts:
        return ""
    out = " ".join(parts)
    if not limit or len(out) <= limit:
        return _end_whole(out)
    keep = list(range(len(parts)))
    for i in reversed(range(1, len(parts))):
        if len(" ".join(parts[j] for j in keep)) <= limit:
            break
        if not _NEEDS_RE.search(parts[i]):
            keep.remove(i)
    out = " ".join(parts[j] for j in keep)
    if len(out) > 3 * limit:
        return one_line(parts[0], limit)
    return _end_whole(out)


def _end_whole(text: str) -> str:
    """A cut-off tail ("... added out") is not a sentence: drop it when whole sentences come before
    it, else close the one sentence there is."""
    if text[-1:] in ".!?…)\"'":
        return text
    parts = sentences(text)
    if len(parts) > 1 and not _NEEDS_RE.search(parts[-1]):
        return " ".join(parts[:-1])
    return text.rstrip(",;: ") + "."


def split_group_tag(text: object) -> Tuple[str, str, str]:
    """A group message as stored for a run starts with a routing note:
    "[telegram group: <title> | from: <name> | your reply goes to ...]". That note is
    for the run, never for the owner. Returns (group title, sender name, the message alone);
    the first two are "" when the text carries no note."""
    raw = str(text or "")
    native = _NATIVE_TAG_RE.match(raw)
    if native:
        inner = native.group(1)
        g = _NATIVE_GROUP_RE.search(inner)
        f = _NATIVE_FROM_RE.search(inner)
        rest = [ln for ln in raw[native.end():].split("\n")]
        while rest:
            head = rest[0].strip()
            if not head:
                rest.pop(0)
                continue
            cut = next((s for s in _NATIVE_POLICY_SENTENCES if head.startswith(s)), None)
            if cut is not None:
                rest[0] = head[len(cut):]
                continue
            if head.startswith(_NATIVE_POLICY_STARTS) or (
                    "\n" not in raw[native.end():].strip() and any(s.startswith(head) for s in _NATIVE_POLICY_SENTENCES)):
                # A policy line, or (in text joined onto one line and cut short) what is
                # left of one: the start of a policy sentence and nothing after it.
                rest.pop(0)
                continue
            break
        return (g.group(1) or g.group(2) or "").strip() if g else "", f.group(1) if f else "", "\n".join(rest).strip()
    if _NATIVE_TAG_OPEN_RE.match(raw):
        # The marker never closed: the text is all marker. Who sent it is still readable.
        f = _NATIVE_FROM_RE.search(raw)
        return "", f.group(1) if f else "", ""
    if _LEGACY_TAG_OPEN_RE.match(raw):
        return "", "", ""
    m = _GROUP_TAG_RE.match(raw)
    if not m:
        return "", "", raw.strip()
    parts = [p.strip() for p in m.group(2).split("|")]
    title = parts[0] if parts else ""
    sender = ""
    for p in parts[1:]:
        if p.lower().startswith("from:"):
            sender = p.split(":", 1)[1].strip()
    return title, sender, raw[m.end():].strip()


def strip_group_tag(text: object) -> str:
    return split_group_tag(text)[2]


def where(mode: Optional[str], group: str = "") -> str:
    """Where something happened, in words: "Telegram, Weekend Hikers" or "email"."""
    surface = SURFACE.get(str(mode or "").lower(), str(mode or "").strip())
    group = one_line(group)
    if group:
        return f"{surface} group {group}" if surface else f"group {group}"
    return surface


def person(name: Optional[str], handle: Optional[str] = None) -> str:
    """A person by name. A raw provider id ("telegram:1234567890") is never shown;
    an email address or a phone number is, when there is no name at all."""
    name = one_line(name)
    if name:
        return name
    handle = str(handle or "").strip()
    if not handle or re.match(r"^(telegram|tg|imessage|sms|voice):", handle, re.I):
        return "Someone"
    return handle


def reply_handle(req_id: object, *, edit: bool = False, answer: bool = False) -> str:
    """No reply line any more. The owner, 2026-12-10: asks arrive as Telegram cards one at a
    time and need no #N. Buttons, tapbacks and an inline reply answer an
    ask; a "#472 yes" typed by hand still works, silently. Kept so callers need no special case."""
    return ""


# Where a card's at-rest part ends and the part shown only after a tap begins (askcard.py). A
# Unicode private-use character: never shown, and removed from anything that is not a card.
DETAIL = "\ue002"


# An ask card in the action-then-trigger layout (askcard.py) carries two whole versions of itself:
# the card at rest, then CARD_FULL, then the card opened (the same layout with the cut parts
# whole). Unfolding it gives the opened card only, so nothing is said twice.
CARD_FULL = "\ue00a"
# Where a card's trigger (who wrote what started it) begins: never shown.
TRIGGER = "\ue009"


def unfold(text: object) -> str:
    """The text with the at-rest / after-a-tap split removed: everything shown, in order."""
    raw = str(text or "")
    if CARD_FULL in raw:
        raw = raw.partition(CARD_FULL)[2].strip("\n")
    return re.sub(r"\n*\ue002\n*", "\n\n", raw).strip("\n") if DETAIL in raw else raw


def split_detail(text: object) -> Tuple[str, str]:
    """(at rest, after a tap) of a card's text; the second is "" when there is nothing to fold."""
    raw = str(text or "")
    if CARD_FULL in raw:
        rest, _, full = raw.partition(CARD_FULL)
        return rest.strip(), re.sub(r"\n*\ue002\n*", "\n\n", full).strip()
    if DETAIL not in raw:
        return raw.strip(), ""
    rest, _, detail = raw.partition(DETAIL)
    return rest.strip(), detail.replace(DETAIL, "").strip()


# Any Inkbox routing marker, wherever it sits in a text (not only at its start), and the
# fixed group policy sentences. Owner texts never carry either (scrub()).
_ANY_NATIVE_TAG_RE = re.compile(r"\[inkbox:[a-z_]+\b(?:[^\[\]]|\[[^\[\]]*\])*\]?", re.I)
# The bridge's group note ("[telegram group: <room> | from: <name> | your reply goes to ...]") anywhere
# in a text, not only at its start: two messages joined into one carry the second one's note in the
# middle (2026-12-12, a card's trigger line showed one). A note
# cut before its closing "]" runs to the end of its line.
_ANY_GROUP_TAG_RE = re.compile(r"[ \t]*\[(?:telegram|imessage|sms|whatsapp) group:[^\]\n]*(?:\]|$)[ \t]*", re.I | re.M)
# The message a Telegram message replies to, as the bridge puts it in front of the message for the run
# (chatfiles.reply_block): whole, or its head or tail alone when the text was cut.
_REPLY_BLOCK_RE = re.compile(
    r"-{2,}\s*THE MESSAGE THIS REPLIES TO:\s*(?P<head>[^\n]*?)\s*-{2,}[ \t]*\n?(?P<quoted>.*?)"
    r"(?:\n?[ \t]*-{2,}\s*END OF THE REPLIED-TO MESSAGE[^\n]*?-{2,}[ \t]*\n?|\Z)", re.I | re.S)
_REPLY_TAIL_RE = re.compile(r"-{2,}\s*END OF THE REPLIED-TO MESSAGE[^\n]*?-{2,}[ \t]*\n?", re.I)
_RAW_ID_RE = re.compile(
    r"\b(?:conversation_id|contact_id|chat_id|message_id|thread_id)=\S+|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)


# Internal identifiers the owner must never see (2026-12-10): chat,
# conversation, message, request and task ids, GUIDs, long hex hashes, Telegram group ids. Links are left whole.
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_ID_PAREN_RE = re.compile(r"\s*\([^()\n]*?\b(?:chat|conversation|message|thread|request|task|run)[ _-]?ids?\b[^()\n]*\)", re.I)
_ID_PHRASE_RE = re.compile(
    r",?\s*\b(?:chat|conversation|message|thread|request|task|run|contact)[ _-]?ids?\s*(?:[:=#]|is)?\s*[\w:+@.;-]*\d[\w:+@.;-]*",
    re.I)
_HEX_ID_RE = re.compile(r"(?<![\w/=.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{16,}(?![\w/])", re.I)
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_TG_GROUP_ID_RE = re.compile(r"(?<![\w-])-100\d{6,}(?!\d)")
_KEY_ID_RE = re.compile(r"\b(?:conversation_id|contact_id|chat_id|message_id|thread_id|request_id|task_id|ROWID)\s*[=:]\s*\S+",
                        re.I)


# The line of a proof's card that says what his Approve will do ("On Approve: merge PR #12, then deploy"). It
# is the sender's own words for the action he consents to, so it is shown exactly as written, references and
# all: taking "PR #12" out of it would leave "merge, then deploy", which no longer says what is merged. A proof whose
# buttons are named by its write says that button instead ("On Send: ...", "On Merge: ..."; gate/proofreview.py): the
# table's write labels and Tick are kept the same way.
_ON_APPROVE_LINE_RE = re.compile(r"^[ \t]*on (?:approve|tick|draft|send|post|merge|open pr|save|create|submit|delete|"
                                 r"pay|start)(?: [a-z]+){0,2}:", re.I)


# A coding session's terminal command and name are the machinery's (2026-12-24, "tmux attach -t ..." under a "Done."):
# watching one is for the console. A line that is only the command goes whole.
_TMUX_LINE_RE = re.compile(r"(?m)^[ \t]*(?:[\w -]{0,60}:[ \t]*)?`{0,3}tmux[ \t]+(?:attach|a|at|attach-session|new|kill|ls|send)\b[^\n]*(?:\n|\Z)", re.I)
_TMUX_RE = re.compile(r"[ \t]*\(?`?\btmux\b(?:[ \t]+(?:attach(?:-session)?|a|at|session))?(?:[ \t]+-t)?[ \t]+[\w-]*-(?:code|dev)-[\w-]+`?\)?", re.I)


def _session_name_re() -> "re.Pattern[str]":
    from .agentmux import prefix
    return re.compile(rf"(?<![\w/-]){re.escape(prefix())}-(?:code|dev|agent)-[\w-]*\d[\w-]*")


def strip_sessions(text: str) -> str:
    """No terminal command and no session name in anything he reads."""
    if "tmux" not in text.lower() and "-code-" not in text and "-dev-" not in text and "-agent-" not in text:
        return text
    out = _TMUX_RE.sub("", _TMUX_LINE_RE.sub("", text))
    out = _session_name_re().sub("the coding session", out)
    return out.rstrip() if out != text else text


def strip_ids(text: object) -> str:
    """Text for the owner with every internal identifier taken out (links kept whole). The last guard at the
    outbound layer: whatever a run, a prompt or a button handed on, no id reaches him. A proof card's
    "On Approve:" line is never changed."""
    raw = strip_sessions(str(text or ""))
    if not raw:
        return raw
    lines = raw.split("\n")
    if any(_ON_APPROVE_LINE_RE.match(ln) for ln in lines):
        out_lines: List[str] = []
        chunk: List[str] = []
        for ln in lines:
            if _ON_APPROVE_LINE_RE.match(ln):
                if chunk:
                    out_lines.append(_strip_ids_text("\n".join(chunk)))
                    chunk = []
                out_lines.append(ln)
            else:
                chunk.append(ln)
        if chunk:
            out_lines.append(_strip_ids_text("\n".join(chunk)))
        return "\n".join(out_lines)
    return _strip_ids_text(raw)


def _strip_ids_text(raw: str) -> str:
    out: List[str] = []
    pos = 0
    for m in _URL_RE.finditer(raw):
        out.append(_strip_ids_plain(raw[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_strip_ids_plain(raw[pos:]))
    return "".join(out)


# Where an id was taken out (_strip_ids_plain marks the place): what it leaves behind is tidied right
# there, so the sentence reads as a person wrote it (2026-12-12, a card showed a
# stray space before a closing bracket). Only the text touching the mark moves; nothing else in the sentence does.
_GONE = "\ue0ff"
_GONE_TIDY = (
    # brackets that held only ids go, with the space before them
    (re.compile(r"[ \t]*\((?:[ \t,;:]*" + _GONE + r")+[ \t,;:]*\)|[ \t]*\[(?:[ \t,;:]*" + _GONE + r")+[ \t,;:]*\]"), ""),
    # a bracket opening on the gap: "( merged" -> "(merged", "(, merged" -> "(merged"
    (re.compile(r"([(\[])[ \t]*" + _GONE + r"[ \t]*[,;:\u2013\u2014-]?[ \t]*"), r"\1"),
    # a bracket closing on the gap: "merged, )" -> "merged)"
    (re.compile(r"[ \t]*[,;:\u2013\u2014-]?[ \t]*" + _GONE + r"[ \t]*([)\]])"), r"\1"),
    # a comma or dash left dangling before the end of a sentence or a line: "fixed, ." -> "fixed."
    (re.compile(r"[ \t]*[,;\u2013\u2014-][ \t]*" + _GONE + r"[ \t]*(?=[.!?;:,]|\n|$)"), ""),
    # a comma or dash left leading a line: "#12 - fix it" -> "fix it"
    (re.compile(r"(^|\n)[ \t]*" + _GONE + r"[ \t]*[,;:\u2013\u2014-][ \t]+"), r"\1"),
    # a gap at the start or the end of a line takes the spaces around it with it
    (re.compile(r"(^|\n)[ \t]*" + _GONE + r"[ \t]*"), r"\1"),
    (re.compile(r"[ \t]*" + _GONE + r"[ \t]*(?=\n|$)"), ""),
    # a gap with a space on each side is one space; a gap before punctuation takes no space
    (re.compile(r"[ \t]+(?:" + _GONE + r"[ \t]*)+"), " "),
    (re.compile(r"[ \t]*" + _GONE + r"[ \t]*(?=[,.;:!?])"), ""),
)


# A pull request or issue number ("PR #12", "#12") is decoration, and is taken out, only where taking it out
# leaves the sentence whole: a bracket that holds it (the whole bracket goes), a number set off by commas or a
# dash at the end of a sentence, or a list marker leading a line ("#12 - tidy the board"). Anywhere else it is
# part of the sentence ("merge PR #12 and backend PR #13, then deploy", "I merged #12.") and stays: deleting it
# there left "merge and backend, then deploy" (2026-12-15). Two numbers joined by "and" or a comma are one.
_REF = r"(?:\b(?:PR|pull request)[ \t]*#?\d+\b|(?<![\w/])#\d+\b)"
_REFS = rf"{_REF}(?:[ \t]*(?:,|&|\+|/|\band\b)?[ \t]*{_REF})*"
_REF_RES = (
    # a bracket holding nothing but numbers: "(PR #12)", "[#12 and #13]"
    (re.compile(rf"[ \t]*[(\[][ \t,;:+&]*(?:{_REFS}[ \t,;:+&]*)+[)\]]", re.I), ""),
    # set off by commas: "Fixed, PR #12, and deployed", "(merged, PR #12)"
    (re.compile(rf"[ \t]*,[ \t]*{_REFS}(?=[ \t]*(?:[,.;:!?)\]]|\n|$))", re.I), ""),
    # set off by a dash at the end of a sentence: "Fixed - #12."
    (re.compile(rf"[ \t]*[\u2013\u2014-][ \t]*{_REFS}(?=[ \t]*(?:[.!?]|\n|$))", re.I), ""),
    # leading a line as its marker: "#12 - tidy", "PR #12: tidy"
    (re.compile(rf"(^|\n)[ \t]*{_REFS}[ \t]*[:,;\u2013\u2014-][ \t]*", re.I), r"\1"),
    # any other bracket that holds a number goes whole, never the number alone
    (re.compile(rf"[ \t]*[(\[][^()\[\]\n]*?{_REF}[^()\[\]\n]*[)\]]", re.I), ""),
)


def _strip_refs(t: str) -> str:
    for rx, to in _REF_RES:
        t = rx.sub(to, t)
    return t


def _strip_ids_plain(t: str) -> str:
    before = t
    t = _strip_refs(t)
    for rx in (_ID_PAREN_RE, _KEY_ID_RE, _ID_PHRASE_RE, _UUID_RE, _HEX_ID_RE, _TG_GROUP_ID_RE):
        t = rx.sub(_GONE, t)
    if t != before:
        for rx, to in _GONE_TIDY:
            t = rx.sub(to, t)
        t = t.replace(_GONE, "")
    return t


# The first words of every prompt Blatbot writes for its own runs (prepared actions and feed items in
# prepare.py and manager.py, goal checks in goalbeat.py, a handoff's). They build their prompts from these
# constants, so a prompt never reaches the owner as if a person had written it: scrub() empties it.
NOBODY_ASKED = "Nobody asked for this"
GOAL_CHECK = "This is a goal check. Nobody asked for this"
GOAL_STEP = "This is one step of a goal"
HANDED_ON = "A request was sent to a coding agent, and the coding agent found it is not a code change"
INTERNAL_STARTS = (NOBODY_ASKED, GOAL_CHECK, GOAL_STEP, HANDED_ON)


def is_internal(text: object) -> bool:
    """True when `text` is one of Blatbot's own run prompts (after any routing tag), never a person's words."""
    raw = str(text or "").lstrip()
    if raw.startswith("["):
        raw = split_group_tag(raw)[2].lstrip()
    return raw.startswith(INTERNAL_STARTS)


def scrub(text: object, *, ids: bool = True) -> str:
    """Text with every routing marker, group policy sentence and (unless ids=False) raw
    id taken out: the last guard on anything shown to the owner, whatever upstream left in it.
    Blatbot's own run prompts come back empty."""
    raw = str(text or "")
    if not raw or is_internal(raw):
        return ""
    _, _, raw = split_group_tag(raw) if raw.lstrip().startswith("[") else ("", "", raw)
    raw = _ANY_NATIVE_TAG_RE.sub(" ", raw)
    raw = _ANY_GROUP_TAG_RE.sub(" ", raw)
    for sentence in _NATIVE_POLICY_SENTENCES:
        raw = raw.replace(sentence, " ")
    for start in _NATIVE_POLICY_STARTS:
        raw = raw.replace(start, " ")
    if ids:
        raw = strip_ids(_RAW_ID_RE.sub(" ", raw))
    raw = tidy_lines(raw)
    return _BLANKS_RE.sub("\n\n", raw).strip()


def split_reply_block(text: object) -> Tuple[str, Optional[Dict[str, str]]]:
    """(the text without the message it replies to, that message as {"head": "who, when", "words": ...}
    or None). The block is the bridge's context for the run (chatfiles.reply_block), never part of what
    the person wrote; the replied-to message is someone's words in its own right."""
    raw = str(text or "")
    m = _REPLY_BLOCK_RE.search(raw)
    if not m:
        return _REPLY_TAIL_RE.sub("", raw).strip(), None
    quoted = [ln for ln in m.group("quoted").split("\n") if not ln.strip().startswith("---")]
    rest = (raw[:m.start()] + "\n" + raw[m.end():]).strip()
    replied = {"head": one_line(m.group("head")), "words": "\n".join(quoted).strip()}
    return _REPLY_TAIL_RE.sub("", rest).strip(), (replied if replied["words"] or replied["head"] else None)


# A bot's handle the bridge writes after its name in a replied-to head: "Name (@handle, a bot)".
_HEAD_HANDLE_RE = re.compile(r"\s*\((?:@[\w.]+)?(?:\s*,\s*)?(a bot)?\)", re.I)


def reply_head(head: object) -> Tuple[str, str, bool]:
    """(who, when, whether it is a bot) from a replied-to head ("Dana Lee, Sat 02:45" or
    "Helper (@helper_bot, a bot), Sat 02:45"). The time is what follows the last comma, so a comma
    inside the name's brackets stays with the name; the bracketed handle is never shown (names only)."""
    raw = one_line(head)
    bot = False
    m = _HEAD_HANDLE_RE.search(raw)
    if m:
        bot = bool(m.group(1))
        raw = (raw[:m.start()] + raw[m.end():]).strip()
    who, sep, when = raw.rpartition(", ")
    if not sep:
        who, when = raw, ""
    return who.strip(), when.strip(), bot


def strip_routing(text: object) -> str:
    """Someone's words with every routing note the gateway writes taken out, wherever it sits: the
    group note ("[telegram group: ...]", cut or whole), the Inkbox-native group marker and its policy
    lines, and the block quoting the message it replies to. Nothing else in the words is touched."""
    raw = split_reply_block(text)[0]
    _, _, raw = split_group_tag(raw) if raw.lstrip().startswith("[") else ("", "", raw)
    raw = _ANY_GROUP_TAG_RE.sub(" ", _ANY_NATIVE_TAG_RE.sub(" ", raw))
    for sentence in _NATIVE_POLICY_SENTENCES:
        raw = raw.replace(sentence, " ")
    for start in _NATIVE_POLICY_STARTS:
        raw = raw.replace(start, " ")
    if raw == str(text or ""):
        return raw.strip()
    raw = "\n".join(_SPACES_RE.sub(" ", line).strip() for line in raw.split("\n"))
    return _BLANKS_RE.sub("\n\n", raw).strip()


def tidy_lines(raw: str) -> str:
    """Each line with its spaces squeezed and its ends trimmed, except inside a fenced block, where the
    indentation is the code's own (a JSON answer, a Python function)."""
    out = []
    fenced = False
    for line in raw.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append(line.strip())
        elif fenced:
            out.append(line.rstrip())
        else:
            out.append(_SPACES_RE.sub(" ", line).strip())
    return "\n".join(out)


def ask(who: str, words: object, *, group: str = "", would: object = "", note: object = "",
        revised: bool = False, limit: int = 400, handle: str = "") -> str:
    """One ask, short (the owner, 2026-12-10: asks were too long): who asked (and the group,
    when it came from one) and what would happen, in one plain line, then the note (his change
    after an edit, a question) under it. Their own words sit after DETAIL: on Telegram behind a
    tap, on iMessage below. No ids, no "via", no "#N" line.

        Dana Whitfield, Book Club

        Blatbot would read the club's Drive and send email from its own account.

        With your change: only the shared folder
        ---- after a tap ----
        “any follow ups we need to send?”
    """
    head = one_line(who) or "Someone"
    group = one_line(group)
    if group:
        head += f", {group}"
    if revised:
        head += ", revised"
    rest = [head]
    line = one_line(scrub(would))
    if line:
        line = line if line[-1] in ".?!…" else line + "."
        from . import blob
        rest.append(blob.restructure(line))    # "I would a, b, c, d" is a lead line and bullets
    extra = clean(scrub(note))
    said = quote(scrub(words), limit=0)      # behind the tap: the whole of it (Telegram splits long text)
    # The note stays at rest: a question is what he answers, and his change after an edit is what
    # he confirms before a yes (it was behind the tap, so a revised card read like the old one).
    if extra:
        rest.append(extra)
    more = [said] if said else []
    if handle:
        rest.append(handle.strip())
    text = "\n\n".join(rest)
    if more:
        text += "\n\n" + DETAIL + "\n\n".join(more)
    return text


def quote(text: object, limit: int = 600) -> str:
    """A message someone wrote, shown in quotes, cut at a word when it is long."""
    body = clean(text)
    if not body:
        return ""
    if limit and len(body) > limit:
        body = fit_sentences(body, limit)     # whole sentences, never cut mid-sentence
    return f"“{body}”"


def bullets(items: Iterable[object]) -> str:
    return "\n".join(one_line(i) for i in items if one_line(i))


def compose(kind: str, headline: str, *, facts: Sequence[Tuple[str, object]] = (),
            body: object = "", handle: str = "", tail: object = "", checked: bool = False) -> str:
    """Build one structured text in the house format.

    kind     one of MARKS ("done", "failed", "ask", "held", "fyi", "timer", "people",
             "working"). Kept for the callers; it adds nothing to the text.
    headline what this text is, in a few words. One line.
    facts    (label, value) pairs shown as short "Label: value" lines; empty values
             are dropped.
    body     the message itself: a result, a question, a quoted message.
    tail     one closing line (what he can do, or that nothing is needed).
    handle   the reply line, e.g. reply_handle(472); always the last line.
    """
    head = one_line(headline).rstrip(".:")
    # The header rule (gate/cardrules.py): a header that is one word, a bare name or noun, a system name or a label
    # is rebuilt from the body (or the kind of text it heads), logged, never sent as it is and never dropped.
    from . import cardrules
    # `checked`: a header its maker already holds to its own form (a schedule's result: its name, then what it
    # found, capped by characters; schedules._result_header) is not rebuilt here.
    fixed = head if checked else cardrules.fixed_header(head, clean(body), kind=kind, where=f"{kind or 'text'} compose")
    body = cardrules.without_said(fixed, clean(body))         # a header that already says the body's opening: once
    head = fixed
    blocks = [head]
    fact_lines = []
    for label, value in facts:
        value = one_line(scrub(value, ids=False))
        if value:
            fact_lines.append(f"{label}: {value}")
    if fact_lines:
        blocks.append("\n".join(fact_lines))
    body_text = clean(body)
    if body_text:
        blocks.append(body_text)
    tail_text = clean(tail)
    if tail_text:
        blocks.append(tail_text)
    if handle:
        blocks.append(handle.strip())
    return "\n\n".join(blocks)
