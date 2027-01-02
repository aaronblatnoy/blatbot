"""Fixed, read-only polling. Only unseen identifiers enter the owner's durable inbox.

Each watched source is a timer the scheduler owns (a "watch" row in the schedules table): the
scheduler's tick is the only clock, and a due timer runs its source's poll in code. It never
creates a model request, is never proposed, and sends no notice of its own."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from inkbox_claude.instance import private

from . import feedspecs, lookahead, meetingnotes, settings
from .feedspecs import WORK_CHAT, WORK_GITHUB_SERVER, WORK_GITHUB_SYSTEM, WORK_GOOGLE_SERVER, WORK_GOOGLE_SYSTEM, WORK_MAIL

logger = logging.getLogger(__name__)
TIMEOUT = 45
RETENTION = 60 * 86400
# An assignment due this soon gets worked; crossing into the window is a new feed item.
DUE_SOON = 4 * 86400
# The original six first (their keys and pollers are unchanged), then every source defined as
# data in feedspecs.py. A source this bot cannot reach is reported "not set up" and never polled.
LEGACY_SOURCES = ('mail', 'calendar', 'coursework', 'code', WORK_MAIL, WORK_CHAT)
SOURCES = LEGACY_SOURCES + tuple(n for n, *_ in feedspecs.catalog() if n not in LEGACY_SOURCES)
# At most this many sources fetch at once, and after a start the n-th source's timer waits
# n * STAGGER seconds before its first poll, so a restart never wakes every connection at once.
CONCURRENCY = 3
STAGGER = 12.0


# The work mailbox's address comes from an environment variable whose name, like the default, is the
# instance's own setting.
_WORK_ACCOUNT_ENV = private('feeds', 'work_account_env', 'GATE_WORK_GOOGLE_ACCOUNT')
_WORK_ACCOUNT_DEFAULT = private('feeds', 'work_account_default', 'owner@work.example')


def work_account() -> str:
    return os.getenv(_WORK_ACCOUNT_ENV) or _WORK_ACCOUNT_DEFAULT


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def rows(text: str, *keys: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Some servers print one JSON object after another instead of a list.
        data, pos, dec = [], 0, json.JSONDecoder()
        while pos < len(text):
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos >= len(text):
                break
            obj, pos = dec.raw_decode(text, pos)
            data.append(obj)
    if isinstance(data, dict) and (data.get('error') or data.get('ok') is False):
        raise ValueError('source reported an error')
    if isinstance(data, dict) and ('number' in data or 'id' in data or 'name' in data):
        data = [data]      # a single row printed bare
    while isinstance(data, dict):
        for key in (*keys, 'data', 'items', 'results'):
            if key in data:
                data = data[key]
                break
        else:
            raise ValueError('unrecognized source response')
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        raise ValueError('unrecognized source rows')
    return data


READ_TOOLS = frozenset({
    f'mcp__{WORK_GOOGLE_SERVER}__search_gmail_messages',
    f'mcp__{WORK_GOOGLE_SERVER}__get_gmail_messages_content_batch',
    # The thread an email belongs to, read whole for the card's original (gate/originals.py).
    f'mcp__{WORK_GOOGLE_SERVER}__get_gmail_thread_content',
    f'mcp__{WORK_GOOGLE_SERVER}__get_events',
    *(f'mcp__{server}__{tool}' for server in [a['server'] for a in feedspecs.MAIL_ACCOUNTS]
      for tool in ('search_gmail_messages', 'get_gmail_messages_content_batch', 'get_gmail_thread_content',
                   'list_calendars', 'get_events')),
    'mcp__brightspace__bs_whats_due', 'mcp__brightspace__bs_notifications',
    'mcp__brightspace__bs_list_courses', 'mcp__brightspace__bs_my_grades',
    'mcp__brightspace__bs_list_announcements', 'mcp__brightspace__bs_my_submissions',
    *(f'mcp__{WORK_GITHUB_SERVER}__{tool}' for tool in
      ('gh_list_repos', 'gh_list_pull_requests', 'gh_list_workflow_runs')),
    *feedspecs.read_tools(),
    # Each Granola note is read whole and kept in the brain (meetingnotes.py); all three are reads.
    *meetingnotes.TOOLS,
})


async def call(tool: str, args: dict) -> str:
    if tool not in READ_TOOLS:
        raise ValueError('not a feed read tool')
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    from . import profilehold
    # A browser-profile server is read through the gateway's one shared copy, which waits for a
    # profile a coding session holds (profilehold.shared_call); nothing to retry here.
    try:
        async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
            result = str(await box.call(tool, args))
    except RuntimeError as exc:
        if profilehold.PROFILE_IN_USE in str(exc):
            raise ValueError(str(exc)[:300]) from None
        raise
    if profilehold.PROFILE_IN_USE in result:
        raise ValueError(result[:300])
    if re.match(r'\s*(error\b|failed\b)', result, re.I):
        raise ValueError('source reported an error')
    return result


# ---------------------------------------------------------------------------------------------
# what each source read last: a run whose live read fails answers from it
# ---------------------------------------------------------------------------------------------

SNAPSHOT_MAX = 300
_SNAPSHOTS: dict[str, tuple[float, list[dict]]] = {}
_STORE: Any = None


def save_snapshot(store: Any, source: str, items: list[dict], now: float) -> None:
    """Keep the items this poll read (all of them, not only the new ones), so the answer to a
    question about this source is at hand even when a live read cannot be made."""
    items = [dict(it) for it in items[:SNAPSHOT_MAX]]
    _SNAPSHOTS[source] = (now, items)
    if store is None:
        return
    try:
        with store._lock:
            store._db.execute('INSERT INTO feed_snapshots(source,taken_at,items_json) VALUES(?,?,?) '
                              'ON CONFLICT(source) DO UPDATE SET taken_at=excluded.taken_at, '
                              'items_json=excluded.items_json',
                              (source, now, json.dumps(items, default=str)))
            store._db.commit()
    except Exception as exc:  # noqa: BLE001 - a snapshot is a convenience, never a poll failure
        logger.warning('[feeds] could not keep the %s snapshot (%s)', source, type(exc).__name__)


def snapshot(source: str, store: Any = None) -> tuple[float, list[dict]] | None:
    if source in _SNAPSHOTS:
        return _SNAPSHOTS[source]
    store = store if store is not None else _STORE
    if store is None:
        return None
    try:
        with store._lock:
            row = store._db.execute('SELECT taken_at, items_json FROM feed_snapshots WHERE source=?',
                                    (source,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    try:
        out = (float(row['taken_at']), list(json.loads(row['items_json'] or '[]')))
    except (TypeError, ValueError, KeyError):
        return None
    _SNAPSHOTS[source] = out
    return out


def sources_for_server(server: str) -> list[tuple[str, str]]:
    """(source name, title) of every source that reads this connection."""
    out = []
    for name, title, _group, _icon, connection in feedspecs.catalog():
        if server in [c.strip() for c in str(connection or '').split(',')]:
            out.append((name, title))
    return out


def _local(ts: float) -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo(os.getenv('GATE_TIMEZONE') or 'America/New_York'))
    except Exception:  # noqa: BLE001
        return datetime.fromtimestamp(ts)


def _clock(ts: float, now: float) -> str:
    d = _local(ts)
    hm = d.strftime('%I:%M %p').lstrip('0')
    return hm if _local(now).date() == d.date() else d.strftime('%a %b %d, ') + hm


def _age(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 1:
        return 'under a minute ago'
    if minutes < 90:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = round(minutes / 60)
    return f"{hours} hour{'s' if hours != 1 else ''} ago"


def _line(it: dict, now: float) -> str:
    title = ' '.join(str(it.get('title') or '').split()) or '(untitled)'
    when = str(it.get('when') or '')
    at = due_epoch(when) if when else 0.0
    shown_when = _clock(at, now) if at else when
    key = str(it.get('key') or '')
    if key.startswith('due:') or 'due_date' in it:
        lead = ('OVERDUE, was due ' if at and at < now else 'due ') + shown_when if shown_when else 'due date not given'
    else:
        lead = shown_when
    detail = ' '.join(str(it.get('detail') or '').split())
    return ' | '.join(x for x in (f'- {title}', lead, detail) if x)


def snapshot_text(server: str, now: float | None = None, per_source: int = 60) -> str:
    """What the feed last read from this connection, worded for a run to answer from: each source
    with when it was read and how long ago, its items (due items first, with their due dates)."""
    now = time.time() if now is None else now
    parts = []
    for name, title in sources_for_server(server):
        snap = snapshot(name)
        if not snap:
            continue
        taken, items = snap
        if now - taken > 2 * 86400:
            continue
        due = [it for it in items if str(it.get('key') or '').startswith('due:') or 'due_date' in it]
        rest = [it for it in items if it not in due]
        due.sort(key=lambda it: due_epoch(it.get('when')) or float('inf'))
        shown = (due + rest)[:per_source]
        head = f"{title} (read at {_clock(taken, now)}, {_age(now - taken)}): {len(items)} item(s)"
        if len(due):
            head += f", {len(due)} with a due date"
        body = '\n'.join(_line(it, now) for it in shown) or '- nothing'
        more = f"\n(and {len(items) - len(shown)} more)" if len(items) > len(shown) else ''
        parts.append(f"{head}\n{body}{more}")
    return '\n\n'.join(parts)


def item(key: Any, title: Any, when: Any = '', detail: Any = '', *, said: Any = '') -> dict:
    """One item of a source. `said`: a chat message's own words, whole; the title is a short form of them, and a
    card or a run that shows or reads the message takes these (the owner, 2027-01-01, about an original that ended
    in the middle of a sentence)."""
    out = {'key': str(key), 'title': lookahead._clip(str(title), 240),
           'when': str(when or ''), 'detail': lookahead._clip(str(detail), 400)}
    if str(said or '').strip():
        out['said'] = str(said).strip()
    return out


def accounts(calendar: bool = False) -> list[tuple[str, str]]:
    from .scopes import available_systems, OWNER_ACCOUNT, ORG_ACCOUNT, SCOPES
    systems = set(available_systems())
    tools = {tool for scope in SCOPES.values() for tool in scope.get('tools', [])}
    required = 'get_events' if calendar else 'search_gmail_messages'
    known = {'owner': OWNER_ACCOUNT, 'org': ORG_ACCOUNT}
    return [(s, a) for system, s, a in
            [((m.get('calendar_system') or m['system']) if calendar else m['system'], m['server'],
              known.get(m['account'], m['account'])) for m in feedspecs.MAIL_ACCOUNTS]
            if system in systems and f'mcp__{s}__{required}' in tools]


# The mail provider's own categories a watched mailbox can leave out (FEED_MAIL_SKIP names which). Only
# promotions and social are left out unless he says otherwise: updates and forums hold real mail (an
# application's status, a partner's check-in, list mail from people), and what to do with each email is
# decided when it arrives, not by the search.
MAIL_CATEGORIES = ('promotions', 'social', 'updates', 'forums')


def mail_query() -> str:
    """The search a watched mailbox is read with: the inbox's last three days, not his own mail, minus the
    categories FEED_MAIL_SKIP names. Read or unread does not matter here."""
    named = re.split(r'[,\s]+', str(settings.get('FEED_MAIL_SKIP') or '').lower())
    skip = [c for c in MAIL_CATEGORIES if c in named]
    return ' '.join(['in:inbox newer_than:3d -from:me'] + [f'-category:{c}' for c in skip])


async def _mail(account_list: list[tuple[str, str]]) -> list[dict]:
    out = []
    for server, account in account_list:
        text = await call(f'mcp__{server}__search_gmail_messages', {
            'user_google_email': account, 'query': mail_query(),
            'page_size': 100, 'include_headers': True})
        if text.strip().lower().startswith('no messages') or re.search(r'found 0 messages', text, re.I):
            continue
        if text.lstrip().startswith(('{', '[')):
            messages = rows(text, 'messages')
        else:
            # Keep the provider's message id; subjects are not identifiers.
            blocks = re.split(r'(?im)^\s*(?:\d+\.\s*)?(?:Message ID|ID)\s*:\s*', text)[1:]
            messages = []
            for block in blocks:
                parsed = lookahead.parse_mail(block)
                if parsed:
                    thread = re.search(r'(?im)^\s*Thread ID:\s*(\S+)', block)
                    messages.append({**parsed[0], 'id': block.splitlines()[0].strip(),
                                     'thread_id': thread.group(1) if thread else ''})
            if not messages:
                raise ValueError('mail response has no message identifiers')
        for msg in messages:
            key = msg.get('id') or msg.get('message_id')
            if not key:
                raise ValueError('mail message has no identifier')
            one = item(f'{server}:{key}', msg.get('subject', ''), msg.get('date'),
                       msg.get('from', msg.get('sender', '')))
            if msg.get('thread_id') or msg.get('threadId'):
                one['thread_id'] = str(msg.get('thread_id') or msg.get('threadId'))
            out.append(one)
    return out


async def mail(now: float) -> list[dict]:
    return await _mail(accounts())


async def work_mail(now: float) -> list[dict]:
    return await _mail([(WORK_GOOGLE_SERVER, work_account())])


async def sent_mail(now: float) -> list[dict]:
    from . import outside
    return await outside.sent_mail(accounts(), call)


async def sent_work_mail(now: float) -> list[dict]:
    from . import outside
    return await outside.sent_mail([(WORK_GOOGLE_SERVER, work_account())], call)


async def done_elsewhere(now: float) -> list[dict]:
    from . import outside
    return await outside.acts(_STORE, call) if _STORE is not None else []


def calendar_ids(text: str) -> list[str]:
    if text.lstrip().startswith(('{', '[')):
        return [str(row['id']) for row in rows(text, 'calendars')]
    if 'no calendars' in text.lower():
        return []
    ids = re.findall(r'(?:Calendar ID|ID):\s*[`\'"]?([^\s)\]`\'"]+)', text, re.I)
    if not ids:
        raise ValueError('calendar list has no identifiers')
    return list(dict.fromkeys(ids))


async def calendar(now: float) -> list[dict]:
    out = []
    start = datetime.fromtimestamp(now, timezone.utc)
    for server, account in accounts(calendar=True):
        calendars = calendar_ids(await call(f'mcp__{server}__list_calendars', {'user_google_email': account}))
        for calendar_id in calendars:
            text = await call(f'mcp__{server}__get_events', {
                'user_google_email': account, 'calendar_id': calendar_id, 'time_min': start.isoformat(),
                'time_max': (start + timedelta(days=7)).isoformat(), 'max_results': 250, 'detailed': True})
            if text.strip().lower().startswith('no events') or re.search(r'retrieved 0 events', text, re.I):
                continue
            if text.lstrip().startswith(('{', '[')):
                events = rows(text, 'events')
            else:
                events = lookahead.parse_events(text, account)
                # The text renderer omits updated time. Fingerprint the complete stable
                # event block, including location and attendee responses, instead.
                blocks = re.split(r'(?m)^- "', text)[1:]
                for ev, block in zip(events, blocks):
                    identifier = re.search(r'(?im)^\s*(?:Event ID|ID):\s*(\S+)', block)
                    if identifier:
                        ev['id'] = identifier.group(1)
                    ev['updated'] = digest(block.strip())
                if not events:
                    raise ValueError('unrecognized calendar response')
            for ev in events:
                title = ev.get('summary') or ev.get('title', '')
                at = ev.get('start', '')
                stable = {k: v for k, v in ev.items() if k != 'unanswered'}
                key = f"{server}:{calendar_id}:{ev.get('id') or digest([title, at])}:{ev.get('updated') or digest(stable)}"
                out.append(item(key, title, at, ev.get('description', '')))
    return out


def due_epoch(at: Any) -> float:
    try:
        due = datetime.fromisoformat(str(at or '').replace('Z', '+00:00'))
        return due.replace(tzinfo=due.tzinfo or timezone.utc).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


COURSEWORK_DAYS = 7      # how far ahead the coursework feed reads what is due


async def _exams_further_out(now: float, seen: list[dict]) -> list[dict]:
    """Exams past the feed's own week and within SCHOOL_EXAM_PLAN_DAYS, so the school routine gets each one early
    enough for its study plan (gate/schoolwork.py). Nothing else is read further out: every other item keeps the
    feed's own window."""
    from . import schoolwork
    if not settings.get('SCHOOL_EXAM_PLANS') or not settings.get('SCHOOL_ROUTINE'):
        return []
    days = schoolwork.plan_days()
    if days <= COURSEWORK_DAYS:
        return []
    known = {(str(it.get('course_id')), str(it.get('item_id') or it.get('id') or it.get('name'))) for it in seen}
    out = []
    for it in rows(await call('mcp__brightspace__bs_whats_due', {'days_ahead': int(math.ceil(days)), 'limit': 100})):
        ident = (str(it.get('course_id')), str(it.get('item_id') or it.get('id') or it.get('name')))
        if ident in known or not schoolwork.is_exam(it) or not 0 <= due_epoch(it.get('due_date')) - now <= days * 86400:
            continue
        known.add(ident)
        out.append(it)
    return out


