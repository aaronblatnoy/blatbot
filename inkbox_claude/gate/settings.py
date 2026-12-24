"""Knobs the owner can turn, and where their values come from.

A setting is read from the database first and the environment second, so a change made in
the console takes effect on the next turn without a restart, while anything set in the
environment still works as it always did. The registry below is the whole surface: a knob
not named here cannot be changed from the console, which keeps the dangerous ones out of
reach of a mis-click.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# The setting that lets a run ask the owner a question. Its name is a key in the database and in the
# environment, so an instance keeps the name it has always used (its private file); a new instance gets the default.
ASK_SETTING = str(_private("settings", "ask_setting", "GATE_ASK_OWNER"))

# name, kind, default, group, label, help
KNOBS: List[Dict[str, Any]] = [
    {"name": "OWNER_CONTEXT_MESSAGES", "kind": "number", "default": 40, "min": 0, "max": 200, "group": "Speaking", "label": "Owner context message limit", "help": "Recent messages across surfaces, private owner turns only."},
    {"name": "OWNER_CONTEXT_CHARS", "kind": "number", "default": 6000, "min": 0, "max": 30000, "group": "Speaking", "label": "Owner context character limit", "help": "Recent messages across surfaces, private owner turns only."},
    {"name": "OWNER_CONTEXT_HOURS", "kind": "number", "default": 24, "min": 0, "max": 168, "group": "Speaking", "label": "Owner context hours", "help": "Recent messages across surfaces, private owner turns only."},
    {"name": "SENT_CONTEXT_HOURS", "kind": "number", "default": 24, "min": 0, "max": 168, "step": 1,
     "group": "Speaking", "label": "Hours of its own sends it reads with each message",
     "help": "When a message comes in, everything it sent in this many hours is read with it, newest "
             "last: in your own chat everything it sent anywhere, elsewhere only what it sent to that chat. "
             "0 reads none of them, except a message of its own being replied to."},

    {"name": "GATE_FEEDS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Watch for new events", "help": "Read connected systems and flag important changes."},
    {"name": "FEED_POLL_SECONDS", "kind": "number", "default": 300, "min": 60,
     "group": "Speaking", "label": "Seconds between feed polls", "help": "Minimum 60 seconds."},
    {"name": "FEEDS_OFF", "kind": "text", "default": "", "group": "Speaking",
     "label": "Disabled feeds", "help": "Comma separated: mail, calendar, coursework, code."},
    {"name": "FEED_MAIL_SKIP", "kind": "text", "default": "promotions, social", "group": "Speaking",
     "label": "Mail kinds it skips",
     "help": "Which of the mail provider's own categories the watched mailboxes leave out, comma separated: "
             "promotions, social, updates, forums. Updates and forums hold real mail (application statuses, "
             "list mail from people), so they are read unless named here. none: nothing is left out."},
    # -- when it speaks -------------------------------------------------------
    {"name": "GATE_INBOX", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Use the message inbox",
     "help": "Save new messages before handling them and combine messages sent close together. "
             "Turn this off to handle each new message as it arrives."},
    {"name": "INBOX_SETTLE_SECONDS", "kind": "number", "default": 1.0, "min": 0.0,
     "max": 60.0, "step": 0.5, "group": "Speaking",
     "label": "Seconds to wait for more messages",
     "help": "Wait this long after the newest message before answering a conversation."},
    {"name": "GATE_GROUP_REPLY_MIN", "kind": "number", "default": 0.45, "min": 0.0, "max": 1.0,
     "step": 0.05, "group": "Speaking",
     "label": "Bar for speaking in a group unprompted",
     "help": "In a group chat, how sure it must be that a message not naming it is still its "
             "to answer. Lower means it joins in more; higher means it stays out unless named."},
    {"name": "GATE_GROUP_PLAIN_TALK", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Chat in groups without asking me",
     "help": "In a group chat, answer plain conversation from someone else straight away, with no "
             "tools and nothing beyond what the room can already see. Anything that needs work goes "
             "the usual way: a lookup anyone may ask for runs, anything else waits for your yes. "
             "Turn this off to handle group messages the usual way."},
    {"name": "GATE_PUBLIC_SCOPES", "kind": "text", "default": "", "group": "Speaking",
     "label": "Lookups anyone may ask for",
     "help": "Scope names, comma separated, that anyone the assistant answers may use without asking you: "
             "reads of public information only. Blank: the public web's reads. none: no lookups without you."},
    {"name": "GATE_PUBLIC_READS_PER_HOUR", "kind": "number", "default": 30, "min": 0, "max": 1000,
     "step": 1, "group": "Speaking",
     "label": "Public lookups one person may have in an hour",
     "help": "Past this, the person is told to try again later and you are not asked. Your own are never counted. "
             "0: no limit."},
    {"name": "GATE_ACTIONABLE_MIN", "kind": "number", "default": 0.4, "min": 0.0, "max": 1.0,
     "step": 0.05, "group": "Speaking",
     "label": "Bar for acting without asking what you meant",
     "help": "How clear a request must be before it goes to the execution layer. Below this it "
             "asks you one question instead of running and failing."},
    {"name": "GATE_SLOW_ACK_AFTER_S", "kind": "number", "default": 7, "min": 0, "max": 60,
     "step": 1, "group": "Speaking",
     "label": "Seconds before it says it is working",
     "help": "How long a run may take in silence before it sends a short line so you know it "
             "heard you."},
    {"name": "GATE_TELEGRAM_STALE_MIN", "kind": "number", "default": 10, "min": 0, "max": 1440,
     "step": 1, "group": "Speaking",
     "label": "Minutes after which a late Telegram message is only filed",
     "help": "After an outage Telegram delivers every message it held. One sent longer ago than "
             "this is kept in the history and memory but starts nothing and gets no reply. "
             "0 turns the check off."},
    {"name": "GATE_ASSISTANT_ROLE", "kind": "text", "default": "", "group": "Speaking",
     "label": "Who it is in a room",
     "help": "One or two sentences describing its standing, used when it judges whether a "
             "group message is its to answer. Blank uses the built-in description."},

    # -- what it may do on its own -------------------------------------------
    {"name": "GATE_CONFIRM_SENDS", "kind": "bool", "default": True, "group": "Safety",
     "label": "Show me anything it would send",
     "help": "A message to another person that you asked for is held and shown to you first. "
             "Turning this off lets your own requests send without a second look."},
    {"name": "GATE_HOLD_SENDS_TO_OTHERS", "kind": "bool", "default": False, "group": "Safety",
     "label": "Second yes for every message to someone else",
     "help": "Any message a request would send to anyone but you, on any channel, is held and "
             "shown to you word for word with its own #id yes / no. Off by default: plain "
             "replies go out on their own, and you are asked only when a run needs a tool or "
             f"memory the sender has no permission for ({_OWNER_FIRST}, 2026-11-18)."},
    {"name": "GATE_ONE_YES_CARRIES", "kind": "bool", "default": True, "group": "Safety",
     "label": "One yes covers the rest of a web task",
     "help": "When you approve a held click or typing on a web page, the rest of that request's "
             "clicks, typing and page steps on the same site go ahead without asking again. Never "
             "covers an upload, a message, an email, a payment, a delete, access or account "
             "settings. Turn this off to be asked at every step."},
    {"name": "GATE_FYI_INBOUND", "kind": "bool", "default": False, "group": "Safety",
     "label": "Copy me on what people write to it",
     "help": "Send you a copy of every message someone else sends it. Off by default: you hear "
             "about a conversation only when something in it needs your yes."},
    {"name": "GATE_VOICE_TRUST_APPROVER", "kind": "bool", "default": False, "group": "Safety",
     "label": "Trust my voice on the phone",
     "help": "Caller ID can be faked, so by default a spoken request from your number still "
             "waits for a yes by text. Turn this on to act on calls from your number directly."},
    {"name": "GATE_PREPARE", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Prepare actions from feeds", "help": "Do the reading and drafting first; hold the final write for your yes."},
    {"name": "ARRIVE_JEV", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Jev sorts arriving items first",
     "help": "Each item a watched source brings is first judged by Jev: offer him work on it, or record it "
             "quietly. Off: every item goes to the one decision, as before."},
    {"name": "ARRIVE_WORK_FIRST", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Work first on arriving items",
     "help": "Every arriving item that earns a card is worked first, and its one card is the finished write with "
             "the ways it can go out (Send, Draft, Edit, Skip). Nothing leaves before your tap. Off: the card "
             "offers the work, as before."},
    {"name": "ARRIVE_SUGGEST_BAR", "kind": "number", "default": 0.3, "min": 0, "max": 1, "step": 0.05,
     "group": "Speaking", "label": "How sure Jev must be to pass an item on",
     "help": "An arriving item whose chance of being worth offering is at or over this goes on to the one "
             "decision; under it, it is recorded as nothing. A failed judgment always passes it on."},
    {"name": "ARRIVE_KNOWN_FACTS", "kind": "number", "default": 10, "min": 1, "max": 1000, "step": 1,
     "group": "Speaking", "label": "Facts in memory that make a sender someone I know",
     "help": "A sender the memory graph holds at least this many facts on is told to Jev as someone you already "
             "have a history with, even when they are not in your people records."},
    {"name": "GATE_DRAFT_ON_HOLD", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Save every held email to my drafts",
     "help": "When an email waits for your yes it is also saved to your mail drafts before its card "
             "arrives. Off by default (2026-12-12: \"Only when I tap Draft\"): nothing goes into your "
             "mailbox until you tap Draft or ask for it in words."},
    {"name": "GATE_LEARN", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Learn from my corrections", "help": "Keep short notes on how I want drafts worded, from my edits and answers, and use them in the next draft. Notes change wording only; every send still waits for my yes."},
    {"name": "UPDATES_CHANNEL", "kind": "choice", "default": "telegram", "choices": ["telegram", "imessage"],
     "group": "Speaking", "label": "Where updates arrive",
     "help": "What it sends you on its own (feed notices, how work it started went, schedule and "
             "follow-up reports, restart and failure notices) arrives in one place: Telegram (your chat "
             "with the bot) or iMessage. A reply to something you just said always comes back on the "
             "channel you said it on, everything about something you asked for in one of your chats "
             "stays in that chat, and a call's follow-up stays on iMessage. Telegram is used only "
             "when the bot has a chat with you; a message Telegram refuses goes once on iMessage."},
    {"name": "ASKS_CHANNEL", "kind": "choice", "default": "same",
     "choices": ["same", "telegram", "imessage", "start"],
     "group": "Speaking", "label": "Where asks arrive",
     "help": "Asks for your yes arrive in one place: Telegram (a card with Approve and Reject, in your "
             "chat with the bot) or iMessage (the same card, answered with a tapback or a reply). "
             "Same follows where updates arrive. Start: where the task started (a card for something "
             "you asked for on iMessage comes on iMessage; anything else follows where updates arrive). "
             "A question about something you asked for always comes in the chat you asked in. "
             "Telegram is used only when the bot has a chat with you."},
    {"name": "PREPARE_MAX_HOLDS", "kind": "number", "default": 3, "min": 1, "max": 3, "step": 1,
     "group": "Speaking", "label": "Writes one prepared item may hold",
     "help": "When one piece of work needs several writes (the confirming email and the calendar invite), "
             "each is its own card with its own number, approved or rejected on its own."},
    {"name": "PREPARE_PER_HOUR", "kind": "number", "default": 6, "min": 0, "max": 100,
     "step": 1, "group": "Speaking", "label": "Prepared actions per rolling hour",
     "help": "Extra actionable items become read-only updates."},
    {"name": "PREPARE_REPLIES_PER_HOUR", "kind": "number", "default": 30, "min": 0, "max": 200,
     "step": 1, "group": "Speaking", "label": "Prepared email replies per rolling hour",
     "help": "Replies to arriving emails are prepared on their own budget, never the one above. Past it, the card "
             "carries a reply drafted from the email alone."},
    {"name": "PREPARE_TIMEOUT_S", "kind": "number", "default": 900, "min": 120, "max": 3600,
     "step": 30, "group": "Speaking", "label": "Seconds a prepared action may take to draft",
     "help": "Drafting runs in the background; past this it stops and nothing is asked."},
    {"name": "PREPARE_CHECK", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Check each draft does the work",
     "help": "Before asking, a quick check that the held write does the task rather than promise it. A draft that fails is prepared once more, then dropped quietly."},
    {"name": "SCHOOL_ROUTINE", "kind": "bool", "default": True, "group": "Speaking",
     "label": "School: quizzes on one card",
     "help": "A quiz on the coursework feed with unlimited attempts and no time limit is answered and saved "
             "(not submitted) when it comes due, and put on one card. Approve submits it and the result "
             "comes back as a screenshot. Exams, proctored and timed quizzes are never started."},
    {"name": "SCHOOL_ASSIGNMENTS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "School: assignments done first",
     "help": "An assignment due within the coursework feed's window and not handed in is done first: its "
             "directions, rubric and files are read, the finished file is made, and one card holds it with "
             "Submit, Edit and Skip. Nothing is submitted before the tap."},
    {"name": "SCHOOL_EXAM_PLANS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "School: a study plan for each exam",
     "help": "An exam coming up gets one study-plan file, built from what the course site shows, on one "
             "card. The exam itself is never opened."},
    {"name": "SCHOOL_EXAM_PLAN_DAYS", "kind": "number", "default": 10, "min": 1, "max": 30, "step": 1,
     "group": "Speaking", "label": "Days before an exam its study plan is made",
     "help": "How far ahead an exam is picked up for its study plan. Other coursework keeps its own window."},
    {"name": "SCHOOL_MODEL", "kind": "choice", "default": "opus", "choices": ["opus", "sonnet"],
     "group": "Speaking", "label": "Model that answers quizzes",
     "help": "The model that works out quiz answers (twice, with a third pass where they disagree)."},
    {"name": "PREPARE_EXPIRE_HOURS", "kind": "number", "default": 24, "min": 1, "max": 168,
     "step": 1, "group": "Speaking", "label": "Hours before a prepared ask lapses",
     "help": "Unanswered prepared asks expire quietly without reminders."},
    {"name": "MEETING_LINKS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Meeting links",
     "help": "Before each of my meetings with a way to join online, send me its join link, only to me, "
             "where my updates arrive. Timed meetings I have not declined; once per meeting."},
    {"name": "MEETING_LINK_LEAD_MIN", "kind": "number", "default": 5, "min": 1, "max": 60, "step": 1,
     "group": "Speaking", "label": "Minutes before a meeting its link arrives",
     "help": "How long before the start the join link is sent."},
    {"name": "GATE_GOALS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Work toward goals",
     "help": "Keep lasting outcomes I set (many runs over days, not one task) open until they are true, check them on a heartbeat, and "
             "hold any write for my yes. Follows the prepared-actions switch."},
    {"name": "GOAL_HEARTBEAT_MIN", "kind": "number", "default": 30, "min": 5, "max": 1440,
     "step": 5, "group": "Speaking", "label": "Minutes between goal heartbeats",
     "help": "How often open goals are looked at. A goal with nothing new is skipped."},
    {"name": "GOAL_RUNS_PER_HOUR", "kind": "number", "default": 4, "min": 0, "max": 30,
     "step": 1, "group": "Speaking", "label": "Goal check runs per rolling hour",
     "help": "Checks beyond this wait for the next heartbeat."},
    {"name": "GOAL_EVENTS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Goal steps run as ordinary tasks",
     "help": "Each ready step of a planned goal that needs my yes becomes its own task on the normal path "
             "(as many steps as it takes, every change on its own card); reads stay in the goal's planning "
             "run; waiting on a person or a set time is a timer. Off: each such step is one prepared run "
             "with one held write."},
    {"name": "GOAL_MEMORY", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Goals read what is new in memory",
     "help": "Each goal heartbeat compares my open goals with what is new in long-term memory; a goal something "
             "new bears on is looked at again with what changed. At most one quick model turn per heartbeat, "
             "none when nothing is new."},
    {"name": "GOAL_PROPOSALS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Propose standing goals",
     "help": "With the daily suggestion sweep: three the first time, then at most one a week."},
    {"name": "WORKER_TIMEOUT_S", "kind": "number", "default": 3600, "min": 1, "max": 86400,
     "step": 1, "group": "Safety", "label": "File worker time limit in seconds",
     "help": "Stop a file worker at this limit and report the failure."},
    {"name": "WORKERS_MAX", "kind": "number", "default": 2, "min": 1, "max": 16,
     "step": 1, "group": "Safety", "label": "Concurrent file workers",
     "help": "Extra file workers wait in a queue."},
    # -- what it texts me on its own (gate/notify.py) ---------------------------------------
    # Off: the message is kept on the Outbox page (status "quiet") and not sent. Asks, replies,
    # results of what I asked for and their failures are never affected.
    {"name": "NOTIFY_GOALS", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me goal notices",
     "help": "A goal it adopted from what someone said, a goal it calls met, a goal change."},
    {"name": "NOTIFY_PEOPLE", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me People notices", "help": "A People record it added or changed."},
    {"name": "NOTIFY_FEEDS", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me feed heads-ups",
     "help": "A watched-source item that needs nothing from me. Items that need me still come as asks."},
    {"name": "NOTIFY_EXPIRED", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me when an ask expires", "help": "An ask that lapsed after 24 hours unanswered."},
    {"name": "NOTIFY_SUGGESTIONS", "kind": "bool", "default": True, "group": "Speaking",
     "label": "Text me suggestions and proposed goals",
     "help": "On Telegram as a card with Yes / No (iMessage only when Telegram cannot reach me). With this "
             "off, suggestions and proposed goals are still made but only shown on the console."},
    {"name": "NOTIFY_PROGRESS", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me 'still working' notes", "help": "Work that is still running after its live time."},
    {"name": "NOTIFY_OTHERS", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me how others' requests went",
     "help": "Someone else's request finished or failed, in a chat I am not in."},
    {"name": "NOTIFY_ALL", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Text me all of the above", "help": "Turns every one of the switches above on at once."},
    {"name": "GATE_SUGGESTIONS", "kind": "bool", "default": False, "group": "Speaking",
     "label": "Send me suggestions",
     "help": "When something that is a task for me comes up (new mail, a meeting, a deadline, a goal's "
             "next step), send me what you could do about it right away as a card with Yes / No; one "
             "sweep a day catches the rest. Quiet when nothing is worth my time."},
    {"name": "SUGGESTION_TIMES", "kind": "text", "default": "9:00, 13:00, 18:00", "group": "Speaking",
     "label": "Suggestion times (no longer used)",
     "help": "Suggestions now follow what comes up, not the clock; kept so older settings still read."},
    # -- dreaming (gate/dream.py) ---------------------------------------------
    {"name": "GATE_DREAM", "kind": "bool", "default": True, "group": "Memory",
     "label": "Dream each night",
     "help": "Once a night, read the day's requests, corrections and new memory, retire facts the "
             "traces show are wrong, keep short lessons, and refresh goal checklists. Sends nothing."},
    {"name": "DREAM_TIME", "kind": "text", "default": "3:30", "group": "Memory",
     "label": "When to dream (New York time)", "help": "One time of day, for example 3:30."},
    {"name": "DREAM_MODE", "kind": "choice", "default": "auto", "choices": ["auto", "apply", "propose"],
     "group": "Memory", "label": "What a dream may change on its own",
     "help": "apply changes memory itself; propose lists retirements and corrections for a click "
             "(lessons still apply); auto proposes when the memory is a shared team brain."},
    {"name": "DREAM_MAX_RETIRE", "kind": "number", "default": 40, "min": 0, "max": 500, "step": 1,
     "group": "Memory", "label": "Facts a dream may retire in one night", "help": "It stops at this many."},
    {"name": "DREAM_MAX_LESSONS", "kind": "number", "default": 10, "min": 0, "max": 50, "step": 1,
     "group": "Memory", "label": "Lessons a dream may keep in one night", "help": "It stops at this many."},
    {"name": "GATE_SCHEDULES_PAUSED", "kind": "bool", "default": False, "group": "Safety",
     "label": "Pause every schedule",
     "help": "Stops new scheduled runs from starting. Existing runs keep going."},
    {"name": "GATE_FOLLOWUPS", "kind": "bool", "default": True, "group": "Safety",
     "label": "Let runs set follow-up timers",
     "help": "Lets ordinary runs check back later on work they already have permission to do."},
    {"name": "GATE_AUTO_FOLLOWUPS", "kind": "bool", "default": True, "group": "Safety",
     "label": "Check back on its own",
     "help": "Reminds you about a request still waiting on your answer well before it expires, and "
             "checks back on a run that went past the reply timeout so its result is delivered or "
             "the person hears what happened."},
    {"name": "GATE_ACCESS_ASKS", "kind": "bool", "default": True, "group": "Safety",
     "label": "Let runs ask for access",
     "help": "Lets a run pause and ask for a missing system, then continue when access is decided."},
    {"name": "GATE_RUN_OUTCOMES", "kind": "bool", "default": True, "group": "Safety",
     "label": "Runs choose how they end",
     "help": "A run answers with its own send, says nothing needs sending, or asks you. Off: the run's closing text is delivered as before."},
    {"name": "GATE_PERSON_INBOX", "kind": "bool", "default": True, "group": "Safety",
     "label": "One inbox per person",
     "help": "Messages from one person on several surfaces are handled one at a time. Off: one inbox per chat."},
    {"name": ASK_SETTING, "kind": "bool", "default": True, "group": "Safety",
     "label": "Let runs ask you a question",
     "help": "A run that needs a detail or a decision only you can give asks you and continues with your answer."},
    {"name": "GATE_NATIVE_DEFER", "kind": "bool", "default": True, "group": "Safety",
     "label": "Pause on the exact tool call",
     "help": "Save a call while it waits for your answer, then continue that same run."},
    {"name": "GATE_AUTO_MODE", "kind": "bool", "default": True, "group": "Safety",
     "label": "Use Claude Code auto mode",
     "help": f"Let Claude Code screen risky actions on top of {_ASSISTANT}'s own permissions."},
    {"name": "SESSION_MAX_AGE_HOURS", "kind": "number", "default": 24, "min": 0,
     "max": 8760, "step": 1, "group": "Engine",
     "label": "Hours to keep a saved session",
     "help": "Start fresh when a saved run is older than this."},

    # -- formatted pages ------------------------------------------------------
    {"name": "GATE_HTML_PAGES_AUDIENCE", "kind": "choice", "default": "owner",
     "choices": ["off", "owner", "everyone"], "group": "Pages",
     "label": "Who gets a formatted web page for a long answer",
     "help": "A long or structured answer can go out as a web page with a short text and its link. "
             "owner means only replies to you; everyone widens it to every reply; off turns pages off."},
    {"name": "GATE_HTML_PAGE_DAYS", "kind": "number", "default": 30, "min": 1, "max": 365,
     "step": 1, "group": "Pages",
     "label": "Days a page link keeps working",
     "help": "After this many days the link returns not found and the page is deleted."},

    # -- how it runs ----------------------------------------------------------
    {"name": "GATE_MAX_PARALLEL_RUNS", "kind": "number", "default": 4, "min": 1,
     "step": 1, "group": "Engine", "label": "Maximum runs per chat",
     "help": "Independent requests may run together up to this limit. One keeps serial behavior."},
    {"name": "GATE_PARALLEL_PICK_MIN", "kind": "number", "default": 0.8, "min": 0, "max": 1,
     "step": 0.05, "group": "Engine", "label": "Confidence for a separate request",
     "help": "Task picks below this confidence keep steering the latest running request."},
    {"name": "GATE_STEER_MIN", "kind": "number", "default": 0.6, "min": 0, "max": 1,
     "step": 0.05, "group": "Engine", "label": "Confidence to steer a running request",
     "help": "A message that arrives while work is in progress steers that work only when the "
             "steer judgment is at least this sure; otherwise it runs in parallel."},
    {"restart": True, "name": "GATE_EXECUTOR", "kind": "choice", "default": "claude", "choices": ["claude", "jev"],
     "group": "Engine", "label": "Which engine does the work",
     "help": "claude is Claude Code, slower and broader. jev is the typed-judgment agent, "
             "faster and cheaper but narrower."},
    {"name": "GATE_STRONG_MODEL", "kind": "choice", "default": "opus",
     "choices": ["opus", "sonnet", "haiku"], "group": "Engine",
     "label": "Model for hard requests", "help": "Used when a request is judged to need it."},
    {"name": "GATE_FAST_MODEL", "kind": "choice", "default": "sonnet",
     "choices": ["opus", "sonnet", "haiku"], "group": "Engine",
     "label": "Model for ordinary requests", "help": "Used for everything else."},
    {"restart": True, "name": "GATE_TASK_PICKER", "kind": "choice", "default": "jev", "choices": ["jev", "router"],
     "group": "Engine", "label": "Who picks which task a message belongs to",
     "help": "jev uses typed judgments; router asks the writing model."},
    {"restart": True, "name": "GATE_DECIDE_GRAPH", "kind": "bool", "default": True, "group": "Engine",
     "label": "Use the decision graph",
     "help": "Off falls back to the older straight-line path. A way out if the graph misbehaves."},
    {"name": "GATE_UNDERSTAND", "kind": "choice", "default": "off", "choices": ["off", "shadow", "on"],
     "group": "Engine", "label": "Read the owner's messages in one step",
     "help": "on: one call to the capable model reads his whole recent conversation and decides what his message "
             "means, with the older steps kept as guards. shadow: decided and logged beside the older steps, never "
             "acted on. off: the older steps alone."},
    {"name": "GATE_UNDERSTAND_MODEL", "kind": "choice", "default": "sonnet", "choices": ["opus", "sonnet", "haiku"],
     "group": "Engine", "label": "Model that reads the owner's messages",
     "help": "Used by the one-step reading above."},
    {"name": "GATE_UNDERSTAND_EFFORT", "kind": "choice", "default": "low", "choices": ["low", "medium", "high"],
     "group": "Engine", "label": "How hard the one-step reading thinks",
     "help": "low answers fastest; higher thinks longer before deciding."},
    {"name": "GATE_UNDERSTAND_TIMEOUT_S", "kind": "number", "default": 45, "min": 5, "max": 300, "step": 5,
     "group": "Engine", "label": "Seconds the one-step reading may take",
     "help": "Past this the older steps take the message."},
    {"restart": True, "name": "GATE_EXECUTOR_FALLBACK", "kind": "bool", "default": True, "group": "Engine",
     "label": "Fall back to Claude when the fast engine gives up",
     "help": "Only applies when the engine above is jev."},

    # -- the vault (second brain) --------------------------------------------
    {"name": "GATE_CONTEXT_BUDGET_CHARS", "kind": "number", "default": 8000, "min": 1000, "max": 200000,
     "step": 500, "group": "Vault",
     "label": "Total context a run carries, in characters",
     "help": "The task ledger and the vault attachment together are cut to roughly this many "
             "characters before a run starts: the most recent and the matching ledger events, and "
             "the vault sections/bullets that match the request, rather than every whole note and "
             "the full task history. Raise it if answers are missing context the task actually "
             "has; lower it to speed runs up further."},
    {"name": "GATE_VAULT_ATTACH_BUDGET_CHARS", "kind": "number", "default": 60000, "min": 2000, "max": 2000000,
     "step": 1000, "group": "Vault",
     "label": "Hard ceiling on the vault attachment alone, in characters",
     "help": "A second, looser cap on top of the total context budget above: the vault attachment "
             "never exceeds this regardless of how little the ledger used. Notes beyond either "
             "budget are listed by path instead of attached, so the run can still open them itself."},
]

# Plain words for each knob, for the card that changes it from chat (gate/settingcard.py) and for
# the console: "short" is its name in a sentence ("Suggestions on."), "words" the plain word for
# each value ({"on": "Paused"} for a switch, {"imessage": "iMessage"} for a choice), "verbs" the
# button for turning a switch on or off when "Turn on" is not the word ("Pause"), "aliases" other
# ways he names it, "ranks" a choice's values from weakest to strongest ("the stronger model").
# A knob with none of these still works by chat: its label is its name and its values are shown as
# they are. A knob that holds a secret (a token, a key, a password) is marked "secret": True and
# is never changed or shown by chat.
_MODELS = {"words": {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku"}, "ranks": ["haiku", "sonnet", "opus"]}
_CHANNELS = {"telegram": "Telegram", "imessage": "iMessage", "same": "Same as updates"}
PLAIN: Dict[str, Dict[str, Any]] = {
    "OWNER_CONTEXT_MESSAGES": {"short": "Recent messages it reads", "aliases": ["owner context messages"]},
    "OWNER_CONTEXT_CHARS": {"short": "Recent message characters it reads", "aliases": ["owner context characters"]},
    "OWNER_CONTEXT_HOURS": {"short": "Hours of recent messages it reads", "aliases": ["owner context hours"]},
    "GATE_FEEDS": {"short": "Watching for new events", "aliases": ["feeds", "all feeds", "event watching"]},
    "FEED_POLL_SECONDS": {"aliases": ["feed polling", "poll interval"]},
    "GATE_INBOX": {"short": "Message inbox", "aliases": ["inbox"]},
    "GATE_GROUP_REPLY_MIN": {"aliases": ["group bar", "speaking bar", "group reply bar"]},
    "GATE_GROUP_PLAIN_TALK": {"short": "Group chatter", "aliases": ["chatting in groups", "group chat replies"]},
    "GATE_PUBLIC_SCOPES": {"short": "Public lookups", "aliases": ["public lookups", "public records"]},
    "GATE_PUBLIC_READS_PER_HOUR": {"short": "Public lookups per person each hour",
                                   "aliases": ["public lookup limit", "public lookups per hour"]},
    "FEED_MAIL_SKIP": {"short": "Skipped mail kinds", "aliases": ["mail categories", "skipped mail"]},
    "GATE_ACTIONABLE_MIN": {"aliases": ["acting bar"]},
    "GATE_SLOW_ACK_AFTER_S": {"aliases": ["working note", "slow acknowledgement"]},
    "GATE_TELEGRAM_STALE_MIN": {"aliases": ["late telegram messages"]},
    "GATE_CONFIRM_SENDS": {"short": "Send previews", "aliases": ["confirm sends", "show me sends"]},
    "GATE_HOLD_SENDS_TO_OTHERS": {"short": "Second yes for messages to others"},
    "GATE_FYI_INBOUND": {"short": "Copies of messages to it", "aliases": ["fyi", "inbound copies"]},
    "GATE_VOICE_TRUST_APPROVER": {"short": "Voice trust on calls", "aliases": ["trust my voice"]},
    "GATE_PREPARE": {"short": "Prepared actions", "aliases": ["prepare"]},
    "ARRIVE_JEV": {"short": "Jev sorting of arriving items", "aliases": ["arrive jev", "jev sorting"]},
    "ARRIVE_WORK_FIRST": {"short": "Work first on arriving items", "aliases": ["work first"]},
    "PREPARE_REPLIES_PER_HOUR": {"short": "Prepared replies per hour", "aliases": ["reply budget"]},
    "ARRIVE_SUGGEST_BAR": {"short": "Jev bar for arriving items", "aliases": ["suggest bar"]},
    "ARRIVE_KNOWN_FACTS": {"short": "Facts that make a sender known", "aliases": ["known facts"]},
    "GATE_DRAFT_ON_HOLD": {"short": "Drafts of held emails", "aliases": ["draft on hold", "auto drafts"]},
    "GATE_LEARN": {"short": "Learning from corrections", "aliases": ["learning"]},
    "UPDATES_CHANNEL": {"words": dict(_CHANNELS), "aliases": ["updates channel", "updates", "notifications"]},
    "ASKS_CHANNEL": {"words": {**_CHANNELS, "start": "Where the task started"},
                     "aliases": ["asks channel", "asks", "approvals"]},
    "PREPARE_CHECK": {"short": "Draft checks", "aliases": ["prepare check"]},
    "SCHOOL_ROUTINE": {"short": "School quiz routine", "aliases": ["quiz routine", "quizzes"]},
    "SCHOOL_ASSIGNMENTS": {"short": "School assignments", "aliases": ["assignments done first", "homework"]},
    "SCHOOL_EXAM_PLANS": {"short": "Exam study plans", "aliases": ["study plans", "exam plans"]},
    "SCHOOL_EXAM_PLAN_DAYS": {"short": "Study plan lead days", "aliases": ["exam plan days", "study plan days"]},
    "SCHOOL_MODEL": {**_MODELS, "aliases": ["quiz model", "school model"]},
    "MEETING_LINKS": {"aliases": ["join links"]},
    "GATE_GOALS": {"short": "Goals", "aliases": ["goal work"]},
    "GOAL_PROPOSALS": {"short": "Goal proposals", "aliases": ["proposed goals"]},
    "GOAL_EVENTS": {"short": "Goal steps as tasks", "aliases": ["goal events", "goal steps"]},
    "GOAL_MEMORY": {"short": "Goals read memory", "aliases": ["goal memory", "goals reading memory",
                                                               "memory for goals"]},
    "NOTIFY_GOALS": {"short": "Goal texts", "aliases": ["goal notices"]},
    "NOTIFY_PEOPLE": {"short": "People texts", "aliases": ["people notices"]},
    "NOTIFY_FEEDS": {"short": "Feed heads-up texts", "aliases": ["feed heads-ups", "heads-ups", "heads up texts"]},
    "NOTIFY_EXPIRED": {"short": "Expired ask texts", "aliases": ["expired asks"]},
    "NOTIFY_SUGGESTIONS": {"short": "Suggestion texts", "aliases": ["suggestion notices"]},
    "NOTIFY_PROGRESS": {"short": "Still-working texts", "aliases": ["still working notes", "progress notes"]},
    "NOTIFY_OTHERS": {"short": "Texts about others' requests", "aliases": ["others' requests"]},
    "NOTIFY_ALL": {"short": "All notice texts", "aliases": ["all notices", "every notice"]},
    "GATE_SUGGESTIONS": {"short": "Suggestions", "aliases": ["suggestion pass"]},
    "SUGGESTION_TIMES": {"short": "Suggestion times"},
    "GATE_DREAM": {"short": "Nightly dream", "aliases": ["dreaming", "dreams"]},
    "DREAM_TIME": {"short": "Dream time"},
    "DREAM_MODE": {"words": {"auto": "Auto", "apply": "Apply", "propose": "Propose"}, "aliases": ["dream mode"]},
    "GATE_SCHEDULES_PAUSED": {"short": "Schedules", "words": {"on": "Paused", "off": "Running"},
                              "verbs": {"on": "Pause", "off": "Resume"}, "aliases": ["every schedule", "all schedules"],
                              "on_words": ["pause", "paused", "stop", "stopped"],
                              "off_words": ["resume", "resumed", "unpause", "unpaused", "running", "start"]},
    "GATE_FOLLOWUPS": {"short": "Follow-up timers", "aliases": ["follow-ups", "followups"]},
    "GATE_AUTO_FOLLOWUPS": {"short": "Automatic check-backs", "aliases": ["check backs", "auto follow-ups"]},
    "GATE_ACCESS_ASKS": {"short": "Access asks"},
    "GATE_RUN_OUTCOMES": {"short": "Run endings chosen by the run", "aliases": ["run outcomes"]},
    ASK_SETTING: {"short": "Questions from runs", "aliases": ["runs asking me"]},
    "GATE_NATIVE_DEFER": {"short": "Pausing on the exact tool call", "aliases": ["native defer"]},
    "GATE_AUTO_MODE": {"short": "Claude Code auto mode", "aliases": ["auto mode"]},
    "GATE_HTML_PAGES_AUDIENCE": {"short": "Web pages for long answers",
                                 "words": {"off": "Off", "owner": "Only me", "everyone": "Everyone"},
                                 "aliases": ["html pages", "formatted pages", "pages"]},
    "GATE_EXECUTOR": {"short": "Engine", "words": {"claude": "Claude Code", "jev": "Jev"}, "aliases": ["executor"]},
    "GATE_STRONG_MODEL": {**_MODELS, "aliases": ["strong model", "hard requests model"]},
    "GATE_FAST_MODEL": {**_MODELS, "aliases": ["fast model", "quick replies", "quick reply", "ordinary model"]},
    "GATE_TASK_PICKER": {"short": "Task picker", "words": {"jev": "Jev", "router": "Router"}},
    "GATE_DECIDE_GRAPH": {"short": "Decision graph"},
    "GATE_EXECUTOR_FALLBACK": {"short": "Claude fallback", "aliases": ["executor fallback"]},
}
for _k in KNOBS:
    for _key, _val in PLAIN.get(_k["name"], {}).items():
        _k.setdefault(_key, _val)

_BY_NAME = {k["name"]: k for k in KNOBS}


def spec(name: str) -> Optional[Dict[str, Any]]:
    """One knob's registry entry. A knob added to KNOBS after import (a test, a plug-in) is found too."""
    found = _BY_NAME.get(name)
    if found is not None:
        return found
    return next((k for k in KNOBS if k.get("name") == name), None)
