"""The rules every card and header the assistant sends the owner is held to, in one place.

* The header rule (the owner, 2026-12-16: "headers shouldn't just be one random word that doesn't make sense"):
  the first line of anything sent to him says what it is about AND what happened or what is being done, in a
  short phrase of 4 to 10 words. It fails when it is one word, only a person's or company's name, only a system,
  repository or file name, a bare noun phrase with no verb or outcome ("Vendor call"), or an internal label
  ("Feed: mail"). header_problem() says why one fails; rebuild_header() makes one that passes from what the
  message says (its body's first sentence, else the request's summary and outcome), and fixed_header() is the
  check every sender calls: a failing header is rebuilt and logged, never sent as it is and never dropped.
* The plan rule (the owner, 2026-12-16: "i need more specificity as to what it's planning to do"): an offer or an
  access ask states, as 2 to 5 numbered steps of at most 110 characters, exactly what will be done, each starting
  with a verb and naming the concrete thing; no step repeats the header, is a vague verb with no object, or is a
  question. plan_problems() says what breaks it.
* The shape of a header (the owner, 2026-12-17, about "Answer Fw: <subject> about their"): it never ends on a function
  word, and a subject line or file name never stands where a person belongs. A reply's header is reply_header().
* No raw data (the owner, 2026-12-17: "also please have it render nicely"): a value that is JSON is rendered as its
  text (plain_value), escaped characters become real ones, text is shortened only at a sentence or word end
  (shorten), and raw_data_problems() says what in a card's text is raw.

Used by the suggestion card (suggestions.py, askcard.suggestion_card), every card headline
(cardtemplates.checked), the house-format texts (ownertext.compose), the run's replies (replystyle.prepare),
anything else sent to him with a bold header (manager.send_to_approver), proof captions (proof.py) and the
access ask (hosttools.request_access). There is no second copy of either rule.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable, List, Sequence, Tuple

logger = logging.getLogger(__name__)

HEADER_MIN_WORDS, HEADER_MAX_WORDS = 4, 10
PLAN_MIN, PLAN_MAX = 2, 5
PLAN_STEP_MAX = 110

# Words that say something happened, is happening or is being asked: auxiliaries, outcomes and irregular pasts.
_STATE_WORDS = frozenset("""
is are was were be been being am has have had will would can could should must may might do does did done
need needs needed wants wanted waits waiting asks asked ready failed fails failing passed passes broke broken
late overdue due missing blocked stuck open opened closed live down canceled cancelled moved changed new
set sent made got put read paid left held met built found gone came went took gave told said won lost ran
began cut hit let kept bought brought thought wrote written spoke seen saw heard knew chose won't can't isn't
aren't wasn't didn't doesn't hasn't haven't couldn't nothing no none arrived landed starts started ends ended
finished finishes worked works running working going coming sending loading moving trying happening confirmed replied declined accepted approved rejected expired lapsed
""".split())
# Base verbs that open an instruction or an action headline ("Prep for your 2pm with Dana").
_LEAD_VERBS = frozenset("""
answer reply email send draft forward prep prepare pull read review check look find get list search fetch
make build write create add update change edit fix move rename remove delete archive cancel book invite
schedule submit post merge deploy run start stop restart approve reject confirm decide share upload download
summarize compare pick choose plan follow message text call react allow grant let give open close pay
finish ship test show tell ask keep save collect gather put turn try retry set sign file record log
take bring hold drop skip join meet track watch note remind reach contact help explain outline remember
""".split())


def _is_lead(word: str) -> bool:
    if word in _LEAD_VERBS or word in _MORE_LEADS:
        return True
    from . import cardtemplates
    return word in cardtemplates.VERBS


# Verbs a task opens with that no tool is named by. A closed list never holds them all: a header is also a task by its
# shape (`reads_as_task`).
_MORE_LEADS = frozenset("""
settle package brief weigh prep negotiate arrange organize organise design print pack renew order buy sell return
translate transcribe proofread polish tidy sort count measure price quote invoice bill collect chase nudge congratulate
welcome introduce onboard hire interview train teach study practice rehearse present host attend join accept decline
reschedule postpone extend shorten split combine merge replace swap restore back investigate diagnose debug research
analyze analyse estimate forecast budget reconcile audit verify validate define document record publish launch promote
announce circulate distribute deliver return refund claim apply register enroll enrol withdraw resolve
""".split())
# "I'll retry the design check": what will be done, said as a sentence of the assistant's.
_WILL_RE = re.compile(r"^(?:i['’]ll|i will|we['’]ll|we will|let me|let['’]s)\s+(?=[a-z])", re.I)
# What opens a noun phrase, never an instruction.
_NOT_A_LEAD_RE = re.compile(r"^(?:a|an|the|this|that|these|those|your|my|our|his|her|their|its|some|any|no|each|every|new|"
                            r"next|last|first|one|two|three|\w+['’]s|\w+ing|\w+s)$", re.I)


def reads_as_task(header: Any) -> bool:
    """The header already says what would be done: it opens with a verb the rules know, says "I'll <do it>", or has an
    instruction's shape (one plain capitalised word, then what it acts on: "Settle December dues with Dana", "Package
    your regatta notes for Sam"). One like that is his to read as it is: never rewritten, no word taken out."""
    head = _WILL_RE.sub("", task_action(header) or _plain(header)).strip()
    words = head.split()
    if len(words) < 2:
        return False
    first = words[0].casefold().strip(".-'’,:")
    if _is_lead(first):
        return True
    if _WILL_RE.match(_plain(header)):
        return True
    return bool(re.fullmatch(r"[A-Z][a-z]{2,}", words[0])) and not _NOT_A_LEAD_RE.match(words[0]) and bool(
        re.match(r"^(?:the|a|an|your|my|our|his|her|their|this|that|all|[a-z]+|January|February|March|April|May|June|July|"
                 r"August|September|October|November|December|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)$",
                 words[1])) and has_object(words)