async def coursework(now: float) -> list[dict]:
    out = []
    due = rows(await call('mcp__brightspace__bs_whats_due', {'days_ahead': COURSEWORK_DAYS, 'limit': 100}))
    due += await _exams_further_out(now, due)
    for it in due:
        if it.get('date_completed') or it.get('is_exempt'):
            continue
        at = it.get('due_date')
        if not at:
            continue
        key = [it.get('course_id'), it.get('source'), it.get('item_id') or it.get('id') or it.get('name'), at]
        if 0 <= due_epoch(at) - now <= DUE_SOON:
            # First seen a week out, the item must come back once it is close enough to work.
            key.append('soon')
        signal = item('due:' + digest(key), it.get('name', ''), at, it.get('course_name', ''))
        # Keep provider identity: the feed key changes with the deadline, but an
        # assignment must only ever reserve one prepared submission.
        for field in ('course_id', 'source', 'item_id', 'id', 'assignment_id', 'course_name',
                      'due_date', 'submission_count', 'submissions', 'submitted', 'is_live', 'taken_live'):
            if field in it:
                signal[field] = it[field]
        if str(it.get('source') or '').lower() in ('dropbox', 'assignment', 'assignments', 'assignment_folder'):
            signal['assignment_id'] = it.get('assignment_id') or it.get('item_id') or it.get('id')
        out.append(signal)
    notices = rows(await call('mcp__brightspace__bs_notifications', {}), 'notifications', 'alerts')
    for it in notices:
        key = [it.get('course_id'), it.get('alert_id') or it.get('id') or it.get('identifier'), it.get('alert_date_time')]
        if not key[1]:
            key = digest(it)
        out.append(item('notice:' + digest(key), it.get('title') or it.get('subject') or it.get('name', ''),
                        it.get('alert_date_time') or it.get('date') or it.get('created_at'), it.get('category', '')))
    courses = rows(await call('mcp__brightspace__bs_list_courses', {'term': 'current', 'limit': 100}))
    for course in courses:
        cid = str(course['course_id'])
        grades = rows(await call('mcp__brightspace__bs_my_grades', {'course': cid}), 'values')
        for grade in grades:
            if not grade.get('assessed'):
                continue
            key = [cid, grade.get('grade_object_id'), grade.get('displayed_grade'),
                   grade.get('points_numerator'), grade.get('last_modified')]
            out.append(item('grade:' + digest(key), grade.get('name', 'Grade released'),
                            grade.get('released_date'), f"Grade: {grade.get('displayed_grade') or grade.get('points_numerator')}"))
        announcements = rows(await call('mcp__brightspace__bs_list_announcements', {'course': cid, 'limit': 100}))
        for news in announcements:
            if news.get('is_hidden') or news.get('is_published') is False:
                continue
            key = [cid, news.get('news_id'), news.get('last_modified_date')]
            out.append(item('news:' + digest(key), news.get('title', ''), news.get('start_date'), course.get('name', '')))
    return out


