"""Read-only answers about work, before routing or task selection: the owner asks "status?" in one of his own chats.

The answer is read from the records and from what is alive right now, never from what a run once wrote about itself. In
this order:

* the ask he made most recently, with its real state: running and on what, waiting on which card, done and with what, or
  not gone through and why. (2026-12-23: he asked seven minutes after asking for a deck, and the answer listed five older
  things and not the deck.)
* everything else of his that is running, each with what it is doing;
* the other cards that wait on him;
* only what is still broken after every try to put it right by itself (gate/carryon.py): a result that could not be
  handed over. Nothing else is ever listed as owed: a failure is told when it happens, once, and work he called off or
  that ended with nothing to send by design is neither failed nor undelivered.

"Running" and "being built" are said only when a run or a coding session of it exists at this moment (`alive`). A
finished request's words are never repeated when they say that something is still going on: that was true when they were
written, not now.

His requests are the ones in his own chats AND the ones he asked for anywhere else (a group he is in). The header says the
state itself (gate/cardrules.py header rule). Buttons are only the real next actions on what is listed: Stop and Watch on
running work, Try again only on a failure a second run could get past (never one whose cause is that nothing can do it,
or a refused merge), and the link of a failed change.
"""
from __future__ import annotations

import asyncio
import html
import re
import time

from . import wording

QUESTION = re.compile(
    r"(?:are you (?:still )?working(?: on (?:this|it|that))?|status|what(?:'s| is) (?:the )?status|"
    r"is (?:it|this|that) (?:still )?running|how(?:'s| is) it going|did you start(?: (?:it|this|that))?|"
    r"eta|still going|are you (?:still )?on (?:it|this)|any updates?)\s*[?!.]*", re.I)

# How far back his last ask is still what he is asking about.
LATEST_WINDOW_S = 24 * 3600
# At most this many waiting cards by name; the rest is one line.
WAITING_MAX = 4
# A failure whose cause is that nothing here can do it: a second run of the same ask ends the same way.
_CANNOT = re.compile(
    r"\bno tool\b|\bno way to\b|\bunable to\b|\bnot able to\b|\bcan(?:no|['’])?t\b|\bcould(?:n['’]?t| not)\b|"
    r"\bnot available\b|\bnot supported\b|\bdon['’]?t have (?:a |the |any )?(?:tool|way|access)\b", re.I)
# A merge the code host refused: the branch has to change first, so Try again is not a next action.
_REFUSED_MERGE = re.compile(r"\bnot mergeable\b|\bmerge conflict|\bconflict|\bcannot be cleanly\b", re.I)
_LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")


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


# ---- what is true right now ------------------------------------------------------------------------------------

_GOING_ON = re.compile(
    r"\b(?:is|are|am|was|were|'m|'re|’m|’re|'s|’s|still|now|currently)\s+(?:\w+\s+){0,2}\w+ing\b|\bwrapping up\b|"
    r"\bunder ?way\b|\bin progress\b|\bwill (?:open|send|be|come|follow)\b|\bready soon\b", re.I)


def alive(manager, mux_ids=()):
    """The ids of the requests with a run, an approved call or a coding session in existence right now."""
    from . import codework
    ids = {int(i) for i in mux_ids}
    for live in (getattr(manager.executor, "late_runs", None), codework._tasks, getattr(manager, "_run_tasks", None),
                 getattr(manager, "_work_tasks", None)):
        ids |= {int(i) for i in (live or ())}
    return ids


def finished_words(status):
    """What a finished request came to, in one sentence of its own, never one that says something is still going on."""
    from .manager import _clean_result
    status = status or {}
    text = " ".join(_clean_result(str(status.get("result_line") or status.get("final_status") or
                                      status.get("summary") or "")).split())
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if sentence and not _GOING_ON.search(sentence):
            return sentence[:160].rstrip(" .")
    return ""


def waits_on_him(req):
    """What an open request waits on, in a few words, or "" when it does not wait on him."""
    from . import codework, workactions
    status = req.status or {}
    if req.state not in ("pending", "waiting", "suggested"):
        return ""
    if status.get("step_limit"):
        return "your Keep going or Stop here"
    if str(status.get("hold_reason") or "") == "usage limit":
        return ""
    question = str((status.get("ask") or {}).get("question") or "").strip()
    if question:
        return "your answer: " + " ".join(question.split())[:160].rstrip(" .?") + "?"
    held = status.get("held_message") or {}
    if held:
        return f"your yes to the message to {held.get('label') or 'someone'}"
    tool = str((status.get("confirm") or {}).get("tool") or "")
    if tool == codework.MERGE_TOOL:
        return "your yes to merge it"
    if tool == workactions.START_AGENT:
        return "your yes to start its agent"
    if tool or req.state == "pending" or status.get("held_sends"):
        return "your yes on its card"
    return "your answer on its card" if req.state == "suggested" else ""


