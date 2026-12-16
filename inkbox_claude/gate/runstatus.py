"""Read-only answers about work in this chat, before routing or task selection."""
from __future__ import annotations

import asyncio
import html
import re
import time

from . import cardcontract, wording

QUESTION = re.compile(
    r"(?:are you (?:still )?working(?: on (?:this|it|that))?|status|what(?:'s| is) (?:the )?status|"
    r"is (?:it|this|that) (?:still )?running|how(?:'s| is) it going|did you start(?: (?:it|this|that))?|"
    r"eta|still going|are you (?:still )?on (?:it|this)|any updates?)\s*[?!.]*", re.I)


def matches(text):
    return bool(QUESTION.fullmatch(text.strip()))


def activity(pane):
    # Only recognisable tool lines, never arbitrary terminal prose or run notes.
    for line in reversed(pane.splitlines()):
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip(" ●⏺•│ ")
        if re.match(r"(?:Read|Edit|Write|Bash|Grep|Glob|Search|Test|Running)\b", line):
            return " ".join(line.split()[:10])[:140]
    return ""


def _finished_line(req, title):
    """The last finished request, said as it ended: a failure says so and why, in the run's
    own words when it explained itself, else the short cause (wording.failure_in_words)."""
    status = req.status or {}
    if req.state == 'failed':
        if wording.owner_refused(status):
            return f'Last one was skipped: {title}.'
        cause = ' '.join(wording.run_own_explanation(status).split())[:160] or wording.failure_in_words(status)
        return f'Last one failed: {title} — {html.escape(cause.rstrip(". "))}.'
    from .manager import _clean_result
    result = ' '.join(_clean_result(status.get('summary') or '').split())[:160]
    return f'Last finished: {title}.' + (f'\n\n{html.escape(result)}' if result else '')


async def answer(session, text):
    if not matches(text) or not session.is_approver() or session.in_group():
        return False
    from . import agentmux, codework
    manager = session.m
    # Do not use running_requests_for_thread: it marks old rows failed, even when
    # their detached coding session or late executor still runs.
    candidates = {r.id: r for r in manager.store.recent_requests(limit=500)}
    try:
        mux = await asyncio.wait_for(asyncio.to_thread(agentmux.sessions), timeout=0.75)
    except (TimeoutError, OSError):
        mux = []
    live_mux = {int(r['req_id']): r for r in mux
                if r.get('req_id') and r.get('state') == 'running'}
    late = getattr(manager.executor, 'late_runs', set())
    for chat_id in {session.chat_id, session.record_id}:
        finished = manager.store.last_finished_for_thread(chat_id, window_seconds=time.time() + 1)
        if finished:
            candidates[finished.id] = finished
    for state in ('approved', 'running'):
        candidates.update((r.id, r) for r in manager.store.requests_in_state(state))
    active_ids = set(live_mux) | set(late) | set(codework._tasks) | set(getattr(manager, '_run_tasks', {}))
    for rid in active_ids:
        req = manager.store.get_request(rid)
        if req:
            candidates[rid] = req
    requests = [r for r in sorted(candidates.values(), key=lambda r: r.updated_at, reverse=True)
                if r.chat_id in {session.chat_id, session.record_id} and not r.schedule_id
                and not (r.status or {}).get('feed_source')]
    live = [r for r in requests if r.state not in ('cancelled', 'stopped', 'rejected') and
            (r.id in live_mux or codework.busy(r.id) or r.id in late or
             r.id in getattr(manager, '_run_tasks', {}) or
             r.state in ('approved', 'running') or
             ((r.status or {}).get('code') or {}).get('state') in ('starting', 'running'))]
    if not live:
        finished = next((r for r in requests if r.state in ('done', 'failed')), None)
        line = 'No — nothing running.'
        buttons = []
        if finished:
            title = html.escape(' '.join((finished.summary or finished.original_message).split())[:120])
            line += '\n\n' + _finished_line(finished, title)
            if finished.state == 'failed' and not wording.owner_refused(finished.status or {}):
                buttons = wording.failure_buttons(finished.id, finished.status or {})
        extra = {'_reply_shaped': True}
        if buttons:
            cardcontract.attach(extra, buttons, path='runstatus:no_run')
        await session.send_to_sender('<b>Status</b>\n\n' + line, role='answer', extra_meta=extra)
        return True
    lines, buttons = [], []
    for req in live:
        status = req.status or {}
        code = status.get('code') or {}
        row = live_mux.get(req.id) or {}
        coding = bool(row or codework.busy(req.id) or code.get('state') in ('starting', 'running'))
        started = row.get('started_at') or code.get('started_at') or req.created_at
        age = max(0, int((time.time() - float(started)) / 60))
        phase = 'coding agent running' if coding else 'queued' if req.state == 'approved' else 'running'
        line = f'Yes — {phase}, {age} min in.'
        if row.get('name'):
            try:
                now = activity(await asyncio.wait_for(
                    asyncio.to_thread(agentmux.capture, row['name'], 12), timeout=0.25))
            except (TimeoutError, OSError):
                now = '' 
            if now:
                line += ' ' + html.escape(now)
        title = html.escape(' '.join((req.summary or req.original_message).split())[:70])
        lines.append((title + ': ' if len(live) > 1 else '') + line)
        buttons.append(cardcontract.Button('Stop' if len(live) == 1 else 'Stop ' + html.unescape(title)[:15],
                                           f'control:{req.id}:stop'))
        url = code.get('watch_url') or code.get('terminal_url') or status.get('console_url') or row.get('watch_url')
        if isinstance(url, str) and url.startswith(('https://', 'http://')):
            buttons.append(cardcontract.Button('Watch', url=url, more=True))
    header = title if len(live) == 1 else 'Running now'
    await session.send_to_sender('<b>' + header + '</b>\n\n' + '\n\n'.join(lines), role='answer',
                                 extra_meta=cardcontract.attach({'_reply_shaped': True}, buttons, path='runstatus:running'))
    return True
