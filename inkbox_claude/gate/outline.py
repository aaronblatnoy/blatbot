"""The short list a card shows for long work: what will be done, in 3 to 5 plain lines, the whole text behind More.

The owner, 2026-12-24, about a card whose work block was a coding agent's brief as one 110-word paragraph: "this is too
much text slop." So a card at rest never shows an agent's brief, or any other long free text that is not a message
someone will receive. It shows a short labelled list; the text itself is unchanged behind More (cardspec.rested).

* The run that proposes an agent writes the list itself, beside the brief (start_agent's `outline`), and code holds it to
  `problems`: 3 to 5 lines, each at most 10 words, verb first, no semicolon or bracket, nothing said to the agent
  ("done means ...", "if not, stop and report"). A launch whose outline breaks a rule is sent back once to be made again
  (workactions.outline_again); a second one is held as it is, so no card is ever lost for its list.
* A call with no outline that holds (a card from before, an edit that left it behind) gets its lines from the brief by
  code (`split`): its clauses that open with a verb, the ones said to the agent left out. No model is called, nothing
  ends in an ellipsis, and the raw paragraph is never what is shown instead."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

FIELD = "outline"
LINES_MIN, LINES_MAX, WORDS_MAX = 3, 5, 10
BULLET = "• "
NO_LINES = "Do the work the brief describes"
SCHEMA = {"type": "array", "items": {"type": "string"}, "minItems": LINES_MIN, "maxItems": LINES_MAX,
          "description": "What the agent will do, for the owner's card: 3 to 5 plain lines, each at most 10 words and "
                         "starting with a verb ('Add one-step rollback'). No semicolons, no brackets, and no "
                         "instructions to the agent ('done means', 'if not, stop'): those stay in the brief."}

# Words said to the agent about how to work, not what will be done.
_TO_AGENT_RE = re.compile(r"\b(?:done (?:means|when|is when)|definition of done|stop and (?:report|say|ask)|report back|"
                          r"say so plainly)\b|^(?:if|unless|otherwise|when|once)\b", re.I)
# A clause that checks before the work or forbids something: left out of the list when anything else is there.
_ASIDE_RE = re.compile(r"^(?:confirm|make sure|ensure|check that|do not|don['’]t|never|no|avoid|read|\w+ (?:no|nothing))\b", re.I)
_LEAD_IN_RE = re.compile(r"^(?:(?:please|then|also|and|but|or|next|first|finally|you should|you must|the agent should|"
                         r"i would|it should|to)\s+)+", re.I)
_MARK_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_NOT_A_VERB_RE = re.compile(r"^(?:a|an|the|this|that|these|those|your|my|our|his|her|their|its|some|any|no|each|every|i|"
                            r"you|he|she|it|we|they|\w+['’]s|\w+ing|\w*[^s\W]s)$", re.I)
# Work verbs a brief opens a clause with that the header rules do not name (gate/cardrules.py).
_WORK_VERBS = frozenset("adopt configure convert demo disable enable expose extract fetch gate guard implement install "
                        "integrate lock migrate monitor port protect prove provision refactor rewrite scaffold secure support "
                        "switch upgrade use wire".split())
# Where a long clause can end and still read as a whole one: before the first of these that starts a clause of its own,
# else before the last of the others that fits.
_CLAUSE_JOINTS = frozenset("that which who so because before after where when until while as what".split())
_JOINTS = frozenset("with without using for from in on at by via through including".split())
_LAST_JOINTS = frozenset("to and or of".split())       # only when nothing better fits: the work named first is never dropped
_DANGLING = frozenset("a an the to of for with from in on at by and or but as that which its their your is are".split())


def _is_verb(word: str) -> bool:
    from . import cardrules
    bare = word.casefold().strip(".,:'’\"")
    return bare in _WORK_VERBS or cardrules._is_lead(bare)


def line_problem(line: Any) -> str:
    """What is wrong with one line of an outline ("" when it holds)."""
    if not isinstance(line, str) or not line.strip():
        return "is empty"
    text = line.strip()
    words = text.split()
    if len(words) > WORDS_MAX:
        return f"has {len(words)} words, more than {WORDS_MAX}"
    if re.search(r"[;()\[\]\n…]", text):
        return "has a semicolon, a bracket, an ellipsis or a line break"
    if _TO_AGENT_RE.search(text):
        return "is an instruction to the agent"
    if len(words) < 2 or (_NOT_A_VERB_RE.match(words[0]) and not _is_verb(words[0])):
        return "does not start with a verb and say what it acts on"
    return ""


def problems(value: Any) -> List[str]:
    """Every rule an outline breaks ([] when it can go on a card)."""
    if not isinstance(value, (list, tuple)) or not value:
        return [f"outline is missing: {LINES_MIN} to {LINES_MAX} short lines saying what the agent will do"]
    out = [] if LINES_MIN <= len(value) <= LINES_MAX else [f"outline has {len(value)} lines, not {LINES_MIN} to {LINES_MAX}"]
    return out + [f"outline line {n} {why}" for n, why in ((n, line_problem(x)) for n, x in enumerate(value, 1)) if why]


def _tidy(line: str) -> str:
    text = " ".join(str(line or "").split()).strip(" .,:;-–—")
    return text[:1].upper() + text[1:]


def _fit(clause: str, most: int = WORDS_MAX) -> str:
    """A clause as one line of at most `most` words: whole, else up to the last joint that fits, else ""."""
    words = clause.split()
    if len(words) <= most:
        return _tidy(clause)
    span = range(3, most + 1)
    at = [i for i in span if words[i - 1].endswith((",", ":"))][-1:] or \
        [i for i in span if words[i].casefold() in _CLAUSE_JOINTS][:1] or \
        [i for i in span if words[i].casefold() in _JOINTS][-1:] or \
        [i for i in span if words[i].casefold() in _LAST_JOINTS][-1:]
    head = words[:at[0]] if at else []
    while head and head[-1].casefold() in _DANGLING:
        head.pop()
    return _tidy(" ".join(head))


def _clauses(text: str) -> List[str]:
    """A text's clauses in order: its lines, its sentences, then where a comma, a colon or an "and" is followed by a verb."""
    from . import ownertext
    out: List[str] = []
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        line = re.sub(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])", "", _MARK_RE.sub("", line)).strip()
        for sentence in ownertext.split_outside_quotes(ownertext._SENTENCE_END_RE, line):
            for part in re.split(r"\s*;\s*|\s+[-–—]\s+", sentence):
                cur = ""
                bits = re.split(r"(,\s+(?:and\s+then\s+|and\s+|then\s+)?|:\s+|\s+and\s+then\s+|\s+and\s+|\s+then\s+)", part)
                for i in range(0, len(bits), 2):
                    joint = bits[i - 1] if i else ""
                    bit = bits[i]
                    first = (bit.split() or [""])[0]
                    new = bool(i) and len(bit.split()) > 1 and len(cur.split()) > 1 and (
                        _is_verb(first) or bool(_TO_AGENT_RE.search(bit)))
                    if new:
                        out.append(cur)
                        cur = bit
                    else:
                        cur += joint + bit
                out.append(cur)
    return [c.strip() for c in out if c.strip()]