async def code(now: float) -> list[dict]:
    out = []
    for repo in rows(await call(f'mcp__{WORK_GITHUB_SERVER}__gh_list_repos', {}), 'repositories', 'repos'):
        name = repo['name']
        # Only repos with a push in the last three days; the rest cannot have news.
        if repo.get('archived') or (repo.get('pushed_at') and str(repo['pushed_at']) < time.strftime(
                '%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 3 * 86400))):
            continue
        try:
            prs = rows(await call(f'mcp__{WORK_GITHUB_SERVER}__gh_list_pull_requests', {'repo': name, 'state': 'all'}), 'pull_requests')
        except ValueError:
            prs = []
        for pr in prs:
            # His own pull requests change many times a day and he already knows;
            # only ones that ask someone for a review are news.
            author = pr.get('user')
            author = author.get('login') if isinstance(author, dict) else author
            if (str(author or '').lower() == os.environ.get('GATE_OWNER_GITHUB', private('feeds', 'owner_github', '')).lower()
                    and not pr.get('requested_reviewers')):
                continue
            state = 'merged' if pr.get('merged_at') or pr.get('merged') else pr.get('state', '')
            review = sorted(str(r.get('login', '')) if isinstance(r, dict) else str(r)
                            for r in pr.get('requested_reviewers') or [])
            key = [name, pr['number'], state, review]
            out.append(item('pr:' + digest(key), pr.get('title', ''), pr.get('updated_at'),
                            f'{name} #{pr["number"]}: {state}; review requested: {", ".join(review) or "none"}'))
        try:
            runs = rows(await call(f'mcp__{WORK_GITHUB_SERVER}__gh_list_workflow_runs', {'repo': name}), 'workflow_runs', 'runs')
        except ValueError:
            runs = []
        # A failed run is news only while it is recent and still the newest run of its
        # workflow on its branch: a push to a quiet repo must not replay weeks-old
        # failures, and a failure a later run already replaced is not news.
        cutoff = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 3 * 86400))
        lanes = set()
        for run in sorted(runs, key=lambda r: str(r.get('created_at') or r.get('updated_at') or ''), reverse=True):
            lane = (run.get('workflow_id') or run.get('name'), run.get('head_branch'))
            if lane in lanes:
                continue
            lanes.add(lane)
            when = str(run.get('updated_at') or run.get('created_at') or '')
            if when and when < cutoff:
                continue
            if run.get('conclusion') in ('failure', 'timed_out', 'action_required'):
                out.append(item(f'ci:{name}:{run["id"]}:{run.get("run_attempt", 1)}',
                                run.get('name', 'CI failed'), run.get('updated_at'),
                                f'{name}: {run["conclusion"]}'))
    return out


