"""Card templates: what every card that asks the owner for something looks like, in one place.

The owner's rule (2026-12-14): the template of a card is deterministic. For each kind of card, which
parts it has, their order, their labels and its buttons are fixed here and come out the same every
time, on every surface (Telegram, the console's built card, iMessage). The words inside the parts are
not assembled here: the one sentence of what would be done, a question's wording and a draft are the
run's own words, as before. Nothing here calls a model.

Every card has the same parts, in this order (PARTS):

    headline   names the action and its object, and the person or place when there is one
    words      the draft (the exact words that would go out), or the one sentence of what would be done
    trigger    one line marked ↩: who asked, where and when
    buttons    the kind's verb, then Skip and Edit (and Draft, Always allow, More where they apply)

A headline is a pattern with named slots (TEMPLATES). The verb in it is fixed by the kind, never matched
from words in a tool's name. The first pattern whose slots are all filled, and that fits one line
(HEADLINE_MAX), is the headline; a pattern with an empty slot is never used. A call that fits no
specific kind gets the one generic pattern built from what the call is and where it acts: its own name
parts turned into words and its connection's title ("Create task on Example Crm").

The card opened (More, on Telegram) starts with the same headline as the card at rest, never with an
icon and a name ("📅 your calendar"; the owner's decision, 2026-12-14: "Headline first"). Under it, every
part whole, each said once. More is offered only when the opened card shows more than the card at rest.

One check runs where an ask is laid out for delivery (askcard.render_card, which every surface goes
through): a headline that is only a verb, only a filler ("a task", "Run", "Send", "Build a task"), or
has an empty slot is not sent as it is. It is rebuilt from the generic pattern and the case is logged
with the request, so it can be fixed where it came from. The ask still reaches him.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

PARTS = ("headline", "words", "trigger", "buttons")
HEADLINE_MAX = 90          # one line on a phone; a longer pattern's detail is left out, never cut
TRIGGER_MARK = "↩"

# Button labels (the callback data under each is fixed in askcard.buttons: yes / draft / no / edit /
# always / more). A question's answers are its own buttons, in the run's words.
SKIP, EDIT, DRAFT, ALWAYS, MORE, HIDE = "Skip", "Edit", "Draft", "Always allow", "More", "Hide"
HELD_BUTTONS = ("{verb}", DRAFT, EDIT, SKIP, ALWAYS, MORE)     # Draft only on an email, Always allow when offered
QUESTION_BUTTONS = ("{answers}", EDIT, MORE)
# A card that asks him about someone else's access (a request nothing of which is inside their access, or a running
# request's access ask): the action for this one time, Always allow (that, and the access saved for that person:
# gate/ownaccess.py), then Skip. Always allow is left off when nothing it asks about may be saved for anyone else.
PERSON_ACCESS_BUTTONS = ("{verb}", ALWAYS, SKIP)
# A question about the owner's own request posted in the group he asked in (gate/groupask.py): the question
# alone, as a reply to his message (the reply is its trigger, so no headline or trigger line), and its
# answers as buttons; no Edit or More, which belong to his own chat.
GROUP_QUESTION_BUTTONS = ("{answers}",)
START_BUTTONS = ("{verb}",)
# Something it offers to do on its own (a suggested task, a proposed standing goal): its action runs it as his own
# request, Skip dismisses it (gate/suggestions.py, goals.proposal_slot). No card that starts or approves a write says
# Yes or No (gate/writekinds.py): NO is kept only for old callers and is never a button.
NO = "No"
OFFER_BUTTONS = ("{verb}", SKIP)                         # a proposed standing goal
TAKE_ON = "Take on"                                      # a proposed standing goal's action
# A schedule or reminder waiting for his yes (gate/schedprop.py, schedules.py): its action, then Edit, then Skip.
# The action says what the yes does: a new schedule is set up, one that only messages him reminds him, a change to
# one he already has is changed.
SCHEDULE_VERBS: Dict[str, str] = {"set_up": "Set up", "remind": "Remind me", "change": "Change"}
SCHEDULE_BUTTONS = ("{verb}", EDIT, SKIP)
# Suggested-task actions come only from writekinds.record_buttons: the outgoing write and channel.
# Chat: Send only with its exact words; email: its existing draft/mailbox rules; never a bare Save.
# Internal work runs first. Words-first cards have Edit and Skip only; More opens extra content.
SUGGESTION_BUTTONS = ("{writes}", EDIT, SKIP, MORE)


@dataclass(frozen=True)
class Template:
    kind: str
    headline: Tuple[str, ...]                 # patterns with {slots}, tried in order
    slots: Mapping[str, str]                  # slot -> where its value comes from
    verb: str                                 # the label of the button that says yes
    words: str = "the one sentence of what would be done (the run's own words)"
    buttons: Tuple[str, ...] = HELD_BUTTONS
    note: str = ""


_EDITED = "{edited}: ✏️ after his edit, else empty"
# A goal change's card (gate/goaltools.py): its fields, one per line, every one filled from the held call's own
# arguments by code: Goal, Step, Waits on, Takes, Who; before → after for a change; Finish and Critical path when every
# open step has a real duration. Its action is the change's own named verb, then Edit and Skip.
_GOAL_WORDS = ("the fields, one per line: Goal, Step, Waits on (by name), Takes, Who; for a change before → after; "
               "Finish and Critical path when the durations are real")
GOAL_BUTTONS = ("{verb}", EDIT, SKIP)
_PERSON = "the person it reaches, by name (never an address, handle or number when a name is known)"

TEMPLATES: Dict[str, Template] = {t.kind: t for t in (
    # --- mail -------------------------------------------------------------------------------------
    Template("email", ("Email {person}{edited}",), {"person": _PERSON, "edited": _EDITED}, "Send",
             words="the subject line, who it goes to, then the email exactly as it goes out"),
    Template("email reply", ("Reply to {person}{edited}",), {"person": _PERSON, "edited": _EDITED}, "Send",
             words="the subject line, who it goes to, then the email exactly as it goes out"),
    Template("email forward", ("Forward to {person}{edited}",), {"person": _PERSON, "edited": _EDITED}, "Send",
             words="the subject line, who it goes to, then the email exactly as it goes out"),
    Template("email draft", ("Draft to {person}{edited}",), {"person": _PERSON, "edited": _EDITED}, "Draft",
             words="the subject line, then the draft exactly as it is saved in your mailbox"),
    Template("email draft reply", ("Draft reply to {person}{edited}",), {"person": _PERSON, "edited": _EDITED},
             "Draft", words="the subject line, then the draft exactly as it is saved in your mailbox"),
    Template("email draft forward", ("Draft forward to {person}{edited}",), {"person": _PERSON, "edited": _EDITED},
             "Draft", words="the subject line, then the draft exactly as it is saved in your mailbox"),
    # --- messages ---------------------------------------------------------------------------------
    Template("message", ("{channel} {person}{edited} — {line}", "{channel} {person}{edited}"),
             {"channel": "the channel it goes out on (Telegram, Text, WhatsApp, Message, iMessage, Post, Call)",
              "person": "the person or chat it reaches", "line": "the whole message, only when it is one short line",
              "edited": _EDITED}, "Send", words="the message exactly as it goes out"),
    Template("held message", ("Message {person}{edited} — {line}", "Message {person}{edited}"),
             {"person": "the person or chat it reaches", "line": "the whole message, only when it is one short line",
              "edited": _EDITED}, "Send", words="the message exactly as it goes out"),
    Template("reaction", ("React {emoji} to {person}{edited}",),
             {"emoji": "the reaction", "person": "whose message it reacts to", "edited": _EDITED}, "Send"),
    # --- calendar ---------------------------------------------------------------------------------
    Template("calendar add", ("Add {title} on {when}{edited}", "Add {title}{edited}", "Add an event on {when}{edited}",
                              "Add an event to your calendar{edited}"),
             {"title": "the event's title", "when": "when it starts (Fri 12/18 12:00 PM, else the day)",
              "edited": _EDITED}, "Create", words="the event's fields: title, time, place, Meet"),
    Template("calendar invite", ("Invite {people} to {title} on {when}{edited}", "Invite {people} to {title}{edited}",
                                 "Invite {people} to an event on {when}{edited}", "Invite {people} to an event{edited}"),
             {"people": "who is invited, by name", "title": "the event's title", "when": "when it starts",
              "edited": _EDITED}, "Create", words="the event's fields: title, time, place, Meet"),
    Template("calendar change", ("Change {title} on {when}{edited}", "Change {title}{edited}",
                                 "Change the event on {when}{edited}", "Change an event on your calendar{edited}"),
             {"title": "the event's title", "when": "when it starts", "edited": _EDITED}, "Update",
             words="the event's fields as they will be"),
    Template("calendar cancel", ("Cancel {title} on {when}{edited}", "Cancel {title}{edited}",
                                 "Cancel the event on {when}{edited}", "Cancel an event on your calendar{edited}"),
             {"title": "the event's title, from the call or what the run read about it",
              "when": "when it was", "edited": _EDITED}, "Delete", words="when it was"),
    Template("calendar answer", ("{answer} {title} from {person}{edited}", "{answer} {title}{edited}",
                                 "{answer} the invite from {person}{edited}", "{answer} an invite{edited}"),
             {"answer": "Accept / Decline / Answer maybe to", "title": "the event's title",
              "person": "who invited you", "edited": _EDITED}, "Send"),
    # --- code -------------------------------------------------------------------------------------
    Template("merge", ("Merge {repo}{edited} — {change}", "Merge {repo}{edited}"),
             {"repo": "the repository (and PR)", "change": "what the change does, then deploy when it deploys",
              "edited": _EDITED}, "Merge", words="the pull request"),
    Template("agent", ("Build {target}{model}{edited} — {work}", "Build {target}{model}{edited}",
                       "Build {work}{model}{edited}"),
             {"target": "the repository the agent works in", "work": "the first sentence of its brief",
              "model": "{model}: \" · Fable\" the model it runs on, one value (gate/agentmodel.py), empty before one is decided",
              "edited": _EDITED}, "Start", words="the brief, whole behind More"),
    # --- school -----------------------------------------------------------------------------------
    Template("school", ("Submit {work} for {course}{edited} — {due}", "Submit {work} for {course}{edited}"),
             {"work": "the quiz or assignment", "course": "the course", "due": "when it is due",
              "edited": _EDITED}, "Submit", words="each question with its answer and why, or the file"),
    Template("submit", ("Submit {work}{edited} — {detail}", "Submit {work}{edited}"),
             {"work": "the course and assignment", "detail": "the files", "edited": _EDITED}, "Submit"),
    Template("post", ("Post {place}{edited} — {line}", "Post {place}{edited}"),
             {"place": "the discussion it goes to", "line": "the whole post, only when it is one short line",
              "edited": _EDITED}, "Post", words="the post exactly as it goes out"),
    Template("data change", ("Change {what} on {connection}{edited}",),
             {"what": "who or what it changes", "connection": "the connection's title", "edited": _EDITED},
             "Run", words="every field of the call"),
    Template("message delete", ("Delete {what} on {connection}{edited}",),
             {"what": "how many of the assistant's own messages, and the chat they are in",
              "connection": "the channel's title", "edited": _EDITED},
             "Delete", words="each message by when it was sent and its opening words"),
    # --- the browser ------------------------------------------------------------------------------
    Template("web", ("{step} {thing}{edited}", "{step} on {site}{edited}"),
             {"step": "the step's verb (Click, Type, Open, Press, Choose, Upload ...)",
              "thing": "what it acts on, from the call (the element, the field, the page's address, the key)",
              "site": "the page's address in the call, else the open page", "edited": _EDITED}, "Run"),
    Template("page read", ("{read} of {site}{edited}",),
             {"read": "what it reads (Read the console, Read the network requests, Take a screenshot)",
              "site": "the page's address in the call, else the open page", "edited": _EDITED}, "Run"),
    # --- any other call: the generic pattern ------------------------------------------------------
    Template("tool", ("{action} {object} on {connection}{edited} — {detail}", "{action} {object} on {connection}{edited}",
                      "{action} on {connection}{edited} — {detail}", "{action} on {connection}{edited}",
                      "{action} {object}{edited} — {detail}", "{action} {object}{edited}"),
             {"action": "the verb in the tool's own name (List, Create, Update ...), else Use",
              "object": "the rest of the tool's name, in words",
              "connection": "the connection's title", "detail": "the name or title the call gives, when short",
              "edited": _EDITED}, "{action}",
             note="the yes button is the action as BUTTON_VERBS says it, else Run; with no connection "
                  "(a bare tool name) the pattern goes without its place"),
    # --- a text the owner asked to keep word for word, and a role (gate/savedtexts.py) ------------------
    Template("kept text share", ("Let the {role} role read {title}", "Let the {role} role read a text you kept"),
             {"role": "the role's name", "title": "the kept text's title in quotes (never its words)"}, "Share",
             words="one sentence naming who holds that role now", buttons=("{verb}", SKIP)),
    Template("kept text take back", ("Stop the {role} role reading {title}", "Stop the {role} role reading a text you kept"),
             {"role": "the role's name", "title": "the kept text's title in quotes (never its words)"}, "Stop sharing",
             words="one sentence naming who holds that role now", buttons=("{verb}", SKIP)),
    # --- a goal's plan, rhythm or outcome (gate/goaltools.py): one card per held call, its fields from the call -----
    Template("goal step add", ("Add {step} to {goal}{edited}", "Add {step}{edited}"),
             {"step": "the new step's name", "goal": "the goal's name", "edited": _EDITED}, "Add step",
             words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal step change", ("Change {step} in {goal}{edited}", "Change {step}{edited}"),
             {"step": "the step's name (its new one when it changes)", "goal": "the goal's name", "edited": _EDITED},
             "Change step", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal step remove", ("Remove {step} from {goal}{edited}", "Remove {step}{edited}"),
             {"step": "the step's name", "goal": "the goal's name", "edited": _EDITED}, "Remove step",
             words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal step skip", ("Skip {step} in {goal}{edited}", "Skip {step}{edited}"),
             {"step": "the step's name", "goal": "the goal's name", "edited": _EDITED}, "Skip step",
             words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal link add", ("Make {step} wait on {other} in {goal}{edited}", "Make {step} wait on {other}{edited}"),
             {"step": "the step that waits", "other": "the step it waits on", "goal": "the goal's name",
              "edited": _EDITED}, "Link steps", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal link remove", ("Stop {step} waiting on {other} in {goal}{edited}",
                                  "Stop {step} waiting on {other}{edited}"),
             {"step": "the step that waits", "other": "the step it waits on", "goal": "the goal's name",
              "edited": _EDITED}, "Unlink steps", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal rhythm", ("Change how often I work on {goal}{edited}",),
             {"goal": "the goal's name", "edited": _EDITED}, "Set rhythm", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal pause", ("Pause {goal}{edited}",), {"goal": "the goal's name", "edited": _EDITED}, "Pause goal",
             words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal resume", ("Resume {goal}{edited}",), {"goal": "the goal's name", "edited": _EDITED},
             "Resume goal", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal create", ("Create the goal {goal}{edited}",), {"goal": "the new goal's name", "edited": _EDITED},
             "Create goal", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    Template("goal change", ("Change the goal {goal}{edited}",), {"goal": "the goal's name", "edited": _EDITED},
             "Change goal", words=_GOAL_WORDS, buttons=GOAL_BUTTONS),
    # --- asks that are not a held call ------------------------------------------------------------
    Template("access", ("Access for {person} — {scopes}: {why}", "Access for {person} — {scopes}",
                        "Access for {person}", "Access to {scopes}: {why}", "Access to {scopes}"),
             {"person": "who the access is for", "scopes": "what it reaches, in words",
              "why": "the run's reason"}, "Allow",
             words="what it also needs and why, then the question", buttons=PERSON_ACCESS_BUTTONS,
             note="for the owner's own request: Allow / Skip"),
    Template("question", ("{question}",), {"question": "the run's question to you, in its own words"}, "",
             words="the question is the headline", buttons=QUESTION_BUTTONS),
    Template("deferral", ("Answer {person} — {request}{revised}", "Answer {person} in {place}{revised}",
                          "Answer {person}{revised}"),
             {"person": "who asked", "request": "what they asked, when it names something",
              "place": "the group they asked in", "revised": "{revised}: \", revised\" after his edit"}, "Answer",
             words="what I would do if you say yes"),
    Template("roles", ("Share roles with {person} in {place}", "Share roles with {person}"),
             {"person": "who asked", "place": "the group they asked in"}, "Share",
             words="what I would tell them"),
    Template("request", ("Answer {person}{revised} — {request}", "Answer {person}{revised}", "{request}{revised}"),
             {"person": "who asked, when it is not you (empty for your own request)",
              "request": "the request's name", "revised": "\", revised\" after your edit"}, "Run",
             words="what I would do, then your change after an edit; for someone else's request nothing of which "
                   "is inside their access, the one line of what is outside it",
             note="someone else's request nothing of which is inside their access: PERSON_ACCESS_BUTTONS"),
    Template("permission", ("Answer {person}{revised} — {request}", "Answer {person}{revised}", "{request}{revised}"),
             {"person": "who asked, when it is not you", "request": "the request's name",
              "revised": "\", revised\" after your edit"}, "Allow"),
    Template("start", ("{request}",), {"request": "your request's name"}, "Start",
             words="what would start, in words (start_words): never the bare name", buttons=START_BUTTONS),
    # --- what it offers to do on its own (gate/suggestions.py) ---------------------------------------
    Template("suggestion", ("{task}",),
             {"task": "the task named: its verb, its object, and the person or event when there is one "
                      "(\"Prep for your 2pm with Dana\")"}, "Draft",
             words="one or two sentences of what would be done, naming who asked and what, then one ↩ line of "
                   "what prompted it, with who and when",
             buttons=SUGGESTION_BUTTONS, note="actions are derived from the record's outgoing write and channel (writekinds.record_buttons); a "
                                               "proposed standing goal: Take on / Skip only (OFFER_BUTTONS)"),
    # --- every suggested task: work nobody asked for (gate/cardspec.py task_card, email_card) ---------
    # The owner, 2026-12-19: "I'd like for this to say 'Suggested task: {do X action}' each time." The header of a
    # card from the arrive decision, the suggestion sweep, a goal, or work done first on an arriving item.
    Template("suggested task", ("Suggested task: {action}",),
             {"action": "the action named plainly, in the imperative, from the record's title (\"Reply to Dana Lee "
                        "about the vendor rating\")"}, "Draft",
             words="the card's sections (gate/cardspec.py TASK_SECTIONS)", buttons=SUGGESTION_BUTTONS),
    # --- every held write that waits for his yes (gate/approvalcard.py), laid out as a suggested task is -----------
    # The owner, 2026-12-24: "for the approvals use the same format as for suggested, but obv the header would be
    # differen.t" The kinds above name what each call does (its verb and its button); this is the header they share.
    Template("approval", ("Approval needed: {action}",),
             {"action": "what the held call does, in the imperative, said by code from the call (\"Email Dana Lee about "
                        "the vendor list\")"}, "Run",
             words="the card's sections (gate/cardspec.py task_sections)", buttons=("{verb}", EDIT, SKIP, MORE),
             note="the yes button is the write's own name; Draft beside Send on an email; Edit only when the call has "
                  "content to change (gate/heldedit.py); Always allow, when offered, is behind More"),
    # --- requests the usage limit held that do not run on their own (gate/limithold.py) -----------
    Template("held", ("Held during the usage limit — {people}", "Held during the usage limit"),
             {"people": "who asked the held requests, by name, You for your own, each once"}, "Run",
             words="each held request: what was asked, then one ↩ line of who · where · when asked",
             buttons=("{verb}", "Drop"), note="one row of Run n / Drop n per request, n its place on the card"),
    # --- a run that stopped early (gate/steplimit.py) ---------------------------------------------
    Template("step limit", ("“{work}” stopped early — {why}", "“{work}” stopped early"),
             {"work": "the request's name", "why": "30 steps used / same step repeated"}, "Keep going",
             words="none", buttons=("{verb}", "Stop here")),
)}

SAVED_TEXT_KINDS = ("kept text share", "kept text take back")
GOAL_KINDS = ("goal step add", "goal step change", "goal step remove", "goal step skip", "goal link add",
              "goal link remove", "goal rhythm", "goal pause", "goal resume", "goal create", "goal change")

# A generic call's yes button: its action as one of these words; any other action is "Run".
BUTTON_VERBS: Dict[str, str] = {
    "Send": "Send", "Reply": "Send", "Forward": "Send", "Email": "Send", "Text": "Send", "Message": "Send",
    "Post": "Post", "Publish": "Post", "Share": "Share", "Update": "Update", "Edit": "Update", "Change": "Update",
    "Delete": "Delete", "Remove": "Delete", "Trash": "Delete", "Cancel": "Cancel", "Merge": "Merge",
    "Submit": "Submit", "Build": "Build", "Book": "Book", "Schedule": "Book",
}


# ---------------------------------------------------------------------------------------------
# filling a pattern
# ---------------------------------------------------------------------------------------------

_SLOT_RE = re.compile(r"\{(\w+)\}")
_OPTIONAL = frozenset({"edited", "revised", "model"})   # a mark, empty unless he edited the ask / a model is decided
SlotValue = Union[str, Sequence[str], None]


def _one(text: Any) -> str:
    return " ".join(str(text or "").split())


def fill(kind: str, slots: Mapping[str, SlotValue], *, limit: int = HEADLINE_MAX) -> str:
    """The kind's headline: its first pattern whose slots are all filled and that fits `limit`, with
    each slot's value whole. A slot may hold several candidates (the first that fits is used). The
    last pattern whose slots are all filled is used even when long. "" when no pattern can be filled:
    the caller then uses the generic pattern."""
    t = TEMPLATES[kind]
    fallback = ""
    for pattern in t.headline:
        names = _SLOT_RE.findall(pattern)
        options: List[List[str]] = []
        for name in names:
            value = slots.get(name)
            values = [value] if isinstance(value, str) or value is None else list(value)
            if name in _OPTIONAL:
                values = [str(values[0] or "") if values else ""]     # a mark keeps its own leading space
            else:
                values = [_one(v) for v in values if _one(v)]
            options.append(values)
        if any(not v for v in options):
            continue
        best = ""
        for combo in _combos(options):
            text = " ".join(pattern.format(**dict(zip(names, combo))).split(" ")).strip()
            text = re.sub(r" {2,}", " ", text)
            if len(text) <= limit:
                return text
            best = best or text
        fallback = best
    return fallback


def fills(kind: str, slots: Mapping[str, SlotValue]) -> List[str]:
    """Every pattern of the kind whose slots are all filled, in the template's order, each with every value whole: an
    approval's header is the first of them that keeps the header rule (gate/approvalcard.py)."""
    out: List[str] = []
    for pattern in TEMPLATES[kind].headline:
        names = _SLOT_RE.findall(pattern)
        options = [[""] if n in _OPTIONAL else [_one(v) for v in ([slots.get(n)] if isinstance(slots.get(n), str) or
                                                                 slots.get(n) is None else list(slots[n])) if _one(v)]
                   for n in names]
        out += [_one(pattern.format(**dict(zip(names, combo)))) for combo in _combos(options)
                ] if all(options) else []
    return list(dict.fromkeys(out))