_lock = threading.Lock()
_cache: Dict[str, Any] = {}
_cache_at = 0.0
_TTL = 2.0          # a change in the console shows up on the next turn, not the next restart
_store = None


def bind(store: Any) -> None:
    """Point the settings at the database. Called once when the gate comes up."""
    global _store
    _store = store


def _db_values() -> Dict[str, str]:
    global _cache, _cache_at
    now = time.time()
    with _lock:
        if _store is not None and now - _cache_at > _TTL:
            try:
                _cache = _store.settings()
                _cache_at = now
            except Exception:
                logger.debug("[settings] could not read overrides", exc_info=True)
        return dict(_cache)


def raw(name: str) -> Optional[str]:
    """The value as text: the database first, then the environment, then nothing."""
    v = _db_values().get(name)
    if v is not None and str(v).strip() != "":
        return str(v)
    env = os.getenv(name)
    return env if env is not None and env.strip() != "" else None


def get(name: str, default: Any = None) -> Any:
    """One setting, typed by its registry entry. Unknown names fall back to the environment."""
    knob = spec(name)
    v = raw(name)
    if knob is None:
        return v if v is not None else default
    if v is None:
        return knob["default"] if default is None else default
    kind = knob["kind"]
    try:
        if kind == "bool":
            return str(v).strip().lower() in ("1", "true", "yes", "on")
        if kind == "number":
            f = float(v)
            return int(f) if float(knob["default"]).is_integer() and f.is_integer() else f
        if kind == "choice":
            return v if v in knob["choices"] else knob["default"]
        return v
    except Exception:
        return knob["default"]