@dataclass(frozen=True)
class Source:
    name: str
    fetch: Callable[[float], Awaitable[list[dict]]]
    interval: float = 300
    min_interval: float = 0      # a floor FEED_POLL_SECONDS cannot go under (data-defined sources)
    timeout: float = 0          # 0: the module's TIMEOUT


def configured_servers() -> dict | None:
    """This bot's connections (its own registry, as the harness loads them); None when unknown."""
    try:
        from .executor import _USER_MCP_SERVERS
        return dict(_USER_MCP_SERVERS)
    except Exception:
        return None


def registry() -> list[Source]:
    from .scopes import available_systems, SCOPES
    systems = set(available_systems())
    tools = {tool for scope in SCOPES.values() for tool in scope.get('tools', [])}
    sources = []
    if WORK_GOOGLE_SYSTEM in systems and f'mcp__{WORK_GOOGLE_SERVER}__search_gmail_messages' in tools:
        sources.append(Source(WORK_MAIL, work_mail))
    if systems & {m['system'] for m in feedspecs.MAIL_ACCOUNTS}:
        sources.append(Source('mail', mail))
    # What he sends himself, read from the same mailboxes (gate/outside.py).
    if any(x.name == WORK_MAIL for x in sources):
        sources.append(Source(feedspecs.SENT_WORK_MAIL, sent_work_mail, timeout=150))
    if any(x.name == 'mail' for x in sources):
        sources.append(Source(feedspecs.SENT_MAIL, sent_mail, timeout=150))
    if sources:
        sources.append(Source(feedspecs.DONE_ELSEWHERE, done_elsewhere, 900, min_interval=900, timeout=200))
    if systems & {m.get('calendar_system') or m['system'] for m in feedspecs.MAIL_ACCOUNTS}:
        sources.append(Source('calendar', calendar))
    if feedspecs.COURSEWORK_SYSTEM in systems:
        sources.append(Source('coursework', coursework))
    if WORK_GITHUB_SYSTEM in systems and {t for t in READ_TOOLS if f'__{WORK_GITHUB_SERVER}__' in t} <= tools:
        sources.append(Source('code', code))
    for meta in feedspecs.CUSTOM:
        if feedspecs.custom_available(meta.name):
            sources.append(Source(meta.name, feedspecs.CUSTOM_FETCH[meta.name], meta.interval,
                                  min_interval=meta.interval, timeout=200))
    servers = configured_servers()
    for spec in feedspecs.SPECS:
        if feedspecs.spec_available(spec, systems, servers):
            sources.append(Source(spec.name, feedspecs.fetcher(spec), spec.interval,
                                  min_interval=spec.interval, timeout=spec.timeout))
    return sources