def _combos(options: List[List[str]]) -> Iterable[List[str]]:
    if not options:
        yield []
        return
    for first in options[0]:
        for rest in _combos(options[1:]):
            yield [first] + rest


def verb(kind: str, slots: Optional[Mapping[str, SlotValue]] = None) -> str:
    """The yes button's label for a kind (fixed by the kind; a generic call's is its own action)."""
    t = TEMPLATES.get(kind) or TEMPLATES["tool"]
    if t.verb == "{action}":
        action = (slots or {}).get("action")
        return BUTTON_VERBS.get(_one(action) if isinstance(action, str) else "", "Run")
    return t.verb


def start_words(req: Any) -> str:
    """The start card's words under its name: what would start, in words, from what he wrote. "I would
    build the trail map page." for a plain instruction, else what he asked, quoted whole. Never empty
    when he wrote anything: a start card is never a bare title over its buttons (2026-12-15)."""
    from . import wording
    own = wording.own_words(getattr(req, "original_message", "") or "")
    if not own:
        return ""
    work = wording.without_report_back(wording.without_lead_mention(own)).rstrip(" .!")
    first = work.split(None, 1)[0].lower().strip(",.:;") if work.split() else ""
    if first in wording._INSTRUCTION_VERBS and len(work.split()) >= 2:
        return f"I would {work[:1].lower()}{work[1:]}."
    return f"I would start on what you asked: \u201c{own}\u201d"


