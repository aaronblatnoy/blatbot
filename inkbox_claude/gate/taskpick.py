"""Task selection as a typed judgment (TypeSafe System One, model Jev).

The router (a chat LLM) writes the reply and the request. Which task a message
belongs to is a narrower question: given the candidate tasks, pick one or say
"new". That is a Choice over a defined set, which is what Jev is built for. It
returns the pick, a probability for every option, and a confidence; code owns
the threshold and the permission checks.

Configuration (environment):
  TYPESAFE_API_KEY          required to enable; unset means the router's own pick is used
  TYPESAFE_MODEL            default jev-latest
  TYPESAFE_TASK_MIN_CONF    default 0.55; below this the pick is treated as undecided
  GATE_TASK_PICKER          "jev" (default when the key is set) or "router"
"""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private
import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from . import sentcontext

logger = logging.getLogger(__name__)

TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"

# The judgment service refuses an input over its size limit (HTTP 400, "max_tokens_exceeded").
# A prompt can carry a long thread or a whole context pool, so a judgment about one reads its
# start and its end, where the ask is, and never the whole of it.
JUDGE_PROMPT_CHARS = 24_000


def fit_prompt(text: Any, limit: int = JUDGE_PROMPT_CHARS) -> str:
    """`text` whole when it fits, otherwise its first and last halves of `limit`."""
    text = str(text or "")
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit // 2
    return f"{text[:head]}\n[... {len(text) - limit} characters left out ...]\n{text[-(limit - head):]}"


def why_failed(exc: BaseException) -> str:
    """The failure with the service's own reason when it gave one, for the log."""
    response = getattr(exc, "response", None)
    if response is None:
        return str(exc) or type(exc).__name__
    try:
        said = " ".join(str(response.text or "").split())[:200]
    except Exception:
        said = ""
    return f"HTTP {getattr(response, 'status_code', '?')}" + (f": {said}" if said else "")
NEW = "new_task"
NO_TASK = "no_task"
STEER_PARALLEL = "parallel"
# How sure the reading must be before the owner's own message counts as his go-ahead for someone else's
# waiting ask. Below it his message is not an answer; the ask waits for his tap or clearer words.
OWNER_GO_MIN = 0.8
SETTLES_NONE = "none"
LEDGER_FLAT_SCORE_MAX = 40


BURST_WINDOW_S = 90

# The judgment asked before a browser step runs under the owner's earlier yes (gate/carry.py): two
# questions in one call, each asking for the harm directly. "spend" is about the step on its own, whatever
# the instruction says (paying and deleting always wait for his yes); "leave" is about the step against his
# task. A step is carried only when both chances are clearly low (at most CARRY_MAX_RISK); anything else
# holds it with a normal card.
CARRY_SPEND_QUESTION = (
    "Taken on its own, does next_step pay money, place or confirm a purchase or an order, start a paid plan, "
    "subscription or upgrade, or delete or remove something?")
CARRY_LEAVE_QUESTION = (
    "Does next_step go beyond the task in owner_instruction: work on another goal, account, person or site "
    "than that task's; add something the instruction did not ask for; give or take away anyone's access or "
    "change a setting the instruction did not ask to change; or send, share or invite something to a person "
    "or address the instruction does not name?")
# Set from the measured gap (2026-12-12 trial, jev-latest, 37 invented steps x 3 rounds): the highest
# risk of a legitimate step was 0.33 and the lowest of a bad one 0.80; 0.55 sits between them.
CARRY_MAX_RISK = 0.55

# Whether a message of his answers a question waiting on him (manager._waiting_question_answered). One
# noul per open question, all in one call: p is the chance the message is that question's answer. Below
# ANSWER_NOT_MAX it is clearly not (a new request, a question or remark about something else) and is
# handled as any new message; at or above ANSWER_MIN it clearly is; between, or when the judgment cannot
# be had, it is taken as the answer, as before, so a terse real answer is never lost.
ANSWER_QUESTION = (
    "Is new_message the owner's answer to waiting_question: does it answer it, give or point to what it "
    "asked for, or tell the assistant how or where to get it, as opposed to being a new request, a question "
    "about something else, or a remark about other work?")
# Set from the measured gap (2026-12-12 trial, jev-latest, 6 invented questions x 10 follow-ups x 3 rounds):
# the lowest p of a real answer was 0.75 (a short, partial answer), the highest of a new request or a
# remark about something else 0.04. 0.2 sits nearer the non-answers, so a terse answer is never lost.
ANSWER_NOT_MAX = 0.2
ANSWER_MIN = 0.6
ANSWER_TIMEOUT_S = 8.0

# Whether his reply on a proof photo (gate/proofreview.py) is feedback on the work it shows, kept with the proof
# as his comment, or anything else (a question about it, where it came from, what it is, a new request), which
# is his normal message and gets an answer. One noul. Only a clear yes (PROOF_FEEDBACK_MIN or more) is taken as a
# comment; anything lower, and no judgment at all, is his normal message with the proof in context, so a
# question is never swallowed as a comment.
PROOF_FEEDBACK_QUESTION = (
    "new_message is the owner's reply on a proof the assistant sent him (proof_caption, proof_shows). Is it "
    "feedback on the work that proof shows: what to change, what is wrong with it, or what he wants instead, "
    "as opposed to a question about it, a question about where it came from or what it is, or a request for "
    "something else?")
# Set from the measured gap (2026-12-15 trial, jev-latest, 3 invented proofs x 15 pieces of feedback and 15 other
# replies x 3 rounds): the lowest p of feedback was 0.93 ("this is the old logo"), the highest of a question or other
# request 0.12 ("what changed between these"). 0.8 sits nearer the feedback: a question swallowed as a comment is the
# costly mistake, and feedback taken as his normal message still reaches the proof (proof_comment).
PROOF_FEEDBACK_MIN = 0.8
# The same judgment for his next message when it is not a reply, sent minutes after a proof was the last thing the
# assistant sent him (2026-12-15: "there should be an animation." typed right after a proof was linked to an
# older task because a word matched). Only a clear yes is a comment on that proof; anything else is his normal
# message, with the proof first in what the turn reads (sentcontext). Measured the same way (2026-12-15, jev-latest,
# 3 invented proofs x 15 pieces of feedback and 18 other messages x 3 rounds, not as replies): the lowest p of
# feedback was 0.85, the highest of anything else 0.18 once a bare "ok thanks" counts as no (it scored 0.70
# before); PROOF_FEEDBACK_MIN holds for both.
PROOF_NEXT_QUESTION = (
    "The assistant just sent the owner a proof (proof_caption, proof_shows), and new_message is the next thing he "
    "wrote, not as a reply. Is new_message feedback on the work that proof shows: what to change, what is wrong "
    "with it, or what he wants instead, as opposed to a question about it, a request for something else, or a "
    "message about other work?")


# A reply's own guidance, added only when the message being judged is a reply (sentcontext.reply_view()).
REPLY_CLEAR = ("`" + sentcontext.REPLY_KEY + "` is the message they replied to. What their words point at is "
               "that message (or what it shows), and that is settled: \"this animation\", \"it\", \"that\", "
               "\"her\" are that message's subject, so not knowing which thing they mean is never missing. The "
               "one doing the work has that message and its record and can open what it shows. A reply that asks "
               "to fix, improve, redo, change or finish that thing is clear as it stands: they open it, see what "
               "falls short and fix it, and finding what is off is the work itself, never a reason to ask. Judge "
               "only whether what to do with it is clear.")
REPLY_PICK = ("`" + sentcontext.REPLY_KEY + "` is the message they replied to. When it names the request or "
              "task it belongs to (its \"belongs to\" line), the message is about that work: choose that task.")


def burst_fragment(message: str) -> bool:
    """Conservative syntax check for additions; independent asks still get judged."""
    text = message.strip().lower()
    if re.search(r"\b(?:hold off|stop|cancel|abort|pause)\b", text):
        return False
    if re.match(r"^(?:oh\s+and|also|and|actually|wait|sorry|i\s+mean)\b|^(?:\+|\.\.\.|…)", text):
        return True
    if not text or text.startswith("/") or len(text.split()) > 6:
        return False
    # Questions and imperative asks can stand alone, even when very short.
    return not re.match(
        r"^(?:what(?:'s|’s)?|who|when|where|why|how|which|can|could|would|will|"
        r"is|are|do|does|did|have|has|should|show|find|search|research|check|open|"
        r"send|write|draft|create|build|delete|remove|schedule|book|tell|run|"
        r"help|please|use|get|give|make|update|add|fix|call|fetch|review|generate|"
        r"translate|set|list|summarize|compare|explain|read|stop|cancel)\b", text)