def has_object(words: Sequence[str]) -> bool:
    """An instruction's shape after its verb: a preposition or a possessive later on says who or what for ("with Dana",
    "your notes"), which a bare name ("Vendor call") does not have."""
    return any(w.casefold() in ("your", "my", "our", "the", "a", "an", "with", "for", "to", "from", "about", "on", "in",
                                "at", "into", "by") for w in words[1:])
_SUFFIX_VERB_RE = re.compile(r"^[a-z][a-z'-]{2,}(?:ed|ies)$")
# An internal label: one or two words, a colon, a word or three ("Feed: mail").
_LABEL_RE = re.compile(r"^[^\s:]+(?:\s[^\s:]+)?:\s*\S+(?:\s\S+){0,2}$")
# A system, repository or file name: a token with a dash, underscore, dot or slash inside, or camelCase.
_SYSTEM_RE = re.compile(r"^(?:[\w]+[-_./][\w./-]+|[a-z]+[A-Z]\w*)$")
_TAGS_RE = re.compile(r"<[^>]+>")
_WORD_RE = re.compile(r"[\w'’@.\-/]+", re.U)
_DANGLING = frozenset("a an the to of for with from in on at by and or but if that this my your our their is about".split())


def _plain(text: Any) -> str:
    return " ".join(_TAGS_RE.sub("", str(text or "")).replace("", "").split())


def _words(text: str) -> List[str]:
    return _WORD_RE.findall(text)


def has_verb(text: Any) -> bool:
    """Whether a phrase says what happened or what is being done (a verb or an outcome word)."""
    words = [w.casefold().strip(".-'’") for w in _words(_plain(text))]
    if not words:
        return False
    if _is_lead(words[0]) or words[0] in ("no", "here", "there"):
        return True
    # "<task>: <action>" (a held call's header, gate/heldcall.py): the action after the colon opens with its verb.
    after = re.search(r":\s*([A-Za-z]+)", _plain(text))
    if after and _is_lead(after.group(1).casefold()):
        return True
    return any(w in _STATE_WORDS or w in _LEAD_VERBS and i > 0 and words[i - 1] in ("to", "will", "can", "you",
                                                                                     "i", "we", "they", "please")
               or _SUFFIX_VERB_RE.match(w) for i, w in enumerate(words))