# ---------------------------------------------------------------------------------------------
# the generic pattern: what the call is and where it acts
# ---------------------------------------------------------------------------------------------

# The verbs a tool's name starts (or ends) with, as a headline says them.
VERBS: Dict[str, str] = {
    "list": "List", "get": "Get", "read": "Read", "search": "Search", "find": "Find", "fetch": "Fetch",
    "query": "Query", "lookup": "Look up", "look": "Look up", "view": "View", "show": "Show", "describe": "Describe",
    "create": "Create", "add": "Add", "new": "Create", "make": "Make", "insert": "Insert", "append": "Append",
    "update": "Update", "edit": "Edit", "modify": "Change", "change": "Change", "set": "Set", "patch": "Update",
    "replace": "Replace", "rename": "Rename", "move": "Move", "copy": "Copy", "duplicate": "Duplicate",
    "delete": "Delete", "remove": "Remove", "archive": "Archive", "unarchive": "Unarchive", "trash": "Trash",
    "untrash": "Restore", "destroy": "Destroy", "purge": "Purge", "restore": "Restore", "clear": "Clear",
    "send": "Send", "post": "Post", "reply": "Reply", "forward": "Forward", "publish": "Publish",
    "unpublish": "Unpublish", "share": "Share", "submit": "Submit", "upload": "Upload", "download": "Download",
    "export": "Export", "import": "Import", "attach": "Attach", "merge": "Merge", "deploy": "Deploy",
    "redeploy": "Redeploy", "restart": "Restart", "start": "Start", "stop": "Stop", "cancel": "Cancel",
    "run": "Run", "execute": "Run", "trigger": "Trigger", "schedule": "Schedule", "book": "Book",
    "invite": "Invite", "assign": "Assign", "unassign": "Unassign", "approve": "Approve", "reject": "Reject",
    "decide": "Decide", "confirm": "Confirm", "mark": "Mark", "complete": "Complete", "close": "Close",
    "open": "Open", "reopen": "Reopen", "check": "Check", "validate": "Validate", "verify": "Verify",
    "test": "Test", "sync": "Sync", "connect": "Connect", "disconnect": "Disconnect", "grant": "Grant",
    "revoke": "Revoke", "pin": "Pin", "unpin": "Unpin", "dismiss": "Dismiss", "mute": "Mute", "unmute": "Unmute",
    "block": "Block", "unblock": "Unblock", "save": "Save", "write": "Write", "format": "Format",
    "resize": "Resize", "generate": "Generate", "build": "Build", "rebuild": "Rebuild", "draft": "Draft",
    "stage": "Stage", "take": "Take", "log": "Log", "record": "Record", "capture": "Capture",
    "refresh": "Refresh", "revise": "Revise", "enrich": "Enrich", "match": "Match", "diagnose": "Diagnose",
    "apply": "Apply", "bump": "Bump", "end": "End", "retry": "Retry", "steer": "Steer", "follow": "Follow",
    "file": "File", "paste": "Paste", "link": "Link", "unlink": "Unlink", "remember": "Remember",
    "choose": "Choose", "pick": "Pick", "provision": "Provision", "setup": "Set up", "mint": "Mint",
    "rotate": "Rotate", "resend": "Resend", "request": "Request", "propose": "Propose", "audit": "Audit",
    "lint": "Lint", "label": "Label", "unlabel": "Unlabel", "react": "React", "manage": "Manage",
    "reset": "Reset", "install": "Install", "uninstall": "Uninstall", "enable": "Enable", "disable": "Disable",
    "pause": "Pause", "resume": "Resume", "dial": "Dial", "call": "Call", "text": "Text", "email": "Email",
    "message": "Message", "notify": "Notify", "ingest": "Ingest", "transcribe": "Transcribe",
    "summarize": "Summarize", "translate": "Translate", "classify": "Classify", "score": "Score",
    "rank": "Rank", "count": "Count", "compare": "Compare", "analyze": "Analyze", "estimate": "Estimate",
    "calculate": "Calculate", "convert": "Convert", "render": "Render", "preview": "Preview", "print": "Print",
    "scan": "Scan", "watch": "Watch", "unwatch": "Unwatch", "subscribe": "Subscribe", "unsubscribe": "Unsubscribe",
    "accept": "Accept", "decline": "Decline", "respond": "Answer", "rsvp": "Answer", "upsert": "Save",
    "push": "Push", "pull": "Pull", "fork": "Fork", "clone": "Clone", "commit": "Commit", "tag": "Tag",
    "transfer": "Transfer", "pay": "Pay", "refund": "Refund", "charge": "Charge", "order": "Order",
}
_ACTIONLESS = "Use"          # a tool whose name has no verb: "Use page snapshot on the web"

