"""The two rules every card and header the assistant sends the owner is held to, in one place.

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

Used by the suggestion card (suggestions.py, askcard.suggestion_card), every card headline
(cardtemplates.checked), the house-format texts (ownertext.compose), the run's replies (replystyle.prepare),
anything else sent to him with a bold header (manager.send_to_approver), proof captions (proof.py) and the
access ask (hosttools.request_access). There is no second copy of either rule.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable, List, Sequence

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
    if word in _LEAD_VERBS:
        return True
    from . import cardtemplates
    return word in cardtemplates.VERBS
_SUFFIX_VERB_RE = re.compile(r"^[a-z][a-z'-]{2,}(?:ed|ies)$")
# An internal label: one or two words, a colon, a word or three ("Feed: mail").
_LABEL_RE = re.compile(r"^[^\s:]+(?:\s[^\s:]+)?:\s*\S+(?:\s\S+){0,2}$")
# A system, repository or file name: a token with a dash, underscore, dot or slash inside, or camelCase.
_SYSTEM_RE = re.compile(r"^(?:[\w]+[-_./][\w./-]+|[a-z]+[A-Z]\w*)$")
_TAGS_RE = re.compile(r"<[^>]+>")
_WORD_RE = re.compile(r"[\w'’@.\-/]+", re.U)
_DANGLING = frozenset("a an the to of for with from in on at by and or but if that this my your our their is".split())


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
    return any(w in _STATE_WORDS or w in _LEAD_VERBS and i > 0 and words[i - 1] in ("to", "will", "can", "you",
                                                                                     "i", "we", "they", "please")
               or _SUFFIX_VERB_RE.match(w) for i, w in enumerate(words))


def header_problem(header: Any, *, short_ok: bool = False) -> str:
    """Why a header cannot go out as it is, or "". `short_ok`: a code template's action headline ("Email Sam
    Rivera", "Merge payments-service") may be 2 or 3 words when it opens with its action verb."""
    head = _plain(header).rstrip(".:!")
    if not head:
        return "empty"
    words = _words(head)
    if len(words) == 1:
        return "only one word" if not _SYSTEM_RE.match(words[0]) else "only a system name"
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
    return ""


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