def header_problem(header: Any, *, short_ok: bool = False) -> str:
    """Why a header cannot go out as it is, or "". `short_ok`: a code template's action headline ("Email Sam
    Rivera", "Merge payments-service") may be 2 or 3 words when it opens with its action verb."""
    head = _plain(header).rstrip(".:!")
    if not head:
        return "empty"
    opening = opening_of(head)
    if opening:
        return _task_problem(head[len(opening.rstrip()):].strip(), opening)
    words = _words(head)
    if len(words) == 1:
        return "only one word" if not _SYSTEM_RE.match(words[0]) else "only a system name"
    said = _LEAD_IN_RE.match(head)
    if said:
        return _shape_problem(head[said.end():].strip())      # one this module opened: its own words, whole
    if len(words) >= HEADER_MIN_WORDS and reads_as_task(head):
        return _shape_problem(head)
    if _LABEL_RE.match(head) and not has_verb(head.split(":", 1)[1]):
        return "an internal label"
    lead = words[0].casefold()
    if short_ok and len(words) >= 2 and (_is_lead(lead) or lead in _short_ok_leads()):
        # A code template's action headline: it opens with its action and names its object; its detail after
        # " — " may run long (the template caps it at HEADLINE_MAX characters).
        return ""
    if len(words) > HEADER_MAX_WORDS:
        return f"more than {HEADER_MAX_WORDS} words"
    if not has_verb(head):
        if all(w[:1].isupper() or w[:1].isdigit() for w in words):
            return "only a name"
        if any(_SYSTEM_RE.match(w) for w in words) and len(words) <= 3:
            return "only a system name"
        return "no verb or outcome"
    if len(words) < HEADER_MIN_WORDS:
        return f"fewer than {HEADER_MIN_WORDS} words"
    return _shape_problem(head)


# The header of every suggested task (work nobody asked for: gate/cardspec.py task_card): this fixed opening, then the
# action named plainly, in the imperative. The owner, 2026-12-19, of the card he called perfect: "The top is in bold the
# action (my one gripe is I'd like for this to say 'Suggested task: {do X action}') each time." The opening is a fixed
# label; the rule is held by the action after it: it opens with its verb, names what it acts on, and keeps the shape.
SUGGESTED_TASK = "Suggested task: "
# The header of every card that asks him to approve a held write (gate/approvalcard.py). The owner, 2026-12-24: "for the
# approvals use the same format as for suggested, but obv the header would be differen.t" The same rule holds it: the
# fixed opening, then the action in plain words. Only that kind of card carries it (cardspec.validate).
APPROVAL_NEEDED = "Approval needed: "
OPENINGS = (SUGGESTED_TASK, APPROVAL_NEEDED)
_REPLACES_RE = re.compile(r"\s*\(this replaces the earlier card\)$")


def opening_of(header: Any) -> str:
    """The fixed opening a header carries (OPENINGS), "" when it carries none."""
    head = _plain(header)
    return next((o for o in OPENINGS if head.startswith(o.rstrip())), "")


# What a held browser step opens with (cardtemplates.web_headline), an action only on an approval's card: "Press" or
# "Type" opens a noun phrase anywhere else ("Press release for Dana").
STEP_LEADS = frozenset("click double-click type fill press hover point drag drop tick untick scroll switch resize upload "
                       "download wait go react let".split())


def _task_problem(action: str, opening: str = SUGGESTED_TASK) -> str:
    action = _REPLACES_RE.sub("", action).strip().rstrip(".:!")
    words = _words(action)
    if not words:
        return "a suggested task with no action" if opening == SUGGESTED_TASK else "an approval with no action"
    first = words[0].casefold().strip(".-'’")
    if not _is_lead(first) and not (opening == APPROVAL_NEEDED and first in STEP_LEADS):
        return "its action does not open with a verb"
    if len(words) < 2:
        return "its action names nothing"
    if len(words) > HEADER_MAX_WORDS:
        return f"more than {HEADER_MAX_WORDS} words in its action"
    return _shape_problem(action)


_REPLY_WORDS = r"(?:reply|answer|respond|write back|email back|get back|draft (?:the |a |an )?(?:reply|answer|response))"
_REPLY_ACTION_RE = re.compile(rf"^{_REPLY_WORDS}\b", re.I)
_THEN_REPLY_RE = re.compile(rf"\s*(?:,\s*)?(?:\b(?:and|then|and then)\s+)(?:also\s+)?{_REPLY_WORDS}\b.*$", re.I)
_REPLY_THEN_RE = re.compile(rf"^{_REPLY_WORDS}\b.*?\s(?:and|then|and then)\s+(?:also\s+)?([a-z]+)\b(?=\s)", re.I)


def is_reply_action(header: Any) -> bool:
    """The action a header names is a reply."""
    return bool(_REPLY_ACTION_RE.match(task_action(header) or _plain(header)))


