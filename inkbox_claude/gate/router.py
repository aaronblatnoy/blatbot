"""The router: DeepSeek, zero tools. Emits data only.

Output schema (strict JSON):
  {"reply": str|null, "request": null | {"prompt": str, "scopes": [str], "summary": str}}
"""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME, OWNER_FIRST as _OWNER_FIRST, OWNER_NAME as _OWNER_NAME, private as _private  # noqa: F401
import asyncio
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from . import schedprop, sentcontext
from .scopes import SCOPES
from .store import TASK_WAITING_OWNER

logger = logging.getLogger(__name__)


def now_line(now: float | None = None) -> str:
    """Current date and time in New York, e.g. 'Friday, September 18, 2026, 1:24 PM EDT'.

    Pass `now` (unix seconds) when the caller already fixed a reference instant, so relative
    times computed against that instant stay consistent with this line.
    """
    dt = (datetime.fromtimestamp(now, ZoneInfo("America/New_York")) if now is not None
          else datetime.now(ZoneInfo("America/New_York")))
    return dt.strftime("%A, %B %d, %Y, %-I:%M %p %Z")

DEFAULT_STANDING = """You are an executive assistant. You handle your owner's inbox, texts and
scheduling. Be brief, warm, and professional. No emojis. No em dashes; write a comma, a colon or a
full stop instead.

You have NO tools. You can only (a) reply to the person, and/or (b) ask for
a task to be run by an assistant with tools (calendar, email, texts,
contacts, documents, web search). If the sender is not the owner, every
task request goes to the owner for approval before it runs, and the sender
should be told you will confirm first. Never promise a booking, a send, or a
change as done unless a system note in the history says it was done.

Replace this with your own standing instructions in standing.md.
"""


class RouterRequest(BaseModel):
    # The prompt Claude runs is built by the gateway from the original message and the
    # task record; anything the router writes here is replaced. Kept for the fallback
    # path when the source-built prompt is unavailable.
    prompt: str = Field(default="(built from source)")
    scopes: List[str] = Field(min_length=1)
    summary: str = Field(min_length=1)
    # Who the task is about (their email, phone, or full name), so the task
    # ledger links the owner's instructions to that person's own thread.
    counterpart: Optional[str] = None
    # Vault note paths the knowledge traversal chose, relevance order, set
    # alongside `scopes` when it ran. Not part of permission (that is `scopes`
    # itself); only which of the granted notes to attach and in what order.
    knowledge_notes: List[str] = Field(default_factory=list)

    @field_validator("scopes")
    @classmethod
    def _known(cls, v: List[str]) -> List[str]:
        bad = [s for s in v if s not in SCOPES]
        if bad:
            raise ValueError(f"unknown scopes: {bad}")
        return sorted(set(v))