# Where a call acts, by its connection, when its name in the registry is not plain words.
_HOST_TITLE = "the server"


def connection_title(tool: str) -> str:
    """The title of the connection a tool belongs to: the owner's own name for that server when there
    is one (wording._TOOL_SYSTEM_NAMES), else the registry's title for it, else its name in words."""
    parts = str(tool or "").split("__")
    server = parts[1] if len(parts) >= 3 else ""
    if not server:
        return ""
    if server == "host" and parts[-1].startswith("telegram_"):
        # The owner's own Telegram account tools (gate/hosttools.py, gate/tgphoto.py) act on Telegram.
        return "Telegram"
    try:
        from . import wording
        named = wording._TOOL_SYSTEM_NAMES.get(server)
    except Exception:  # noqa: BLE001
        named = None
    if named:
        return str(named)
    if server == "host":
        return _HOST_TITLE
    try:
        from . import connections
        entry = (connections.load() or {}).get(server) or {}
        if entry.get("title"):
            return str(entry["title"])
    except Exception:  # noqa: BLE001 - the name in words stands in
        pass
    return " ".join(w.capitalize() for w in re.split(r"[-_]", server) if w)


def _prefixes(server: str) -> Tuple[str, ...]:
    try:
        from . import scopes
        known = tuple(scopes._PREFIXES)
    except Exception:  # noqa: BLE001
        known = ()
    own = tuple(w + "_" for w in re.split(r"[-_]", server) if w)
    return tuple(sorted(set(known + own), key=len, reverse=True))