def _reply_then(action: str) -> int:
    """Where the second action of "Reply to Dana and book the hall" starts, 0 when the reply is the only one."""
    m = _REPLY_THEN_RE.match(action)
    return m.start(1) if m and _is_lead(m.group(1).casefold()) else 0


def without_name(header: Any, who: Any) -> str:
    """A reply's header after who it goes to ("about the vendor rating"), "" when it says nothing more."""
    action = task_action(header) or _plain(header)
    name = " ".join(str(who or "").split())
    rest = _REPLY_ACTION_RE.sub("", action, count=1).strip()
    at = rest.casefold().find(name.casefold()) if name else -1
    return rest[at + len(name):].strip(" .") if at >= 0 else re.sub(r"^to\s+\S+\s*", "", rest).strip(" .")


def names_two(header: Any) -> bool:
    """The header names a reply and another action: two tasks."""
    action = task_action(header) or _plain(header)
    return bool(_reply_then(action) or (not _REPLY_ACTION_RE.match(action) and _THEN_REPLY_RE.search(action)))


def without_reply(header: Any) -> str:
    """The work a header names, the reply it names beside it left out ("" when it names only a reply)."""
    action = task_action(header) or _plain(header)
    at = _reply_then(action)
    if at:
        action = action[at:]
        return action[:1].upper() + action[1:]
    return "" if _REPLY_ACTION_RE.match(action) else _THEN_REPLY_RE.sub("", action).rstrip(" ,;")


def task_action(header: Any) -> str:
    """The action a header names after its fixed opening (OPENINGS), "" when it has none."""
    opening = opening_of(header)
    return _REPLACES_RE.sub("", _plain(header)[len(opening.rstrip()):]).strip() if opening else ""


# A header never ends on one of these (the owner, 2026-12-17, about "Answer Fw: <subject> about their"): it is the
# start of a longer phrase. "Log in", "Sign on" and the like are whole.
HEADER_FUNCTION_WORDS = frozenset("their the a an to about for of and on in with".split())
_PARTICLE_OK_RE = re.compile(r"\b(?:log|sign|check|opt|plug|switch|turn|logged|signed|checked|carry|hold|move|"
                             r"keep|go|come|later|from)\s+(?:in|on)$", re.I)
# A subject line or a file name where a person belongs: right after a verb that names who it reaches.
_PERSON_VERB_RE = re.compile(r"^(?:answer|reply to|reply|email|message|text|call|thank|ask|remind|invite|forward to|"
                             r"write to|draft the reply to|draft a reply to)\s+", re.I)
_SUBJECT_TOKEN_RE = re.compile(r"^(?:(?:re|fw|fwd|aw|sv)\s*(?:\[\d+\])?\s*:|[\w.-]+\.(?:pdf|docx?|xlsx?|pptx?|txt|csv|"
                               r"md|png|jpe?g|zip|key|numbers|pages)\b)", re.I)


def _shape_problem(head: str) -> str:
    """The two rules on a header's shape: it never ends on a function word, and a subject line or file name never
    stands where a person belongs."""
    words = _words(head)
    last = words[-1].casefold().strip(".'’") if words else ""
    if last in HEADER_FUNCTION_WORDS and not _PARTICLE_OK_RE.search(head):
        return "ends on a function word"
    m = _PERSON_VERB_RE.match(head)
    if m and _SUBJECT_TOKEN_RE.match(head[m.end():]):
        return "a subject line or file name where a person belongs"
    return ""


_REPLY_PREFIX_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv)\s*(?:\[\d+\])?\s*:\s*)+", re.I)


def bare_subject(subject: Any) -> str:
    """A subject line without its Re: / Fw: prefixes, on one line."""
    return " ".join(_REPLY_PREFIX_RE.sub("", _plain(subject)).split())


def _fit_words(words: List[str], room: int) -> List[str]:
    out = list(words[:max(0, room)])
    while out and out[-1].casefold().strip(".,;:'’") in HEADER_FUNCTION_WORDS:
        out.pop()
    return out