def split(text: Any, *, work: bool = True, most: int = WORDS_MAX) -> List[str]:
    """A long text as at most LINES_MAX short lines, by code alone. `work`: it is a brief, so the lines that open with a
    verb are the ones wanted and what is said to the agent is left out. [] when no clause of it makes a line."""
    kept: List[Tuple[int, str]] = []
    for clause in _clauses(str(text or "")):
        said = _LEAD_IN_RE.sub("", clause)
        if work and _TO_AGENT_RE.search(said):
            continue
        line = _fit(said, most)
        if len(line.split()) < 2 or line.casefold() in (x.casefold() for _r, x in kept):
            continue
        rank = 0 if not work else 1 if _ASIDE_RE.match(line) else 0 if _is_verb(line.split()[0]) else 2
        kept.append((rank, line))
    best = min((r for r, _x in kept), default=0)
    return [x for r, x in kept if r == best][:LINES_MAX]


def shown(outline: Any, brief: Any) -> List[str]:
    """The lines a card shows for an agent's work: the run's own outline when it holds, else the brief's (split)."""
    if not problems(outline):
        return [str(x).strip() for x in outline]
    return split(brief) or [NO_LINES]


def edited(have: Dict[str, Any], changes: Dict[str, Any], *, last: bool = False) -> Tuple[Dict[str, Any], List[str]]:
    """His change to a held agent launch (gate/heldedit.py): (the changes to make, what is wrong with them). The brief is
    what the agent is given, so a change is never in the outline alone, and a changed brief comes with its new outline;
    on the `last` try one that does not hold is dropped, and the card's lines are then taken from the changed brief."""
    brief = "brief" in changes and changes["brief"] != have.get("brief")
    listed = FIELD in changes and changes[FIELD] != have.get(FIELD)
    if listed and not brief:
        return changes, ["the brief must carry the change too: the agent is given the brief, never the outline"]
    if not brief:
        return changes, []
    wrong = problems(changes.get(FIELD)) if listed else ["outline must be written again for the changed brief"]
    if wrong and last:
        return {**changes, FIELD: []}, []
    return changes, wrong


EDIT_RULE = ("\nThis action starts an agent. The brief is what the agent is given, so every change goes in the brief. The "
             "outline is the same work for the owner to read: 3 to 5 lines, each at most 10 words and starting with a verb, no "
             "semicolons, no brackets, no instructions to the agent. Whenever the brief changes, return the outline too, "
             "written for the changed brief.")