def disabled() -> set[str]:
    return {s.strip().lower() for s in str(settings.get('FEEDS_OFF') or '').split(',') if s.strip()}


def _shown(source: str, fresh: list[dict]) -> list[dict]:
    """The new items one event carries: the first 15, or for a chat up to 10 from each conversation."""
    if not (source == WORK_CHAT or feedspecs.is_chat(source)):
        return fresh[:15]
    per_chat: dict[str, int] = {}
    shown = []
    for it in fresh:
        chat = it['key'].rsplit(':', 1)[0]
        per_chat[chat] = per_chat.get(chat, 0) + 1
        if per_chat[chat] <= 10:
            shown.append(it)
    return shown


async def submit(manager: Any, source: str, items: list[dict], *,
                 now: float | None = None, seed: bool = False, origin: dict | None = None) -> int:
    """Submit once before recording keys; a failed inbox submission consumes nothing.

    The facts of each item (gate/eventfacts.py: who sent it and who they are to him, the opening of its body,
    whether it asks him directly, any deadline) are built here, before the event is written, and travel with it.
    Building them awaits content reads, so what is new is worked out again after them: there is still no await
    between the last dedupe and recording, so callers in the gateway's event loop cannot race. Inbox dedupe also
    covers a crash before the SQL commit.
    """
    if not settings.get('GATE_FEEDS') or source in disabled():
        return 0
    from .manager import OWNER_THREAD
    now = time.time() if now is None else now
    store = manager.store
    items = list({it['key']: it for it in items}.values())

    def unseen() -> list[dict]:
        with store._lock:
            seen = {r['item_key'] for r in store._db.execute(
                'SELECT item_key FROM feed_items WHERE source=?', (source,)).fetchall()}
        return [it for it in items if it['key'] not in seen]

    fresh = unseen()
    item_facts: dict = {}
    own = feedspecs.is_own_act(source)
    late: list[dict] = []
    if own and not seed:
        # What he did himself (gate/outside.py): every new one is carried, with its facts; and one already seen comes
        # again when an item opened since is about it.
        from . import outside
        sent = source != feedspecs.DONE_ELSEWHERE
        late = [it for it in outside.again(store, items) if it['key'] not in {x['key'] for x in fresh}] if sent else []
        if not sent:
            item_facts = {it['key']: it.pop('fact') for it in fresh if 'fact' in it}
        elif fresh or late:
            item_facts = await outside.mail_facts(fresh + late, call, open_units=outside.units(store))
            fresh = unseen()
    elif fresh and not seed:
        from . import eventfacts
        item_facts = await eventfacts.arriving_items(store, source, _shown(source, fresh))
        fresh = unseen()
    if (fresh or late) and not seed:
        from . import learned
        if not own:
            learned.on_feed_items(store, source, fresh, now)    # a person's answer to a reply he sent
        shown = fresh + late if own else _shown(source, fresh)
        meta = {'event_type': 'feed', 'source': source, 'items': shown,
                'more_count': max(0, len(fresh) - len(shown)), 'facts': {'items': item_facts}}
        if origin:
            # The timer that read these: its id and the source it watches.
            meta['origin'] = {'kind': 'timer', 'timer_id': origin.get('timer_id'), 'source': source}
            meta['timer_id'] = origin.get('timer_id')
        gateway = getattr(manager.send_fn, '__self__', None)
        if gateway is None:
            raise RuntimeError('feed inbox unavailable')
        gateway._ensure_inbox().submit(OWNER_THREAD, 'feeds',
            f'feed:{source}:{digest(sorted([it["key"] for it in fresh] + [[it["key"], *it["for"]] for it in late], key=str))}',
            'external', f'New {source} items', meta, kind='external')
    with store._lock:
        for it in fresh:
            store._db.execute('INSERT INTO feed_items(source,item_key,first_seen,title) VALUES(?,?,?,?) '
                'ON CONFLICT(source,item_key) DO NOTHING', (source, it['key'], now, it['title']))
        store._db.execute('DELETE FROM feed_items WHERE first_seen<?', (now - RETENTION,))
        store._db.commit()
    return len(fresh)