def describe() -> List[Dict[str, Any]]:
    """Every knob with where its value is coming from, for the console."""
    db = _db_values()
    out = []
    for knob in KNOBS:
        name = knob["name"]
        source = "console" if db.get(name) not in (None, "") else (
            "environment" if os.getenv(name) not in (None, "") else "default")
        out.append({**knob, "value": get(name), "source": source,
                    "restart": bool(knob.get("restart"))})
    return out


def known(name: str) -> bool:
    return spec(name) is not None


def coerce(name: str, value: Any) -> str:
    """Validate a value against its registry entry and return what to store."""
    knob = spec(name)
    if knob is None:
        raise ValueError(f"{name} is not a setting the console may change")
    kind = knob["kind"]
    if kind == "bool":
        return "1" if (value is True or str(value).strip().lower() in ("1", "true", "yes", "on")) else "0"
    if kind == "number":
        f = float(value)
        lo, hi = knob.get("min"), knob.get("max")
        if lo is not None and f < lo or hi is not None and f > hi:
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return str(f)
    if kind == "choice":
        v = str(value)
        if v not in knob["choices"]:
            raise ValueError(f"{name} must be one of {', '.join(knob['choices'])}")
        return v
    return str(value)


def invalidate() -> None:
    global _cache_at
    with _lock:
        _cache_at = 0.0