def name_words(tool: str) -> List[str]:
    """A tool's own name in words, without its connection's prefix: "mcp__acme-crm__crm_create_task"
    -> ["create", "task"]."""
    parts = str(tool or "").split("__")
    server = parts[1] if len(parts) >= 3 else ""
    short = parts[-1] if parts else ""
    short = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", short).lower()
    for p in _prefixes(server):
        if short.startswith(p.lower()) and len(short) > len(p):
            short = short[len(p):]
            break
    return [w for w in re.split(r"[_\-\s.]+", short) if w]


def action_and_object(tool: str) -> Tuple[str, str]:
    """(the verb in a tool's name, the rest of its name in words). A name with no verb at either
    end: ("Use", all of it)."""
    words = name_words(tool)
    if not words:
        return _ACTIONLESS, ""
    if len(words) > 1 and words[-1] == "merge":
        return VERBS["merge"], " ".join(words[:-1])     # "duplicate_contacts_merge": it merges, it copies nothing
    if words[0] in VERBS:
        return VERBS[words[0]], " ".join(words[1:])
    if len(words) > 1 and words[-1] in VERBS:
        return VERBS[words[-1]], " ".join(words[:-1])
    return _ACTIONLESS, " ".join(words)


_DETAIL_KEYS = ("name", "title", "subject", "label", "task", "summary", "repo", "project", "query")
_DETAIL_MAX = 60