def reply_header(who: Any, subject: Any) -> str:
    """The header of a card about answering an email: "Reply to <sender's name> about <subject without Re: or Fw:>";
    with no sender known, "Reply on <subject>". The subject is shortened at a whole word to keep the header within
    HEADER_MAX_WORDS, never ending on a function word."""
    name = " ".join(_plain(who).split())
    if name and (_SUBJECT_TOKEN_RE.match(name) or "@" in name and " " not in name):
        name = ""                       # a subject line or an address is never the person
    topic = bare_subject(subject).rstrip(".!?:;,")
    if name:
        lead = f"Reply to {name}".split()
        if not topic:
            made = " ".join(lead + ["about their email"]) if len(lead) < HEADER_MIN_WORDS else " ".join(lead)
            return made if not header_problem(made) else " ".join(lead + ["about their email"])
        words = _fit_words(topic.split(), HEADER_MAX_WORDS - len(lead) - 1)
        if words:
            return " ".join(lead + ["about"] + words)
        return " ".join(lead + ["about their email"])
    if not topic:
        return "Reply to the email waiting on you"
    words = _fit_words(topic.split(), HEADER_MAX_WORDS - 2)
    made = " ".join(["Reply", "on"] + words)
    if len(made.split()) < HEADER_MIN_WORDS:
        made = " ".join(["Reply", "on", "the"] + words + ["thread"])
    return made


# -- no raw data on a card ------------------------------------------------------------------------------------
#
# The owner, 2026-12-17, about a card whose quote held {"draft": "Hi ...\n\nThanks for ... cut mid-word: "also please
# have it render nicely". A value that is JSON is parsed and its parts rendered as text; escaped characters become real
# ones; text is shortened only at the end of a sentence or a word, with an ellipsis (and what was shortened is
# attached in full by the caller).

_JSON_OBJECT_RE = re.compile(r"\{\s*\"[^\"\n]{1,60}\"\s*:")
_ESCAPED_RE = re.compile(r"\\[nrt]")
_TEXT_KEYS = ("draft", "body", "text", "content", "message", "reply", "summary", "result", "value")


def _parts(value: Any) -> List[str]:
    if isinstance(value, dict):
        for k in _TEXT_KEYS:
            if isinstance(value.get(k), (str, dict, list)) and str(value.get(k) or "").strip():
                return _parts(value[k])
        out: List[str] = []
        for v in value.values():
            out.extend(_parts(v))
        return out
    if isinstance(value, list):
        out = []
        for v in value:
            out.extend(_parts(v))
        return out
    if value is None or isinstance(value, bool):
        return []
    return [str(value)]


def unescape(text: Any) -> str:
    """Literal \\n, \\r, \\t and \\" written into a value become the real characters."""
    s = str(text or "")
    if not _ESCAPED_RE.search(s) and '\\"' not in s:
        return s
    return s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n").replace("\\t", " ").replace('\\"', '"')


def plain_value(value: Any) -> str:
    """A value as text for a card: JSON (an object, a list, or a string holding one) parsed and its text parts
    joined, a `{"draft": ...}` proposal its draft; escaped characters made real; never braces or field names."""
    import json
    if isinstance(value, (dict, list)):
        return "\n\n".join(unescape(p).strip() for p in _parts(value) if str(p).strip())
    s = str(value or "")
    t = s.strip()
    if t[:1] in "{[" and t[-1:] in "}]":
        try:
            return plain_value(json.loads(t))
        except Exception:  # noqa: BLE001 - not JSON after all
            pass
    if t[:1] == "{" and _JSON_OBJECT_RE.match(t):
        # A JSON object cut short (no closing brace): its first text value, as far as it goes.
        m = re.match(r"\{\s*\"[^\"]+\"\s*:\s*\"((?:[^\"\\]|\\.)*)", t, re.S)
        if m:
            return unescape(m.group(1)).strip()
    return unescape(s)


def raw_data_problems(text: Any) -> List[str]:
    """What is raw data in a card's text: a JSON object, a literal \\n, an unbalanced quote block."""
    s = str(text or "")
    out: List[str] = []
    if _JSON_OBJECT_RE.search(s):
        out.append("a JSON object")
    if re.search(r"\\n", s):
        out.append("a literal \\n")
    from .. import telegram
    opened = len(re.findall(r"<blockquote\b", s, re.I)) + s.count(telegram.QUOTE_START) + s.count(telegram.BLOCK[0])
    closed = len(re.findall(r"</blockquote>", s, re.I)) + s.count(telegram.QUOTE_END) + s.count(telegram.BLOCK[1])
    if opened != closed:
        out.append("an unbalanced quote block")
    return out


