"""Read-only answers about work, before routing or task selection: the owner asks "status?" in one of his own chats.

The answer is a plain statement of the state, never a yes or a no (the owner, 2026-12-19: "status?" was answered
"No — nothing running." and named a failure from six hours before, while a merge he had said yes to 49 minutes
earlier had failed and he had only been told "I'll come back to you on this"). In this order:

* what he is owed: a request of his that ended and whose end he was never told (a failure, or a result that did
  not reach him), and a card that waits on his yes;
* what is running;
* the newest failure and the newest finished work not already named above.

His requests are the ones in his own chats AND the ones he asked for anywhere else (a group he is in): a code change
asked in a group and carried out after his yes in his own chat is his, and was missed when only this chat's rows were
read. The header says the state itself, built from these facts (gate/cardrules.py header rule). Buttons are only the
real next actions on what is listed: Stop and Watch on running work, Try again only on a failure a second run could
get past (never one whose cause is that nothing can do it, or a refused merge), and the link of a failed change.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time

from . import wording

QUESTION = re.compile(
    r"(?:are you (?:still )?working(?: on (?:this|it|that))?|status|what(?:'s| is) (?:the )?status|"
    r"is (?:it|this|that) (?:still )?running|how(?:'s| is) it going|did you start(?: (?:it|this|that))?|"
    r"eta|still going|are you (?:still )?on (?:it|this)|any updates?)\s*[?!.]*", re.I)

# How far back an unanswered end or a waiting card is still owed to him.
OWED_WINDOW_S = 24 * 3600
# At most this many owed lines; the rest is one line.
OWED_MAX = 4
# A failure whose cause is that nothing here can do it: a second run of the same ask ends the same way.
_CANNOT = re.compile(
    r"\bno tool\b|\bno way to\b|\bunable to\b|\bnot able to\b|\bcan(?:no|['’])?t\b|\bcould(?:n['’]?t| not)\b|"
    r"\bnot available\b|\bnot supported\b|\bdon['’]?t have (?:a |the |any )?(?:tool|way|access)\b", re.I)
# A merge the code host refused: the branch has to change first, so Try again is not a next action.
_REFUSED_MERGE = re.compile(r"\bnot mergeable\b|\bmerge conflict|\bconflict|\bcannot be cleanly\b", re.I)
_LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
_TIED = ("_request_id", "ask_request_id", "action_request_id", "failure_request_id")


def matches(text):
    return bool(QUESTION.fullmatch(text.strip()))


def activity(pane):
    # Only recognisable tool lines, never arbitrary terminal prose or run notes.
    for line in reversed(pane.splitlines()):
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip(" ●⏺•│ ")
        if re.match(r"(?:Read|Edit|Write|Bash|Grep|Glob|Search|Test|Running)\b", line):
            return " ".join(line.split()[:10])[:140]
    return ""


# ---- what is known about one request ----------------------------------------------------------------------------

def _title(manager, req, limit=120):
    try:
        name = wording.plain_title(manager.store, req)
    except Exception:  # noqa: BLE001
        name = ""
    name = " ".join((name or req.summary or req.original_message or "").split())
    return name[:limit].rstrip(" .")


def _merge_failed(status):
    from . import codework
    error = str(status.get("error") or "")
    return codework.MERGE_TOOL in (status.get("tool_calls") or []) or error.startswith("Not merged")


def cause(status):
    """Why a failed request failed, in a few plain words: the run's own first sentence when it explained itself, a
    refused merge said as one, else the short cause (wording.failure_in_words)."""
    status = status or {}
    if _merge_failed(status):
        error = str(status.get("error") or "")
        if _REFUSED_MERGE.search(error):
            return "Not merged, the branch conflicts with the base branch"
        if error.startswith("Merged"):
            return "Merged, but the deploy failed"
        return "Not merged"
    own = " ".join(wording.run_own_explanation(status).split())
    if own:
        first = re.split(r"(?<=[.!?])\s+", own)[0]
        return first[:160].rstrip(" .")
    words = wording.failure_in_words(status)
    return (words[:1].upper() + words[1:]).rstrip(" .") if words else "It hit an error"


def cannot_be_retried(status):
    """A second run of the same ask cannot get past this failure: nothing here can do it, or the code host refused
    the merge (the branch has to change first)."""
    status = status or {}
    if _merge_failed(status):
        return True
    text = " ".join(str(status.get(k) or "") for k in ("error", "final_status", "summary"))
    return bool(_CANNOT.search(text) or _CANNOT.search(wording.run_own_explanation(status)))


def link_of(status):
    status = status or {}
    kept = status.get("work_result") or {}
    for value in (kept.get("link"), ((status.get("code") or {}).get("pr")),
                  ((status.get("confirm") or {}).get("args") or {}).get("pr"), status.get("error")):
        found = _LINK.search(str(value or ""))
        if found:
            return found.group(0)
    return ""


def _failed(req):
    # His own no to a call is his decision carried out, not a failure.
    return req.state == "failed" and not wording.owner_refused(req.status or {})


def _meta(row):
    try:
        out = json.loads(row.get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def told_end(manager, req, own_chats):
    """Whether its end reached him: since it ended, a send tied to it, a send in its chat when that is not one of his
    own (a group he is in, where everything said there is in front of him), or a send to him that names it. An
    acknowledgement or the floor's "taken in" line is not its end. Never raises; unreadable counts as told, so
    nothing is said to be owed on a guess."""
    store = manager.store
    since = float(req.updated_at or 0) - 2
    title = _title(manager, req).casefold()
    link = link_of(req.status or {})
    try:
        from . import ownerroute
        targets = {str(t) for t, _ in ownerroute.targets(manager).values()}
        targets |= {str(m.get("conversation_id")) for _, m in ownerroute.targets(manager).values()
                    if m.get("conversation_id")}
    except Exception:  # noqa: BLE001
        targets = set()
    chat = str(req.chat_id or "")
    elsewhere = chat not in own_chats
    try:
        for row in store.outbox_to_since(sorted(targets | own_chats | {chat}), since):
            meta = _meta(row)
            if meta.get("_role") == "ack" or meta.get("_dm_floor"):
                continue
            if any(str(meta.get(k) or "") == str(req.id) for k in _TIED) or str(
                    meta.get("update_key") or "").endswith(f":{req.id}"):
                return True
            if elsewhere and chat in (str(row.get("chat_id") or ""), str(row.get("target") or "")):
                return True
            full = store.get_outbox(int(row["id"])) or {}
            words = str(full.get("text") or "").casefold()
            if (len(title) >= 4 and title in words) or (link and link.casefold() in words):
                return True
        if elsewhere and any(r.get("role") not in ("ack", "floor") for r in store.outbound_since([chat], since)):
            return True
        if req.inbound_id and any(r.get("reply_to") == req.inbound_id and r.get("role") not in ("ack", "floor")
                                  for r in store.outbound_since(sorted(own_chats | {chat}), since)):
            return True
    except Exception:  # noqa: BLE001
        return True
    return False


def waits_on_his_yes(req):
    status = req.status or {}
    return req.state == "pending" and bool(status.get("confirm") or status.get("held_message"))


# ---- the answer ----------------------------------------------------------------------------------------------

def _header(owed, live, last_failed, last_done, manager):
    from . import cardrules
    if owed:
        kinds = {k for k, _ in owed}
        if len(owed) == 1:
            kind, req = owed[0]
            head = {"failed": "An ask of yours failed and you were not told",
                    "done": "An ask of yours finished but its answer never reached you",
                    "waiting": "A card is waiting on your yes"}[kind]
            if kind == "waiting":
                named = f"{_title(manager, req, 60)} is waiting on your yes"
                if not cardrules.header_problem(named):
                    head = named
        elif kinds == {"waiting"}:
            head = "Several cards are waiting on your yes"
        else:
            head = "Several asks of yours are still owed an answer"
    elif live:
        head = "Several asks of yours are running now"
        if len(live) == 1:
            named = f"{_title(manager, live[0], 60)} is running now"
            head = named if not cardrules.header_problem(named) else "One ask of yours is running now"
    elif last_failed is not None and (last_done is None or last_failed.updated_at >= last_done.updated_at):
        head = "Nothing is running and your last ask failed"
    elif last_done is not None:
        head = "Nothing is running and your last ask finished"
    else:
        head = "Nothing is running and nothing is owed to you"
    return head


def _owed_line(manager, kind, req):
    name = html.escape(_title(manager, req))
    if kind == "waiting":
        return f"• Waiting on your yes: {name}."
    if kind == "done":
        return f"• Finished, the answer never reached you: {name}."
    return f"• Failed, you were not told: {name}. {html.escape(cause(req.status))}."


def _failure_buttons(req):
    status = req.status or {}
    rows = []
    if not cannot_be_retried(status) and not wording.owner_refused(status):
        rows = [list(r) for r in wording.failure_buttons(req.id, status)]
    link = link_of(status)
    if link:
        if rows:
            rows[0].append({"text": "Open the PR", "url": link})
        else:
            rows = [[{"text": "Open the PR", "url": link}]]
    return rows


async def answer(session, text):
    if not matches(text) or not session.is_approver() or session.in_group():
        return False
    from . import agentmux, codework
    manager = session.m
    store = manager.store
    own_chats = {str(session.chat_id), str(session.record_id)}
    # Do not use running_requests_for_thread: it marks old rows failed, even when
    # their detached coding session or late executor still runs.
    candidates = {r.id: r for r in store.recent_requests(limit=500)}
    try:
        mux = await asyncio.wait_for(asyncio.to_thread(agentmux.sessions), timeout=0.75)
    except (TimeoutError, OSError):
        mux = []
    live_mux = {int(r['req_id']): r for r in mux
                if r.get('req_id') and r.get('state') == 'running'}
    late = getattr(manager.executor, 'late_runs', set())
    for chat_id in own_chats:
        finished = store.last_finished_for_thread(chat_id, window_seconds=time.time() + 1)
        if finished:
            candidates[finished.id] = finished
    for state in ('approved', 'running'):
        candidates.update((r.id, r) for r in store.requests_in_state(state))
    active_ids = set(live_mux) | set(late) | set(codework._tasks) | set(getattr(manager, '_run_tasks', {}))
    for rid in active_ids:
        req = store.get_request(rid)
        if req:
            candidates[rid] = req

    def his(r):
        if str(r.chat_id) in own_chats:
            return True
        try:
            return bool(manager._asked_by_owner(r))
        except Exception:  # noqa: BLE001
            return False

    requests = [r for r in sorted(candidates.values(), key=lambda r: r.updated_at, reverse=True)
                if not r.schedule_id and not (r.status or {}).get('feed_source')]
    mine = [r for r in requests if his(r)]
    live = [r for r in mine if r.state not in ('cancelled', 'stopped', 'rejected') and
            (r.id in live_mux or codework.busy(r.id) or r.id in late or
             r.id in getattr(manager, '_run_tasks', {}) or
             r.state in ('approved', 'running') or
             ((r.status or {}).get('code') or {}).get('state') in ('starting', 'running'))]
    live_ids = {r.id for r in live}
    since = time.time() - OWED_WINDOW_S
    owed = []
    for r in requests:
        if r.id in live_ids or float(r.updated_at or 0) < since:
            continue
        if waits_on_his_yes(r):
            owed.append(("waiting", r))
        elif his(r) and (_failed(r) or r.state == "done") and not told_end(manager, r, own_chats):
            owed.append(("failed" if r.state == "failed" else "done", r))
    owed.sort(key=lambda kr: kr[1].updated_at, reverse=True)
    owed.sort(key=lambda kr: kr[0] == "waiting")          # what was never told first, then the cards
    named = {r.id for _, r in owed}
    last_failed = next((r for r in mine if _failed(r) and r.id not in live_ids), None)
    last_done = next((r for r in mine if r.state == "done" and r.id not in live_ids), None)

    lines, buttons = [], []
    for kind, req in owed[:OWED_MAX]:
        lines.append(_owed_line(manager, kind, req))
    if len(owed) > OWED_MAX:
        lines.append(f"• And {len(owed) - OWED_MAX} more waiting on you.")
    for req in live:
        status = req.status or {}
        code = status.get('code') or {}
        row = live_mux.get(req.id) or {}
        coding = bool(row or codework.busy(req.id) or code.get('state') in ('starting', 'running'))
        started = row.get('started_at') or code.get('started_at') or req.created_at
        age = max(0, int((time.time() - float(started)) / 60))
        phase = 'coding agent running' if coding else 'queued' if req.state == 'approved' else 'running'
        name = html.escape(_title(manager, req, 70))
        line = f'• {name}: {phase}, {age} min in.'
        if row.get('name'):
            try:
                now = activity(await asyncio.wait_for(
                    asyncio.to_thread(agentmux.capture, row['name'], 12), timeout=0.25))
            except (TimeoutError, OSError):
                now = ''
            if now:
                line += ' ' + html.escape(now)
        lines.append(line)
        controls = [{'text': 'Stop' if len(live) == 1 else 'Stop ' + name[:15],
                     'callback_data': f'control:{req.id}:stop'}]
        url = code.get('watch_url') or code.get('terminal_url') or status.get('console_url') or row.get('watch_url')
        if isinstance(url, str) and url.startswith(('https://', 'http://')):
            controls.append({'text': 'Watch', 'url': url})
        buttons.append(controls)
    if last_failed is not None and last_failed.id not in named:
        lines.append(f'• Last failed: {html.escape(_title(manager, last_failed))}. '
                     f'{html.escape(cause(last_failed.status))}.')
    if last_done is not None and last_done.id not in named:
        from .manager import _clean_result
        result = ' '.join(_clean_result((last_done.status or {}).get('summary') or '').split())[:160]
        lines.append(f'• Last finished: {html.escape(_title(manager, last_done))}.'
                     + (f' {html.escape(result)}' if result else ''))
    # The one failure a tap can act on: the newest one listed.
    failures = [r for k, r in owed if k == "failed"] + ([last_failed] if last_failed is not None else [])
    if failures:
        buttons.extend(_failure_buttons(max(failures, key=lambda r: r.updated_at)))
    head = _header(owed, live, last_failed, last_done, manager)
    body = '<b>' + html.escape(head) + '</b>' + ('\n\n' + '\n'.join(lines) if lines else '')
    extra = {'_reply_shaped': True, '_status_answer': True}
    if buttons:
        extra['telegram_buttons'] = buttons
    await session.send_to_sender(body, role='answer', extra_meta=extra)
    return True