def call_detail(args: Any) -> str:
    """The short name or title a call gives the thing it acts on, when it gives one: never an id, an
    address or a long value."""
    from . import ownertext
    args = args if isinstance(args, dict) else {}
    for key in _DETAIL_KEYS:
        value = args.get(key)
        if not isinstance(value, str):
            continue
        text = _one(value)
        if not text or len(text) > _DETAIL_MAX or "@" in text or "://" in text:
            continue
        if ownertext.strip_ids(text) != text or re.fullmatch(r"[\w-]{16,}", text):
            continue
        return text
    return ""


def generic_slots(tool: str, args: Any = None) -> Dict[str, SlotValue]:
    action, obj = action_and_object(tool)
    return {"action": action, "object": obj, "connection": connection_title(tool),
            "detail": call_detail(args)}


def generic_headline(tool: str, args: Any = None, *, edited: str = "") -> str:
    """The one generic pattern: "{action} {object} on {connection}", with " — {detail}" when the call
    names its thing and it fits. Never a bare verb."""
    slots = generic_slots(tool, args)
    slots["edited"] = edited
    return fill("tool", slots)


# ---------------------------------------------------------------------------------------------
# the browser
# ---------------------------------------------------------------------------------------------

_WEB_TOOL_RE = re.compile(r"playwright|browser|puppeteer", re.I)
_STEPS: Dict[str, str] = {
    "click": "Click", "double_click": "Double-click", "type": "Type", "fill": "Fill in", "fill_form": "Fill in",
    "select_option": "Choose", "select": "Choose", "navigate": "Open", "goto": "Open", "open": "Open",
    "hover": "Point at", "press_key": "Press", "press": "Press", "file_upload": "Upload", "upload": "Upload",
    "drag": "Drag", "drop": "Drop", "check": "Tick", "uncheck": "Untick", "submit": "Submit", "scroll": "Scroll",
    "navigate_back": "Go back on", "back": "Go back on", "close": "Close", "tabs": "Switch tabs on",
    "evaluate": "Run a script on", "run_code_unsafe": "Run a script on", "handle_dialog": "Answer a dialog on",
    "wait_for": "Wait on", "resize": "Resize the window of", "emulate_media": "Change the display of",
    "find": "Find on", "download": "Download from",
}
_READS: Dict[str, str] = {
    "console_messages": "Read the console", "network_requests": "Read the network requests",
    "network_request": "Read a network request", "snapshot": "Read the contents", "take_screenshot": "Take a screenshot",
    "screenshot": "Take a screenshot",
}
_THING_KEYS = ("element", "label", "field", "target", "button", "name", "title", "selector_label")
_FIELD_WORD_RE = re.compile(r"\s+(?:field|input|textbox|text box|box)$", re.I)
_BUTTON_WORD_RE = re.compile(r"\s+(?:button|link)$", re.I)
OPEN_PAGE = "the open page"


def is_web(tool: str) -> bool:
    parts = str(tool or "").split("__")
    return bool(_WEB_TOOL_RE.search(parts[1] if len(parts) >= 3 else "") or _WEB_TOOL_RE.search(parts[-1]))


def _web_action(tool: str) -> str:
    short = str(tool or "").rsplit("__", 1)[-1].lower()
    return re.sub(r"^(?:.*?_)?(?:browser|page|playwright|puppeteer|web)_", "", short)


def _site(args: Dict[str, Any]) -> str:
    from urllib.parse import urlparse
    for key in ("url", "page", "href"):
        value = args.get(key)
        if isinstance(value, str) and urlparse(value).netloc:
            return urlparse(value).netloc
    return OPEN_PAGE


def web_kind(tool: str) -> str:
    return "page read" if _web_action(tool) in _READS else "web"


def web_slots(tool: str, args: Any) -> Dict[str, SlotValue]:
    """A browser step's slots: its verb from the step (never from the run's sentence), the thing from
    the call's own input (the element it clicks, the field it types into, the address it opens, the
    key it presses), never a value it types."""
    args = args if isinstance(args, dict) else {}
    action = _web_action(tool)
    site = _site(args)
    if action in _READS:
        return {"read": _READS[action], "site": site}
    step = _STEPS.get(action) or VERBS.get(action.split("_")[0]) or "Use"
    thing = next((_one(args[k]) for k in _THING_KEYS if isinstance(args.get(k), str) and args[k].strip()), "")
    if thing:
        if step in ("Type", "Fill in"):
            thing = _FIELD_WORD_RE.sub("", thing).lower()
            thing = thing if thing.startswith("the ") else "the " + thing
        else:
            thing = _BUTTON_WORD_RE.sub("", thing)
    elif step == "Open" and site != OPEN_PAGE:
        thing = site
    elif step == "Press" and isinstance(args.get("key"), str) and args["key"].strip():
        thing = args["key"].strip()
    if step.endswith((" on", " of", " from")):
        return {"step": step.rsplit(" ", 1)[0], "thing": "", "site": site}     # "Go back on the open page"
    return {"step": step, "thing": thing, "site": site}


def web_headline(tool: str, args: Any, *, edited: str = "") -> str:
    slots = web_slots(tool, args)
    slots["edited"] = edited
    return fill(web_kind(tool), slots)


# ---------------------------------------------------------------------------------------------
# the check where an ask is laid out for delivery
# ---------------------------------------------------------------------------------------------