def shorten(text: Any, limit: int) -> Tuple[str, bool]:
    """(the text within `limit` characters, whether it was shortened). Shortened only at the end of a sentence, else
    of a word, with an ellipsis; never mid-word."""
    s = str(text or "").strip()
    if len(s) <= limit:
        return s, False
    room = s[:max(1, limit - 1)]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", room)]
    if ends and ends[-1] >= limit // 2:
        return room[:ends[-1]].rstrip() + " …", True
    cut = room.rsplit(None, 1)[0] if " " in room or "\n" in room else room
    return cut.rstrip(" ,;:-—") + "…", True


def _short_ok_leads() -> frozenset:
    from . import cardtemplates
    # Every code template's opening word (cardtemplates.TEMPLATES), every tool verb and message channel, and the
    # web steps ("Click Send reset link").
    leads = {v.split()[0].casefold() for v in list(cardtemplates.VERBS.values()) +
             list(cardtemplates.MESSAGE_CHANNELS.values())}
    for t in getattr(cardtemplates, "TEMPLATES", {}).values() if isinstance(getattr(cardtemplates, "TEMPLATES", None),
                                                                           dict) else []:
        for pattern in t.headline:
            first = pattern.split()[0] if pattern.split() else ""
            if first and "{" not in first:
                leads.add(first.casefold())
    return frozenset(leads | {"click", "type", "press", "fill", "select", "hover", "scroll", "go", "accept",
                              "decline", "tentative", "maybe", "access", "held", "let", "stop", "share"})


def _sentences(text: str) -> List[str]:
    out = []
    for para in re.split(r"\n\s*\n", text):
        for line in para.splitlines():
            line = re.sub(r"^\s*(?:[•\-*]|\d+[.)])\s*", "", _plain(line))
            out.extend(s.strip() for s in re.split(r"(?<=[.!?])\s+", line) if s.strip())
    return out


def _as_header(sentence: str) -> str:
    s = sentence.strip().rstrip(".!:;")
    words = s.split()
    if len(words) > HEADER_MAX_WORDS:
        # The leading clause, when it is whole and short enough on its own.
        clause = re.split(r"\s+[—–-]\s+|[,;:(]", s)[0].strip()
        words = clause.split()
        if len(words) > HEADER_MAX_WORDS or len(words) < HEADER_MIN_WORDS:
            return ""
        s = clause
    return s[:1].upper() + s[1:] if s else ""


# What the rebuilt header says happened, by the kind of text it heads (ownertext's kinds, a card, a reply).
_OUTCOME = {"done": "{t} is now done", "failed": "{t} did not work", "timer": "{t} ran on schedule",
            "ask": "{t} needs your yes", "held": "{t} is waiting for your yes", "working": "{t} is under way",
            "people": "There is news about {t}", "card": "{t} is waiting on you",
            "reply": "Here is the answer on {t}", "proof": "Here is the proof for {t}"}


# What a header that says no more than a name is about, by the kind of text it heads.
_LEAD_IN = {"done": "Done", "failed": "Did not work", "timer": "Ran on schedule", "ask": "Needs your yes",
            "held": "Waits for your yes", "working": "Under way", "people": "News", "card": "For you",
            "reply": "Your answer", "proof": "Proof"}
_LEAD_IN_RE = re.compile(r"^(?:" + "|".join(sorted(map(re.escape, set(_LEAD_IN.values())))) + r"):\s+(?=\S)")


def _repaired(header: Any) -> str:
    """A task's header with only what breaks its shape changed: the function words it ends on dropped (a phrase cut
    off before its object), and a subject line where a person belongs said as what it is. "" when that is not enough."""
    head = _plain(header)
    opening = opening_of(head)
    head = head[len(opening.rstrip()):].strip() if opening else head
    words = head.rstrip(".:!").split()
    while len(words) > 2 and words[-1].casefold().strip(".,;:'’") in HEADER_FUNCTION_WORDS:
        words.pop()
    head = " ".join(words)
    m = _PERSON_VERB_RE.match(head)
    if m and _SUBJECT_TOKEN_RE.match(head[m.end():]):
        verb = re.sub(r"\s+to$", "", m.group(0).strip(), flags=re.I)
        topic = bare_subject(head[m.end():])
        head = f"{verb} to the email about {topic}" if verb.casefold().endswith("reply") else f"{verb} the email about {topic}"
    return opening + head if head and not _shape_problem(head) else ""


def _topic(text: str, room: int) -> str:
    words = [w for w in _plain(text).replace(":", " ").split() if w]
    words = words[:room]
    while words and words[-1].casefold() in _DANGLING:
        words.pop()
    return " ".join(words)