# ---------------------------------------------------------------------------------------------
# coursework due within a day and a half: told once, by code, whatever triage says
# ---------------------------------------------------------------------------------------------
# 2026-12-08: a quiz due the next night was surfaced twice and triaged quiet both times,
# so he never heard about it. The feed re-emits an item only when
# it enters the 4-day window; this check runs on every poll over everything the source read.

DUE_TELL_S = 36 * 3600
DUE_TOLD = 'due_told'          # feed_items source holding what was told (once per item and due time)


def _submitted(it: dict) -> bool:
    for field in ('submitted', 'date_completed', 'is_exempt'):
        if it.get(field):
            return True
    count = it.get('submission_count')
    try:
        if count is not None and int(count) > 0:
            return True
    except (TypeError, ValueError):
        pass
    return bool(it.get('submissions'))


def due_soon(items: list[dict], now: float, within: float = DUE_TELL_S) -> list[dict]:
    """Items with a due date in the next `within` seconds and no record of being submitted."""
    out = []
    for it in items:
        if not (str(it.get('key') or '').startswith('due:') or it.get('due_date')):
            continue
        at = due_epoch(it.get('due_date') or it.get('when'))
        if at and now <= at <= now + within and not _submitted(it):
            out.append(it)
    return out


def due_text(it: dict, now: float) -> str:
    at = due_epoch(it.get('due_date') or it.get('when'))
    course = ' '.join(str(it.get('course_name') or it.get('detail') or '').split())
    from . import ownergate
    title = ' '.join(str(it.get('title') or it.get('name') or '').split()) or '(untitled)'
    return ownergate.message(f'Due soon: {title}', [('Course', course), ('Due', _clock(at, now))])


async def tell_due_soon(manager: Any, source: str, items: list[dict], now: float) -> int:
    """Send each due-soon coursework item once on his updates channel; returns how many went."""
    from . import ownergate, schoolwork
    if not schoolwork.is_coursework_source(source) or manager is None:
        return 0
    store = manager.store
    told = 0
    for it in due_soon(items, now):
        if schoolwork.owned(store, it):
            # On a card, submitted, already done, or being prepared now: never also this notice.
            continue
        ident = digest([it.get('course_id'), it.get('item_id') or it.get('id') or it.get('assignment_id')
                        or it.get('title'), it.get('due_date') or it.get('when')])
        with store._lock:
            seen = store._db.execute('SELECT 1 FROM feed_items WHERE source=? AND item_key=?',
                                     (DUE_TOLD, ident)).fetchone()
            if seen:
                continue
            # Recorded before sending: a crash in between loses this one line rather than repeating it.
            store._db.execute('INSERT INTO feed_items(source,item_key,first_seen,title) VALUES(?,?,?,?) '
                              'ON CONFLICT(source,item_key) DO NOTHING',
                              (DUE_TOLD, ident, now, lookahead._clip(str(it.get('title') or ''), 240)))
            store._db.commit()
        try:
            text = due_text(it, now)
            left = schoolwork.left_line(store, it)
            if left:
                text += '\n' + ownergate.labelled_line(left)
            await manager.send_to_approver(text, kind='proactive', card_kind='due', exact=True)
            told += 1
            logger.info('[feeds] told the owner about coursework due within 36 hours')
        except Exception as exc:  # noqa: BLE001
            logger.warning('[feeds] due-soon notice failed (%s)', type(exc).__name__)
    return told


async def _school(manager: Any, source: str, items: list[dict], now: float) -> None:
    from . import schoolwork
    try:
        await schoolwork.on_poll(manager, source, items, now)
    except Exception as exc:  # noqa: BLE001 - the routine never costs the feed its poll
        logger.warning('[feeds] school routine failed (%s)', type(exc).__name__)


async def _notes(manager: Any, source: str, items: list[dict], now: float) -> None:
    """Meeting notes are stored in the brain before anything is submitted (meetingnotes.py), so the
    run a new note starts reads the stored note. Storing sends nothing. A failed read raises: the
    poll fails, nothing is consumed, and it is tried again."""
    if source == meetingnotes.SOURCE:
        await meetingnotes.on_poll(manager.store, items, now)


# After a failed poll the source is tried again on the next tick, then once a minute; from the
# fifth failure in a row it is tried at its own pace, never more often than every 15 minutes.
# (2026-12-13: a source that failed five times waited an hour between tries, so a connection
# that came back was not read for up to an hour.) A source that is not set up keeps the hour.
RETRY_SOON = 4
RETRY_SOON_S = 60.0
RETRY_FLOOR_S = 900.0
NOT_SET_UP_S = 3600.0


def wait_for(interval: float, failures: int, last_error: str = '') -> float:
    """Seconds a source waits after its last poll before the next one."""
    if failures <= 0:
        return interval
    if last_error == 'NotSetUp':
        return max(interval, NOT_SET_UP_S)
    if failures == 1:
        return 0.0
    if failures <= RETRY_SOON:
        return min(interval, RETRY_SOON_S)
    return max(interval, RETRY_FLOOR_S)


def poll_interval(source: Source) -> float:
    """Seconds between a healthy source's polls: FEED_POLL_SECONDS or the source's own, never
    under a minute nor under the source's floor."""
    return max(60, float(settings.get('FEED_POLL_SECONDS') or source.interval), source.min_interval)


def titles() -> dict[str, str]:
    return {name: title for name, title, *_ in feedspecs.catalog()}