def never_asked(manager, req):
    """A call of it is held for his yes and no card of it ever went out: it does not wait on him."""
    from . import yescheck
    return (req.state in ("waiting", "pending") and bool(((req.status or {}).get("confirm") or {}).get("tool"))
            and yescheck.asked(manager, req.id) is False)


def called_off(req):
    """He ended it, or it ended with nothing to send by design: never failed, never undelivered."""
    from . import ignoretask
    status = req.status or {}
    return (req.state in ("rejected", "cancelled", "stopped", "expired") or bool(status.get(ignoretask.MARK))
            or bool(status.get("called_off")) or bool(status.get("superseded")) or wording.owner_refused(status))


def state_of(req, live_ids):
    """(kind, words) for one request: running, again, held, waiting, off, failed or done."""
    status = req.status or {}
    code = status.get("code") or {}
    if req.id in live_ids:
        return "running", ""
    waits = waits_on_him(req)
    if waits:
        return "waiting", waits
    if str(status.get("hold_reason") or "") == "usage limit" and req.state == "pending":
        return "held", "held until the usage limit lifts"
    if called_off(req):
        return "off", "called off"
    if req.state in ("approved", "running"):
        return "again", ("not running this minute; it goes on by itself" if status.get("started_at") else
                         "queued; it starts by itself")
    if req.state == "failed":
        return "failed", cause(status)
    if code.get("state") in ("failed", "running", "starting", "revising"):
        # Its run ended by starting a coding agent, and that agent is not there: whatever its words said.
        why = " ".join(str(code.get("error") or "").split())[:160].rstrip(" .")
        return "failed", why[:1].upper() + why[1:] if why else "Its coding agent stopped before it opened a pull request"
    if status.get("outcome") == "quiet":
        return "done", "Nothing needed sending"
    return "done", finished_words(status)


# ---- the answer ----------------------------------------------------------------------------------------------

_HEAD = {"running": "is running now", "again": "is queued to go on by itself", "held": "is held for the usage limit",
         "off": "was called off", "failed": "did not go through", "done": "is finished"}


def _header(manager, latest, kind, words, live, waiting, broken):
    from . import cardrules
    if latest is not None:
        ends = "is waiting on " + ("your yes" if words.startswith("your yes") else "your answer") \
            if kind == "waiting" else _HEAD[kind]
        for limit in (60, 32):
            named = f"{_title(manager, latest, limit)} {ends}"
            if not cardrules.header_problem(named):
                return named
        return f"Your last ask {ends}"
    if live:
        return "Several asks of yours are running now" if len(live) > 1 else "One ask of yours is running now"
    if waiting:
        return "Several cards are waiting on you" if len(waiting) > 1 else "One card is waiting on you"
    if broken:
        return "A result of yours could not be delivered"
    return "Nothing is running and nothing is waiting on you"


def _failure_buttons(req):
    status = req.status or {}
    rows = []
    if not cannot_be_retried(status) and not wording.owner_refused(status):
        code = status.get("code") or {}
        if code.get("state") == "failed":
            from . import codework
            rows = codework.retry_buttons(req.id, code) if codework.can_retry(req) else []
        elif req.state == "failed":
            rows = [list(r) for r in wording.failure_buttons(req.id, status)]
    link = link_of(status)
    if link:
        if rows:
            rows[0].append({"text": "Open the PR", "url": link})
        else:
            rows = [[{"text": "Open the PR", "url": link}]]
    return rows


async def _running_line(manager, req, row):
    """(words, buttons) of a request that is running: what it is doing and for how long."""
    from . import agentmux, codework
    status = req.status or {}
    code = status.get("code") or {}
    coding = bool(row) or codework.busy(req.id)
    started = (row or {}).get("started_at") or (code.get("started_at") if coding else 0) or status.get("started_at") \
        or req.created_at
    age = max(0, int((time.time() - float(started)) / 60))
    line = f"{'coding agent running' if coding else 'running'}, {age} min in."
    if row and row.get("name"):
        try:
            now = activity(await asyncio.wait_for(asyncio.to_thread(agentmux.capture, row["name"], 12), timeout=0.25))
        except (TimeoutError, OSError):
            now = ""
        if now:
            line += " " + html.escape(now)
    url = code.get("watch_url") or code.get("terminal_url") or status.get("console_url") or (row or {}).get("watch_url")
    controls = [{"text": "Stop", "callback_data": f"control:{req.id}:stop"}]
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        controls.append({"text": "Watch", "url": url})
    return line, controls