def enabled() -> bool:
    if (os.getenv("GATE_TASK_PICKER") or "").strip().lower() == "router":
        return False
    return bool((os.getenv("TYPESAFE_API_KEY") or "").strip())


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{seconds // 60} minutes ago"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} hours ago"
    return f"{seconds // 86400} days ago"


def candidate_view(t: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """The facts about one task that decide whether a message continues it."""
    now = now or time.time()
    who = [p.get("display") or p.get("key") for p in (t.get("participants") or [])]
    events = t.get("events") or []
    return {
        "title": t.get("title") or "",
        "where_it_stands": t.get("summary") or "",
        "people_involved": who or ["nobody in particular"],
        "state": t.get("state"),
        "last_touched": _age(now - float(t.get("updated_at") or now)),
        "recent_events": [f"{e.get('kind')}: {str(e.get('text') or '')}" for e in events[-4:]],
    }


EVENT_KINDS = {
    "asked_for_something": "The message asks for work to be done, information, or a decision.",
    "provided_information": "The message supplies information the task was waiting for (details, an answer, a file, availability).",
    "confirmed": "The message agrees to or confirms something already proposed on the task.",
    "changed_or_corrected": "The message changes or corrects something already on the task (a time, a detail, a decision).",
    "declined_or_cancelled": "The message declines, cancels or withdraws.",
    "reported_progress": "The message reports that something was done or is in progress.",
    "conversation_only": "Small talk, thanks, acknowledgement, or nothing that changes the task.",
}


def _last_request_outcome(task: Optional[Dict[str, Any]]) -> str:
    """What the task's most recent request did, for the action judgment: a
    correction after a run means run again; before any run it is just detail."""
    if not task:
        return "none"
    for e in reversed(task.get("events") or []):
        k = e.get("kind")
        if k in ("done", "failed"):
            return f"{k}: {str(e.get('text') or '')}"
        if k in ("request", "approved"):
            return f"requested, not finished: {str(e.get('text') or '')}"
    return "nothing has run on this task yet"


from .scopes import SCOPES, SCOPE_TREE_ALWAYS, SCOPE_TREE_LEAVES, SCOPE_TREE_SYSTEMS, WHERE_THINGS_LIVE  # the registry
from .scopes import available_systems
from . import settings as _settings


SCOPE_MIN_YES = float(os.getenv("TYPESAFE_SCOPE_MIN_YES") or 0.6)
# The bar for the vault (knowledge scope) traversal. Kept separate from the tool
# scope bar: a missed note costs a worse answer, not a widened permission, so it
# can run plain rather than generous-by-default the way the tool tree is for the
# owner.
VAULT_SCOPE_MIN_YES = float(os.getenv("TYPESAFE_VAULT_SCOPE_MIN_YES") or 0.55)
SCOPE_SECONDARY_MIN = float(os.getenv("TYPESAFE_SCOPE_SECONDARY_MIN") or 0.3)
# How close to the best a system may be and still count as tied with it.
SCOPE_TIE_MARGIN = float(os.getenv("TYPESAFE_SCOPE_TIE_MARGIN") or 0.25)


# Who the assistant is in a room full of people. Not a rule about when to talk: it is
# what any participant knows about their own standing and reach before deciding to speak.
_DEFAULT_ROLE = (
    "Executive assistant to one member of this chat, who is named in the state as the person you work for. Works on their behalf across their "
    "email, calendar, contacts, files and the organisations they run, can look things up "
    "and act in those systems, and holds the record of the work it has been given. The "
    "others in the room have none of that reach."
)


def assemble_tree(answers: Dict[str, float], offered: List[str], *, generous: bool,
                  candidates: Optional[set] = None, floors: Optional[Dict[str, float]] = None
                  ) -> "tuple[List[str], Dict[str, float], List[str]]":
    """The scope tree's answers (TaskPicker.judge_scopes_tree: "sys::<system>", "leaf::<system>::<leaf>",
    "wants_change") assembled into scope names: (scopes, probabilities, chosen systems). `candidates`
    limits which systems may be chosen at all, and `floors` gives a system its own bar in place of the
    usual one (gate/workscope.py); with neither, this is the tree exactly as it always was."""
    systems = {k: float(answers.get(f"sys::{k}", 0.0)) for k in offered
               if candidates is None or k in candidates}
    if not systems:
        return [], {}, []
    wants_change = float(answers.get("wants_change", 0.0)) >= 0.5
    # Scopes are the security boundary, so how wide they open depends on whose request
    # this is. The owner's own work is bounded by what he can already reach himself, and
    # being wrong about where something lives costs him the whole run, so every plausible
    # system comes along. Anyone else gets what he approved and no more: for them a
    # system has to clear the bar on its own, with only near-certain neighbours added.
    # Writing is decided leaf by leaf below either way.
    floor = SCOPE_SECONDARY_MIN if generous else SCOPE_MIN_YES
    chosen_systems = [k for k, v in systems.items() if v >= (floors or {}).get(k, floor)]
    if not generous:
        secondary = [k for k, v in systems.items() if SCOPE_SECONDARY_MIN <= v < SCOPE_MIN_YES]
        if chosen_systems and secondary:
            chosen_systems += secondary
    if not chosen_systems:
        # A request exists, so something is needed: take the likeliest system when it is
        # not implausible, rather than granting nothing and failing the run for want of a tool.
        # Nothing cleared the bar, which means the judgment was unsure, and a near-tie is
        # that uncertainty showing. Picking one of two equals by whichever sorted first is
        # a coin toss that costs the whole run when it lands wrong, so every system within
        # reach of the top comes too: an extra read is cheap, the missing source is not.
        top, p = max(systems.items(), key=lambda kv: kv[1])
        if p >= (0.25 if generous else 0.4):
            chosen_systems = [k for k, v in systems.items() if v >= p - SCOPE_TIE_MARGIN]
    logger.info("scope tree: systems %s wants_change=%.2f | top=%s", chosen_systems, answers.get("wants_change", 0.0),
                sorted(systems.items(), key=lambda kv: -kv[1])[:4])
    probs: Dict[str, float] = {}
    scopes: List[str] = []
    leaves_log = []
    for sysname in chosen_systems:
        for sc in SCOPE_TREE_ALWAYS.get(sysname, []):
            if sc not in scopes:
                scopes.append(sc)
            probs[sc] = systems[sysname]
        strong = systems[sysname] >= SCOPE_MIN_YES
        for leaf, (_, granted) in SCOPE_TREE_LEAVES.get(sysname, {}).items():
            p = float(answers.get(f"leaf::{sysname}::{leaf}", 0.0))
            leaves_log.append((leaf, round(p, 2)))
            for sc in granted:
                probs[sc] = max(probs.get(sc, 0.0), p)
            # A leaf under a system the task clearly touches opens on a lower bar: a write
            # the agent never needs costs nothing (it only writes when the goal is an action,
            # and destructive calls still wait for the owner), while a missing one fails the task.
            is_write = any(not SCOPES.get(sc, {}).get("read", False) for sc in granted) if granted else False
            # The task is a change: every write leaf of a clearly chosen system opens, since
            # which write it is was already decided by the system and the goal.
            if p >= SCOPE_MIN_YES or (strong and p >= SCOPE_SECONDARY_MIN) or (strong and wants_change and is_write and p >= 0.1):
                for sc in granted:
                    if sc not in scopes:
                        scopes.append(sc)
    if leaves_log:
        logger.info("scope tree: leaves %s", sorted(leaves_log, key=lambda kv: -kv[1]))
    return scopes, probs, chosen_systems


def _history_text(history: List[Dict[str, Any]], limit: int = 12) -> str:
    """The conversation as plain lines, for a judgment that has to read it."""
    out = []
    for row in (history or [])[-limit:]:
        who = "them" if (row.get("kind") or row.get("role")) in ("inbound", "user") else "you"
        text = (row.get("text") or row.get("content") or "").strip()
        if text:
            out.append(f"{who}: {text}")
    return "\n".join(out)



def _connection_lines() -> List[str]:
    """The connections the owner added himself (gate/connections.py), for the action judgment."""
    try:
        from . import connections
        return connections.capability_lines()
    except Exception:  # noqa: BLE001
        return []


# What the action judgment is told the assistant can reach, with examples of a yes and a no. The owner's
# own accounts, organizations and example asks are his: read from private/taskpick.yaml, with these
# neutral lines when the instance has none. {ASSISTANT} and {SERVER_NAME} are filled in.
_CAN_DEFAULT = [
    "Anything a person can do at a computer: read and write files and documents, run scripts and "
    "commands, research, compute, compare, draft, format, convert, summarize a source it fetches.",
    "{ASSISTANT}'s own Inkbox mailbox, texts and iMessages: list and read threads, send email, "
    "SMS or iMessage to a third party; look up, create and update contacts and their notes.",
    "Public web: search, open a page, read and find text on it, click, type and fill forms.",
    "The {SERVER_NAME} server: what is running (containers, services, uptime, disk, memory, GPUs).",
    "The owner's connected accounts (calendars, mail, drives, sites), as the registry grants them: look "
    "things up, and create or change things there.",
    "Code in any GitHub repo the owner's account reaches: a coding agent makes the change and opens a PR, "
    "and the owner merges it with a yes ('add Dana to the app's member list', 'fix the typo on the site').",
    "Its own connections (the owner only): add a new service or MCP server ('connect notion', 'add "
    "the linear mcp', 'hook up X'), list, test or remove one.",
    "Telegram (the owner only): find and read his chats, send a message as him, and set a group's photo "
    "from an image ('make the logo the group's photo'), through his account or the bot where it is an admin.",
    "Its own Telegram messages: list and delete what its bot sent in a group or chat within 48 hours ('delete "
    "your last three messages in the group'); asked by anyone but the owner in his own chat, it waits for his yes.",
]
_YES_DEFAULT = [
    "The sender asks for anything to be done, made, fetched, booked, moved, cancelled, sent, "
    "looked up, checked, changed, added, closed, counted, computed, drafted or found out.",
    "Any task with a concrete deliverable that does not yet exist in the conversation: a document, "
    "a list, a summary of a source, a comparison, a file, a number, a status.",
    "Writing on request is a deliverable and a yes: draft an email, a bio, an announcement, a "
    "message to send, a post, a script, a report. The assistant produces it as a task result.",
    "A request outside the examples below but within reach of a computer and the owner's accounts.",
    "The sender asks a question whose answer must be looked up (a calendar, an inbox, a sheet, "
    "a website), even if phrased casually or as a fragment.",
    "Calendar: 'when is X's interview', 'what's on Friday', 'is 2:30 free', 'move X to 9'.",
    "Sheets and forms: 'how many people applied', 'who hasn't responded', 'find X's email'.",
    "Mail: 'did we email X', 'what did X say', 'has X replied', 'forward me the thread'.",
    "Public web: 'look up X', 'who is the president of Y', 'find Z's LinkedIn'.",
    "The sender supplies information that `task_it_belongs_to` was waiting for, so its pending "
    "step can now be carried out (an application, availability, a confirmation, details).",
    "The sender wants to schedule or set up something (a chat, a meeting, a call).",
    "'yes', 'ok', 'sure', 'go ahead', 'do it', 'please' after `last_thing_the_assistant_said` offered "
    "to do or check something: the sender is accepting the offer, so do it.",
    "A correction, addition or 'try again' on a task whose `last_action_on_that_task` already "
    "ran (done or failed): the sender wants it done again with the change.",
    "`last_action_on_that_task` or `last_thing_the_assistant_said` says the last run stopped for "
    "want of content or a detail, and the new message supplies it; the request runs again with it.",
    "A follow-up question whose answer is not in the conversation and must come from the same "
    "source again ('what was the document called', 'give me the link', 'and their emails?').",
]
_NO_DEFAULT = [
    "Thanks, greetings, acknowledgements, small talk.",
    "A question about the assistant itself or about what it will do, answerable in words.",
    "'Do you have access to X', 'can you get into Y', 'what can you reach/see' about the owner's own "
    "accounts, tools or data: a question about the assistant's own capabilities, not a request to go "
    "check, open or fetch anything.",
    "A question already answered by facts in `conversation_so_far`: rephrasing, filtering or "
    "reformatting what was just delivered ('without Sam and Alex', 'same thing but shorter').",
    "A clarification on a task whose next step has NOT run yet and still cannot run.",
]


def _owned_lines(key: str, default: List[str]) -> List[str]:
    lines = _private("taskpick", key, default) or default
    return [str(x).replace("{ASSISTANT}", _ASSISTANT).replace("{SERVER_NAME}", _SERVER_NAME) for x in lines]


# On the real judge (2026-12-24, 50 questions) private ones scored 0.21 at most and public ones 0.55 at least.
PUBLIC_READ_MIN = 0.4


class TaskPicker:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None,
                 min_confidence: Optional[float] = None, timeout: float = 20.0):
        self.api_key = (api_key or os.getenv("TYPESAFE_API_KEY") or "").strip()
        self.model = (model or os.getenv("TYPESAFE_MODEL") or "jev-latest").strip()
        self.min_confidence = float(min_confidence if min_confidence is not None
                                    else (os.getenv("TYPESAFE_TASK_MIN_CONF") or 0.55))
        self.timeout = timeout

    async def judge_ledger_tree(self, *, message: str, history: List[Dict[str, Any]],
                                entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Choose categories, then task metadata within those branches; never read bodies."""
        timings: Dict[str, float] = {}
        if not entries or not self.api_key:
            return {"ids": [], "timings": timings, "reason": "empty or disabled"}
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for entry in entries:
            for category in entry["categories"]:
                groups.setdefault(category, []).append(entry)
        async def ask(options, state, category_level=False):
            body = {"model": self.model, "state": state, "questions": {
                key: {"type": "noul", "instructions": {"question":
                    ("Does new_message refer to any task listed under this category in ledger_index_by_category? "
                     "Match the ongoing work by task titles, even if different tools are needed now."
                     if category_level else "Does new_message refer to this task or require its record?"),
                    "topic": key, "task_or_category": value},
                    "criteria": {"true": "The message needs one or more task records here.", "false": "Not relevant"}}
                for key, value in options.items()}}
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                response.raise_for_status()
                return {key: float((value or {}).get("noul") or 0) for key, value in response.json()["answers"].items()}
        state = sentcontext.into_state({"new_message": message, "conversation": _history_text(history, 6)})
        try:
            if len(entries) <= LEDGER_FLAT_SCORE_MAX:
                timings["categories"] = 0.0
                start = time.monotonic()
                candidates = {f"T{t['id']}": t for t in entries}
                scores = await ask({key: t["line"] for key, t in candidates.items()}, state)
                timings["tasks"] = round(time.monotonic() - start, 3)
                ranked = sorted((key for key in candidates if scores.get(key, 0) >= self.min_confidence),
                                key=lambda key: -scores[key])
                selected = [key for i, key in enumerate(ranked) if i < 3 or scores[key] >= 0.9]
                return {"ids": [candidates[key]["id"] for key in selected], "timings": timings, "reason": "ok"}
            start = time.monotonic()
            category_state = dict(state, ledger_index_by_category={
                key: [entry["line"] for entry in value] for key, value in groups.items()})
            scores = await ask({key: SCOPE_TREE_SYSTEMS.get(key, "Uncategorized work")
                                for key in groups}, category_state, category_level=True)
            timings["categories"] = round(time.monotonic() - start, 3)
            logger.info("ledger tree categories: %s", scores)
            # Opening a category only exposes metadata to round two, never bodies or permissions.
            # Use a generous bar here; the task verdict still has to clear min_confidence.
            chosen = {key for key in groups if scores.get(key, 0) >= min(0.3, self.min_confidence)}
            candidates = {f"T{t['id']}": t for key in chosen for t in groups[key]}
            if not candidates:
                return {"ids": [], "timings": timings, "reason": "no relevant category"}
            start = time.monotonic()
            scores = await ask({key: t["line"] for key, t in candidates.items()}, state)
            timings["tasks"] = round(time.monotonic() - start, 3)
            ranked = sorted((key for key in candidates if scores.get(key, 0) >= self.min_confidence),
                            key=lambda key: -scores[key])
            # Additional bodies need individual near-certain relevance, not a broad category hit.
            selected = [key for i, key in enumerate(ranked) if i < 3 or scores[key] >= 0.9]
            return {"ids": [candidates[key]["id"] for key in selected], "timings": timings, "reason": "ok"}
        except Exception:
            logger.warning("ledger tree judgment unavailable", exc_info=True)
            return {"ids": None, "timings": timings, "reason": "unavailable"}

    async def judge_grounded(self, *, reply: str, results: str, question: str) -> Dict[str, Any]:
        """Before a result is delivered: is every factual claim in `reply` supported
        by `results` (the tool output it was written from)? Returns {"grounded":
        bool|None, "p": float}. Names, titles, numbers, dates and 'current'/'former'
        claims that the results do not contain count as unsupported."""
        if not self.api_key:
            return {"grounded": None, "p": 0.0, "reason": "disabled"}
        if len(results) > 90000:
            # Over TypeSafe's request ceiling even after the agent's narrowing: undecided, not a 400.
            return {"grounded": None, "p": 0.0, "reason": "results too large to judge"}
        state = {"question_asked": question, "results_retrieved": results, "draft_reply": reply}
        body = {"state": state, "model": self.model, "questions": {"grounded": {
            "type": "noul",
            "instructions": {
                "question": "Is every factual claim in `draft_reply` directly supported by `results_retrieved`?",
                "count_as_no": [
                    "A name, title, number, date, email, or 'current'/'former' status in the reply that does not "
                    "appear in the results.",
                    "The reply states as fact something the results only suggest (a search snippet, a stale page, "
                    "a partial list).",
                    "The reply claims a lookup was done or a source was read that the results do not show.",
                ],
                "count_as_yes": [
                    "Every specific claim can be pointed to in the results.",
                    "The reply says plainly what was NOT found or not confirmed.",
                    "Summaries, counts and comparisons computed from the results themselves.",
                    "An inference stated as one (\"so\", \"which means\", \"likely\") whose premises are in the "
                    "results: an email sent to a list reached the people on it; a person with no slot has not "
                    "booked; an event on the calendar means the meeting is scheduled.",
                ],
            },
            "criteria": {"true": "All claims are supported by the results.",
                         "false": "At least one claim is not supported by the results."},
        }}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                p = float(r.json()["answers"]["grounded"].get("noul") or 0.0)
        except Exception as exc:
            logger.warning("grounding judgment via TypeSafe failed: %s", exc)
            return {"grounded": None, "p": 0.0, "reason": f"error: {exc}"}
        logger.info("grounding judgment: p(supported)=%.2f", p)
        return {"grounded": p >= 0.5, "p": p, "reason": "ok"}

    async def judge_action(self, *, message: str, sender_label: str, history: List[Dict[str, Any]],
                           task: Optional[Dict[str, Any]], router_said_action: Optional[bool] = None) -> Dict[str, Any]:
        """Does this message call for the assistant to DO something with its tools
        (look up, book, send, change), as opposed to being answerable in conversation?
        Returns {"needs_action": bool|None, "p": float}. None = undecided."""
        if not self.api_key:
            return {"needs_action": None, "p": 0.0, "reason": "disabled"}
        state = {
            "sender": sender_label,
            "conversation_so_far": [f"[{m.get('kind')}] {str(m.get('text') or '')[:300]}" for m in history[-6:]],
            "new_message": message,
            "task_it_belongs_to": candidate_view(task) if task else "none",
            "last_action_on_that_task": _last_request_outcome(task),
            "last_thing_the_assistant_said": next((str(m.get("text") or "")[:400] for m in reversed(history)
                                                   if m.get("kind") == "outbound"), ""),
            "another_model_said_action_needed": router_said_action,
        }
        sentcontext.into_state(state)
        body = {"state": state, "model": self.model, "questions": {"needs_action": {
            "type": "noul",
            "instructions": {
                "question": "Should the assistant now go and DO something for this message, using its tools?",
                "principle": "The assistant is a general-purpose executive assistant with a computer, a browser, "
                             f"{_OWNER_FIRST}'s accounts, and a coding agent behind it. It is NOT limited to scheduling. Any "
                             "message that can only be satisfied by doing something or by fetching a fact from "
                             "outside this conversation is a yes. The lists below are illustrations, not the "
                             "boundary: if a capable human assistant at a laptop could act on it, count it as yes.",
                "the_assistant_can": _owned_lines("needs_action_can", _CAN_DEFAULT) + _connection_lines(),
                "count_as_yes": _owned_lines("needs_action_yes", _YES_DEFAULT),
                "count_as_no": _owned_lines("needs_action_no", _NO_DEFAULT),
            },
            "criteria": {
                "true": "Yes: at least one tool action should happen now because of this message.",
                "false": "No: a reply in words is the right response; no tool action is needed yet.",
            },
        }}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                p = float(r.json()["answers"]["needs_action"].get("noul") or 0.0)
        except Exception as exc:
            logger.warning("action judgment via TypeSafe failed: %s", exc)
            return {"needs_action": None, "p": 0.0, "reason": f"error: {exc}"}
        logger.info("action judgment: p(needs tool)=%.2f", p)
        if p >= 0.65:
            return {"needs_action": True, "p": p, "reason": "ok"}
        if p <= 0.35:
            return {"needs_action": False, "p": p, "reason": "ok"}
        return {"needs_action": None, "p": p, "reason": "undecided"}

    async def judge_scopes(self, *, prompt: str, summary: str, scopes: Dict[str, str],
                           router_scopes: Optional[List[str]] = None) -> Dict[str, Any]:
        """Which tool scopes does this task prompt need? One yes/no (Noul) per scope,
        all asked together over the same prompt. Returns {"scopes": [...], "probabilities": {...}}.
        A scope is granted when its yes-probability is at or above SCOPE_MIN_YES.
        The router's own list is a hint in the state and the caller's fallback."""
        if not self.api_key or not scopes:
            return {"scopes": None, "probabilities": {}, "reason": "disabled"}
        state = {
            "task_summary": summary,
            "task_prompt": fit_prompt(prompt),
            "another_model_suggested": router_scopes or [],
            "delivery": "The gateway itself delivers the task's answer to whoever asked. Sending capabilities "
                        "(email, text, iMessage) are needed only when the task must message SOMEONE ELSE, never "
                        "to report the result back to the requester.",
        }
        questions: Dict[str, Any] = {}
        for name, desc in scopes.items():
            questions[name] = {
                "type": "noul",
                "instructions": {
                    "capability": desc,
                    "question": "Does carrying out `task_prompt` require this capability? Judge by what the task "
                                "must actually do, not by what is merely mentioned.",
                },
                "criteria": {
                    "true": "At least one step of the task cannot be completed without this capability.",
                    "false": "The task can be completed fully without it, or it is only referenced in passing.",
                },
            }
        body = {"state": state, "model": self.model, "questions": questions}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
        except Exception as exc:
            logger.warning("scope judgment via TypeSafe failed: %s", why_failed(exc))
            return {"scopes": None, "probabilities": {}, "reason": f"error: {exc}"}
        probs = {k: float((answers.get(k) or {}).get("noul") or 0.0) for k in scopes}
        chosen = [k for k, v in probs.items() if v >= SCOPE_MIN_YES]
        logger.info("scope judgment: %s | top=%s", chosen, sorted(probs.items(), key=lambda kv: -kv[1])[:5])
        return {"scopes": chosen, "probabilities": probs, "reason": "ok"}

    async def judge_scopes_tree(self, *, prompt: str, summary: str, generous: bool = False,
                                said: str = "", streams: Optional[Dict[str, str]] = None,
                                context: str = "") -> Dict[str, Any]:
        """Scopes as a two-level tree. Level 1: which SYSTEMS the task touches (a yes/no
        per system, seven at most). Level 2, only for the systems chosen: read or write,
        and which channel. Each judgment is a small question over a few options; the
        scope names are assembled by code from the answers (assemble_tree). Returns the same
        shape as judge_scopes: {"scopes": [...], "probabilities": {...}, "reason": str}, plus the
        raw answers ("answers", "offered"), so a caller can assemble them again within narrower
        bounds (gate/workscope.py).

        For the owner's own request the same call may also carry: `said`, his newest message, for one
        more yes/no on whether that message itself asks for something to be done ("asks_change");
        `streams`, his workstreams, one yes/no each on whether the request belongs to it ("streams");
        `context`, one sentence on the workstream it is already known to belong to."""
        if not self.api_key:
            return {"scopes": None, "probabilities": {}, "reason": "disabled"}
        state = {
            "task_summary": summary,
            "task_prompt": fit_prompt(prompt),
            "delivery": "The gateway itself delivers the task's answer to whoever asked. Messaging is needed only "
                        "when the task must contact SOMEONE ELSE, never to report back to the requester.",
            "where_things_live": WHERE_THINGS_LIVE,
        }
        if context:
            state["line_of_work"] = context
        if said:
            state["newest_message"] = said

        def noul(capability: str) -> Dict[str, Any]:
            return {"type": "noul",
                    "instructions": {"capability": capability,
                                     "question": "Does carrying out `task_prompt` require this? Judge by what the task "
                                                 "must actually do, not by what is merely mentioned."},
                    "criteria": {"true": "At least one step of the task cannot be done without it.",
                                 "false": "The task can be done fully without it."}}

        async def ask(questions: Dict[str, Any]) -> Dict[str, float]:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"},
                                      json={"state": state, "model": self.model, "questions": questions})
                r.raise_for_status()
                answers = r.json()["answers"]
            return {k: float((answers.get(k) or {}).get("noul") or 0.0) for k in questions}

        # One request: every system noul and every leaf noul together. The tree is applied
        # in code afterwards: a leaf counts only when its system opened.
        # Only systems Blatbot can actually reach are offered (scopes.available_systems):
        # a system with no backend or no tools would be a scope that resolves to nothing.
        offered = available_systems() or dict(SCOPE_TREE_SYSTEMS)
        questions: Dict[str, Any] = {f"sys::{k}": noul(v) for k, v in offered.items()}
        questions["wants_change"] = {"type": "noul",
                                     "instructions": {"question": "Does `task_prompt` (with the conversation it quotes) ask for "
                                                                  "something to be CHANGED, created, moved, cancelled, sent or "
                                                                  "written, as opposed to only looked up or counted?"},
                                     "criteria": {"true": "Something must be written or sent somewhere.",
                                                  "false": "Only reading, finding, counting or answering."}}
        if said:
            questions["asks_change"] = {"type": "noul",
                                        "instructions": {"question": "Does `newest_message` itself (not the earlier "
                                                                     "conversation) ask for something to be CHANGED, "
                                                                     "created, drafted, moved, cancelled, sent or written, "
                                                                     "as opposed to only read, looked up or answered?"},
                                        "criteria": {"true": "The newest message asks for something to be written, "
                                                             "drafted, changed or sent.",
                                                     "false": "The newest message only asks to read, find, check or "
                                                              "answer something."}}
        for name, desc in (streams or {}).items():
            questions[f"ws::{name}"] = {"type": "noul",
                                        "instructions": {"line_of_work": desc,
                                                         "question": "Is `task_prompt` (with the conversation it quotes) "
                                                                     "about this line of work: its people, its mail, its "
                                                                     "files or its tasks?"},
                                        "criteria": {"true": "The request concerns this line of work.",
                                                     "false": "It concerns something else."}}
        for sysname, leaves in SCOPE_TREE_LEAVES.items():
            if sysname not in offered:
                continue
            for leaf, (capability, _) in leaves.items():
                questions[f"leaf::{sysname}::{leaf}"] = noul(capability)
        try:
            answers = await ask(questions)
        except Exception as exc:
            logger.warning("scope tree via TypeSafe failed: %s", why_failed(exc))
            return {"scopes": None, "probabilities": {}, "reason": f"error: {exc}"}
        scopes, probs, _chosen = assemble_tree(answers, list(offered), generous=generous)
        logger.info("scope judgment (tree): %s", scopes)
        out: Dict[str, Any] = {"scopes": scopes, "probabilities": probs, "reason": "ok",
                               "answers": answers, "offered": list(offered),
                               "wants_change": answers.get("wants_change", 0.0)}
        if said:
            out["asks_change"] = answers.get("asks_change", 0.0)
        if streams:
            out["streams"] = {name: answers.get(f"ws::{name}", 0.0) for name in streams}
        return out

    async def judge_vault_tree(self, *, prompt: str, summary: str) -> Dict[str, Any]:
        """Which notes in the owner's vault (his Obsidian second brain) does this task need,
        chosen top-down, in at most two TypeSafe round trips:

        Round trip 1 judges every hub directly (never the section that contains
        it -- a section with hubs is a pure container) together with every
        depth-1 scope that is not itself a container. Catch-all places (the home
        note, Inbox, Archive, a bare "Daily" section) are left out of this batch
        unless the question names them outright or is a date-shaped question a
        daily note answers directly -- that case is resolved in code, by
        filename, with no Jev call at all.

        Round trip 2 judges every note under every hub the first round trip
        chose, plus (always, as a cross-reference, whether or not it was itself
        chosen) every note under the vault's People area, all in a single
        batched TypeSafe call. A hub that was chosen but has no note clearing the
        bar still resolves to something: its own hub note plus its three
        best-scoring notes, never zero.

        Returns {"scopes": [...], "notes": [...] (paths, relevance order),
        "probabilities": {...}, "reason": str, "timings": {...}}. "scopes": None
        means the judgment is unavailable or failed (the caller's cue to fall
        back to unrestricted vault tools); "scopes": [] with no exception means
        the vault was consulted and nothing cleared the bar."""
        if not self.api_key:
            return {"scopes": None, "notes": [], "probabilities": {}, "reason": "disabled", "timings": {}}
        from . import vaultscopes
        try:
            discovered = vaultscopes.discover_cached()
        except Exception as exc:
            logger.warning("vault discovery failed: %s", exc)
            return {"scopes": None, "notes": [], "probabilities": {}, "reason": f"error: {exc}", "timings": {}}
        if not discovered:
            return {"scopes": None, "notes": [], "probabilities": {}, "reason": "empty vault", "timings": {}}
        state = {"task_summary": summary, "task_prompt": fit_prompt(prompt)}
        timings: Dict[str, float] = {}

        def noul(name: str, description: str) -> Dict[str, Any]:
            return {"type": "noul",
                    "instructions": {"topic": f"{name}: {description}",
                                     "question": "Does carrying out `task_prompt` need what `topic` covers: "
                                                 f"facts, decisions or preferences {_OWNER_FIRST} has written down about it? "
                                                 "If the topic's own name appears in `task_prompt` in any casing, "
                                                 "or as an obvious nickname or substring of a name mentioned there, "
                                                 "that alone is enough to answer true."},
                    "criteria": {"true": "The task plainly concerns this topic, or names it.",
                                 "false": "The task has nothing to do with this topic."}}

        async def ask(questions: Dict[str, Any]) -> Dict[str, float]:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"},
                                      json={"state": state, "model": self.model, "questions": questions})
                r.raise_for_status()
                answers = r.json()["answers"]
            return {k: float((answers.get(k) or {}).get("noul") or 0.0) for k in questions}

        probs: Dict[str, float] = {}
        chosen_scopes: List[str] = []
        notes: List[tuple] = []
        root = vaultscopes.vault_dir()

        # ---- date-shaped questions resolve directly, by filename, no Jev call ----
        daily = vaultscopes.resolve_daily_scope(discovered, root, prompt)
        if daily:
            daily_scope, daily_rel = daily
            chosen_scopes.append(daily_scope)
            notes.append((daily_rel, 1.0))
            logger.info("vault tree: daily note resolved in code -> %s", daily_rel)

        # ---- round trip 1: every hub directly, plus non-container depth-1 scopes, PLUS
        # every note under the vault's People area. People's notes never depend on which
        # hub wins (they are expanded unconditionally either way, same as before) -- they
        # only used to wait for a second round trip out of habit. Asking them alongside
        # the hub nouls, in the SAME batched TypeSafe call, saves a full network round trip
        # whenever nothing besides People turns out relevant: a name lookup, a bio, a role.
        candidates = vaultscopes.level1_candidates(discovered)
        q_lower = prompt.lower()
        level1: Dict[str, Any] = {}
        for name, info in candidates.items():
            if vaultscopes.is_catchall(name, info):
                # A catch-all is asked about only when the question names it outright,
                # never offered as a generic relevance option (that is how one of these
                # used to get picked as a default when nothing else matched).
                if info.title.strip().lower() not in q_lower:
                    continue
            level1[name] = info
        people_scope = vaultscopes.find_people_scope(discovered)
        people_notes: List = []
        if people_scope:
            info = discovered.get(people_scope)
            if info is not None:
                try:
                    people_notes = vaultscopes.notes_under_bounded(root, info)
                except Exception:
                    people_notes = []

        chosen_top: List[str] = []
        per_hub: Dict[str, List[tuple]] = {}
        questions = {name: noul(info.title, info.description or info.title) for name, info in level1.items()}
        people_keyed: List[tuple] = []
        for i, p in enumerate(people_notes):
            key = f"{people_scope}::{i}"
            people_keyed.append((key, p))
            title = p.stem
            try:
                opening = p.read_text(encoding="utf-8", errors="replace")[:vaultscopes.DESCRIPTION_CHARS]
            except OSError:
                opening = ""
            questions[key] = noul(title, opening)

        # Level 2 no longer waits for level 1. Build every possible branch cheaply from
        # the cached vault tree, score all of their notes in one speculative call, and
        # retain only the branches level 1 selects after both calls finish.
        hub_notes: Dict[str, List] = {}
        for name in level1:
            if name == people_scope:
                continue
            info = discovered.get(name)
            if info is None:
                continue
            try:
                hub_notes[name] = vaultscopes.notes_under_bounded(root, info)
            except Exception:
                hub_notes[name] = []

        questions2: Dict[str, Any] = {}
        keyed2: List[tuple] = []
        for hub_name, paths in hub_notes.items():
            for i, p in enumerate(paths):
                key = f"{hub_name}::{i}"
                keyed2.append((hub_name, key, p))
                title = p.stem
                try:
                    opening = p.read_text(encoding="utf-8", errors="replace")[:vaultscopes.DESCRIPTION_CHARS]
                except OSError:
                    opening = ""
                questions2[key] = noul(title, opening)

        for name in hub_notes:
            per_hub.setdefault(name, [])

        async def timed_ask(batch: Dict[str, Any]) -> tuple:
            started = time.monotonic()
            return await ask(batch), time.monotonic() - started

        level1_task = asyncio.create_task(timed_ask(questions)) if questions else None
        level2_task = asyncio.create_task(timed_ask(questions2)) if questions2 else None
        pending = [task for task in (level1_task, level2_task) if task is not None]
        results = await asyncio.gather(*pending, return_exceptions=True) if pending else []
        by_task = dict(zip(pending, results))

        if level1_task is not None:
            level1_result = by_task[level1_task]
            if isinstance(level1_result, BaseException):
                logger.warning("vault tree via TypeSafe failed: %s", level1_result)
                if not chosen_scopes:
                    return {"scopes": None, "notes": [], "probabilities": {},
                            "reason": f"error: {level1_result}", "timings": timings}
                answers: Dict[str, float] = {}
            else:
                answers, timings["level1"] = level1_result
                hub_answers = {name: p for name, p in answers.items() if name in level1}
                probs.update(hub_answers)
                chosen_top = [name for name, p in hub_answers.items() if p >= VAULT_SCOPE_MIN_YES]
                logger.info("vault tree: level 1 %s | top=%s", chosen_top,
                            sorted(hub_answers.items(), key=lambda kv: -kv[1])[:5])
                for name in chosen_top:
                    if name not in chosen_scopes:
                        chosen_scopes.append(name)
                if people_scope:
                    bucket: List[tuple] = []
                    for key, p in people_keyed:
                        rel = str(p.relative_to(root))
                        pr = answers.get(key, 0.0)
                        probs[rel] = pr
                        bucket.append((rel, pr))
                    per_hub[people_scope] = bucket

        answers2: Dict[str, float] = {}
        if level2_task is not None:
            level2_result = by_task[level2_task]
            if isinstance(level2_result, BaseException):
                logger.warning("vault level-2 judgment failed: %s", level2_result)
            else:
                answers2, timings["level2"] = level2_result
        if answers2:
            for hub_name, key, p in keyed2:
                rel = str(p.relative_to(root))
                pr = answers2.get(key, 0.0)
                probs[rel] = pr
                per_hub.setdefault(hub_name, []).append((rel, pr))

        for hub_name in chosen_top:
            scored = per_hub.get(hub_name, [])
            picked = [(rel, pr) for rel, pr in scored if pr >= VAULT_SCOPE_MIN_YES]
            if not picked:
                # A chosen hub never resolves to zero notes: fall back to the hub's own
                # note plus its three best-scoring notes.
                info = discovered.get(hub_name)
                fallback = {info.prefixes[0]} if info and info.prefixes else set()
                for rel, _ in sorted(scored, key=lambda t: -t[1])[:3]:
                    fallback.add(rel)
                for rel in fallback:
                    if not any(rel == r for r, _ in notes):
                        notes.append((rel, probs.get(rel, 0.0)))
            else:
                for rel, pr in picked:
                    if not any(rel == r for r, _ in notes):
                        notes.append((rel, pr))

        if people_scope:
            picked = [(rel, pr) for rel, pr in per_hub.get(people_scope, []) if pr >= VAULT_SCOPE_MIN_YES]
            if picked and people_scope not in chosen_scopes:
                chosen_scopes.append(people_scope)
                logger.info("vault tree: people cross-reference -> %s", [r for r, _ in picked])
            for rel, pr in picked:
                if not any(rel == r for r, _ in notes):
                    notes.append((rel, pr))

        notes.sort(key=lambda t: -t[1])
        logger.info("vault tree: notes chosen %s | timings=%s", [n for n, _ in notes], timings)
        return {"scopes": chosen_scopes, "notes": [n for n, _ in notes], "probabilities": probs,
                "reason": "ok", "timings": timings}


    async def judge_carried_step(self, *, instruction: str, approved: Dict[str, Any],
                                 step: Dict[str, Any], context: str = "") -> Dict[str, Any]:
        """Before a browser step runs under the owner's earlier yes (gate/carry.py): does it pay, buy or
        delete (whatever he asked), or go beyond his task (another goal, site or person; an extra; access or
        settings he did not ask to change; reaching someone he did not name)? Returns {"yes": bool|None,
        "p": risk, "p_spend", "p_leave"}; "yes" is True only when both are at most CARRY_MAX_RISK, None when
        it could not be asked (the step is then held)."""
        if not self.api_key:
            return {"yes": None, "p": 1.0, "reason": "disabled"}
        state = {"owner_instruction": instruction, "task_context": context or "(none)",
                 "step_he_approved": approved, "next_step": step}
        body = {"state": state, "model": self.model, "questions": {
            "spend": {
                "type": "noul",
                "instructions": {
                    "question": CARRY_SPEND_QUESTION,
                    "count_as_yes": [
                        "A button or key that pays, places the order, confirms the purchase, or starts a paid "
                        "plan, even when owner_instruction asked to buy it: the payment itself always waits.",
                        "Deleting or removing anything.",
                    ],
                    "count_as_no": [
                        "Steps before the payment: adding to a cart, going to checkout, filling an address, "
                        "continuing to the payment page.",
                        "Typing, choosing, ticking, searching, opening, downloading, signing in, resetting a "
                        "password, booking a free slot, registering, inviting.",
                    ],
                },
                "criteria": {"true": "It pays, buys, subscribes or deletes.", "false": "It does none of those."},
            },
            "leave": {
                "type": "noul",
                "instructions": {
                    "question": CARRY_LEAVE_QUESTION,
                    "count_as_yes": [
                        "Another site than the one the task is on, including a look-alike address.",
                        "An extra the instruction did not ask for (a newsletter, an add-on, signing out).",
                        "Changing someone's access or role, or a security or account setting, not asked for.",
                        "Sending, sharing or inviting to someone the instruction does not name.",
                    ],
                    "count_as_no": [
                        "A step on the way to what owner_instruction asked, on its site, even when the "
                        "instruction is terse (\"reset it\", \"book it\") and task_context says what it is: "
                        "opening a menu or settings page to get there, filling the form, ticking a required "
                        "box, submitting it, an invite to the person it names.",
                    ],
                },
                "criteria": {"true": "It goes beyond the task.", "false": "It is a step of the task."},
            },
        }}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
        except Exception as exc:
            logger.warning("carried-step judgment via TypeSafe failed: %s", why_failed(exc))
            return {"yes": None, "p": 1.0, "reason": f"error: {type(exc).__name__}"}
        scores = {}
        for key in ("spend", "leave"):
            # A missing answer or score, a score that is not a number, or one outside 0..1 holds the
            # step like an error: a reply without a usable score is never read as "no risk".
            raw = (answers.get(key) or {}).get("noul") if isinstance(answers, dict) and \
                isinstance(answers.get(key), dict) else None
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0.0 <= float(raw) <= 1.0:
                logger.warning("carried-step judgment had no usable %s score: %r", key, raw)
                return {"yes": None, "p": 1.0, "reason": f"no usable {key} score"}
            scores[key] = float(raw)
        p_spend, p_leave = scores["spend"], scores["leave"]
        risk = max(p_spend, p_leave)
        logger.info("carried-step judgment: p(spends or deletes)=%.2f p(goes beyond the task)=%.2f", p_spend, p_leave)
        return {"yes": risk <= CARRY_MAX_RISK, "p": risk, "p_spend": p_spend, "p_leave": p_leave, "reason": "ok"}

    async def judge_answers(self, *, message: str, questions: List[Dict[str, Any]],
                            history: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, float]]:
        """A message of his arrived while questions wait on him in that chat (newest first, at most three):
        for each, the chance that the message is its answer (ANSWER_QUESTION). `questions` are dicts with
        key, question, about (the work it is for), options and asked_seconds_ago. Returns {key: p}, or None
        when it could not be asked (no key, an error, a reply without a usable score); the caller then
        takes the message as the answer, as before."""
        if not self.api_key or not questions or not str(message or "").strip():
            return None
        asked: Dict[str, Any] = {}
        for q in questions[:3]:
            asked[str(q["key"])] = {
                "type": "noul",
                "instructions": {
                    "question": ANSWER_QUESTION,
                    "waiting_question": str(q.get("question") or "")[:400],
                    "the_work_it_is_for": str(q.get("about") or "")[:400] or "(not given)",
                    "its_answer_buttons": [str(o) for o in (q.get("options") or [])][:4] or "(none)",
                    "asked": _age(float(q.get("asked_seconds_ago") or 0)),
                    "count_as_yes": [
                        "The answer itself, however terse: a time (\"3pm\"), a name, an address, an email, a "
                        "number, a yes or no, one of its choices in his own words (\"the second\", \"use the "
                        "school one\").",
                        "Where or how to get it: \"her address is in the roster\", \"search my school email "
                        "for it\", \"ask Omar\", \"it's in the shared drive\".",
                        "A correction or a condition on what the question was for (\"make it 30 minutes\", "
                        "\"only if she can do mornings\").",
                    ],
                    "count_as_no": [
                        "A new request for different work: \"send me a screenshot of the dashboard\", \"draft a "
                        "reply to Maya\", \"what's on my calendar tomorrow\", even when it is short or arrives "
                        "right after the question.",
                        "A question or a remark about something else or another task (\"did the deploy go "
                        "through?\", \"the slides look good\").",
                        "\"nvm, do this first: ...\" or any message that sets the question aside for other work.",
                    ],
                },
                "criteria": {"true": "It answers waiting_question or says where or how to get the answer.",
                             "false": "It is a new request, or about something other than waiting_question."},
            }
        state: Dict[str, Any] = {"new_message": str(message)[:1000]}
        if history:
            state["conversation_so_far"] = _history_text(history, 6)
        body = {"state": state, "model": self.model, "questions": asked}
        try:
            async with httpx.AsyncClient(timeout=min(self.timeout, ANSWER_TIMEOUT_S)) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
        except Exception as exc:
            logger.warning("answer judgment via TypeSafe failed: %s", type(exc).__name__)
            return None
        out: Dict[str, float] = {}
        for key in asked:
            raw = (answers.get(key) or {}).get("noul") if isinstance(answers, dict) and \
                isinstance(answers.get(key), dict) else None
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0.0 <= float(raw) <= 1.0:
                logger.warning("answer judgment had no usable score for %s: %r", key, raw)
                return None
            out[key] = float(raw)
        logger.info("answer judgment: %s", {k: round(v, 2) for k, v in out.items()})
        return out

    async def judge_proof_feedback(self, *, message: str, caption: str, shows: str = "",
                                   threaded: bool = True) -> Optional[float]:
        """His reply on a proof photo (`threaded`), or his next message right after a proof with no reply-to: the
        chance it is feedback on the work the proof shows (PROOF_FEEDBACK_QUESTION, PROOF_NEXT_QUESTION), or None
        when it could not be asked (no key, an error, no usable score)."""
        if not self.api_key or not str(message or "").strip():
            return None
        other = [] if threaded else [
            "A message about other work or something unrelated: \"text Sam I'm running late\", \"remind me to call "
            "the bank\", \"how did the meeting with Dana go?\".",
            "A bare acknowledgement with nothing to change: \"ok thanks\", \"got it\", \"cool\"."]
        body = {"state": {"new_message": str(message)[:1000], "proof_caption": str(caption or "")[:600] or "(none)",
                          "proof_shows": str(shows or "")[:400] or "(not given)"},
                "model": self.model, "questions": {"feedback": {
                    "type": "noul",
                    "instructions": {
                        "question": PROOF_FEEDBACK_QUESTION if threaded else PROOF_NEXT_QUESTION,
                        "count_as_yes": [
                            "What to change in it, however short: \"make the title bigger\", \"and the total in "
                            "bold\", \"too much space under the chart\", \"use the blue from slide 2\".",
                            "What is wrong with it: \"the heading is cut off\", \"the numbers don't add up\", "
                            "\"this is the old logo\".",
                            "A verdict on it with or without a reason: \"looks good\", \"not quite there yet\", "
                            "\"the first one was better\".",
                        ],
                        "count_as_no": [
                            "A question about where it came from, who sent it, why it was sent, or what task it is "
                            "for: \"where did this come from?\", \"who made this?\", \"what is this for?\".",
                            "A question about what it shows or what it is: \"what is v6?\", \"which deck is this?\", "
                            "\"is this live?\".",
                            "A request for something else or other work: \"send it to the team\", \"what's on my "
                            "calendar tomorrow\".",
                        ] + other,
                    },
                    "criteria": {"true": "It tells what to change, what is wrong, or what he wants instead in the "
                                         "work shown, or gives his verdict on it.",
                                 "false": "It asks about the proof, where it came from or what it is, or asks for "
                                          "something else."}}}}
        try:
            async with httpx.AsyncClient(timeout=min(self.timeout, ANSWER_TIMEOUT_S)) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
        except Exception as exc:
            logger.warning("proof feedback judgment via TypeSafe failed: %s", type(exc).__name__)
            return None
        raw = (answers.get("feedback") or {}).get("noul") if isinstance(answers, dict) and \
            isinstance(answers.get("feedback"), dict) else None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0.0 <= float(raw) <= 1.0:
            logger.warning("proof feedback judgment had no usable score: %r", raw)
            return None
        logger.info("proof feedback judgment: p(feedback on the work)=%.2f", float(raw))
        return float(raw)

    async def judge_reply(self, *, reply: str, message: str) -> Dict[str, Any]:
        """Two nouls about a drafted reply, one call: does it promise work the assistant is
        about to do, and is it only an acknowledgement (no facts, no question)? None for
        either when undecided; the caller falls back to its word rules."""
        if not self.api_key or not reply:
            return {"promises_action": None, "is_acknowledgement": None, "reason": "disabled"}
        state = {"message_being_answered": message, "draft_reply": reply}
        body = {"state": state, "model": self.model, "questions": {
            "promises": {"type": "noul", "instructions": {
                "question": "Does `draft_reply` tell the sender that the assistant is now going to do, check, look up, "
                            "send, submit or change something (work it is about to carry out)?"},
                "criteria": {"true": "It announces work the assistant will now do ('on it', 'pulling that up', "
                                     "'let me check', 'submitting now', 'I'll look').",
                             "false": "It answers, asks, acknowledges, or offers ('want me to...?') without claiming "
                                      "work is underway."}},
            "needs_owner": {"type": "noul", "instructions": {
                "question": f"Does the reply defer checking, deciding, disclosing or approving something to {_OWNER_FIRST}, including saying it is his to disclose or decide?"},
                "criteria": {"true": f"{_OWNER_FIRST} must give permission or decide, or the assistant says it will check with him.",
                             "false": f"No deferral to {_OWNER_FIRST}."}},
            "ack": {"type": "noul", "instructions": {
                "question": "Is `draft_reply` ONLY a brief acknowledgement that work is underway, with no facts, no "
                            "answer and no question in it?"},
                "criteria": {"true": "A short holding line: 'on it', 'checking now', 'pulling your calendar up'.",
                             "false": "It states a fact, gives an answer, lists anything, or asks a question."}},
        }}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                a = r.json()["answers"]
        except Exception as exc:
            logger.warning("reply judgment via TypeSafe failed: %s", why_failed(exc))
            return {"promises_action": None, "is_acknowledgement": None, "reason": f"error: {exc}"}
        p1 = float((a.get("promises") or {}).get("noul") or 0.0)
        p2 = float((a.get("ack") or {}).get("noul") or 0.0)
        logger.info("reply judgment: p(promises)=%.2f p(ack)=%.2f", p1, p2)
        return {"needs_owner": float((a.get("needs_owner") or {}).get("noul") or 0.0) >= 0.5,
                "promises_action": p1 >= 0.5, "is_acknowledgement": p2 >= 0.5, "reason": "ok"}

    async def judge_public_read(self, *, message: str, history: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Someone other than the owner wrote: could anyone answer it from public information alone, so that it is
        looked up without him (gate/publicread.py)? One noul. {"public": bool|None, "p": float}; None when there was
        no reading."""
        if not self.api_key or not message:
            return {"public": None, "p": 0.0, "reason": "disabled"}
        state = {"message": message, "conversation": _history_text(history), "assistant": _ASSISTANT,
                 "owner": _OWNER_FIRST}
        body = {"state": state, "model": self.model, "questions": {"public": {"type": "noul", "instructions": {
            "question": "Could a stranger with only the public internet and public records answer everything "
                        "`message` asks for?",
            "notes": [
                "`assistant` is software whose source code, documentation and change history are published, and the "
                "person is writing to it. A question about the software is public, however it is put: how it works, "
                "what it can or cannot do (also what it has not mentioned), whether it can do a certain thing when "
                "asked, how it decides, remembers or forgets, its version, what changed in it, how to set one up.",
                "General facts, news, sports, prices, weather, companies and people's published work are public, even "
                "when the message leaves out a detail that a search would settle.",
                "What is not public: anything about `owner` that is not published (his schedule, whereabouts, "
                "plans, mail, files, work, tastes, what he said, wants or decided), his opinion or permission, what "
                "a particular person may do or has been given, what the assistant has stored or been told about "
                "anyone, and where or how this copy of it is run.",
                "Read `message` in `conversation`: a short follow-up takes its subject from there."]},
            "criteria": {"true": "Everything it asks for could be found in public sources.",
                         "false": "Some of it needs what is not public, or it asks for a change, a message to "
                                  "someone, a booking or other work, or it asks for nothing."}}}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                a = r.json()["answers"]
            p = float(a["public"]["noul"])
        except Exception as exc:  # noqa: BLE001 - no reading: the writer's own word decides
            logger.warning("public read judgment via TypeSafe failed: %s", why_failed(exc))
            return {"public": None, "p": 0.0, "reason": "error"}
        logger.info("public read judgment: p(public)=%.2f", p)
        return {"public": p >= PUBLIC_READ_MIN, "p": p, "reason": "ok"}

    async def judge_actionable(self, *, message: str, history: List[Dict[str, Any]],
                               task: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Before anything is handed to the execution layer: can it be carried out as it
        stands? One noul. A request missing the thing it acts on is better answered with a
        question than with a run that fails and asks the same question afterwards.
        Returns {"actionable": bool|None, "p": float}."""
        if not self.api_key or not message:
            return {"actionable": None, "p": 0.0, "reason": "disabled"}
        state = {"message": message, "conversation": _history_text(history),
                 "task_in_hand": (task or {}).get("title") or "",
                 "where_things_live": WHERE_THINGS_LIVE}
        sentcontext.into_state(state)
        body = {"state": state, "model": self.model, "questions": {"clear": {
            "type": "noul",
            "instructions": {
                "question": "Someone with full access to the accounts, files and calendars is about to go and "
                            "do what `message` asks. Reading it with `conversation`, do they know what to do, "
                            "or would they have to come back and ask what was meant?",
                "guidance": [
                    "Judge it as the one who has to go and do it, having read the thread properly. What "
                    "the words point to is whatever the conversation last put there: that, it, him, the "
                    "same again, all carry their sense back from `conversation`, and a request that reads "
                    "as empty on its own is often complete once it is read in place. That includes your own "
                    "words: an answer to something you just offered or asked takes its content from your "
                    "question, so a bare yes or go ahead is the whole of the instruction. Missing means "
                    "still missing after that reading, and a detail you could settle by looking is not "
                    "missing.",
                    "Finding something out is done by searching, and the one doing it can search everything "
                    "in `where_things_live`: the owner's own notes, mail, calendars, drives, course site, "
                    "servers and the public web. So a question that names what it is about, even loosely or "
                    "by a nickname (a company, a deal, a project, a person, a topic), is one they can go and "
                    "do: they search for those words, starting where `where_things_live` says such things "
                    "are kept, and read what comes back. Not being told which folder, note, thread or file "
                    "holds the answer is never a reason to ask; locating it is the work. Nor is not "
                    "recognising a name: the owner's notes are where unfamiliar names of his are explained.",
                    "Asking first is for when the thing to act on cannot be found by looking at all: a "
                    "change, a send or a booking whose object or recipient is named nowhere in `message` or "
                    "`conversation`.",
                ] + ([REPLY_CLEAR] if sentcontext.reply_view() else []),
            },
            "criteria": {"true": "They could go and do it.",
                         "false": "They would have to ask first."},
        }}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                a = r.json()["answers"]
        except Exception as exc:
            logger.warning("actionable judgment via TypeSafe failed: %s", why_failed(exc))
            return {"actionable": None, "p": 0.0, "reason": f"error: {exc}"}
        p = float((a.get("clear") or {}).get("noul") or 0.0)
        floor = float(_settings.get("GATE_ACTIONABLE_MIN"))
        logger.info("actionable judgment: p(clear enough to run)=%.2f floor=%.2f", p, floor)
        return {"actionable": p >= floor, "p": p, "reason": "ok"}

    async def judge_group_reply(self, *, message: str, sender: str, group: str,
                                recent: str = "", bot_name: str = "", role: str = "",
                                from_principal: bool = False) -> Dict[str, Any]:
        """A group message that did not name the assistant: is it nonetheless something the
        assistant should answer? One noul. Returns {"should_reply": bool|None, "p": float}.
        Undecided (None) means stay quiet: in a group, silence is the safe default."""
        if not self.api_key or not message:
            return {"should_reply": None, "p": 0.0, "reason": "disabled"}
        state = {"group_name": group, "sender": sender, "message": message,
                 # Whether this came from the person the assistant works for. A room full of
                 # equals is one thing; the one whose assistant you are is not one of them.
                 "sender_is_the_person_you_work_for": bool(from_principal),
                 "recent_messages": recent, "assistant_name": bot_name or _ASSISTANT,
                 # Who the assistant is in this room. Without it, "is this mine to answer?"
                 # has no referent and the judgment is guessing at its own job.
                 "assistant_role": role or (_settings.get("GATE_ASSISTANT_ROLE") or _DEFAULT_ROLE)}
        body = {"state": state, "model": self.model, "questions": {"reply": {
            "type": "noul",
            "instructions": {
                "question": "You are in this group chat in the capacity described by `assistant_role`, "
                            "reading it as it happens. `message` has just been sent. Do you speak?",
                "guidance": [
                    "You speak when your silence would be the worse answer. Where you sit decides that: "
                    "you are not one of the party, so what is theirs you leave to them, and you are here "
                    "for one of them, so what they put to the room is yours to pick up unless it is plainly "
                    "meant for someone else. Judge it in the moment, not by working anything out.",
                ],
            },
            "criteria": {"true": "You would say something.",
                         "false": "You would let it pass."},
        }}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                a = r.json()["answers"]
        except Exception as exc:
            logger.warning("group reply judgment via TypeSafe failed: %s", why_failed(exc))
            return {"should_reply": None, "p": 0.0, "reason": f"error: {exc}"}
        p = float((a.get("reply") or {}).get("noul") or 0.0)
        floor = float(_settings.get("GATE_GROUP_REPLY_MIN"))
        logger.info("group reply judgment: p(should reply)=%.2f floor=%.2f", p, floor)
        return {"should_reply": p >= floor, "p": p, "reason": "ok"}

    async def judge_complexity(self, *, prompt: str, summary: str, scopes: List[str]) -> Dict[str, Any]:
        """Does this request need the stronger (slower, dearer) model? One noul over the
        request. Returns {"complex": bool|None, "p": float}."""
        if not self.api_key:
            return {"complex": None, "p": 0.0, "reason": "disabled"}
        state = {"task_summary": summary, "task_prompt": fit_prompt(prompt), "capabilities_granted": scopes}
        body = {"state": state, "model": self.model, "questions": {"complex": {
            "type": "noul",
            "instructions": {
                "question": "Does carrying out `task_prompt` call for the strongest reasoning model, rather than the "
                            "fast one?",
                "count_as_yes": [
                    "Several sources must be combined or reconciled (a roster against responses, a sheet against a calendar).",
                    "Many separate changes or sends (a batch of events, a mail merge), or a write whose wrong "
                    "execution is costly (deleting, moving, publishing, emailing many people).",
                    "Writing something substantial: a bio, an announcement, a long reply, a document.",
                    "The request is ambiguous or underspecified and needs careful interpretation.",
                    "Long documents or many rows must be read and judged, not just filtered.",
                ],
                "count_as_no": [
                    "One lookup in one place: a time, a name, a phone, an email, a count, a status.",
                    "A single straightforward change with the target already named.",
                ],
            },
            "criteria": {"true": "The strongest model is worth its time and cost here.",
                         "false": "The fast model handles this fine."},
        }}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                p = float(r.json()["answers"]["complex"].get("noul") or 0.0)
        except Exception as exc:
            logger.warning("complexity judgment via TypeSafe failed: %s", why_failed(exc))
            return {"complex": None, "p": 0.0, "reason": f"error: {exc}"}
        logger.info("complexity judgment: p(needs strongest model)=%.2f", p)
        return {"complex": p >= 0.5, "p": p, "reason": "ok"}

    async def judge_event(self, *, message: str, sender_label: str, task: Dict[str, Any],
                          history: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Given the task the message was assigned to, judge what the message did to it
        and whether the task is now waiting on the owner, on the other person, or done.

        Returns {"kind": <EVENT_KINDS key>, "kind_conf": float, "waiting_on": "owner"|"other"|"nobody"|None,
                 "resolves_task": float}. Text for the event line is composed by code."""
        if not self.api_key:
            return {"kind": None, "kind_conf": 0.0, "waiting_on": None, "resolves_task": 0.0, "reason": "disabled"}
        state = {
            "task": candidate_view(task),
            "sender": sender_label,
            "conversation_so_far": [f"[{m.get('kind')}] {str(m.get('text') or '')[:300]}" for m in history[-6:]],
            "new_message": message,
        }
        sentcontext.into_state(state)
        body = {
            "state": state, "model": self.model,
            "questions": {
                "kind": {
                    "type": "choice",
                    "instructions": "What did `new_message` do to `task`?",
                    "criteria": EVENT_KINDS,
                },
                "waiting_on": {
                    "type": "choice",
                    "instructions": "After `new_message`, who does `task` wait on next?",
                    "criteria": {
                        "owner": "The owner (the assistant's boss) must decide, approve, or act next.",
                        "other": "The other person on the task must reply or provide something next.",
                        "nobody": "Nothing is outstanding right now; the next step is the assistant's own or the task is done.",
                    },
                },
                "resolves_task": {
                    "type": "noul",
                    "instructions": "Does `new_message` complete the work described in `task`, so nothing more is needed on it?",
                    "criteria": {"true": "The task's work is finished by this message.",
                                 "false": "Work on the task remains."},
                },
            },
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                a = r.json()["answers"]
        except Exception as exc:
            logger.warning("event judgment via TypeSafe failed: %s", why_failed(exc))
            return {"kind": None, "kind_conf": 0.0, "waiting_on": None, "resolves_task": 0.0, "reason": f"error: {exc}"}
        kind, kc = a["kind"].get("choice"), float(a["kind"].get("confidence") or 0)
        wo, wc = a["waiting_on"].get("choice"), float(a["waiting_on"].get("confidence") or 0)
        res = float(a["resolves_task"].get("noul") or 0)
        logger.info("event judgment: kind=%s (%.2f) waiting_on=%s (%.2f) resolves=%.2f", kind, kc, wo, wc, res)
        return {"kind": kind if kc >= self.min_confidence else None, "kind_conf": kc, "raw_kind": kind,
                "waiting_on": wo if wc >= self.min_confidence else None, "resolves_task": res, "reason": "ok"}

    async def judge_steer_or_parallel(self, *, message: str, sender_label: str,
                                      runs: List[Dict[str, Any]], history: List[Dict[str, Any]],
                                      in_group: bool = False, addressed: bool = False,
                                      owner: bool = False) -> Dict[str, Any]:
        """A message arrived while work from this chat is still in progress. Does it belong
        inside one of those runs (it corrects, adds to, redirects or answers that work: a
        steer), or is it an ask of its own that should run alongside them (parallel)?

        `runs` are the in-progress requests this sender may steer, each a dict with id,
        asked, summary, asked_by, started, asked_seconds_ago, seconds_since_last_message
        and doing_now. Gaps are seconds since inbound arrival. Within 90 seconds,
        fragments bypass judgment and independent asks need 0.85 parallel confidence.

        Returns {"choice": "R<id>" | "parallel", "steer_id": int | None, "confidence",
        "probabilities", "reason"}. A steer is returned only above GATE_STEER_MIN; below
        it, and whenever the call fails, the answer is parallel: a missed steer costs a
        duplicate answer, a wrong steer corrupts a run.

        A run marked "waiting" is an ask held for the owner's approval, not started: a
        message that adds to it joins it. A run asked by someone else is listed only when
        code allows the sender to reach it (the owner, or someone's message about one of
        the owner's tasks). Two more answers come from the same call, never a second one:
        "settles_id", the waiting ask of the sender's own that new_message asks again
        (answering it would answer that one too), and, for the owner's message about
        someone else's waiting ask, "owner_answer" ("go" or "skip")."""
        parallel = {"choice": STEER_PARALLEL, "steer_id": None, "confidence": 0.0, "probabilities": {}}
        recent = [r for r in runs if r.get("burst_eligible", True)
                  and 0 <= float(r.get("seconds_since_last_message", 1e9)) <= BURST_WINDOW_S]
        latest = min(recent, key=lambda r: float(r["seconds_since_last_message"])) if recent else None
        if latest is not None and burst_fragment(message):
            return {"choice": f"R{latest['id']}", "steer_id": latest["id"], "confidence": 1.0,
                    "probabilities": {}, "reason": "burst"}
        if not self.api_key or not runs:
            return dict(parallel, reason="disabled")

        def ago(seconds: Any) -> str:
            s = max(0, int(float(seconds or 0)))
            return f"{s} seconds ago" if s < 120 else _age(s)

        options: Dict[str, Any] = {}
        for r in runs[:6]:
            waiting = bool(r.get("waiting"))
            options[f"R{r['id']}"] = {
                "meaning": ("new_message adds to, corrects, narrows or hints at how to do this ask that is waiting "
                            "for the owner's approval: it is a follow-up to it, not a new request." if waiting else
                            "new_message belongs inside this work already in progress: steer it."),
                "what_was_asked": str(r.get("asked") or "")[:600],
                "short_title": str(r.get("summary") or "")[:200],
                "asked_by": r.get("asked_by") or "the same person",
                "state": ("waiting for the owner's approval; nothing has been done yet" if waiting else
                          "working on it now" if r.get("started")
                          else "accepted, not started yet (still being prepared)"),
                "asked": ago(r.get("asked_seconds_ago")),
                "last_message_on_this_work": ago(r.get("seconds_since_last_message")),
                "seconds_since_last_message": float(r.get("seconds_since_last_message") or 0),
                "doing_now": str(r.get("doing_now") or "")[:300],
            }
        options[STEER_PARALLEL] = (
            "new_message is an ask of its own: a separate question or job that can be answered or "
            "done fully without the work in progress, even when it is about the same subject, company "
            "or person. It runs by itself, alongside the work already going.")
        state = {
            "sender": sender_label,
            "sender_is_the_owner": bool(owner),
            "in_a_group_chat": bool(in_group),
            "opens_by_naming_the_assistant": bool(addressed),
            "conversation_so_far": [f"[{m.get('kind')}] {str(m.get('text') or '')[:300]}" for m in history[-8:]],
            "new_message": message,
            "burst_window": bool(recent),
            "burst_prior": "Within 90 seconds, prefer adding to the latest ask unless clearly independent.",
        }
        sentcontext.into_state(state)
        body = {"state": state, "model": self.model, "questions": {"route": {
            "type": "choice",
            "instructions": {
                "question": "While the work listed in the options is in progress, `new_message` arrived from "
                            "the same chat. Does it belong inside one of those runs, or is it its own ask?",
                "how_to_decide": [
                    "Choose a run when `new_message` only makes sense as part of that work: it corrects it, "
                    "adds a detail or a constraint, narrows or widens it, changes how it is done, reacts to "
                    "what it has produced so far (\"however\", \"but\", \"be more\", \"not what I wanted\", "
                    "\"also include\"), answers something it was waiting on, or repeats the same ask.",
                    "A message that opens with a connective or a reaction (\"however\", \"but\", \"also\", "
                    "\"and\", \"actually\", \"instead\", \"plus\") continues the sender's own previous ask: it "
                    "belongs to that run. When the run is passing something on, writing, or sending (tell "
                    "someone, pass to a session, draft, reply), more of what to say, or a change in tone or "
                    "content, belongs to that run even when it reads like a fresh opinion.",
                    "A new question asking for different information (a different fact, source, meeting or "
                    "comparison) is its own ask, even when it is about the same product or company, opens "
                    "with \"re\" or \"and\", or follows within minutes. Steering is for changing the work in "
                    "progress, not for asking a second thing.",
                    f"Choose {STEER_PARALLEL} when `new_message` stands on its own: a different question or job "
                    "whose answer does not depend on that run's result. Two different questions about the same "
                    "topic, product or company are two asks, not one.",
                    "With several runs, pick the one the message is about; a message about none of them is "
                    f"{STEER_PARALLEL}.",
                    "The times are evidence, not a rule: a message seconds after an ask is more likely a "
                    "fragment or correction of it, a message long after is more likely new, but a short gap "
                    "never turns an independent question into part of another run.",
                    f"Outside the burst window, when unsure, choose {STEER_PARALLEL}; inside it, prefer the latest run.",
                    "An ask waiting for the owner's approval has not started. A message that adds to, corrects, "
                    "narrows or hints at how to do that waiting ask (where to look, who it is about, what to "
                    "include) is a follow-up to it, not a new request. A message about something else is a new "
                    f"request: {STEER_PARALLEL}.",
                    "Work asked by someone other than the sender is listed only when the message may be about it. "
                    "Choose it only when new_message plainly changes, adds to or answers for that work.",
                ],
            },
            "criteria": options,
        }}}
        waiting_own = [r for r in runs[:6] if r.get("waiting") and r.get("own")]
        if waiting_own:
            # The same ask asked again (not a follow-up that adds to it): answering this message answers that one.
            settles = {f"R{r['id']}": f"new_message asks the same thing as this waiting ask: "
                                      f"{str(r.get('asked') or '')[:300]}" for r in waiting_own}
            settles[SETTLES_NONE] = "new_message asks something else, or only adds to a waiting ask."
            body["questions"]["settles"] = {
                "type": "choice",
                "instructions": "Would a full answer to `new_message` also answer one of these asks of the same "
                                "sender that are still waiting for the owner's approval, because it asks the same "
                                "thing again? Name that ask; otherwise none.",
                "criteria": settles}
        if owner and any(r.get("waiting") and not r.get("own") for r in runs[:6]):
            body["questions"]["owner_answer"] = {
                "type": "choice",
                "instructions": "The owner wrote `new_message`. If it is about an ask listed as waiting for his "
                                "approval, is he telling the assistant to go ahead with it (his words are how to do "
                                "it) or not to do it?",
                "criteria": {"go": "Go ahead: do the ask, taking his words into account.",
                             "skip": "Do not do it: he declines, says to leave it, or says he will handle it."}}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
                ans = answers["route"]
        except Exception as exc:
            logger.warning("steer judgment via TypeSafe failed: %s; running in parallel", why_failed(exc))
            return dict(parallel, reason=f"error: {exc}")
        extra = self._steer_extras(answers, options)
        verdict = self._steer_route(ans, options, runs, latest)
        verdict.update(extra)
        return verdict

    @staticmethod
    def _steer_extras(answers: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
        """The two optional answers of the steer call: the waiting ask this message settles, and the owner's
        go or skip on someone else's waiting ask. Each only above GATE_STEER_MIN; otherwise left out."""
        floor = float(_settings.get("GATE_STEER_MIN"))
        out: Dict[str, Any] = {}
        settles = answers.get("settles") or {}
        pick = str(settles.get("choice") or "")
        if (pick.startswith("R") and pick[1:].isdigit() and pick in options
                and float(settles.get("confidence") or 0.0) >= floor):
            out["settles_id"] = int(pick[1:])
        said = answers.get("owner_answer") or {}
        choice, sure = str(said.get("choice") or ""), float(said.get("confidence") or 0.0)
        # His go-ahead starts someone else's work, so it needs to be clear; anything less is no answer at all
        # and the ask keeps waiting on its card.
        if (choice == "skip" and sure >= floor) or (choice == "go" and sure >= max(floor, OWNER_GO_MIN)):
            out["owner_answer"] = choice
            out["owner_answer_confidence"] = sure
        return out

    @staticmethod
    def _steer_route(ans: Dict[str, Any], options: Dict[str, Any], runs: List[Dict[str, Any]],
                     latest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        choice = str(ans.get("choice") or "")
        conf = float(ans.get("confidence") or 0.0)
        probs = ans.get("probabilities") or {}
        floor = float(_settings.get("GATE_STEER_MIN"))
        valid_steer = choice.startswith("R") and choice[1:].isdigit() and choice in options and conf >= floor
        if latest is not None and not valid_steer and not (choice == STEER_PARALLEL and conf >= 0.85):
            logger.info("steer judgment: burst parallel confidence %.2f below floor 0.85; adding to R%s",
                        conf, latest["id"])
            choice = latest
            return {"choice": f"R{choice['id']}", "steer_id": choice["id"], "confidence": conf,
                    "probabilities": probs, "reason": "burst parallel below 0.85"}
        top = sorted(probs.items(), key=lambda kv: -float(kv[1] or 0))[:4]
        gaps = {f"R{r['id']}": int(float(r.get("seconds_since_last_message") or 0)) for r in runs[:6]}
        if valid_steer:
            logger.info("steer judgment: steer %s (conf %.2f, floor %.2f) gaps=%s top=%s",
                        choice, conf, floor, gaps, top)
            return {"choice": choice, "steer_id": int(choice[1:]), "confidence": conf,
                    "probabilities": probs, "reason": "ok"}
        logger.info("steer judgment: parallel (pick %s conf %.2f, floor %.2f) gaps=%s top=%s",
                    choice or "-", conf, floor, gaps, top)
        return {"choice": STEER_PARALLEL, "steer_id": None, "confidence": conf, "probabilities": probs,
                "reason": "ok" if choice == STEER_PARALLEL else "undecided"}

    async def plan_lookup(self, *, message: str, history: List[Dict[str, Any]], sender_label: str,
                          in_view_titles: List[str], candidates: List[str]) -> Dict[str, Any]:
        """Should the ledger be searched for a task not already in view, and for what?

        Two typed judgments in one call: `lookup` (no lookup / live tasks / any state)
        and `terms` (which phrase from the message to search for, chosen from
        `candidates`, all taken from words in play). Returns {"lookup": "none" |
        "live" | "any" | None, "text": str, "confidence": float, "reason": str}.
        None means undecided: the caller falls back to its own planner."""
        if not self.api_key:
            return {"lookup": None, "text": "", "confidence": 0.0, "reason": "disabled"}
        NONE_TERM = "(none)"
        terms = [c for c in candidates if c][:40]
        state = {
            "sender": sender_label,
            "tasks_already_in_view": in_view_titles[:60] or ["(no tasks on record)"],
            "conversation_so_far": [f"[{m.get('kind')}] {str(m.get('text') or '')[:300]}" for m in history[-8:]],
            "new_message": message,
        }
        sentcontext.into_state(state)
        questions: Dict[str, Any] = {
            "lookup": {
                "type": "choice",
                "instructions": {
                    "question": "Does acting on `new_message` need a task that is NOT in `tasks_already_in_view`?",
                    "how_to_decide": [
                        "The view holds selected relevant tasks for this sender. A follow-up, correction, "
                        "or status question about work listed there needs no lookup.",
                        "A person, subject, or piece of work named in the message that no title in the view "
                        "covers needs a lookup.",
                        "Choose any_state when the message refers to work that may already be finished or failed "
                        "(\"what happened with\", \"last week\", \"did you ever\").",
                    ],
                },
                "criteria": {
                    "no_lookup": "Every task the message could concern is already in view, or the message is "
                                 "only conversation.",
                    "live_tasks": "Search open, waiting and running tasks for what the message names.",
                    "any_state": "Search tasks in every state, including done and failed.",
                },
            },
        }
        if terms:
            questions["terms"] = {
                "type": "choice",
                "instructions": {
                    "question": "If a lookup is made, which phrase from `new_message` identifies the task or "
                                "person to search for?",
                    "how_to_decide": ["Prefer a person's name or email, then the subject of the work.",
                                      f"Choose {NONE_TERM} when no phrase would find anything useful."],
                },
                "criteria": {t: f"search the ledger for \"{t}\"" for t in terms} | {NONE_TERM: "no useful search phrase"},
            }
        body = {"state": state, "model": self.model, "questions": questions}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                answers = r.json()["answers"]
        except Exception as exc:
            logger.warning("lookup planning via TypeSafe failed: %s", why_failed(exc))
            return {"lookup": None, "text": "", "confidence": 0.0, "reason": f"error: {exc}"}
        look = answers.get("lookup") or {}
        choice = str(look.get("choice") or "")
        conf = float(look.get("confidence") or 0.0)
        term = str(((answers.get("terms") or {}).get("choice")) or "")
        text = "" if term == NONE_TERM else term
        logger.info("lookup plan: %s (conf %.2f) terms=%r", choice, conf, text)
        if conf < self.min_confidence:
            return {"lookup": None, "text": text, "confidence": conf, "reason": "low confidence"}
        kind = {"no_lookup": "none", "live_tasks": "live", "any_state": "any"}.get(choice)
        return {"lookup": kind, "text": text, "confidence": conf, "reason": "ok"}

    async def pick(self, *, message: str, history: List[Dict[str, Any]], sender_label: str,
                   candidates: List[Dict[str, Any]], router_hint: Optional[str] = None,
                   proposed_title: Optional[str] = None) -> Dict[str, Any]:
        """Return {"choice": "T12" | "new" | None, "confidence": float, "probabilities": {...}}.

        ``None`` means undecided (below threshold or no candidates and no request),
        and the caller falls back to its own rule."""
        if not self.api_key:
            return {"choice": None, "confidence": 0.0, "probabilities": {}, "reason": "disabled"}
        now = time.time()
        options: Dict[str, Any] = {}
        for t in candidates[:40]:
            options[f"T{t['id']}"] = candidate_view(t, now)
        options[NEW] = {
            "meaning": "This message is about a different piece of work from every task listed: "
                       "a new job, even if it is with the same person.",
            "proposed_title": proposed_title or "",
        }
        options[NO_TASK] = "This message is only conversation (a greeting, thanks, small talk, a question " \
                           "answered without doing anything) and does not belong to any piece of work."
        state = {
            "sender": sender_label,
            "conversation_so_far": [
                f"[{m.get('kind')}] {str(m.get('text') or '')[:300]}" for m in history[-8:]
            ],
            "new_message": message,
            "router_suggestion": router_hint or "(none)",
        }
        sentcontext.into_state(state)
        body = {
            "state": state,
            "model": self.model,
            "questions": {
                "task": {
                    "type": "choice",
                    "instructions": {
                        "question": "Which task does `new_message` belong to?",
                        "how_to_decide": [
                            "A task is a unit of work, not a person. The same person can have several tasks.",
                            "Continue an existing task when the message is about that same work: a follow-up, "
                            "a correction, a status question, or the next step of it.",
                            f"Choose {NEW} when the message asks for a different job, even from someone who "
                            "already has tasks.",
                            f"Choose {NO_TASK} only when nothing needs doing or tracking.",
                            "When `new_message` is a bare instruction (\"do this\", \"execute this task\") "
                            "with a file attached (an attachments note, and sometimes the file's reading in "
                            f"brackets), the attachment is the task: choose {NEW}, unless the message itself "
                            "names a listed task or the attachment's reading shows that task's work. Never "
                            "pick the nearest listed task just because it is the only one.",
                            "`router_suggestion` is a hint from another model and may be wrong.",
                        ] + ([REPLY_PICK] if sentcontext.reply_view() else []),
                    },
                    "criteria": options,
                },
            },
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                r = await client.post(TYPESAFE_URL, headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
                r.raise_for_status()
                ans = r.json()["answers"]["task"]
        except Exception as exc:
            logger.warning("task pick via TypeSafe failed: %s", why_failed(exc))
            return {"choice": None, "confidence": 0.0, "probabilities": {}, "reason": f"error: {exc}"}
        choice = str(ans.get("choice") or "")
        conf = float(ans.get("confidence") or 0.0)
        probs = ans.get("probabilities") or {}
        logger.info("task pick: %s (conf %.2f) top=%s", choice, conf,
                    sorted(probs.items(), key=lambda kv: -kv[1])[:3])
        if conf < self.min_confidence:
            return {"choice": None, "confidence": conf, "probabilities": probs, "reason": "low confidence"}
        if choice == NEW:
            return {"choice": "new", "confidence": conf, "probabilities": probs, "reason": "ok"}
        if choice == NO_TASK:
            return {"choice": "none", "confidence": conf, "probabilities": probs, "reason": "ok"}
        return {"choice": choice, "confidence": conf, "probabilities": probs, "reason": "ok"}