# A headline that is only one of these says nothing he can judge.
FILLERS = frozenset({
    "a task", "task", "the task", "run", "run a task", "run it", "send", "send it", "answer", "reply", "update",
    "share", "book", "build", "build a task", "build it", "request", "a request", "the request", "go", "allow",
    "post", "merge", "submit", "delete", "cancel", "save draft", "draft", "click", "type", "open", "press",
    "fill in", "choose", "upload", "scroll", "message", "email", "text", "telegram", "calendar", "access",
    "school", "reaction", "approve", "approval", "confirm", "do it", "work", "an ask", "ask", "something",
    "use", "check", "read", "create", "add", "change", "edit", "remove", "start", "stop", "restart", "deploy",
})
# What a verb alone may be followed by and still name nothing.
_FILLER_OBJECTS = frozenset({
    "a task", "the task", "task", "it", "this", "that", "something", "someone", "them", "the chat", "a chat",
    "their message", "a request", "the request", "request", "an ask", "the ask", "the repo", "a repo",
    "a connected system", "the person who asked", "a step", "the step", "the work", "work", "things", "stuff",
})
_MARKS_RE = re.compile(r"\s*(?:✏️|, revised)\s*", re.U)
# A pattern whose last slot was empty ends on the word that led into it ("Reply to", "Invite Sam to").
# Not "in" or "on": "Click Log in" and "Sign on" are whole.
_DANGLING_RE = re.compile(r"(?:\s(?:to|of|for|with|from|at|by|and|or|the|a|an)|[—:,–-])$", re.I)


def problem(headline: str) -> str:
    """Why a headline cannot go out as it is, or "": it is empty, only a verb, only a filler, a verb
    with a filler object, or it has an empty slot (an unfilled pattern, a dangling word)."""
    head = _one(_MARKS_RE.sub(" ", str(headline or "")))
    if not head:
        return "empty"
    if "{" in head or "}" in head:
        return "an unfilled slot"
    low = head.casefold().rstrip(".!")
    if low in FILLERS:
        return "only a filler" if " " in low else "only a verb"
    words = low.split()
    if len(words) == 1:
        return "only one word"
    first = words[0]
    if first in VERBS or first.capitalize() in VERBS.values():
        rest = " ".join(words[1:])
        if rest in _FILLER_OBJECTS:
            return "a verb with a filler"
    if _DANGLING_RE.search(head):
        return "an empty slot"
    return ""


_LOGGED: set = set()       # (request, headline) already logged: one line per case, not one per surface


def checked(headline: str, *, req: Any = None, call: Optional[Dict[str, Any]] = None, kind: str = "",
            log: bool = True, body: str = "") -> str:
    """The headline that goes out: `headline` itself, or, when it is only a verb, only a filler or has an
    empty slot (problem()), the generic pattern for the held call (or for the request, when nothing is
    held). Then the header rule (cardrules.header_problem: what it is about and what happened or is being
    done, 4 to 10 words; a code template's verb-led action headline may be shorter, a suggestion's title may
    not): a headline that breaks it is rebuilt from what the card says (`body`), else the request's summary
    and outcome. The case is logged with the request so it can be fixed where it came from; the ask is never
    held back for it."""
    from . import cardrules
    short_ok = kind != "suggestion"
    why = problem(headline)
    if not why:
        if not cardrules.header_problem(headline, short_ok=short_ok):
            return headline
        return cardrules.fixed_header(
            headline, body, summary=re.sub(r"^(?:Suggestion|Goal proposal):\s*", "", str(getattr(req, "summary", "") or "")),
            outcome=str(((getattr(req, "status", None) or {}).get("outcome") or "")) if req is not None else "",
            kind="card", where=f"#{getattr(req, 'id', '?')} {kind or 'card'}", short_ok=short_ok)
    call = call or {}
    tool = str(call.get("tool") or "")
    edited = " ✏️" if "✏️" in str(headline or "") else ""
    if tool:
        fixed = web_headline(tool, call.get("args") or {}, edited=edited) if is_web(tool) else \
            generic_headline(tool, call.get("args") or {}, edited=edited)
    else:
        fixed = request_headline(req)
    if problem(fixed):
        fixed = request_headline(req)
    if problem(fixed) or cardrules.header_problem(fixed, short_ok=short_ok):
        fixed = cardrules.rebuild_header(fixed or headline, body, summary=str(getattr(req, "summary", "") or ""),
                                         kind="card", short_ok=short_ok)
    if log and (getattr(req, "id", None), str(headline or "")) not in _LOGGED:
        _LOGGED.add((getattr(req, "id", None), str(headline or "")))
        if len(_LOGGED) > 512:
            _LOGGED.clear()
        logger.warning("[cards] #%s %s headline %r is %s; sent as %r (tool %s)", getattr(req, "id", "?"),
                       kind or "card", str(headline or ""), why, fixed, tool or "none")
    return fixed


# -- a suggested task's header --------------------------------------------------------------------------------

from .cardrules import APPROVAL_NEEDED, SUGGESTED_TASK  # noqa: E402 - the fixed openings, defined once
TASK_FALLBACK = "Review the work prepared for you"
APPROVAL_FALLBACK = "Run the step shown below"
_READY_TAIL = (
    (re.compile(r"\s+(?:is|are) ready to (?:be )?submit(?:ted)?$", re.I), "Submit"),
    (re.compile(r"\s+(?:is|are) ready to (?:be )?sen[dt]$", re.I), "Send"),
    (re.compile(r"\s+(?:is|are) ready for (?:your )?review$", re.I), "Review"),
    (re.compile(r"\s+(?:is|are) ready to (?:be )?merged?$", re.I), "Merge"),
    (re.compile(r"\s+(?:is|are) ready$", re.I), "Review"),
)
_SMALL_LEADS = frozenset("your the a an this that these those my our his her their its".split())


def task_action(text: Any, *, steps: bool = False) -> str:
    """The action a suggested task names, in the imperative, from a record's title or an older header: a fixed
    opening already there is taken off, a trailing "is ready" becomes the verb it means ("<work> is ready to submit"
    gives "Submit <work>"), and a phrase that does not open with a verb is what to review ("Review <it>"). "" when
    there are no words. `steps`: a held call's action may open with a browser step's verb ("Click Log in")."""
    from . import cardrules
    s = _one(re.sub(r"<[^>]+>", "", str(text or "")))
    s = cardrules._REPLACES_RE.sub("", s)
    s = re.sub(r"^(?:Suggested task|Approval needed|Suggestion|Goal proposal)\s*:\s*", "", s, flags=re.I).strip().rstrip(".!:;")
    if not s:
        return ""
    lead = ""
    for pattern, verb_ in _READY_TAIL:
        if pattern.search(s):
            lead, s = verb_, pattern.sub("", s).strip()
            break
    words = s.split()
    if not words:
        return ""
    first = words[0].casefold().strip(".-'’,")
    if lead == "Review" and cardrules._is_lead(first):
        lead = ""                        # "<Reply to Dana> is ready": the action is already named
    if not lead and not cardrules._is_lead(first) and not (steps and first in cardrules.STEP_LEADS):
        lead = "Review"
    if not lead:
        return s[:1].upper() + s[1:]
    if first in _SMALL_LEADS:
        words[0] = words[0][:1].lower() + words[0][1:]
    return lead + " " + " ".join(words)