def _shortened(header: str) -> str:
    """A header too long only for its subject: the subject cut to whole words before what happened ("Follow up with
    Desmond for his email gave up after 20 tries" -> "Follow up with Desmond gave up after 20 tries")."""
    words = _plain(header).split()
    if len(words) <= HEADER_MAX_WORDS:
        return ""
    at = next((i for i, w in enumerate(words) if i > 0 and (w.casefold() in _STATE_WORDS or
                                                            _SUFFIX_VERB_RE.match(w.casefold()))), 0)
    tail = words[at:]
    if not at or len(tail) > HEADER_MAX_WORDS - 2:
        return ""
    subject = words[:HEADER_MAX_WORDS - len(tail)][:at]
    while subject and subject[-1].casefold() in _DANGLING:
        subject.pop()
    return " ".join(subject + tail) if len(subject) >= 2 else ""


def rebuild_header(header: Any, body: Any = "", *, summary: Any = "", outcome: Any = "", kind: str = "",
                   short_ok: bool = False) -> str:
    """A header that passes, made from what the message says: the header itself with its subject shortened when
    only its length broke the rule, else the first sentence of its body that reads as a header, else the request's
    summary with its outcome, else the old header's words with what happened."""
    sentences = _sentences(str(body or ""))[:3]
    for cand in [_shortened(str(header or "")),
                 *(c for s in sentences for c in (_as_header(s), _shortened(s.rstrip(".!")))),
                 _as_header(" ".join(x for x in (_plain(summary), _plain(outcome)) if x)),
                 _as_header(_plain(summary))]:
        if cand and not header_problem(cand, short_ok=short_ok):
            return cand
    pattern = _OUTCOME.get(kind, "There is an update on {t}")
    room = HEADER_MAX_WORDS - (len(pattern.split()) - 1)
    whole = _plain(header or summary)
    if whole and not _shape_problem(whole):
        # Its own words, all of them, with what this is said before them: no word of it is ever taken out.
        lead = _LEAD_IN.get(kind, "News")
        return f"{lead}: {whole}"
    topic = _topic(str(header or "") or str(summary or ""), min(room, 6))
    if not topic:
        return "There is an update for you"
    if has_verb(topic):
        # The old header already says what happened (only too short or too long): keep its words, say it is news.
        pattern = "Update for you: {t}"
    made = pattern.format(t=topic)
    made = made[:1].upper() + made[1:]
    return made if not header_problem(made) else f"There is an update on {_topic(topic, 4)}".strip()


def fixed_header(header: Any, body: Any = "", *, summary: Any = "", outcome: Any = "", kind: str = "",
                 where: str = "", short_ok: bool = False) -> str:
    """The header that goes out: `header` itself when it passes, else one rebuilt from the message (logged)."""
    why = header_problem(header, short_ok=short_ok)
    if not why:
        return str(header)
    if reads_as_task(header):
        # Already a task, only badly ended or with a subject line where a person belongs: the smallest repair, with
        # every other word kept ("Answer Fw: Acquisition of Northwind about their" -> "Answer the email about
        # Acquisition of Northwind").
        made = _repaired(header)
        if made and made != _plain(header):       # a bare "Build proof" has nothing to repair: it says too little
            logger.info("[headers] %s header %r is %s; repaired as %r", where or kind or "a", _plain(header), why, made)
            return made
    made = rebuild_header(header, body, summary=summary, outcome=outcome, kind=kind, short_ok=short_ok)
    logger.warning("[headers] %s header %r is %s; sent as %r", where or kind or "a", _plain(header), why, made)
    return made


# A bold first line on its own paragraph: the header of a run's reply or a notice.
_BOLD_HEAD_RE = re.compile(r"^\s*<(b|strong)>([^<\n]{1,200})</\1>:?[ \t]*(?=\n|$)", re.I)


def without_said(head: str, body: str) -> str:
    """The body with its opening sentence taken out when the header now says exactly that sentence (a header
    rebuilt from it), so nothing is said twice; the rest of the body is untouched."""
    text = str(body or "")
    m = re.match(r"\s*([^\n]*?[.!?])(?=\s|$)", text)
    first = m.group(1) if m else text.split("\n", 1)[0]
    said = _plain(first).rstrip(".!").casefold()
    if not said or not _plain(head).rstrip(".!").casefold().endswith(said):
        return body
    return text[m.end() if m else len(first):].lstrip(" ")