class Feeds:
    def __init__(self, manager: Any):
        self.manager = manager
        self.store = manager.store
        self.locks: dict[str, asyncio.Lock] = {}
        # The watcher on the scheduler: the sources registry() found at the last sync, the sources
        # whose poll is running now, the running poll tasks, and the cap on concurrent fetches.
        self.sources: dict[str, Source] = {}
        self.inflight: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self._gate: asyncio.Semaphore | None = None
        self.started = False
        global _STORE
        _STORE = self.store

    def state(self, source: str) -> dict:
        with self.store._lock:
            row = self.store._db.execute('SELECT * FROM feed_state WHERE source=?', (source,)).fetchone()
            return dict(row) if row else {}

    def save(self, name: str, **values: Any) -> None:
        with self.store._lock:
            self.store._db.execute('INSERT INTO feed_state(source) VALUES(?) ON CONFLICT(source) DO NOTHING', (name,))
            for key, value in values.items():
                self.store._db.execute(f'UPDATE feed_state SET {key}=? WHERE source=?', (value, name))
            self.store._db.commit()

    async def poll(self, source: Source, now: float | None = None, origin: dict | None = None) -> None:
        now = time.time() if now is None else now
        if not settings.get('GATE_FEEDS') or source.name in disabled():
            return
        async with self.locks.setdefault(source.name, asyncio.Lock()):
            previous = self.state(source.name)
            interval = wait_for(poll_interval(source), int(previous.get('failures') or 0),
                                str(previous.get('last_error') or ''))
            if previous.get('last_poll') is not None and now - previous['last_poll'] < interval:
                return
            self.save(source.name, last_poll=now)
            try:
                items = await asyncio.wait_for(source.fetch(now), source.timeout or TIMEOUT)
                await _notes(self.manager, source.name, items, now)
                fresh_count = await submit(self.manager, source.name, items, now=now,
                                           # What he did about an open item is news whenever it is found.
                                           seed=(previous.get('last_ok') is None
                                                 and source.name != feedspecs.DONE_ELSEWHERE), origin=origin)
                save_snapshot(self.store, source.name, items, now)
                # Quizzes go to the school routine first (a card replaces the 36-hour notice).
                await _school(self.manager, source.name, items, now)
                await tell_due_soon(self.manager, source.name, items, now)
                self.save(source.name, last_ok=now, last_error='', failures=0,
                          last_new_at=now if fresh_count and previous.get('last_ok') is not None else previous.get('last_new_at'))
                logger.info('[feeds] %s: %d items, %d new', source.name, len(items), fresh_count)
            except Exception as exc:
                # Provider exceptions can contain entire HTTP responses or credentials.
                self.save(source.name, last_error=type(exc).__name__, failures=previous.get('failures', 0) + 1)
                logger.warning('[feeds] %s failed (%s)', source.name, type(exc).__name__)

    # -- each source is a timer the scheduler owns -------------------------------------------
    # schedules.ScheduleService.tick calls sync() then fire() on every due "watch" timer. Nothing
    # here keeps a clock of its own. Cadence and backoff are the rules poll() has always used:
    # a timer's next run is its source's last poll plus wait_for(...), from feed_state.

    def is_on(self, name: str) -> bool:
        return bool(settings.get('GATE_FEEDS')) and name not in disabled()

    def due_at(self, source: Source, now: float, order: int = 0, startup: bool = False) -> float:
        """When this source is next due, from its feed_state. After a start the n-th source waits
        n * STAGGER seconds at least, and never polls before its own interval is up."""
        state = self.state(source.name)
        last = state.get('last_poll')
        due = now if last is None else float(last) + wait_for(
            poll_interval(source), int(state.get('failures') or 0), str(state.get('last_error') or ''))
        return max(due, now + order * STAGGER) if startup else due

    @staticmethod
    def cadence(source: Source) -> dict:
        seconds = poll_interval(source)
        return {'source': source.name, 'seconds': seconds, 'minutes': max(1, int(round(seconds / 60)))}

    def sync(self, now: float, *, startup: bool = False) -> None:
        """Keep one watch timer per source in step: created for a source registry() finds, active
        while that source is on (GATE_FEEDS and not in FEEDS_OFF) and paused while it is off, ended
        when the source no longer exists. At start-up every active timer is re-seeded from
        feed_state with the stagger, so a restart neither bursts nor polls anything early. Running
        it twice at the same moment changes nothing."""
        from .store import WATCH_TIMER
        if startup:
            from . import schoolwork
            if settings.get('GATE_FEEDS') and not os.getenv('PYTEST_CURRENT_TEST'):
                schoolwork.LIVE = True      # the live watcher: the school routine may use the real quiz pages
        sources = registry()
        self.sources = {s.name: s for s in sources}
        names = titles()
        rows: dict[str, Any] = {}
        for row in self.store.system_timers(WATCH_TIMER):
            name = str((row.cadence or {}).get('source') or '')
            if name in rows:
                if row.state != 'ended':      # never two timers for one source
                    self.store.update_schedule(row.id, state='ended', next_run=None, last_outcome='duplicate')
                continue
            rows[name] = row
        for order, source in enumerate(sources):
            row = rows.get(source.name)
            on = self.is_on(source.name)
            cadence, title = self.cadence(source), names.get(source.name) or source.name.replace('_', ' ').capitalize()
            if row is None:
                self.store.create_system_timer(
                    kind=WATCH_TIMER, title=title, cadence=cadence, state='active' if on else 'paused',
                    next_run=self.due_at(source, now, order, startup=True) if on else None)
                continue
            changes: dict[str, Any] = {}
            if row.cadence != cadence:
                changes['cadence'] = cadence
            if row.title != title:
                changes['title'] = title
            if on and (row.state != 'active' or startup):
                next_run = self.due_at(source, now, order, startup=startup)
                if row.state != 'active' or row.next_run != next_run:
                    changes.update(state='active', next_run=next_run)
            elif not on and row.state != 'paused':
                changes.update(state='paused', next_run=None)
            if changes:
                self.store.update_schedule(row.id, **changes)
        for name, row in rows.items():
            if name not in self.sources and row.state != 'ended':
                self.store.update_schedule(row.id, state='ended', next_run=None, last_outcome='not set up')
        if startup:
            self.started = True

    def fire(self, timer: Any, now: float) -> None:
        """Run a due watch timer's poll without blocking the tick. A firing while that source's
        previous poll is still running is skipped; nothing is written for it."""
        name = str((timer.cadence or {}).get('source') or '')
        source = self.sources.get(name)
        if source is None or not self.is_on(name) or name in self.inflight:
            return
        self.inflight.add(name)
        # Not due again while this poll runs; the poll's outcome sets the real next run.
        self.store.update_schedule(timer.id, last_run=now, run_count=timer.run_count + 1,
                                   next_run=now + poll_interval(source))
        task = asyncio.get_running_loop().create_task(self._run(timer.id, source))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _run(self, timer_id: int, source: Source) -> None:
        if self._gate is None:
            self._gate = asyncio.Semaphore(CONCURRENCY)
        try:
            async with self._gate:
                await self.poll(source, origin={'timer_id': timer_id, 'source': source.name})
        except Exception as exc:  # noqa: BLE001 - poll records its own failures; this is a last guard
            logger.warning('[feeds] %s timer failed (%s)', source.name, type(exc).__name__)
        finally:
            self.inflight.discard(source.name)
        self.after(timer_id, source)

    def after(self, timer_id: int, source: Source) -> None:
        """The timer after a poll: its failures and outcome from feed_state, and its next run by the
        backoff rules (wait_for) while it is still active."""
        timer = self.store.get_schedule(timer_id)
        if timer is None:
            return
        state = self.state(source.name)
        failures = int(state.get('failures') or 0)
        outcome = ('complete' if not failures else
                   'not set up' if state.get('last_error') == 'NotSetUp' else 'failed')
        changes: dict[str, Any] = {'consecutive_failures': failures, 'last_outcome': outcome}
        if timer.state == 'active':
            changes['next_run'] = self.due_at(source, time.time())
        self.store.update_schedule(timer_id, **changes)

    def is_running(self, timer: Any) -> bool:
        return str((timer.cadence or {}).get('source') or '') in self.inflight

    def actions(self, timer: Any) -> list[str]:
        if timer.state == 'ended' or not settings.get('GATE_FEEDS'):
            return []
        return ['pause'] if timer.state == 'active' else ['resume']

    def action(self, timer: Any, action: str) -> Any:
        """Pausing or resuming a watch timer is turning its source off or on (FEEDS_OFF)."""
        self.switch(str((timer.cadence or {}).get('source') or ''), action == 'resume')
        return self.store.get_schedule(timer.id)

    def switch(self, name: str, on: bool) -> None:
        off = disabled()
        off.discard(name) if on else off.add(name)
        self.store.set_setting('FEEDS_OFF', ','.join(sorted(off)))
        settings.invalidate()
        if self.started:
            self.sync(time.time())

    async def stop(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

    def report(self) -> list[dict]:
        """Every known source with its real state: live, off, failing or not set up."""
        now = time.time()
        available = {s.name for s in registry()}
        from .. import accountledger
        if accountledger.enabled():
            available.add(WORK_CHAT)
        meta = {name: (title, group, icon, connection)
                for name, title, group, icon, connection in feedspecs.catalog()}
        feeds_on = bool(settings.get('GATE_FEEDS'))
        off = disabled()
        out = []
        for name in SOURCES:
            state = self.state(name)
            on = feeds_on and name not in off and name in available
            if name not in available or (state.get('failures') and state.get('last_error') == 'NotSetUp'):
                status = 'not_set_up'
            elif not on:
                status = 'off'
            elif state.get('failures'):
                status = 'failing'
            else:
                status = 'live'
            title, group, icon, connection = meta.get(name, (name, '', 'plug', ''))
            out.append({'source': name, **state, 'available': name in available, 'on': on, 'status': status,
                        'title': title, 'group': group, 'icon': icon, 'connection': connection,
                        'last_poll_age': now - state['last_poll'] if state.get('last_poll') is not None else None})
        return out

    async def command(self, text: str) -> bool:
        text = text.strip().lower()
        match = re.fullmatch(r'feed\s+(\w+)\s+(on|off)', text)
        if match:
            name, action = match.groups()
            if name not in SOURCES:
                await self.manager.send_to_approver('Unknown feed. Use ' + ', '.join(SOURCES) + '.')
                return True
            self.switch(name, action == 'on')
            await self.manager.send_to_approver(f'Feed {name} is {action}.')
            return True
        if text != 'feeds':
            return False
        def stamp(ts: Any) -> str:
            return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts is not None else 'never'
        lines = [f"{r['source']}: {'on' if r['on'] else 'off'}; last checked {stamp(r.get('last_poll'))}; "
                 f"last new item {stamp(r.get('last_new_at'))}; last error {r.get('last_error') or 'none'}"
                 + ('; unavailable' if not r['available'] else '')
                 for r in self.report()]
        await self.manager.send_to_approver('\n'.join(lines))
        return True


def allowed_tools(tools: list[str]) -> list[str]:
    """Enforce the background run's read ceiling even for mixed calendar scopes."""
    from .scopes import SCOPES
    from .wording import truly_read_only
    safe = {t for s, spec in SCOPES.items()
            if truly_read_only(s) and s not in ('image_make', 'web')
            for t in spec.get('tools', [])}
    safe = {t for t in safe if not t.startswith('mcp__playwright__')}
    safe.update(READ_TOOLS)
    safe.update({'mcp__host__send_message', 'mcp__host__nothing_to_send', 'mcp__host__rows_where'})
    return [t for t in tools if t in safe]