def task_header(*candidates: Any, req: Any = None, log: bool = True, kind: str = "suggested task") -> str:
    """THE header of a suggested task: "Suggested task: " and the action (task_action) of the first candidate whose
    header keeps the header rule (cardrules.header_problem, held by the action), from the "suggested task" template.
    When none does, the case is logged and the header names the work plainly (TASK_FALLBACK); never sent broken.
    `kind` "approval": the same for a held write's card ("Approval needed: ")."""
    from . import cardrules
    opening, plain = (APPROVAL_NEEDED, APPROVAL_FALLBACK) if kind == "approval" else (SUGGESTED_TASK, TASK_FALLBACK)
    tried: List[str] = []
    for cand in candidates:
        action = task_action(cand, steps=kind == "approval")
        if not action or action in tried:
            continue
        tried.append(action)
        head = fill(kind, {"action": action}, limit=HEADLINE_MAX + len(opening))
        if head and not problem(action) and not cardrules.header_problem(head):
            return head
    head = fill(kind, {"action": plain}, limit=HEADLINE_MAX + len(opening))
    if log and tried:
        logger.warning("[cards] #%s %s header: no candidate keeps the header rule (%s); sent as %r",
                       getattr(req, "id", "?"), kind, "; ".join(repr(t) for t in tried), head)
    return head


def request_headline(req: Any) -> str:
    """The generic pattern for an ask with no held call: what was asked, by whom and where."""
    from . import ownertext, wording
    name = wording.work_name(getattr(req, "summary", "") or "") if getattr(req, "summary", "") else ""
    if name and not problem(name) and name != "Request":
        return name
    who = ownertext.one_line(getattr(req, "sender_name", "") or "") or "you"
    words = ownertext.one_line(ownertext.strip_group_tag(getattr(req, "original_message", "") or ""))
    words = words if 0 < len(words) <= 60 else ""
    if words:
        return f"Answer {who}: {words}" if who != "you" else f"Run your request: {words}"
    return f"Answer the request from {who}" if who != "you" else "Run your request"


# ---------------------------------------------------------------------------------------------
# which kind a card is
# ---------------------------------------------------------------------------------------------

_EMAIL_KINDS = {("new", False): "email", ("reply", False): "email reply", ("forward", False): "email forward",
                ("new", True): "email draft", ("reply", True): "email draft reply",
                ("forward", True): "email draft forward"}
MESSAGE_CHANNELS = {"Telegram": "Telegram", "text": "Text", "message": "Message", "WhatsApp": "WhatsApp",
                    "iMessage": "iMessage", "call": "Call"}


def described_kind(d: Optional[Dict[str, Any]], args: Optional[Dict[str, Any]] = None, tool: str = "") -> str:
    """The template kind for a held call askcard.describe() knows, or "" when it knows none."""
    if not d:
        return ""
    k = str(d.get("kind") or "")
    if k == "email":
        return _EMAIL_KINDS.get((str(d.get("email_kind") or "new"), bool(d.get("draft"))), "email")
    if k in MESSAGE_CHANNELS:
        return "message"
    if k == "post":
        return "post"
    if k == "reaction":
        return "reaction"
    if k == "calendar":
        return "calendar " + calendar_action(args or {}, d, tool)
    if k in ("merge", "agent", "school", "submit", "data change", "message delete"):
        return k
    if k == "access":
        return "data change"
    if k == "kept text":
        return "kept text take back" if d.get("take_back") else "kept text share"
    if k == "goal" and str(d.get("goal_kind") or "") in GOAL_KINDS:
        return str(d["goal_kind"])
    return ""


def calendar_action(args: Dict[str, Any], d: Optional[Dict[str, Any]] = None, tool: str = "") -> str:
    """What a calendar call does: its own action argument, else its tool's own verb."""
    action = str(args.get("action") or "").lower()
    if not action and tool:
        action = {"Update": "update", "Edit": "update", "Change": "update", "Delete": "delete", "Remove": "delete",
                  "Cancel": "cancel", "Accept": "accept", "Decline": "decline", "Answer": "respond"}.get(
                      action_and_object(tool)[0], "")
    if action in ("respond", "rsvp", "accept", "decline", "tentative") or args.get("response") or \
            any(str(f).startswith("answer: ") for f in (d or {}).get("fields") or []):
        return "answer"
    if action in ("delete", "cancel"):
        return "cancel"
    if action == "update":
        return "change"
    if args.get("attendees") or args.get("attendee_emails"):
        return "invite"
    return "add"


def kind_of(req: Any, call: Optional[Dict[str, Any]] = None, d: Optional[Dict[str, Any]] = None) -> str:
    """The template kind of an ask: what the request's status holds decides it, never words in a tool's
    name or in the card's text."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    if status.get("confirm_start"):
        return "start"
    if status.get("suggestion_id") or status.get("goal_proposal"):
        return "suggestion"
    if status.get("access_request"):
        return "access"
    if (status.get("ask") or {}).get("kind") == "permission" and not (status.get("confirm") or {}).get("tool"):
        return "permission"
    if status.get("owner_deferral"):
        return "roles" if status["owner_deferral"].get("permissions") else "deferral"
    call = call if call is not None else (status.get("confirm") or {})
    tool = str((call or {}).get("tool") or "")
    if tool:
        known = described_kind(d, (call or {}).get("args") or {}, tool)
        if known:
            return known
        if status.get("held_message"):
            return "held message"
        return web_kind(tool) if is_web(tool) else "tool"
    if status.get("held_message"):
        return "held message"
    return "request"


def kind_from_headline(text: str) -> str:
    """A card laid out with no request to read (a preview, an older caller): its kind from its own
    headline's fixed opening words, as the templates write them."""
    head = _one(str(text or "").splitlines()[0] if text else "")
    if re.match(r"^(?:Email|Reply to|Forward to)\b", head, re.I):
        return "email"
    if re.match(r"^(?:Telegram|Text|WhatsApp|iMessage)\b", head, re.I):
        return "message"
    if re.search(r"\b(?:build|create|implement)\b", str(text or ""), re.I):
        return "agent"
    return "request"
