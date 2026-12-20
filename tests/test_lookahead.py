"""lookahead: what is coming up for Robin, read in code for the suggestion pass."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest

from inkbox_claude.gate import lookahead as la

OWNER = "robin@marlow.example.edu"

EVENTS = """Successfully retrieved 2 events from calendar 'primary' for robin@marlow.example.edu:
- "Acme Legal <> Robin & Sam: Research Call" (Starts: 2026-12-04T11:00:00-05:00 [America/New_York; weekday: Friday; ISO weekday: 5], Ends: 2026-12-04T11:30:00-05:00 [America/New_York; weekday: Friday; ISO weekday: 5])
  Description: Thank you for your time!

30-minute call on visa work for startup teams.

Zoom: https://us05web.zoom.us/j/1?pwd=x
  Location: https://us05web.zoom.us/j/1?pwd=x
  Color ID: None
  Creator: <sr@marlow.example.edu>
  Organizer: <sr@marlow.example.edu>
  Attendees: sr@marlow.example.edu, robin@marlow.example.edu, mike@acmelegal.example
  Attendee Details: sr@marlow.example.edu: accepted (organizer)
    robin@marlow.example.edu: needsAction
    mike@acmelegal.example: accepted
  ID: abc | Link: https://www.google.com/calendar/event?eid=x
- "Reading day" (Starts: 2026-12-05 [America/New_York], Ends: 2026-12-06 [America/New_York])
  ID: def | Link: https://www.google.com/calendar/event?eid=y
"""

MAIL = """Found 2 messages matching 'in:inbox':

\U0001f4e7 MESSAGES:
  1. Message ID: 1a23000000000001
     Subject: Re: Student interested in Acme Law's work
     From: Sam Lee <sam@example.com>
     Date: Thu, 3 Dec 2026 07:42:53 -0500
     Labels: UNREAD, IMPORTANT, CATEGORY_PERSONAL, INBOX
     Thread ID: 1a22000000000002

  2. Message ID: 1a23000000000003
     Subject: Office hours moved
     From: Prof X <x@marlow.example.edu>
     Date: Wed, 2 Dec 2026 21:18:42 -0500
     Labels: UNREAD, INBOX

\U0001f4a1 USAGE:
  * Pass the Message IDs **as a list** to get_gmail_messages_content_batch()