async def answer(session, text):
    if not matches(text) or not session.is_approver() or session.in_group():
        return False
    from . import agentmux, carryon, yescheck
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
    live_mux = {int(r["req_id"]): r for r in mux if r.get("req_id") and r.get("state") == "running"}
    live_ids = alive(manager, live_mux)
    for rid in live_ids:
        req = store.get_request(rid)
        if req:
            candidates[rid] = req

    def his(r):
        if str(r.sender or "").startswith(("goal:", "feed:", "timer:", "schedule:")) or (r.status or {}).get("goal_event"):
            return False
        if str(r.chat_id) in own_chats:
            return True
        try:
            return bool(manager._asked_by_owner(r))
        except Exception:  # noqa: BLE001
            return False

    requests = [r for r in sorted(candidates.values(), key=lambda r: (r.created_at, r.id), reverse=True)
                if not r.schedule_id and not (r.status or {}).get("feed_source")]
    asks = [r for r in requests if his(r) and not (r.status or {}).get("held_message")
            and not (r.status or {}).get("superseded") and not (r.status or {}).get("action_parent_id")]
    since = time.time() - LATEST_WINDOW_S
    latest = next((r for r in asks if float(r.created_at or 0) >= since or r.id in live_ids), None)
    if latest is not None and latest.id not in live_ids and never_asked(manager, latest):
        await yescheck.at_run_end(manager, latest.id)       # its card goes to him now, or its agent starts
        latest, live_ids = store.get_request(latest.id) or latest, alive(manager, live_mux)
    work = latest
    if latest is not None and latest.id not in live_ids:
        # An agent it started works under a request of its own (workactions.start_agent): that one is its real state.
        started = [store.get_request(r.id) for r in store.recent_requests(limit=500)
                   if (r.status or {}).get("action_parent_id") == latest.id and not (r.status or {}).get("held_message")]
        work = max(started, key=lambda r: r.id, default=latest)
    named = {r.id for r in (latest, work) if r is not None}
    live = [r for r in requests if r.id in live_ids and r.id not in named
            and r.state not in ("cancelled", "stopped", "rejected")]
    waiting = [r for r in requests if r.id not in named and r.id not in live_ids
               and float(r.updated_at or 0) >= since and waits_on_him(r) and r.state != "suggested"
               and not never_asked(manager, r)]
    broken = [r for r in requests if carryon.broken(r) and not called_off(r) and r.id not in named]

    lines, buttons, kind, words = [], [], "", ""
    if latest is not None:
        kind, words = state_of(work, live_ids)
        name = html.escape(_title(manager, latest))
        if kind == "running":
            line, controls = await _running_line(manager, work, live_mux.get(work.id))
            lines.append(f"• {name}: {line}")
            buttons.append(controls)
        elif kind == "waiting":
            lines.append(f"• {name}: waiting on {html.escape(words)}.".replace("?.", "?"))
        elif carryon.broken(work):
            lines.append(f"• {name}: finished, but its result could not be delivered. "
                         f"{html.escape(finished_words(work.status))}".rstrip())
        else:
            end = html.escape(words) or {"done": "finished", "failed": "did not go through"}.get(kind, _HEAD[kind])
            lines.append(f"• {name}: {end}.")
            if kind == "failed":
                buttons.extend(_failure_buttons(work))
    for req in live:
        line, controls = await _running_line(manager, req, live_mux.get(req.id))
        name = html.escape(_title(manager, req, 70))
        lines.append(f"• {name}: {line}")
        buttons.append([{**controls[0], "text": "Stop " + name[:15]}, *controls[1:]])
    for req in waiting[:WAITING_MAX]:
        lines.append(f"• {html.escape(_title(manager, req))}: waiting on {html.escape(waits_on_him(req))}.".replace("?.", "?"))
    if len(waiting) > WAITING_MAX:
        more = len(waiting) - WAITING_MAX
        lines.append(f"• And {more} more card{'s' if more > 1 else ''} waiting on you.")
    for req in broken:
        lines.append(f"• {html.escape(_title(manager, req))}: finished, but its result could not be delivered. "
                     f"{html.escape(finished_words(req.status))}".rstrip())
    head = _header(manager, latest, kind, words, live, waiting, broken)
    body = "<b>" + html.escape(head) + "</b>" + ("\n\n" + "\n".join(lines) if lines else "")
    extra = {"_reply_shaped": True, "_status_answer": True}
    if buttons:
        extra["telegram_buttons"] = buttons
    await session.send_to_sender(body, role="answer", extra_meta=extra)
    return True