def fix_text_header(text: str, *, summary: Any = "", outcome: Any = "", kind: str = "", where: str = "") -> str:
    """A whole text with a bold header on its first line: that header checked (fixed_header) against the rest of
    the text. A text with no bold first line is returned unchanged (its first line is not a header)."""
    m = _BOLD_HEAD_RE.match(str(text or ""))
    if not m:
        return text
    rest = str(text)[m.end():]
    if not rest.strip():
        return text
    head = fixed_header(m.group(2), rest, summary=summary, outcome=outcome, kind=kind, where=where)
    if head == m.group(2):
        return text
    lead = re.match(r"\s*", rest).group(0)
    after = without_said(head, rest[len(lead):])
    if not after.strip():
        return f"<{m.group(1)}>{head}</{m.group(1)}>"
    if after is not rest[len(lead):]:
        after = after.lstrip("\n ")
        lead = "\n\n"
    return f"<{m.group(1)}>{head}</{m.group(1)}>" + lead + after


# -- the plan ---------------------------------------------------------------------------------------

_VAGUE_RE = re.compile(r"^(?:look into|handle|take care of|deal with|work on|check on|follow up on|sort out|"
                       r"see about|get to|do)\s+(?:it|this|that|the request|the task|things|stuff|everything)"
                       r"\s*[.!]?$|^(?:follow up|handle it|do it|proceed|continue|get started|start)\s*[.!]?$", re.I)
_STOP = frozenset("the a an to for of and or on in your you i it that this with from about me my is be at as by".split())


def _key(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", _plain(text).casefold()) if w not in _STOP and len(w) > 1}


def plan_problems(plan: Any, *, title: Any = "", name: str = "plan") -> List[str]:
    """What breaks the plan rule ([] when it holds): not a list, fewer than 2 or more than 5 steps, a step that is
    not a non-empty string within 110 characters, a question, a vague verb with no object, or a step that only
    repeats the title."""
    if not isinstance(plan, list):
        return [f"{name} must be a list of {PLAN_MIN} to {PLAN_MAX} steps"]
    errs: List[str] = []
    if not PLAN_MIN <= len(plan) <= PLAN_MAX:
        errs.append(f"{name} must have {PLAN_MIN} to {PLAN_MAX} steps, not {len(plan)}")
    title_key = _key(str(title or ""))
    for i, step in enumerate(plan):
        at = f"{name}[{i}]"
        if not isinstance(step, str) or not step.strip():
            errs.append(f"{at} must be a non-empty string")
            continue
        s = " ".join(step.split())
        if len(s) > PLAN_STEP_MAX:
            errs.append(f"{at} is {len(s)} characters, more than {PLAN_STEP_MAX}")
        if s.rstrip().endswith("?"):
            errs.append(f"{at} is a question; a step says what will be done")
        elif _VAGUE_RE.match(s):
            errs.append(f"{at} is a vague verb with no object; name the concrete thing")
        elif title_key and _key(s) and _key(s) <= title_key:
            errs.append(f"{at} only repeats the title; name what is read, made and where it goes")
    return errs


def clean_plan(plan: Iterable[Any]) -> List[str]:
    """A validated plan as it is kept: each step on one line."""
    return [" ".join(str(s).split()) for s in plan if str(s).strip()][:PLAN_MAX]


def numbered(plan: Sequence[str], room: int = 0) -> str:
    """The plan as numbered lines, one step per line. `room`: the most characters it may take; steps are dropped
    from the end to fit, never cut mid-step (at least the first step stays)."""
    steps = list(plan)
    lines = [f"{i + 1}. {s}" for i, s in enumerate(steps)]
    while room and len(lines) > 1 and len("\n".join(lines)) > room:
        lines.pop()
    return "\n".join(lines)


def step(text: Any) -> str:
    """One step from a longer sentence made in code: its first sentence, whole words, at most 110 characters."""
    s = " ".join(_plain(text).split())
    s = re.split(r"(?<=[.!?])\s+", s)[0].rstrip(".")
    if len(s) <= PLAN_STEP_MAX:
        return s
    cut = s[:PLAN_STEP_MAX - 1].rsplit(" ", 1)[0]
    words = cut.split()
    while words and words[-1].casefold().strip(",;:") in _DANGLING:
        words.pop()
    return " ".join(words).rstrip(",;:")