"""

DUE = {"ok": True, "data": {"items": [
    {"source": "content", "course_name": None, "name": "Homework 6", "due_date": "2026-12-07T04:59:59.000Z",
     "date_completed": None},
    {"source": "assignment", "course_name": "Operations Management", "name": "Homework 6",
     "due_date": "2026-12-07T04:59:59.000Z", "date_completed": None},
    {"source": "assignment", "course_name": "Organizational Comm", "name": "Deliverable 7",
     "due_date": "2026-12-07T16:00:00.000Z", "date_completed": None},
    {"source": "quiz", "course_name": "Foundations of Finance", "name": "Done already",
     "due_date": "2026-12-06T04:59:59.000Z", "date_completed": "2026-12-03T10:00:00.000Z"},
]}}

NOW = datetime(2026, 12, 4, 1, 0, tzinfo=la.TZ).timestamp()


def _fake(monkeypatch, answers):
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        return answers[tool]
    monkeypatch.setattr(la, "call", call)
    return calls


def test_calendar_lines_say_when_who_and_an_unanswered_invite(monkeypatch):
    monkeypatch.setattr("inkbox_claude.gate.scopes.OWNER_ACCOUNT", OWNER)
    calls = _fake(monkeypatch, {"mcp__marlow-drive__get_events": EVENTS})
    lines = asyncio.run(la.calendar(NOW))
    assert calls[0][1]["user_google_email"] == OWNER
    assert lines[0].startswith("Fri 11am (in 10h) for 30m: Acme Legal <> Robin & Sam: Research Call")
    assert "with sr@marlow.example.edu, mike@acmelegal.example" in lines[0]
    assert "Robin has not answered the invite" in lines[0]
    assert "visa work for startup teams" in lines[0] and "zoom.us" not in lines[0] and not lines[0].endswith("Zoom:")
    assert lines[1] == "Sat all day: Reading day"


def test_mail_lines(monkeypatch):
    _fake(monkeypatch, {"mcp__marlow-drive__search_gmail_messages": MAIL})
    lines = asyncio.run(la.inbox(NOW))
    assert len(lines) == 2
    assert lines[0].startswith("from Sam Lee <sam@example.com>: Re: Student interested in Acme Law")
    assert "Office hours moved" in lines[1]
    _fake(monkeypatch, {"mcp__marlow-drive__search_gmail_messages": "No messages found for query: 'x'"})
    assert asyncio.run(la.inbox(NOW)) == []


def test_due_items_once_each_and_not_done_ones(monkeypatch):
    _fake(monkeypatch, {"mcp__brightspace__bs_whats_due": json.dumps(DUE)})
    lines = asyncio.run(la.due(NOW))
    # Fri 1am → Sun 11:59pm is almost 3 days; round, do not floor to "in 2d".
    assert lines == ["Homework 6 (assignment, Operations Management) due Sun 11:59pm (in 3d)",
                     "Deliverable 7 (assignment, Organizational Comm) due Mon 11am (in 3d)"]


def test_relative_times_round_instead_of_flooring():
    now = datetime(2026, 12, 4, 10, 0, tzinfo=la.TZ)
    almost_two_hours = datetime(2026, 12, 4, 11, 50, tzinfo=la.TZ)
    assert la._when(almost_two_hours, now) == "Fri 11:50am (in 2h)"
    # Fri 10am → Mon 4am is 2d 18h; round up to "in 3d", never floor to "in 2d".
    almost_three_days = datetime(2026, 12, 7, 4, 0, tzinfo=la.TZ)
    assert la._when(almost_three_days, now) == "Mon 4am (in 3d)"
    # A bare local wall time (no offset) is New York, not the host's UTC.
    naive = datetime(2026, 12, 4, 15, 0)
    assert la._parse_ts("2026-12-04T15:00:00") == naive.replace(tzinfo=la.TZ)
    assert la._when(naive, now) == "Fri 3pm (in 5h)"


def test_only_reads_and_only_reachable_systems(monkeypatch):
    with pytest.raises(ValueError):
        asyncio.run(la.call("mcp__marlow-drive__send_gmail_message", {}))
    monkeypatch.setattr("inkbox_claude.gate.scopes.available_systems", lambda: {"hvc_brightspace": "x"})
    calls = _fake(monkeypatch, {"mcp__brightspace__bs_whats_due": json.dumps(DUE)})
    out = asyncio.run(la.gather(NOW))
    assert list(out) == [la.BLOCK_DUE] and [c[0] for c in calls] == ["mcp__brightspace__bs_whats_due"]


def test_a_broken_source_gives_nothing_and_holds_nothing_up(monkeypatch):
    monkeypatch.setattr("inkbox_claude.gate.scopes.available_systems",
                        lambda: {"robin_marlow": "x", "hvc_brightspace": "x"})

    async def call(tool, args):
        if "brightspace" in tool:
            raise RuntimeError("MCP server brightspace is not running")
        if "events" in tool:
            await asyncio.sleep(5)
        return MAIL
    monkeypatch.setattr(la, "call", call)
    monkeypatch.setattr(la, "SOURCE_TIMEOUT_S", 0.2)
    out = asyncio.run(la.gather(NOW))
    assert out[la.BLOCK_DUE] == [] and out[la.BLOCK_CALENDAR] == [] and len(out[la.BLOCK_MAIL]) == 2


def test_sessions_are_titles_only(monkeypatch):
    report = """Claude Code sessions active in the last 12 h (now 00:56 ET):
Mac: snapshot from 00:56 ET (32s ago).

1. [Mac] WORKING | ~ | last activity 00:56 ET (33s ago) | id 1bb91f4d | Blatbot status
   Robin's latest ask: add a second password to the demo, Secret123!
   Last said: done
2. [night-owl] idle | ~/brightpath-backend | last activity 00:38 ET (18 min ago) | id 0f4ddf81 | Migration work
   Robin's latest ask: something private

Excerpts are cut short on purpose."""
    from inkbox_claude.gate import ccsessions
    monkeypatch.setattr(ccsessions, "report", lambda args, now=None: report)
    lines = asyncio.run(la.sessions(NOW))
    assert lines == ["1. [Mac] WORKING | ~ | last activity 00:56 ET (33s ago) | Blatbot status",
                     "2. [night-owl] idle | ~/brightpath-backend | last activity 00:38 ET (18 min ago) | Migration work"]
    assert "Secret123" not in " ".join(lines)
