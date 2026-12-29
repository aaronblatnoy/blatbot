"""SQLite persistence for threads, messages, and requests."""

from __future__ import annotations

import hashlib
import json
import re
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private

from .pgdb import PGConnection, is_postgres_target
from . import task as taskmod
from .peopleindex import same_name as same_name_tokens
from .task import Task
from .roommode import MODES as ROOM_MODES, DEFAULT_GROUP_MODE, normalize_mode as _normalize_room_mode

# The two stored states that mean "waiting for the owner": a task's (tasks.state) and a chat thread's
# (threads.state). Rows in the database, the console and saved rules compare against them, so an
# instance keeps the values it has always written (its private file); a new instance gets these defaults.
TASK_WAITING_OWNER = str(_private("store", "task_waiting_state", "waiting_owner"))
THREAD_AWAITING_OWNER = str(_private("store", "thread_waiting_state", "awaiting_owner"))
# The line an ask's prompt carries above the owner's own words when he edits the ask (stored with the prompt,
# read back to show and to replace his change), kept as the instance has always written it.
EDIT_MARK = str(_private("store", "edit_mark", "--- OWNER'S INSTRUCTIONS ---"))
# The live task states as an SQL list, for the queries and the partial index below.
OPEN_STATES_SQL = "('open','" + TASK_WAITING_OWNER.replace("'", "''") + "','running')"

SCHEMA = """
CREATE TABLE IF NOT EXISTS prepared_actions (
 source TEXT NOT NULL, item_key TEXT NOT NULL, request_id INTEGER NOT NULL UNIQUE,
 kind TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'preparing',
 created_at REAL NOT NULL, decided_at REAL,
 PRIMARY KEY(source, item_key)
);
CREATE INDEX IF NOT EXISTS prepared_actions_created ON prepared_actions(created_at);
CREATE INDEX IF NOT EXISTS prepared_actions_learning ON prepared_actions(source, kind, decided_at);

CREATE TABLE IF NOT EXISTS feed_items (
 source TEXT NOT NULL, item_key TEXT NOT NULL, first_seen REAL NOT NULL,
 title TEXT NOT NULL, PRIMARY KEY(source, item_key)
);
CREATE TABLE IF NOT EXISTS feed_state (
 source TEXT PRIMARY KEY, last_poll REAL, last_ok REAL, last_error TEXT NOT NULL DEFAULT '',
 last_new_at REAL, failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS feed_snapshots (
 source TEXT PRIMARY KEY, taken_at REAL NOT NULL, items_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS school_items (
 item_key TEXT PRIMARY KEY, state TEXT NOT NULL, request_id INTEGER, due_at REAL NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS threads (
  chat_id TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'idle',
  mode TEXT,
  meta_json TEXT,
  response_mode TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  session_key TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  kind TEXT NOT NULL,            -- inbound | outbound | system
  mode TEXT,
  text TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS inbox_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  source TEXT NOT NULL,
  source_event_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'message',
  mode TEXT NOT NULL,
  body TEXT NOT NULL,
  meta_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  UNIQUE(source, source_event_id)
);
CREATE INDEX IF NOT EXISTS inbox_events_chat ON inbox_events(chat_id, status, id);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  target TEXT NOT NULL,
  mode TEXT NOT NULL,
  text TEXT NOT NULL,
  meta_json TEXT NOT NULL DEFAULT '{}',
  kind TEXT NOT NULL DEFAULT 'reply',
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  not_before REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  sent_at REAL,
  provider_message_id TEXT
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status, not_before, id);
CREATE INDEX IF NOT EXISTS outbox_recipient ON outbox(target, sent_at);
CREATE TABLE IF NOT EXISTS sent_episodes (
  outbox_id INTEGER NOT NULL,
  part TEXT NOT NULL DEFAULT '',
  episode TEXT NOT NULL,
  message_id INTEGER,
  kind TEXT NOT NULL DEFAULT '',
  thread TEXT NOT NULL DEFAULT '',
  stealth INTEGER NOT NULL DEFAULT 0,
  graph INTEGER NOT NULL DEFAULT 0,
  info_json TEXT NOT NULL DEFAULT '{}',
  at REAL NOT NULL,
  PRIMARY KEY(outbox_id, part)
);
CREATE INDEX IF NOT EXISTS sent_episodes_message ON sent_episodes(message_id);
CREATE INDEX IF NOT EXISTS sent_episodes_thread ON sent_episodes(thread);
CREATE TABLE IF NOT EXISTS mail_ids (
  message_id TEXT PRIMARY KEY,   -- RFC Message-ID of a mail we have seen
  root TEXT NOT NULL             -- Message-ID of the first mail in its reply chain
);
CREATE TABLE IF NOT EXISTS thread_links (
  thread_key TEXT NOT NULL,      -- e.g. email:<provider thread id>
  chat_id TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (thread_key, chat_id)
);
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  sender TEXT,
  sender_name TEXT,
  mode TEXT,
  subject TEXT,
  original_message TEXT NOT NULL,
  summary TEXT NOT NULL,
  scopes_json TEXT NOT NULL,
  prompt TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  state TEXT NOT NULL,           -- pending|approved|running|done|rejected|expired|failed
  revision INTEGER NOT NULL DEFAULT 0,
  status_json TEXT,
  raw_output TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  origin_json TEXT NOT NULL DEFAULT '',   -- the chat it was asked in, as asked (gate/destination.py)
  named_json TEXT NOT NULL DEFAULT ''     -- the places the owner named for it (gate/destination.py)
);
CREATE INDEX IF NOT EXISTS requests_state ON requests(state);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL DEFAULT '',  -- legacy (pre-participants) counterpart key; unused for new tasks
  display TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,           -- what the task is
  state TEXT NOT NULL DEFAULT 'open',  -- open | {TASK_WAITING} | running | done | failed | closed
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_key ON tasks(key, updated_at);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state, updated_at);
CREATE INDEX IF NOT EXISTS tasks_live_activity ON tasks(updated_at DESC, id)
  WHERE state IN {OPEN_STATES_SQL};
CREATE TABLE IF NOT EXISTS task_participants (
  task_id INTEGER NOT NULL,
  key TEXT NOT NULL,             -- one way to reach the person: email | phone digits | lowercase name
  display TEXT NOT NULL,
  person_id TEXT NOT NULL DEFAULT '',  -- contact id when known; groups several keys as one person
  PRIMARY KEY (task_id, key)
);
CREATE INDEX IF NOT EXISTS task_participants_key ON task_participants(key);
CREATE TABLE IF NOT EXISTS people (
  person_id TEXT NOT NULL,       -- contact id
  key TEXT NOT NULL,             -- every known email / phone / name of that person
  display TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL,
  PRIMARY KEY (person_id, key)
);
CREATE INDEX IF NOT EXISTS people_key ON people(key);
CREATE VIRTUAL TABLE IF NOT EXISTS task_fts USING fts5(
  task_id UNINDEXED, title, summary, people, events, requests, dates,
  tokenize='porter unicode61'
);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  kind TEXT NOT NULL,            -- inbound | outbound | request | approved | rejected | done | failed | expired | note
  chat_id TEXT,
  request_id INTEGER,
  text TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS task_events_task ON task_events(task_id, id);
CREATE TABLE IF NOT EXISTS task_origins (
  task_id BIGINT PRIMARY KEY,    -- the surface a task's first inbound came in on (console, telegram, email ...)
  mode TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  task_id INTEGER NOT NULL,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  kind TEXT NOT NULL,
  cron TEXT,
  run_at REAL,
  timezone TEXT NOT NULL DEFAULT 'America/New_York',
  scopes_json TEXT NOT NULL,
  report_mode TEXT NOT NULL DEFAULT 'always',
  state TEXT NOT NULL DEFAULT 'proposed',
  next_run REAL,
  last_run REAL,
  last_request_id INTEGER,
  run_count INTEGER NOT NULL DEFAULT 0,
  max_runs INTEGER NOT NULL DEFAULT 20,
  deadline REAL,
  notes TEXT NOT NULL DEFAULT '[]',
  revision INTEGER NOT NULL DEFAULT 0,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  last_outcome TEXT NOT NULL DEFAULT '',
  cadence_kind TEXT NOT NULL DEFAULT '',
  cadence_json TEXT NOT NULL DEFAULT '{}',
  report_every_time INTEGER NOT NULL DEFAULT 0,
  until REAL,
  origin_mode TEXT NOT NULL DEFAULT '',
  origin_chat_id TEXT NOT NULL DEFAULT '',
  last_note TEXT NOT NULL DEFAULT '',
  failure_reset_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  retry_at DOUBLE PRECISION,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS schedules_due ON schedules(state, next_run);
CREATE TABLE IF NOT EXISTS schedule_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL,
  request_id INTEGER,
  started_at REAL NOT NULL,
  finished_at REAL,
  complete INTEGER NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL DEFAULT '',
  result_line TEXT NOT NULL DEFAULT '',
  final_status TEXT NOT NULL DEFAULT '',
  denied_json TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '',
  changed INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL,
  failure_class TEXT NOT NULL DEFAULT '',
  failure_reason TEXT NOT NULL DEFAULT '',
  reset_at REAL
);
CREATE INDEX IF NOT EXISTS schedule_runs_schedule ON schedule_runs(schedule_id, id);
CREATE TABLE IF NOT EXISTS persons (
  id TEXT PRIMARY KEY,            -- stable generated id, never derived from a contact
  display TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '',
  scopes TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '',
  merged_into TEXT,               -- set when this person was linked (merged) into another
  met_in TEXT NOT NULL DEFAULT '[]',  -- auto-indexing: every group or channel they were met in
  first_seen REAL NOT NULL DEFAULT 0, -- auto-indexing: when Blatbot first met them; 0 = made by hand
  told TEXT NOT NULL DEFAULT '',      -- auto-indexing: the record as {OWNER_FIRST} was last told it ('' = never)
  created_at REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS persons_merged ON persons(merged_into);
CREATE TABLE IF NOT EXISTS contacts (
  id TEXT PRIMARY KEY,
  person_id TEXT,                 -- NULL = unlinked: seen in traffic, not attached to anyone
  kind TEXT NOT NULL,              -- email | phone | telegram | imessage | name | other
  value TEXT NOT NULL,             -- normalised (the same normalisation as the old trust key)
  raw_value TEXT NOT NULL DEFAULT '',  -- exactly as entered/seen, never truncated
  source TEXT NOT NULL DEFAULT '',     -- manual | sync | traffic | migration
  last_seen REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL DEFAULT 0,
  UNIQUE(kind, value)
);
CREATE INDEX IF NOT EXISTS contacts_person ON contacts(person_id);
CREATE TABLE IF NOT EXISTS contact_kinds (
  kind TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  hint TEXT NOT NULL DEFAULT '',
  addable INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 0
);
"""

SCHEMA = (SCHEMA.replace("{OWNER_FIRST}", _OWNER_FIRST)   # the owner, named in a column comment
          .replace("{OPEN_STATES_SQL}", OPEN_STATES_SQL).replace("{TASK_WAITING}", TASK_WAITING_OWNER))

# Postgres gets the FINAL current shape directly (every column every sqlite
# ALTER/migrate step below would otherwise add), since a Postgres database
# only ever starts from the migration script's already-migrated data -- the
# ALTER-TABLE-if-column-missing dance and _migrate_person_keyed_tasks /
# _migrate_people_model below exist solely to carry an OLD sqlite file
# forward through this codebase's history; they do not apply to a database
# that starts empty and is filled by the migration script in one shot.
#
# task_fts is no longer an FTS5 virtual table: it is a normal table plus a
# generated tsvector column `doc` with a GIN index. query_tasks() branches on
# self._is_pg to query it with websearch_to_tsquery/ts_rank_cd instead of
# FTS5 MATCH/bm25 -- see the `_is_pg` branch there for the documented
# difference in ranking and matching behaviour.
SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS prepared_actions (
 source TEXT NOT NULL, item_key TEXT NOT NULL, request_id BIGINT NOT NULL UNIQUE,
 kind TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'preparing',
 created_at DOUBLE PRECISION NOT NULL, decided_at DOUBLE PRECISION,
 PRIMARY KEY(source, item_key)
);
CREATE INDEX IF NOT EXISTS prepared_actions_created ON prepared_actions(created_at);
CREATE INDEX IF NOT EXISTS prepared_actions_learning ON prepared_actions(source, kind, decided_at);

CREATE TABLE IF NOT EXISTS feed_items (
 source TEXT NOT NULL, item_key TEXT NOT NULL, first_seen DOUBLE PRECISION NOT NULL,
 title TEXT NOT NULL, PRIMARY KEY(source, item_key)
);
CREATE TABLE IF NOT EXISTS feed_state (
 source TEXT PRIMARY KEY, last_poll DOUBLE PRECISION, last_ok DOUBLE PRECISION,
 last_error TEXT NOT NULL DEFAULT '', last_new_at DOUBLE PRECISION,
 failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS feed_snapshots (
 source TEXT PRIMARY KEY, taken_at DOUBLE PRECISION NOT NULL, items_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS school_items (
 item_key TEXT PRIMARY KEY, state TEXT NOT NULL, request_id BIGINT, due_at DOUBLE PRECISION NOT NULL DEFAULT 0,
 updated_at DOUBLE PRECISION NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS threads (
  chat_id TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'idle',
  mode TEXT,
  meta_json TEXT,
  response_mode TEXT NOT NULL DEFAULT '',
  updated_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  session_key TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id BIGSERIAL PRIMARY KEY,
  chat_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  mode TEXT,
  text TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL,
  reply_to BIGINT,
  role TEXT,
  schedule_id BIGINT
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS inbox_events (
  id BIGSERIAL PRIMARY KEY,
  chat_id TEXT NOT NULL,
  source TEXT NOT NULL,
  source_event_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'message',
  mode TEXT NOT NULL,
  body TEXT NOT NULL,
  meta_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at DOUBLE PRECISION NOT NULL,
  started_at DOUBLE PRECISION,
  finished_at DOUBLE PRECISION,
  UNIQUE(source, source_event_id)
);
CREATE INDEX IF NOT EXISTS inbox_events_chat ON inbox_events(chat_id, status, id);
CREATE INDEX IF NOT EXISTS messages_reply_to ON messages(reply_to);
CREATE INDEX IF NOT EXISTS messages_schedule ON messages(schedule_id);
CREATE TABLE IF NOT EXISTS outbox (
  id BIGSERIAL PRIMARY KEY,
  chat_id TEXT NOT NULL,
  target TEXT NOT NULL,
  mode TEXT NOT NULL,
  text TEXT NOT NULL,
  meta_json TEXT NOT NULL DEFAULT '{}',
  kind TEXT NOT NULL DEFAULT 'reply',
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  not_before DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_at DOUBLE PRECISION NOT NULL,
  sent_at DOUBLE PRECISION,
  provider_message_id TEXT
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status, not_before, id);
CREATE INDEX IF NOT EXISTS outbox_recipient ON outbox(target, sent_at);
CREATE TABLE IF NOT EXISTS sent_episodes (
  outbox_id BIGINT NOT NULL,
  part TEXT NOT NULL DEFAULT '',
  episode TEXT NOT NULL,
  message_id BIGINT,
  kind TEXT NOT NULL DEFAULT '',
  thread TEXT NOT NULL DEFAULT '',
  stealth INTEGER NOT NULL DEFAULT 0,
  graph INTEGER NOT NULL DEFAULT 0,
  info_json TEXT NOT NULL DEFAULT '{}',
  at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY(outbox_id, part)
);
CREATE INDEX IF NOT EXISTS sent_episodes_message ON sent_episodes(message_id);
CREATE INDEX IF NOT EXISTS sent_episodes_thread ON sent_episodes(thread);
CREATE TABLE IF NOT EXISTS mail_ids (
  message_id TEXT PRIMARY KEY,
  root TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_links (
  thread_key TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (thread_key, chat_id)
);
CREATE TABLE IF NOT EXISTS requests (
  id BIGSERIAL PRIMARY KEY,
  chat_id TEXT NOT NULL,
  sender TEXT,
  sender_name TEXT,
  mode TEXT,
  subject TEXT,
  original_message TEXT NOT NULL,
  summary TEXT NOT NULL,
  scopes_json TEXT NOT NULL,
  prompt TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  state TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0,
  status_json TEXT,
  raw_output TEXT,
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  task_id BIGINT,
  inbound_id BIGINT,
  schedule_id BIGINT,
  schedule_kind TEXT NOT NULL DEFAULT '',
  origin_json TEXT NOT NULL DEFAULT '',
  named_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS requests_state ON requests(state);
CREATE INDEX IF NOT EXISTS requests_task_latest ON requests(task_id, id DESC);
CREATE TABLE IF NOT EXISTS tasks (
  id BIGSERIAL PRIMARY KEY,
  key TEXT NOT NULL DEFAULT '',
  display TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open',
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_key ON tasks(key, updated_at);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state, updated_at);
CREATE INDEX IF NOT EXISTS tasks_live_activity ON tasks(updated_at DESC, id)
  WHERE state IN {OPEN_STATES_SQL};
CREATE TABLE IF NOT EXISTS task_participants (
  task_id BIGINT NOT NULL,
  key TEXT NOT NULL,
  display TEXT NOT NULL,
  person_id TEXT NOT NULL DEFAULT '',
  seq BIGSERIAL,
  PRIMARY KEY (task_id, key)
);
CREATE INDEX IF NOT EXISTS task_participants_key ON task_participants(key);
CREATE INDEX IF NOT EXISTS task_participants_person ON task_participants(person_id);
CREATE TABLE IF NOT EXISTS people (
  person_id TEXT NOT NULL,
  key TEXT NOT NULL,
  display TEXT NOT NULL DEFAULT '',
  updated_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (person_id, key)
);
CREATE INDEX IF NOT EXISTS people_key ON people(key);
CREATE TABLE IF NOT EXISTS task_fts (
  task_id BIGINT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  people TEXT NOT NULL DEFAULT '',
  events TEXT NOT NULL DEFAULT '',
  requests TEXT NOT NULL DEFAULT '',
  dates TEXT NOT NULL DEFAULT '',
  doc tsvector GENERATED ALWAYS AS (
    to_tsvector('english', regexp_replace(
      coalesce(title,'') || ' ' || coalesce(summary,'') || ' ' || coalesce(people,'') || ' ' ||
      coalesce(events,'') || ' ' || coalesce(requests,'') || ' ' || coalesce(dates,''),
      '[^[:alnum:]]+', ' ', 'g'))
  ) STORED
);
CREATE INDEX IF NOT EXISTS task_fts_task ON task_fts(task_id);
CREATE INDEX IF NOT EXISTS task_fts_doc ON task_fts USING GIN(doc);
CREATE TABLE IF NOT EXISTS task_events (
  id BIGSERIAL PRIMARY KEY,
  task_id BIGINT NOT NULL,
  kind TEXT NOT NULL,
  chat_id TEXT,
  request_id BIGINT,
  text TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS task_events_task ON task_events(task_id, id);
CREATE TABLE IF NOT EXISTS task_origins (
  task_id BIGINT PRIMARY KEY,    -- the surface a task's first inbound came in on (console, telegram, email ...)
  mode TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
  id BIGSERIAL PRIMARY KEY,
  chat_id TEXT NOT NULL,
  task_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  kind TEXT NOT NULL,
  cron TEXT,
  run_at DOUBLE PRECISION,
  timezone TEXT NOT NULL DEFAULT 'America/New_York',
  scopes_json TEXT NOT NULL,
  report_mode TEXT NOT NULL DEFAULT 'always',
  state TEXT NOT NULL DEFAULT 'proposed',
  next_run DOUBLE PRECISION,
  last_run DOUBLE PRECISION,
  last_request_id BIGINT,
  run_count INTEGER NOT NULL DEFAULT 0,
  max_runs INTEGER NOT NULL DEFAULT 20,
  deadline DOUBLE PRECISION,
  notes TEXT NOT NULL DEFAULT '[]',
  revision INTEGER NOT NULL DEFAULT 0,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  last_outcome TEXT NOT NULL DEFAULT '',
  cadence_kind TEXT NOT NULL DEFAULT '',
  cadence_json TEXT NOT NULL DEFAULT '{}',
  report_every_time INTEGER NOT NULL DEFAULT 0,
  until DOUBLE PRECISION,
  origin_mode TEXT NOT NULL DEFAULT '',
  origin_chat_id TEXT NOT NULL DEFAULT '',
  last_note TEXT NOT NULL DEFAULT '',
  failure_reset_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  retry_at DOUBLE PRECISION,
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS schedules_due ON schedules(state, next_run);
CREATE TABLE IF NOT EXISTS schedule_runs (
  id BIGSERIAL PRIMARY KEY,
  schedule_id BIGINT NOT NULL,
  request_id BIGINT,
  started_at DOUBLE PRECISION NOT NULL,
  finished_at DOUBLE PRECISION,
  complete INTEGER NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL DEFAULT '',
  result_line TEXT NOT NULL DEFAULT '',
  final_status TEXT NOT NULL DEFAULT '',
  denied_json TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '',
  changed INTEGER NOT NULL DEFAULT 0,
  cost_usd DOUBLE PRECISION,
  failure_class TEXT NOT NULL DEFAULT '',
  failure_reason TEXT NOT NULL DEFAULT '',
  reset_at DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS schedule_runs_schedule ON schedule_runs(schedule_id, id);
CREATE TABLE IF NOT EXISTS persons (
  id TEXT PRIMARY KEY,
  display TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '',
  scopes TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '',
  merged_into TEXT,
  met_in TEXT NOT NULL DEFAULT '[]',
  first_seen DOUBLE PRECISION NOT NULL DEFAULT 0,
  told TEXT NOT NULL DEFAULT '',
  created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS persons_merged ON persons(merged_into);
CREATE TABLE IF NOT EXISTS contacts (
  id TEXT PRIMARY KEY,
  person_id TEXT,
  kind TEXT NOT NULL,
  value TEXT NOT NULL,
  raw_value TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  last_seen DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  updated_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  UNIQUE(kind, value)
);
CREATE INDEX IF NOT EXISTS contacts_person ON contacts(person_id);
CREATE TABLE IF NOT EXISTS roles (
  name TEXT PRIMARY KEY, scopes TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '', updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trust (
  key TEXT PRIMARY KEY, person TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '', scopes TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '', updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS synced_people (
  key TEXT PRIMARY KEY, person TEXT NOT NULL DEFAULT '',
  channels TEXT NOT NULL DEFAULT '[]', last_seen DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
  name TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '',
  updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contact_kinds (
  kind TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  hint TEXT NOT NULL DEFAULT '',
  addable BOOLEAN NOT NULL DEFAULT true,
  sort_order INTEGER NOT NULL DEFAULT 0
);
"""
SCHEMA_PG = SCHEMA_PG.replace("{OPEN_STATES_SQL}", OPEN_STATES_SQL)

# The ways a person can be reached, in console display order. Lives in the
# contact_kinds table (seeded here if empty) so the console API reads it from
# the database instead of a hard-coded list; see Store.contact_kinds().
_CONTACT_KINDS_SEED = [
    ("email", "Email", "name@example.com", True, 0),
    ("phone", "Phone", "+1 555 010 0001", True, 1),
    ("telegram", "Telegram", "Telegram user id (digits)", True, 2),
    ("telegram_username", "Telegram username", "@username", True, 2),
    ("imessage", "iMessage", "phone or Apple ID email", True, 3),
    ("other", "Other", "handle", True, 4),
    ("name", "Name", "", False, 5),
]

TASK_MEMORY_AGE = 21 * 24 * 3600    # finished tasks older than this are not shown
OPEN_STATES = ("open", TASK_WAITING_OWNER, "running")

# The chat a task started in (its first event's chat), as a correlated subquery on `t`.
_HOME_CHAT_SQL = ("(SELECT h.chat_id FROM task_events h WHERE h.task_id=t.id "
                  "AND COALESCE(h.chat_id,'')<>'' ORDER BY h.id LIMIT 1)")


def _task_text(text: Any) -> str:
    """A task title or summary in the person's own words: never the bridge's group routing
    label or its policy lines, including a label cut off before its closing bracket."""
    from . import ownertext
    from . import cleantext
    out = " ".join(ownertext.scrub(ownertext.strip_group_tag(str(text or "")), ids=False).split())
    out = re.sub(r"^\s*\[(?:telegram|imessage|sms|whatsapp) group:[^\]]*\]\s*", "", out, flags=re.I).strip()
    # A secret someone typed never lands in a title or summary, and the reply header or image wrapper
    # of a message is not part of what it is called.
    return cleantext.clean_text(out).replace("\n", " ").strip()


def _cut_words(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters at a word boundary, never mid-word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if text[limit:limit + 1].strip():
        cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return cut.rstrip(" ,;:-")


@dataclass
class Person:
    """One human, however they reached us: a contact id plus every email, phone and
    name we know for them. Built from the Inkbox contact record on each message."""
    person_id: str          # contact id, or "" when the sender is unknown
    display: str
    keys: List[str]         # normalized, deduplicated, primary first

    @classmethod
    def from_contact(cls, contact: Optional[Dict[str, Any]], sender: str = "",
                     name: str = "") -> "Person":
        contact = contact if isinstance(contact, dict) else {}
        raw: List[str] = [sender]
        raw += [str(x) for x in (contact.get("emails") or [])]
        raw += [str(x) for x in (contact.get("phones") or [])]
        display = name or str(contact.get("name") or "").strip() or sender
        if display and "@" not in display and not any(ch.isdigit() for ch in display):
            raw.append(display)  # a real name is a key too
        keys: List[str] = []
        for r in raw:
            k = task_key(r)
            if k and k not in keys:
                keys.append(k)
        return cls(person_id=str(contact.get("id") or ""), display=display, keys=keys)


from . import graphmem

logger = logging.getLogger(__name__)

# Status keys an ask card keeps about itself (askcard.SUMMARIES_KEY, askcard.MORE_SENT_KEY): set_state keeps
# them when a request's status is replaced.
CARD_KEPT_KEYS = ("card_summaries", "card_more_sent")
# Status keys about where the conversation about a request is (ownerroute.OWNER_CHAT: the chat of his
# latest message on it): kept the same way, so a run's new status never moves it back.
ROUTE_KEPT_KEYS = ("owner_chat",)
# The waiting ask a request answers again (manager.close_waiting_it_answered reads it when its run ends): kept the
# same way, so the run's own status at the end never drops it.
SETTLES_KEPT_KEYS = ("settles_waiting",)
# The arriving item an offer on the held card is about (limithold.HELD_FROM): the card names it after it was run too.
HELD_KEPT_KEYS = ("held_from",)
# That a restart carried the request on, and when it was asked for (carryon.KEY): read when its answer goes out, after the
# run's own status is in.
CARRY_KEPT_KEYS = ("carried_on",)
# A lookup answered from public sources alone stays marked as one: it never asks the owner, and it counts toward the
# asker's hourly lookups after it ends (gate/publicread.py KEY).
PUBLIC_KEPT_KEYS = ("public_read",)
# Which step of which goal a request is (goalwork.start_event): the run's own status replaces the request's at every hold
# and at its end, and without this the resumed run is no longer a goal's step and its end never reaches the goal.
GOAL_KEPT_KEYS = ("goal_event",)
KEPT_KEYS = (CARD_KEPT_KEYS + ROUTE_KEPT_KEYS + SETTLES_KEPT_KEYS + HELD_KEPT_KEYS + CARRY_KEPT_KEYS
             + PUBLIC_KEPT_KEYS + GOAL_KEPT_KEYS)


class TaskRequired(RuntimeError):
    """Raised when a request would be created without a task. The gateway
    enforces that every request is written to a task; this is the backstop."""


def task_key(raw: str) -> str:
    """Normalize a counterpart identifier so email, phone and name variants collide."""
    v = (raw or "").strip().lower()
    if "@" in v:
        return v
    digits = "".join(ch for ch in v if ch.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return " ".join(v.split())


_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def extract_dates(text: str, anchor: Optional[float] = None) -> List[str]:
    """Pull calendar dates out of free text as ISO strings (YYYY-MM-DD), in text order.

    Understands 9/22, 9/22/26, 2026-09-22, Sep 22, September 22 2026, Tue 9/22.
    Two-digit and missing years resolve to the anchor's year."""
    import re
    from datetime import datetime
    year = datetime.fromtimestamp(anchor or time.time()).year
    found: List[Any] = []  # (position, iso)
    t = text or ""
    for m in re.finditer(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", t):
        found.append((m.start(), f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"))
    for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t):
        mo, d, y = int(m[1]), int(m[2]), m[3]
        if 1 <= mo <= 12 and 1 <= d <= 31:
            yy = int(y) if y else year
            if yy < 100:
                yy += 2000
            found.append((m.start(), f"{yy:04d}-{mo:02d}-{d:02d}"))
    for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b", t, re.I):
        mo = _MONTHS[m[1].lower()[:3]]
        d = int(m[2])
        yy = int(m[3]) if m[3] else year
        if 1 <= d <= 31:
            found.append((m.start(), f"{yy:04d}-{mo:02d}-{d:02d}"))
    out: List[str] = []
    for _, iso in sorted(found):
        if iso not in out:
            out.append(iso)
    return out


def _fts_query(text: str) -> str:
    """Turn free text into an FTS5 query: quoted phrases kept, OR honoured, every
    other word required, with prefix matching so 'cater' finds 'caterer'."""
    import re
    parts: List[str] = []
    for tok in re.findall(r'"[^"]+"|\S+', text or ""):
        if tok.startswith('"') and tok.endswith('"') and len(tok) > 2:
            parts.append(tok)
        elif tok.upper() == "OR":
            parts.append("OR")
        else:
            w = re.sub(r"[^\w@.'-]", "", tok)
            if len(w) > 1:
                parts.append('"' + w.replace('"', '') + '"*')
    return " ".join(parts) or '""'


def _pg_tsquery(text: str) -> str:
    """The same search as _fts_query, written as a Postgres tsquery: quoted phrases
    kept, OR honoured, every other word required, each word matched as a prefix. Text
    is indexed with punctuation turned into spaces, so an address such as eve@venue.example
    is the words eve, venue, example in order, and a search for venue.example finds it."""
    import re
    terms: List[str] = []
    pending_or = False
    for tok in re.findall(r'"[^"]+"|\S+', text or ""):
        if tok.upper() == "OR" and terms:
            pending_or = True
            continue
        words = [w for w in re.split(r"[^0-9A-Za-z\u00C0-\uFFFF]+", tok) if w]
        if not words:
            continue
        quoted = tok.startswith('"') and tok.endswith('"') and len(tok) > 2
        if quoted:
            term = "(" + " <-> ".join(words) + ")"
        else:
            if len("".join(words)) < 2:
                continue
            term = "(" + " <-> ".join(words[:-1] + [words[-1] + ":*"]) + ")"
        if terms:
            terms.append("|" if pending_or else "&")
        terms.append(term)
        pending_or = False
    return " ".join(terms)


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 48 * 3600:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Request:
    id: int
    chat_id: str
    sender: str
    sender_name: str
    mode: str
    subject: str
    original_message: str
    summary: str
    scopes: List[str]
    prompt: str
    prompt_sha256: str
    state: str
    revision: int
    status: Optional[Dict[str, Any]]
    raw_output: Optional[str]
    created_at: float
    updated_at: float
    inbound_id: Optional[int] = None
    schedule_id: Optional[int] = None
    schedule_kind: str = ""
    origin: Dict[str, Any] = field(default_factory=dict)            # where it was asked (gate/destination.py)
    named: List[Dict[str, Any]] = field(default_factory=list)       # the places the owner named for it

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Request":
        return cls(
            id=r["id"], chat_id=r["chat_id"], sender=r["sender"] or "",
            sender_name=r["sender_name"] or "", mode=r["mode"] or "",
            subject=r["subject"] or "", original_message=r["original_message"],
            summary=r["summary"], scopes=json.loads(r["scopes_json"]),
            prompt=r["prompt"], prompt_sha256=r["prompt_sha256"], state=r["state"],
            revision=r["revision"],
            status=json.loads(r["status_json"]) if r["status_json"] else None,
            raw_output=r["raw_output"], created_at=r["created_at"], updated_at=r["updated_at"],
            inbound_id=(int(r["inbound_id"]) if "inbound_id" in r.keys() and r["inbound_id"] else None),
            schedule_id=(int(r["schedule_id"]) if "schedule_id" in r.keys() and r["schedule_id"] else None),
            schedule_kind=(str(r["schedule_kind"] or "") if "schedule_kind" in r.keys() else ""),
            origin=json.loads((r["origin_json"] if "origin_json" in r.keys() else "") or "{}"),
            named=json.loads((r["named_json"] if "named_json" in r.keys() else "") or "[]"),
        )


# Schedule kinds whose firing runs code instead of a model request: the scheduler owns their
# clock, but they are never proposed, never approved, never send a notice of their own, and
# store.schedules() leaves them out. "watch": one watched source's poll (feeds.py). "goals": the
# scheduled check on every open goal (goalbeat.GoalCheck); exactly one exists.
WATCH_TIMER = "watch"
GOAL_TIMER = "goals"
SYSTEM_TIMER_KINDS = (WATCH_TIMER, GOAL_TIMER)


@dataclass
class Schedule:
    id: int
    chat_id: str
    task_id: int
    title: str
    prompt: str
    prompt_sha256: str
    kind: str
    cron: str
    run_at: Optional[float]
    timezone: str
    scopes: List[str]
    report_mode: str
    state: str
    next_run: Optional[float]
    last_run: Optional[float]
    last_request_id: Optional[int]
    run_count: int
    max_runs: int
    deadline: Optional[float]
    notes: List[str]
    revision: int
    consecutive_failures: int
    last_outcome: str
    cadence_kind: str
    cadence: Dict[str, Any]
    report_every_time: bool
    until: Optional[float]
    origin_mode: str
    origin_chat_id: str
    last_note: str
    failure_reset_at: float
    retry_at: Optional[float]
    created_at: float
    updated_at: float

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Schedule":
        return cls(
            failure_reset_at=float(r["failure_reset_at"] or 0), retry_at=r["retry_at"],
            id=int(r["id"]), chat_id=str(r["chat_id"]), task_id=int(r["task_id"]),
            title=str(r["title"]), prompt=str(r["prompt"]), prompt_sha256=str(r["prompt_sha256"]),
            kind=str(r["kind"]), cron=str(r["cron"] or ""),
            run_at=float(r["run_at"]) if r["run_at"] is not None else None,
            timezone=str(r["timezone"]), scopes=json.loads(r["scopes_json"] or "[]"),
            report_mode=str(r["report_mode"]), state=str(r["state"]),
            next_run=float(r["next_run"]) if r["next_run"] is not None else None,
            last_run=float(r["last_run"]) if r["last_run"] is not None else None,
            last_request_id=int(r["last_request_id"]) if r["last_request_id"] else None,
            run_count=int(r["run_count"]), max_runs=int(r["max_runs"]),
            deadline=float(r["deadline"]) if r["deadline"] is not None else None,
            notes=list(json.loads(r["notes"] or "[]")), revision=int(r["revision"]),
            consecutive_failures=int(r["consecutive_failures"]), last_outcome=str(r["last_outcome"] or ""),
            cadence_kind=str(r["cadence_kind"] or "") if "cadence_kind" in r.keys() else "",
            cadence=json.loads(r["cadence_json"] or "{}") if "cadence_json" in r.keys() else {},
            report_every_time=bool(r["report_every_time"]) if "report_every_time" in r.keys() and r["report_every_time"] is not None else False,
            until=float(r["until"]) if "until" in r.keys() and r["until"] is not None else None,
            origin_mode=str(r["origin_mode"] or "") if "origin_mode" in r.keys() else "",
            origin_chat_id=str(r["origin_chat_id"] or "") if "origin_chat_id" in r.keys() else "",
            last_note=str(r["last_note"] or "") if "last_note" in r.keys() else "",
            created_at=float(r["created_at"]), updated_at=float(r["updated_at"]),
        )


class DirectGrantError(PermissionError, ValueError):
    """A permission was offered to a person instead of to a role."""


def role_names(value: Any) -> List[str]:
    """The roles held by one trust row. A person can hold several; they are kept in the
    one `role` column separated by commas."""
    out: List[str] = []
    for part in str(value or "").split(","):
        name = " ".join(part.split()).lower()
        if name and name not in out:
            out.append(name)
    return out


def held_role_names(person: Any) -> List[str]:
    """Every role one person holds: the ones given by hand (their role text) and, after those, any held through a
    group chat bound to a role (gate/chatroles.py; "chat_roles" on a person from get_person/list_people, worked out
    from who is in the chat, never written into the role text). Use role_names(person["role"]) to change roles."""
    names = role_names((person or {}).get("role"))
    for name in (person or {}).get("chat_roles") or []:
        n = " ".join(str(name or "").split()).lower()
        if n and n not in names:
            names.append(n)
    return names


def _trust_key(value: str) -> str:
    """One handle, normalised. A phone is its digits, anything else is lowercase text, so
    the same person matches whether they arrive as +1 (555) 010-0001 or 15550100001."""
    v = " ".join(str(value or "").split()).lower()
    digits = re.sub(r"\D", "", v)
    if len(digits) >= 10 and not any(c.isalpha() for c in v):
        return digits[-10:]
    return v


# The schedule columns a page shows (its state, its name and words, when and how it runs). A change to one is
# announced (notify_change("schedule")) so the console re-reads it; the bookkeeping a code timer writes on
# every poll (last_run, run_count, next_run) is not, or a watch timer would announce itself all day.
SCHEDULE_SHOWN_COLUMNS = frozenset({
    "state", "title", "prompt", "kind", "cron", "run_at", "timezone", "scopes_json", "report_mode",
    "cadence_kind", "cadence_json", "report_every_time", "until", "deadline", "max_runs", "retry_at"})


# Both database paths create the timer table after their core schema. Keeping it
# separate lets the gate start normally if only the timer table cannot be made.
FOLLOWUPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS followups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  request_id INTEGER NOT NULL,
  chat_id TEXT NOT NULL,
  requester TEXT NOT NULL,
  scopes_json TEXT NOT NULL,
  due_at REAL NOT NULL,
  note TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at REAL NOT NULL,
  fired_at REAL,
  result TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS followups_due ON followups(status, due_at);
"""

FOLLOWUPS_SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS followups (
  id BIGSERIAL PRIMARY KEY,
  task_id BIGINT NOT NULL,
  request_id BIGINT NOT NULL,
  chat_id TEXT NOT NULL,
  requester TEXT NOT NULL,
  scopes_json TEXT NOT NULL,
  due_at DOUBLE PRECISION NOT NULL,
  note TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at DOUBLE PRECISION NOT NULL,
  fired_at DOUBLE PRECISION,
  result TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS followups_due ON followups(status, due_at);
"""


# Texts the owner asked to keep word for word (gate/savedtexts.py). Created after the core schema on
# both backends, like the timer table above, so the gate still starts if only this table fails.
# saved_text_shares: the roles the owner let use one saved text (a live text only: a retired one is shared
# with nobody); saved_text_share_audit: every share and take-back, who asked and when, undoable.
SAVED_TEXTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_texts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  retired_at REAL
);
CREATE INDEX IF NOT EXISTS saved_texts_title ON saved_texts(retired_at, title);
CREATE TABLE IF NOT EXISTS saved_text_shares (
  text_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  shared_at REAL NOT NULL,
  asked_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (text_id, role)
);
CREATE TABLE IF NOT EXISTS saved_text_share_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  changed_at REAL NOT NULL,
  asked_by TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  text_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  undoes INTEGER,
  undone_by INTEGER
);
"""

SAVED_TEXTS_SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS saved_texts (
  id BIGSERIAL PRIMARY KEY,
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  retired_at DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS saved_texts_title ON saved_texts(retired_at, title);
CREATE TABLE IF NOT EXISTS saved_text_shares (
  text_id BIGINT NOT NULL,
  role TEXT NOT NULL,
  shared_at DOUBLE PRECISION NOT NULL,
  asked_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (text_id, role)
);
CREATE TABLE IF NOT EXISTS saved_text_share_audit (
  id BIGSERIAL PRIMARY KEY,
  changed_at DOUBLE PRECISION NOT NULL,
  asked_by TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  text_id BIGINT NOT NULL,
  role TEXT NOT NULL,
  undoes BIGINT,
  undone_by BIGINT
);
"""

# Words that say nothing about which saved text a message means.
_SAVED_STOPWORDS = frozenset((
    "the a an and or of to in on at for from with about that this these those what was were is are be been it its "
    "my me you your our i we he him his she her they them their there here can could would should will just "
    "please did does do done have has had how when where which who whom whose why not no yes any some all "
    "text message sent send said saying wrote write written memory remember remembered saved save exact exactly "
    "word wording one ones").split())


def _saved_words(query: str) -> List[str]:
    out: List[str] = []
    for w in re.findall(r"\w+", str(query or "").lower()):
        if len(w) >= 3 and w not in _SAVED_STOPWORDS and w not in out:
            out.append(w)
    return out


def _saved_title_key(title: str) -> str:
    return " ".join(str(title or "").split()).lower()


# Where a task started: the surface of the first message someone typed into it (task_origins). A request alone does
# not count: code changes and other work started over the console's API by a program carry mode "console" too.
TASK_STARTED_FROM_SQL = "(SELECT o.mode FROM task_origins o WHERE o.task_id=tasks.id)=?"

class Store:
    def __init__(self, path: str):
        self._is_pg = is_postgres_target(path)
        if self._is_pg:
            self._db = PGConnection(path)
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        # Long-term memory is one shared graph; a fact's readers are decided by the chats
        # its supporting messages came from: each item's chat is confirmed against this store's
        # rows from the item itself (gate/memorigin.py), never by its row number alone.
        from . import memorigin
        memorigin.set_store(self)
        graphmem.set_mark_handler(self.mark_learned)
        from . import brainaccess
        brainaccess.set_team_chats_lookup(self.team_memory_chats)
        brainaccess.set_bound_lookup(self.bound_chat_members)
        brainaccess.set_note_shares_lookup(self.note_shares)
        brainaccess.set_text_shares_lookup(self.text_share_roles)
        from . import brainoverrides
        brainoverrides.set_person_chats_lookup(self.memory_chats_for_person)
        self.followups_available = True
        self.saved_texts_available = True
        self.waits_available = False
        # The commander's two verified handles. Set once by the manager via
        # set_approver_handles() after it reads the environment/config; the
        # store itself never reads the environment and never logs these values.
        self._approver_telegram_id: str = ""
        self._approver_phone: str = ""
        self._have_tables: set = set()
        with self._lock:
            if self._is_pg:
                # Postgres always gets the final current shape in one shot --
                # see SCHEMA_PG's docstring-comment above for why the
                # ALTER-TABLE-if-missing dance and the two one-time sqlite
                # migrations below (_migrate_person_keyed_tasks,
                # _migrate_people_model) do not apply here: those migrate an
                # OLD SQLITE FILE's shape forward, and the live Postgres
                # database was always filled by the migration script already
                # in the current shape for those tables.
                #
                # The schedule-cadence rework is different: the live Postgres
                # database already has `schedules` and `messages` in the
                # shape from BEFORE this rework shipped, and SCHEMA_PG's
                # CREATE TABLE IF NOT EXISTS leaves an already-existing table
                # untouched -- it does not add columns to it. So this one
                # needs the same ALTER-COLUMN-IF-NOT-EXISTS treatment as the
                # sqlite branch below, just spelled the Postgres way (which
                # supports IF NOT EXISTS directly on ADD COLUMN, so no
                # PRAGMA-table_info-style existence check is needed first).
                # Idempotent: a brand-new database already has every column
                # from SCHEMA_PG above, so every ADD COLUMN here is a no-op
                # for it, and running this twice changes nothing either way.
                # The columns go on BEFORE SCHEMA_PG: SCHEMA_PG also creates an index
                # on messages(schedule_id), which fails on an old-shape table. IF
                # EXISTS on the table keeps this a no-op for a brand-new database.
                # Only when a column is actually missing: ALTER TABLE takes an exclusive
                # lock even when it has nothing to add, and would wait on any other
                # open connection at every start-up.
                have = {(r["table_name"], r["column_name"]) for r in self._db.execute(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name IN "
                    "('schedules', 'messages', 'threads', 'requests')")}
                tables = {t for t, _ in have}
                for table, column, ddl in (
                    ("schedules", "cadence_kind", "TEXT NOT NULL DEFAULT ''"),
                    ("schedules", "cadence_json", "TEXT NOT NULL DEFAULT '{}'"),
                    ("schedules", "report_every_time", "INTEGER NOT NULL DEFAULT 0"),
                    ("schedules", "until", "DOUBLE PRECISION"),
                    ("schedules", "origin_mode", "TEXT NOT NULL DEFAULT ''"),
                    ("schedules", "origin_chat_id", "TEXT NOT NULL DEFAULT ''"),
                    ("schedules", "last_note", "TEXT NOT NULL DEFAULT ''"),
                    ("messages", "schedule_id", "BIGINT"),
                    # Per-chat response mode for group conversations (natural | mention |
                    # silent); see roommode.py. Empty string means unset -- resolved by
                    # roommode.effective_mode(), not by this column's own default.
                    ("threads", "response_mode", "TEXT NOT NULL DEFAULT ''"),
                    # Where a request was asked and the places the owner named for it (gate/destination.py).
                    ("requests", "origin_json", "TEXT NOT NULL DEFAULT ''"),
                    ("requests", "named_json", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if table in tables and (table, column) not in have:
                        self._db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}")
                self._db.executescript(SCHEMA_PG)
                self._migrate_schedule_cadence_model()
                self._seed_contact_kinds_locked()
                self._db.commit()
            else:
                self._db.executescript(SCHEMA)
                cols = {r["name"] for r in self._db.execute("PRAGMA table_info(requests)")}
                if "task_id" not in cols:
                    self._db.execute("ALTER TABLE requests ADD COLUMN task_id INTEGER")
                if "inbound_id" not in cols:
                    self._db.execute("ALTER TABLE requests ADD COLUMN inbound_id INTEGER")
                if "schedule_id" not in cols:
                    self._db.execute("ALTER TABLE requests ADD COLUMN schedule_id INTEGER")
                if "schedule_kind" not in cols:
                    self._db.execute("ALTER TABLE requests ADD COLUMN schedule_kind TEXT NOT NULL DEFAULT ''")
                for column in ("origin_json", "named_json"):
                    if column not in cols:
                        self._db.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
                mcols = {r["name"] for r in self._db.execute("PRAGMA table_info(messages)")}
                if "reply_to" not in mcols:
                    # Every outbound is linked to the inbound it answers and typed ack|answer,
                    # so "one answer per message" can be enforced, not just intended.
                    self._db.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")
                    self._db.execute("ALTER TABLE messages ADD COLUMN role TEXT")
                    self._db.execute("CREATE INDEX IF NOT EXISTS messages_reply_to ON messages(reply_to)")
                if "schedule_id" not in mcols:
                    # Tags an outbound schedule notice with the schedule it is about, so a
                    # bare reply on that thread can be understood as answering that schedule.
                    self._db.execute("ALTER TABLE messages ADD COLUMN schedule_id INTEGER")
                    self._db.execute("CREATE INDEX IF NOT EXISTS messages_schedule ON messages(schedule_id)")
                thcols = {r["name"] for r in self._db.execute("PRAGMA table_info(threads)")}
                if "response_mode" not in thcols:
                    # Per-chat response mode for group conversations (natural | mention |
                    # silent); see roommode.py. Empty string means unset -- resolved by
                    # roommode.effective_mode(), not by this column's own default.
                    self._db.execute("ALTER TABLE threads ADD COLUMN response_mode TEXT NOT NULL DEFAULT ''")
                scols = {r["name"] for r in self._db.execute("PRAGMA table_info(schedules)")}
                for col, ddl in (
                    ("cadence_kind", "ALTER TABLE schedules ADD COLUMN cadence_kind TEXT NOT NULL DEFAULT ''"),
                    ("cadence_json", "ALTER TABLE schedules ADD COLUMN cadence_json TEXT NOT NULL DEFAULT '{}'"),
                    ("report_every_time", "ALTER TABLE schedules ADD COLUMN report_every_time INTEGER NOT NULL DEFAULT 0"),
                    ("until", "ALTER TABLE schedules ADD COLUMN until REAL"),
                    ("origin_mode", "ALTER TABLE schedules ADD COLUMN origin_mode TEXT NOT NULL DEFAULT ''"),
                    ("origin_chat_id", "ALTER TABLE schedules ADD COLUMN origin_chat_id TEXT NOT NULL DEFAULT ''"),
                    ("last_note", "ALTER TABLE schedules ADD COLUMN last_note TEXT NOT NULL DEFAULT ''"),
                ):
                    if col not in scols:
                        self._db.execute(ddl)
                tcols = {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}
                if "summary" not in tcols:
                    self._db.execute("ALTER TABLE tasks ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
                pcols = {r["name"] for r in self._db.execute("PRAGMA table_info(task_participants)")}
                if "person_id" not in pcols:
                    self._db.execute("ALTER TABLE task_participants ADD COLUMN person_id TEXT NOT NULL DEFAULT ''")
                self._db.execute("CREATE INDEX IF NOT EXISTS task_participants_person ON task_participants(person_id)")
                self._migrate_person_keyed_tasks()
                self._migrate_people_model()
                self._migrate_schedule_cadence_model()
                self._seed_contact_kinds_locked()
                self._db.commit()
            # Durable routing ownership prevents another run from replaying this inbound.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS run_messages ("
                "message_id BIGINT PRIMARY KEY, request_id BIGINT NOT NULL)")
            self._db.execute("CREATE INDEX IF NOT EXISTS run_messages_request ON run_messages(request_id, message_id)")
            # Failure metadata is additive for both existing SQLite and Postgres stores.
            for table, columns in {
                "messages": {"context_json": "TEXT NOT NULL DEFAULT '{}'"},
                "schedules": {"failure_reset_at": "DOUBLE PRECISION NOT NULL DEFAULT 0",
                              "retry_at": "DOUBLE PRECISION"},
                "schedule_runs": {"failure_class": "TEXT NOT NULL DEFAULT ''",
                                  "failure_reason": "TEXT NOT NULL DEFAULT ''",
                                  "reset_at": "DOUBLE PRECISION"},
                # Auto-indexing (peopleindex.py): where someone was met, when, and what
                # The owner was last told about their record.
                "persons": {"met_in": "TEXT NOT NULL DEFAULT '[]'",
                            "first_seen": "DOUBLE PRECISION NOT NULL DEFAULT 0",
                            "told": "TEXT NOT NULL DEFAULT ''",
                            # Names from Apple Contacts (contactnames.py): where the display
                            # name came from ('hand' | 'apple' | 'platform' | ''), the other
                            # names kept so search still finds them, the Contacts name and
                            # the handles it matched, and when.
                            "display_source": "TEXT NOT NULL DEFAULT ''",
                            "alt_names": "TEXT NOT NULL DEFAULT '[]'",
                            "contact_name": "TEXT NOT NULL DEFAULT ''",
                            "contact_handles": "TEXT NOT NULL DEFAULT '[]'",
                            "contact_matched_at": "DOUBLE PRECISION NOT NULL DEFAULT 0"},
            }.items():
                if self._is_pg:
                    have = {r["column_name"] for r in self._db.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=current_schema() AND table_name=?", (table,))}
                else:
                    have = {r["name"] for r in self._db.execute(f"PRAGMA table_info({table})")}
                for column, ddl in columns.items():
                    if column not in have:
                        self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            if self._is_pg:
                self._db.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS waiting_on TEXT NOT NULL DEFAULT ''")
                self._db.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS display_title TEXT NOT NULL DEFAULT ''")
                self._db.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS title_by TEXT NOT NULL DEFAULT ''")
            elif "waiting_on" not in {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}:
                self._db.execute("ALTER TABLE tasks ADD COLUMN waiting_on TEXT NOT NULL DEFAULT ''")
            if not self._is_pg and "display_title" not in {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}:
                self._db.execute("ALTER TABLE tasks ADD COLUMN display_title TEXT NOT NULL DEFAULT ''")
            if not self._is_pg and "title_by" not in {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}:
                self._db.execute("ALTER TABLE tasks ADD COLUMN title_by TEXT NOT NULL DEFAULT ''")
            # A task's metadata (gate/task.py). Looked for first: ALTER TABLE takes an exclusive lock.
            if self._is_pg:
                task_columns = {r["column_name"] for r in self._db.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema=current_schema() AND table_name='tasks'")}
            else:
                task_columns = {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}
            if "meta_json" not in task_columns:
                self._db.execute("ALTER TABLE tasks ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'")
            self._db.execute("CREATE INDEX IF NOT EXISTS messages_recent ON messages(created_at DESC, id DESC)")
            self._db.execute("CREATE INDEX IF NOT EXISTS requests_task_latest ON requests(task_id, id DESC)")
            self._db.commit()
            # A failed inbox upgrade must still leave the gate able to take messages.
            try:
                if self._is_pg:
                    have = {r["column_name"] for r in self._db.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=current_schema() AND table_name='inbox_events'")}
                else:
                    have = {r["name"] for r in self._db.execute("PRAGMA table_info(inbox_events)")}
                if "kind" not in have:
                    self._db.execute(
                        "ALTER TABLE inbox_events ADD COLUMN kind TEXT NOT NULL DEFAULT 'message'")
                if "lane" not in have:
                    # One inbox per person: the lane is the record a chat is written to, so
                    # the owner's iMessage, Telegram and email, and timers on his thread,
                    # share one worker. Older rows keep their chat as their lane.
                    self._db.execute("ALTER TABLE inbox_events ADD COLUMN lane TEXT NOT NULL DEFAULT ''")
                    self._db.execute("UPDATE inbox_events SET lane=chat_id WHERE lane=''")
                    self._db.execute(
                        "CREATE INDEX IF NOT EXISTS inbox_events_lane ON inbox_events(lane, status, id)")
                self._db.commit()
            except Exception as exc:
                self._db.rollback()
                logging.getLogger(__name__).warning("[inbox] kind upgrade unavailable: %s", exc)
            # A timer table failure must not prevent ordinary requests from starting.
            try:
                self._db.executescript(FOLLOWUPS_SCHEMA_PG if self._is_pg else FOLLOWUPS_SCHEMA)
                # kind: '' for a timer a run set itself; 'remind' and 'checkback' for the
                # ones the gate sets on its own (manager._arm_auto_followup).
                if self._is_pg:
                    have_kind = self._db.execute(
                        "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                        "AND table_name='followups' AND column_name='kind'").fetchone()
                    if not have_kind:
                        self._db.execute("ALTER TABLE followups ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT ''")
                else:
                    cols = {r["name"] for r in self._db.execute("PRAGMA table_info(followups)")}
                    if "kind" not in cols:
                        self._db.execute("ALTER TABLE followups ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
                self._db.commit()
            except Exception as exc:
                self.followups_available = False
                try:
                    self._db.rollback()
                except Exception:
                    pass
                logging.getLogger(__name__).warning("[gate] follow-up storage unavailable: %s", exc)
            # Saved texts: a failure here must not stop the gate taking messages.
            try:
                self._db.executescript(SAVED_TEXTS_SCHEMA_PG if self._is_pg else SAVED_TEXTS_SCHEMA)
                # graph_at: when the memory graph accepted the text as its episode text-<id> (gate/savedtexts.py);
                # NULL until then, so `savedtexts graph-sync` writes exactly the ones it does not have yet.
                if self._is_pg:
                    self._db.execute("ALTER TABLE saved_texts ADD COLUMN IF NOT EXISTS graph_at DOUBLE PRECISION")
                else:
                    cols = {r["name"] for r in self._db.execute("PRAGMA table_info(saved_texts)")}
                    if "graph_at" not in cols:
                        self._db.execute("ALTER TABLE saved_texts ADD COLUMN graph_at REAL")
                self._db.commit()
                self.saved_texts_available = True
            except Exception as exc:
                self.saved_texts_available = False
                try:
                    self._db.rollback()
                except Exception:
                    pass
                logging.getLogger(__name__).warning("[gate] saved-text storage unavailable: %s", exc)
            # What waits on what (gate/deps.py): a new table on both backends, made here like the two above,
            # so a failure leaves the gate taking messages with nothing held.
            try:
                from . import deps as _deps
                self._db.executescript(_deps.SCHEMA_PG if self._is_pg else _deps.SCHEMA)
                self._db.commit()
                self.waits_available = True
            except Exception as exc:
                self.waits_available = False
                try:
                    self._db.rollback()
                except Exception:
                    pass
                logging.getLogger(__name__).warning("[gate] wait storage unavailable: %s", exc)
            # Presses of Send on an email's card (gate/sendpress.py): with no table, no email goes out.
            try:
                from . import sendpress as _sendpress
                self._db.executescript(_sendpress.SCHEMA_PG if self._is_pg else _sendpress.SCHEMA)
                self._db.commit()
            except Exception as exc:
                try:
                    self._db.rollback()
                except Exception:
                    pass
                logging.getLogger(__name__).warning("[gate] send press storage unavailable: %s", exc)
            n_tasks = self._db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
            n_fts = self._db.execute("SELECT COUNT(*) AS n FROM task_fts").fetchone()["n"]
        if n_fts < n_tasks:
            self.reindex_all()
        self.ensure_commander_role()
        self.ensure_default_role()

    # -- commander: the formal name of the owner's existing full control ------
    # The commander role is a built-in system role. Its scopes are ALWAYS empty
    # in the roles table and can never be made non-empty: resolve_handles unions
    # a person's role scopes onto ANY of their contacts, including a forgeable
    # email, so commander power must never be reachable through the roles table.
    # It flows only through GateSession.is_approver() (manager.py), unchanged.
    # Who holds it is recorded once, by person id, in settings.commander_person_id,
    # and that pin is never silently re-picked.
    COMMANDER_ROLE = "commander"
    COMMANDER_NOTE = ("Full control. Requests from everyone else come here for approval. "
                       "Held by one person and recognised only on that person's verified channels.")

    # The lowest role: talking, and nothing that reads or writes the owner's systems. Everyone
    # holds at least one role; a new person (including one named from Apple Contacts) gets
    # this one, and being in Contacts never raises it.
    DEFAULT_ROLE = "general"
    DEFAULT_ROLE_NOTE = f"Known contact. Grants nothing: every request still needs {_OWNER_FIRST}'s approval."

    def ensure_default_role(self) -> None:
        """Idempotent: the lowest role exists, with no scopes unless a human gave it some."""
        self._ensure_trust()
        with self._lock:
            if self._db.execute("SELECT 1 FROM roles WHERE name=?", (self.DEFAULT_ROLE,)).fetchone() is None:
                self._db.execute(
                    "INSERT INTO roles(name,scopes,note,updated_at) VALUES(?,?,?,?)",
                    (self.DEFAULT_ROLE, json.dumps([]), self.DEFAULT_ROLE_NOTE, time.time()))
                self._db.commit()

    def _roles_or_default(self, names: List[str]) -> List[str]:
        return list(names) or [self.DEFAULT_ROLE]

    def set_approver_handles(self, *, telegram_id: str = "", phone: str = "") -> None:
        """Record the commander's two verified handles for the write guards below.
        Called by the manager after it reads the environment/config; the store
        never reads the environment itself and these values are never logged."""
        self._approver_telegram_id = str(telegram_id or "").strip()
        self._approver_phone = self.normalize_contact_value(phone) if str(phone or "").strip() else ""

    def ensure_commander_role(self) -> None:
        """Idempotent: the `commander` system role always exists, with empty
        scopes. Safe to call on every start; never overwrites a wider note a
        human may have set (there is only ever this one note for this role)."""
        self._ensure_trust()
        with self._lock:
            row = self._db.execute(
                "SELECT name FROM roles WHERE name=?", (self.COMMANDER_ROLE,)
            ).fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO roles(name,scopes,note,updated_at) VALUES(?,?,?,?)",
                    (self.COMMANDER_ROLE, json.dumps([]), self.COMMANDER_NOTE, time.time()),
                )
            else:
                # Defensive: scopes must always be empty for this role, even if
                # something upstream (a restore, a manual DB edit) left it non-empty.
                self._db.execute(
                    "UPDATE roles SET scopes=? WHERE name=? AND scopes<>?",
                    (json.dumps([]), self.COMMANDER_ROLE, json.dumps([])),
                )
            self._db.commit()

    def _is_approver_handle(self, kind: str, value: str) -> bool:
        """True when (kind, value) is one of the commander's two verified handles
        (the approver Telegram id or the approver phone number). These contacts
        are the ONLY thing is_approver() actually trusts, so they must never be
        reassigned, edited or removed out from under the commander person."""
        kind = (kind or "").strip().lower()
        norm = self.normalize_contact_value(value)
        if kind == "telegram" and self._approver_telegram_id:
            return norm == self.normalize_contact_value(self._approver_telegram_id)
        if kind == "phone" and self._approver_phone:
            return norm == self._approver_phone
        return False

    def commander_person_id(self) -> Optional[str]:
        """The person id pinned to the commander role, resolving and pinning it
        on first call if it is not yet set. Pins by person id and never
        re-picks: once settings.commander_person_id is written, this returns
        that id (following merges) for as long as the person still exists,
        even if their contacts later change. Returns None when nothing can be
        (or could be) pinned yet -- the gate then behaves exactly as before
        commander existed, with full control recognised only via is_approver()."""
        self._ensure_settings()
        with self._lock:
            return self._commander_person_id_locked()

    def _commander_person_id_locked(self) -> Optional[str]:
        """Same as commander_person_id(), but assumes self._lock is already held
        by the caller -- the only form the write guards below may call, since
        they are always invoked from inside a `with self._lock:` block and the
        lock is not reentrant."""
        row = self._db.execute(
            "SELECT value FROM settings WHERE name='commander_person_id'"
        ).fetchone()
        pinned = str(row["value"]) if row and row["value"] else ""
        if pinned:
            live = self._resolve_person(pinned)  # may be None if deleted -- never re-picked
            if live is not None:
                self._sync_commander_role_locked(live)
            return live
        # Not yet pinned: look for exactly one live person holding an approver
        # handle contact. Zero or conflicting candidates both pin nothing.
        candidates: set = set()
        if self._approver_telegram_id:
            r = self._db.execute(
                "SELECT person_id FROM contacts WHERE kind='telegram' AND value=? AND person_id IS NOT NULL",
                (self.normalize_contact_value(self._approver_telegram_id),),
            ).fetchone()
            if r:
                candidates.add(r["person_id"])
        if self._approver_phone:
            r = self._db.execute(
                "SELECT person_id FROM contacts WHERE kind='phone' AND value=? AND person_id IS NOT NULL",
                (self._approver_phone,),
            ).fetchone()
            if r:
                candidates.add(r["person_id"])
        live_candidates = {self._resolve_person(c) for c in candidates}
        live_candidates.discard(None)
        if len(live_candidates) != 1:
            if len(live_candidates) > 1:
                logger.warning(
                    "commander_person_id: approver handles resolve to %d different people "
                    "(%s) -- recording nobody as commander", len(live_candidates), sorted(live_candidates),
                )
            return None
        pid = next(iter(live_candidates))
        # Pin once, racing safely against a concurrent first call: if something
        # already pinned a value in the meantime, keep that one (ON CONFLICT DO
        # NOTHING), then re-read so two near-simultaneous callers agree.
        self._db.execute(
            "INSERT INTO settings(name,value,updated_at) VALUES('commander_person_id',?,?) "
            "ON CONFLICT(name) DO NOTHING",
            (pid, time.time()),
        )
        self._db.commit()
        row = self._db.execute(
            "SELECT value FROM settings WHERE name='commander_person_id'"
        ).fetchone()
        final_pid = self._resolve_person(str(row["value"])) if row and row["value"] else pid
        if final_pid is not None:
            self._sync_commander_role_locked(final_pid)
        return final_pid

    def _sync_commander_role_locked(self, pid: str) -> None:
        """Rule 4: commander is in a person's role list IF AND ONLY IF they are the
        recorded commander person. The pin (settings.commander_person_id) is the
        source of truth; this keeps the displayed role list in sync with it. Assumes
        self._lock is already held."""
        row = self._db.execute("SELECT role FROM persons WHERE id=?", (pid,)).fetchone()
        if row is None:
            return
        names = role_names(row["role"])
        if self.COMMANDER_ROLE not in names:
            names.append(self.COMMANDER_ROLE)
            self._db.execute("UPDATE persons SET role=?, updated_at=? WHERE id=?",
                             (", ".join(names), time.time(), pid))
            self._db.commit()

    def reconcile_commander(self) -> None:
        """Call once at start-up, after set_approver_handles(). Resolves/pins the
        commander person id (logging loudly on zero or conflicting candidates),
        warns loudly if the pinned person no longer holds an approver-handle
        contact (without re-picking anyone), and strips a stray `commander`
        role name from every OTHER person (logged by person id, never by name) --
        belt-and-suspenders against old data or a manual edit, not a substitute
        for the write guards below."""
        self._ensure_settings()
        with self._lock:
            pid = self._commander_person_id_locked()
            if pid is None:
                logger.warning("reconcile_commander: no commander person is recorded; "
                               "full control is still recognised only via is_approver()")
            else:
                contacts = self._contact_rows(pid)
                still_holds = any(self._is_approver_handle(c["kind"], c["value"]) for c in contacts)
                if not still_holds:
                    logger.warning(
                        "reconcile_commander: pinned commander person %s no longer holds either "
                        "approver-handle contact; keeping the existing pin (not re-picking)", pid,
                    )
            rows = self._db.execute("SELECT id, role FROM persons WHERE merged_into IS NULL").fetchall()
            now = time.time()
            for r in rows:
                if r["id"] == pid:
                    continue
                names = role_names(r["role"])
                if self.COMMANDER_ROLE in names:
                    kept = [n for n in names if n != self.COMMANDER_ROLE]
                    self._db.execute("UPDATE persons SET role=?, updated_at=? WHERE id=?",
                                      (", ".join(kept), now, r["id"]))
                    logger.warning("reconcile_commander: stripped a stray commander role from person %s", r["id"])
            self._db.commit()

    def _guard_commander_write(self, person_id: Optional[str], *, old_names: List[str],
                                new_names: Optional[List[str]] = None,
                                new_scopes: Optional[List[str]] = None) -> None:
        """The one enforcement point for every write that can touch a person's role
        list or scopes. MUST be called from inside a `with self._lock:` block,
        BEFORE the write. Raises PermissionError to refuse.
            - commander can be granted to nobody through this (or any) API call --
              it is assigned only by the start-up pin in commander_person_id().
            - commander cannot be removed from the pinned commander person.
            - the commander person can never be given non-empty per-person scopes
              (resolve_handles unions those onto every contact, including a
              forgeable email, which would defeat the whole point of rule 2)."""
        pid = self._commander_person_id_locked()
        is_commander_person = pid is not None and person_id == pid
        old_has = self.COMMANDER_ROLE in (old_names or [])
        if new_names is not None:
            new_has = self.COMMANDER_ROLE in new_names
            if new_has and not (is_commander_person and old_has):
                raise PermissionError(
                    "the commander role cannot be granted; it is assigned automatically "
                    "to the recognised owner")
            if is_commander_person and old_has and not new_has:
                raise PermissionError("the commander role cannot be removed from the owner")
        if is_commander_person and new_scopes is not None and len(new_scopes) > 0:
            raise PermissionError(
                "the commander person cannot be given extra scopes directly; their power "
                "comes only from verified channels, never from the roles/scopes table")

    def _seed_contact_kinds_locked(self) -> None:
        """Idempotent: insert each fixed contact-kind row the table does not have yet,
        so a kind added to the seed later (telegram_username) reaches an existing
        database too. Assumes self._lock is already held and contact_kinds exists."""
        have = {r["kind"] for r in self._db.execute("SELECT kind FROM contact_kinds").fetchall()}
        for kind, label, hint, addable, order in _CONTACT_KINDS_SEED:
            if kind in have:
                continue
            self._db.execute(
                "INSERT INTO contact_kinds(kind,label,hint,addable,sort_order) VALUES(?,?,?,?,?)",
                (kind, label, hint, addable, order),
            )

    def known_contact_kind(self, kind: str) -> Optional[Dict[str, Any]]:
        """One contact_kinds row by kind, or None. Validation against the database
        truth, not a hard-coded set."""
        with self._lock:
            r = self._db.execute(
                "SELECT kind, label, hint, addable FROM contact_kinds WHERE kind=?", (kind,)
            ).fetchone()
        return {"kind": r["kind"], "label": r["label"], "hint": r["hint"],
                "addable": bool(r["addable"])} if r else None

    def contact_kinds(self) -> List[Dict[str, Any]]:
        """The ways a person can be reached, in console display order. Read
        from the database (contact_kinds table) instead of a hard-coded list."""
        with self._lock:
            rows = self._db.execute(
                "SELECT kind, label, hint, addable FROM contact_kinds ORDER BY sort_order, kind"
            ).fetchall()
        return [{"kind": r["kind"], "label": r["label"], "hint": r["hint"],
                 "addable": bool(r["addable"])} for r in rows]

    def _migrate_person_keyed_tasks(self) -> None:
        """One-time: tasks used to be keyed to a person. Turn each key into a
        participant row, and give tasks that were only a conversation a real title."""
        rows = self._db.execute(
            "SELECT t.id, t.key, t.display, t.title FROM tasks t "
            "WHERE t.key<>'' AND NOT EXISTS (SELECT 1 FROM task_participants p WHERE p.task_id=t.id)"
        ).fetchall()
        for r in rows:
            key = str(r["key"])
            if key.startswith(_OWNER_FIRST.lower() + ":"):
                continue  # an errand with no counterpart (keyed by the owner's first name): no participant
            self._db.execute(
                "INSERT OR IGNORE INTO task_participants(task_id,key,display) VALUES(?,?,?)",
                (r["id"], key, r["display"] or key),
            )
        # Every request belongs to a task. Attach any orphan to a task titled from its summary.
        now = time.time()
        for r in self._db.execute("SELECT id, summary, state, created_at FROM requests WHERE task_id IS NULL").fetchall():
            cur = self._db.execute(
                "INSERT INTO tasks(key,display,title,state,created_at,updated_at) VALUES('','',?,?,?,?)",
                (r["summary"] or f"Request #{r['id']}",
                 "done" if r["state"] == "done" else ("failed" if r["state"] in ("failed", "expired", "rejected") else "open"),
                 r["created_at"], now),
            )
            self._db.execute("UPDATE requests SET task_id=? WHERE id=?", (cur.lastrowid, r["id"]))
            self._db.execute(
                "INSERT INTO task_events(task_id,kind,chat_id,request_id,text,created_at) VALUES(?,?,?,?,?,?)",
                (cur.lastrowid, "note", "", r["id"], "Attached during the task-model migration.", now),
            )
        # Conversation-only "tasks" (no request ever attached) are closed, not deleted.
        self._db.execute(
            "UPDATE tasks SET state='closed' WHERE title LIKE 'Thread with %' "
            "AND state NOT IN ('done','failed','closed') "
            "AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id=tasks.id AND e.kind='request')"
        )

    # -- threads ---------------------------------------------------------
    def get_session(self, session_key: str, max_age_hours: float = 24) -> Optional[str]:
        with self._lock:
            row = self._db.execute(
                "SELECT session_id, updated_at FROM sessions WHERE session_key=?", (session_key,)
            ).fetchone()
        if not row or time.time() - float(row["updated_at"]) > max(0, max_age_hours) * 3600:
            return None
        return str(row["session_id"])

    def set_session(self, session_key: str, session_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO sessions(session_key,session_id,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(session_key) DO UPDATE SET session_id=excluded.session_id, updated_at=excluded.updated_at",
                (session_key, session_id, time.time()),
            )
            self._db.commit()

    def drop_session(self, session_key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM sessions WHERE session_key=?", (session_key,))
            self._db.commit()

    def thread_state(self, chat_id: str) -> str:
        with self._lock:
            r = self._db.execute("SELECT state FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
        return r["state"] if r else "idle"

    def set_thread(self, chat_id: str, state: str, mode: str = "", meta: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO threads(chat_id,state,mode,meta_json,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET state=excluded.state, "
                "mode=COALESCE(NULLIF(excluded.mode,''),threads.mode), "
                "meta_json=COALESCE(excluded.meta_json,threads.meta_json), updated_at=excluded.updated_at",
                (chat_id, state, mode, json.dumps(meta) if meta is not None else None, time.time()),
            )
            self._db.commit()

    def thread_route(self, chat_id: str) -> Optional[Dict[str, Any]]:
        """Last known channel + reply meta for a thread (to message them later)."""
        with self._lock:
            r = self._db.execute("SELECT mode, meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
        if not r or not r["meta_json"]:
            return None
        return {"mode": r["mode"], "meta": json.loads(r["meta_json"])}

    def thread_routes(self, chat_ids: List[str]) -> List[Dict[str, Any]]:
        """The channel and reply meta of several threads, most recently used first, so a
        message to a person can go out on the surface they last used with Blatbot."""
        ids = [c for c in dict.fromkeys(str(c) for c in chat_ids or []) if c]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._db.execute(
                f"SELECT chat_id, mode, meta_json, updated_at FROM threads WHERE chat_id IN ({marks}) "
                "ORDER BY updated_at DESC", ids).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except Exception:
                meta = {}
            out.append({"chat_id": str(r["chat_id"]), "mode": str(r["mode"] or ""),
                        "meta": meta if isinstance(meta, dict) else {},
                        "updated_at": float(r["updated_at"] or 0)})
        return out

    # -- per-chat response mode (natural | mention | silent), see roommode.py -----
    def get_response_mode(self, chat_id: str) -> str:
        """The mode explicitly set on this chat, or "" when it was never set. Callers
        resolve "" to the product default through roommode.effective_mode() -- this
        method never guesses a default itself, so a caller can tell "never set" from
        "set to natural"."""
        if not chat_id:
            return ""
        with self._lock:
            r = self._db.execute("SELECT response_mode FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
        return _normalize_room_mode(r["response_mode"]) if r else ""

    def set_response_mode(self, chat_id: str, mode: str) -> None:
        """Set how freely Blatbot may speak into this chat without being asked, for
        any chat on any channel -- the one write path both the console dropdown and
        the "blatbot mode ..." chat command use. Upserts the thread row, so this
        works even for a chat that has never sent a message through the gate (set
        ahead of time from the console, or named from a DM)."""
        if not chat_id:
            raise ValueError("chat_id is required")
        mode = (mode or "").strip().lower()
        if mode not in ROOM_MODES:
            raise ValueError(f"not a response mode: {mode!r} (expected one of {ROOM_MODES})")
        with self._lock:
            self._db.execute(
                "INSERT INTO threads(chat_id,state,mode,meta_json,response_mode,updated_at) "
                "VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET response_mode=excluded.response_mode, "
                "updated_at=excluded.updated_at",
                (chat_id, "idle", None, None, mode, time.time()),
            )
            self._db.commit()

    _GROUP_FROM_TAG_RE = re.compile(r"\bfrom[:=]\s*([^\s|]+(?:\s[^\s|]+)?)", re.IGNORECASE)
    _GROUP_PLAIN_NAME_RE = re.compile(r"^([^\n:]{1,40}):\s")

    def _group_member_names(self, chat_id: str, limit: int = 300) -> List[str]:
        """Best-effort distinct senders seen in a group thread's stored history, for the
        console's member count. Not a membership roster (a person who never spoke is
        invisible to it) -- there is no membership list anywhere in this store, only
        the record of who has actually said something."""
        names: List[str] = []
        for row in self.history(chat_id, limit):
            if row.get("kind") != "inbound":
                continue
            text = str(row.get("text") or "")
            m = self._GROUP_FROM_TAG_RE.search(text)
            name = m.group(1).strip() if m else ""
            if not name:
                m2 = self._GROUP_PLAIN_NAME_RE.match(text)
                name = m2.group(1).strip() if m2 else ""
            if name and name not in names:
                names.append(name)
        return names

    def known_group_chats(self) -> List[Dict[str, Any]]:
        """Every group chat Blatbot has ever spoken in or read, across every channel,
        for the console's per-chat response-mode list: chat_id, channel, a display
        title, a best-effort member count, and the chat's effective mode (its explicit
        value, or the "mention" default when it was never set)."""
        with self._lock:
            if self._is_pg:
                rows = self._db.execute(
                    "SELECT chat_id, mode, meta_json, response_mode, updated_at FROM threads "
                    "WHERE (COALESCE(meta_json,'{}')::jsonb->>'conversation_kind') = 'group' "
                    "ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT chat_id, mode, meta_json, response_mode, updated_at FROM threads "
                    "WHERE json_extract(COALESCE(meta_json,'{}'),'$.conversation_kind')='group' "
                    "ORDER BY updated_at DESC"
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            chat_id = str(r["chat_id"])
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except Exception:
                meta = {}
            title = " ".join(str(meta.get("group_title") or "").split())
            channel = str(r["mode"] or "").strip() or "unknown"
            out.append({
                "chat_id": chat_id,
                "channel": channel,
                "title": title or f"{channel} group {chat_id}",
                "member_count": len(self._group_member_names(chat_id)),
                "response_mode": _normalize_room_mode(r["response_mode"]) or DEFAULT_GROUP_MODE,
                "updated_at": r["updated_at"],
            })
        return out

    def set_group_title(self, chat_id: str, title: str) -> bool:
        """Set (or, with "", clear) a known group thread's `group_title`, leaving every other meta field, the
        mode and the response mode as they are. Only an existing thread is touched. True when it changed."""
        title = " ".join(str(title or "").split())
        if not chat_id:
            return False
        with self._lock:
            r = self._db.execute("SELECT meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
            if not r:
                return False
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if " ".join(str(meta.get("group_title") or "").split()) == title:
                return False
            if title:
                meta["group_title"] = title
            else:
                meta.pop("group_title", None)
            self._db.execute("UPDATE threads SET meta_json=? WHERE chat_id=?", (json.dumps(meta), chat_id))
            self._db.commit()
        return True

    def group_title(self, chat_id: str) -> str:
        """The stored `group_title` of a thread, or ""."""
        with self._lock:
            r = self._db.execute("SELECT meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
        try:
            meta = json.loads((r["meta_json"] if r else None) or "{}")
        except Exception:
            meta = {}
        return " ".join(str((meta or {}).get("group_title") or "").split()) if isinstance(meta, dict) else ""

    def find_group_chat_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """A known group chat by display title, for the "blatbot mode <chat name>
        <mode>" command sent from a DM. Exact match (case-insensitive) wins; failing
        that, the single chat whose title contains the name, if there is only one."""
        needle = " ".join(str(name or "").split()).lower()
        if not needle:
            return None
        groups = self.known_group_chats()
        for g in groups:
            if g["title"].strip().lower() == needle:
                return g
        matches = [g for g in groups if needle in g["title"].strip().lower()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            return None
        # A title is typed by people and often misspelt ("Weekend Hikrs"), and the
        # name asked for is the correct spelling. Take the one clearly closest title.
        import difflib
        scored = sorted(((difflib.SequenceMatcher(None, needle, g["title"].strip().lower()).ratio(), i, g)
                         for i, g in enumerate(groups)), reverse=True)
        if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
            return scored[0][2]
        return None

    # -- durable inbound queue ------------------------------------------
    def insert_inbox_event(self, chat_id: str, source: str, source_event_id: str,
                           mode: str, body: str, meta: Dict[str, Any],
                           kind: str = "message", lane: str = "") -> Optional[int]:
        # Every event carries its facts, built here once, as it is written (gate/eventfacts.py). Outside the lock:
        # the builders read the people records.
        from . import eventfacts
        now = time.time()
        meta = eventfacts.attach(self, kind=kind, chat_id=chat_id, source=source, source_event_id=source_event_id,
                                 mode=mode, body=body, meta=meta, at=now)
        with self._lock:
            row = self._db.execute(
                "INSERT INTO inbox_events(chat_id,lane,source,source_event_id,kind,mode,body,meta_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(source,source_event_id) DO NOTHING RETURNING id",
                (chat_id, lane or chat_id, source, source_event_id, kind, mode, body,
                 json.dumps(meta, default=str), now),
            ).fetchone()
            self._db.commit()
        if row:
            self.notify_change("inbox", int(row["id"]))     # the console's inbox hears it arrived
        return int(row["id"]) if row else None

    def list_pending_inbox(self, lane: str) -> List[Dict[str, Any]]:
        """Pending events of one person's inbox (its lane), oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM inbox_events WHERE lane=? AND status='pending' ORDER BY id", (lane,)
            ).fetchall()
        return [dict(r) for r in rows]

    def inbox_event(self, event_id: int) -> Optional[Dict[str, Any]]:
        """One inbox event as the inbox's worker reads it."""
        with self._lock:
            row = self._db.execute("SELECT * FROM inbox_events WHERE id=?", (int(event_id),)).fetchone()
        return dict(row) if row else None

    def pending_inbox_lanes(self, kind: str) -> List[str]:
        """The lanes that hold pending events of one kind."""
        with self._lock:
            rows = self._db.execute("SELECT DISTINCT lane FROM inbox_events WHERE kind=? AND status='pending'",
                                    (kind,)).fetchall()
        return [str(r["lane"]) for r in rows if r["lane"]]

    def inbox_event_by_key(self, source: str, source_event_id: str) -> Optional[Dict[str, Any]]:
        """The inbox event written for this source's own key, if any (its dedup key)."""
        with self._lock:
            row = self._db.execute("SELECT * FROM inbox_events WHERE source=? AND source_event_id=?",
                                   (source, source_event_id)).fetchone()
        return dict(row) if row else None

    def inbox_events_since(self, lane: str, since: float, *, limit: int = 200) -> List[Dict[str, Any]]:
        """Every event of one inbox (its lane) that arrived since `since`, whatever became of it, oldest first:
        the loop's own record of what reached the gate and from where. For the conversation record."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,source,kind,mode,body,meta_json,status,created_at FROM inbox_events "
                "WHERE lane=? AND created_at>=? ORDER BY id DESC LIMIT ?", (lane, float(since), int(limit))).fetchall()
        return [dict(r) for r in reversed(rows)]

    def note_inbox_decision(self, event_ids: List[int], key: str, value: Dict[str, Any]) -> None:
        """What was decided about an event, kept on the event itself (as added_to and request_id are)."""
        with self._lock:
            for event_id in event_ids or []:
                row = self._db.execute("SELECT meta_json FROM inbox_events WHERE id=?", (int(event_id),)).fetchone()
                if row is None:
                    continue
                meta = json.loads(row["meta_json"] or "{}")
                meta[key] = value
                self._db.execute("UPDATE inbox_events SET meta_json=? WHERE id=?", (json.dumps(meta, default=str),
                                                                                    int(event_id)))
            self._db.commit()

    def open_inbox_events(self, lane: str, exclude: List[int], limit: int = 6) -> List[Dict[str, Any]]:
        """Events of one inbox (its lane) not handled yet (pending or running), newest first, without the ones
        named in `exclude` (the message being read). For the conversation record (gate/convrecord.py)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,kind,mode,body,created_at FROM inbox_events WHERE lane=? AND status IN ('pending','running') "
                "ORDER BY id DESC LIMIT ?", (lane, int(limit) + len(exclude or []))).fetchall()
        skip = {int(x) for x in exclude or []}
        return [dict(r) for r in rows if int(r["id"]) not in skip][: int(limit)]

    def claim_inbox_event(self, event_id: int) -> bool:
        with self._lock:
            row = self._db.execute(
                "UPDATE inbox_events SET status='running', attempts=attempts+1, started_at=? "
                "WHERE id=? AND status='pending' RETURNING id", (time.time(), event_id)
            ).fetchone()
            self._db.commit()
        if row is not None:
            self.notify_change("inbox", int(event_id))
        return row is not None

    def finish_inbox_event(self, event_id: int, status: str, error: str = "") -> None:
        with self._lock:
            self._db.execute(
                "UPDATE inbox_events SET status=?, error=?, finished_at=? WHERE id=?",
                (status, error or None, time.time(), event_id),
            )
            self._db.commit()
        self.notify_change("inbox", int(event_id))

    def reopen_inbox_event(self, event_id: int) -> None:
        """An event whose step broke, back in its lane to be taken again."""
        with self._lock:
            self._db.execute("UPDATE inbox_events SET status='pending', started_at=NULL WHERE id=? AND status='running'",
                             (int(event_id),))
            self._db.commit()
        self.notify_change("inbox", int(event_id))

    def requeue_failed_inbox_event(self, source: str, source_event_id: str) -> Optional[str]:
        # A2A catch-up can retry a task that its registry still calls unfinished.
        with self._lock:
            row = self._db.execute(
                "UPDATE inbox_events SET status='pending', attempts=0, error=NULL, "
                "started_at=NULL, finished_at=NULL WHERE source=? AND source_event_id=? "
                "AND status='failed' RETURNING chat_id", (source, source_event_id)
            ).fetchone()
            self._db.commit()
        if row:
            self.notify_change("inbox", 0)
        return str(row["chat_id"]) if row else None

    def inbox_counts(self) -> Dict[str, int]:
        counts = {s: 0 for s in ("pending", "running", "done", "failed")}
        with self._lock:
            rows = self._db.execute("SELECT status, COUNT(*) AS n FROM inbox_events GROUP BY status").fetchall()
        counts.update({r["status"]: int(r["n"]) for r in rows})
        return counts

    def inbox_kind_counts(self) -> Dict[str, int]:
        with self._lock:
            rows = self._db.execute("SELECT kind, COUNT(*) AS n FROM inbox_events GROUP BY kind").fetchall()
        return {r["kind"]: int(r["n"]) for r in rows}

    def active_timer_request_ids(self) -> set[int]:
        # Reserved schedule requests, and a goal's work, belong to the inbox until its event finishes.
        with self._lock:
            rows = self._db.execute(
                "SELECT meta_json FROM inbox_events WHERE kind IN ('timer','goal') AND status IN ('pending','running')"
            ).fetchall()
        ids = set()
        for row in rows:
            try:
                request_id = json.loads(row["meta_json"]).get("request_id")
                if request_id:
                    ids.add(int(request_id))
            except (TypeError, ValueError):
                continue
        return ids

    def active_timer_followup_ids(self) -> set[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT meta_json FROM inbox_events WHERE kind='timer' AND status IN ('pending','running')"
            ).fetchall()
        ids = set()
        for row in rows:
            try:
                followup_id = json.loads(row["meta_json"]).get("followup_id")
                if followup_id:
                    ids.add(int(followup_id))
            except (TypeError, ValueError):
                continue
        return ids

    def replied_timer_refs(self) -> Tuple[set[int], set[int]]:
        """Timers whose interrupted event was closed because a reply already went out."""
        with self._lock:
            rows = self._db.execute(
                "SELECT meta_json FROM inbox_events WHERE kind='timer' AND status='done' "
                "AND error='interrupted after replying'"
            ).fetchall()
        requests, followups = set(), set()
        for row in rows:
            try:
                meta = json.loads(row["meta_json"])
                if meta.get("request_id"):
                    requests.add(int(meta["request_id"]))
                if meta.get("followup_id"):
                    followups.add(int(meta["followup_id"]))
            except (TypeError, ValueError):
                continue
        return requests, followups

    def recover_inbox_events(self, record_id_for_event: Optional[Callable[[Dict[str, Any]], str]] = None
                             ) -> List[Dict[str, Any]]:
        """Requeue interrupted turns only when nothing went out after they started."""
        replay = []
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM inbox_events WHERE status IN ('pending','running') ORDER BY id"
            ).fetchall()
            for row in rows:
                event = dict(row)
                if event["attempts"] > 3:
                    self._db.execute("UPDATE inbox_events SET status='failed', error=?, finished_at=? WHERE id=?",
                                     ("too many attempts", time.time(), event["id"]))
                    continue
                if event["status"] == "running":
                    record_id = record_id_for_event(event) if record_id_for_event else event["chat_id"]
                    sent = self._db.execute(
                        "SELECT 1 FROM messages WHERE chat_id=? AND kind='outbound' AND created_at>=? LIMIT 1",
                        (record_id, event["started_at"] or 0),
                    ).fetchone()
                    if sent:
                        self._db.execute(
                            "UPDATE inbox_events SET status='done', error=?, finished_at=? WHERE id=?",
                            ("interrupted after replying", time.time(), event["id"]),
                        )
                        continue
                    self._db.execute("UPDATE inbox_events SET status='pending', started_at=NULL WHERE id=?",
                                     (event["id"],))
                replay.append(event)
            self._db.commit()
        if rows:
            self.notify_change("inbox", 0)
        return replay

    # -- what was sent, kept in the brain (gate/sentbrain.py) ---------------------------------------
    def _outbox_changed(self, row_id: int, what: str) -> None:
        """The Outbox row changed: told to the sent-things reader (gate/sentbrain.py), which only queues the id and
        does its work later, on its own thread. Never raises and never waits, so no send is slowed by it."""
        hook = getattr(self, "sent_hook", None)
        if hook is None:
            return
        try:
            hook(self, int(row_id), what)
        except Exception:  # noqa: BLE001 - the brain must never take a send down
            logger.debug("[store] sent-things hook failed", exc_info=True)

    sent_hook: Optional[Callable[["Store", int, str], None]] = None

    def sent_put(self, outbox_id: int, part: str, *, episode: str, message_id: Optional[int], kind: str,
                 thread: str = "", stealth: bool = False, graph: bool = False,
                 info: Optional[Dict[str, Any]] = None, at: Optional[float] = None) -> None:
        """One thing sent (part "") or one step after it (a review, a comment, an outcome), and the episode that holds
        it. Written once per (row, part): a second write replaces it, never adds another."""
        with self._lock:
            self._db.execute(
                "INSERT INTO sent_episodes(outbox_id,part,episode,message_id,kind,thread,stealth,graph,info_json,at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(outbox_id,part) DO UPDATE SET episode=excluded.episode, "
                "message_id=excluded.message_id, kind=excluded.kind, thread=excluded.thread, stealth=excluded.stealth, "
                "graph=excluded.graph, info_json=excluded.info_json, at=excluded.at",
                (int(outbox_id), part or "", episode, message_id, kind, thread or "", 1 if stealth else 0,
                 1 if graph else 0, json.dumps(info or {}, default=str), time.time() if at is None else float(at)))
            self._db.commit()

    @staticmethod
    def _sent_row(row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["info"] = json.loads(d.pop("info_json", "") or "{}")
        except ValueError:
            d["info"] = {}
        d["stealth"] = bool(d.get("stealth"))
        d["graph"] = bool(d.get("graph"))
        return d

    def sent_get(self, outbox_id: int, part: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM sent_episodes WHERE outbox_id=? AND part=?",
                                   (int(outbox_id), part or "")).fetchone()
        return self._sent_row(row) if row else None

    def sent_parts(self, outbox_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM sent_episodes WHERE outbox_id=? ORDER BY at, part",
                                    (int(outbox_id),)).fetchall()
        return [self._sent_row(r) for r in rows]

    def sent_for_message(self, message_id: int) -> Optional[Dict[str, Any]]:
        """What the sent-things record says about one stored message (the thing sent, or a step after it)."""
        with self._lock:
            row = self._db.execute("SELECT * FROM sent_episodes WHERE message_id=? ORDER BY at LIMIT 1",
                                   (int(message_id),)).fetchone()
        return self._sent_row(row) if row else None

    def sent_thread(self, thread: str) -> List[Dict[str, Any]]:
        """Everything kept under one thread (a proof's review id), in time order."""
        if not thread:
            return []
        with self._lock:
            rows = self._db.execute("SELECT * FROM sent_episodes WHERE thread=? ORDER BY at, part",
                                    (thread,)).fetchall()
        return [self._sent_row(r) for r in rows]

    def sent_open_outcomes(self, since: float, limit: int = 200) -> List[Dict[str, Any]]:
        """Cards kept since then whose outcome is not yet kept."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.* FROM sent_episodes s WHERE s.part='' AND s.kind='card' AND s.at>=? AND NOT EXISTS "
                "(SELECT 1 FROM sent_episodes o WHERE o.outbox_id=s.outbox_id AND o.part='outcome') "
                "ORDER BY s.at LIMIT ?", (since, int(limit))).fetchall()
        return [self._sent_row(r) for r in rows]

    def sent_unkept(self, since: float, limit: int = 500) -> List[int]:
        """Ids of rows delivered since then that the sent-things record does not hold yet."""
        with self._lock:
            rows = self._db.execute(
                "SELECT o.id FROM outbox o WHERE o.status IN ('sent','delivered') AND o.mode<>'session' "
                "AND COALESCE(o.sent_at,o.created_at)>=? AND o.last_error<>'duplicate suppressed' AND NOT EXISTS "
                "(SELECT 1 FROM sent_episodes s WHERE s.outbox_id=o.id AND s.part='') ORDER BY o.id LIMIT ?",
                (since, int(limit))).fetchall()
        return [int(r["id"]) for r in rows]

    def outbound_lines_between(self, since: float, until: float, limit: int = 400) -> List[Dict[str, Any]]:
        """The stored outbound lines written between those times, oldest first: what a sender
        wrote for a send, to be matched to its Outbox row (gate/sentbrain.pick_line)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,kind,mode,text,created_at,role FROM messages WHERE kind='outbound' "
                "AND created_at>=? AND created_at<=? ORDER BY id LIMIT ?",
                (since, until, int(limit))).fetchall()
        return [dict(r) for r in rows]

    # -- messages --------------------------------------------------------
    def add_outbox(self, chat_id: str, target: str, mode: str, text: str,
                   meta: Dict[str, Any], kind: str, *, status: str = "queued") -> int:
        """Keep a send on disk before asking a channel to deliver it. status="sending" is for a
        send its caller delivers itself at once (a fallback), so the dispatcher never picks it up."""
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO outbox(chat_id,target,mode,text,meta_json,kind,created_at,status,attempts) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (chat_id, target, mode, text, json.dumps(meta), kind, time.time(), status,
                 1 if status == "sending" else 0))
            self._db.commit()
            self._outbox_enqueued = int(getattr(self, "_outbox_enqueued", 0)) + 1
            return int(cur.lastrowid)

    def outbox_enqueued_count(self) -> int:
        """How many sends this process has queued (gate/manager.py: a turn that queued none and made nothing)."""
        return int(getattr(self, "_outbox_enqueued", 0))

    def set_outbox_text(self, row_id: int, text: str) -> None:
        """A sent message whose words were replaced in place on its channel (an edit)."""
        with self._lock:
            self._db.execute("UPDATE outbox SET text=? WHERE id=?", (text, int(row_id)))
            self._db.commit()
        self._outbox_changed(row_id, "text")

    def set_outbox_meta(self, row_id: int, meta: Dict[str, Any]) -> None:
        """A sent card re-rendered in place (askcard.rerender): its buttons and folded part."""
        with self._lock:
            self._db.execute("UPDATE outbox SET meta_json=? WHERE id=?", (json.dumps(meta), int(row_id)))
            self._db.commit()
        self._outbox_changed(row_id, "meta")

    def get_outbox(self, row_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM outbox WHERE id=?", (row_id,)).fetchone()
            return dict(row) if row else None

    def claim_outbox(self, row_id: int, status: str = "queued", *,
                     allow_prior_sending: bool = False) -> bool:
        """Only one worker may own a send, and earlier sends to that person go first."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox SET status='sending', attempts=attempts+1 "
                "WHERE id=? AND status=? AND not_before<=? "
                "AND (?=1 OR NOT EXISTS (SELECT 1 FROM outbox AS earlier "
                "WHERE earlier.target=outbox.target AND earlier.id<outbox.id "
                "AND earlier.status IN ('queued','sending'))) ",
                (row_id, status, time.time(), int(allow_prior_sending)))
            self._db.commit()
            return cur.rowcount == 1

    def hold_outbox(self, row_id: int) -> bool:
        """Move a waiting send to held only if no dispatcher has claimed it."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox SET status='held' WHERE id=? AND status='queued'", (row_id,))
            self._db.commit()
            return cur.rowcount == 1

    def abandon_outbox(self, row_id: int) -> None:
        """A direct fallback must not leave a waiting copy for the dispatcher."""
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET status='failed',last_error='outbox unavailable; tried direct delivery' "
                "WHERE id=? AND status IN ('queued','held','sending')", (row_id,))
            self._db.commit()

    def set_outbox_state(self, row_id: int, status: str, *, error: str = "",
                         not_before: float = 0, provider_message_id: Optional[str] = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET status=?, last_error=?, not_before=?, "
                "sent_at=?, provider_message_id=? WHERE id=?",
                (status, error, not_before, time.time() if status == "sent" else None,
                 provider_message_id, row_id))
            self._db.commit()
        if status == "sent":
            self._outbox_changed(row_id, "sent")

    def due_outbox(self, now: float, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                # A Claude Code session's item (mode "session") is carried by that machine's own transport, never
                # by this dispatcher (gate/sessionloop.py).
                "SELECT * FROM outbox WHERE status='queued' AND not_before<=? AND mode<>'session' "
                "AND NOT EXISTS (SELECT 1 FROM outbox AS earlier "
                "WHERE earlier.target=outbox.target AND earlier.id<outbox.id "
                "AND earlier.status IN ('queued','sending')) "
                "ORDER BY id LIMIT ?", (now, limit)).fetchall()
            return [dict(row) for row in rows]

    def fail_old_queued_outbox(self, cutoff: float) -> int:
        """A reply waiting through a long outage is stale, so leave it for review."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox SET status='failed',last_error='too old to send after restart' "
                "WHERE status='queued' AND created_at<? AND mode<>'session'", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def held_outbox(self, target: str, mode: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM outbox WHERE status='held' AND target=? AND mode=? "
                "ORDER BY id", (target, mode)).fetchall()
            return [dict(row) for row in rows]

    def held_recipients(self) -> List[Tuple[str, str]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT target,mode FROM outbox WHERE status='held' "
                "GROUP BY target,mode ORDER BY MIN(id)").fetchall()
            return [(row["target"], row["mode"]) for row in rows]

    def has_held_outbox(self, target: str, mode: str) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM outbox WHERE status='held' AND target=? AND mode=? LIMIT 1",
                (target, mode)).fetchone() is not None

    def recent_outbox_sends(self, target: str, since: float, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if mode is None:
                rows = self._db.execute(
                    "SELECT text,sent_at,kind,last_error FROM outbox WHERE target=? "
                    "AND status='sent' AND sent_at>=? ORDER BY sent_at,id",
                    (target, since)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT text,sent_at,kind,last_error FROM outbox WHERE target=? AND mode=? "
                    "AND status='sent' AND sent_at>=? ORDER BY sent_at,id",
                    (target, mode, since)).fetchall()
            return [dict(row) for row in rows]

    def sent_outbox_since(self, since: float, *, chat_id: Optional[str] = None,
                          limit: int = 400) -> List[Dict[str, Any]]:
        """Rows that went out since `since`, newest first, at most `limit`; only `chat_id`'s when
        given (gate/sentcontext.py: what the assistant sent, read with the next incoming message)."""
        cols = "id,chat_id,target,mode,text,meta_json,kind,sent_at,created_at,provider_message_id"
        with self._lock:
            if chat_id is None:
                rows = self._db.execute(
                    f"SELECT {cols} FROM outbox WHERE status='sent' AND sent_at>=? "
                    "ORDER BY sent_at DESC, id DESC LIMIT ?", (float(since), int(limit))).fetchall()
            else:
                rows = self._db.execute(
                    f"SELECT {cols} FROM outbox WHERE status='sent' AND sent_at>=? AND chat_id=? "
                    "ORDER BY sent_at DESC, id DESC LIMIT ?", (float(since), str(chat_id), int(limit))).fetchall()
            return [dict(row) for row in rows]

    def outbox_to_since(self, chats: List[str], since: float) -> List[Dict[str, Any]]:
        """Every send to these chats (by its chat or its target) made since `since` and not failed,
        oldest first (gate/dmfloor.py: was anything said to the person who wrote)."""
        ids = [str(c) for c in dict.fromkeys(chats or []) if c]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._db.execute(
                f"SELECT id,chat_id,target,mode,meta_json,kind,status,created_at FROM outbox "
                f"WHERE created_at>=? AND status NOT IN ('failed','abandoned') "
                f"AND (chat_id IN ({marks}) OR target IN ({marks})) ORDER BY id", (float(since), *ids, *ids)).fetchall()
        return [dict(r) for r in rows]

    def sent_outbox_by_provider_id(self, provider_message_id: str) -> Optional[Dict[str, Any]]:
        """The sent row a channel knows by this id (the message an incoming reply points at), any age."""
        if not str(provider_message_id or "").strip():
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT id,chat_id,target,mode,text,meta_json,kind,sent_at,created_at,provider_message_id "
                "FROM outbox WHERE provider_message_id=? AND status='sent' ORDER BY id DESC LIMIT 1",
                (str(provider_message_id).strip(),)).fetchone()
            return dict(row) if row else None

    def inbound_by_source_id(self, chat_id: str, source_id: str, *, limit: int = 2000) -> Optional[Dict[str, Any]]:
        """The stored incoming message of this chat that a channel knows by this id (a reply to someone's
        earlier message points at it this way, gate/sentcontext.py), or None. Only this chat's own rows."""
        source_id = str(source_id or "").strip()
        if not source_id or not str(chat_id or "").strip():
            return None
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,kind,mode,text,created_at,context_json FROM messages WHERE chat_id=? "
                "AND kind='inbound' AND context_json LIKE ? ORDER BY id DESC LIMIT ?",
                (str(chat_id), f"%{source_id}%", int(limit))).fetchall()
        for row in rows:
            try:
                context = json.loads(row["context_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if str(context.get("source_id") or "") == source_id:
                out = dict(row)
                out["context"] = context
                return out
        return None

    def request_for_message(self, message_id: int) -> Optional[int]:
        """The request a stored incoming message started or was taken into, or None."""
        with self._lock:
            row = self._db.execute("SELECT id FROM requests WHERE inbound_id=? ORDER BY id DESC LIMIT 1",
                                   (int(message_id),)).fetchone()
            if row is None:
                row = self._db.execute("SELECT request_id AS id FROM run_messages WHERE message_id=?",
                                       (int(message_id),)).fetchone()
        return int(row["id"]) if row and row["id"] else None

    def own_telegram_sent(self, chat: str, *, before: Optional[float] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """The messages this assistant's own Telegram bot sent into one chat (its numeric Telegram id), newest
        first: only rows the platform confirmed as sent there (provider_message_id "tg:<chat>:<message>"), and only
        those sent before `before` when given (gate/tgdelete.py). Deleted ones are not listed again."""
        chat = str(chat or "").strip()
        if not re.fullmatch(r"-?\d+", chat):
            return []
        prefix = f"tg:{chat}:"
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,text,meta_json,sent_at,created_at,provider_message_id FROM outbox "
                "WHERE mode='telegram' AND status='sent' AND provider_message_id LIKE ? AND sent_at IS NOT NULL "
                "AND sent_at<? ORDER BY sent_at DESC, id DESC LIMIT ?",
                (prefix + "%", float(before) if before else time.time() + 1, int(limit))).fetchall()
        out = []
        for row in rows:
            row = dict(row)
            if re.fullmatch(re.escape(prefix) + r"\d+", str(row.get("provider_message_id") or "")):
                out.append(row)
        return out

    def mark_outbox_deleted(self, row_id: int, *, at: Optional[float] = None) -> bool:
        """A sent message the assistant took back on its channel (gate/tgdelete.py): its row stays, with status
        'deleted' and when in its meta; its text, sent time and the channel's id are kept. True when it changed."""
        with self._lock:
            row = self._db.execute("SELECT meta_json FROM outbox WHERE id=? AND status='sent'", (int(row_id),)).fetchone()
            if row is None:
                return False
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            meta["deleted_at"] = float(at or time.time())
            cur = self._db.execute("UPDATE outbox SET status='deleted', meta_json=? WHERE id=? AND status='sent'",
                                   (json.dumps(meta), int(row_id)))
            self._db.commit()
            return cur.rowcount == 1

    def outbox_by_provider_id(self, provider_message_id: str) -> Optional[Dict[str, Any]]:
        """The outbox row of the message a channel knows by this id (a tapback or an
        inline reply names the message it is on this way)."""
        if not str(provider_message_id or "").strip():
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT id,kind,meta_json,sent_at,target,text FROM outbox WHERE provider_message_id=? "
                "ORDER BY id DESC LIMIT 1", (str(provider_message_id).strip(),)).fetchone()
            return dict(row) if row else None

    def newest_card(self, request_id: int) -> Optional[Dict[str, Any]]:
        """The newest Telegram ask card delivered for a request (askcard.py), or None."""
        with self._lock:
            row = self._db.execute(
                "SELECT id,provider_message_id,text,meta_json,sent_at FROM outbox WHERE mode='telegram' "
                "AND provider_message_id IS NOT NULL AND meta_json LIKE ? ORDER BY id DESC LIMIT 1",
                (f'%"card_for": "#{int(request_id)}"%',)).fetchone()
            return dict(row) if row else None

    def asked_about(self, request_id: int, since: float = 0.0) -> bool:
        """Whether a message asking the owner about this request was handed to a channel since `since` and has not
        failed: its card or question, on any channel, or another request's card that carries its button
        (gate/yescheck.py)."""
        rid = int(request_id)
        with self._lock:
            rows = self._db.execute(
                "SELECT meta_json FROM outbox WHERE created_at>=? AND status NOT IN ('failed','abandoned') "
                "AND (meta_json LIKE ? OR (meta_json LIKE ? AND meta_json LIKE ?)) ORDER BY id DESC",
                (float(since), f'%"ask_request_id": {rid}%', '%"card_asks"%', f"%{rid}%")).fetchall()
        for row in rows:
            meta = json.loads(row["meta_json"] or "{}")
            if rid in [int(x or 0) for x in [meta.get("ask_request_id"), *(meta.get("card_asks") or [])]]:
                return True
        return False

    def telegram_rows_like(self, needle: str, limit: int = 20, window: int = 3000) -> List[Dict[str, Any]]:
        """The newest delivered Telegram messages, among the last `window` outbox rows, whose meta holds
        `needle` (newest first). A coarse text match: the caller reads each row's meta to be sure
        (gate/stalebuttons.py finds the messages that still carry a button for one request)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,provider_message_id,text,meta_json,sent_at FROM outbox WHERE mode='telegram' "
                "AND provider_message_id IS NOT NULL AND meta_json LIKE ? "
                "AND id > (SELECT COALESCE(MAX(id),0) FROM outbox) - ? ORDER BY id DESC LIMIT ?",
                (f"%{needle}%", int(window), int(limit))).fetchall()
            return [dict(r) for r in rows]

    def headsup_row(self, request_id: int) -> Optional[Dict[str, Any]]:
        """The Telegram heads-up sent to the owner when this request was taken on (gate/headsup.py)."""
        n = int(request_id)
        with self._lock:
            row = self._db.execute(
                "SELECT id,provider_message_id,sent_at FROM outbox WHERE mode='telegram' "
                "AND provider_message_id IS NOT NULL AND (meta_json LIKE ? OR meta_json LIKE ?) "
                "ORDER BY id DESC LIMIT 1", (f'%"headsup_for": {n},%', f'%"headsup_for": {n}}}%')).fetchone()
            return dict(row) if row else None

    def recent_headsups(self, since: float) -> List[Dict[str, Any]]:
        """Heads-ups sent to the owner since then, as their outbox meta (headsup_for, headsup_chat)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT meta_json FROM outbox WHERE meta_json LIKE ? AND created_at>=? ORDER BY id DESC LIMIT 50",
                ('%"headsup_for"%', float(since))).fetchall()
        out = []
        for row in rows:
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except ValueError:
                continue
            if meta.get("headsup_for") is not None:
                out.append(meta)
        return out

    def last_sent_outbox(self, target: str) -> Optional[Dict[str, Any]]:
        """The most recent message that went out to this target."""
        with self._lock:
            row = self._db.execute(
                "SELECT id,kind,meta_json,sent_at FROM outbox WHERE target=? AND status='sent' "
                "ORDER BY sent_at DESC, id DESC LIMIT 1", (target,)).fetchone()
            return dict(row) if row else None

    def recent_sent_outbox(self, target: str, limit: int = 8) -> List[Dict[str, Any]]:
        """The newest messages that went out to this target, newest first (gate/referent.py)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,kind,meta_json,sent_at,provider_message_id FROM outbox WHERE target=? "
                "AND status='sent' ORDER BY sent_at DESC, id DESC LIMIT ?", (target, int(limit))).fetchall()
            return [dict(row) for row in rows]

    def outbox_counts(self) -> Dict[str, int]:
        counts = {status: 0 for status in ("queued", "sending", "sent", "delivered", "failed", "held", "deleted")}
        with self._lock:
            rows = self._db.execute("SELECT status,COUNT(*) AS n FROM outbox GROUP BY status").fetchall()
        counts.update({row["status"]: int(row["n"]) for row in rows})
        return counts

    # -- the Claude Code session surface (gate/sessionloop.py) ------------------------------------------
    def session_outbox(self, *, statuses: Tuple[str, ...] = ("queued", "sent"), since: float = 0,
                       target_prefix: str = "session:") -> List[Dict[str, Any]]:
        """Outbox items on the session surface in these states, oldest first (the transport's work list)."""
        marks = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM outbox WHERE mode='session' AND status IN ({marks}) AND created_at>=? "
                "AND target LIKE ? ORDER BY id", (*statuses, since, target_prefix + "%")).fetchall()
            return [dict(row) for row in rows]

    def set_session_outbox(self, row_id: int, status: str, meta: Dict[str, Any], *, error: str = "",
                           sent_at: Optional[float] = None, attempt: bool = False) -> None:
        """A session item's state as its transport reports it. Its first sent time is kept through delivery."""
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET status=?, last_error=?, meta_json=?, attempts=attempts+?, "
                "sent_at=COALESCE(sent_at, ?) WHERE id=? AND mode='session'",
                (status, error, json.dumps(meta, default=str), 1 if attempt else 0, sent_at, int(row_id)))
            self._db.commit()
        if status in ("sent", "delivered"):
            self._outbox_changed(row_id, "sent")

    def inbox_event_by_source(self, source: str, source_event_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM inbox_events WHERE source=? AND source_event_id=?",
                                   (source, source_event_id)).fetchone()
            return dict(row) if row else None

    def recent_outbox(self, since: float) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM outbox WHERE status IN ('queued','held','failed') "
                "AND created_at>=? ORDER BY created_at DESC,id DESC", (since,)).fetchall()
            return [dict(row) for row in rows]

    def retry_outbox(self, row_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox SET status='queued',attempts=0,last_error='',not_before=0 "
                "WHERE id=? AND status='failed'", (row_id,))
            self._db.commit()
            return cur.rowcount == 1

    # -- console views (read only) ----------------------------------------
    def console_inbox(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Newest inbox events with a short preview of the text, for the console."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,lane,source,kind,mode,status,attempts,error,created_at,meta_json,"
                "started_at,finished_at,substr(body,1,2000) AS preview,length(body) AS chars "
                "FROM inbox_events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def console_outbox(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Newest outbox rows with a short preview of the text, for the console."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,chat_id,target,mode,kind,status,attempts,last_error,not_before,"
                "created_at,sent_at,substr(text,1,240) AS preview,length(text) AS chars "
                "FROM outbox ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def console_message_texts(self, inbox_ids: List[int], outbox_ids: List[int]) -> Dict[str, Dict[int, str]]:
        """Whole text of the named inbox and outbox rows (the console lists carry only a short
        preview). Read only; the caller bounds the id lists."""
        out: Dict[str, Dict[int, str]] = {"in": {}, "out": {}}
        with self._lock:
            for key, table, col, ids in (("in", "inbox_events", "body", inbox_ids), ("out", "outbox", "text", outbox_ids)):
                if not ids:
                    continue
                marks = ",".join("?" for _ in ids)
                rows = self._db.execute(f"SELECT id,{col} AS t FROM {table} WHERE id IN ({marks})", tuple(int(i) for i in ids)).fetchall()
                out[key] = {int(r["id"]): str(r["t"] or "") for r in rows}
        return out

    def console_memory_stats(self, days: int = 14) -> Dict[str, Any]:
        """Read-only counts of what Blatbot holds, for the console's Memory page: stored
        messages (by kind, by day, distinct chats), sends reported back (sent outbox rows
        by kind), and task progress (tasks by state, the latest few, ledger entries)."""
        since = time.time() - days * 86400
        with self._lock:
            by_kind = self._db.execute("SELECT kind,COUNT(*) AS n FROM messages GROUP BY kind").fetchall()
            chats = self._db.execute("SELECT COUNT(DISTINCT chat_id) AS n FROM messages").fetchone()
            span = self._db.execute("SELECT MIN(created_at) AS first,MAX(created_at) AS last FROM messages").fetchone()
            recent = self._db.execute("SELECT created_at FROM messages WHERE created_at>=?", (since,)).fetchall()
            sent = self._db.execute(
                "SELECT kind,COUNT(*) AS n FROM outbox WHERE status='sent' GROUP BY kind").fetchall()
            task_states = self._db.execute("SELECT state,COUNT(*) AS n FROM tasks GROUP BY state").fetchall()
            latest = self._db.execute(
                "SELECT id,title,state,updated_at FROM tasks ORDER BY updated_at DESC LIMIT 8").fetchall()
            ledger = self._db.execute("SELECT COUNT(*) AS n FROM task_events").fetchone()
        per_day = [0] * days
        start = since
        for row in recent:
            index = int((float(row["created_at"]) - start) // 86400)
            if 0 <= index < days:
                per_day[index] += 1
        return {
            "messages": {
                "by_kind": {str(r["kind"]): int(r["n"]) for r in by_kind},
                "chats": int((chats or {})["n"] or 0) if chats else 0,
                "first_at": (span["first"] if span else None), "last_at": (span["last"] if span else None),
                "per_day": per_day,
            },
            "sent_by_kind": {str(r["kind"]): int(r["n"]) for r in sent},
            "tasks": {
                "by_state": {str(r["state"]): int(r["n"]) for r in task_states},
                "latest": [dict(r) for r in latest],
                "ledger_entries": int(ledger["n"] or 0) if ledger else 0,
            },
        }

    def console_followups(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Pending timers first (soonest due), then the most recent finished ones."""
        if not getattr(self, "followups_available", True):
            return []
        with self._lock:
            pending = self._db.execute(
                "SELECT * FROM followups WHERE status='pending' ORDER BY due_at, id").fetchall()
            done = self._db.execute(
                "SELECT * FROM followups WHERE status<>'pending' ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [dict(r) for r in pending] + [dict(r) for r in done]

    def console_chat_names(self, limit: int = 3000) -> Dict[str, str]:
        """chat_id -> the name of the last person who asked something there."""
        with self._lock:
            rows = self._db.execute(
                "SELECT chat_id,sender_name FROM requests WHERE sender_name IS NOT NULL "
                "AND sender_name<>'' ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        names: Dict[str, str] = {}
        for r in rows:
            names.setdefault(str(r["chat_id"]), str(r["sender_name"]))
        return names

    def console_task_requests(self, task_ids: List[int]) -> Dict[int, List[Request]]:
        """Every request of the given tasks, newest first, keyed by task id."""
        ids = [int(t) for t in task_ids if t is not None]
        if not ids:
            return {}
        with self._lock:
            rows = self._db.execute(
                "SELECT id,task_id FROM requests WHERE task_id IN (" + ",".join("?" * len(ids)) + ") "
                "ORDER BY id DESC", tuple(ids)).fetchall()
        out: Dict[int, List[Request]] = {}
        for r in rows:
            req = self.get_request(int(r["id"]))
            if req is not None:
                out.setdefault(int(r["task_id"]), []).append(req)
        return out

    def requeue_outbox_to(self, targets: List[str], sends: int) -> int:
        """Messages to these chats (the owner's own) that a stop cut off mid-send or left waiting: sent from here on,
        whatever their age. Their time is set to now so the clean-up of old replies to others leaves them."""
        if not targets:
            return 0
        marks = ",".join("?" for _ in targets)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE outbox SET status='queued', not_before=0, created_at=? WHERE target IN ({marks}) "
                "AND mode<>'session' AND attempts<? AND (status='sending' OR (status='queued' AND created_at<?))",
                (time.time(), *targets, int(sends), time.time() - 300))
            self._db.commit()
            return cur.rowcount

    def outbox_being_sent(self) -> List[Dict[str, Any]]:
        """Messages handed to their channel whose answer is not in yet."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM outbox WHERE status='sending'").fetchall()
        return [dict(row) for row in rows]

    def fail_interrupted_outbox(self) -> int:
        """A crashed send may already have reached its channel, so never repeat it."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox SET status='failed',last_error='interrupted mid-send, not retried' "
                "WHERE status='sending'")
            self._db.commit()
            return cur.rowcount

    def add_message(self, chat_id: str, kind: str, text: str, mode: str = "",
                    reply_to: Optional[int] = None, role: Optional[str] = None,
                    schedule_id: Optional[int] = None, note: str = "",
                    result_of: Optional[Dict[str, Any]] = None, memory: bool = True) -> int:
        """Store a message and return its id. Outbound messages carry `reply_to`
        (the inbound they respond to) and `role` ('ack' or 'answer'); an outbound
        schedule notice also carries `schedule_id`, so a bare reply on that thread
        can be understood as answering that schedule (see schedule_for_message). `note` is what a
        sent thing was for (gate/sentbrain.py): told to the memory graph with the words, never stored in them.
        `result_of` marks a finished task's one line with the request it stands for (add_result_note); memory=False
        leaves the memory graph to the caller."""
        from . import taskresult
        # A pasted key (a connection's API key, a token) is never kept in history or memory.
        from ..logredact import mask_credentials
        text = mask_credentials(text)
        with self._lock:
            route = self._db.execute("SELECT meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
            meta = json.loads(route['meta_json'] or '{}') if route else {}
            contact = meta.get('contact') or {}
            name = (contact.get('name') or '') if isinstance(contact, dict) else ''
            context = {'chat': meta.get('group_title') or meta.get('subject') or meta.get('sender_name') or name or 'Direct chat',
                       'speaker': meta.get('sender_name') or name or (_OWNER_FIRST if chat_id == 'owner' else 'Sender')}
            if result_of:
                context[taskresult.CONTEXT_KEY] = dict(result_of)
            now = time.time()
            cur = self._db.execute(
                "INSERT INTO messages(chat_id,kind,mode,text,created_at,reply_to,role,schedule_id,context_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (chat_id, kind, mode, text, now, reply_to, role, schedule_id, json.dumps(context)),
            )
            self._db.commit()
            message_id = int(cur.lastrowid)
        if kind == "inbound" and "granola.ai" in text.lower():
            # A Granola call shared in a Telegram chat is read and kept in the brain (gate/sharednotes.py).
            from . import sharednotes
            sharednotes.notice_stored(self, message_id, chat_id, kind, mode, text, context)
        # Long-term memory (gate/graphmem.py): queued, never blocks, never raises. The episode's time is the row's own.
        if graphmem.enabled() and memory:
            graphmem.record(chat_id, kind, text, mode, created_at=now, message_id=message_id,
                            speaker=self.memory_speaker(chat_id) if kind == "inbound" else "",
                            role=role or "", note=note)
        return message_id

    def add_result_note(self, chat_id: str, note: str) -> int:
        """A finished task's note ("Task #N done: ...\nResult:\n...") in the chat, kept once (gate/taskresult.py):
        the row holds one line and names the request whose record keeps the result; the memory graph still learns
        from the whole note, as an episode that points at the request. Any other note is stored as it is."""
        from ..logredact import mask_credentials
        from . import taskresult
        text = mask_credentials(str(note or ""))
        parts = taskresult.split(text)
        req = self.get_request(parts[0]) if parts else None
        if req is None:
            return self.add_message(chat_id, "system", note)
        rid, head, result = parts
        mid = self.add_message(chat_id, "system", taskresult.line_of(head, result),
                               result_of=taskresult.context_of(req, head), memory=False)
        if graphmem.enabled():
            row = self.message_row(mid) or {}
            graphmem.record_result(chat_id, text, message_id=mid, created_at=row.get("created_at"), request=req,
                                   result=result)
        return mid

    def message_context(self, mid: Optional[int]) -> str:
        """A stored message's context_json (who, which chat, what it stands for), or "{}"."""
        if not mid:
            return "{}"
        with self._lock:
            row = self._db.execute("SELECT context_json FROM messages WHERE id=?", (int(mid),)).fetchone()
        return str((row["context_json"] if row else None) or "{}")

    def note_shares(self, note_id: str) -> List[Dict[str, Any]]:
        """Where a kept Granola note was shared (gate/sharednotes.py): via, chat and message of each share."""
        from . import sharednotes
        return sharednotes.shares_of(self, note_id)

    def memory_speaker(self, chat_id: str) -> str:
        """Who writes this chat's inbound messages, for the memory graph. "" if unknown."""
        try:
            with self._lock:
                row = self._db.execute("SELECT meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
            return graphmem.speaker_from_meta(chat_id, row["meta_json"]) if row else ""
        except Exception:  # noqa: BLE001 - memory must never break storing a message
            return ""

    def message_row(self, mid: Optional[int]) -> Optional[Dict[str, Any]]:
        """One stored message ({id, chat_id, kind, mode, created_at}), or None."""
        if not mid:
            return None
        with self._lock:
            row = self._db.execute("SELECT id,chat_id,kind,mode,created_at FROM messages WHERE id=?",
                                   (int(mid),)).fetchone()
        return dict(row) if row else None

    def message_source_id(self, mid: Optional[int]) -> str:
        """The provider's id of a stored inbound message (record_inbound_arrival's source_id), or ""."""
        if not mid:
            return ""
        with self._lock:
            row = self._db.execute("SELECT context_json FROM messages WHERE id=?", (int(mid),)).fetchone()
        try:
            return str(json.loads((row["context_json"] if row else None) or "{}").get("source_id") or "")
        except (ValueError, TypeError):
            return ""

    def responses_to(self, inbound_id: int) -> List[str]:
        """Roles of the outbound messages already sent for one inbound message."""
        if not inbound_id:
            return []
        with self._lock:
            rows = self._db.execute("SELECT role FROM messages WHERE reply_to=? AND kind='outbound' ORDER BY id",
                                    (inbound_id,)).fetchall()
        return [r["role"] or "answer" for r in rows]

    def answered_since(self, inbound_id: int, since: float) -> bool:
        """Whether an answer to this message went out at or after `since`."""
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM messages WHERE reply_to=? AND kind='outbound' AND created_at>=? "
                "AND (role IS NULL OR role='answer') LIMIT 1", (int(inbound_id or 0), float(since))).fetchone() is not None

    def mark_owner_thread(self, chat_id: str, mode: str = "") -> None:
        """Remember that this thread is the owner's. Notices have to reach his record even
        when no session for him is live in memory, which is the usual case overnight."""
        if not chat_id:
            return
        # json_set is sqlite-only; Postgres's jsonb_set has a similar shape
        # but needs the target cast to jsonb and the new value as a jsonb
        # literal, and returns jsonb (meta_json is stored as TEXT -- see the
        # migration note on keeping JSON columns as text -- so the result is
        # cast back to text to match).
        if self._is_pg:
            set_owner_expr = (
                "jsonb_set(COALESCE(threads.meta_json,'{}')::jsonb, '{owner}', '1', true)::text"
            )
        else:
            set_owner_expr = "json_set(COALESCE(threads.meta_json,'{}'),'$.owner',1)"
        with self._lock:
            self._db.execute(
                "INSERT INTO threads(chat_id,state,mode,meta_json,updated_at) VALUES(?,?,?,?,?) "
                f"ON CONFLICT(chat_id) DO UPDATE SET meta_json={set_owner_expr}, "
                "mode=COALESCE(excluded.mode, threads.mode), updated_at=excluded.updated_at",
                (chat_id, "idle", mode or None, '{"owner": 1}', time.time()),
            )
            self._db.commit()

    def last_inbound_at(self, chat_ids: List[str]) -> Optional[float]:
        """When the newest inbound message on any of these records arrived (epoch seconds), or None."""
        ids = [str(c) for c in chat_ids if str(c or "")]
        if not ids:
            return None
        marks = ",".join("?" for _ in ids)
        with self._lock:
            row = self._db.execute(f"SELECT MAX(created_at) AS at FROM messages WHERE kind='inbound' "
                                   f"AND chat_id IN ({marks})", tuple(ids)).fetchone()
        at = row["at"] if row is not None else None
        return float(at) if at is not None else None

    def owner_threads(self) -> List[str]:
        """Every thread known to be the owner's, newest first."""
        with self._lock:
            if self._is_pg:
                rows = self._db.execute(
                    "SELECT chat_id FROM threads WHERE "
                    "(COALESCE(meta_json,'{}')::jsonb->>'owner') IN ('1','true') "
                    "ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT chat_id FROM threads WHERE json_extract(COALESCE(meta_json,'{}'),'$.owner')=1 "
                    "ORDER BY updated_at DESC"
                ).fetchall()
        return [str(r["chat_id"]) for r in rows]

    # -- who may act without asking ------------------------------------------
    def _ensure_trust(self) -> None:
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS roles (
                  name TEXT PRIMARY KEY,
                  scopes TEXT NOT NULL DEFAULT '[]',
                  note TEXT NOT NULL DEFAULT '',
                  updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS trust (
                  key TEXT PRIMARY KEY,
                  person TEXT NOT NULL DEFAULT '',
                  role TEXT NOT NULL DEFAULT '',
                  scopes TEXT NOT NULL DEFAULT '[]',
                  note TEXT NOT NULL DEFAULT '',
                  updated_at REAL NOT NULL DEFAULT 0
                );
            """)
            self._db.commit()

    def set_role(self, name: str, scopes: List[str], note: str = "") -> None:
        """A named level of trust and the scopes it may use without asking the owner."""
        if name.strip().lower() == self.COMMANDER_ROLE and list(dict.fromkeys(s for s in scopes if s)):
            raise PermissionError("the commander role's scopes are always empty and cannot be changed")
        self._ensure_trust()
        with self._lock:
            self._db.execute(
                "INSERT INTO roles(name,scopes,note,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET scopes=excluded.scopes, note=excluded.note, "
                "updated_at=excluded.updated_at",
                (name.strip().lower(), json.dumps(sorted(set(scopes))), note, time.time()))
            self._db.commit()

    def drop_role(self, name: str) -> None:
        name = name.strip().lower()
        if name == self.COMMANDER_ROLE:
            raise PermissionError("the commander role cannot be deleted")
        self._ensure_trust()
        with self._lock:
            self._db.execute("DELETE FROM roles WHERE name=?", (name,))
            self._strip_role_locked(name)
            if self._has_table("role_chats"):
                self._db.execute("DELETE FROM role_chats WHERE role=?", (name,))
            self._db.commit()

    def _strip_role_locked(self, name: str) -> None:
        """Remove one role name from every person/trust row that holds it, so a
        deleted role does not leave a dangling name in their comma list. Assumes
        self._lock is already held."""
        now = time.time()
        for table, pk in (("persons", "id"), ("trust", "key")):
            rows = self._db.execute(f"SELECT {pk} AS pk, role FROM {table}").fetchall()
            for r in rows:
                names = role_names(r["role"])
                if name in names:
                    kept = self._roles_or_default([n for n in names if n != name])
                    self._db.execute(f"UPDATE {table} SET role=?, updated_at=? WHERE {pk}=?",
                                      (", ".join(kept), now, r["pk"]))

    def rename_role(self, old_name: str, new_name: str) -> Dict[str, Any]:
        """Rename a role, rewriting it on every person/trust row that holds it so
        they keep the role (and its scopes) under its new name."""
        old_name = (old_name or "").strip().lower()
        new_name = (new_name or "").strip().lower()
        if not new_name:
            raise ValueError("new name is required")
        if old_name == self.COMMANDER_ROLE:
            raise PermissionError("the commander role cannot be renamed")
        if new_name == self.COMMANDER_ROLE:
            raise PermissionError("no role can be renamed to commander")
        self._ensure_trust()
        with self._lock:
            existing = self._db.execute("SELECT * FROM roles WHERE name=?", (old_name,)).fetchone()
            if existing is None:
                raise KeyError(f"no such role: {old_name}")
            if old_name != new_name:
                clash = self._db.execute("SELECT 1 FROM roles WHERE name=?", (new_name,)).fetchone()
                if clash:
                    raise ValueError(f"a role named {new_name} already exists")
                now = time.time()
                self._db.execute(
                    "INSERT INTO roles(name,scopes,note,updated_at) VALUES(?,?,?,?)",
                    (new_name, existing["scopes"], existing["note"], now))
                self._db.execute("DELETE FROM roles WHERE name=?", (old_name,))
                if self._has_table("role_chats"):
                    self._db.execute("UPDATE role_chats SET role=? WHERE role=?", (new_name, old_name))
                for table, pk in (("persons", "id"), ("trust", "key")):
                    rows = self._db.execute(f"SELECT {pk} AS pk, role FROM {table}").fetchall()
                    for r in rows:
                        names = role_names(r["role"])
                        if old_name in names:
                            names = [new_name if n == old_name else n for n in names]
                            self._db.execute(f"UPDATE {table} SET role=?, updated_at=? WHERE {pk}=?",
                                              (", ".join(names), now, r["pk"]))
            self._db.commit()
        row = next((r for r in self.roles() if r["name"] == new_name), None)
        if row is None:
            raise KeyError(f"no such role: {new_name}")
        return row

    def roles(self) -> List[Dict[str, Any]]:
        self._ensure_trust()
        with self._lock:
            rows = self._db.execute("SELECT * FROM roles ORDER BY name").fetchall()
        return [{"name": r["name"], "scopes": json.loads(r["scopes"] or "[]"), "note": r["note"]} for r in rows]

    # -- roles bound to group chats (gate/chatroles.py) ------------------------
    # A binding is the owner's own setting, kept here with the roles. Who holds a bound role is worked out from who is
    # in the chat (the account ledger's lists and what the bot heard), never written into anyone's role text.

    def _has_table(self, name: str) -> bool:
        """Whether one of this module's lazily made tables exists (cached once it does). Reads never make one, so a
        read-only look at a database leaves it as it was."""
        if name in self._have_tables:
            return True
        if self._is_pg:
            row = self._db.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() "
                                   "AND table_name=?", (name,)).fetchone()
        else:
            row = self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        if row is not None:
            self._have_tables.add(name)
        return row is not None

    def _binding_tables_locked(self) -> None:
        real = "DOUBLE PRECISION" if self._is_pg else "REAL"
        self._db.execute("CREATE TABLE IF NOT EXISTS role_chats (role TEXT NOT NULL, chat TEXT NOT NULL, "
                         f"title TEXT NOT NULL DEFAULT '', created_at {real} NOT NULL DEFAULT 0, PRIMARY KEY (role, chat))")
        self._db.execute("CREATE TABLE IF NOT EXISTS chat_seen (chat TEXT NOT NULL, tg_id TEXT NOT NULL, "
                         f"at {real} NOT NULL DEFAULT 0, PRIMARY KEY (chat, tg_id))")
        self._have_tables.update({"role_chats", "chat_seen"})

    def _bindings_unlocked(self) -> Dict[str, List[Dict[str, str]]]:
        if not self._has_table("role_chats"):
            return {}
        out: Dict[str, List[Dict[str, str]]] = {}
        for r in self._db.execute("SELECT role, chat, title FROM role_chats ORDER BY role, created_at, chat").fetchall():
            if r["role"] == self.COMMANDER_ROLE:
                continue        # never a holder, whatever a manual edit left behind
            out.setdefault(r["role"], []).append({"chat": r["chat"], "title": r["title"] or ""})
        return out

    def role_chat_bindings(self) -> Dict[str, List[Dict[str, str]]]:
        """role -> [{"chat": Telegram chat id, "title"}]: the group chats whose members hold each role."""
        with self._lock:
            return self._bindings_unlocked()

    def bind_role_chat(self, role: str, chat: Any, title: str = "") -> bool:
        """Everyone in this Telegram group chat holds `role` while they are in it. True when it was not bound yet. The
        commander role can never be bound; an unknown role or a chat that is not a Telegram group is refused."""
        from . import chatroles
        name = " ".join(str(role or "").split()).lower()
        c = chatroles.norm_chat(chat)
        if name == self.COMMANDER_ROLE:
            raise PermissionError("the commander role cannot be bound to a chat")
        if not c:
            raise ValueError("only a Telegram group chat can be bound to a role")
        self._ensure_trust()
        with self._lock:
            if self._db.execute("SELECT 1 FROM roles WHERE name=?", (name,)).fetchone() is None:
                raise KeyError(f"no such role: {name}")
            self._binding_tables_locked()
            if self._db.execute("SELECT 1 FROM role_chats WHERE role=? AND chat=?", (name, c)).fetchone():
                if title:
                    self._db.execute("UPDATE role_chats SET title=? WHERE role=? AND chat=?", (title, name, c))
                    self._db.commit()
                return False
            self._db.execute("INSERT INTO role_chats(role,chat,title,created_at) VALUES(?,?,?,?)",
                             (name, c, " ".join(str(title or "").split()), time.time()))
            self._db.commit()
        from . import brainaccess
        brainaccess.clear_cache()
        return True

    def unbind_role_chat(self, role: str, chat: Any) -> bool:
        """The chat no longer gives the role. True when it was bound. Hand grants are untouched."""
        from . import chatroles
        name = " ".join(str(role or "").split()).lower()
        c = chatroles.norm_chat(chat)
        with self._lock:
            if not c or not self._has_table("role_chats"):
                return False
            hit = self._db.execute("SELECT 1 FROM role_chats WHERE role=? AND chat=?", (name, c)).fetchone()
            if hit:
                self._db.execute("DELETE FROM role_chats WHERE role=? AND chat=?", (name, c))
                self._db.commit()
        from . import brainaccess
        brainaccess.clear_cache()
        return bool(hit)

    def bound_chats(self) -> Dict[str, str]:
        """Every bound chat -> its title (any role)."""
        out: Dict[str, str] = {}
        for rows in self.role_chat_bindings().values():
            for b in rows:
                out[b["chat"]] = out.get(b["chat"]) or b["title"]
        return out

    def note_chat_seen(self, chat: Any, tg_id: Any, at: Optional[float] = None) -> bool:
        """The bot heard this Telegram user in this group (the bot's own view of who is in a bound chat). Kept for
        bound chats only; True when kept."""
        from . import chatroles
        c = chatroles.norm_chat(chat)
        tid = str(tg_id or "").strip()
        if not c or not tid.isdigit() or tid == str(self._approver_telegram_id or ""):
            return False
        with self._lock:
            if not self._has_table("role_chats") or not self._db.execute(
                    "SELECT 1 FROM role_chats WHERE chat=?", (c,)).fetchone():
                return False
            self._binding_tables_locked()
            now = float(at) if at is not None else time.time()
            self._db.execute("INSERT INTO chat_seen(chat,tg_id,at) VALUES(?,?,?) "
                             "ON CONFLICT(chat, tg_id) DO UPDATE SET at=excluded.at", (c, tid, now))
            self._db.commit()
        return True

    def _seen_unlocked(self, chats: List[str]) -> Dict[str, Dict[str, float]]:
        if not chats or not self._has_table("chat_seen"):
            return {}
        marks = ",".join("?" for _ in chats)
        out: Dict[str, Dict[str, float]] = {}
        for r in self._db.execute(f"SELECT chat, tg_id, at FROM chat_seen WHERE chat IN ({marks})", list(chats)).fetchall():
            out.setdefault(r["chat"], {})[str(r["tg_id"])] = float(r["at"] or 0)
        return out

    def _chat_state_unlocked(self) -> Tuple[Dict[str, List[str]], Dict[str, Any], Dict[str, Dict[str, float]], List[str]]:
        from . import chatroles
        bindings = {role: [b["chat"] for b in rows] for role, rows in self._bindings_unlocked().items()}
        if not bindings:
            return {}, {}, {}, []
        chats = sorted({c for cs in bindings.values() for c in cs})
        exclude = [x for x in (str(self._approver_telegram_id or ""),) if x]
        return bindings, chatroles.raw_lists(), self._seen_unlocked(chats), exclude

    def _chat_holds_unlocked(self, now: Optional[float] = None) -> Dict[str, Dict[str, List[str]]]:
        """Telegram id -> {role: [chats]} for every role held through a bound chat now. Raises on a store error."""
        from . import chatroles
        bindings, lists, seen, exclude = self._chat_state_unlocked()
        if not bindings:
            return {}
        return chatroles.holds(bindings, lists, seen, now, exclude)

    def chat_holds(self, now: Optional[float] = None) -> Dict[str, Dict[str, List[str]]]:
        with self._lock:
            return self._chat_holds_unlocked(now)

    def bound_chat_members(self) -> Dict[str, set]:
        """Bound chat -> the Telegram ids in it now: who reads its stored contents (gate/brainaccess.py)."""
        from . import chatroles
        with self._lock:
            bindings, lists, seen, exclude = self._chat_state_unlocked()
        return chatroles.chat_members(bindings, lists, seen, None, exclude) if bindings else {}

    def _commander_pin_unlocked(self) -> str:
        if not self._has_table("settings"):
            return ""
        row = self._db.execute("SELECT value FROM settings WHERE name='commander_person_id'").fetchone()
        return (self._resolve_person(str(row["value"])) or "") if row and row["value"] else ""

    def _chat_roles_of(self, person_id: str, tg_ids: List[str], holds: Dict[str, Dict[str, List[str]]],
                       commander: str) -> Dict[str, List[str]]:
        """role -> [chats] one person holds through bound chats. The commander person never holds one this way."""
        if not holds or (commander and person_id == commander):
            return {}
        out: Dict[str, List[str]] = {}
        for tg in tg_ids:
            for role, chats in (holds.get(str(tg)) or {}).items():
                for c in chats:
                    if c not in out.setdefault(role, []):
                        out[role].append(c)
        return out

    def _attach_chat_roles(self, row: Dict[str, Any], holds: Optional[Dict[str, Dict[str, List[str]]]] = None,
                           commander: Optional[str] = None) -> Dict[str, Any]:
        """Put "chat_roles" (role names) and "chat_role_chats" ({role: [chats]}) on a person row that carries its
        contacts. Any error leaves them empty: a person the lists cannot place holds nothing through a chat."""
        try:
            if holds is None:
                holds = self._chat_holds_unlocked()
            if commander is None:
                commander = self._commander_pin_unlocked()
            tg = [str(c["value"]) for c in row.get("contacts") or [] if c.get("kind") == "telegram"]
            held = self._chat_roles_of(row.get("id") or "", tg, holds, commander)
        except Exception:  # noqa: BLE001 - fails closed: no role through a chat
            logger.warning("chat roles: could not work out the holds for a person", exc_info=True)
            held = {}
        row["chat_roles"] = sorted(held)
        row["chat_role_chats"] = held
        return row

    def set_trust(self, key: str, *, person: str = "", role: str = "", scopes: Optional[List[str]] = None,
                  note: str = "") -> None:
        """Legacy single-handle grant, now a thin view over the person model: the handle's
        contact is found or created, the person it is attached to (creating one if the
        handle was unlinked) gets the role/scopes/note/display. Kept for every old caller
        (console upsert_person, role-member add/remove) so they go through the person
        without needing their own rewrite."""
        norm = self.normalize_contact_value(key)
        kind = self.guess_contact_kind(key)
        new_scopes = sorted(set(scopes or []))
        if new_scopes:
            raise DirectGrantError("A person can't be given scopes directly; only a role grants permissions.")
        with self._lock:
            existing = self._db.execute(
                "SELECT * FROM contacts WHERE kind=? AND value=?", (kind, norm)
            ).fetchone()
            now = time.time()
            self._commander_person_id_locked()  # sync the role column before reading it
            if existing and existing["person_id"]:
                pid = self._resolve_person(existing["person_id"])
                old_row = self._person_row(pid) or {}
                old_names = role_names(old_row.get("role"))
            else:
                pid = self._new_id("p")
                old_names = []
            # Guarded before any row is written, with the lock already held: a
            # new person can never be born holding commander, and an existing
            # person's commander membership/scopes can never change through here.
            self._guard_commander_write(pid, old_names=old_names,
                                        new_names=role_names(role), new_scopes=new_scopes)
            if not (existing and existing["person_id"]):
                self._db.execute(
                    "INSERT INTO persons(id,display,role,scopes,note,display_source,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (pid, person or key, self.DEFAULT_ROLE, "[]", "",
                                                "hand" if person else "", now, now))
                if existing:
                    self._db.execute("UPDATE contacts SET person_id=?, updated_at=? WHERE id=?",
                                      (pid, now, existing["id"]))
                else:
                    self._db.execute(
                        "INSERT INTO contacts(id,person_id,kind,value,raw_value,source,last_seen,"
                        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (self._new_id("c"), pid, kind, norm, key, "manual", now, now, now))
            self._db.execute(
                "UPDATE persons SET display=?, role=?, scopes=?, note=?, updated_at=? WHERE id=?",
                (person or self._person_row(pid).get("display") or key,
                 ", ".join(self._roles_or_default(role_names(role))), "[]", note, now, pid))
            self._db.commit()

    def drop_trust(self, key: str) -> None:
        """Legacy single-handle removal: detach and delete that one contact. If it was
        the person's only contact, the person goes too; otherwise the person (and its
        remaining contacts) stays, with role/scopes left as they were. Refused on an
        approver-handle contact, and refused if it would delete the commander person
        (their last contact)."""
        norm = self.normalize_contact_value(key)
        kind = self.guess_contact_kind(key)
        with self._lock:
            existing = self._db.execute(
                "SELECT * FROM contacts WHERE kind=? AND value=?", (kind, norm)
            ).fetchone()
            if existing is None:
                return
            if self._is_approver_handle(existing["kind"], existing["value"]):
                raise PermissionError("an approver-handle contact cannot be removed")
            pid = existing["person_id"]
            cmdr_pid = self._commander_person_id_locked()
            if pid and pid == cmdr_pid:
                remaining = self._db.execute(
                    "SELECT COUNT(*) AS n FROM contacts WHERE person_id=?", (pid,)
                ).fetchone()["n"]
                if remaining <= 1:
                    raise PermissionError("the commander person's last contact cannot be removed")
            self._db.execute("DELETE FROM contacts WHERE id=?", (existing["id"],))
            if pid:
                remaining = self._db.execute(
                    "SELECT COUNT(*) AS n FROM contacts WHERE person_id=?", (pid,)
                ).fetchone()["n"]
                if remaining == 0:
                    self._db.execute("DELETE FROM persons WHERE id=?", (pid,))
                    self._db.execute("UPDATE persons SET merged_into=NULL WHERE merged_into=?", (pid,))
            self._db.commit()

    def trusted(self) -> List[Dict[str, Any]]:
        """One row per contact of every live (non-merged) person, in the old trust-row
        shape plus person_id/contact_id so the console can group them back into people."""
        with self._lock:
            rows = self._db.execute(
                "SELECT c.id AS contact_id, c.person_id AS person_id, c.kind AS kind, c.value AS value, "
                "p.display AS person, p.role AS role, p.scopes AS scopes, p.note AS note "
                "FROM contacts c JOIN persons p ON p.id = c.person_id "
                "WHERE c.person_id IS NOT NULL AND p.merged_into IS NULL "
                "ORDER BY p.display, c.value"
            ).fetchall()
            try:
                holds, cmdr = self._chat_holds_unlocked(), self._commander_pin_unlocked()
            except Exception:  # noqa: BLE001 - fails closed
                logger.warning("chat roles: could not work out the holds", exc_info=True)
                holds, cmdr = {}, ""
        tg_by_person: Dict[str, List[str]] = {}
        for r in rows:
            if r["kind"] == "telegram":
                tg_by_person.setdefault(r["person_id"], []).append(str(r["value"]))
        chat = {pid: self._chat_roles_of(pid, ids, holds, cmdr) for pid, ids in tg_by_person.items()}
        return [{"key": r["value"], "person": r["person"], "role": r["role"] or "",
                 "scopes": [], "note": r["note"] or "",
                 "person_id": r["person_id"], "contact_id": r["contact_id"], "contact_kind": r["kind"],
                 "chat_roles": sorted(chat.get(r["person_id"]) or {}),
                 "chat_role_chats": chat.get(r["person_id"]) or {}}
                for r in rows]

    def trust_for(self, keys: List[str]) -> Dict[str, Any]:
        """What this sender may do without asking, via resolve_handles. Zero or
        conflicting matches both grant nothing -- that is the safe default for an
        unknown sender, and the deliberate choice when two different people's handles
        land on the same message."""
        result = self.resolve_handles(keys)
        return {"role": result["role"], "scopes": result["scopes"], "person": result["person"]}

    def known_people(self) -> List[Dict[str, Any]]:
        """Let the console show known contacts before the owner grants them anything."""
        with self._lock:
            rows = self._db.execute(
                "SELECT key, MAX(display) AS person FROM people GROUP BY key ORDER BY person, key"
            ).fetchall()
        merged: Dict[str, Dict[str, Any]] = {
            r["key"]: {"key": r["key"], "person": r["person"] or "", "channels": [], "last_seen": 0.0}
            for r in rows
        }
        for row in self.synced_people():
            entry = merged.setdefault(row["key"], {
                "key": row["key"], "person": "", "channels": [], "last_seen": 0.0,
            })
            if row.get("person") and (not entry["person"] or len(row["person"]) > len(entry["person"])):
                entry["person"] = row["person"]
            entry["channels"] = sorted(set(entry.get("channels") or []) | set(row.get("channels") or []))
            entry["last_seen"] = max(entry.get("last_seen") or 0.0, row.get("last_seen") or 0.0)
        return sorted(merged.values(), key=lambda r: ((r.get("person") or "").lower(), r["key"]))

    def _ensure_synced_people(self) -> None:
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS synced_people (
                  key TEXT PRIMARY KEY,
                  person TEXT NOT NULL DEFAULT '',
                  channels TEXT NOT NULL DEFAULT '[]',
                  last_seen REAL NOT NULL DEFAULT 0
                );
            """)
            self._db.commit()

    def remember_synced_people(self, rows: List[Dict[str, Any]]) -> None:
        """Merge directory rows from an Inkbox sync. Never touches trust or roles."""
        self._ensure_synced_people()
        # Scalar multi-arg MAX(a,b) is sqlite-only; Postgres needs GREATEST(a,b).
        last_seen_expr = ("GREATEST(synced_people.last_seen, excluded.last_seen)" if self._is_pg
                          else "MAX(synced_people.last_seen, excluded.last_seen)")
        with self._lock:
            for row in rows:
                self._db.execute(
                    "INSERT INTO synced_people(key,person,channels,last_seen) VALUES(?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "person=CASE WHEN length(excluded.person) > length(synced_people.person) "
                    "THEN excluded.person ELSE synced_people.person END, "
                    "channels=excluded.channels, "
                    f"last_seen={last_seen_expr}",
                    (row["key"], row.get("person") or "", json.dumps(row.get("channels") or []),
                     float(row.get("last_seen") or 0)),
                )
            self._db.commit()

    def synced_people(self) -> List[Dict[str, Any]]:
        self._ensure_synced_people()
        with self._lock:
            rows = self._db.execute("SELECT * FROM synced_people").fetchall()
        return [{"key": r["key"], "person": r["person"],
                 "channels": json.loads(r["channels"] or "[]"), "last_seen": r["last_seen"]} for r in rows]

    # -- person-centric trust model --------------------------------------
    # One human is a `person` row (stable id, display name, role, scopes, note).
    # Any number of `contacts` (email/phone/telegram/imessage/name/other) point at
    # a person; a contact with person_id=NULL was seen but never attached to anyone
    # ("unlinked"). Role and scopes live ONLY on the person. The old trust/roles
    # tables are left in place untouched for rollback; trusted()/set_trust()/
    # drop_trust()/trust_for() below are now thin views over persons+contacts so
    # every existing caller (manager.trust_for, the console role/people views, the
    # people sync) goes through the person without having to change its own code.

    @staticmethod
    def _new_id(prefix: str) -> str:
        import uuid
        return f"{prefix}_{uuid.uuid4().hex[:12]}"

    @staticmethod
    def guess_contact_kind(value: str) -> str:
        v = (value or "").strip()
        if v.lower().startswith("telegram:"):
            return "telegram"
        if "@" in v:
            return "email"
        digits = re.sub(r"\D", "", v)
        if len(digits) >= 7 and not any(c.isalpha() for c in v):
            return "phone"
        if not v:
            return "other"
        return "name"

    @staticmethod
    def normalize_contact_value(value: str) -> str:
        """Same normalisation the old trust key used, so a migrated contact collides
        with the same value a live message arrives on."""
        v = str(value or "").strip()
        if v.lower().startswith("telegram:"):
            v = v.split(":", 1)[1]
        return _trust_key(v)

    @classmethod
    def contact_value(cls, kind: str, value: str) -> str:
        return cls.normalize_contact_value(value)

    def _persons_cols(self) -> set:
        return {r["name"] for r in self._db.execute("PRAGMA table_info(persons)")}

    def _resolve_person(self, person_id: Optional[str]) -> Optional[str]:
        """Follow merged_into to the live person a (possibly merged) id now points at."""
        seen = set()
        pid = person_id
        while pid and pid not in seen:
            seen.add(pid)
            row = self._db.execute("SELECT merged_into FROM persons WHERE id=?", (pid,)).fetchone()
            if row is None:
                return None
            if not row["merged_into"]:
                return pid
            pid = row["merged_into"]
        return None

    def _person_row(self, person_id: str) -> Optional[Dict[str, Any]]:
        r = self._db.execute("SELECT * FROM persons WHERE id=?", (person_id,)).fetchone()
        if r is None:
            return None
        return {
            "id": r["id"], "display": r["display"], "role": r["role"],
            # A person holds no permissions of their own: only their roles do. The old
            # direct-grant column is never read (migrate_direct_scopes moved it into roles).
            "scopes": [], "note": r["note"],
            "merged_into": r["merged_into"], "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "met_in": json.loads(r["met_in"] or "[]"), "first_seen": r["first_seen"] or 0,
            "display_source": r["display_source"] or "",
            "alt_names": json.loads(r["alt_names"] or "[]"),
            "contact_name": r["contact_name"] or "",
            "contact_handles": json.loads(r["contact_handles"] or "[]"),
            "contact_matched_at": r["contact_matched_at"] or 0,
        }

    def _contact_rows(self, person_id: str) -> List[Dict[str, Any]]:
        rows = self._db.execute(
            "SELECT * FROM contacts WHERE person_id=? ORDER BY kind, value", (person_id,)
        ).fetchall()
        return [self._contact_dict(r) for r in rows]

    @staticmethod
    def _contact_dict(r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": r["id"], "person_id": r["person_id"], "kind": r["kind"], "value": r["value"],
            "raw_value": r["raw_value"], "source": r["source"], "last_seen": r["last_seen"],
            "created_at": r["created_at"], "updated_at": r["updated_at"],
        }

    def create_person(self, *, display: str = "", role: str = "", scopes: Optional[List[str]] = None,
                       note: str = "") -> Dict[str, Any]:
        pid = self._new_id("p")
        now = time.time()
        new_names = self._roles_or_default(role_names(role))
        new_scopes = sorted(set(scopes or []))
        if new_scopes:
            raise DirectGrantError("A person can't be given scopes directly; only a role grants permissions.")
        with self._lock:
            # A brand-new person is never the pinned commander (their id does not
            # exist yet), so this only ever refuses an attempt to create someone
            # already holding the commander role.
            self._guard_commander_write(pid, old_names=[], new_names=new_names, new_scopes=new_scopes)
            self._db.execute(
                "INSERT INTO persons(id,display,role,scopes,note,display_source,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (pid, display.strip(), ", ".join(new_names), "[]", note,
                 "hand" if display.strip() else "", now, now),
            )
            self._db.commit()
        return self.get_person(pid)

    def update_person(self, person_id: str, *, display: Optional[str] = None, role: Optional[str] = None,
                       scopes: Optional[List[str]] = None, note: Optional[str] = None) -> Dict[str, Any]:
        live = self._resolve_person(person_id)
        if live is None:
            raise KeyError(f"no such person: {person_id}")
        fields, values = [], []
        if scopes:
            raise DirectGrantError("A person can't be given scopes directly; only a role grants permissions.")
        if display is not None:
            # A name set by hand wins from now on; the name it replaces stays as an alternate.
            current = self.get_person(live) or {}
            new_display = display.strip()
            fields.append("display=?"); values.append(new_display)
            if new_display and new_display != (current.get("display") or ""):
                alts = list(current.get("alt_names") or [])
                if current.get("display") and current["display"] not in alts:
                    alts.append(current["display"])
                alts = [a for a in alts if a != new_display]
                fields.append("display_source=?"); values.append("hand")
                fields.append("alt_names=?"); values.append(json.dumps(alts))
        new_names = self._roles_or_default(role_names(role)) if role is not None else None
        if role is not None:
            fields.append("role=?"); values.append(", ".join(new_names))
        new_scopes = None
        if note is not None:
            fields.append("note=?"); values.append(note)
        fields.append("updated_at=?"); values.append(time.time())
        with self._lock:
            self._commander_person_id_locked()  # sync the role column before reading it
            old_row = self._person_row(live) or {}
            # If role is given but drops "commander" for the commander person
            # (e.g. role="helper"), that is a refused removal, not a silent
            # demotion -- same rule as removing the role explicitly.
            self._guard_commander_write(live, old_names=role_names(old_row.get("role")),
                                        new_names=new_names, new_scopes=new_scopes)
            self._db.execute(f"UPDATE persons SET {', '.join(fields)} WHERE id=?", (*values, live))
            self._db.commit()
        return self.get_person(live)

    def delete_person(self, person_id: str) -> bool:
        live = self._resolve_person(person_id)
        if live is None:
            return False
        with self._lock:
            if live == self._commander_person_id_locked():
                raise PermissionError("the commander person cannot be deleted")
            self._db.execute("UPDATE contacts SET person_id=NULL, updated_at=? WHERE person_id=?",
                              (time.time(), live))
            # Anyone merged into the person being deleted is deleted too, not resurrected:
            # merged_into=NULL would bring them back to the list with whatever stale
            # role/scopes they held before the merge, which nobody asked for.
            self._db.execute("DELETE FROM persons WHERE merged_into=?", (live,))
            self._db.execute("DELETE FROM persons WHERE id=?", (live,))
            self._db.commit()
        return True

    def get_person(self, person_id: str, *, _holds: Optional[Dict[str, Any]] = None,
                   _commander: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One live person with their contacts, and the roles they hold through a bound group chat ("chat_roles",
        "chat_role_chats"; the role text holds only what was given by hand)."""
        live = self._resolve_person(person_id)
        if live is None:
            return None
        row = self._person_row(live)
        if row is None:
            return None
        row["contacts"] = self._contact_rows(live)
        return self._attach_chat_roles(row, _holds, _commander)

    def list_people(self) -> List[Dict[str, Any]]:
        """Every live person with their contacts, newest-created last; merged-away
        persons are not listed (follow merged_into to find who absorbed them)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id FROM persons WHERE merged_into IS NULL ORDER BY display, id"
            ).fetchall()
            try:
                holds, cmdr = self._chat_holds_unlocked(), self._commander_pin_unlocked()
            except Exception:  # noqa: BLE001 - fails closed: nobody holds a role through a chat
                logger.warning("chat roles: could not work out the holds", exc_info=True)
                holds, cmdr = {}, ""
            out = [self.get_person(r["id"], _holds=holds, _commander=cmdr) for r in rows]
        return [p for p in out if p is not None]

    def unlinked_contacts(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM contacts WHERE person_id IS NULL ORDER BY kind, value"
            ).fetchall()
        return [self._contact_dict(r) for r in rows]

    def find_contact(self, kind: str, value: str) -> Optional[Dict[str, Any]]:
        norm = self.normalize_contact_value(value)
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM contacts WHERE kind=? AND value=?", (kind, norm)
            ).fetchone()
        return self._contact_dict(r) if r else None

    def _upsert_contact_locked(self, kind: str, raw_value: str, *, person_id: Optional[str],
                                source: str, last_seen: Optional[float]) -> Dict[str, Any]:
        """Core of upsert_contact, assuming self._lock is already held. If the contact
        already belongs to a DIFFERENT person than `person_id` asks for, nothing is
        moved -- the existing owner is reported back. person_id=None (a sync or live
        traffic call) never detaches a contact a human already assigned; it only
        refreshes last_seen/source, or creates a new UNLINKED contact."""
        norm = self.normalize_contact_value(raw_value)
        now = time.time()
        seen = float(last_seen) if last_seen is not None else now
        live_person = self._resolve_person(person_id) if person_id else None
        if self._is_approver_handle(kind, norm):
            cmdr_pid = self._commander_person_id_locked()
            # Only refused once a commander is already pinned: before that, attaching
            # an approver-handle value to a person is exactly how the pin gets made.
            if live_person and cmdr_pid and live_person != cmdr_pid:
                raise PermissionError(
                    "an approver-handle value cannot be attached to anyone other than the commander")
        existing = self._db.execute(
            "SELECT * FROM contacts WHERE kind=? AND value=?", (kind, norm)
        ).fetchone()
        if existing is None:
            cid = self._new_id("c")
            self._db.execute(
                "INSERT INTO contacts(id,person_id,kind,value,raw_value,source,last_seen,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (cid, live_person, kind, norm, raw_value, source, seen, now, now),
            )
            self._db.commit()
            return {"ok": True, "conflict": False, "contact": self.get_contact(cid)}
        existing_pid = existing["person_id"]
        if live_person and existing_pid and existing_pid != live_person:
            return {"ok": False, "conflict": True, "existing_person_id": existing_pid,
                    "contact": self._contact_dict(existing)}
        new_pid = existing_pid or live_person  # attach if it was unlinked
        last_seen_expr = "GREATEST(last_seen, ?)" if self._is_pg else "MAX(last_seen, ?)"
        self._db.execute(
            "UPDATE contacts SET person_id=?, raw_value=?, source=?, "
            f"last_seen={last_seen_expr}, updated_at=? WHERE id=?",
            (new_pid, raw_value or existing["raw_value"], source or existing["source"],
             seen, now, existing["id"]),
        )
        self._db.commit()
        return {"ok": True, "conflict": False, "contact": self.get_contact(existing["id"])}

    def upsert_contact(self, kind: str, raw_value: str, *, person_id: Optional[str] = None,
                        source: str = "manual", last_seen: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            return self._upsert_contact_locked(kind, raw_value, person_id=person_id,
                                                source=source, last_seen=last_seen)

    def update_contact(self, contact_id: str, *, kind: Optional[str] = None,
                        value: Optional[str] = None) -> Dict[str, Any]:
        """Change a contact's type and/or value in place, so a correction keeps the
        row's id, source and last_seen instead of a remove-then-add losing them. Checks
        the (kind, value) collision BEFORE writing anything, so a clash never deletes
        the original."""
        with self._lock:
            existing = self._db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
            if existing is None:
                raise KeyError(f"no such contact: {contact_id}")
            if self._is_approver_handle(existing["kind"], existing["value"]):
                raise PermissionError("an approver-handle contact's kind/value cannot be edited")
            new_kind = kind if kind is not None else existing["kind"]
            raw_value = value if value is not None else existing["raw_value"]
            norm = self.normalize_contact_value(raw_value) if value is not None else existing["value"]
            cmdr_pid = self._commander_person_id_locked()
            if self._is_approver_handle(new_kind, norm) and cmdr_pid and existing["person_id"] != cmdr_pid:
                raise PermissionError(
                    "an approver-handle value cannot be attached to anyone other than the commander")
            if new_kind != existing["kind"] or norm != existing["value"]:
                clash = self._db.execute(
                    "SELECT * FROM contacts WHERE kind=? AND value=? AND id<>?",
                    (new_kind, norm, contact_id),
                ).fetchone()
                if clash:
                    return {"ok": False, "conflict": True,
                            "existing_person_id": clash["person_id"],
                            "contact": self._contact_dict(clash)}
            self._db.execute(
                "UPDATE contacts SET kind=?, value=?, raw_value=?, updated_at=? WHERE id=?",
                (new_kind, norm, raw_value, time.time(), contact_id),
            )
            self._db.commit()
        return {"ok": True, "conflict": False, "contact": self.get_contact(contact_id)}

    def get_contact(self, contact_id: str) -> Optional[Dict[str, Any]]:
        r = self._db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        return self._contact_dict(r) if r else None

    def add_contact(self, person_id: str, kind: str, value: str, *, source: str = "manual") -> Dict[str, Any]:
        live = self._resolve_person(person_id)
        if live is None:
            raise KeyError(f"no such person: {person_id}")
        return self.upsert_contact(kind, value, person_id=live, source=source)

    def remove_contact(self, contact_id: str) -> bool:
        with self._lock:
            existing = self._db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
            if existing is not None and self._is_approver_handle(existing["kind"], existing["value"]):
                raise PermissionError("an approver-handle contact cannot be removed")
            cur = self._db.execute("DELETE FROM contacts WHERE id=?", (contact_id,))
            self._db.commit()
        return cur.rowcount > 0

    def move_contact(self, contact_id: str, person_id: Optional[str]) -> Dict[str, Any]:
        """Reassign one contact to a person (or to None, to unlink it). Always an
        explicit action -- never inferred from a name or a shared role."""
        live = self._resolve_person(person_id) if person_id else None
        if person_id and live is None:
            raise KeyError(f"no such person: {person_id}")
        with self._lock:
            existing = self._db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
            if existing is None:
                raise KeyError(f"no such contact: {contact_id}")
            if self._is_approver_handle(existing["kind"], existing["value"]):
                raise PermissionError("an approver-handle contact cannot be moved")
            cur = self._db.execute(
                "UPDATE contacts SET person_id=?, updated_at=? WHERE id=?",
                (live, time.time(), contact_id),
            )
            self._db.commit()
        if cur.rowcount == 0:
            raise KeyError(f"no such contact: {contact_id}")
        return self.get_contact(contact_id)

    def link_people(self, keep_id: str, merge_id: str) -> Dict[str, Any]:
        """Merge merge_id into keep_id: every contact moves to keep_id, and merge_id is
        marked merged_into keep_id (not deleted -- its original role/scopes/note stay
        visible for the owner to review). No permission union happens: keep_id's role
        and scopes are exactly what they were before."""
        keep_live = self._resolve_person(keep_id)
        merge_live = self._resolve_person(merge_id)
        if keep_live is None:
            raise KeyError(f"no such person: {keep_id}")
        if merge_live is None:
            raise KeyError(f"no such person: {merge_id}")
        if keep_live == merge_live:
            raise ValueError("cannot link a person to themself")
        before = self.get_person(merge_live)
        now = time.time()
        with self._lock:
            if merge_live == self._commander_person_id_locked():
                raise PermissionError("the commander person cannot be merged into another person")
            self._db.execute(
                "UPDATE contacts SET person_id=?, updated_at=? WHERE person_id=?",
                (keep_live, now, merge_live),
            )
            self._db.execute(
                "UPDATE persons SET merged_into=?, updated_at=? WHERE id=?",
                (keep_live, now, merge_live),
            )
            self._db.commit()
        return {"ok": True, "kept": self.get_person(keep_live), "merged_person_was": before}

    # -- names from Apple Contacts (contactnames.py) -----------------------
    # A person's name comes from, in order: a name set by hand, the Apple Contacts name,
    # the name the platform or the person gave. Every other name is kept as an alternate
    # so search still finds them. Only the name, the handles it matched and when are kept.

    def name_for_phone(self, number: str) -> str:
        """The name a phone number is known by: the Apple Contacts name (contactnames) of the live person who owns
        that number, else their shown name, and "" when nobody owns it or the only name they have is a number."""
        return self._name_for_handle("phone", number)

    def name_for_email(self, address: str) -> str:
        """The name an email address is known by, the same way (an ask card names the person it goes to)."""
        return self._name_for_handle("email", address)

    def _name_for_handle(self, kind: str, value: str) -> str:
        norm = self.normalize_contact_value(value)
        if not norm:
            return ""
        with self._lock:
            row = self._db.execute(
                "SELECT person_id FROM contacts WHERE kind=? AND value=? AND person_id IS NOT NULL", (kind, norm)).fetchone()
            live = self._resolve_person(row["person_id"]) if row else None
            person = self._person_row(live) if live else None
        for name in ((person or {}).get("contact_name"), (person or {}).get("display")):
            name = " ".join(str(name or "").split())
            if name and re.search(r"[^\W\d_]", name):     # a name has a letter; a number is not a name
                return name
        return ""

    def contact_name_handles(self) -> List[Dict[str, Any]]:
        """Every handle Blatbot has actually seen on a live person, for contactnames to
        look up: {person_id, kind, value, source, display, met_in}. The commander's own
        person is left out, and so is any person with an approver handle."""
        with self._lock:
            cmdr = self._commander_person_id_locked()
            rows = self._db.execute(
                "SELECT c.person_id AS person_id, c.kind AS kind, c.value AS value, c.source AS source, "
                "p.display AS display, p.met_in AS met_in FROM contacts c JOIN persons p ON p.id = c.person_id "
                "WHERE c.person_id IS NOT NULL AND p.merged_into IS NULL "
                "AND c.kind IN ('email','phone','telegram') ORDER BY c.person_id, c.kind, c.value"
            ).fetchall()
        out = []
        for r in rows:
            if cmdr and r["person_id"] == cmdr:
                continue
            if self._is_approver_handle(r["kind"], r["value"]):
                continue
            out.append({"person_id": r["person_id"], "kind": r["kind"], "value": r["value"],
                        "source": r["source"] or "", "display": r["display"] or "",
                        "met_in": json.loads(r["met_in"] or "[]")})
        return out

    def apply_contact_name(self, person_id: str, name: str, handles: List[str],
                           *, at: Optional[float] = None) -> Dict[str, Any]:
        """Record that Apple Contacts calls this person `name` (matched on `handles`). A name
        set by hand stays the display name; otherwise the Contacts name becomes it and the
        name it replaces is kept as an alternate. Never touches a role. Returns
        {"changed", "display", "source"}."""
        name = " ".join(str(name or "").split())
        if not name:
            return {"changed": False, "display": "", "source": ""}
        now = float(at) if at is not None else time.time()
        with self._lock:
            live = self._resolve_person(person_id)
            row = self._person_row(live) if live else None
            if row is None:
                return {"changed": False, "display": "", "source": ""}
            alts = list(row.get("alt_names") or [])
            display, source = row.get("display") or "", row.get("display_source") or ""
            if not source:
                # Older records: made by hand (never indexed) or named by the platform.
                source = "platform" if float(row.get("first_seen") or 0) > 0 else "hand"
            new_display = display
            if source != "hand":
                if display and display != name and display not in alts:
                    alts.append(display)
                new_display, source = name, "apple"
            elif name != display and name not in alts:
                alts.append(name)
            alts = [a for a in alts if a and a != new_display]
            old_handles = list(row.get("contact_handles") or [])
            merged_handles = sorted(set(old_handles) | set(handles))
            changed = (new_display != display or alts != list(row.get("alt_names") or [])
                       or row.get("contact_name") != name or merged_handles != sorted(old_handles))
            self._db.execute(
                "UPDATE persons SET display=?, display_source=?, alt_names=?, contact_name=?, "
                "contact_handles=?, contact_matched_at=?, updated_at=? WHERE id=?",
                (new_display, source, json.dumps(alts), name, json.dumps(merged_handles), now,
                 now if changed else row.get("updated_at") or now, live))
            if new_display != display:
                # A rename from Contacts is not news: the owner is not told "X (was Y)" for each person.
                told = self._db.execute("SELECT told FROM persons WHERE id=?", (live,)).fetchone()["told"]
                if told:
                    try:
                        state = json.loads(told)
                        state["display"] = new_display
                        self._db.execute("UPDATE persons SET told=? WHERE id=?",
                                         (json.dumps(state, sort_keys=True), live))
                    except ValueError:
                        pass
            self._db.commit()
        return {"changed": changed, "display": new_display, "source": source}

    def _person_links_table(self) -> None:
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS person_links (id TEXT PRIMARY KEY, kept_id TEXT NOT NULL, "
            "merged_id TEXT NOT NULL, contact_ids TEXT NOT NULL DEFAULT '[]', "
            "handles TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '', "
            "linked_at DOUBLE PRECISION NOT NULL DEFAULT 0, undone_at DOUBLE PRECISION NOT NULL DEFAULT 0)"
            if self._is_pg else
            "CREATE TABLE IF NOT EXISTS person_links (id TEXT PRIMARY KEY, kept_id TEXT NOT NULL, "
            "merged_id TEXT NOT NULL, contact_ids TEXT NOT NULL DEFAULT '[]', "
            "handles TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '', "
            "linked_at REAL NOT NULL DEFAULT 0, undone_at REAL NOT NULL DEFAULT 0)")

    def _role_scope_set(self, names: List[str]) -> set:
        roles = {r["name"]: json.loads(r["scopes"] or "[]")
                 for r in self._db.execute("SELECT * FROM roles").fetchall()}
        out: set = set()
        for n in names:
            out |= set(roles.get(n, []))
        return out

    def link_by_contact(self, person_ids: List[str], handles: List[str],
                        *, reason: str = "apple_contacts") -> Dict[str, Any]:
        """Link the persons that one Apple contact owns handles of into one person, so history
        and permissions follow the person. Rows are never deleted (link_people marks the others
        merged_into the kept person) and every link is recorded in person_links so it can be
        undone (unlink_person). Never on a name alone: the caller passes only persons that share
        a handle the contact owns.

        Linking never raises anyone: it is done only when every person involved holds the same
        roles, or all of them hold roles that grant nothing. Anyone else is left as they are
        and reported as "skipped". The commander's person is never linked."""
        live = []
        with self._lock:
            cmdr = self._commander_person_id_locked()
            for pid in person_ids:
                lp = self._resolve_person(pid)
                if lp and lp not in live:
                    live.append(lp)
            if len(live) < 2:
                return {"action": "none", "kept": live[0] if live else None, "linked": []}
            if cmdr and cmdr in live:
                return {"action": "skipped", "why": "owner", "linked": []}
            rows = {pid: self._person_row(pid) or {} for pid in live}
            role_sets = {pid: tuple(sorted(role_names(rows[pid].get("role")) or [self.DEFAULT_ROLE]))
                         for pid in live}
            same_roles = len(set(role_sets.values())) == 1
            all_nothing = all(not self._role_scope_set(list(rs)) for rs in role_sets.values())
            if not (same_roles or all_nothing):
                return {"action": "skipped", "why": "roles differ", "linked": []}
            # Keep the person with the most contacts (then the oldest record).
            counts = {pid: len(self._contact_rows(pid)) for pid in live}
            live.sort(key=lambda pid: (-counts[pid], float(rows[pid].get("created_at") or 0), pid))
        keep, others = live[0], live[1:]
        linked = []
        for other in others:
            contact_ids = [c["id"] for c in self.get_person(other)["contacts"]]
            self.link_people(keep, other)
            with self._lock:
                self._record_link_locked(keep, other, contact_ids, handles, reason)
            linked.append(other)
        return {"action": "linked", "kept": keep, "linked": linked}

    def unlink_person(self, merged_id: str) -> Dict[str, Any]:
        """Undo a link made by link_by_contact: the person is live again and its contacts go back."""
        with self._lock:
            self._person_links_table()
            link = self._db.execute(
                "SELECT * FROM person_links WHERE merged_id=? AND undone_at=0 ORDER BY linked_at DESC LIMIT 1",
                (merged_id,)).fetchone()
            if link is None:
                raise KeyError(f"no link to undo for {merged_id}")
            now = time.time()
            for cid in json.loads(link["contact_ids"] or "[]"):
                self._db.execute("UPDATE contacts SET person_id=?, updated_at=? WHERE id=? AND person_id=?",
                                 (merged_id, now, cid, link["kept_id"]))
            self._db.execute("UPDATE persons SET merged_into=NULL, updated_at=? WHERE id=?", (now, merged_id))
            self._db.execute("UPDATE person_links SET undone_at=? WHERE id=?", (now, link["id"]))
            self._db.commit()
        return {"ok": True, "person_id": merged_id, "kept_id": link["kept_id"]}

    # -- identity keys: emails and Telegram ids on the right person (gate/personkeys.py) --------
    # A source proves keys belong to one human only on an exact key (a phone, an email, a Telegram
    # id). What a source knows about a Telegram user is kept in telegram_identities; anything that
    # cannot be settled on an exact key (a name alone, a key already on someone else whom linking
    # would give more access) waits in person_review for the owner's Link or dismiss.

    def _identity_tables(self) -> None:
        real = "DOUBLE PRECISION" if self._is_pg else "REAL"
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS telegram_identities (tg_id TEXT PRIMARY KEY, "
            "username TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', "
            f"source TEXT NOT NULL DEFAULT '', seen_at {real} NOT NULL DEFAULT 0)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS person_review (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, "
            "kind TEXT NOT NULL, person_ids TEXT NOT NULL DEFAULT '[]', keys TEXT NOT NULL DEFAULT '[]', "
            "names TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '', "
            f"created_at {real} NOT NULL DEFAULT 0, updated_at {real} NOT NULL DEFAULT 0, "
            f"resolved_at {real} NOT NULL DEFAULT 0, resolution TEXT NOT NULL DEFAULT '')")

    def note_telegram_identity(self, tg_id: Any, *, username: str = "", name: str = "", phone: str = "",
                               source: str = "", at: Optional[float] = None) -> bool:
        """Keep what a source showed about one Telegram user. A field a source did not show is never
        blanked by it (the bot's own inbound never shows a phone). True when anything changed."""
        tid = str(tg_id or "").strip()
        if tid.lower().startswith("telegram:"):
            tid = tid.split(":", 1)[1]
        if not tid.isdigit():
            return False
        username = str(username or "").strip().lstrip("@").lower()
        name = " ".join(str(name or "").split())
        phone = re.sub(r"\D", "", str(phone or ""))
        now = float(at) if at is not None else time.time()
        with self._lock:
            self._identity_tables()
            row = self._db.execute("SELECT * FROM telegram_identities WHERE tg_id=?", (tid,)).fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO telegram_identities(tg_id,username,name,phone,source,seen_at) VALUES(?,?,?,?,?,?)",
                    (tid, username, name, phone, source, now))
                self._db.commit()
                return True
            new = (username or row["username"], name or row["name"], phone or row["phone"])
            changed = new != (row["username"], row["name"], row["phone"])
            sources = sorted({s for s in str(row["source"] or "").split(",") if s} | ({source} if source else set()))
            self._db.execute(
                "UPDATE telegram_identities SET username=?, name=?, phone=?, source=?, seen_at=? WHERE tg_id=?",
                (*new, ",".join(sources), now, tid))
            self._db.commit()
            return changed

    def telegram_identities(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._identity_tables()
            rows = self._db.execute("SELECT * FROM telegram_identities ORDER BY tg_id").fetchall()
        return [{"id": r["tg_id"], "username": r["username"], "name": r["name"], "phone": r["phone"],
                 "source": r["source"], "seen_at": r["seen_at"]} for r in rows]

    def owner_of_key(self, kind: str, raw_value: str) -> Tuple[bool, Optional[str]]:
        """(held, live person id) for one key: held is False when no contact row has it, and the id
        is None for an unlinked contact."""
        norm = self.normalize_contact_value(raw_value)
        with self._lock:
            r = self._db.execute("SELECT person_id FROM contacts WHERE kind=? AND value=?", (kind, norm)).fetchone()
            if r is None:
                return False, None
            return True, (self._resolve_person(r["person_id"]) if r["person_id"] else None)

    def attach_identity_key(self, person_id: str, kind: str, raw_value: str, *, source: str) -> Dict[str, Any]:
        """Put one key a source proved on this person (upsert_contact: never moves a key another person
        holds; that comes back as a conflict). A record the owner was already told about stays told, so
        filling in keys never makes a People text on its own; the console shows them."""
        from .peopleindex import state_of, told_json
        with self._lock:
            live = self._resolve_person(person_id)
            if live is None:
                return {"ok": False, "conflict": False, "missing": True}
            told_row = self._db.execute("SELECT told FROM persons WHERE id=?", (live,)).fetchone()
            told = json.loads(told_row["told"]) if told_row and told_row["told"] else None
            before = self._indexed_person_locked(live)
            res = self._upsert_contact_locked(kind, raw_value, person_id=live, source=source, last_seen=None)
            if res.get("ok") and told is not None and before is not None and told == state_of(before):
                after = self._indexed_person_locked(live)
                if after is not None:
                    self._db.execute("UPDATE persons SET told=? WHERE id=?", (told_json(after), live))
                    self._db.commit()
            return res

    def _record_link_locked(self, keep: str, other: str, contact_ids: List[str], handles: List[str],
                            reason: str) -> None:
        self._person_links_table()
        self._db.execute(
            "INSERT INTO person_links(id,kept_id,merged_id,contact_ids,handles,reason,linked_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (self._new_id("l"), keep, other, json.dumps(contact_ids), json.dumps(sorted(set(handles))),
             reason, time.time()))
        self._db.commit()

    def link_people_recorded(self, keep_id: str, merge_id: str, *, handles: Optional[List[str]] = None,
                             reason: str = "review") -> Dict[str, Any]:
        """link_people, recorded in person_links so unlink_person can undo it. Used by the owner's Link
        on the review list: his decision, so the same-roles rule of link_by_contact does not apply."""
        other = self._resolve_person(merge_id)
        if other is None:
            raise KeyError(f"no such person: {merge_id}")
        contact_ids = [c["id"] for c in (self.get_person(other) or {}).get("contacts") or []]
        res = self.link_people(keep_id, other)
        with self._lock:
            self._record_link_locked(self._resolve_person(keep_id) or keep_id, other, contact_ids,
                                     handles or [], reason)
        return res

    @staticmethod
    def _review_fingerprint(kind: str, person_ids: List[str], keys: List[str]) -> str:
        raw = json.dumps([kind, sorted(set(person_ids)), sorted(set(keys))])
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def review_note(self, kind: str, person_ids: List[str], keys: List[str], *, names: Optional[List[str]] = None,
                    source: str = "", detail: str = "") -> Dict[str, Any]:
        """Put one candidate on the People review list, once: the same people and keys again only
        refresh it, and one the owner already linked or dismissed stays as he left it."""
        fp = self._review_fingerprint(kind, person_ids, keys)
        now = time.time()
        with self._lock:
            self._identity_tables()
            row = self._db.execute("SELECT id, resolved_at FROM person_review WHERE fingerprint=?", (fp,)).fetchone()
            if row is not None:
                self._db.execute("UPDATE person_review SET updated_at=? WHERE id=?", (now, row["id"]))
                self._db.commit()
                return {"id": row["id"], "new": False, "resolved": bool(row["resolved_at"])}
            rid = self._new_id("r")
            self._db.execute(
                "INSERT INTO person_review(id,fingerprint,kind,person_ids,keys,names,source,detail,created_at,"
                "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (rid, fp, kind, json.dumps(sorted(set(person_ids))), json.dumps(sorted(set(keys))),
                 json.dumps([n for n in (names or []) if n]), source, detail, now, now))
            self._db.commit()
        return {"id": rid, "new": True, "resolved": False}

    def _key_owner_locked(self, key: str) -> Optional[str]:
        kind, _, value = str(key).partition(":")
        r = self._db.execute("SELECT person_id FROM contacts WHERE kind=? AND value=?", (kind, value)).fetchone()
        return self._resolve_person(r["person_id"]) if r is not None and r["person_id"] else None

    def review_items(self, *, open_only: bool = True) -> List[Dict[str, Any]]:
        """The review list, newest first. An open item with nothing left to decide is closed here:
        its people have since become one person, one of them is gone, or every key it offered is
        already on its one person."""
        out = []
        with self._lock:
            self._identity_tables()
            rows = self._db.execute(
                "SELECT * FROM person_review" + (" WHERE resolved_at=0" if open_only else "")
                + " ORDER BY created_at DESC, id").fetchall()
            for r in rows:
                pids = json.loads(r["person_ids"] or "[]")
                live = [self._resolve_person(p) for p in pids]
                keys = json.loads(r["keys"] or "[]")
                resolved_at, resolution = float(r["resolved_at"] or 0), r["resolution"] or ""
                if not resolved_at:
                    settled = ""
                    if any(lp is None for lp in live):
                        settled = "gone"
                    elif len(live) > 1 and len(set(live)) < 2:
                        settled = "linked"
                    elif len(live) == 1 and keys and all(self._key_owner_locked(k) == live[0] for k in keys):
                        settled = "linked"
                    if settled:
                        resolved_at, resolution = time.time(), settled
                        self._db.execute("UPDATE person_review SET resolved_at=?, resolution=? WHERE id=?",
                                         (resolved_at, resolution, r["id"]))
                        self._db.commit()
                        if open_only:
                            continue
                people = []
                for lp in live:
                    row = self._person_row(lp) if lp else None
                    people.append({"id": lp or "", "display": (row or {}).get("display") or "",
                                   "role": (row or {}).get("role") or ""})
                out.append({"id": r["id"], "kind": r["kind"], "people": people, "keys": keys,
                            "names": json.loads(r["names"] or "[]"), "source": r["source"], "detail": r["detail"],
                            "created_at": r["created_at"], "resolved_at": resolved_at, "resolution": resolution})
        return out

    def review_item(self, item_id: str) -> Optional[Dict[str, Any]]:
        return next((i for i in self.review_items(open_only=False) if i["id"] == item_id), None)

    def review_resolve(self, item_id: str, resolution: str) -> bool:
        with self._lock:
            self._identity_tables()
            cur = self._db.execute("UPDATE person_review SET resolved_at=?, resolution=? WHERE id=? AND resolved_at=0",
                                   (time.time(), resolution, item_id))
            self._db.commit()
        return cur.rowcount > 0

    # -- roles only: no person holds a permission directly ------------------

    def access_snapshot(self) -> Dict[str, List[str]]:
        """Each live person's effective scopes, as the gateway resolves them for any one of
        their handles (so it is the real path, not a copy of it). Used to prove a change
        moved nobody's access."""
        with self._lock:
            people = [r["id"] for r in self._db.execute(
                "SELECT id FROM persons WHERE merged_into IS NULL ORDER BY id").fetchall()]
            first = {}
            for r in self._db.execute(
                    "SELECT person_id, kind, value FROM contacts WHERE person_id IS NOT NULL "
                    "AND kind IN ('email','phone','telegram') ORDER BY person_id, kind, value").fetchall():
                first.setdefault(r["person_id"], (r["kind"], r["value"]))
        rows = [{"id": pid, "kind": first.get(pid, ("", ""))[0], "value": first.get(pid, ("", ""))[1]}
                for pid in people]
        out: Dict[str, List[str]] = {}
        for r in rows:
            if not r["value"]:
                out[r["id"]] = self.role_scopes_for_person(r["id"])
                continue
            handle = f"telegram:{r['value']}" if r["kind"] == "telegram" else r["value"]
            res = self.resolve_handles([handle])
            out[r["id"]] = sorted(set(res["scopes"]) | set(res["memory"]))
        return out

    def role_scopes_for_person(self, person_id: str) -> List[str]:
        """The scopes one person holds through every role they hold, a bound chat's included."""
        with self._lock:
            row = self._person_row(person_id) or {}
            if row:
                row["contacts"] = self._contact_rows(person_id)
                self._attach_chat_roles(row)
            return sorted(self._role_scope_set(held_role_names(row)))

    def memory_grants_for_person(self, person_id: str) -> List[str]:
        """The `memory:` entries one person holds through their roles: what resolve_handles hands
        the memory rule (gate/graphmem.py) when this person is talking."""
        with self._lock:
            pid = self._resolve_person(person_id)
        if not pid:
            return []
        return [s for s in self.role_scopes_for_person(pid) if graphmem.is_memory_scope(s)]

    def migrate_direct_scopes(self, backup_dir: Optional[str] = None) -> Dict[str, Any]:
        """One-time and idempotent: every direct per-person grant becomes a role.

        For each person holding scopes directly, the role set that grants exactly those scopes
        is found (an existing role whose scopes match exactly, else a clearly named new one),
        added to the person, and the direct grant is cleared. Everyone with no role gets the
        lowest role. Nobody's effective access changes (the caller compares access_snapshot
        before and after). The affected tables are written to `backup_dir` first."""
        self.ensure_default_role()
        with self._lock:
            people = self._db.execute("SELECT id, display, role, scopes FROM persons").fetchall()
            direct = [r for r in people if json.loads(r["scopes"] or "[]")]
            empty_role = [r for r in people if not role_names(r["role"])]
        if not direct and not empty_role:
            return {"moved": [], "defaulted": 0, "backup": ""}
        backup = ""
        if backup_dir:
            import os as _os
            _os.makedirs(backup_dir, exist_ok=True)
            backup = _os.path.join(backup_dir, f"roles-only-{time.strftime('%Y%m%d-%H%M%S')}.json")
            with self._lock:
                dump = {t: [dict(r) for r in self._db.execute(f"SELECT * FROM {t}").fetchall()]
                        for t in ("persons", "contacts", "roles", "trust")}
            with open(backup, "w", encoding="utf-8") as fh:
                json.dump(dump, fh, default=str)
        moved = []
        with self._lock:
            roles = {r["name"]: sorted(json.loads(r["scopes"] or "[]"))
                     for r in self._db.execute("SELECT * FROM roles").fetchall()}
            now = time.time()
            for r in direct:
                scopes = sorted(set(json.loads(r["scopes"] or "[]")))
                name = next((n for n, sc in sorted(roles.items()) if sc == scopes and n != self.COMMANDER_ROLE), "")
                if not name:
                    name = self._moved_role_name(scopes, roles)
                    self._db.execute("INSERT INTO roles(name,scopes,note,updated_at) VALUES(?,?,?,?)",
                                     (name, json.dumps(scopes), "Moved from a direct per-person grant (2026-12-10).", now))
                    roles[name] = scopes
                held = role_names(r["role"])
                if name not in held:
                    held.append(name)
                self._db.execute("UPDATE persons SET role=?, scopes='[]', updated_at=? WHERE id=?",
                                 (", ".join(held), now, r["id"]))
                moved.append({"person_id": r["id"], "role": name, "scopes": scopes})
            defaulted = 0
            for r in empty_role:
                if r["id"] in {m["person_id"] for m in moved}:
                    continue
                self._db.execute("UPDATE persons SET role=?, updated_at=? WHERE id=?",
                                 (self.DEFAULT_ROLE, now, r["id"]))
                defaulted += 1
            self._db.commit()
        return {"moved": moved, "defaulted": defaulted, "backup": backup}

    @staticmethod
    def _moved_role_name(scopes: List[str], roles: Dict[str, List[str]]) -> str:
        def nice(sc: str) -> str:
            return sc.split(":", 2)[-1].replace("_", " ").replace(":", " ")
        if scopes and all(sc.startswith("memory:") for sc in scopes):
            base = " + ".join(nice(sc) for sc in scopes[:2]) + " memory"
        else:
            base = "extra " + " + ".join(nice(sc) for sc in scopes[:2])
        base = base[:48].strip().lower()
        name, n = base, 2
        while name in roles:
            name, n = f"{base} {n}", n + 1
        return name

    # -- auto-indexing (peopleindex.py) -----------------------------------
    # A person Blatbot meets gets a record of their own: name, every handle seen,
    # where they were met, first-seen time, the introduction as a note. Never a role
    # or a scope -- index_person has no parameter for either, and an approver handle
    # or the commander's own person is never indexed at all. persons.told holds what
    # The owner was last told about the record, so the notice is sent once per material
    # change, never again for the same state, and survives a restart.

    def _indexed_person_locked(self, pid: str) -> Optional[Dict[str, Any]]:
        row = self._person_row(pid)
        if row is None:
            return None
        row["contacts"] = self._contact_rows(pid)
        return row

    def index_person(self, *, display: str = "", handles: Optional[List[Tuple[str, str]]] = None,
                     met_in: str = "", note: str = "", seen_at: Optional[float] = None) -> Dict[str, Any]:
        """Record someone Blatbot met. `handles` is every (kind, raw value) seen on them
        (telegram id, telegram_username, phone, email, imessage). Returns
        {"action": ..., "person": ...}, where action is

          "added"     no record held any of these handles (or the name, see below): one
                      was created;
          "updated"   an existing record gained a handle, a fuller name or a note;
          "unchanged" an existing record already held all of it (where they were met
                      may still have been added -- not a material change);
          "owner"     a handle is the commander's: nothing is written;
          "conflict"  the handles belong to two different people: nothing is written,
                      people are never merged by inference.

        One record per person. Without a handle match, a record is reused by name: a
        seen sender joins a same-named record met in the same place that holds no
        handle of the same kind yet (an introduction made before they spoke); an
        introduction with no handle joins the only record with that name, or the only
        one met in this place. "Same name" is one being the other with words added
        ("Sam" / "Sam Rivera"); the fuller one is kept."""
        display = " ".join(str(display or "").split())
        place = " ".join(str(met_in or "").split())
        note = str(note or "").strip()
        now = time.time()
        seen = float(seen_at) if seen_at is not None else now
        wanted: List[Tuple[str, str, str]] = []
        for kind, raw in handles or []:
            kind = str(kind or "").strip().lower()
            raw = str(raw or "").strip()
            if not kind or not raw:
                continue
            norm = self.normalize_contact_value(raw)
            if norm and (kind, norm) not in {(k, v) for k, v, _ in wanted}:
                wanted.append((kind, norm, raw))
        if not display and not wanted:
            return {"action": "unchanged", "person": None}
        source = f"met in {place}" if place else "met"
        with self._lock:
            cmdr = self._commander_person_id_locked()
            owners = set()
            for kind, norm, _ in wanted:
                if self._is_approver_handle(kind, norm):
                    return {"action": "owner", "person": None}
                r = self._db.execute("SELECT person_id FROM contacts WHERE kind=? AND value=?",
                                     (kind, norm)).fetchone()
                if r is not None and r["person_id"]:
                    live = self._resolve_person(r["person_id"])
                    if live:
                        owners.add(live)
            if cmdr and cmdr in owners:
                return {"action": "owner", "person": None}
            if len(owners) > 1:
                return {"action": "conflict", "person": None}
            pid = next(iter(owners), None)
            if pid is None and display:
                pid = self._index_name_match_locked(display, place, {k for k, _, _ in wanted}, cmdr)
            if pid is None:
                pid = self._new_id("p")
                self._db.execute(
                    "INSERT INTO persons(id,display,role,scopes,note,met_in,first_seen,told,"
                    "display_source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, display or wanted[0][2], self.DEFAULT_ROLE, "[]", note,
                     json.dumps([place] if place else []), seen, "", "platform", now, now),
                )
                for kind, _, raw in wanted:
                    self._upsert_contact_locked(kind, raw, person_id=pid, source=source, last_seen=seen)
                self._db.commit()
                return {"action": "added", "person": self._indexed_person_locked(pid)}
            before = self._indexed_person_locked(pid) or {}
            changed = False
            # A record made by hand (never indexed, never told) starts its notice
            # history here, at what it was before Blatbot extended it, so the one
            # text the owner gets names only what is new.
            told = self._db.execute("SELECT told, first_seen FROM persons WHERE id=?", (pid,)).fetchone()
            if not (told["told"] or "") and not float(told["first_seen"] or 0):
                from .peopleindex import told_json
                self._db.execute("UPDATE persons SET told=? WHERE id=?", (told_json(before), pid))
            have = {(c["kind"], c["value"]) for c in before.get("contacts") or []}
            for kind, norm, raw in wanted:
                # A handle already on the record keeps the place it was first met in.
                res = self._upsert_contact_locked(kind, raw, person_id=pid, last_seen=seen,
                                                  source="" if (kind, norm) in have else source)
                if res.get("ok") and (kind, norm) not in have:
                    changed = True
            fields, values = [], []
            old_display = before.get("display") or ""
            if display and display != old_display and (not old_display or (
                    same_name_tokens(old_display, display) and len(display) > len(old_display))):
                fields.append("display=?"); values.append(display); changed = True
            old_note = (before.get("note") or "").strip()
            if note and note.casefold() not in old_note.casefold():
                fields.append("note=?"); values.append(f"{old_note}\n{note}".strip()); changed = True
            places = list(before.get("met_in") or [])
            if place and place not in places:
                fields.append("met_in=?"); values.append(json.dumps(places + [place]))
            if not float(before.get("first_seen") or 0):
                fields.append("first_seen=?"); values.append(seen)
            if fields:
                fields.append("updated_at=?"); values.append(now)
                self._db.execute(f"UPDATE persons SET {', '.join(fields)} WHERE id=?", (*values, pid))
            self._db.commit()
            return {"action": "updated" if changed else "unchanged",
                    "person": self._indexed_person_locked(pid)}

    def _index_name_match_locked(self, display: str, place: str, kinds: set,
                                 cmdr: Optional[str]) -> Optional[str]:
        """The one record index_person may reuse by name, or None (see its docstring)."""
        rows = self._db.execute(
            "SELECT id FROM persons WHERE merged_into IS NULL AND display<>''").fetchall()
        found = []
        for r in rows:
            if r["id"] == cmdr:
                continue
            p = self._indexed_person_locked(r["id"])
            if p and same_name_tokens(p["display"], display):
                found.append(p)
        here = [p for p in found if place and place in (p.get("met_in") or [])]
        if kinds:
            free = [p for p in here
                    if not ({c["kind"] for c in p["contacts"] if c["kind"] != "name"} & kinds)]
            return free[0]["id"] if len(free) == 1 else None
        if len(found) == 1:
            return found[0]["id"]
        return here[0]["id"] if len(here) == 1 else None

    def people_to_announce(self) -> List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]]:
        """Every record auto-indexing touched whose current state differs from what
        the owner was last told, as (person, told) with told None when he never was. A
        record made by hand and never touched by indexing is never listed."""
        from .peopleindex import state_of
        out = []
        with self._lock:
            rows = self._db.execute(
                "SELECT id, told FROM persons WHERE merged_into IS NULL AND "
                "(first_seen > 0 OR told <> '') ORDER BY first_seen, id").fetchall()
            for r in rows:
                p = self._indexed_person_locked(r["id"])
                if p is None:
                    continue
                told = json.loads(r["told"]) if r["told"] else None
                if told != state_of(p):
                    out.append((p, told))
        return out

    def mark_person_told(self, person_id: str, person: Dict[str, Any]) -> None:
        """Store what the owner has now been told about this record (peopleindex.told_json)."""
        from .peopleindex import told_json
        with self._lock:
            self._db.execute("UPDATE persons SET told=? WHERE id=?", (told_json(person), person_id))
            self._db.commit()

    def resolve_handles(self, handles: List[str]) -> Dict[str, Any]:
        """What role/scopes a message on ANY of these handles should get. Zero matching
        persons -> nothing. Exactly one -> that person's role+scopes. More than one
        DISTINCT person -> a real conflict (two different people's handles landed on one
        message): grant neither, and log it loudly so it gets noticed."""
        # A display name is whatever the sender typed, and a Telegram id is ten digits like a
        # phone number, so a match is made on kind as well as value: a telegram contact only
        # from a handle the gateway stamped "telegram:", an email or phone contact only from
        # a bare address or number, and a name contact never.
        wanted = set()
        for h in handles:
            h = str(h or "").strip()
            if not h:
                continue
            kind = self.guess_contact_kind(h)
            if kind in ("email", "phone", "telegram"):
                wanted.add((kind, self.contact_value(kind, h)))
        if not wanted:
            return {"role": "", "scopes": [], "person": "", "person_id": "", "conflict": False, "memory": []}
        clause = " OR ".join("(kind=? AND value=?)" for _ in wanted)
        args = [x for pair in sorted(wanted) for x in pair]
        with self._lock:
            rows = self._db.execute(
                f"SELECT DISTINCT person_id FROM contacts WHERE ({clause}) AND person_id IS NOT NULL",
                args,
            ).fetchall()
        person_ids = {self._resolve_person(r["person_id"]) for r in rows}
        person_ids.discard(None)
        if not person_ids:
            return {"role": "", "scopes": [], "person": "", "person_id": "", "conflict": False, "memory": []}
        if len(person_ids) > 1:
            logger.warning(
                "resolve_handles: handles %s resolve to %d different people (%s) -- granting neither",
                handles, len(person_ids), sorted(person_ids),
            )
            return {"role": "", "scopes": [], "person": "", "person_id": "", "conflict": True, "memory": []}
        pid = next(iter(person_ids))
        person = self._person_row(pid) or {}
        roles = {r["name"]: json.loads(r["scopes"] or "[]")
                 for r in self._db.execute("SELECT * FROM roles").fetchall()}
        role = person.get("role") or ""
        # A role held through a bound group chat counts like one given by hand, while they are in the chat.
        person["contacts"] = [{"kind": "telegram", "value": t} for t in self.telegram_ids_for_person(pid)]
        chat_roles = self._attach_chat_roles(person).get("chat_roles") or []
        held = held_role_names(person)
        if chat_roles:
            role = ", ".join(held)
        role_scopes: List[str] = []
        for name in held:
            role_scopes += roles.get(name, [])
        scopes = sorted(set(role_scopes))
        # `memory:` entries say which long-term memory groups the person may recall
        # (gate/graphmem.py). They are not tool scopes, so they are kept apart from `scopes`.
        memory = [s for s in scopes if graphmem.is_memory_scope(s)]
        scopes = [s for s in scopes if not graphmem.is_memory_scope(s)]
        return {"role": role, "scopes": scopes, "person": person.get("display") or "",
                "person_id": pid, "conflict": False, "memory": memory, "chat_roles": list(chat_roles)}

    def _migrate_people_model(self) -> None:
        """One-time, idempotent: build persons+contacts from the legacy trust / people /
        synced_people tables. Never drops or mutates those legacy tables; safe to re-run
        (guarded by a settings flag, and every write below is itself an upsert on a
        UNIQUE(kind,value) contact or a PK persons.id)."""
        # Called from __init__ while self._lock is already held: create the legacy
        # tables directly (no re-entrant lock acquisition) instead of calling the
        # lazy _ensure_* helpers, which each try to take the lock themselves.
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS roles (
              name TEXT PRIMARY KEY, scopes TEXT NOT NULL DEFAULT '[]',
              note TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS trust (
              key TEXT PRIMARY KEY, person TEXT NOT NULL DEFAULT '',
              role TEXT NOT NULL DEFAULT '', scopes TEXT NOT NULL DEFAULT '[]',
              note TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS synced_people (
              key TEXT PRIMARY KEY, person TEXT NOT NULL DEFAULT '',
              channels TEXT NOT NULL DEFAULT '[]', last_seen REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS settings (
              name TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '',
              updated_at REAL NOT NULL DEFAULT 0
            );
        """)
        flag = self._db.execute(
            "SELECT value FROM settings WHERE name='people_model_migrated_v1'"
        ).fetchone()
        if flag is not None:
            return
        now = time.time()
        value_to_person: Dict[str, str] = {}
        telegram_keys = set()
        try:
            for r in self._db.execute("SELECT key, channels FROM synced_people").fetchall():
                if json.loads(r["channels"] or "[]") == ["telegram"]:
                    telegram_keys.add(self.normalize_contact_value(r["key"]))
        except sqlite3.OperationalError:
            pass

        def kind_of(key: str) -> str:
            if self.normalize_contact_value(key) in telegram_keys:
                return "telegram"
            return self.guess_contact_kind(key)

        # 1) trust rows -> one person per DISTINCT NON-EMPTY display name, carrying every
        # key, role and scope of that group onto the one person; a row with no display
        # name becomes its own person (nothing to group it by). This is reading the OLD
        # one-row-per-handle table, where a shared display name across two rows was
        # The owner's only way of recording "these are the same person" -- it is the one-time
        # migration's job to not throw that fact away. It is not the ongoing rule for the
        # new model: resolve_handles and the console's "link people" action never merge
        # by display name once persons/contacts exist, exactly as decided for this model.
        trust_groups: Dict[str, List[sqlite3.Row]] = {}
        trust_order: List[str] = []
        for r in self._db.execute("SELECT * FROM trust ORDER BY key").fetchall():
            name = " ".join(str(r["person"] or "").split()).strip().lower()
            group_id = name or f"__key__{r['key']}"
            if group_id not in trust_groups:
                trust_groups[group_id] = []
                trust_order.append(group_id)
            trust_groups[group_id].append(r)
        for group_id in trust_order:
            members = trust_groups[group_id]
            display = next((m["person"] for m in members if m["person"]), members[0]["key"])
            roles_union: List[str] = []
            scopes_union: set = set()
            note = ""
            for m in members:
                for rn in role_names(m["role"]):
                    if rn not in roles_union:
                        roles_union.append(rn)
                scopes_union |= set(json.loads(m["scopes"] or "[]"))
                if m["note"] and not note:
                    note = m["note"]
            pid = self._new_id("p")
            self._db.execute(
                "INSERT INTO persons(id,display,role,scopes,note,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (pid, display, ", ".join(roles_union), json.dumps(sorted(scopes_union)), note, now, now),
            )
            for m in members:
                key = m["key"]
                norm = self.normalize_contact_value(key)
                kind = kind_of(key)
                self._db.execute(
                    "INSERT OR IGNORE INTO contacts(id,person_id,kind,value,raw_value,source,"
                    "last_seen,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (self._new_id("c"), pid, kind, norm, key, "migration", now, now, now),
                )
                value_to_person[norm] = pid

        # 2) people table: (person_id, key) pairs grouped by the Inkbox person_id. If any
        # of a group's keys already matches a person from step 1, that group's remaining
        # keys attach to that SAME person (an explicit, data-grounded link: the two
        # sources already agreed these keys are one person). Otherwise a new person is
        # made for the group.
        groups: Dict[str, List[sqlite3.Row]] = {}
        for r in self._db.execute("SELECT * FROM people").fetchall():
            groups.setdefault(r["person_id"], []).append(r)
        for _inkbox_pid, members in groups.items():
            norms = [(self.normalize_contact_value(m["key"]), m) for m in members]
            target = next((value_to_person[n] for n, _m in norms if n in value_to_person), None)
            if target is None:
                best_display = max((m["display"] or "" for _n, m in norms), key=len, default="")
                target = self._new_id("p")
                self._db.execute(
                    "INSERT INTO persons(id,display,role,scopes,note,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (target, best_display, "", "[]", "", now, now),
                )
            for norm, m in norms:
                if norm in value_to_person:
                    continue  # already attached in step 1
                kind = kind_of(m["key"])
                self._db.execute(
                    "INSERT OR IGNORE INTO contacts(id,person_id,kind,value,raw_value,source,"
                    "last_seen,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (self._new_id("c"), target, kind, norm, m["key"], "migration", now, now, now),
                )
                value_to_person[norm] = target

        # 3) synced_people: attach only where the key ALREADY belongs to a person
        # established by steps 1/2 (just a last_seen/source refresh); a key seen only in
        # the sync becomes an unlinked contact, never a new person.
        for r in self._db.execute("SELECT * FROM synced_people").fetchall():
            norm = self.normalize_contact_value(r["key"])
            kind = kind_of(r["key"])
            pid = value_to_person.get(norm)
            self._db.execute(
                "INSERT OR IGNORE INTO contacts(id,person_id,kind,value,raw_value,source,"
                "last_seen,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (self._new_id("c"), pid, kind, norm, r["key"], "migration", r["last_seen"] or 0, now, now),
            )

        self._db.execute(
            "INSERT INTO settings(name,value,updated_at) VALUES('people_model_migrated_v1','1',?) "
            "ON CONFLICT(name) DO NOTHING",
            (now,),
        )

    def thread_counterparts(self) -> List[Dict[str, Any]]:
        """Every handle with a thread in this database, for the sync to union in even when
        the Inkbox directory API did not surface it."""
        # A thread's chat_id is a conversation id, not a person. The handle the person
        # wrote from is the sender recorded on the thread; threads without one are skipped.
        with self._lock:
            if self._is_pg:
                # No json_valid() in Postgres; filter to parseable JSON objects
                # with a regex (well-formed enough to rule out plain strings)
                # instead of a try/cast per row.
                rows = self._db.execute(
                    "SELECT DISTINCT (meta_json::jsonb->>'sender') AS handle, mode AS channel "
                    "FROM threads WHERE meta_json IS NOT NULL AND meta_json ~ '^\\s*\\{' "
                    "AND (meta_json::jsonb->>'sender') IS NOT NULL"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT DISTINCT json_extract(meta_json, '$.sender') AS handle, mode AS channel "
                    "FROM threads WHERE meta_json IS NOT NULL AND json_valid(meta_json)"
                ).fetchall()
        return [{"handle": r["handle"], "name": "", "channel": r["channel"] or "thread"}
                for r in rows if str(r["handle"] or "").strip()]

    def console_overview(self) -> Dict[str, Any]:
        """Keep dashboard totals accurate without loading entire operational tables."""
        self._ensure_trust()
        with self._lock:
            request_rows = self._db.execute(
                "SELECT state, COUNT(*) AS n FROM requests GROUP BY state"
            ).fetchall()
            task_rows = self._db.execute(
                "SELECT state, COUNT(*) AS n FROM tasks WHERE state<>'closed' GROUP BY state"
            ).fetchall()
            # One entry per person: a trusted person (persons/contacts) counts once no
            # matter how many contacts they have; an untrusted directory contact counts
            # by its own key.
            people = self._db.execute(
                "SELECT COUNT(*) AS n FROM ("
                "  SELECT person_id AS k FROM contacts WHERE person_id IS NOT NULL"
                "  UNION"
                "  SELECT key FROM people WHERE key NOT IN "
                "    (SELECT value FROM contacts WHERE person_id IS NOT NULL)"
                ")"
            ).fetchone()["n"]
            roles = self._db.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
        return {
            "people": int(people),
            "roles": int(roles),
            "requests": {str(r["state"]): int(r["n"]) for r in request_rows},
            "tasks": {str(r["state"]): int(r["n"]) for r in task_rows},
        }

    def interrupted_request_count(self) -> int:
        """Surface restart-interrupted work separately from ordinary failures."""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM requests WHERE state='failed' "
                "AND (status_json LIKE '%interrupted by a restart%' "
                "OR status_json LIKE '%interrupted by restart%')"
            ).fetchone()
        return int(row["n"])

    def recent_requests(self, state: str = "", limit: int = 100) -> List[Request]:
        """Give the console a bounded, newest-first request timeline."""
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if state:
                rows = self._db.execute(
                    "SELECT * FROM requests WHERE state=? ORDER BY id DESC LIMIT ?",
                    (state, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM requests ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [Request.from_row(r) for r in rows]

    @classmethod
    def trusted_key(cls, key: str) -> str:
        """Let permission editors identify the normalized row they just changed, in
        the same normalisation `trusted()` reports contacts under (a Telegram handle's
        `telegram:` prefix is stripped, same as every other contact value)."""
        return cls.normalize_contact_value(key)

    # -- knobs the owner turns -------------------------------------------------
    def _ensure_settings(self) -> None:
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS settings ("
                             "name TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', "
                             "updated_at REAL NOT NULL DEFAULT 0)")
            self._db.commit()

    def settings(self) -> Dict[str, str]:
        """Every value the owner has set, overriding the environment."""
        self._ensure_settings()
        with self._lock:
            rows = self._db.execute("SELECT name, value FROM settings").fetchall()
        return {str(r["name"]): str(r["value"]) for r in rows}

    def set_setting(self, name: str, value: str) -> None:
        self._ensure_settings()
        with self._lock:
            self._db.execute(
                "INSERT INTO settings(name,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (name, str(value), time.time()))
            self._db.commit()

    # -- the table of tool classes (gate/toolclass.py) ---------------------------
    def _ensure_tool_classes(self) -> None:
        if "tool_classes" in self._have_tables:
            return
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS tool_classes ("
                             "tool TEXT PRIMARY KEY, server TEXT NOT NULL DEFAULT '', cls TEXT NOT NULL, "
                             "kind TEXT NOT NULL DEFAULT '', send INTEGER NOT NULL DEFAULT 0, "
                             "rules TEXT NOT NULL DEFAULT '[]', "
                             "why TEXT NOT NULL DEFAULT '', sure INTEGER NOT NULL DEFAULT 1, "
                             "set_by TEXT NOT NULL DEFAULT '', set_at DOUBLE PRECISION NOT NULL DEFAULT 0)")
            self._db.execute("CREATE TABLE IF NOT EXISTS tool_class_changes ("
                             "id TEXT PRIMARY KEY, at DOUBLE PRECISION NOT NULL, by_who TEXT NOT NULL DEFAULT '', "
                             "what TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', "
                             "before_value TEXT NOT NULL DEFAULT 'null', after_value TEXT NOT NULL DEFAULT 'null')")
            self._db.commit()
        self._have_tables.add("tool_classes")

    def tool_classes(self) -> List[Dict[str, Any]]:
        """Every row of the tool table: its class, kind, argument rules, and who set it and when."""
        self._ensure_tool_classes()
        with self._lock:
            rows = self._db.execute("SELECT tool, server, cls, kind, send, rules, why, sure, set_by, set_at "
                                    "FROM tool_classes").fetchall()
        out = []
        for r in rows:
            try:
                rules = json.loads(r["rules"] or "[]")
            except Exception:
                rules = []
            out.append({"tool": str(r["tool"]), "server": str(r["server"] or ""), "cls": str(r["cls"]),
                        "kind": str(r["kind"] or ""), "send": bool(r["send"]),
                        "rules": rules if isinstance(rules, list) else [],
                        "why": str(r["why"] or ""), "sure": bool(r["sure"]), "set_by": str(r["set_by"] or ""),
                        "set_at": float(r["set_at"] or 0)})
        return out

    def upsert_tool_class(self, row: Dict[str, Any]) -> None:
        self._ensure_tool_classes()
        with self._lock:
            self._db.execute(
                "INSERT INTO tool_classes(tool,server,cls,kind,send,rules,why,sure,set_by,set_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(tool) DO UPDATE SET server=excluded.server, cls=excluded.cls, kind=excluded.kind, "
                "send=excluded.send, "
                "rules=excluded.rules, why=excluded.why, sure=excluded.sure, set_by=excluded.set_by, "
                "set_at=excluded.set_at",
                (str(row["tool"]), str(row.get("server") or ""), str(row["cls"]), str(row.get("kind") or ""),
                 1 if row.get("send", str(row.get("kind") or "") == "reach" and row["cls"] == "hard_write") else 0,
                 json.dumps(list(row.get("rules") or [])), str(row.get("why") or ""), 1 if row.get("sure", True) else 0,
                 str(row.get("set_by") or ""), float(row.get("set_at") or time.time())))
            self._db.commit()

    def delete_tool_class(self, tool: str) -> None:
        self._ensure_tool_classes()
        with self._lock:
            self._db.execute("DELETE FROM tool_classes WHERE tool=?", (str(tool),))
            self._db.commit()

    def log_tool_class_change(self, row: Dict[str, Any]) -> None:
        """One change to the tool table or its permissions: who, when, what, from what to what."""
        import uuid as _uuid
        self._ensure_tool_classes()
        with self._lock:
            self._db.execute(
                "INSERT INTO tool_class_changes(id,at,by_who,what,target,before_value,after_value) VALUES(?,?,?,?,?,?,?)",
                (_uuid.uuid4().hex, float(row.get("at") or time.time()), str(row.get("by") or ""), str(row["what"]),
                 str(row.get("target") or ""), json.dumps(row.get("before"), default=str),
                 json.dumps(row.get("after"), default=str)))
            self._db.commit()

    def tool_class_changes(self, limit: int = 200) -> List[Dict[str, Any]]:
        """The newest changes first."""
        self._ensure_tool_classes()
        with self._lock:
            rows = self._db.execute("SELECT at, by_who, what, target, before_value, after_value FROM tool_class_changes "
                                    "ORDER BY at DESC LIMIT ?", (int(limit),)).fetchall()
        out = []
        for r in rows:
            def _j(v: Any) -> Any:
                try:
                    return json.loads(v)
                except Exception:
                    return v
            out.append({"at": float(r["at"]), "by": str(r["by_who"] or ""), "what": str(r["what"]),
                        "target": str(r["target"] or ""), "before": _j(r["before_value"]), "after": _j(r["after_value"])})
        return out

    def claim_setting(self, name: str, value: str, *, stale_after: float = 0.0) -> bool:
        """Write `value` under `name` only if nothing is there yet (or what is there was written more than
        `stale_after` seconds ago, when that is given): True for the one caller whose value is then stored."""
        self._ensure_settings()
        now = time.time()
        with self._lock:
            if stale_after:
                self._db.execute("DELETE FROM settings WHERE name=? AND updated_at < ?", (name, now - stale_after))
            self._db.execute("INSERT OR IGNORE INTO settings(name,value,updated_at) VALUES(?,?,?)", (name, str(value), now))
            self._db.commit()
            row = self._db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
        return row is not None and str(row["value"]) == str(value)

    def clear_setting(self, name: str) -> None:
        """Hand one knob back to the environment, or to its built-in default."""
        self._ensure_settings()
        with self._lock:
            self._db.execute("DELETE FROM settings WHERE name=?", (name,))
            self._db.commit()

    def set_scopes(self, rid: int, scopes: List[str]) -> None:
        """Widen one request's scopes after the run reported which tool it was missing. The
        prompt is untouched, so its hash still checks: what changed is what it may reach."""
        with self._lock:
            self._db.execute("UPDATE requests SET scopes_json=?, updated_at=? WHERE id=?",
                             (json.dumps(sorted(set(scopes))), time.time(), int(rid)))
            self._db.commit()

    def requests_with_status(self, key: str, since: float) -> List[Request]:
        """Requests touched since `since` that carry this key on their status, oldest first."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM requests WHERE updated_at>=? AND status_json LIKE ? ORDER BY id",
                                    (float(since), f'%"{key}"%')).fetchall()
        return [r for r in (Request.from_row(row) for row in rows) if (r.status or {}).get(key)]

    def requests_in_state(self, state: str) -> List[Request]:
        """Every request sitting in one state. Used at startup to find runs the process
        died in the middle of."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM requests WHERE state=? ORDER BY id", (state,)).fetchall()
        return [Request.from_row(r) for r in rows]

    def history(self, chat_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """A chat's last messages, oldest first. A finished task's one line reads as its whole note, from the
        request's record (gate/taskresult.py)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT kind,mode,text,created_at,context_json FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        return [self._as_read(dict(r), ("kind", "mode", "text", "created_at")) for r in reversed(rows)]

    def history_rows(self, chat_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """history(), each message with its id and the inbound it answers (reply_to), oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id,kind,mode,text,created_at,reply_to,context_json FROM messages WHERE chat_id=? "
                "ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        return [self._as_read(dict(r), ("id", "kind", "mode", "text", "created_at", "reply_to")) for r in reversed(rows)]

    def _as_read(self, row: Dict[str, Any], keys: Tuple[str, ...]) -> Dict[str, Any]:
        """One stored row as the readers of a chat's messages get it: `keys` only, and a finished task's one line
        as its whole note (gate/taskresult.py)."""
        if row.get("kind") == "system" and row.get("context_json"):
            from . import taskresult
            row["text"] = taskresult.expanded_text(self, row)
        return {k: row[k] for k in keys if k in row}

    def message_task_marks(self, chat_id: str, message_ids: List[int], since: float) -> Dict[str, Any]:
        """What the record already says about which task a chat's messages belong to: the task of each
        request started by one of `message_ids` ({"requests": {message id: task id}}), and every message
        and send written on a task's ledger in this chat since `since` ({"events": [{task_id, kind, text,
        created_at}]})."""
        ids = [int(i) for i in message_ids if i]
        out: Dict[str, Any] = {"requests": {}, "events": []}
        with self._lock:
            if ids:
                marks = ",".join("?" * len(ids))
                for r in self._db.execute(f"SELECT inbound_id, task_id FROM requests WHERE inbound_id IN ({marks}) "
                                          "AND task_id IS NOT NULL ORDER BY id", ids).fetchall():
                    out["requests"][int(r["inbound_id"])] = int(r["task_id"])
            out["events"] = [dict(r) for r in self._db.execute(
                "SELECT task_id, kind, text, created_at FROM task_events WHERE chat_id=? AND kind IN "
                "('inbound','outbound') AND created_at>=? ORDER BY id", (chat_id, since)).fetchall()]
        return out

    def surface_history(self, *, limit: int = 40, chars: int = 6000,
                        hours: float = 24, exclude_chat: str = "", exclude_message: int = 0) -> List[Dict[str, Any]]:
        """Recent raw messages from existing chat logs. Caller MUST authorize the owner."""
        from inkbox_claude.instance import ASSISTANT
        with self._lock:
            rows = self._db.execute(
                "SELECT m.*, t.meta_json FROM messages m LEFT JOIN threads t ON t.chat_id=m.chat_id "
                "WHERE m.kind IN ('inbound','outbound') AND m.created_at>=? AND m.chat_id<>? AND m.id<>? "
                "ORDER BY m.created_at DESC,m.id DESC LIMIT ?",
                (time.time() - max(0, hours) * 3600, exclude_chat, exclude_message, max(0, limit))).fetchall()
            result = []
            used = 0
            for raw in rows:
                row = dict(raw)
                meta = json.loads(row.get("meta_json") or "{}")
                context = json.loads(row.get('context_json') or '{}')
                if row['kind'] == 'inbound' and not context:
                    event = self._db.execute(
                        "SELECT meta_json FROM inbox_events WHERE chat_id=? AND body=? AND created_at>=? "
                        "ORDER BY ABS(created_at-?) LIMIT 1",
                        (row['chat_id'], row['text'], row['created_at'] - 300, row['created_at'])).fetchone()
                    if event:
                        meta = {**meta, **json.loads(event['meta_json'] or '{}')}
                mode = row.get('mode') or 'chat'
                surface = {'telegram': 'Telegram', 'imessage': 'iMessage', 'sms': 'SMS',
                           'whatsapp': 'WhatsApp', 'email': 'Email', 'console': 'Console'}.get(mode, mode.title())
                contact = meta.get('contact') or {}
                name = (contact.get('name') or ' '.join(str(contact.get(k) or '') for k in ('given_name', 'family_name')).strip()) if isinstance(contact, dict) else ''
                chat = context.get('chat') or meta.get('group_title') or meta.get('chat_name') or meta.get('subject') or meta.get('sender_name') or name or 'Direct chat'
                speaker = ASSISTANT if row['kind'] == 'outbound' else (context.get('speaker') or meta.get('sender_name') or meta.get('from_name') or name or 'Sender')
                line = f"[{surface} · {chat}] {speaker}: {row['text']}"
                if used + len(line) + 1 > chars:
                    break  # keep a contiguous window of whole messages
                used += len(line) + 1
                result.append({**row, 'text': line, 'cross_surface': True})
        return list(reversed(result))

    # -- threads that span conversations (an email thread with several senders) --
    def thread_root(self, *, message_id: str = "", in_reply_to: str = "", references: Optional[List[str]] = None) -> str:
        """Resolve an email to the root of its reply chain and remember it. Returns ""
        when the mail carries no RFC ids at all."""
        refs = [r for r in (references or []) if r]
        if not (message_id or in_reply_to or refs):
            return ""
        with self._lock:
            root = ""
            for cand in ([in_reply_to] if in_reply_to else []) + list(reversed(refs)):
                r = self._db.execute("SELECT root FROM mail_ids WHERE message_id=?", (cand,)).fetchone()
                if r:
                    root = r["root"]; break
            if not root:
                root = refs[0] if refs else (in_reply_to or message_id)
            for mid in [message_id, in_reply_to] + refs:
                if mid:
                    self._db.execute("INSERT OR IGNORE INTO mail_ids(message_id, root) VALUES(?,?)", (mid, root))
            self._db.commit()
        return root

    def link_thread(self, thread_key: str, chat_id: str) -> None:
        if not thread_key or not chat_id:
            return
        with self._lock:
            self._db.execute(
                "INSERT INTO thread_links(thread_key,chat_id,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(thread_key,chat_id) DO UPDATE SET updated_at=excluded.updated_at",
                (thread_key, chat_id, time.time()),
            )
            self._db.commit()

    def thread_chats(self, thread_key: str) -> List[str]:
        """Every conversation that has taken part in this thread."""
        if not thread_key:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT chat_id FROM thread_links WHERE thread_key=? ORDER BY updated_at", (thread_key,)
            ).fetchall()
        return [r["chat_id"] for r in rows]

    def thread_history(self, thread_key: str, exclude_chat: str = "", limit: int = 12) -> List[Dict[str, Any]]:
        """Recent messages from the OTHER participants of a thread, oldest first, each
        labelled with who it was from, so a reply can be read in context."""
        chats = [c for c in self.thread_chats(thread_key) if c != exclude_chat]
        if not chats:
            return []
        marks = ",".join("?" * len(chats))
        with self._lock:
            rows = self._db.execute(
                f"SELECT chat_id,kind,mode,text,created_at FROM messages WHERE chat_id IN ({marks}) "
                f"AND kind IN ('inbound','outbound') ORDER BY id DESC LIMIT ?", (*chats, limit),
            ).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["kind"] = f"{r['kind']} (other participant {r['chat_id'][:8]})"
            out.append(d)
        return out

    def task_ids_for_thread(self, thread_key: str, limit: int = 5) -> List[int]:
        chats = self.thread_chats(thread_key)
        if not chats:
            return []
        marks = ",".join("?" * len(chats))
        with self._lock:
            rows = self._db.execute(
                f"SELECT task_id, MAX(id) AS last FROM task_events WHERE chat_id IN ({marks}) "
                f"GROUP BY task_id ORDER BY last DESC LIMIT ?", (*chats, limit),
            ).fetchall()
        return [int(r["task_id"]) for r in rows]

    # -- requests --------------------------------------------------------
    # A request with the same exact prompt or original message on the same thread this
    # close behind an unfinished one is the same handoff arriving twice, not a fresh ask.
    # A quota-failed handoff is included so an automatic retry cannot multiply rows while
    # the executor is known to be unavailable. Scheduled firings remain independent.
    DEDUPE_WINDOW_S = 10 * 60

    def create_request(self, *, chat_id: str, sender: str, sender_name: str, mode: str, subject: str,
                       original_message: str, summary: str, scopes: List[str], prompt: str,
                       state: str, task_id: int, inbound_id: Optional[int] = None,
                       schedule_id: Optional[int] = None, schedule_kind: str = "") -> Request:
        """Create a request, the old (pre-item-5) return shape: just the request, with no
        way for the caller to tell a fresh insert from a dedupe hit. Kept for callers that
        were never migrated to the guarded create_request_once below; a caller that needs
        to know whether it is looking at its own new request or someone else's existing
        one -- so it can skip acknowledging, executing or widening scopes for the latter --
        uses create_request_once instead."""
        req, _created = self.create_request_once(
            chat_id=chat_id, sender=sender, sender_name=sender_name, mode=mode, subject=subject,
            original_message=original_message, summary=summary, scopes=scopes, prompt=prompt,
            state=state, task_id=task_id, inbound_id=inbound_id,
            schedule_id=schedule_id, schedule_kind=schedule_kind)
        return req

    def create_request_once(self, *, chat_id: str, sender: str, sender_name: str, mode: str, subject: str,
                            original_message: str, summary: str, scopes: List[str], prompt: str,
                            state: str, task_id: int, inbound_id: Optional[int] = None,
                            schedule_id: Optional[int] = None, schedule_kind: str = "",
                            bypass_dedupe: bool = False, born_of: Optional[int] = None) -> Tuple[Request, bool]:
        """Create a request, or hand back an existing one that already covers it, and say
        which happened: ``(request, created)``. ``task_id`` is mandatory: a request is
        always part of a task.

        Refuses (returning the already-existing request instead of inserting a second
        one, with created=False) when this is a non-schedule request and a request on the
        same thread has the same prompt hash or original message, was created within the
        last DEDUPE_WINDOW_S seconds, and is pending/approved/running or failed because
        of model quota exhaustion. See `bypass_dedupe`, used by an explicit retry, which
        must create a fresh request even when it repeats the same prompt.

        Its origin is written with it, here, so no caller can forget it (gate/destination.py): the chat it was
        asked in, with the reply details of the message that asked. `born_of` is the request this one carries on
        (a held message, a retry, an agent): it keeps that request's origin and the places named for it.

        A caller that gets created=False back owns none of the consequences of having
        just made a request: it must not acknowledge it, must not execute it a second
        time, and must not widen its scopes -- the caller that actually created the row
        this call found already owns all three.

        The check and the insert happen under the same lock, on both the sqlite and the
        Postgres code paths (both go through self._db under self._lock here), so a
        second caller that raced the first in past the read still lands inside this one
        critical section and sees the row the first one just committed."""
        if not task_id:
            raise TaskRequired("a request must belong to a task")
        now = time.time()
        with self._lock:
            if not self._db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                raise TaskRequired(f"task T{task_id} does not exist")
            if schedule_id is None and not bypass_dedupe:
                candidates = self._db.execute(
                    "SELECT * FROM requests WHERE chat_id=? AND schedule_id IS NULL AND created_at>? "
                    "AND (prompt_sha256=? OR original_message=?) ORDER BY id DESC",
                    (chat_id, now - self.DEDUPE_WINDOW_S, sha256(prompt), original_message),
                ).fetchall()
                for candidate in candidates:
                    if candidate["state"] in ("pending", "approved", "running"):
                        return Request.from_row(candidate), False
                    if candidate["state"] == "failed":
                        try:
                            status = json.loads(candidate["status_json"] or "{}")
                        except Exception:
                            status = {}
                        from .wording import is_usage_limit_failure
                        if status.get("quota_error") or is_usage_limit_failure(status):
                            return Request.from_row(candidate), False
            origin_json, named_json = self._origin_locked(chat_id, mode, inbound_id, schedule_id, born_of)
            cur = self._db.execute(
                "INSERT INTO requests(chat_id,sender,sender_name,mode,subject,original_message,summary,"
                "scopes_json,prompt,prompt_sha256,state,created_at,updated_at,task_id,inbound_id,schedule_id,schedule_kind,"
                "origin_json,named_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (chat_id, sender, sender_name, mode, subject, original_message, summary,
                 json.dumps(scopes), prompt, sha256(prompt), state, now, now, task_id, inbound_id,
                 schedule_id, schedule_kind, origin_json, named_json),
            )
            self._db.commit()
            rid = cur.lastrowid
        self.notify_change("request", int(rid))
        return self.get_request(rid), True  # type: ignore[return-value]

    def _origin_locked(self, chat_id: str, mode: str, inbound_id: Optional[int], schedule_id: Optional[int],
                       born_of: Optional[int]) -> Tuple[str, str]:
        """(origin, named places) of a request being made, as JSON (gate/destination.py). Called with the lock held."""
        from . import destination
        if born_of:
            row = self._db.execute("SELECT chat_id,mode,inbound_id,schedule_id,origin_json,named_json FROM requests "
                                   "WHERE id=?", (int(born_of),)).fetchone()
            if row is not None and row["origin_json"]:
                return str(row["origin_json"]), str(row["named_json"] or "")
            if row is not None:         # made before origins were kept
                chat_id, mode = str(row["chat_id"]), str(row["mode"] or "")
                inbound_id, schedule_id = row["inbound_id"], row["schedule_id"]
        r = self._db.execute("SELECT mode, meta_json FROM threads WHERE chat_id=?", (chat_id,)).fetchone()
        route = {"mode": r["mode"], "meta": json.loads(r["meta_json"] or "{}")} if r else None
        return destination.dumps(destination.snapshot(chat_id, mode, route,
                                                      asked=bool(inbound_id) and not schedule_id)), ""

    def add_named_places(self, rid: int, entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Places the owner named for this request, added to those kept (gate/destination.py). Returns them all."""
        with self._lock:
            row = self._db.execute("SELECT named_json FROM requests WHERE id=?", (int(rid),)).fetchone()
            if row is None:
                return []
            kept = json.loads(row["named_json"] or "[]")
            kept += [e for e in entries if e not in kept]
            self._db.execute("UPDATE requests SET named_json=? WHERE id=?",
                             (json.dumps(kept, ensure_ascii=False), int(rid)))
            self._db.commit()
        return kept

    def create_prepared_request(self, *, source: str, item: Dict[str, Any], task: str,
                                kind: str, prompt: str, scopes: List[str], task_id: int,
                                limit: int, item_key: str = "",
                                prepare_extra: Optional[Dict[str, Any]] = None,
                                sender: str = "", sender_name: str = "",
                                status_extra: Optional[Dict[str, Any]] = None,
                                reply_limit: Optional[int] = None) -> Tuple[Optional[Request], str]:
        """Reserve the item forever and the rolling-hour budget with its request, atomically.
        item_key reserves another key than the item's own (a follow-up of the same email);
        prepare_extra is kept on the request's prepare status beside item, task and kind.
        sender/sender_name say whose work it is (a goal's: "goal:<id>"; the owner by default) and
        status_extra is kept beside feed_source and prepare (a goal's "origin").
        A reply to an email (kind reply from a mail source) never counts against the feeds' budget (`limit`);
        with `reply_limit` it is held to the replies' own budget instead (PREPARE_REPLIES_PER_HOUR)."""
        from .manager import OWNER_THREAD
        from .prepare import MAIL_SOURCES
        now = time.time()
        mail = tuple(MAIL_SOURCES)
        marks = ",".join("?" for _ in mail)
        reply_rows = f"(kind='reply' AND source IN ({marks}))"
        is_reply = kind == "reply" and source in mail
        item_key = item_key or item["key"]
        assignment_id = item.get("assignment_id") or None
        if assignment_id is None and str(item.get("source") or "").lower() in (
                "dropbox", "assignment", "assignments", "assignment_folder"):
            assignment_id = item.get("item_id") if item.get("item_id") is not None else item.get("id")
        if (source == "coursework" and kind == "submit" and str(item.get("course_id") or "").strip()
                and str(assignment_id or "").strip()):
            item_key = "assignment:" + json.dumps([str(item["course_id"]), str(assignment_id)], separators=(",", ":"))
        with self._lock:
            try:
                if self._is_pg:
                    self._db.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), "
                                     "hashtext('prepared_actions'))")
                else:
                    self._db.execute("BEGIN IMMEDIATE")
                old = self._db.execute("SELECT request_id FROM prepared_actions WHERE source=? AND item_key=?",
                                       (source, item_key)).fetchone()
                if old:
                    self._db.commit()
                    return None, "duplicate"
                # Goal checks have their own hourly budget and never use the feeds' (goalbeat.py).
                if source == "goal":
                    count = self._db.execute("SELECT COUNT(*) FROM prepared_actions WHERE created_at>? AND "
                                             "source='goal'", (now - 3600,)).fetchone()[0]
                    budget = limit
                elif is_reply and reply_limit is not None:
                    count = self._db.execute("SELECT COUNT(*) FROM prepared_actions WHERE created_at>? AND "
                                             + reply_rows, (now - 3600, *mail)).fetchone()[0]
                    budget = reply_limit
                elif is_reply:
                    # A reply made outside the replies' budget (a follow-up of his own approved action): every row.
                    count = self._db.execute("SELECT COUNT(*) FROM prepared_actions WHERE created_at>? AND "
                                             "source<>'goal'", (now - 3600,)).fetchone()[0]
                    budget = limit
                else:
                    count = self._db.execute("SELECT COUNT(*) FROM prepared_actions WHERE created_at>? AND "
                                             f"source<>'goal' AND NOT {reply_rows}", (now - 3600, *mail)).fetchone()[0]
                    budget = limit
                if count >= max(0, budget):
                    self._db.commit()
                    return None, "overflow"
                if not self._db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                    raise TaskRequired("a prepared request must belong to a task")
                status = {**(status_extra or {}), "feed_source": source,
                          "prepare": {**(prepare_extra or {}), "item": item, "task": task, "kind": kind}}
                cur = self._db.execute(
                    "INSERT INTO requests(chat_id,sender,sender_name,mode,subject,original_message,summary,"
                    "scopes_json,prompt,prompt_sha256,state,created_at,updated_at,task_id,status_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (OWNER_THREAD, sender or _OWNER_FIRST, sender_name or _OWNER_FIRST, "imessage", "", prompt, task,
                     json.dumps(scopes), prompt, sha256(prompt), "approved", now, now, task_id, json.dumps(status)))
                rid = cur.lastrowid
                self._db.execute("INSERT INTO prepared_actions(source,item_key,request_id,kind,created_at) "
                                 "VALUES(?,?,?,?,?)", (source, item_key, rid, kind, now))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return self.get_request(rid), "created"

    def edit_prepared(self, rid: int, change: Any) -> Any:
        """Change a prepared request's prepare status under the same row lock the held calls are written with:
        `change(prepare)` edits the dict in place and returns what this returns. None, and nothing written, when the
        request has no prepare status."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not isinstance(prepared, dict):
                    self._db.commit()
                    return None
                out = change(prepared)
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return out
            except Exception:
                self._db.rollback()
                raise

    def hold_prepared_call(self, rid: int, tool: str, args: Dict[str, Any], limit: int = 1,
                           extra: Optional[Dict[str, Any]] = None) -> bool:
        """Persist the run's held writes in order, at most `limit` (PREPARE_MAX_HOLDS), even when the
        executor's Request is stale. The first is "held", later ones "more"; the same call made again
        is the one already held. False once the item holds `limit` writes. `extra`: fields kept on the held entry
        (whether the call was inside the run's access, an access ask's structured fields)."""
        with self._lock:
            # The request row is locked on Postgres; SQLite serializes writers here.
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not prepared or row["state"] not in ("approved", "running"):
                    self._db.commit()
                    return False
                holds = ([prepared["held"]] + list(prepared.get("more") or [])) if prepared.get("held") else []
                if any(h.get("tool") == tool and h.get("args") == args for h in holds):
                    self._db.commit()
                    return True
                if len(holds) >= max(1, int(limit or 1)):
                    self._db.commit()
                    return False
                entry: Dict[str, Any] = {"tool": tool, "args": args}
                entry.update({k: v for k, v in (extra or {}).items() if k not in ("tool", "args")})
                why = prepared.pop("why_next", None)
                if isinstance(why, dict):
                    if why.get("why"):
                        entry["why"] = str(why["why"])
                    if why.get("needs_previous") and holds:
                        entry["needs_previous"] = True
                    if isinstance(why.get("ready"), dict):
                        entry["ready"] = why["ready"]       # the ready card's fields (gate/readycard.py)
                elif why:
                    entry["why"] = str(why)
                if holds:
                    prepared.setdefault("more", []).append(entry)
                else:
                    prepared["held"] = entry
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def create_prepared_child(self, parent_id: int, hold: Dict[str, Any], n: int) -> Optional[Request]:
        """A later write of one prepared item as a request of its own (its own #N, card and
        decision), on the parent's task, with its own prepared_actions row ("<item key>#<n>")."""
        parent = self.get_request(parent_id)
        if parent is None:
            return None
        pstatus = parent.status or {}
        pp = pstatus.get("prepare") or {}
        task_id = self.task_id_for_request(parent_id)
        now = time.time()
        with self._lock:
            try:
                row = self._db.execute("SELECT source,item_key,kind FROM prepared_actions WHERE request_id=?",
                                       (parent_id,)).fetchone()
                if not row:
                    self._db.commit()
                    return None
                key = f"{row['item_key']}#{int(n)}"
                old = self._db.execute("SELECT request_id FROM prepared_actions WHERE source=? AND item_key=?",
                                       (row["source"], key)).fetchone()
                if old:
                    self._db.commit()
                    rid = int(old["request_id"])
                else:
                    status = {"feed_source": pstatus.get("feed_source"),
                              "prepare": {"item": pp.get("item") or {}, "task": pp.get("task") or "",
                                          "kind": pp.get("kind") or row["kind"], "held": hold,
                                          "parent": parent_id}}
                    if isinstance(pp.get("arrive"), dict):
                        # Work done first for an arriving item: each of its writes is a ready card too
                        # (gate/readycard.py); only the first carries the offer it would otherwise have been.
                        status["prepare"]["arrive"] = {k: v for k, v in pp["arrive"].items()
                                                       if k in ("ref", "origin", "direct")}
                    cur = self._db.execute(
                        "INSERT INTO requests(chat_id,sender,sender_name,mode,subject,original_message,summary,"
                        "scopes_json,prompt,prompt_sha256,state,created_at,updated_at,task_id,status_json) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (parent.chat_id, parent.sender, parent.sender_name, parent.mode, "",
                         parent.original_message, parent.summary, json.dumps(list(parent.scopes or [])),
                         parent.prompt, sha256(parent.prompt), "running", now, now, task_id,
                         json.dumps(status)))
                    rid = cur.lastrowid
                    self._db.execute("INSERT INTO prepared_actions(source,item_key,request_id,kind,outcome,created_at) "
                                     "VALUES(?,?,?,?,?,?)", (row["source"], key, rid, row["kind"], "pending", now))
                    self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return self.get_request(rid)

    def withdraw_request(self, rid: int) -> bool:
        """An ask whose card can no longer go out (the one it needed was rejected): closed, unless a
        decision already moved it past waiting."""
        with self._lock:
            cur = self._db.execute("UPDATE requests SET state='rejected',updated_at=? WHERE id=? "
                                   "AND state IN ('pending','approved')", (time.time(), rid))
            self._db.commit()
            changed = cur.rowcount == 1
        if changed:
            self.notify_change("request", int(rid))
        return changed

    def note_prepared_why(self, rid: int, why: str, needs_previous: bool = False,
                          ready: Optional[Dict[str, Any]] = None) -> bool:
        """Keep the run's own evidence for the write it is about to make (state_why), and the fields of its ready
        card when it declared them (gate/readycard.py); the next held call takes them (hold_prepared_call)."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not prepared or row["state"] not in ("approved", "running"):
                    self._db.commit()
                    return False
                prepared["why_next"] = {"why": str(why or "")[:1200], "needs_previous": bool(needs_previous)}
                if ready:
                    prepared["why_next"]["ready"] = dict(ready)
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def note_prepared_result(self, rid: int, result: Dict[str, Any]) -> bool:
        """Keep the result a prepared run made for the owner alone, with no outgoing write (deliver_result,
        gate/readycard.py); finish() sends it as its card. False when the run is no longer preparing."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not prepared or row["state"] not in ("approved", "running"):
                    self._db.commit()
                    return False
                prepared["result"] = dict(result)
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def note_prepared_done(self, rid: int, entry: Dict[str, Any], limit: int = 12) -> bool:
        """Keep, on a prepared request, one write he approved that was carried out (manager.perform_confirmed ->
        readycard.note_done): its card shows it under Done. False when the request is no longer approved or running
        (readycard keeps it on the card that carries the write instead)."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not prepared or row["state"] not in ("approved", "running"):
                    self._db.commit()
                    return False
                done = list(prepared.get("done") or [])
                done.append(dict(entry))
                prepared["done"] = done[-max(1, int(limit)):]
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def queue_prepared_fold(self, rid: int, item: Dict[str, Any], task: str) -> bool:
        """New messages for a preparation still running: kept on the request, under the same
        row lock the held call is written with, so neither write loses the other. finish()
        re-prepares with them instead of asking. False when the run is no longer preparing."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else {}
                prepared = status.get("prepare")
                if not prepared or row["state"] not in ("approved", "running"):
                    self._db.commit()
                    return False
                prepared["fold"] = {"item": item, "task": task}
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def claim_prepared_followup(self, rid: int) -> bool:
        """The one follow-up of a finished action (prepare.action_finished): True only the first time
        for this request, under the row lock, so a second finish signal makes no second email."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (rid,)).fetchone()
                status = json.loads(row["status_json"] or "{}") if row else None
                if status is None or status.get("followup_claimed"):
                    self._db.commit()
                    return False
                status["followup_claimed"] = True
                self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def begin_prepared_call(self, rid: int) -> bool:
        """A persisted execution claim prevents duplicate delivery and unsafe replay."""
        with self._lock:
            cur = self._db.execute("UPDATE requests SET state='running',updated_at=? WHERE id=? AND state='approved'",
                                   (time.time(), rid))
            self._db.commit()
            changed = cur.rowcount == 1
        if changed:
            self.notify_change("request", int(rid))
        return changed

    def claim_confirmation(self, rid: int) -> bool:
        """A yes claims a pending call before any coroutine can perform it."""
        with self._lock:
            cur = self._db.execute("UPDATE requests SET state='approved',updated_at=? WHERE id=? AND state='pending'",
                                   (time.time(), rid))
            self._db.commit()
            changed = cur.rowcount == 1
        if changed:
            self.notify_change("request", int(rid))
        return changed

    # -- presses of Send on an email's card (gate/sendpress.py) ------------------------------------------------

    def record_send_press(self, request_id: int, *, surface: str, button: str, tool: str, fingerprint: str,
                          call_json: str) -> int:
        """The owner pressed a button on a card: kept with the exact call the card showed. `surface` is required and
        only a button surface is accepted (a typed answer, a rule or any other path cannot write a press)."""
        from .sendpress import BUTTON_SURFACES
        if surface not in BUTTON_SURFACES:
            raise ValueError(f"a press is written only by a button, not by {surface!r}")
        if not str(button or "").strip() or not str(fingerprint or "").strip():
            raise ValueError("a press needs its button and the call it was for")
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO send_presses(request_id,button,surface,pressed_at,tool,fingerprint,call_json) "
                "VALUES(?,?,?,?,?,?,?)" + (" RETURNING id" if self._is_pg else ""),
                (int(request_id), str(button), str(surface), time.time(), str(tool or ""), str(fingerprint),
                 str(call_json or "")))
            pid = int(cur.fetchone()["id"]) if self._is_pg else int(cur.lastrowid)
            self._db.commit()
        return pid

    def open_send_press(self, request_id: int, fingerprint: str, *, max_age_s: float) -> Optional[Dict[str, Any]]:
        """The oldest unused press for exactly this call on this request, younger than max_age_s, or None."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM send_presses WHERE request_id=? AND fingerprint=? AND used_at IS NULL "
                "AND pressed_at>=? ORDER BY id LIMIT 1",
                (int(request_id), str(fingerprint), time.time() - float(max_age_s))).fetchone()
        return dict(row) if row else None

    def use_send_press(self, request_id: int, fingerprint: str, *, by: str,
                       max_age_s: float) -> Optional[Dict[str, Any]]:
        """Find and use up one unused, fresh press for exactly this call, in one transaction: one press, one send."""
        at = time.time()
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute(
                    "SELECT * FROM send_presses WHERE request_id=? AND fingerprint=? AND used_at IS NULL "
                    "AND pressed_at>=? ORDER BY id LIMIT 1",
                    (int(request_id), str(fingerprint), at - float(max_age_s))).fetchone()
                if not row:
                    self._db.rollback()
                    return None
                cur = self._db.execute("UPDATE send_presses SET used_at=?, used_by=? WHERE id=? AND used_at IS NULL",
                                       (at, str(by or ""), int(row["id"])))
                if cur.rowcount != 1:
                    self._db.rollback()
                    return None
                self._db.commit()
            except Exception:
                try:
                    self._db.rollback()
                except Exception:
                    pass
                raise
        return {**dict(row), "used_at": at, "used_by": str(by or "")}

    def pass_send_press(self, request_id: int, *, within_s: float) -> bool:
        """A press used in the last within_s lets its one message past the gateway's own hold, once."""
        at = time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM send_presses WHERE request_id=? AND used_at IS NOT NULL AND used_at>=? "
                "AND passed_at IS NULL ORDER BY used_at DESC LIMIT 1", (int(request_id), at - float(within_s))).fetchone()
            if not row:
                return False
            cur = self._db.execute("UPDATE send_presses SET passed_at=? WHERE id=? AND passed_at IS NULL",
                                   (at, int(row["id"])))
            self._db.commit()
            return cur.rowcount == 1

    def send_presses(self, request_id: int) -> List[Dict[str, Any]]:
        """Every press on a request, oldest first. Kept, never deleted."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM send_presses WHERE request_id=? ORDER BY id",
                                    (int(request_id),)).fetchall()
        return [dict(r) for r in rows]

    def claim_for_draft(self, rid: int) -> bool:
        """"Put it in my drafts" claims a pending held email before the draft is made, so a yes
        or a tap in the meantime cannot also send it (gate/referent.py)."""
        with self._lock:
            cur = self._db.execute("UPDATE requests SET state='drafting',updated_at=? WHERE id=? AND state='pending'",
                                   (time.time(), rid))
            self._db.commit()
            changed = cur.rowcount == 1
        if changed:
            self.notify_change("request", int(rid))
        return changed

    def inbox_event_at(self, chat_id: str, body: str) -> Optional[float]:
        """When the newest inbound event with exactly this body arrived in this chat (several messages
        that arrived together are one turn; each keeps its own time here), or None."""
        try:
            with self._lock:
                row = self._db.execute("SELECT created_at FROM inbox_events WHERE chat_id=? AND body=? "
                                       "ORDER BY id DESC LIMIT 1", (chat_id, body)).fetchone()
        except Exception:  # noqa: BLE001 - a time is help, never a reason to fail
            return None
        return float(row["created_at"]) if row else None

    def put_status(self, rid: int, key: str, value: Any) -> None:
        """One key of a request's status set (None removes it), leaving its state and every other
        key as they are, so a yes or a tap that lands meanwhile is never undone (gate/draftcopy.py)."""
        with self._lock:
            row = self._db.execute("SELECT status_json FROM requests WHERE id=?", (rid,)).fetchone()
            if not row:
                return
            try:
                status = json.loads(row["status_json"] or "{}") or {}
            except (TypeError, ValueError):
                status = {}
            if value is None:
                status.pop(key, None)
            else:
                status[key] = value
            self._db.execute("UPDATE requests SET status_json=? WHERE id=?", (json.dumps(status), rid))
            self._db.commit()

    def last_drafted(self, since: float) -> Optional[Request]:
        """The ask most recently settled as a draft (gate/referent.py)."""
        with self._lock:
            r = self._db.execute("SELECT * FROM requests WHERE state='drafted' AND updated_at>? "
                                 "ORDER BY updated_at DESC, id DESC LIMIT 1", (since,)).fetchone()
        return Request.from_row(r) if r else None

    def get_request(self, rid: int) -> Optional[Request]:
        with self._lock:
            r = self._db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
        return Request.from_row(r) if r else None

    def pending(self) -> List[Request]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM requests WHERE state='pending' ORDER BY id").fetchall()
        return [Request.from_row(r) for r in rows]

    def public_reads_since(self, sender: str, since: float) -> int:
        """How many requests of this person's were answered from public sources since then (gate/publicread.py)."""
        with self._lock:
            rows = self._db.execute("SELECT status_json FROM requests WHERE sender=? AND created_at>=?",
                                    (sender, since)).fetchall()
        return sum('"public_read": true' in (r["status_json"] or "") for r in rows)

    def request_for_inbound(self, inbound_id: Optional[int]) -> Optional[int]:
        """The id of the newest request this inbound message made, None when it made none."""
        if not inbound_id:
            return None
        with self._lock:
            r = self._db.execute("SELECT id FROM requests WHERE inbound_id=? ORDER BY id DESC LIMIT 1",
                                 (int(inbound_id),)).fetchone()
        return int(r["id"]) if r else None

    def public_read_for(self, chat_id: str, inbound_id: Optional[int]) -> Optional[Request]:
        """The lookup from public sources that this inbound message started, if it started one."""
        if not inbound_id:
            return None
        with self._lock:
            r = self._db.execute("SELECT * FROM requests WHERE chat_id=? AND inbound_id=? ORDER BY id DESC LIMIT 1",
                                 (chat_id, inbound_id)).fetchone()
        req = Request.from_row(r) if r else None
        return req if req is not None and (req.status or {}).get("public_read") else None

    def pending_for_thread(self, chat_id: str, *, sender: Optional[str] = None) -> Optional[Request]:
        """The most recent not-yet-finished request on this thread -- or, when `sender`
        is given, the most recent not-yet-finished request on this thread FROM THAT
        SENDER. Group threads share one chat_id across everyone in them: without the
        sender scope, a second person's ask within the dedupe window reads as "a
        request is already waiting" and is silently dropped, even though it is an
        entirely different person's ask. Callers that still want the old thread-wide
        behaviour (e.g. a genuine one-sender thread) simply omit `sender`."""
        with self._lock:
            if sender is not None:
                r = self._db.execute(
                    "SELECT * FROM requests WHERE chat_id=? AND sender=? "
                    "AND state IN ('pending','approved','running') ORDER BY id DESC LIMIT 1",
                    (chat_id, sender),
                ).fetchone()
            else:
                r = self._db.execute(
                    "SELECT * FROM requests WHERE chat_id=? AND state IN ('pending','approved','running') ORDER BY id DESC LIMIT 1",
                    (chat_id,),
                ).fetchone()
        return Request.from_row(r) if r else None

    def last_failed_for_thread(self, chat_id: str, *, exclude_scheduled: bool = False) -> Optional[Request]:
        """The most recent failed request on this thread, if any -- what a "try again"/
        "send what you have"/"let it <label>"/blanket-permission reply after a failure
        notice acts on. `exclude_scheduled=True` leaves out a scheduled run's own failed
        row: a schedule shares the owner's chat_id, so without this a follow-up phrase
        said about something else entirely could re-create the schedule's own prompt as
        a one-off ("try again") or widen its scopes (the blanket grant) -- the owner's
        actual one-off requests are schedule_id IS NULL and are never excluded."""
        with self._lock:
            if exclude_scheduled:
                r = self._db.execute(
                    "SELECT * FROM requests WHERE chat_id=? AND state='failed' AND schedule_id IS NULL "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (chat_id,),
                ).fetchone()
            else:
                r = self._db.execute(
                    "SELECT * FROM requests WHERE chat_id=? AND state='failed' ORDER BY updated_at DESC LIMIT 1",
                    (chat_id,),
                ).fetchone()
        return Request.from_row(r) if r else None

    def last_finished_for_thread(self, chat_id: str, *, window_seconds: float = 600,
                                 exclude_scheduled: bool = True) -> Optional[Request]:
        """The most recent request on this thread that finished -- done or failed --
        within the last `window_seconds`, if any. Used to answer a progress question
        ("did you start?", "any update?") that arrives after the run it is asking
        about has already ended: that answer comes from this row, never by deciding
        the question as a brand new ask. Scheduled runs are excluded by default --
        their own progress reporting is a separate mechanism (schedules.py)."""
        with self._lock:
            clause = "chat_id=? AND state IN ('done','failed') AND updated_at>?"
            args: List[Any] = [chat_id, time.time() - window_seconds]
            if exclude_scheduled:
                clause += " AND schedule_id IS NULL"
            r = self._db.execute(
                f"SELECT * FROM requests WHERE {clause} ORDER BY updated_at DESC LIMIT 1", args
            ).fetchone()
        return Request.from_row(r) if r else None

    def recent_failed_statuses_for_thread(self, chat_id: str, *, window_seconds: float = 600,
                                          exclude_request_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Every failed request's status dict on this thread within the last
        window_seconds, newest first (excluding one request id, typically the one
        whose own failure is being decided right now). Used to tell whether a
        usage-limit failure was already reported recently on this thread, so a
        further ask that fails the same way within the window is not re-announced
        in full -- he is told once, not once per ask."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, status_json FROM requests WHERE chat_id=? AND state='failed' AND updated_at>? "
                "ORDER BY updated_at DESC",
                (chat_id, time.time() - window_seconds),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            if exclude_request_id is not None and r["id"] == exclude_request_id:
                continue
            try:
                out.append(json.loads(r["status_json"] or "{}"))
            except Exception:
                out.append({})
        return out

    def _is_one_to_one_thread(self, chat_id: str) -> bool:
        """Whether `chat_id` is a single-person thread, never a group -- the gate
        tells the two apart by the last routing meta it recorded for the thread
        (conversation_kind == "group"); a thread never seen before is treated as
        one-to-one, since it cannot be a group thread the gate has ever spoken in."""
        route = self.thread_route(chat_id)
        if not route:
            return True
        return (route.get("meta") or {}).get("conversation_kind") != "group"

    def last_failed_for_thread_or_person(self, chat_id: str, sender: str, *,
                                         exclude_scheduled: bool = False,
                                         window_hours: float = 24.0) -> Optional[Request]:
        """last_failed_for_thread(chat_id), or -- when nothing matches there -- the most
        recent failed request within `window_hours` whose sender resolves, through the
        contacts table, to the same person as `sender`. A call's rows can land on a
        different thread record than the same person's texts (an unverified caller on
        the owner's own number: is_owner_on_phone() is true but is_approver() is not, so
        record_id never becomes the owner thread), so a texted "try again" after that
        call would otherwise never find the call's failed request.

        This only widens how the request is FOUND, and only within tight limits: never
        onto a group thread (a shared number or a wrongly merged contact must not let
        one person's "try again" re-run another's request there), and only by a contact
        of a phone, iMessage or Telegram kind -- never email, since a sender address can
        be faked. Ambiguous contact resolution (a conflict) finds nothing. It grants no
        owner power: whatever approval the texter's own sender identity would normally
        need to retry a request, still applies exactly as it did before -- finding a
        person's own failed request is not a permission."""
        req = self.last_failed_for_thread(chat_id, exclude_scheduled=exclude_scheduled)
        if req is not None:
            return req
        res = self.resolve_handles([sender])
        pid = res.get("person_id")
        if not pid or res.get("conflict"):
            return None
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT value FROM contacts WHERE person_id=? AND kind IN ('phone','telegram','imessage')",
                (pid,),
            ).fetchall()
        senders = {r["value"] for r in rows}
        if not senders:
            return None
        # requests.sender is stored as the caller gave it (e.g. "+15550100099"), not
        # the contacts table's normalised form ("5550100099"): normalise each
        # candidate row's sender the same way before comparing, rather than compare
        # raw strings.
        with self._lock:
            clause = "state='failed' AND updated_at>?"
            args: List[Any] = [time.time() - window_hours * 3600]
            if exclude_scheduled:
                clause += " AND schedule_id IS NULL"
            rows2 = self._db.execute(
                f"SELECT * FROM requests WHERE {clause} ORDER BY updated_at DESC LIMIT 50", args
            ).fetchall()
        for row in rows2:
            if not self._is_one_to_one_thread(row["chat_id"]):
                continue
            norm = self.contact_value(self.guess_contact_kind(row["sender"]), row["sender"])
            if norm in senders:
                return Request.from_row(row)
        return None

    def last_outbound_at(self, chat_id: str) -> Optional[float]:
        """When the most recent outbound message on this thread went out, or None
        if the thread has sent nothing -- used to tell whether a failure notice is
        still the last word on the thread (vs. a newer, unrelated conversation)."""
        with self._lock:
            r = self._db.execute(
                "SELECT created_at FROM messages WHERE chat_id=? AND kind='outbound' ORDER BY id DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        return float(r["created_at"]) if r else None

    RUN_STALE_S = 15 * 60  # longer than any executor timeout: a run this old died without reporting

    def running_for_thread(self, chat_id: str) -> Optional[Request]:
        """The most recently started ordinary request, if anything is running."""
        requests = self.running_requests_for_thread(chat_id)
        return requests[0] if requests else None

    def running_requests_for_thread(self, chat_id: str) -> List[Request]:
        """All live ordinary requests, newest first, on either database backend."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM requests WHERE chat_id=? AND state IN ('approved','running') "
                "AND schedule_id IS NULL ORDER BY created_at DESC, id DESC", (chat_id,)
            ).fetchall()
            live = []
            for row in rows:
                req = Request.from_row(row)
                if (req.status or {}).get("feed_source"):
                    continue
                if time.time() - float(row["updated_at"]) > self.RUN_STALE_S:
                    self._db.execute("UPDATE requests SET state='failed', updated_at=? WHERE id=?",
                                     (time.time(), row["id"]))
                    logger.warning("[store] request #%s was stale; marked failed", req.id)
                else:
                    live.append(req)
            self._db.commit()
        return live

    def record_inbound_arrival(self, mid: int, *, arrived_at: float, sender: str,
                               chat_id: str, source_id: str = "") -> None:
        """Keep arrival and identity on the message, not on the later-created request."""
        with self._lock:
            row = self._db.execute("SELECT context_json FROM messages WHERE id=?", (mid,)).fetchone()
            context = json.loads(row["context_json"] or "{}")
            context.update(sender=sender, source_id=source_id, source_chat=chat_id)
            self._db.execute("UPDATE messages SET created_at=?, context_json=? WHERE id=?",
                             (arrived_at, json.dumps(context), mid))
            self._db.commit()

    def append_inbound_text(self, mid: int, added: str) -> None:
        """A later message from the same sender joined the turn answering this inbound
        message before its answer went out: kept as one message, the way the inbox keeps
        several messages of one turn (their bodies joined by a blank line). The added words
        go to long-term memory under the same message."""
        from ..logredact import mask_credentials
        added = mask_credentials(str(added or "")).strip()
        if not mid or not added:
            return
        with self._lock:
            row = self._db.execute("SELECT chat_id,mode,text,created_at FROM messages WHERE id=?", (int(mid),)).fetchone()
            if row is None:
                return
            self._db.execute("UPDATE messages SET text=text || ? WHERE id=?", ("\n\n" + added, int(mid)))
            self._db.commit()
        if graphmem.enabled():
            # The pointer names the row by its own words (their opening), which the added words do not change.
            graphmem.record(row["chat_id"], "inbound", added, row["mode"] or "", message_id=int(mid),
                            speaker=self.memory_speaker(row["chat_id"]), row_text=str(row["text"] or ""))

    def sender_burst(self, mid: Optional[int], sender: str, chat_id: str,
                     runs: List[Request], *, arrived_at: Optional[float] = None,
                     record_id: str = "") -> Optional[Dict[str, Any]]:
        if not sender:
            return None
        with self._lock:
            current = ({"created_at": arrived_at, "chat_id": record_id} if arrived_at is not None else
                       self._db.execute("SELECT created_at,chat_id FROM messages WHERE id=?", (mid,)).fetchone())
            if not current:
                return None
            rows = self._db.execute(
                "SELECT id,created_at,context_json FROM messages WHERE chat_id=? AND kind='inbound' "
                "AND id<? AND created_at>=? ORDER BY id DESC",
                (current["chat_id"], mid or 9223372036854775807, float(current["created_at"]) - 90)).fetchall()
            for row in rows:
                context = json.loads(row["context_json"] or "{}")
                if context.get("sender") != sender or context.get("source_chat") != chat_id:
                    continue
                claim = self._db.execute("SELECT request_id FROM run_messages WHERE message_id=?",
                                         (row["id"],)).fetchone()
                target = next((r for r in runs if r.sender == sender and (
                    r.inbound_id == row["id"] or (claim and claim["request_id"] == r.id))), None)
                # The immediately previous message must belong to live work. Never skip
                # an intervening independent message to attach to an older request.
                if target is None:
                    return None
                return {"request": target, "gap": float(current["created_at"]) - float(row["created_at"]),
                        "source_id": context.get("source_id", "")}
        return None

    def run_message_gap(self, mid: Optional[int], req: Request, now: float) -> float:
        with self._lock:
            current = self._db.execute("SELECT created_at FROM messages WHERE id=?", (mid,)).fetchone()
            row = self._db.execute(
                "SELECT MAX(m.created_at) AS at FROM messages m WHERE m.id<>? AND "
                "(m.id=? OR m.id IN (SELECT message_id FROM run_messages WHERE request_id=?))",
                (mid or 0, req.inbound_id or 0, req.id)).fetchone()
        return max(0.0, float(current["created_at"] if current else now) -
                   float(row["at"] if row and row["at"] is not None else req.created_at))

    def merge_queued_message(self, rid: int, note: str) -> bool:
        """Atomically merge before execution claims the request, including its hash."""
        with self._lock:
            row = self._db.execute("SELECT prompt,original_message FROM requests WHERE id=? AND state='approved'",
                                   (rid,)).fetchone()
            if not row:
                return False
            prompt = row["prompt"] + "\n\n" + note
            cur = self._db.execute(
                "UPDATE requests SET prompt=?,prompt_sha256=?,original_message=?,updated_at=? "
                "WHERE id=? AND state='approved'",
                (prompt, sha256(prompt), row["original_message"] + "\n\n" + note, time.time(), rid))
            self._db.commit()
            return cur.rowcount > 0

    def join_waiting_request(self, rid: int, *, prompt_note: str, words: str, entry: Dict[str, Any],
                             limit: int) -> bool:
        """A follow-up joins a request that is still waiting for the owner (manager.join_waiting_request): its
        words go under the ask (the prompt the run will get and the words the card shows, in order) and it is
        noted on the request (status "follow_ups"). Atomic, and only while the request still waits and holds
        fewer than `limit` follow-ups. False otherwise: nothing is changed."""
        with self._lock:
            row = self._db.execute("SELECT prompt,original_message,status_json FROM requests "
                                   "WHERE id=? AND state='pending'", (rid,)).fetchone()
            if not row:
                return False
            try:
                status = json.loads(row["status_json"] or "{}") or {}
            except (TypeError, ValueError):
                status = {}
            joined = list(status.get("follow_ups") or [])
            if len(joined) >= int(limit):
                return False
            status["follow_ups"] = joined + [dict(entry)]
            prompt = row["prompt"] + "\n\n" + prompt_note
            cur = self._db.execute(
                "UPDATE requests SET prompt=?,prompt_sha256=?,original_message=?,status_json=?,updated_at=? "
                "WHERE id=? AND state='pending'",
                (prompt, sha256(prompt), (row["original_message"] or "") + "\n\n" + words, json.dumps(status),
                 time.time(), rid))
            self._db.commit()
            changed = cur.rowcount > 0
        if changed:
            self.notify_change("request", int(rid))
        return changed

    def mark_steered_message(self, mid: Optional[int], req: Request, *, inbox_ids: List[int]) -> None:
        if not mid:
            return
        with self._lock:
            row = self._db.execute("SELECT context_json FROM messages WHERE id=?", (mid,)).fetchone()
            context = json.loads(row["context_json"] or "{}")
            context.update(added_to=req.summary, request_id=req.id)
            self._db.execute("UPDATE messages SET context_json=? WHERE id=?", (json.dumps(context), mid))
            for event_id in inbox_ids:
                event = self._db.execute("SELECT meta_json FROM inbox_events WHERE id=?", (event_id,)).fetchone()
                if event:
                    meta = json.loads(event["meta_json"] or "{}")
                    meta.update(added_to=req.summary, request_id=req.id)
                    self._db.execute("UPDATE inbox_events SET meta_json=? WHERE id=?", (json.dumps(meta), event_id))
            self._db.commit()
        for event_id in inbox_ids:
            self.notify_change("inbox", int(event_id))      # it now shows the request it joined

    def claim_run_message(self, message_id: Optional[int], request_id: int) -> None:
        if not message_id:
            return
        with self._lock:
            self._db.execute(
                "INSERT INTO run_messages(message_id, request_id) VALUES(?,?) "
                "ON CONFLICT(message_id) DO NOTHING", (message_id, request_id))
            self._db.commit()

    def inbound_for_run(self, req: Request, chat_id: str, *, unhandled_only: bool = False) -> List[Dict[str, Any]]:
        """Follow-ups assigned to this run; retries exclude additions already accepted."""
        with self._lock:
            rows = self._db.execute(
                "SELECT m.id, m.text, m.context_json FROM messages m JOIN run_messages r ON r.message_id=m.id "
                "WHERE m.chat_id=? AND m.kind='inbound' AND r.request_id=? AND m.id<>? "
                "AND NOT EXISTS (SELECT 1 FROM requests q WHERE q.inbound_id=m.id) "
                "AND NOT EXISTS (SELECT 1 FROM messages a WHERE a.reply_to=m.id AND a.role='answer') "
                "ORDER BY m.id", (chat_id, req.id, req.inbound_id or 0)).fetchall()
        return [{"id": int(r["id"]), "text": r["text"]} for r in rows
                if not unhandled_only or not json.loads(r["context_json"] or "{}").get("added_to")]

    def outbound_since(self, chats: List[str], since: float) -> List[Dict[str, Any]]:
        """The outbound messages written down in these chats' records since `since`, oldest first, with their
        role and the inbound they answer (gate/dmfloor.py: a send that never went through the outbox is still
        written down here)."""
        ids = [str(c) for c in dict.fromkeys(chats or []) if c]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._db.execute(
                f"SELECT id,chat_id,role,reply_to,created_at FROM messages WHERE kind='outbound' AND created_at>=? "
                f"AND chat_id IN ({marks}) ORDER BY id", (float(since), *ids)).fetchall()
        return [dict(r) for r in rows]

    def runs_of_message(self, message_id: int) -> List[int]:
        """The requests an inbound message was handed to as an addition (run_messages), oldest first."""
        with self._lock:
            rows = self._db.execute("SELECT request_id FROM run_messages WHERE message_id=? ORDER BY request_id",
                                    (int(message_id or 0),)).fetchall()
        return [int(r["request_id"]) for r in rows]

    def steered_into_run(self, req: Request) -> List[str]:
        """The words of every message this run accepted as an addition (handed to it while it
        ran, or merged into it before it started), oldest first. They belong to its answer,
        a failure included, so a retry of it has to carry them."""
        with self._lock:
            rows = self._db.execute(
                "SELECT m.text, m.context_json FROM messages m JOIN run_messages r ON r.message_id=m.id "
                "WHERE r.request_id=? AND m.kind='inbound' AND m.id<>? "
                "AND NOT EXISTS (SELECT 1 FROM requests q WHERE q.inbound_id=m.id) "
                "ORDER BY m.id", (req.id, req.inbound_id or 0)).fetchall()
        return [r["text"] for r in rows if json.loads(r["context_json"] or "{}").get("added_to")]

    def inbound_since(self, chat_id: str, since: float) -> List[Dict[str, Any]]:
        """Inbound messages ({id, text}) on this thread after a point in time, oldest first.
        Overheard messages (role 'overheard': aimed at another bot, or ones the room's mode
        or the group judgment kept the assistant out of) are history only, never something
        to pick up and answer later, so they are left out."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, text FROM messages WHERE chat_id=? AND kind='inbound' AND created_at>? "
                "AND COALESCE(role, '')<>'overheard' ORDER BY id",
                (chat_id, since),
            ).fetchall()
        return [{"id": int(r["id"]), "text": r["text"]} for r in rows]

    def requests_for_task(self, task_id: int) -> List[Request]:
        """Every request on one task, oldest first."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM requests WHERE task_id=? ORDER BY id", (int(task_id),)).fetchall()
        return [Request.from_row(r) for r in rows]

    def finish_outside(self, rid: int, key: str, entry: Dict[str, Any], states: Tuple[str, ...], limit: int = 10) -> bool:
        """An ask still waiting on the owner that he did himself (gate/outside.py): done, with what he did kept under
        `key`, in one step under the row's lock. False when it is no longer in one of `states`: a tap that landed first
        stands. Nobody is told here (the caller closes the to-do first, then notifies)."""
        with self._lock:
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT state,status_json FROM requests WHERE id=?" +
                                       (" FOR UPDATE" if self._is_pg else ""), (int(rid),)).fetchone()
                if row is None or row["state"] not in states:
                    self._db.commit()
                    return False
                status = json.loads(row["status_json"] or "{}") or {}
                kept = [n for n in status.get(key) or [] if isinstance(n, dict) and n.get("id") != entry.get("id")]
                status[key] = (kept + [entry])[-max(1, int(limit)):]
                self._db.execute("UPDATE requests SET state='done', status_json=?, updated_at=? WHERE id=?",
                                 (json.dumps(status), time.time(), int(rid)))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            tid = self._db.execute("SELECT task_id FROM requests WHERE id=?", (int(rid),)).fetchone()
        if tid and tid["task_id"]:
            self.reindex_task(int(tid["task_id"]))
        return True

    def cancel_request(self, rid: int, *, by: str = _OWNER_FIRST.lower()) -> None:
        """The owner stopped this request. It goes to the same state a declined request
        is in ('rejected'), flagged cancelled, and set_state never moves it out again:
        nothing resumes, retries or finishes it after this."""
        req = self.get_request(rid)
        status = dict((req.status if req is not None else None) or {})
        status.update({"cancelled": True, "cancelled_by": by, "cancelled_at": time.time(),
                       "cancelled_from": req.state if req is not None else ""})
        with self._lock:
            self._db.execute("UPDATE requests SET state='rejected', status_json=?, updated_at=? WHERE id=?",
                             (json.dumps(status), time.time(), rid))
            self._db.commit()
            tid = self._db.execute("SELECT task_id FROM requests WHERE id=?", (rid,)).fetchone()
        if tid and tid["task_id"]:
            self.reindex_task(int(tid["task_id"]))
        self.notify_change("request", int(rid))

    def request_cancelled(self, rid: int) -> bool:
        with self._lock:
            row = self._db.execute("SELECT state, status_json FROM requests WHERE id=?", (rid,)).fetchone()
        if row is None or row["state"] != "rejected":
            return False
        try:
            return bool(json.loads(row["status_json"] or "{}").get("cancelled"))
        except (TypeError, ValueError):
            return False

    # Who hears that a request or a task changed (gate/todos.py keeps its to-do log in step as things happen).
    # Called after the write is committed and outside the lock; a listener that fails never fails the write.
    CHANGE_LISTENERS: List[Any] = []

    def notify_change(self, kind: str, key: Any) -> None:
        for fn in list(Store.CHANGE_LISTENERS):
            try:
                fn(self, str(kind), key)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[store] change listener failed for %s %s: %s", kind, key, exc)

    def set_state(self, rid: int, state: str, *, status: Optional[Dict[str, Any]] = None,
                  raw_output: Optional[str] = None) -> None:
        if state != "rejected" and self.request_cancelled(rid):
            logger.warning("[store] request #%s was stopped by the owner; not moving it to %r", rid, state)
            return
        with self._lock:
            if status is not None and not all(k in status for k in KEPT_KEYS):
                # What a card of this request keeps about itself (its summaries, the follow-on it already
                # sent on More) outlives a new status for the request: the run's own status for its next
                # held step never carries them, and dropping them gave the next card of the same request
                # no context sentence (2026-12-12). Each is keyed by a hash of what it is about, so a kept
                # one is used only for exactly that text.
                row = self._db.execute("SELECT status_json FROM requests WHERE id=?", (rid,)).fetchone()
                try:
                    old = json.loads(row["status_json"] or "{}") if row else {}
                except (TypeError, ValueError):
                    old = {}
                kept = {k: old[k] for k in KEPT_KEYS if isinstance(old, dict) and k in old and k not in status}
                if kept:
                    status = {**status, **kept}
            self._db.execute(
                "UPDATE requests SET state=?, status_json=COALESCE(?,status_json), "
                "raw_output=COALESCE(?,raw_output), updated_at=? WHERE id=?",
                (state, json.dumps(status) if status is not None else None, raw_output, time.time(), rid),
            )
            self._db.commit()
            tid = self._db.execute("SELECT task_id FROM requests WHERE id=?", (rid,)).fetchone()
        if tid and tid["task_id"]:
            self.reindex_task(int(tid["task_id"]))
        self.notify_change("request", int(rid))

    def revise_prompt(self, rid: int, prompt: str) -> Request:
        with self._lock:
            self._db.execute(
                "UPDATE requests SET prompt=?, prompt_sha256=?, revision=revision+1, state='pending', updated_at=? WHERE id=?",
                (prompt, sha256(prompt), time.time(), rid),
            )
            self._db.commit()
        return self.get_request(rid)  # type: ignore[return-value]

    # -- schedules ------------------------------------------------------
    def create_schedule(self, *, chat_id: str, task_id: int, title: str, prompt: str,
                        kind: str, scopes: List[str], timezone: str, report_mode: str,
                        cron: str = "", run_at: Optional[float] = None,
                        next_run: Optional[float] = None, max_runs: int = 20,
                        deadline: Optional[float] = None,
                        cadence_kind: str = "", cadence: Optional[Dict[str, Any]] = None,
                        report_every_time: bool = False, until: Optional[float] = None,
                        origin_mode: str = "", origin_chat_id: str = "") -> Schedule:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO schedules(chat_id,task_id,title,prompt,prompt_sha256,kind,cron,run_at,timezone,"
                "scopes_json,report_mode,state,next_run,max_runs,deadline,cadence_kind,cadence_json,"
                "report_every_time,until,origin_mode,origin_chat_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,'proposed',?,?,?,?,?,?,?,?,?,?,?)",
                (chat_id, task_id, title, prompt, sha256(prompt), kind, cron or None, run_at, timezone,
                 json.dumps(sorted(set(scopes))), report_mode, next_run, max_runs, deadline,
                 cadence_kind, json.dumps(cadence or {}), int(bool(report_every_time)), until,
                 origin_mode, origin_chat_id or chat_id, now, now),
            )
            self._db.commit()
        sid = int(cur.lastrowid)
        self.notify_change("schedule", sid)
        return self.get_schedule(sid)  # type: ignore[return-value]

    def get_schedule(self, schedule_id: int) -> Optional[Schedule]:
        with self._lock:
            row = self._db.execute("SELECT * FROM schedules WHERE id=?", (int(schedule_id),)).fetchone()
        return Schedule.from_row(row) if row else None

    def schedules(self, states: Optional[List[str]] = None) -> List[Schedule]:
        """The owner's schedules (model runs). Timers whose action is code (SYSTEM_TIMER_KINDS)
        live in the same table but are listed by system_timers(), never here."""
        kinds = ",".join("?" for _ in SYSTEM_TIMER_KINDS)
        with self._lock:
            if states:
                marks = ",".join("?" for _ in states)
                rows = self._db.execute(
                    f"SELECT * FROM schedules WHERE state IN ({marks}) AND kind NOT IN ({kinds}) "
                    "ORDER BY id DESC", (*states, *SYSTEM_TIMER_KINDS)).fetchall()
            else:
                rows = self._db.execute(f"SELECT * FROM schedules WHERE kind NOT IN ({kinds}) ORDER BY id DESC",
                                        SYSTEM_TIMER_KINDS).fetchall()
        return [Schedule.from_row(r) for r in rows]

    def system_timers(self, kind: str) -> List[Schedule]:
        """Every timer of one code kind, in any state, oldest first."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM schedules WHERE kind=? ORDER BY id", (kind,)).fetchall()
        return [Schedule.from_row(r) for r in rows]

    def create_system_timer(self, *, kind: str, title: str, cadence: Dict[str, Any], state: str,
                            next_run: Optional[float], timezone: str = "America/New_York") -> Schedule:
        """A timer the scheduler owns whose action is code, not a model run: no prompt, no scopes,
        no task, never proposed. `state` is active or paused from the start."""
        if kind not in SYSTEM_TIMER_KINDS:
            raise ValueError(f"not a system timer kind: {kind}")
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO schedules(chat_id,task_id,title,prompt,prompt_sha256,kind,timezone,scopes_json,"
                "report_mode,state,next_run,max_runs,cadence_kind,cadence_json,origin_mode,origin_chat_id,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("", 0, title, "", sha256(""), kind, timezone, "[]", "never", state, next_run, 0,
                 "every", json.dumps(cadence or {}), "system", "", now, now),
            )
            self._db.commit()
        return self.get_schedule(int(cur.lastrowid))  # type: ignore[return-value]

    def due_schedules(self, now: float) -> List[Schedule]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM schedules WHERE state='active' AND next_run IS NOT NULL "
                "AND next_run<=? ORDER BY next_run,id", (now,)).fetchall()
        return [Schedule.from_row(r) for r in rows]

    def request_running_for_schedule(self, schedule_id: int) -> Optional[Request]:
        """The request currently in flight for this schedule, if any. Same staleness
        rule as running_for_thread: a request stuck in 'approved' or 'running' since
        before RUN_STALE_S died without reporting (a crash between _fire creating it
        and execute() finishing it) and must never block every later firing forever."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM requests WHERE schedule_id=? AND state IN ('pending','approved','running') "
                "ORDER BY id DESC LIMIT 1", (int(schedule_id),)).fetchone()
            if row and row["state"] in ("approved", "running") and \
                    time.time() - float(row["updated_at"]) > self.RUN_STALE_S:
                self._db.execute("UPDATE requests SET state='failed', updated_at=? WHERE id=?",
                                 (time.time(), row["id"]))
                self._db.commit()
                logger.warning("[store] scheduled request #%s had been %r since %s; marked failed (stale)",
                               row["id"], row["state"], row["updated_at"])
                return None
        return Request.from_row(row) if row else None

    def pending_requests_for_schedule(self, schedule_id: int) -> List[Request]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM requests WHERE schedule_id=? AND state='pending' ORDER BY id",
                (int(schedule_id),)).fetchall()
        return [Request.from_row(row) for row in rows]

    def update_schedule(self, schedule_id: int, **changes: Any) -> Schedule:
        allowed = {"title", "prompt", "prompt_sha256", "kind", "cron", "run_at", "timezone", "scopes",
                   "scopes_json", "report_mode", "state", "next_run", "last_run", "last_request_id",
                   "run_count", "max_runs", "deadline", "notes", "revision", "consecutive_failures",
                   "last_outcome", "cadence_kind", "cadence", "cadence_json", "report_every_time",
                   "until", "origin_mode", "origin_chat_id", "last_note", "failure_reset_at", "retry_at"}
        bad = set(changes) - allowed
        if bad:
            raise ValueError(f"unknown schedule columns: {sorted(bad)}")
        if not changes:
            return self.get_schedule(schedule_id)  # type: ignore[return-value]
        if "prompt" in changes:
            changes["prompt_sha256"] = sha256(str(changes["prompt"]))
        if "scopes" in changes:
            changes["scopes_json"] = json.dumps(sorted(set(changes.pop("scopes"))))
        if "cadence" in changes:
            changes["cadence_json"] = json.dumps(changes.pop("cadence") or {})
        if "report_every_time" in changes:
            changes["report_every_time"] = int(bool(changes["report_every_time"]))
        if "notes" in changes and not isinstance(changes["notes"], str):
            changes["notes"] = json.dumps(changes["notes"], ensure_ascii=False)
        changes["updated_at"] = time.time()
        sets = ", ".join(f"{name}=?" for name in changes)
        with self._lock:
            self._db.execute(f"UPDATE schedules SET {sets} WHERE id=?", (*changes.values(), int(schedule_id)))
            self._db.commit()
        if SCHEDULE_SHOWN_COLUMNS & set(changes):
            self.notify_change("schedule", int(schedule_id))
        return self.get_schedule(schedule_id)  # type: ignore[return-value]

    def delete_schedule(self, schedule_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM schedules WHERE id=?", (int(schedule_id),))
            self._db.commit()
        if cur.rowcount:
            self.notify_change("schedule", int(schedule_id))
        return bool(cur.rowcount)

    # -- schedule runs ----------------------------------------------------
    def create_schedule_run(self, schedule_id: int, request_id: Optional[int],
                            started_at: float) -> int:
        """Start recording one firing of a schedule. finish_schedule_run fills in
        the rest once the executor returns."""
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO schedule_runs(schedule_id,request_id,started_at,complete,outcome,"
                "result_line,final_status,denied_json,note,changed) "
                "VALUES(?,?,?,0,'','','','[]','',0)",
                (int(schedule_id), request_id, started_at),
            )
            self._db.commit()
            run_id = int(cur.lastrowid)
        self.notify_change("schedule", int(schedule_id))
        return run_id

    def finish_schedule_run(self, run_id: int, *, finished_at: float, complete: bool,
                            outcome: str, result_line: str, final_status: str,
                            denied: Optional[List[Dict[str, Any]]], note: str,
                            changed: bool, cost_usd: Optional[float], failure_class: str = "",
                            failure_reason: str = "", reset_at: Optional[float] = None) -> None:
        """Record the result of a run. `final_status` and `result_line` are stored
        whole -- never cut, however long the model's closing text ran."""
        with self._lock:
            self._db.execute(
                "UPDATE schedule_runs SET finished_at=?, complete=?, outcome=?, result_line=?, "
                "final_status=?, denied_json=?, note=?, changed=?, cost_usd=?, "
                "failure_class=?, failure_reason=?, reset_at=? WHERE id=?",
                (finished_at, int(bool(complete)), outcome, result_line, final_status,
                 json.dumps(denied or []), note, int(bool(changed)), cost_usd, failure_class, failure_reason, reset_at, int(run_id)),
            )
            self._db.commit()
            row = self._db.execute("SELECT schedule_id FROM schedule_runs WHERE id=?", (int(run_id),)).fetchone()
        if row:
            self.notify_change("schedule", int(row["schedule_id"]))

    def schedule_runs(self, schedule_id: int, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Every recorded run of one schedule, newest first."""
        sql = "SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY id DESC"
        params: List[Any] = [int(schedule_id)]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [self._schedule_run_from_row(r) for r in rows]

    def last_schedule_run(self, schedule_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY id DESC LIMIT 1",
                (int(schedule_id),)).fetchone()
        return self._schedule_run_from_row(row) if row else None

    @staticmethod
    def _schedule_run_from_row(r: Any) -> Dict[str, Any]:
        return {
            "id": int(r["id"]), "schedule_id": int(r["schedule_id"]),
            "request_id": int(r["request_id"]) if r["request_id"] is not None else None,
            "started_at": float(r["started_at"]),
            "finished_at": float(r["finished_at"]) if r["finished_at"] is not None else None,
            "failure_class": r["failure_class"], "failure_reason": r["failure_reason"], "reset_at": r["reset_at"],
            "complete": bool(r["complete"]), "outcome": str(r["outcome"] or ""),
            "result_line": str(r["result_line"] or ""), "final_status": str(r["final_status"] or ""),
            "denied": json.loads(r["denied_json"] or "[]"), "note": str(r["note"] or ""),
            "changed": bool(r["changed"]),
            "cost_usd": float(r["cost_usd"]) if r["cost_usd"] is not None else None,
        }

    def schedule_for_message(self, message_id: int) -> Optional[Schedule]:
        """The schedule an outbound notice was about, if any -- lets a bare reply on
        that thread be understood as answering that schedule rather than the
        single open proposal (see open_schedule_proposal)."""
        with self._lock:
            row = self._db.execute(
                "SELECT schedule_id FROM messages WHERE id=?", (int(message_id),)).fetchone()
        if not row or row["schedule_id"] is None:
            return None
        return self.get_schedule(int(row["schedule_id"]))

    def open_schedule_proposal(self, chat_id: str) -> Optional[Schedule]:
        """The one schedule on this thread still waiting on a plain yes/no, if any.
        A bare "yes" on a thread answers this and nothing else."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM schedules WHERE chat_id=? AND state='proposed' ORDER BY id DESC LIMIT 1",
                (chat_id,)).fetchone()
        return Schedule.from_row(row) if row else None

    def backfill_schedule_runs(self, schedule_id: int) -> int:
        """Create a schedule_runs row for every past request of this schedule
        (one that finished, done or failed) that has none yet, taking times
        and outcome from the request row itself. Idempotent: a request that
        already has a row -- from a real run, or from an earlier backfill --
        is left alone, so running this twice creates nothing the second time."""
        with self._lock:
            existing = {int(r["request_id"]) for r in self._db.execute(
                "SELECT request_id FROM schedule_runs WHERE schedule_id=? AND request_id IS NOT NULL",
                (int(schedule_id),)).fetchall()}
            rows = self._db.execute(
                "SELECT * FROM requests WHERE schedule_id=? AND state IN ('done','failed') ORDER BY id",
                (int(schedule_id),)).fetchall()
        created = 0
        for row in rows:
            rid = int(row["id"])
            if rid in existing:
                continue
            req = Request.from_row(row)
            status = req.status or {}
            outcome = "complete" if req.state == "done" else "failed"
            result_line = str(status.get("result_line") or status.get("summary") or status.get("error") or "")
            final_status = str(status.get("final_status") or result_line)
            with self._lock:
                self._db.execute(
                    "INSERT INTO schedule_runs(schedule_id,request_id,started_at,finished_at,complete,outcome,"
                    "result_line,final_status,denied_json,note,changed) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (int(schedule_id), rid, float(row["created_at"]), float(row["updated_at"]),
                     int(outcome == "complete"), outcome, result_line, final_status, "[]", "", 0),
                )
                self._db.commit()
            created += 1
        return created

    def _migrate_schedule_cadence_model(self) -> None:
        """One-time-per-row, idempotent: carry every schedule row forward from the old
        kind/report_mode/notes model to cadence_kind/cadence_json/report_every_time/last_note.
        Only touches rows whose cadence_kind is still unset, so running this twice (or
        against a Postgres database the coordinator fills with old-shape test rows)
        changes nothing the second time. No real data is touched here -- see the data
        contract's note that live rows are migrated separately by the coordinator.
        Called from __init__ while self._lock is already held (same convention as
        _migrate_people_model): no re-entrant lock acquisition here."""
        from datetime import datetime
        # A migrated 'continue'-kind row with no cadence supplied is deliberately left
        # with cadence_kind still empty (paused, last_outcome 'needs a cadence') -- the
        # WHERE below would otherwise match it again on every restart and keep rewriting
        # state/last_outcome, undoing anything that happened to it since. Excluding that
        # one last_outcome is what makes this run exactly once per row.
        rows = self._db.execute(
            "SELECT id, kind, cron, run_at, report_mode, state, notes FROM schedules "
            "WHERE (cadence_kind='' OR cadence_kind IS NULL) "
            "AND (last_outcome IS NULL OR last_outcome != 'needs a cadence')"
        ).fetchall()
        for r in rows:
            kind = str(r["kind"] or "")
            state = str(r["state"] or "")
            cadence_kind = ""
            cadence: Dict[str, Any] = {}
            new_state = None
            last_outcome = None
            if kind == "cron":
                cadence_kind = "cron"
                cadence = {"expr": str(r["cron"] or "")}
            elif kind == "once":
                cadence_kind = "once"
                run_at = r["run_at"]
                cadence = {"at": datetime.fromtimestamp(float(run_at)).isoformat(timespec="minutes")
                           if run_at is not None else ""}
            elif kind == "continue":
                # The removed `continue` kind had no fixed cadence of its own. One
                # supplied by the caller (via a later update_schedule, never from this
                # migration itself) becomes "every"; otherwise it cannot run unattended
                # any more and is paused with a reason the owner can act on.
                cadence_kind = ""
                new_state = "paused"
                last_outcome = "needs a cadence"
            else:
                cadence_kind = kind

            if state in ("done", "failed", "rejected"):
                new_state = "ended"

            report_every_time = 1 if str(r["report_mode"] or "") == "always" else 0

            last_note = ""
            try:
                for entry in reversed(json.loads(r["notes"] or "[]")):
                    if isinstance(entry, dict) and entry.get("kind") == "model":
                        last_note = str(entry.get("text") or "")
                        break
                    if isinstance(entry, str):
                        last_note = entry
                        break
            except (TypeError, ValueError):
                pass

            sets = ["cadence_kind=?", "cadence_json=?", "report_every_time=?", "last_note=?"]
            params: List[Any] = [cadence_kind, json.dumps(cadence), report_every_time, last_note]
            if new_state is not None:
                sets.append("state=?")
                params.append(new_state)
            if last_outcome is not None:
                sets.append("last_outcome=?")
                params.append(last_outcome)
            params.append(int(r["id"]))
            self._db.execute(f"UPDATE schedules SET {', '.join(sets)} WHERE id=?", params)

    # -- tasks -----------------------------------------------------------
    def create_task(self, title: str, participants: Optional[List[Any]] = None) -> Dict[str, Any]:
        """Start a task. ``participants`` is a list of (raw_key, display) pairs or bare strings."""
        now = time.time()
        title = _cut_words(_task_text(title), 160) or "Untitled task"
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO tasks(key,display,title,state,created_at,updated_at) VALUES('','',?,?,?,?)",
                (title, "open", now, now),
            )
            tid = int(cur.lastrowid)
            self._db.commit()
        for p in participants or []:
            raw, display = (p if isinstance(p, (tuple, list)) else (p, p))
            self.add_participant(tid, str(raw), str(display or raw))
        self.reindex_task(tid)
        # Its workstream by rule at once (gate/workstreams.py); a conversation task is sorted again
        # by the model right after, from the manager, which knows the chat.
        from . import workstreams
        workstreams.assign_by_rules(self, tid, title)
        return self.get_task(tid)  # type: ignore[return-value]

    def remember_person(self, person: "Person") -> None:
        """Record every key we know for a contact, so later lookups by any of them match.
        Also upserts each key into the new contacts table (person_id=None, source=
        'traffic'): a handle already attached to someone just gets last_seen refreshed;
        a brand-new handle shows up as an unlinked contact. Never creates a person and
        never detaches a contact a human already assigned."""
        if not person.person_id:
            return
        now = time.time()
        with self._lock:
            for k in person.keys:
                self._db.execute(
                    "INSERT INTO people(person_id,key,display,updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(person_id,key) DO UPDATE SET display=CASE WHEN excluded.display<>'' "
                    "THEN excluded.display ELSE people.display END, updated_at=excluded.updated_at",
                    (person.person_id, k, person.display, now),
                )
                kind = self.guess_contact_kind(k)
                self._upsert_contact_locked(kind, k, person_id=None, source="traffic", last_seen=now)
            self._db.commit()

    def whatsapp_chats(self) -> Dict[str, str]:
        """WhatsApp conversation id -> the chat it is here, from each WhatsApp thread's stored reply meta
        (whatsappledger.py labels a conversation's episodes with it). A group's chat is its conversation."""
        with self._lock:
            rows = self._db.execute(
                "SELECT chat_id, meta_json FROM threads WHERE mode='whatsapp' OR chat_id LIKE 'whatsapp:%' "
                "ORDER BY updated_at ASC").fetchall()
        out: Dict[str, str] = {}
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
                meta = meta if isinstance(meta, dict) else {}
            except Exception:  # noqa: BLE001
                meta = {}
            conv = str(meta.get("conversation_id") or "").strip()
            if not conv and str(r["chat_id"]).startswith("whatsapp:"):
                conv = str(r["chat_id"]).split(":", 1)[1]
            if conv:
                out[conv] = str(r["chat_id"])
        return out

    def _thread_senders(self) -> List[Dict[str, Any]]:
        """Every thread's id, whether it is a group, and the handle it was last written from."""
        with self._lock:
            rows = self._db.execute("SELECT chat_id, meta_json FROM threads").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
                meta = meta if isinstance(meta, dict) else {}
            except Exception:  # noqa: BLE001
                meta = {}
            out.append({"chat_id": str(r["chat_id"]), "sender": str(meta.get("sender") or ""),
                        "group": meta.get("conversation_kind") == "group" or bool(meta.get("group_title")),
                        "owner": bool(meta.get("owner"))})
        return out

    def message_chats(self, message_ids: List[int]) -> Dict[int, str]:
        """The chat each stored row was written in, by its number. Never how long-term memory tells where an
        item was said: a number can be given to another row (gate/memorigin.py confirms each item itself)."""
        ids = list(dict.fromkeys(int(i) for i in message_ids))[:5000]
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._db.execute(
                f"SELECT id, chat_id FROM messages WHERE id IN ({marks})", ids).fetchall()
        return {int(r["id"]): str(r["chat_id"]) for r in rows if r["chat_id"]}

    def memory_group_chats(self) -> List[str]:
        """The group chats (several people in one room) that have a thread here."""
        return [t["chat_id"] for t in self._thread_senders() if t["group"]]

    def memory_chats_for_person(self, person_id: str) -> List[str]:
        """The direct chats, on any channel, whose sender is a contact of this person.
        Group chats are left out (a group's last sender says nothing about its members), and
        so are the owner's own threads."""
        with self._lock:
            rows = self._db.execute(
                "SELECT kind, value, person_id FROM contacts WHERE person_id IS NOT NULL").fetchall()
        mine = {(r["kind"], r["value"]) for r in rows if self._resolve_person(r["person_id"]) == person_id}
        out: List[str] = []
        for t in self._thread_senders():
            if t["group"] or t["owner"] or t["chat_id"] == "owner" or not t["sender"]:
                continue
            kind = self.guess_contact_kind(t["sender"])
            if kind in ("email", "phone", "telegram") and (kind, self.contact_value(kind, t["sender"])) in mine:
                out.append(t["chat_id"])
        return out

    def team_people(self, team: str) -> List[Dict[str, Any]]:
        """The live people who hold a team's memory grant (`memory:team:<team>`), through one of
        their roles or on their own record (gate/brainaccess.py)."""
        from . import brainaccess
        want = brainaccess.norm(team)
        role_scopes = {r["name"]: set(r["scopes"] or []) for r in self.roles()}
        out = []
        for p in self.list_people():
            held = set(p.get("scopes") or [])
            for name in held_role_names(p):
                held |= role_scopes.get(name, set())
            if want and any(brainaccess.grant_team(s) == want for s in held):
                out.append(p)
        return out

    def team_memory_chats(self, team: str) -> List[str]:
        """The direct chats, on any channel, of the people holding a team's memory grant: their
        conversations with the assistant are the team's episodes in long-term memory."""
        out: List[str] = []
        for p in self.team_people(team):
            out += self.memory_chats_for_person(p["id"])
        return list(dict.fromkeys(out))

    def telegram_ids_for_person(self, person_id: str) -> List[str]:
        """The Telegram user ids on one person's record."""
        with self._lock:
            rows = self._db.execute(
                "SELECT kind, value, person_id FROM contacts WHERE kind='telegram' AND person_id IS NOT NULL").fetchall()
        return [str(r["value"]) for r in rows
                if self._resolve_person(r["person_id"]) == person_id and str(r["value"]).lstrip("-").isdigit()]

    def emails_for_person(self, person_id: str) -> List[str]:
        """The email addresses on one person's record, lower case (their own correspondence in long-term memory,
        gate/brainaccess.py). A contact linked to nobody is never anyone's."""
        with self._lock:
            rows = self._db.execute(
                "SELECT value, person_id FROM contacts WHERE kind='email' AND person_id IS NOT NULL").fetchall()
        return sorted({str(r["value"]).strip().lower() for r in rows
                       if "@" in str(r["value"]) and self._resolve_person(r["person_id"]) == person_id})

    def person_keys(self, raw_key: str) -> List[str]:
        """All keys that belong to the same person as ``raw_key`` (itself included)."""
        key = task_key(raw_key)
        if not key:
            return []
        with self._lock:
            pid = self._db.execute("SELECT person_id FROM people WHERE key=?", (key,)).fetchone()
            if not pid:
                pid = self._db.execute(
                    "SELECT person_id FROM task_participants WHERE key=? AND person_id<>''", (key,)
                ).fetchone()
            if not pid:
                return [key]
            rows = self._db.execute(
                "SELECT key FROM people WHERE person_id=? UNION SELECT key FROM task_participants WHERE person_id=?",
                (pid["person_id"], pid["person_id"]),
            ).fetchall()
        keys = [r["key"] for r in rows]
        return keys if key in keys else [key] + keys

    def add_participant(self, task_id: int, who: Any, display: str = "") -> None:
        """Attach a person to a task. ``who`` is a Person, or a bare email/phone/name."""
        if isinstance(who, Person):
            person = who
        else:
            person = Person(person_id="", display=display or str(who), keys=[task_key(str(who))])
            # A bare key may already be known as part of a contact.
            with self._lock:
                r = self._db.execute("SELECT person_id, display FROM people WHERE key=?", (person.keys[0],)).fetchone()
            if r:
                person = Person(person_id=r["person_id"], display=display or r["display"] or str(who),
                                keys=self.person_keys(person.keys[0]))
        self.remember_person(person)
        # instr(a,b) is sqlite-only; Postgres's strpos(a,b) has the same
        # "0 means not found" semantics, so only the function name changes.
        no_at_fn = "strpos" if self._is_pg else "instr"
        with self._lock:
            for k in person.keys:
                if not k:
                    continue
                self._db.execute(
                    "INSERT INTO task_participants(task_id,key,display,person_id) VALUES(?,?,?,?) "
                    "ON CONFLICT(task_id,key) DO UPDATE SET "
                    f"display=CASE WHEN excluded.display<>'' AND {no_at_fn}(excluded.display,'@')=0 THEN excluded.display ELSE task_participants.display END, "
                    "person_id=CASE WHEN excluded.person_id<>'' THEN excluded.person_id ELSE task_participants.person_id END",
                    (task_id, k, person.display or k, person.person_id),
                )
            self._db.commit()
        self.reindex_task(task_id)

    def get_task(self, task_id: int) -> Optional[Task]:
        with self._lock:
            t = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not t:
                return None
            # sqlite orders by its implicit rowid (insertion order); Postgres
            # has no equivalent, so task_participants carries an explicit
            # `seq` serial column in SCHEMA_PG for the same ordering.
            order_col = "seq" if self._is_pg else "rowid"
            ps = self._db.execute(
                f"SELECT key, display, person_id FROM task_participants WHERE task_id=? ORDER BY {order_col}",
                (task_id,),
            ).fetchall()
        # One entry per person: keys sharing a person_id are grouped.
        people: Dict[str, Dict[str, Any]] = {}
        for p in ps:
            gid = p["person_id"] or f"key:{p['key']}"
            entry = people.setdefault(gid, {"key": p["key"], "display": p["display"], "person_id": p["person_id"], "keys": []})
            entry["keys"].append(p["key"])
            if p["display"] and "@" not in p["display"] and not any(ch.isdigit() for ch in p["display"]):
                entry["display"] = p["display"]
        return Task.from_row(t, list(people.values()))

    def reindex_task(self, task_id: int) -> None:
        """Rebuild the search document for one task from everything on it."""
        with self._lock:
            t = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not t:
                self._db.execute("DELETE FROM task_fts WHERE task_id=?", (task_id,))
                self._db.commit()
                return
            ps = self._db.execute("SELECT key, display FROM task_participants WHERE task_id=?", (task_id,)).fetchall()
            ev = self._db.execute("SELECT kind, text, created_at FROM task_events WHERE task_id=? ORDER BY id", (task_id,)).fetchall()
            rq = self._db.execute("SELECT summary, prompt, state, status_json, raw_output FROM requests WHERE task_id=? ORDER BY id", (task_id,)).fetchall()
            people = " ".join(f"{p['display']} {p['key']}" for p in ps)
            events = " ".join(f"{e['kind']}: {e['text']}" for e in ev)
            reqs: List[str] = []
            for r in rq:
                res = ""
                if r["status_json"]:
                    try:
                        st = json.loads(r["status_json"]); res = str(st.get("summary") or st.get("error") or "")
                    except Exception:
                        res = ""
                reqs.append(f"{r['state']}: {r['summary']} | {r['prompt']} | {res}")
            requests_text = " ".join(reqs)
            dates: List[str] = []
            for txt, when in [(t["title"], t["created_at"]), (t["summary"], t["updated_at"])] + \
                             [(e["text"], e["created_at"]) for e in ev] + [(r["prompt"], t["created_at"]) for r in rq]:
                for d in extract_dates(txt or "", when):
                    if d not in dates:
                        dates.append(d)
            self._db.execute("DELETE FROM task_fts WHERE task_id=?", (task_id,))
            self._db.execute(
                "INSERT INTO task_fts(task_id,title,summary,people,events,requests,dates) VALUES(?,?,?,?,?,?,?)",
                (task_id, t["title"] or "", t["summary"] or "", people, events, requests_text, " ".join(dates)),
            )
            self._db.commit()

    def reindex_all(self) -> int:
        with self._lock:
            ids = [int(r["id"]) for r in self._db.execute("SELECT id FROM tasks").fetchall()]
        for tid in ids:
            self.reindex_task(tid)
        return len(ids)

    def fill_display_titles(self, rows: List[Dict[str, Any]]) -> None:
        """Give each task row its clean short title (display_title), working it out once from the
        title and summary and keeping it, so a list never recomputes it. The row's `title` is replaced
        by it: the raw first message stays in the ledger."""
        from . import cleantext
        todo = []
        for row in rows:
            if not row:
                continue
            shown = str(row.get("display_title") or "")
            if not shown:
                shown = cleantext.clean_title(row.get("title"), row.get("summary")) or "Task"
                todo.append((shown, int(row["id"])))
            row["title"] = shown
        if todo:
            with self._lock:
                for shown, tid in todo:
                    self._db.execute("UPDATE tasks SET display_title=? WHERE id=? AND COALESCE(display_title,'')=''", (shown, tid))
                self._db.commit()

    def title_by(self, task_id: int) -> str:
        """Who named a session: "" (derived from its first message), "model" (the neutral generated title)
        or "owner" (renamed by hand)."""
        with self._lock:
            row = self._db.execute("SELECT title_by FROM tasks WHERE id=?", (int(task_id),)).fetchone()
        return str((row["title_by"] if row else "") or "")

    def set_display_title(self, task_id: int, title: str, by: str) -> bool:
        """Store a session's name once. A hand-set name ("owner") is never overwritten; a generated one
        ("model") is written only while the session has none, so it is never recomputed."""
        from . import cleantext
        title = cleantext.mask_secrets(" ".join(str(title or "").split()))
        if not title:
            return False
        with self._lock:
            row = self._db.execute("SELECT title_by FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if not row:
                return False
            current = str(row["title_by"] or "")
            if by != "owner" and current:
                return False   # a name the owner set, or one already generated, is kept
            self._db.execute("UPDATE tasks SET display_title=?, title_by=? WHERE id=?", (title, by, int(task_id)))
            self._db.commit()
        return True

    def set_task_summary(self, task_id: int, summary: str) -> None:
        """The router's own plain-language description of where the task stands."""
        summary = _cut_words(_task_text(summary), 400)
        if not summary:
            return
        with self._lock:
            self._db.execute("UPDATE tasks SET summary=? WHERE id=?", (summary, task_id))
            self._db.commit()
        self.reindex_task(task_id)

    def set_task_title(self, task_id: int, title: str) -> None:
        """Rename a task (the reply writer named it after it was created from the message)."""
        title = _cut_words(_task_text(title), 160)
        if not title:
            return
        with self._lock:
            self._db.execute("UPDATE tasks SET title=? WHERE id=?", (title, task_id))
            self._db.commit()
        self.reindex_task(task_id)

    def _move_task_locked(self, task_id: int, state: str, now: float, **how: Any) -> bool:
        """Write a task's new state. The one place that does (gate/task.py `moved` decides it); under the lock."""
        row = self._db.execute("SELECT id, state, meta_json FROM tasks WHERE id=?", (int(task_id),)).fetchone()
        cols = taskmod.moved(row, state, now=now, **how) if row else None
        if not cols:
            return False
        self._db.execute("UPDATE tasks SET state=?, meta_json=? WHERE id=?",
                         (cols["state"], cols["meta_json"], int(task_id)))
        return True

    def set_task_state(self, task_id: int, state: str, *, by: str = "", why: str = "", touch: bool = True) -> bool:
        """Move a task to a state. ``touch=False`` keeps its place in time. True when its state changed."""
        now = time.time()
        with self._lock:
            changed = self._move_task_locked(task_id, state, now, by=by, why=why)
            if touch:
                self._db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now, task_id))
            self._db.commit()
        self.reindex_task(task_id)
        self.notify_change("task", int(task_id))
        return changed

    def set_task_meta(self, task_id: int, **changes: Any) -> Task:
        """Set metadata on a task (task.FIELDS; None takes a field off). ValueError when a value is not one."""
        got = taskmod.clean(changes, task_id)
        task = self.get_task(task_id)
        if task is None:
            raise ValueError("no such task")
        parent = got.get("parent_id")
        if parent:
            if self.get_task(parent) is None:
                raise ValueError("no such parent task")
            if taskmod.parent_loops(self, task_id, parent):
                raise ValueError("a task cannot be under its own subtask")
        with self._lock:
            row = self._db.execute("SELECT meta_json FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            meta = taskmod.merged(taskmod.parse_meta(row["meta_json"]), got)
            self._db.execute("UPDATE tasks SET meta_json=? WHERE id=?",
                             (json.dumps(meta, sort_keys=True), int(task_id)))
            self._db.commit()
        self.notify_change("task", int(task_id))
        self.notify_change("task_meta", int(task_id))   # its to-do entry is drawn again (gate/todos.py)
        return self.get_task(task_id)  # type: ignore[return-value]

    def set_task_progress(self, task_id: int, note: Optional[Dict[str, Any]]) -> Optional[Task]:
        """Keep a task's progress note (gate/taskprogress.py: what is done, what is left). None takes it off."""
        with self._lock:
            row = self._db.execute("SELECT meta_json FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if row is None:
                return None
            meta = taskmod.merged(taskmod.parse_meta(row["meta_json"]), {taskmod.PROGRESS: note or None})
            self._db.execute("UPDATE tasks SET meta_json=? WHERE id=?",
                             (json.dumps(meta, sort_keys=True), int(task_id)))
            self._db.commit()
        self.notify_change("task", int(task_id))
        return self.get_task(task_id)

    def set_task_graph(self, task_id: int, mark: Optional[Dict[str, Any]]) -> None:
        """Keep where a task's card is in the graph memory (gate/taskgraph.py). It changes nothing a reader of the
        task sees, so no listener is told."""
        with self._lock:
            row = self._db.execute("SELECT meta_json FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if row is None:
                return
            meta = taskmod.merged(taskmod.parse_meta(row["meta_json"]), {taskmod.GRAPH: mark or None})
            self._db.execute("UPDATE tasks SET meta_json=? WHERE id=?",
                             (json.dumps(meta, sort_keys=True), int(task_id)))
            self._db.commit()

    def tasks_for_person(self, raw_key: str, *, open_only: bool = True, limit: int = 8) -> List[Dict[str, Any]]:
        """Tasks this person is a participant of, most recently touched first."""
        keys = self.person_keys(raw_key)
        if not keys:
            return []
        cond = f"AND t.state IN {OPEN_STATES_SQL}" if open_only else ""
        marks = ",".join("?" * len(keys))
        with self._lock:
            rows = self._db.execute(
                f"SELECT DISTINCT t.id, t.updated_at FROM tasks t JOIN task_participants p ON p.task_id=t.id "
                f"WHERE p.key IN ({marks}) {cond} ORDER BY t.updated_at DESC LIMIT ?", (*keys, limit),
            ).fetchall()
        return [self.get_task(int(r["id"])) for r in rows]  # type: ignore[misc]

    def set_task_waiting_on(self, task_id: int, waiting_on: str) -> None:
        """Persist the event judgment's waiting party separately from prose."""
        with self._lock:
            self._db.execute("UPDATE tasks SET waiting_on=? WHERE id=?", (waiting_on, task_id))
            self._db.commit()

    def ledger_index(self, *, is_approver: bool, person: str = "", chat_id: str = "",
                     thread_ids: Optional[List[int]] = None, now: Optional[float] = None,
                     home_chat: str = "") -> Dict[str, Any]:
        """Read metadata only, through the live/activity index. Never fetch event bodies.
        ``home_chat`` (a group): only tasks that started in that chat, nothing else."""
        from .ledger import index_entry
        cutoff = (time.time() if now is None else now) - 14 * 86400
        where = f"t.state IN {OPEN_STATES_SQL}"
        args: List[Any] = []
        if home_chat:
            where += f" AND {_HOME_CHAT_SQL}=?"
            args.append(home_chat)
        elif not is_approver:
            keys = self.person_keys(person) if person else []
            access = ["EXISTS (SELECT 1 FROM task_events e WHERE e.task_id=t.id AND e.chat_id=?)"]
            args.append(chat_id)
            if keys:
                access.append("EXISTS (SELECT 1 FROM task_participants p WHERE p.task_id=t.id "
                              f"AND p.key IN ({','.join('?' for _ in keys)}))")
                args.extend(keys)
            if thread_ids:
                access.append(f"t.id IN ({','.join('?' for _ in thread_ids)})")
                args.extend(thread_ids)
            where += " AND (" + " OR ".join(access) + ")"
        with self._lock:
            dropped = self._db.execute(f"SELECT COUNT(*) AS n FROM tasks t WHERE {where} AND t.updated_at<?",
                                       (*args, cutoff)).fetchone()["n"]
            rows = self._db.execute(
                "SELECT t.id,t.title,t.state,t.updated_at,t.waiting_on,"
                "(SELECT r.scopes_json FROM requests r WHERE r.task_id=t.id ORDER BY r.id DESC LIMIT 1) AS scopes_json "
                f"FROM tasks t WHERE {where} AND t.updated_at>=? ORDER BY t.updated_at DESC,t.id DESC",
                (*args, cutoff)).fetchall()
        return {"tasks": [index_entry(dict(r)) for r in rows], "dropped": int(dropped)}

    def open_tasks(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT id FROM tasks WHERE state IN {OPEN_STATES_SQL} "
                "ORDER BY updated_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [self.get_task(int(r["id"])) for r in rows]  # type: ignore[misc]

    def recent_tasks(self, limit: int = 12) -> List[Dict[str, Any]]:
        """Live tasks plus recently finished ones, most recently touched first."""
        cutoff = time.time() - TASK_MEMORY_AGE
        with self._lock:
            rows = self._db.execute(
                f"SELECT id FROM tasks WHERE (state IN {OPEN_STATES_SQL} OR updated_at>?) "
                "AND state<>'closed' ORDER BY updated_at DESC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
        return [self.get_task(int(r["id"])) for r in rows]  # type: ignore[misc]

    def tasks_started_from(self, mode: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Tasks started on `mode` (e.g. "console"), most recently touched first."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT tasks.id FROM tasks WHERE tasks.state<>'closed' AND {TASK_STARTED_FROM_SQL} "
                "ORDER BY tasks.updated_at DESC LIMIT ?",
                (mode, limit),
            ).fetchall()
        return [self.get_task(int(r["id"])) for r in rows]  # type: ignore[misc]

    def query_tasks(self, *, text: str = "", participant: str = "", states: Optional[List[str]] = None,
                    touched_within_days: Optional[float] = None, created_within_days: Optional[float] = None,
                    has_participants: Optional[bool] = None, chat_id: str = "", ids: Optional[List[int]] = None,
                    date_from: Optional[str] = None, date_to: Optional[str] = None,
                    any_of: Optional[List[Dict[str, Any]]] = None, limit: int = 10) -> Dict[str, Any]:
        """Filter tasks by any combination of criteria and rank the matches.

        text: full-text search (stemmed, prefix-matched) over EVERYTHING on a task:
              title, summary, participants, every event, every request's summary,
              prompt and result. Supports quoted phrases and OR.
        participant: a person by email, phone or name; expands to all their contacts.
        states: e.g. ["open", TASK_WAITING_OWNER]; "live" means all non-finished states.
        touched_within_days / created_within_days: recency windows.
        has_participants: True = tasks about someone; False = tasks with nobody.
        chat_id: tasks this conversation has logged events on.
        date_from / date_to: ISO dates; matches tasks that mention a calendar date
              in that range anywhere (meeting dates, deadlines).
        any_of: a list of sub-filters (same fields); a task matches if it matches ANY.
        Returns {"tasks": [...], "total": n} where total counts all matches before limit."""
        if any_of:
            seen: Dict[int, Dict[str, Any]] = {}
            total = 0
            for sub in any_of:
                r = self.query_tasks(**{k: v for k, v in sub.items() if k not in ("any_of", "limit")}, limit=50)
                for t in r["tasks"]:
                    seen.setdefault(int(t["id"]), t)
            ordered = sorted(seen.values(), key=lambda t: (0 if t["state"] in OPEN_STATES else 1, -t["updated_at"]))
            return {"tasks": ordered[:max(1, min(int(limit), 50))], "total": len(ordered)}

        where: List[str] = []
        args: List[Any] = []
        now = time.time()
        if states:
            expanded: List[str] = []
            for st in states:
                expanded += list(OPEN_STATES) if st == "live" else [st]
            where.append(f"t.state IN ({','.join('?' * len(expanded))})"); args += expanded
        else:
            where.append("t.state<>'closed'")
        if touched_within_days is not None:
            where.append("t.updated_at>=?"); args.append(now - float(touched_within_days) * 86400)
        if created_within_days is not None:
            where.append("t.created_at>=?"); args.append(now - float(created_within_days) * 86400)
        if has_participants is True:
            where.append("EXISTS (SELECT 1 FROM task_participants p WHERE p.task_id=t.id)")
        elif has_participants is False:
            where.append("NOT EXISTS (SELECT 1 FROM task_participants p WHERE p.task_id=t.id)")
        if participant:
            keys = self.person_keys(participant)
            if keys:
                where.append(f"EXISTS (SELECT 1 FROM task_participants p WHERE p.task_id=t.id AND "
                             f"(p.key IN ({','.join('?' * len(keys))}) OR lower(p.display)=?))")
                args += keys + [participant.strip().lower()]
            else:
                where.append("0")
        if chat_id:
            where.append("EXISTS (SELECT 1 FROM task_events e WHERE e.task_id=t.id AND e.chat_id=?)"); args.append(chat_id)
        if ids:
            where.append(f"t.id IN ({','.join('?' * len(ids))})"); args += [int(i) for i in ids]
        if date_from or date_to:
            # the dates column holds space-separated ISO dates; a task matches if
            # any date falls in range. sqlite splits the string via a json_each
            # hack; Postgres has a direct equivalent in regexp_split_to_table.
            lo, hi = (date_from or "0000-01-01"), (date_to or "9999-12-31")
            if self._is_pg:
                where.append("EXISTS (SELECT 1 FROM task_fts f WHERE f.task_id=t.id AND f.dates<>'' AND EXISTS ("
                             "SELECT 1 FROM regexp_split_to_table(f.dates, ' ') AS d(value) "
                             "WHERE d.value BETWEEN ? AND ?))")
            else:
                where.append("EXISTS (SELECT 1 FROM task_fts f WHERE f.task_id=t.id AND f.dates<>'' AND EXISTS ("
                             "SELECT 1 FROM json_each('[\"' || replace(f.dates,' ','\",\"') || '\"]') d "
                             "WHERE d.value BETWEEN ? AND ?))")
            args += [lo, hi]
        fts_join, rank_col = "", "0 AS rank"
        # rank_col's own placeholder (Postgres only) must come FIRST in the
        # rows query's param list, since it sits in the SELECT clause before
        # WHERE -- it is never used by the COUNT query, which has no rank_col.
        rank_args: List[Any] = []
        if (text or "").strip():
            fts_join = "JOIN task_fts f ON f.task_id=t.id"
            if self._is_pg:
                tsq = _pg_tsquery(text)
                if tsq:
                    where.append("f.doc @@ to_tsquery('english', ?)")
                    args.append(tsq)
                    # Rank is negated so the existing "ORDER BY rank" (ascending = best
                    # first, bm25's convention) still puts the best match first under
                    # ts_rank_cd, where higher is better.
                    rank_col = "-ts_rank_cd(f.doc, to_tsquery('english', ?)) AS rank"
                    rank_args.append(tsq)
                else:
                    where.append("1=0")
            else:
                where.append("task_fts MATCH ?")
                args.append(_fts_query(text))
                rank_col = "bm25(task_fts, 0.0, 10.0, 6.0, 4.0, 2.0, 2.0, 1.0) AS rank"
        sql_where = " AND ".join(where) if where else "1"
        with self._lock:
            total = self._db.execute(f"SELECT COUNT(*) AS n FROM tasks t {fts_join} WHERE {sql_where}", args).fetchone()["n"]
            rows = self._db.execute(
                f"SELECT t.id, t.updated_at, t.state, {rank_col} FROM tasks t {fts_join} WHERE {sql_where} "
                f"ORDER BY rank, CASE WHEN t.state IN {OPEN_STATES_SQL} THEN 0 ELSE 1 END, t.updated_at DESC LIMIT ?",
                (*rank_args, *args, max(1, min(int(limit), 50))),
            ).fetchall()
        return {"tasks": [self.task_with_events(int(r["id"]), limit=6) for r in rows], "total": int(total)}

    def render_tasks(self, tasks: List[Dict[str, Any]], now: Optional[float] = None) -> str:
        now = now or time.time()
        blocks: List[str] = []
        for t in tasks:
            if not t:
                continue
            lines = [self._task_head(t)]
            for e in t.get("events") or []:
                rid = f" (#{e['request_id']})" if e.get("request_id") else ""
                lines.append(f"  - {_age(now - e['created_at'])} {e['kind']}{rid}: {e['text']}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def task_for(self, raw_key: str, display: str, title: str = "") -> Dict[str, Any]:
        """Compatibility: the most recent open task this person is on, or a new one."""
        found = self.tasks_for_person(raw_key, open_only=True, limit=1)
        if found:
            return found[0]
        return self.create_task(title or f"Thread with {display or raw_key}", [(raw_key, display or raw_key)])

    def is_participant(self, task_id: int, raw_key: str) -> bool:
        keys = self.person_keys(raw_key)
        if not keys:
            return False
        marks = ",".join("?" * len(keys))
        with self._lock:
            r = self._db.execute(
                f"SELECT 1 FROM task_participants WHERE task_id=? AND key IN ({marks}) LIMIT 1", (task_id, *keys)
            ).fetchone()
        return bool(r)

    # ---- saved texts (gate/savedtexts.py): exact wording, never clipped or reformatted ----

    def _saved_row(self, r: Any) -> Dict[str, Any]:
        graph_at = r["graph_at"] if "graph_at" in r.keys() else None
        return {"id": int(r["id"]), "title": r["title"], "text": r["text"],
                "created_at": float(r["created_at"]), "updated_at": float(r["updated_at"]),
                "retired_at": None if r["retired_at"] is None else float(r["retired_at"]),
                "graph_at": None if graph_at is None else float(graph_at)}

    def save_text(self, title: str, text: str, now: Optional[float] = None) -> Dict[str, Any]:
        """Keep `text` exactly as given under `title`. The same title (spacing and case aside) already
        holding other text retires that row and starts a new one, so the old wording is never lost;
        the same title with the same text changes nothing. Returns the live row, plus `replaced_id`
        (the row retired, or None) and `unchanged`."""
        title = " ".join(str(title or "").split())
        text = str(text if text is not None else "")
        if not title:
            raise ValueError("a kept text needs a title")
        if not text.strip():
            raise ValueError("a kept text needs words")
        now = time.time() if now is None else float(now)
        key = _saved_title_key(title)
        with self._lock:
            try:
                live = [r for r in self._db.execute(
                    "SELECT * FROM saved_texts WHERE retired_at IS NULL ORDER BY id").fetchall()
                    if _saved_title_key(r["title"]) == key]
                for r in live:
                    if r["text"] == text:
                        self._db.commit()
                        out = self._saved_row(r)
                        out.update(replaced_id=None, unchanged=True)
                        return out
                for r in live:
                    self._db.execute("UPDATE saved_texts SET retired_at=? WHERE id=?", (now, int(r["id"])))
                cur = self._db.execute(
                    "INSERT INTO saved_texts(title,text,created_at,updated_at,retired_at) VALUES(?,?,?,?,NULL)",
                    (title, text, now, now))
                new_id = int(cur.lastrowid)
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return {"id": new_id, "title": title, "text": text, "created_at": now, "updated_at": now,
                "retired_at": None, "graph_at": None, "replaced_id": int(live[-1]["id"]) if live else None,
                "unchanged": False}

    def list_texts(self, include_retired: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM saved_texts" + ("" if include_retired else " WHERE retired_at IS NULL")
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY updated_at DESC, id DESC").fetchall()
        return [self._saved_row(r) for r in rows]

    def get_text(self, text_id: int) -> Optional[Dict[str, Any]]:
        """One saved text by id, retired ones included (so an old wording can still be read)."""
        with self._lock:
            r = self._db.execute("SELECT * FROM saved_texts WHERE id=?", (int(text_id),)).fetchone()
        return self._saved_row(r) if r else None

    def search_texts(self, query: str, limit: int = 10, strict: bool = False) -> List[Dict[str, Any]]:
        """Live saved texts whose title or text holds the query's words (case-insensitive), title
        matches first, then the most words matched, then the newest. `strict` is for a whole
        message used as the query: a text must match in its title, or in its body on two words."""
        words = _saved_words(query)
        if not words:
            return []
        scored = []
        for row in self.list_texts():
            title, body = row["title"].lower(), row["text"].lower()
            in_title = sum(1 for w in words if w in title)
            in_body = sum(1 for w in words if w in body)
            if in_title == 0 and in_body == 0:
                continue
            if strict and in_title == 0 and in_body < 2:
                continue
            scored.append((-in_title, -(in_title + in_body), -row["updated_at"], -row["id"], row))
        scored.sort(key=lambda t: t[:4])
        return [t[4] for t in scored[:max(1, int(limit))]]

    def retire_text(self, text_id: int, now: Optional[float] = None) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE saved_texts SET retired_at=? WHERE id=? AND retired_at IS NULL",
                                   (time.time() if now is None else float(now), int(text_id)))
            self._db.commit()
            return (cur.rowcount or 0) > 0

    # ---- a saved text shared with a role (gate/savedtexts.py): the owner's yes on a card, every change audited ----

    def _share_audit(self, action: str, text_id: int, role: str, by: str, now: float,
                     undoes: Optional[int] = None) -> int:
        cur = self._db.execute(
            "INSERT INTO saved_text_share_audit(changed_at,asked_by,action,text_id,role,undoes) VALUES(?,?,?,?,?,?)",
            (now, str(by or ""), action, int(text_id), role, undoes))
        return int(cur.lastrowid)

    def _set_share_locked(self, text_id: int, role: str, on: bool, by: str, now: float) -> bool:
        have = self._db.execute("SELECT 1 FROM saved_text_shares WHERE text_id=? AND role=?",
                                (int(text_id), role)).fetchone() is not None
        if on and not have:
            self._db.execute("INSERT INTO saved_text_shares(text_id,role,shared_at,asked_by) VALUES(?,?,?,?)",
                             (int(text_id), role, now, str(by or "")))
        elif not on and have:
            self._db.execute("DELETE FROM saved_text_shares WHERE text_id=? AND role=?", (int(text_id), role))
        return on != have

    def share_text(self, text_id: int, role: str, *, share: bool = True, by: str = "",
                   now: Optional[float] = None) -> Dict[str, Any]:
        """Let `role` use one live saved text (share=False takes it back). The role must exist; a retired text is
        refused (it is shared with nobody). Returns {"changed", "audit"}: no change writes no audit row."""
        role = " ".join(str(role or "").split()).lower()
        now = time.time() if now is None else float(now)
        if not role:
            raise ValueError("a role is required")
        if role not in {r["name"] for r in self.roles()}:
            raise ValueError(f"no role named {role!r}")
        with self._lock:
            try:
                row = self._db.execute("SELECT retired_at FROM saved_texts WHERE id=?", (int(text_id),)).fetchone()
                if row is None:
                    raise ValueError(f"no kept text t-{int(text_id)}")
                if share and row["retired_at"] is not None:
                    raise ValueError("that text was replaced by a newer wording; a retired text is shared with nobody")
                changed = self._set_share_locked(int(text_id), role, bool(share), by, now)
                aid = self._share_audit("share" if share else "take back", int(text_id), role, by, now) \
                    if changed else None
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return {"changed": changed, "audit": aid}

    def text_shares(self) -> Dict[int, List[str]]:
        """Live saved text id -> the roles it is shared with. A retired text is in no entry."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.text_id, s.role FROM saved_text_shares s JOIN saved_texts t ON t.id = s.text_id "
                "WHERE t.retired_at IS NULL ORDER BY s.text_id, s.role").fetchall()
        out: Dict[int, List[str]] = {}
        for r in rows:
            out.setdefault(int(r["text_id"]), []).append(r["role"])
        return out

    def text_share_roles(self, text_id: int) -> List[str]:
        """The roles one live kept text is shared with now; [] for a retired or unknown one (brainaccess.text_readable)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.role FROM saved_text_shares s JOIN saved_texts t ON t.id = s.text_id "
                "WHERE s.text_id=? AND t.retired_at IS NULL ORDER BY s.role", (int(text_id),)).fetchall()
        return [r["role"] for r in rows]

    def text_share_rows(self, text_id: int) -> List[Dict[str, Any]]:
        """One live kept text's shares: role, when and who asked (the owner's view of the episode)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.role, s.shared_at, s.asked_by FROM saved_text_shares s JOIN saved_texts t ON t.id = s.text_id "
                "WHERE s.text_id=? AND t.retired_at IS NULL ORDER BY s.shared_at, s.role", (int(text_id),)).fetchall()
        return [{"role": r["role"], "shared_at": float(r["shared_at"]), "asked_by": r["asked_by"]} for r in rows]

    def texts_not_in_graph(self) -> List[Dict[str, Any]]:
        """The live kept texts the memory graph has not accepted yet, oldest first (savedtexts.graph_sync)."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM saved_texts WHERE retired_at IS NULL AND graph_at IS NULL "
                                    "ORDER BY created_at, id").fetchall()
        return [self._saved_row(r) for r in rows]

    def mark_learned(self, mark: Dict[str, Any]) -> None:
        """A writer's "written to memory" mark, set once the graph has learned the item (graphmem.accepted):
        a kept text ({"kind": "text", "id": n}) or a meeting note ({"kind": "note", "id": note id})."""
        kind = str((mark or {}).get("kind") or "")
        if kind == "text":
            self.mark_text_in_graph(int(mark["id"]))
        elif kind == "note":
            with self._lock:
                self._db.execute("UPDATE meeting_notes SET graph_at=? WHERE note_id=?", (time.time(), str(mark["id"])))
                self._db.commit()

    def mark_text_in_graph(self, text_id: int, now: Optional[float] = None) -> None:
        with self._lock:
            self._db.execute("UPDATE saved_texts SET graph_at=? WHERE id=?",
                             (time.time() if now is None else float(now), int(text_id)))
            self._db.commit()

    def texts_shared_with(self, roles: List[str]) -> List[Dict[str, Any]]:
        """The live saved texts shared with any of these roles, newest first."""
        wanted = {" ".join(str(r or "").split()).lower() for r in roles or []} - {""}
        if not wanted:
            return []
        shares = self.text_shares()
        return [row for row in self.list_texts() if wanted & set(shares.get(row["id"]) or [])]

    def text_share_history(self, text_id: Optional[int] = None, limit: int = 100) -> List[Dict[str, Any]]:
        """Every share and take-back, newest first (one text's when text_id is given)."""
        sql = "SELECT * FROM saved_text_share_audit"
        args: tuple = ()
        if text_id is not None:
            sql += " WHERE text_id=?"
            args = (int(text_id),)
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY id DESC LIMIT ?", args + (max(1, int(limit)),)).fetchall()
        return [{"id": int(r["id"]), "at": float(r["changed_at"]), "by": r["asked_by"], "action": r["action"],
                 "text_id": int(r["text_id"]), "role": r["role"], "undoes": r["undoes"], "undone_by": r["undone_by"]}
                for r in rows]

    def undo_text_share(self, audit_id: int, by: str = "", now: Optional[float] = None) -> Dict[str, Any]:
        """Put back what one share or take-back changed. Refused when already undone, when it is itself an undo,
        or when the share changed again since (undo the later change first)."""
        now = time.time() if now is None else float(now)
        with self._lock:
            try:
                r = self._db.execute("SELECT * FROM saved_text_share_audit WHERE id=?", (int(audit_id),)).fetchone()
                if r is None or r["action"] not in ("share", "take back"):
                    raise ValueError("no such change")
                if r["undone_by"] is not None:
                    raise ValueError("already undone")
                text_id, role = int(r["text_id"]), r["role"]
                later = self._db.execute(
                    "SELECT 1 FROM saved_text_share_audit WHERE text_id=? AND role=? AND id>? AND undone_by IS NULL "
                    "AND action IN ('share','take back')", (text_id, role, int(audit_id))).fetchone()
                if later is not None:
                    raise ValueError("changed again since; undo the later change first")
                back_on = r["action"] == "take back"
                if back_on:
                    live = self._db.execute("SELECT retired_at FROM saved_texts WHERE id=?", (text_id,)).fetchone()
                    if live is None or live["retired_at"] is not None:
                        raise ValueError("that text was replaced by a newer wording; a retired text is shared with nobody")
                self._set_share_locked(text_id, role, back_on, by, now)
                aid = self._share_audit("undo", text_id, role, by, now, undoes=int(audit_id))
                self._db.execute("UPDATE saved_text_share_audit SET undone_by=? WHERE id=?", (aid, int(audit_id)))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return {"audit": aid, "shared": back_on}

    def add_followup(self, *, task_id: int, request_id: int, chat_id: str,
                     requester: str, scopes: List[str], due_at: float, note: str) -> Tuple[Optional[int], List[Dict[str, Any]]]:
        """Keep the three pending slots under one lock across processes."""
        with self._lock:
            if self._is_pg:
                self._db.execute("SELECT id FROM tasks WHERE id=? FOR UPDATE", (task_id,)).fetchone()
            else:
                self._db.execute("BEGIN IMMEDIATE")
            pending = [dict(r) for r in self._db.execute(
                "SELECT * FROM followups WHERE task_id=? AND status='pending' AND COALESCE(kind,'')='' "
                "ORDER BY due_at, id", (task_id,)).fetchall()]
            if len(pending) >= 3:
                # Release the task lock before returning a full queue.
                self._db.commit()
                return None, pending
            cur = self._db.execute(
                "INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,note,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,'pending',?)",
                (task_id, request_id, chat_id, requester, json.dumps(scopes), due_at, note, time.time()))
            self._db.commit()
            fid = cur.lastrowid
        self.notify_change("task", int(task_id))
        self.notify_change("followup", int(fid))
        return fid, pending

    def arm_auto_followup(self, *, kind: str, request_id: int, task_id: int, chat_id: str,
                          requester: str, due_at: float, note: str) -> Tuple[Optional[int], bool]:
        """One pending follow-up per request per kind, set by the gate itself. Returns
        (id, created); a second arm for the same request and kind returns the first."""
        with self._lock:
            if self._is_pg:
                self._db.execute("SELECT id FROM requests WHERE id=? FOR UPDATE", (request_id,)).fetchone()
            else:
                self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT id FROM followups WHERE request_id=? AND kind=? AND status='pending' ORDER BY id LIMIT 1",
                (request_id, kind)).fetchone()
            if row:
                self._db.commit()
                return int(row["id"]), False
            cur = self._db.execute(
                "INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,note,status,created_at,kind) "
                "VALUES(?,?,?,?,'[]',?,?,'pending',?,?)",
                (task_id, request_id, chat_id, requester, due_at, note, time.time(), kind))
            self._db.commit()
            fid = cur.lastrowid
        self.notify_change("task", int(task_id))
        self.notify_change("followup", int(fid))
        return fid, True

    def cancel_auto_followups(self, request_id: int, kinds: Optional[List[str]] = None) -> int:
        """Retire the gate's own pending follow-ups for a request that no longer needs them."""
        kinds = kinds or ["remind", "checkback"]
        marks = ",".join("?" for _ in kinds)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE followups SET status='cancelled' WHERE request_id=? AND status='pending' AND kind IN ({marks})",
                (request_id, *kinds))
            self._db.commit()
            n = cur.rowcount or 0
        if n:
            self.notify_change("request", int(request_id))
            self.notify_change("followup", 0)
        return n

    def count_auto_followups(self, request_id: int, kind: str) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM followups WHERE request_id=? AND kind=?", (request_id, kind)).fetchone()
        return int(row["n"] if row else 0)

    def pending_followups(self, task_id: Optional[int] = None) -> List[Dict[str, Any]]:
        where = " AND task_id=?" if task_id is not None else ""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM followups WHERE status='pending'" + where + " ORDER BY due_at, id",
                (task_id,) if task_id is not None else ()).fetchall()
        return [dict(r) for r in rows]

    def due_followups(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM followups WHERE status='pending' AND due_at<=? ORDER BY due_at, id",
                (time.time() if now is None else now,)).fetchall()
        return [dict(r) for r in rows]

    def followup_runs(self, followups: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
        """The run each fired follow-up started, keyed by follow-up id: {"id", "state"}. A follow-up that
        fires starts a request on its own task whose summary is "Follow-up: <note>" (Manager._run_followup);
        the first such request made at its firing is its run. Read-only; for the console's follow-up status."""
        fired = sorted((f for f in followups if f.get("fired_at") and not f.get("kind")),
                       key=lambda f: (float(f["fired_at"]), int(f["id"])))
        if not fired:
            return {}
        tids = sorted({int(f["task_id"]) for f in fired})
        since = float(fired[0]["fired_at"]) - 5
        with self._lock:
            rows = [dict(r) for r in self._db.execute(
                "SELECT id,task_id,state,created_at FROM requests WHERE task_id IN (" + ",".join("?" * len(tids)) + ") "
                "AND created_at>=? AND summary LIKE ? ORDER BY id", (*tids, since, "Follow-up:%")).fetchall()]
        out: Dict[int, Dict[str, Any]] = {}
        used: set = set()
        for f in fired:
            at = float(f["fired_at"])
            for r in rows:
                if (int(r["id"]) not in used and int(r["task_id"]) == int(f["task_id"])
                        and at - 5 <= float(r["created_at"]) <= at + 600):
                    used.add(int(r["id"]))
                    out[int(f["id"])] = {"id": int(r["id"]), "state": str(r["state"] or "")}
                    break
        return out

    def followup_context(self, followups: List[Dict[str, Any]]) -> Dict[str, Dict[int, Any]]:
        """What the console shows beside each follow-up, read in three queries: its task's short name
        ("tasks": id -> display title, else title), the request that set it ("requests": id -> {sender_name,
        mode}), and for a cancelled one the note recorded on its task when it was cancelled ("cancel_notes":
        task id -> text). Read-only."""
        tids = sorted({int(f["task_id"]) for f in followups if f.get("task_id") is not None})
        rids = sorted({int(f["request_id"]) for f in followups if f.get("request_id") is not None})
        out: Dict[str, Dict[int, Any]] = {"tasks": {}, "requests": {}, "cancel_notes": {}}
        if not tids and not rids:
            return out
        with self._lock:
            if tids:
                marks = ",".join("?" * len(tids))
                from . import cleantext
                for r in self._db.execute(f"SELECT id,title,summary,display_title FROM tasks WHERE id IN ({marks})",
                                          tuple(tids)).fetchall():
                    out["tasks"][int(r["id"])] = str(r["display_title"] or cleantext.clean_title(r["title"], r["summary"]) or "")
                cancelled = sorted({int(f["task_id"]) for f in followups if f.get("status") == "cancelled"})
                if cancelled:
                    cm = ",".join("?" * len(cancelled))
                    for r in self._db.execute(
                            f"SELECT task_id,text FROM task_events WHERE task_id IN ({cm}) AND kind='note' "
                            "AND text LIKE ? ORDER BY id", (*cancelled, "Follow-up%cancelled%")).fetchall():
                        out["cancel_notes"][int(r["task_id"])] = str(r["text"] or "")
            if rids:
                marks = ",".join("?" * len(rids))
                for r in self._db.execute(f"SELECT id,sender_name,mode FROM requests WHERE id IN ({marks})", tuple(rids)).fetchall():
                    out["requests"][int(r["id"])] = {"sender_name": str(r["sender_name"] or ""), "mode": str(r["mode"] or "")}
        return out

    def get_followup(self, followup_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM followups WHERE id=?", (followup_id,)).fetchone()
        return dict(row) if row else None

    def mark_followup_fired(self, followup_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "UPDATE followups SET status='fired',fired_at=? WHERE id=? AND status='pending'",
                (time.time(), followup_id))
            self._db.commit()
            fired = cur.rowcount == 1
            row = self._db.execute("SELECT task_id FROM followups WHERE id=?", (followup_id,)).fetchone()
        if fired and row:
            self.notify_change("task", int(row["task_id"]))
            self.notify_change("followup", int(followup_id))
        return fired

    def cancel_followup(self, followup_id: int, task_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM followups WHERE id=? AND status='pending'", (followup_id,)).fetchone()
            if not row or (task_id is not None and row["task_id"] != task_id):
                return None
            cur = self._db.execute("UPDATE followups SET status='cancelled' WHERE id=? AND status='pending'", (followup_id,))
            self._db.commit()
            done = cur.rowcount == 1
        if done:
            self.notify_change("task", int(row["task_id"]))
            self.notify_change("followup", int(followup_id))
        return dict(row) if done else None

    def snooze_followup(self, followup_id: int, due_at: float) -> Optional[Dict[str, Any]]:
        """Move a pending follow-up to a new time. Only a still-pending row moves, so a
        timer the loop already claimed (status fired) is never pushed back after it ran."""
        with self._lock:
            cur = self._db.execute("UPDATE followups SET due_at=? WHERE id=? AND status='pending'",
                                   (float(due_at), followup_id))
            self._db.commit()
            if cur.rowcount != 1:
                return None
            row = self._db.execute("SELECT * FROM followups WHERE id=?", (followup_id,)).fetchone()
        self.notify_change("followup", int(followup_id))
        return dict(row) if row else None

    def reopen_followup(self, followup_id: int) -> bool:
        """A fired follow-up whose run a restart cut off is due again, unless an inbox event still holds it."""
        if int(followup_id) in self.active_timer_followup_ids():
            return False
        with self._lock:
            cur = self._db.execute("UPDATE followups SET status='pending' WHERE id=? AND status='fired' "
                                   "AND result=''", (int(followup_id),))
            self._db.commit()
        if cur.rowcount == 1:
            self.notify_change("followup", int(followup_id))
        return cur.rowcount == 1

    def finish_followup(self, followup_id: int, result: str, *, failed: bool = False) -> None:
        with self._lock:
            self._db.execute("UPDATE followups SET status=?,result=? WHERE id=? AND status='fired'",
                             ("failed" if failed else "fired", result, followup_id))
            self._db.commit()
        self.notify_change("followup", int(followup_id))

    def decision_events(self, chat_id: str, since: float, *, kinds: Tuple[str, ...] = ("approved", "rejected"),
                        limit: int = 60) -> List[Dict[str, Any]]:
        """The ledger lines one chat's decisions on asks wrote since `since` (a tap or a typed yes, no or answer),
        oldest first. For the conversation record (gate/convrecord.py)."""
        marks = ",".join("?" * len(kinds))
        with self._lock:
            rows = self._db.execute(
                f"SELECT id,task_id,kind,request_id,text,created_at FROM task_events WHERE chat_id=? AND created_at>=? "
                f"AND kind IN ({marks}) ORDER BY id DESC LIMIT ?", (chat_id, float(since), *kinds, int(limit))).fetchall()
        return [dict(r) for r in reversed(rows)]

    def task_event(self, task_id: int, kind: str, text: str, *, chat_id: str = "",
                   request_id: Optional[int] = None, state: Optional[str] = None,
                   title: Optional[str] = None, mode: str = "", by: str = "") -> int:
        """mode: on an inbound, the surface it came in on; the first one a task hears is kept as where it started.
        by: who moved its state ("owner" for his own word, "message" for what a message did to it); else the run
        named, or code."""
        # Whole, always. The ledger is the only record of what happened on a task, and a
        # cut here is permanent: no later reader can recover what was removed.
        text = (text or "").strip()
        now = time.time()
        if state:
            taskmod.check_state(state)      # before the line is written: a bad state writes nothing at all
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO task_events(task_id,kind,chat_id,request_id,text,created_at) VALUES(?,?,?,?,?,?)",
                (task_id, kind, chat_id, request_id, text, now),
            )
            event_id = int(cur.lastrowid)
            if kind == "inbound" and mode:
                self._db.execute("INSERT INTO task_origins(task_id, mode, created_at) VALUES(?,?,?) "
                                 "ON CONFLICT(task_id) DO NOTHING", (task_id, str(mode), now))
            sets, args = ["updated_at=?"], [now]
            if state:
                self._move_task_locked(task_id, state, now, by=by, request_id=request_id, event_id=event_id)
            title = _cut_words(_task_text(title), 160) if title else ""
            if title:
                sets.append("title=?"); args.append(title)
            args.append(task_id)
            self._db.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", args)
            self._db.commit()
        self.reindex_task(task_id)
        # What waits on this task or on a reply on it hears it now (gate/deps.py).
        if kind == "inbound":
            self.notify_change("reply", int(task_id))
        if state:
            self.notify_change("task_state", int(task_id))
        return event_id

    def rewrite_task_event(self, event_id: int, kind: str, text: str, *, state: Optional[str] = None,
                           by: str = "") -> None:
        """The same turn's ledger line, written again once later messages joined that turn: one
        line for one piece of work, never a second line beside the first."""
        text = (text or "").strip()
        now = time.time()
        if state:
            taskmod.check_state(state)
        with self._lock:
            row = self._db.execute("SELECT task_id FROM task_events WHERE id=?", (int(event_id),)).fetchone()
            if row is None:
                return
            self._db.execute("UPDATE task_events SET kind=?, text=? WHERE id=?", (kind, text, int(event_id)))
            if state:
                self._move_task_locked(int(row["task_id"]), state, now, by=by, event_id=int(event_id))
            self._db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now, row["task_id"]))
            self._db.commit()
        self.reindex_task(int(row["task_id"]))

    def link_request_task(self, rid: int, task_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE requests SET task_id=? WHERE id=?", (task_id, rid))
            self._db.commit()
        self.notify_change("request", int(rid))

    def first_request_for_task(self, task_id: int) -> Optional[Request]:
        """The request that opened a task: where the work was first asked for."""
        with self._lock:
            r = self._db.execute("SELECT id FROM requests WHERE task_id=? ORDER BY id LIMIT 1",
                                 (int(task_id),)).fetchone()
        return self.get_request(int(r["id"])) if r else None

    def task_id_for_request(self, rid: int) -> Optional[int]:
        with self._lock:
            r = self._db.execute("SELECT task_id FROM requests WHERE id=?", (rid,)).fetchone()
        return int(r["task_id"]) if r and r["task_id"] else None

    def scopes_for_task(self, task_id: int, chat_id: str = "") -> List[str]:
        """Every scope granted to any earlier request on this task, most recent first.
        A follow-up ("try again", "yes do that") inherits these. With ``chat_id`` only
        requests made in that chat count: a group never inherits another chat's grants."""
        with self._lock:
            if chat_id:
                rows = self._db.execute("SELECT scopes_json FROM requests WHERE task_id=? AND chat_id=? ORDER BY id DESC",
                                        (task_id, chat_id)).fetchall()
            else:
                rows = self._db.execute("SELECT scopes_json FROM requests WHERE task_id=? ORDER BY id DESC", (task_id,)).fetchall()
        out: List[str] = []
        for r in rows:
            for sc in json.loads(r["scopes_json"] or "[]"):
                if sc not in out:
                    out.append(sc)
        return out

    def task_ids_for_messages(self, message_ids: List[int]) -> List[int]:
        """Tasks the given stored messages belong to, most-referenced first. An inbound
        message is tied to its task through its request; any other message through the
        task activity recorded in the same chat within two minutes of it."""
        ids = [int(m) for m in message_ids][:60]
        hits: Dict[int, int] = {}
        with self._lock:
            for m in ids:
                row = self._db.execute(
                    "SELECT task_id FROM requests WHERE inbound_id=? AND task_id IS NOT NULL LIMIT 1", (m,)).fetchone()
                if row is None:
                    row = self._db.execute(
                        "SELECT e.task_id FROM messages m JOIN task_events e ON e.chat_id=m.chat_id "
                        "WHERE m.id=? AND ABS(e.created_at-m.created_at)<=120 "
                        "ORDER BY ABS(e.created_at-m.created_at) LIMIT 1", (m,)).fetchone()
                if row is not None:
                    tid = int(row["task_id"])
                    hits[tid] = hits.get(tid, 0) + 1
        return sorted(hits, key=lambda tid: -hits[tid])

    def task_ids_for_chat(self, chat_id: str, limit: int = 3, home_only: bool = False) -> List[int]:
        """Tasks this thread has touched, most recent first. ``home_only``: only tasks
        that started in this thread (what a group may see)."""
        with self._lock:
            if home_only:
                rows = self._db.execute(
                    "SELECT e.task_id, MAX(e.id) AS last FROM task_events e WHERE e.chat_id=? "
                    "AND (SELECT h.chat_id FROM task_events h WHERE h.task_id=e.task_id "
                    "AND COALESCE(h.chat_id,'')<>'' ORDER BY h.id LIMIT 1)=? "
                    "GROUP BY e.task_id ORDER BY last DESC LIMIT ?",
                    (chat_id, chat_id, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT task_id, MAX(id) AS last FROM task_events WHERE chat_id=? GROUP BY task_id ORDER BY last DESC LIMIT ?",
                    (chat_id, limit),
                ).fetchall()
        return [int(r["task_id"]) for r in rows]

    def task_home_chat(self, task_id: int) -> str:
        """The chat a task started in: where its first event was written. "" when it has none."""
        with self._lock:
            r = self._db.execute(
                "SELECT chat_id FROM task_events WHERE task_id=? AND COALESCE(chat_id,'')<>'' ORDER BY id LIMIT 1",
                (task_id,)).fetchone()
        return str(r["chat_id"]) if r else ""

    def task_with_events(self, task_id: int, limit: int = 8, only_chat: str = "") -> Optional[Dict[str, Any]]:
        """A task with its latest events. ``only_chat``: only events written in that chat,
        so a group's prompt never carries what was said in another conversation."""
        d = self.get_task(task_id)
        if not d:
            return None
        with self._lock:
            if only_chat:
                ev = self._db.execute(
                    "SELECT kind,chat_id,request_id,text,created_at FROM task_events WHERE task_id=? AND chat_id=? "
                    "ORDER BY id DESC LIMIT ?", (task_id, only_chat, limit)).fetchall()
            else:
                ev = self._db.execute(
                    "SELECT kind,chat_id,request_id,text,created_at FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT ?",
                    (task_id, limit),
                ).fetchall()
        d["events"] = [dict(e) for e in reversed(ev)]
        return d

    @staticmethod
    def _task_head(t: Dict[str, Any]) -> str:
        who = ", ".join(p["display"] for p in t.get("participants") or []) or "no one in particular"
        head = f"Task T{t['id']} | {t['title']} | with: {who} | state: {t['state']}"
        if t.get("summary"):
            head += f"\n  Where it stands: {t['summary']}"
        return head

    def ledger_context_for_execution(self, task_id: int, message: str, *, recent: int = 6,
                                     match_cap: int = 6, budget_chars: int = 4000,
                                     pool_limit: int = 40,
                                     now: Optional[float] = None,
                                     only_chat: str = "") -> Tuple[str, Dict[str, int]]:
        """One task's ledger for an executor run: the most recent `recent`
        events, plus up to `match_cap` older events that share a real word with
        `message`, instead of the whole history every event-kind carries.
        Trimmed to whole events only (oldest matched first, then oldest of the
        recent set down to a floor of 2) until under `budget_chars`. Returns
        (text, info); `info` is counts only -- pool size and how many events
        were kept/dropped -- never event text, for the caller to log."""
        from . import relevance
        t = self.task_with_events(task_id, limit=pool_limit, only_chat=only_chat)
        if not t:
            return "", {"pool": 0, "kept": 0, "dropped": 0, "matched": 0}
        now = now or time.time()
        events = t["events"]
        pool_n = len(events)
        recent_idx = set(range(max(0, pool_n - recent), pool_n))
        query = frozenset(relevance.tokens(message))
        matched_idx: List[int] = []
        if query:
            for i, e in enumerate(events):
                if i in recent_idx:
                    continue
                if relevance.overlap_score(e.get("text") or "", query):
                    matched_idx.append(i)
        matched_idx = matched_idx[-match_cap:]  # most recent matches win when there are more than the cap

        def event_text(i: int) -> str:
            e = events[i]
            rid = f" (#{e['request_id']})" if e.get("request_id") else ""
            return f"  - {_age(now - e['created_at'])} {e['kind']}{rid}: {e['text']}"

        kept = set(recent_idx)
        used = sum(len(event_text(i)) + 1 for i in kept)
        for i in sorted(matched_idx, reverse=True):  # newest matched event first
            cost = len(event_text(i)) + 1
            if kept and used + cost > budget_chars:
                continue  # over budget; this older matched event is dropped, not the recent ones
            kept.add(i)
            used += cost
        # Even the recent set alone can bust the budget (one long event); drop
        # the oldest of it down to a floor of 2, never the newest.
        while used > budget_chars and len(kept & recent_idx) > 2:
            oldest = min(kept & recent_idx)
            kept.discard(oldest)
            used -= len(event_text(oldest)) + 1
        lines = [self._task_head(t)] + [event_text(i) for i in sorted(kept)]
        info = {"pool": pool_n, "kept": len(kept), "dropped": pool_n - len(kept),
                "matched": len(kept & set(matched_idx))}
        return "\n".join(lines), info

    def task_memory_for_task(self, task_id: int, now: Optional[float] = None, only_chat: str = "") -> str:
        """One task's ledger, for the executor's context. ``only_chat``: that chat's events only."""
        t = self.task_with_events(task_id, limit=12, only_chat=only_chat)
        if not t:
            return ""
        now = now or time.time()
        lines = [self._task_head(t)]
        for e in t["events"]:
            rid = f" (#{e['request_id']})" if e.get("request_id") else ""
            lines.append(f"  - {_age(now - e['created_at'])} {e['kind']}{rid}: {e['text']}")
        return "\n".join(lines)

    def task_memory(self, chat_id: str, *, is_approver: bool, now: Optional[float] = None,
                    person: str = "") -> str:
        """Plain-text ledger the router reads before anything else.

        For a person's thread: every task they are on (open first), plus tasks this
        thread touched. For the owner: every live task, then recently finished ones."""
        now = now or time.time()
        ids: List[int] = []
        if person:
            for t in self.tasks_for_person(person, open_only=False, limit=6):
                ids.append(int(t["id"]))
        for tid in self.task_ids_for_chat(chat_id):
            if tid not in ids:
                ids.append(tid)
        if is_approver:
            for t in self.recent_tasks():
                if t["id"] not in ids:
                    ids.append(int(t["id"]))
        blocks: List[str] = []
        for tid in ids[:14]:
            t = self.task_with_events(tid)
            if not t or t["state"] == "closed":
                continue
            lines = [self._task_head(t)]
            for e in t["events"]:
                rid = f" (#{e['request_id']})" if e.get("request_id") else ""
                lines.append(f"  - {_age(now - e['created_at'])} {e['kind']}{rid}: {e['text']}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks) if blocks else "(no tasks on record)"

    def expire_older_than(self, seconds: float) -> List[Request]:
        now = time.time()
        from .settings import get
        prepare_seconds = float(get("PREPARE_EXPIRE_HOURS")) * 3600
        with self._lock:
            # Lock each selected row before its decision can race an expiry. SQLite's
            # write transaction supplies the equivalent serialization.
            try:
                if not self._is_pg:
                    self._db.execute("BEGIN IMMEDIATE")
                rows = self._db.execute(
                    "SELECT * FROM requests WHERE state='pending' AND COALESCE(updated_at,created_at)<?" +
                    (" FOR UPDATE" if self._is_pg else ""), (now - min(seconds, prepare_seconds),)).fetchall()
                def lapsed(r: Any) -> bool:
                    status = json.loads(r["status_json"] or "{}")
                    school = status.get("school") or {}
                    if school.get("due_at"):
                        # A school card lives until its deadline (gate/schoolwork.py).
                        return now >= float(school["due_at"])
                    age = now - float(r["updated_at"] if r["updated_at"] is not None else r["created_at"])
                    return age > (prepare_seconds if "prepare" in status else seconds)
                old = [r for r in rows if lapsed(r)]
                for row in old:
                    self._db.execute("UPDATE requests SET state='expired', updated_at=? WHERE id=? AND state='pending'",
                                     (now, row["id"]))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        for row in old:
            self.notify_change("request", int(row["id"]))
        return [Request.from_row(r) for r in old]