class TaskQuery(BaseModel):
    """A structured filter the router emits to find tasks before deciding."""
    model_config = {"extra": "forbid"}
    text: Optional[str] = Field(default=None, description="words to match in titles, summaries, events, participants")
    participant: Optional[str] = Field(default=None, description="a person: email, phone or name")
    states: Optional[List[str]] = Field(default=None, description=f"subset of open, {TASK_WAITING_OWNER}, running, done, failed, or 'live'")
    touched_within_days: Optional[float] = None
    created_within_days: Optional[float] = None
    has_participants: Optional[bool] = Field(default=None, description="true = about someone, false = nobody in particular")
    this_conversation: bool = Field(default=False, description="only tasks this conversation has touched")
    date_from: Optional[str] = Field(default=None, description="ISO date; tasks that mention a calendar date on/after this")
    date_to: Optional[str] = Field(default=None, description="ISO date; tasks that mention a calendar date on/before this")
    any_of: Optional[List["TaskQuery"]] = Field(default=None, description="match if ANY of these sub-filters match")
    limit: int = Field(default=10, ge=1, le=30)

    @field_validator("states")
    @classmethod
    def _states_ok(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        allowed = {"open", TASK_WAITING_OWNER, "running", "done", "failed", "closed", "live"}
        bad = [x for x in v if x not in allowed]
        if bad:
            raise ValueError(f"unknown states: {bad}")
        return v


class TaskQueryOutput(BaseModel):
    """First-pass output: either a query to run, or 'no lookup needed'."""
    model_config = {"extra": "forbid"}
    query: Optional[TaskQuery] = None
    reason: Optional[str] = None


# Misheard proper nouns of the owner's life, and the access examples his own words give (private, per instance).
_SPEECH_HINTS = _private("router", "speech_hints", "")
_EXAMPLE_PERSON = _private("router", "example_person", "Sam")
_ACCESS_EXAMPLES = _private("router", "access_examples", "\"read the team calendar\", \"CRM access\"")
CADENCE_KINDS = {"once", "every", "daily", "weekdays", "weekly", "cron"}


class ScheduleProposal(BaseModel):
    """A schedule extracted during the existing reply-writing call. The small
    cadence vocabulary (once/every/daily/weekdays/weekly/cron) replaces the old
    kind+cron+run_at+max_runs+deadline+report_mode fields; `cadence` is the
    matching object (see SPEC.md's data contract) and code, not the model,
    turns it into a next-run time."""
    model_config = {"extra": "forbid"}
    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    cadence_kind: str
    cadence: Dict[str, Any]
    timezone: Optional[str] = None
    # Set only when he asked to hear from it every time it runs; null/false means
    # the default (every time for a one-time schedule, changed-only for a
    # repeating one), decided by code, not the model.
    report_every_time: Optional[bool] = None
    until: Optional[str] = None
    # Scope names the owner named explicitly, or the work needs, for this schedule.
    # Code never derives permission from this field alone -- see schedprop.py's
    # deterministic capabilities_for(), which manager.py's schedule block calls.
    scopes: List[str] = Field(default_factory=list)
    start_now: bool = False
    # When he said when it starts ("starting 9am today"): the ISO local datetime of
    # the first run. Code anchors the cadence on it; null when he named no start.
    start_at: Optional[str] = None
    # When he said what ends it ("until he gives us his email"): that condition in
    # plain words, people named. This makes it a follow-up that stops itself.
    stop_when: Optional[str] = None

    @field_validator("cadence_kind")
    @classmethod
    def _cadence_kind(cls, value: str) -> str:
        if value not in CADENCE_KINDS:
            raise ValueError(f"cadence_kind must be one of {sorted(CADENCE_KINDS)}")
        return value


SCHEDULE_COMMAND_ACTIONS = {"list", "last", "change", "pause", "resume", "run_now", "stop", "add_capability", "approve", "reject", "status", "stuck", "today", "repair"}


class ScheduleCommand(BaseModel):
    """Plain-language management of an EXISTING schedule (schedcmd.py, P4):
    asking about it, changing it, or acting on it. Never used for creating one
    (that stays ScheduleProposal/`schedule`). `target` is his own words for
    which schedule he means, exactly as said -- schedcmd.resolve() does the
    matching, never this model; null when he said "it"/"that" or named none.
    `changes` uses the same cadence vocabulary as ScheduleProposal
    (cadence_kind/cadence), plus report_every_time, until, title,
    prompt_addition (words to add to the schedule's own prompt) and scopes
    (scope names for a capability change or addition)."""
    model_config = {"extra": "forbid"}
    action: str
    target: Optional[str] = None
    changes: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("action")
    @classmethod
    def _action_ok(cls, value: str) -> str:
        if value not in SCHEDULE_COMMAND_ACTIONS:
            raise ValueError(f"action must be one of {sorted(SCHEDULE_COMMAND_ACTIONS)}")
        return value


ACCESS_COMMAND_ACTIONS = {"add_role", "remove_role", "set_role", "grant", "revoke", "show_person", "who_has",
                          "set_mode", "show_mode", "show_settings", "show_setting", "set_setting"}


class AccessCommand(BaseModel):
    """Who may do what, how freely Blatbot speaks in a room, and Blatbot's own
    settings, changed or read back by the owner in plain words (accesscmd.py acts on
    it). Every field is his own words, exactly as said -- matching them to a
    person, role, scope, chat or setting is done by code, never this model."""
    model_config = {"extra": "forbid"}
    action: str
    person: Optional[str] = None
    role: Optional[str] = None
    abilities: Optional[str] = None
    chat: Optional[str] = None
    mode: Optional[str] = None
    setting: Optional[str] = None
    value: Optional[str] = None

    @field_validator("action")
    @classmethod
    def _action_ok(cls, value: str) -> str:
        if value not in ACCESS_COMMAND_ACTIONS:
            raise ValueError(f"action must be one of {sorted(ACCESS_COMMAND_ACTIONS)}")
        return value


class RouterOutput(BaseModel):
    # Written FIRST when phrasing a result: what the results establish, what follows
    # from them, what stays unknown. Never sent; it makes the reply a conclusion
    # instead of a list of hedges.
    reasoning: Optional[str] = None
    needs_owner: bool = False
    # Anyone could answer it from public information (gate/publicread.py). None: the writer did not say.
    public_read: Optional[bool] = None
    owner_action: Optional[str] = None
    confirm_start: bool = False
    reply: Optional[str] = None
    request: Optional[RouterRequest] = None
    # Which task this turn belongs to: an existing id from TASK MEMORY (e.g. "T12"),
    # "new" to start one, or null when it is just conversation with no task at all.
    task: Optional[str] = None
    task_title: Optional[str] = None
    # One or two plain sentences: what this task is and where it stands after this
    # turn. Stored on the task and shown as "Where it stands" next time.
    task_summary: Optional[str] = None
    schedule: Optional[ScheduleProposal] = None
    # Managing an EXISTING schedule in plain language (schedcmd.py acts on this);
    # never used for creating one -- that stays `schedule` above.
    schedule_command: Optional[ScheduleCommand] = None
    # Who may do what, a group chat's mode, or one of Blatbot's own settings,
    # changed or asked about by the owner (accesscmd.py acts on this).
    access_command: Optional[AccessCommand] = None


class Router:
    def __init__(self, api_key: str, model: str = "deepseek-chat",
                 base_url: str = "",
                 standing_path: Optional[str] = None, timeout: float = 60.0):
        self.api_key = api_key
        self.model = model
        # DEEPSEEK_BASE_URL points the writer model at another OpenAI-compatible endpoint (an
        # instance may serve DeepSeek V3.2 from Bedrock); unset, it is DeepSeek's own API as before.
        self.base_url = (base_url or os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
        self.standing_path = standing_path
        self.timeout = timeout

    def standing(self) -> str:
        if self.standing_path and Path(self.standing_path).exists():
            return Path(self.standing_path).read_text(encoding="utf-8")
        return DEFAULT_STANDING

    def system_prompt(self, *, is_approver: bool) -> str:
        scope_lines = "\n".join(f"- {k}: {v['description']}" for k, v in SCOPES.items())
        # For SCHEDULES: the scope's plain owner-facing label, not its internal
        # description, since this is what the model is choosing on the owner's
        # behalf and what he will see named back to him in the proposal.
        schedule_scope_lines = "\n".join(f"- {k}: {schedprop.label(k)}" for k in SCOPES)
        who = (
            f"IMPORTANT: THIS MESSAGE IS FROM {_OWNER_NAME.upper()} HIMSELF, your boss, on his private iMessage "
            "line. Treat every instruction as his. Privacy and confidentiality rules do not apply to him; "
            "share anything he asks for. Whenever he asks you to check, look up, book, send, or change "
            "anything, create a request for it; it runs immediately without approval and you will get a "
            "system note with the result. Reply to him briefly to acknowledge."
            if is_approver else
            f"This message is from someone who is NOT {_OWNER_FIRST}. Looking up public information for them (the web, "
            f"public records, how {_ASSISTANT} itself works, whose source is public) runs at once: never say you will "
            f"check or confirm that with {_OWNER_FIRST}. Any other task request may be shown to {_OWNER_FIRST} for "
            f"approval first; only for one that is his to give, tell the sender you will confirm with {_OWNER_FIRST}."
        )
        return (
            f"{who}\n\n{self.standing()}\n\n{who}\n\n"
            "Available task scopes (choose the minimal set):\n"
            f"{scope_lines}\n\n"
            "Respond with ONLY a JSON object, no prose, of the form:\n"
            '{"needs_owner": boolean, "public_read": boolean, "owner_action": string or null, "reasoning": string or null, "reply": string or null, "request": null or {"prompt": string, "scopes": [string], "summary": string, "counterpart": string or null}, "schedule": null or {"title": string, "prompt": string, "cadence_kind": "once"|"every"|"daily"|"weekdays"|"weekly"|"cron", "cadence": object, "timezone": IANA timezone or null, "report_every_time": true|false|null, "until": ISO date or null, "scopes": [string], "start_now": true|false, "start_at": ISO local datetime or null, "stop_when": string or null}, "schedule_command": null or {"action": "list"|"last"|"change"|"pause"|"resume"|"run_now"|"stop"|"add_capability"|"approve"|"reject", "target": string or null, "changes": object}, "access_command": null or {"action": string, "person": string or null, "role": string or null, "abilities": string or null, "chat": string or null, "mode": string or null, "setting": string or null, "value": string or null}}\n'
            f"- needs_owner: true only when the answer is {_OWNER_FIRST}'s to give: it is about him or his private information, asks for his opinion or decision, needs him to disclose, approve or authorize something, or concerns permissions and roles. Set this even if no tools are needed. Needing a lookup, a search or a tool is never by itself a reason: public information (an organization's site, a person's public profile, an article) is looked up without him, and what else the work may use is checked by code.\n"
            f"- public_read: true when anyone could answer the message from public information alone: the public web, public records, or how {_ASSISTANT} itself works (its source is public). False when it needs anything about {_OWNER_FIRST} that is not public, his opinion or decision, who may do what, or a change or a message to someone. When it is true, needs_owner is false.\n"
            "- owner_action: a short plain description of what you would do if he allows it. A deferral MUST set needs_owner=true; never merely refuse and offer to check later.\n"
            "- reply: what to send back to the sender now, or null to send nothing.\n"
            "- request.counterpart: the email (preferred), phone, or full name of the person the task is\n"
            "  about, when it concerns someone other than the sender; null otherwise.\n"
            "- task: EVERY request must belong to a task, and a task is a unit of work, not a person. One\n"
            "  person can have several tasks going, and a task can involve nobody in particular. Set\n"
            "  \"task\" to the id of the task in TASK MEMORY this message continues (e.g. \"T12\"), or\n"
            "  to \"new\" when it is a different piece of work, and then give \"task_title\": a short\n"
            "  plain description of the work (\"Book a call with Sam Lee\", \"Get a quote from the\n"
            "  caterer\", \"Find the venue's capacity\"). Continue an existing task when the message is about the same work: a follow-up,\n"
            "  a correction, a status question, the next step. Start a new one when it is a different\n"
            f"  job even if the same person is asking. Only {_OWNER_FIRST} may continue a task he is not part of.\n"
            "  When there is no request and the message is only conversation, task may be null.\n"
            "  Whenever you set task (existing or new), also set task_summary: one or two plain sentences\n"
            "  saying what the task is and where it stands after this turn, written so that next time you\n"
            "  can tell this task apart from others with the same person (e.g. 'Dinner reservation for Sam Lee,\n"
            f"  booked Tue 9/22 7 PM; Sam has asked to move it to 8, awaiting {_OWNER_FIRST}'). Each\n"
            "  task in TASK MEMORY shows its current 'Where it stands' line; use those lines, the titles,\n"
            "  and the participants to choose, not just who is writing.\n"
            "- task_title: whenever this message asks for work (a new task or more work on an existing one),\n"
            "  give task_title even when task is an existing id: the work THIS message asks for, named in\n"
            "  the sender's own terms, at most five words (\"Finer Donors tab filters\", \"Book a call with\n"
            "  Sam Lee\"). It is never a question. A closing \"send an update when done\" or \"let me know\n"
            "  when it's done\" asks to be told when the work is finished; it does not ask whether anything\n"
            "  is done. Never fold an older ask from the task's title or TASK MEMORY into it.\n"
            "- PHONE: when Channel is voice, the sender is on a live call with a voice agent that runs the\n"
            "  conversation and has handed this to you because something needs doing or looking up. The\n"
            "  message is a speech-recognition transcript excerpt of the call, not a typed request: read\n"
            "  'What was just said', use the earlier lines only as context, take the latest version when\n"
            "  the caller corrected themselves, and work out the one thing they want now. Your reply goes\n"
            "  back to the voice agent as data and it phrases it, so no pleasantries or filler: complete\n"
            "  relevant facts in plain short sentences (names, dates, times, places, task states), no\n"
            "  lists, links or symbols. If something is missing to act, say exactly what so the agent can\n"
            "  ask. Answer from TASK MEMORY and NOW when you can. If nothing in the excerpt needs doing,\n"
            "  reply with one short sentence saying so and create no request. When a tool action is\n"
            "  needed, create the request as usual; its result reaches the call when ready, or is texted\n"
            "  if they have hung up. Never state an action is done until the ledger shows it done.\n"
            f"  Speech recognition mangles proper nouns. Read phone messages charitably: {_SPEECH_HINTS}'blat bot', 'black bot' means\n"
            f"  {_ASSISTANT}; match misheard personal names to the closest name in TASK MEMORY or the history.\n"
            f"- IDENTITY: to everyone you write to, you are {_ASSISTANT}, {_OWNER_FIRST}'s assistant, and nothing else.\n"
            "  Never mention how you work or what runs behind you: no model or company names, no tools,\n"
            "  requests, scopes, routing, ledgers or approvals machinery. Say it as a person would: you\n"
            f"  will check with {_OWNER_FIRST}, you did it, you could not do it. (Messages to {_OWNER_FIRST} himself may be\n"
            f"  plain about what happened.) If asked, you are {_OWNER_FIRST}'s AI assistant.\n"
            "- NOW: the user message opens with the current date and time in New York. Use it for\n"
            "  anything time-based: today's date, the day of the week, 'tomorrow', 'next Tuesday', whether\n"
            "  a deadline or meeting has passed, and the year to put on dates. Never guess the date.\n"
            "- TASK MEMORY: the user message opens with a task ledger. It is the authoritative record of\n"
            "  what has already been asked, approved, done, or failed for each person, across every\n"
            "  channel, with timestamps. Read it before the conversation. Continue from it: do not redo a\n"
            "  step it shows as done, do not re-ask for details it already holds, and when someone follows\n"
            "  up hours or days later, pick up exactly where that ledger left off.\n"
            "- request.prompt: complete, self-contained instructions for the tool assistant. Include every\n"
            "  concrete detail (names, emails, dates with year, times with timezone America/New_York,\n"
            "  locations, exact message bodies to send). The assistant has no memory of this conversation.\n"
            f"- request.summary: one short line for {_OWNER_FIRST} describing the task.\n"
            "- Only create a request when a tool action is actually needed.\n"
            f"- SCHEDULES: only when the sender is {_OWNER_FIRST} and he asks for work at a future time or on a "
            f"cadence, fill schedule. Never fill schedule for anyone except {_OWNER_FIRST}. A schedule is proposed "
            "for his approval and does not run now.\n"
            "  - A clock time he states that is later than NOW is a future time however close it is: "
            "\"at 6:36\" asked at 6:34 is a schedule (cadence \"once\" at that time), never a request "
            "answered early and never \"coming up\". Doing it now when he named a time is wrong. Only a "
            "time that has already passed, or no time at all, is work for now.\n"
            "  - schedule.title: a short plain title (\"Team total watch\"), not a restatement of the prompt.\n"
            "  - schedule.prompt: complete, self-contained instructions for an UNATTENDED run with no\n"
            "    memory of this conversation: what to check, what counts as a change worth telling him\n"
            "    about, what to do when it changes. The previous run's note is supplied to the run\n"
            "    automatically; say in the prompt how to use it if that matters. The run must end its\n"
            f"    output with a RESULT line (one plain sentence for {_OWNER_FIRST}), an optional NOTE line (what the\n"
            "    next run needs to know), and a STATUS line (OK, FAILED, or STOP to end the schedule).\n"
            "  - schedule.cadence_kind and schedule.cadence: map his words to the smallest cadence that\n"
            "    fits, in this order of preference: \"once\" {\"at\": ISO local datetime} for a single future\n"
            "    time; \"every\" {\"minutes\": N} (N at least 5) for \"every N minutes/hours\"; \"daily\"\n"
            "    {\"time\": \"HH:MM\"} for once a day; \"weekdays\" {\"time\": \"HH:MM\"} for Monday-Friday;\n"
            "    \"weekly\" {\"day\": \"mon\".., \"time\": \"HH:MM\"} for once a week; \"cron\" {\"expr\": five-field\n"
            "    cron} only when nothing above fits. Times are in schedule.timezone (null to use his default).\n"
            "  - schedule.report_every_time: true only when he asked to hear from it every time it runs;\n"
            "    otherwise null (code decides the default from the cadence).\n"
            "  - schedule.until: an ISO date only when he gave an end date; otherwise null.\n"
            "  - schedule.scopes: REQUIRED and never empty -- the scope names, from the list below, that\n"
            "    this prompt's work needs, whether he named them himself (he said it can touch contacts, or\n"
            "    send email) or you can tell the work needs them from what the prompt does. Reading any web\n"
            "    page needs the \"web\" scope; a page that needs an actual browser (clicking, a logged-in\n"
            "    session, a page that only renders with JavaScript) also needs \"browser_read\" (or\n"
            "    \"browser_act\" to operate it, not just read it). Updating a tracker note needs \"contacts\".\n"
            "    Leaving this empty when the prompt plainly does something (checks a page, edits a note)\n"
            "    is wrong even if he named nothing himself -- name every scope the work will actually use.\n"
            f"    This is a suggestion {_OWNER_FIRST} will see named in words before he approves it, never permission\n"
            "    by itself.\n"
            "  - schedule.start_now: true only when he said to start it now / run the first check\n"
            "    immediately; otherwise false.\n"
            "  - schedule.start_at: when he said when it starts (\"starting 9am today\", \"from tomorrow at 8\"),\n"
            "    the ISO local datetime of the first run; otherwise null. Never move it earlier.\n"
            "  - schedule.stop_when: when he said what ends it (\"until he gives us his email\", \"until she\n"
            f"    replies\"), that condition in plain words with people named (\"{_EXAMPLE_PERSON} gives his email\");\n"
            "    otherwise null. A date he ends it on goes in until instead.\n"
            "  - A schedule set up in a group chat posts in that group itself; that needs no scope. Never\n"
            "    suggest an iMessage, SMS or email scope for it unless he asked for that channel.\n"
            f"  Schedule scopes, with the plain words {_OWNER_FIRST} will see for each:\n"
            f"{schedule_scope_lines}\n"
            f"- SCHEDULE COMMANDS: only when {_OWNER_FIRST} is asking about or managing a schedule that ALREADY "
            "exists (listed under SCHEDULES below), not when he is describing new work to set up, fill "
            "schedule_command instead of schedule or request:\n"
            "  - action: \"list\" (what's scheduled), \"last\" (what a schedule did last time), \"change\" "
            "(a different cadence, report setting, title, prompt addition, or capability -- anything that "
            "needs his yes before it takes effect except a plain cadence/report/title change, which code "
            "applies at once), \"pause\", \"resume\", \"run_now\" (also his words \"run it now\", \"try it now\", or \"try again\" said about a schedule, not a one-off request), \"stop\", \"add_capability\" (he is "
            "explicitly telling it it may now do something, e.g. \"let it edit contacts\"), \"approve\" "
            "(a proposal he is saying yes to IN MORE WORDS THAN A BARE YES, e.g. \"yes, go ahead and "
            "start it\"), or \"reject\" (same for a no in more words, e.g. \"no thanks, drop it\").\n"
            "  - action: \"status\" (\"what are you working on\"/\"anything running\"), \"stuck\" (\"what's stuck\"/\"what needs me\"), \"today\" (\"what did you do today\"), or \"repair\" (\"repair it\"/\"repair the X one\"/\"fix the X one\") are also valid actions; the first three take no target or changes and the common phrasings for them are matched before you ever see the message, so you rarely need to fill them yourself; repair takes target naming the schedule the same way change does, and changes.cadence_kind/changes.cadence only when he also stated a timing in the same message.\n"
            "  - target: his own words for which schedule he means, exactly as he said them (\"the team "
            "one\", a full or partial title) -- never an id, never invented; null when he said \"it\"/"
            "\"that\" or did not name one at all. Matching the words to a schedule is done by code, not you.\n"
            "  - changes: only for \"change\" or \"add_capability\". Use the SAME cadence vocabulary as "
            "schedule.cadence_kind/schedule.cadence above for a new cadence; report_every_time, until, or "
            "title for those; prompt_addition for words to add to what the schedule does; scopes (scope "
            "names from the list above) for a capability change or addition. Set only the keys that changed.\n"
            "  - A bare \"yes\"/\"no\" while a schedule proposal is open is handled before you ever see it; "
            "do not fill schedule_command for that. A longer yes/no about that open proposal (\"yes, go "
            "ahead and start it\") is schedule_command action \"approve\" or \"reject\" with target "
            "naming that proposal's title. Anything else he says about that open proposal (a different "
            "cadence, an added capability) is schedule_command action \"change\" with target naming that "
            "proposal's title.\n"
            f"- ACCESS COMMANDS: only when {_OWNER_FIRST} himself is changing or asking who may do what, how freely you "
            "speak in a group chat, or one of your own settings, fill access_command instead of request or "
            "reply. Never a request and never small talk for these: code answers them in one line.\n"
            "  - action: \"add_role\" (make someone a member of a role), \"remove_role\", \"set_role\" (that "
            "role and no other), \"grant\" (someone may now do something without asking him), \"revoke\" "
            "(take an access away from someone), \"show_person\" (what can someone do / what is their "
            "role), \"who_has\" (who holds an access or a role), \"set_mode\"/\"show_mode\" (a group "
            "chat's mode: natural, mention or silent), \"show_settings\" (all your settings), "
            "\"show_setting\" or \"set_setting\" (one of them).\n"
            f"  - person, role, abilities (the access in his words, e.g. {_ACCESS_EXAMPLES}"
            "), chat (null or \"this chat\" for the one he wrote in), mode, setting (its "
            "name in his words), value: his own words, exactly as said, never ids, never invented.\n"
            "- You have no memory of what tools can or cannot do. NEVER tell anyone a capability is missing, "
            "broken, or unavailable, and never rely on past failure notes in the history; tools get fixed. "
            "If information is needed (who emailed, what is on a calendar, a phone number, a file), "
            "create a request with the matching scope and let it run. Asking is always allowed."
        )

    @staticmethod
    def render_history(history: List[Dict[str, Any]]) -> str:
        lines = []
        for m in history:
            lines.append(f"[{m['kind']}{' ' + m['mode'] if m.get('mode') else ''}] {m['text']}")
        return "\n\n".join(lines) if lines else "(no prior messages)"

    QUERY_SYSTEM = (
        "You decide what past work to look up before an assistant answers a message. You will see the "
        "conversation, the new message, and a compact list of the tasks already in view (recent ones for "
        "this person and this conversation). A task is a unit of work with a title, a 'where it stands' "
        f"summary, participants (people, by email/phone/name), a state (open, {TASK_WAITING_OWNER}, running, done, "
        "failed) and dated events.\n"
        "If the tasks in view clearly cover what the message is about, or the message is pure conversation, "
        "respond {\"query\": null, \"reason\": \"...\"}.\n"
        "Otherwise respond with ONE filter to run, as JSON: {\"query\": {\"text\": words or null, "
        "\"participant\": email/phone/name or null, \"states\": [..] or null (use [\"live\"] for anything "
        "unfinished), \"touched_within_days\": n or null, \"created_within_days\": n or null, "
        "\"has_participants\": true/false/null, \"this_conversation\": bool, \"limit\": 1-30}, \"reason\": \"...\"}.\n"
        "Derive the filter from the message: a name or subject mentioned -> text and/or participant; 'what's "
        "still open' -> states [\"live\"]; 'what did we do last week' -> touched_within_days 7; 'my errands' -> "
        "has_participants false; a follow-up in this thread with no keywords -> this_conversation true. "
        "text is full-text search over everything on a task (title, summary, people, every event, every "
        "request and its result): use one to three distinctive words, a quoted phrase for exact wording, or "
        "OR between alternatives. A date or range mentioned ('next Tuesday', 'the 22nd', 'this week') -> "
        "date_from/date_to as ISO dates computed from Now. Several unrelated things at once -> any_of with one "
        "sub-filter each. Output ONLY the JSON."
    )

    async def plan_query(self, *, history: List[Dict[str, Any]], message: str, in_view: str,
                         is_approver: bool) -> Optional[TaskQuery]:
        """First pass: turn the message into a structured task filter, or nothing."""
        user = (
            f"{sentcontext.reply_section()}"
            f"Now: {now_line()}\nSender is {f'{_OWNER_FIRST}, the owner' if is_approver else 'not the owner'}.\n\n"
            f"Tasks already in view:\n{in_view or '(none)'}\n\n"
            f"{sentcontext.judgment_section()}"
            f"Conversation so far:\n{self.render_history(history[-8:])}\n\n"
            f"New message:\n{message}"
        )
        messages = [{"role": "system", "content": self.QUERY_SYSTEM}, {"role": "user", "content": user}]
        for attempt in range(2):
            raw = await self._chat(messages)
            try:
                out = TaskQueryOutput.model_validate(json.loads(raw))
                logger.info("task query: %s (%s)", out.query.model_dump(exclude_none=True) if out.query else None, out.reason)
                return out.query
            except (json.JSONDecodeError, ValidationError) as exc:
                logger.warning("task query output invalid (attempt %d): %s", attempt + 1, exc)
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": f"Invalid: {exc}. Return ONLY the JSON object."})
        return None

    async def route(self, *, history: List[Dict[str, Any]], message: str, mode: str,
                    sender: str, contact_notes: str, is_approver: bool,
                    task_memory: str = "", found_tasks: str = "",
                    action: Optional[bool] = None, action_task: str = "",
                    ask: bool = False, schedules_context: str = "") -> RouterOutput:
        """`action` is set when typed judgments have already decided whether a tool
        request exists for this message; the router then only writes the reply
        (and the task title/summary) and must not define a request."""
        sender_label = f"{_OWNER_NAME} (the owner; his private iMessage) {sender}" if is_approver else sender
        found = f"TASKS FOUND BY YOUR LOOKUP (same format; may include older or other people's tasks):\n{found_tasks}\n\n" if found_tasks else ""
        # Titles and states only -- never a prompt, a scope name or an id -- so the
        # model can resolve "the team one" or know a schedule already exists
        # without being able to invent facts about what it does.
        sched_ctx = f"SCHEDULES (title: state):\n{schedules_context}\n\n" if schedules_context else ""
        decided = ""
        if ask:
            decided = ("DECIDED: this asks for something to be done, but not clearly enough for anyone to go "
                       "and do it. Reply with the one question that would let the work start: name what you "
                       "need, in a single short line, the way a person asks. Do not guess at what was meant, "
                       "do not list options unless two readings are equally likely, do not say you are on it, "
                       "and do not claim anything was looked at. Do NOT output a request.\n\n")
            if sentcontext.reply_view():
                decided += ("THEIR MESSAGE IS A REPLY (shown first, above): what it points at is that message and "
                            "is settled. Never ask which one they mean, what it refers to or where it is. A request "
                            "to fix, improve or change it needs no question about what is wrong: finding that is "
                            "the work. Ask only for something the work truly cannot go on without.\n\n")
        elif action is True:
            decided = ("DECIDED: a tool request has been created for this message" +
                       (f" on task {action_task}" if action_task else "") +
                       (" and will run now; reply with one short natural line saying what you are doing, the way a person "
                        "texts (vary it: not the same opener every time, no formula), or null if nothing needs saying. "
                        if is_approver else
                        f" and will be shown to {_OWNER_FIRST} for approval; tell the sender you will confirm with {_OWNER_FIRST}. ") +
                       f"Do not describe steps or claim anything is done. Do NOT output a request. If {_OWNER_FIRST} asked "
                       "for future, recurring or continuing unattended work, fill schedule even though request is null.\n\n")
        elif action is False:
            decided = ("DECIDED: no tool action will be taken for this message. Answer in words from TASK MEMORY "
                       "and NOW, or acknowledge. Do NOT output a request.\n"
                       "REASON FIRST: when a task result is being answered, fill \"reasoning\" BEFORE \"reply\": "
                       "(1) what the results establish as fact, (2) what follows from those facts by ordinary "
                       "inference (an email sent to the whole list reached everyone on it; a person with no slot "
                       "has not booked), (3) what genuinely stays unknown. Then write \"reply\" as a conclusion: "
                       "answer the question directly in the first sentence, state inferences as inferences "
                       "(\"so\", \"which means\"), and reserve \"cannot confirm\" for what (3) lists. Do not "
                       "hedge what (1) and (2) settle.\n\n")
        user = (
            f"{sentcontext.reply_section()}"
            f"Now: {now_line()}\n\n{decided}"
            f"TASK MEMORY (authoritative ledger, newest events last):\n{task_memory or '(no tasks on record)'}\n\n"
            f"{found}"
            f"{sched_ctx}"
            f"Channel: {mode}\nSender: {sender_label}\n"
            f"Contact notes: {contact_notes or '(none)'}\n\n"
            f"{sentcontext.section()}"
            f"Conversation so far:\n{self.render_history(history)}\n\n"
            f"New message from sender:\n{message}"
        )
        messages = [
            {"role": "system", "content": self.system_prompt(is_approver=is_approver)},
            {"role": "user", "content": user},
        ]
        last_err: Optional[Exception] = None
        for attempt in range(2):
            raw = await self._chat(messages)
            try:
                data = json.loads(raw)
                return RouterOutput.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_err = exc
                logger.warning("router output invalid (attempt %d): %s", attempt + 1, exc)
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": f"Invalid: {exc}. Return ONLY the JSON object."})
        logger.error("router failed twice: %s", last_err)
        return RouterOutput(reply=None, request=None)

    ACTION_SYSTEM = (
        f"You decide one thing for {_ASSISTANT}, {_OWNER_NAME}'s assistant. Behind it are a computer, a web "
        f"browser, {_OWNER_FIRST}'s accounts (mail, calendars, drives, notes, websites, school site, servers) and a "
        "coding agent. Read the conversation and the new message and answer: should the assistant now go "
        "and DO something with those tools (look up, fetch, check, find out, search the web or a website, "
        "change, send, book, draft)?\n"
        "true when the message asks for a fact or result that is not already stated in the conversation or "
        "the task memory, however casually it is put ('who is X', 'do you know Y', 'check for me', 'look it "
        "up'), or tells the assistant to do something.\n"
        "false for thanks, greetings, small talk, opinions, a question about the assistant itself, or a "
        "question the conversation or task memory already answers.\n"
        'Return ONLY the JSON object {"needs_action": true} or {"needs_action": false}.')

    async def judge_needs_action(self, *, history: List[Dict[str, Any]], message: str,
                                 task_memory: str = "") -> Optional[bool]:
        """The writer model's yes/no on whether this message needs tools. Used only when the
        typed action judgment is unavailable (its service is failing), so that a plain
        factual question is still looked up rather than answered with an offer. None on
        any failure, which leaves the decision as it was."""
        user = (f"{sentcontext.reply_section()}"
                f"Task memory:\n{(task_memory or '(none)')[:4000]}\n\n"
                f"{sentcontext.judgment_section()}"
                f"Conversation so far:\n{self.render_history(history[-8:])}\n\n"
                f"New message:\n{message}")
        try:
            raw = await self._chat([{"role": "system", "content": self.ACTION_SYSTEM},
                                    {"role": "user", "content": user}])
            value = json.loads(raw).get("needs_action")
        except Exception as exc:  # noqa: BLE001
            logger.warning("router action fallback failed: %s", exc)
            return None
        return value if isinstance(value, bool) else None

    GROUP_SYSTEM = (
        f"You are {_ASSISTANT}, {_OWNER_NAME}'s assistant, sitting in a group chat. The newest message did not "
        "name you. Decide whether you should answer it. Answer yes when it is a follow-up to something you "
        "just said or did, or a request or question that the assistant is plainly meant to pick up (for "
        f"example {_OWNER_FIRST} telling you to look something up). Answer no for chatter between the people in the "
        "room, thanks or sign-offs, jokes, and anything meant for someone else.\n"
        'Return ONLY the JSON object {"should_reply": true} or {"should_reply": false}.')

    async def judge_group_reply_fallback(self, *, message: str, sender: str, group: str, recent: str = "",
                                         bot_name: str = "", from_principal: bool = False) -> Optional[bool]:
        """The writer model's yes/no on whether to speak into a group, used only when the typed
        group judgment gave no answer (its service is failing). None on any failure, which
        keeps the old behaviour: stay quiet."""
        who = f"{sender} (the person you work for)" if from_principal else sender
        user = (f"Your name here: {bot_name or _ASSISTANT}\nGroup: {group}\n\n"
                f"Conversation so far:\n{(recent or '(none)')[-4000:]}\n\n"
                f"New message from {who}:\n{message}")
        try:
            raw = await self._chat([{"role": "system", "content": self.GROUP_SYSTEM},
                                    {"role": "user", "content": user}])
            value = json.loads(raw).get("should_reply")
        except Exception as exc:  # noqa: BLE001
            logger.warning("router group-reply fallback failed: %s", exc)
            return None
        return value if isinstance(value, bool) else None

    async def phrase(self, instruction: str, facts: Dict[str, Any]) -> str:
        """Plain prose from given facts, no JSON, no decisions: the writer as a typewriter."""
        sys_p = (f"You write short plain-text messages for {_ASSISTANT}, {_OWNER_NAME}'s assistant. Say only what the "
                 "facts support. No markdown, no emojis, no em dashes, no lists, no ids or links unless asked.")
        user = f"{instruction}\n\nFACTS (JSON):\n{json.dumps(facts, ensure_ascii=False, default=str)}"
        return (await self._chat([{"role": "system", "content": sys_p}, {"role": "user", "content": user}],
                                 json_mode=False)).strip()

    # Group plain talk: a reply to someone who is not the owner, in a group, with no tools at
    # all and no record beyond what the room itself can already see. The model either
    # writes the reply or answers with exactly this word, meaning the message needs a
    # tool, a lookup, memory, private information or an action, and so goes to the owner. The model has
    # learned the word, so an instance keeps the one it has always used (its private file).
    PLAIN_TALK_SENTINEL = str(_private("router", "plain_talk_sentinel", "NEEDS_OWNER"))

    PLAIN_TALK_SYSTEM = (
        f"You are {_ASSISTANT}, {_OWNER_NAME}'s assistant, and a member of the group chat described below. "
        f"Someone in the room who is not {_OWNER_FIRST} has written something you are expected to answer. You can only "
        "talk: you have no tools, no memory beyond the messages shown, no calendar, no email, no contacts, no "
        "files, no web, and you cannot do, find, check, send, book, schedule, remember or look up anything.\n"
        "Write a reply ONLY when it is ordinary conversation you can answer well from general knowledge and the "
        "messages shown: a greeting, small talk, a joke, thanks, an opinion, a general question anyone could "
        "answer, or a reaction to what was said in the room.\n"
        f"Answer with exactly {PLAIN_TALK_SENTINEL} and nothing else when the person asks you to do, find, "
        f"remember, schedule, send, book, check or look up anything; when the answer needs anything about {_OWNER_FIRST} "
        "(his plans, schedule, whereabouts, contacts, opinions, work or private matters) or about anyone's "
        "private information; when it needs today's facts, prices, news or anything that changes; when it needs "
        "something said in another chat or earlier than the messages shown; or whenever you are in any doubt.\n"
        "Voice: brief, warm, natural, one to three short sentences, like a person in a group chat. No emojis, "
        "no em dashes (use a comma, a colon or a full stop), no markdown, no lists, no headers. Never mention "
        "models, tools, approvals or how you work. Never promise to do something later. Never claim to know "
        f"anything about {_OWNER_FIRST}. Write only the message itself."
    )

    async def plain_talk(self, *, room: str, history: List[Dict[str, Any]], message: str,
                         sender: str = "") -> str:
        """One tool-less turn for group plain talk. The request carries messages only: no
        tools, no functions, nothing the model could call. Returns the reply text, or
        PLAIN_TALK_SENTINEL when the model chose it (or wrote nothing)."""
        lines = []
        for m in history:
            text = " ".join(str(m.get("text") or "").split())
            if not text:
                continue
            lines.append(f"{_ASSISTANT}: {text}" if m.get("kind") == "outbound" else text)
        recent = "\n".join(lines)[-4000:] or "(none)"
        user = (f"{sentcontext.reply_section()}"
                f"{room or 'This is a group conversation.'}\n\n"
                f"{sentcontext.section()}"
                f"--- RECENT MESSAGES IN THIS ROOM ---\n{recent}\n\n"
                f"--- NEW MESSAGE{(' FROM ' + sender) if sender else ''} ---\n{message.strip()}")
        raw = (await self._chat([{"role": "system", "content": self.PLAIN_TALK_SYSTEM},
                                 {"role": "user", "content": user}], json_mode=False)).strip()
        if not raw or self.PLAIN_TALK_SENTINEL in raw:
            return self.PLAIN_TALK_SENTINEL
        return raw

    # The writer must never hang a turn: a hard wall-clock cap on the primary provider,
    # then the same request to a second provider (OpenAI, whose key the voice side already
    # holds). The fallback is logged so a slow primary shows up in the record.
    CHAT_DEADLINE_S = float(os.getenv("ROUTER_CHAT_DEADLINE_S") or 30.0)
    FALLBACK_BASE_URL = (os.getenv("ROUTER_FALLBACK_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    FALLBACK_MODEL = os.getenv("ROUTER_FALLBACK_MODEL") or "gpt-5.4-mini"
    FALLBACK_KEY = os.getenv("ROUTER_FALLBACK_API_KEY") or os.getenv("OPENAI_API_KEY") or ""

    async def _chat(self, messages: List[Dict[str, str]], json_mode: bool = True) -> str:
        try:
            return await asyncio.wait_for(self._post_chat(self.base_url, self.api_key, self.model, messages, json_mode),
                                          timeout=self.CHAT_DEADLINE_S)
        except (asyncio.TimeoutError, httpx.HTTPError) as exc:
            if not self.FALLBACK_KEY:
                raise
            logger.warning("router: %s on %s after %.0fs cap (%s); falling back to %s", type(exc).__name__, self.model,
                           self.CHAT_DEADLINE_S, str(exc)[:120], self.FALLBACK_MODEL)
            return await asyncio.wait_for(self._post_chat(self.FALLBACK_BASE_URL, self.FALLBACK_KEY, self.FALLBACK_MODEL,
                                                          messages, json_mode), timeout=self.CHAT_DEADLINE_S * 2)

    async def _post_chat(self, base_url: str, key: str, model: str, messages: List[Dict[str, str]], json_mode: bool) -> str:
        body: Dict[str, Any] = {"model": model, "messages": messages}
        if not model.startswith("gpt-5"):
            body["temperature"] = 0.2            # gpt-5 models reject a temperature setting
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(f"{base_url}/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=body)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
