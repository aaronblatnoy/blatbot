"""Plain-language wording for a finished request's result message.

A failed run's status dict (as the executor returns it: ``ok``, ``error``,
``denied``, ``held``, ``final_status``, ``tool_calls``, ...) is never shown to
a person as-is -- its ``error``/``raw`` text is an SDK or provider string, not
something a person asked for. This module turns that status into one plain
clause people can read, plus one next step, and assembles the whole result
message a person receives. The raw text stays in the request row and the log;
nothing here ever returns it.
"""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private
import re

from typing import Any, Dict, List, Optional

from . import schedprop
from . import scopes as _scopes

_TOOL_SYSTEM_NAMES: Dict[str, str] = {
    "brightspace": "Brightspace",
    "coolify": "Coolify",
    "playwright": "the web",
    "inkbox": f"{_ASSISTANT}'s own inbox",
    "host": "the server",
    "advancedmd": "AdvancedMD",
    "availity": "Availity",
    "quickbooks": "QuickBooks",
    "dol": "the pension filings database",
    "runpod": "RunPod",
    "google-workspace": "Google Workspace",
}
# The owner's own servers, by the names he knows them by (private/wording.yaml).
_TOOL_SYSTEM_NAMES.update({str(k): str(v) for k, v in (_private("wording", "tool_system_names", {}) or {}).items()})

_NETWORK_WORDS = (
    "connection", "network", "unreachable", "could not resolve", "name resolution",
    "dns", "connection refused", "reset by peer", "ssl", "certificate", "handshake",
    "bad gateway", "gateway timeout", "service unavailable", "502", "503", "504",
    "econnrefused", "econnreset", "enotfound",
)
_LOGIN_WORDS = (
    "unauthorized", "authentication failed", "auth failed", "401", "403",
    "not logged in", "no longer logged in", "session expired", "token expired",
    "invalid credentials", "forbidden", "login failed", "re-login",
)
_USAGE_LIMIT_WORDS = (
    "429", "too many requests", "session limit", "weekly limit", "usage limit", "rate limit", "quota", "overloaded", "credit balance",
)
_RESET_TIME_RE = re.compile(
    r"resets?\s+((?:[A-Za-z]{3}\s+\d{1,2},?\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?(?:\s*\([^)]*\))?)", re.I)


def _is_usage_limit(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in _USAGE_LIMIT_WORDS) or "resets " in low


def _reset_time(text: str) -> Optional[str]:
    """The reset time exactly as the error gave it, e.g. "3:10pm (America/New_York)",
    or None when the error names no reset time at all."""
    m = _RESET_TIME_RE.search(text or "")
    return m.group(1).strip().rstrip(".") if m else None


def _tool_scope(tool: str) -> Optional[str]:
    return _scopes.scope_for_tool(tool)


def _system_for_tool(tool: str) -> Optional[str]:
    if any(w in str(tool).lower() for w in ("mac_", "macos", "screenshot")):
        return "Mac link"
    parts = str(tool).split("__")
    server = parts[1] if len(parts) >= 3 else (parts[0] if parts else "")
    return _TOOL_SYSTEM_NAMES.get(server)


def _denied_tools(status: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for item in status.get("denied") or []:
        tool = item.get("tool") if isinstance(item, dict) else item
        if tool:
            out.append(str(tool))
    return out


def _denied_label(status: Dict[str, Any]) -> str:
    """The owner-facing verb phrase for whatever was refused, from the scope(s)
    that own the denied tool(s). Falls back to a vague phrase when the tool
    belongs to no known scope (nothing real to name)."""
    scope_names: List[str] = []
    for tool in _denied_tools(status):
        sc = _tool_scope(tool)
        if sc and sc not in scope_names:
            scope_names.append(sc)
    if scope_names:
        # The short, re-sayable form: "act in Brightspace", never the parenthetical
        # detail ("...submit, post, mark complete)") -- a person asked to say this
        # phrase back ("let it <label>") must be able to say it whole.
        return schedprop.short_labels(scope_names)
    return "do part of this"


def _is_buffer_error(text: str) -> bool:
    low = text.lower()
    return "buffer size" in low or "exceeded maximum buffer" in low


def _is_timeout(text: str) -> bool:
    low = text.lower()
    return "timed out" in low or "timeout" in low


def _is_network_or_login(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in _NETWORK_WORDS) or any(w in low for w in _LOGIN_WORDS)


def is_usage_limit_failure(status: Dict[str, Any]) -> bool:
    """Whether a failed run's status classifies as a usage/session/rate-limit,
    quota, overload or exhausted-credit failure -- public so a caller deciding
    whether to suppress a repeat notice (item 7's "told once, not once per
    ask") does not need to reach into _classify."""
    return _classify(status) == "usage_limit"


def _classify(status: Dict[str, Any]) -> str:
    """One category for a failed run: 'usage_limit', 'buffer', 'timeout', 'refusal',
    'network', or 'other'. Order matters: usage_limit is checked first (an exhausted
    session has nothing to do with a buffer or a denied tool, even if the error text
    happens to also mention one), then a specific error signature (buffer, timeout)
    wins over a refusal or network guess even if denied/held also happen to be set.

    usage_limit/buffer/timeout are read from `error` alone when `status` is a live
    executor result (always has an "ok" key): executor.py only ever sets those three
    signatures in `error`, and its exception/asyncio.TimeoutError branches both leave
    final_status empty when they fire, so a genuine one is never missed this way. A
    live run that instead completed normally and explained itself in final_status --
    "the crm tool is rate-limited (429)", "the call to X timed out" -- is
    describing some OTHER system's limit, not Blatbot's own; scanning final_status
    for these words there mislabeled that case as Blatbot's own usage-limit outage
    and threw away the run's real explanation for a generic, often wrong, "try again
    after it resets" message. A persisted schedule-run record (store._schedule_run_from_row)
    has no "ok" and no "error" column at all -- schedules.py folds the original error
    into its stored final_status precisely because there is nowhere else to put it --
    so for that shape final_status is still scanned, same as before."""
    if status.get("quota_error"):
        return "usage_limit"
    error_text = str(status.get("error") or "")
    final_status_text = str(status.get("final_status") or "")
    combined = f"{error_text} {final_status_text}"
    usage_scan_text = error_text if "ok" in status else combined
    if _is_usage_limit(usage_scan_text):
        return "usage_limit"
    if _is_buffer_error(usage_scan_text):
        return "buffer"
    if _is_timeout(usage_scan_text):
        return "timeout"
    if _denied_tools(status) or status.get("held"):
        return "refusal"
    if _is_network_or_login(combined):
        return "network"
    return "other"


def failure_category(status: Dict[str, Any]) -> str:
    """Public name for _classify: one category for a failed run -- 'usage_limit',
    'buffer', 'timeout', 'refusal', 'network', or 'other'. Shared by every place
    that needs to tell a usage-limit failure apart from the rest (overview.py's
    Stuck collapsing, in particular), so there is exactly one classifier."""
    return _classify(status)


def usage_limit_reset_text(status: Dict[str, Any]) -> Optional[str]:
    """The reset time exactly as a usage-limit error gave it (e.g. "3:10pm
    (America/New_York)"), or None when the error named no reset time."""
    if status.get("reset_time"):
        return str(status["reset_time"])
    text = f"{status.get('error') or ''} {status.get('final_status') or ''}"
    return _reset_time(text)


def work_name(text: str, words: int = 5) -> str:
    """A short public name, never a copied prompt or reply wrapper."""
    from . import cleantext
    text = cleantext.clean_title(text)
    text = re.sub(r"^(?:please\s+)?(?:send me|show me|help me|can you|could you|i want you to)\s+", "", text, flags=re.I)
    text = re.sub(r"[\"“”`#]+", "", text)
    text = cleantext.whole_words(text, words).strip(" .:;!?-–—\"'")
    return text[:1].upper() + text[1:] if text else "Request"


# A closing "send an update when done" / "let me know when it's finished": it asks to be told when
# the work is finished. It is never a question about whether something is done (2026-12-15: "send
# update when doe" became a card titled "Is this done"). Typos in the last word are common.
_REPORT_BACK_RE = re.compile(
    r"[\s.,;:!-]*\b(?:(?:and|then)\s+)?(?:pls\s+|please\s+)?"
    r"(?:(?:send|give)\s+(?:me\s+)?(?:an?\s+)?(?:update|word|note)|let\s+me\s+know|tell\s+me|ping\s+me|"
    r"text\s+me|report\s+back|update\s+me|lmk)"
    r"(?:\s+(?:when|once|after)\s+(?:it'?s\s+|it\s+is\s+|you'?re\s+|you\s+are\s+)?\w+)?[\s.!]*$", re.I)
# The opening words of a question.
_QUESTION_OPEN_RE = re.compile(
    r"^(?:is|are|was|were|did|do|does|has|have|had|will|would|should|shall|am|what|why|how|when|where|who|"
    r"which|whose|any)\b", re.I)
# Words that open a plain instruction: "add the filters", "build the page".
_INSTRUCTION_VERBS = (
    "add", "build", "make", "create", "fix", "change", "update", "remove", "delete", "send", "draft", "write",
    "book", "schedule", "set", "find", "check", "look", "pull", "move", "rename", "ship", "deploy", "merge",
    "put", "give", "get", "show", "email", "text", "call", "reply", "forward", "cancel", "finish", "run",
    "open", "close", "turn", "start", "stop", "edit", "post", "share", "invite", "order", "pay", "file",
    "upload", "download", "export", "import", "sort", "filter", "clean", "redo", "rewrite", "replace",
    "implement", "refactor", "test", "review", "research", "summarize", "list", "track", "remind", "save")
_INSTRUCTION_RE = re.compile(
    r"(?:^|[.,;:!]\s*|\b(?:please|pls|can you|could you|would you|will you)\s+)(?:please\s+|pls\s+)?(?:"
    + "|".join(_INSTRUCTION_VERBS) + r")\b", re.I)
_PLEASE_RE = re.compile(r"\b(?:please|pls)\s+(?!no\b|don'?t\b|stop\b)[a-z]", re.I)
_LEAD_MENTION_RE = re.compile(r"^(?:@\w+[,:]?\s+)+")


def without_lead_mention(text: str) -> str:
    """The text without the @names it opens with ("@thebot draft the note" -> "draft the note"): in a group he
    addresses the bot by name first, and what he asks starts after it (2026-12-24: a plain instruction that opened
    with the bot's @name was not read as one and got a start card)."""
    out = _LEAD_MENTION_RE.sub("", str(text or "")).strip()
    return out or str(text or "").strip()


def own_words(message: str) -> str:
    """What the person wrote, on one line: no group note, no replied-to message, no image reading."""
    from . import ownertext
    from ..imagememory import NOTE_MARK
    raw = str(message or "").split(NOTE_MARK, 1)[0]
    raw, _ = ownertext.split_reply_block(ownertext.strip_group_tag(raw))
    return " ".join(_GROUP_TAG_RE.sub("", raw, count=1).split())


def without_report_back(text: str) -> str:
    """The text without a closing "send an update when done" (an ask to be told, not part of the work)."""
    out = _REPORT_BACK_RE.sub("", str(text or "")).strip()
    return out or str(text or "").strip()


def is_question_title(text: str) -> bool:
    """Whether a title is a question ("Is this done", "did it work?"). A request's title names the
    work; it is never a question."""
    t = " ".join(str(text or "").split()).strip(" \"'“”")
    if not t:
        return False
    t = re.sub(r"^(?:please\s+)?(?:can you|could you|would you|will you)\s+", "", t, flags=re.I)
    return t.endswith("?") or bool(_QUESTION_OPEN_RE.match(t))


def is_clear_instruction(message: str) -> bool:
    """Whether a message plainly asks for work ("please add X", "build the page", "do X and send an update
    when done"). Such a message from the owner is his request and runs; it never waits on a start card
    (decidegraph.finalize), which is only for a message that may or may not be asking for work."""
    text = without_lead_mention(own_words(message))
    if not text:
        return False
    work = without_report_back(text)
    if work != text and len(work.split()) >= 2:
        return True     # "... send update when done": he wants to hear back about work he just named
    if _PLEASE_RE.search(text):
        return True
    if is_question_title(text) and not re.match(r"^(?:can|could|would|will) you\b", text, re.I):
        return False
    return bool(_INSTRUCTION_RE.search(text))


def request_name(writer_title: Optional[str], message: str, task_title: Optional[str] = None) -> str:
    """The name of the work a request is for, used as its summary and its card's headline. In order:
    the task's own title when it is a short name, the writer's title for this turn, then a name from
    the message itself. Never a question (2026-12-15: a card read "Is this done" for "please add finer
    filters ... send update when done"), and never a linked task's older ask (a task titled by its
    long first message, a question with a teammate's ask after it)."""
    from . import cleantext
    task = " ".join(str(task_title or "").split())
    if task and not is_question_title(task) and len(task.split()) <= cleantext.TITLE_WORDS and len(task) <= 70:
        return task
    writer = cleantext.clean_text(" ".join(str(writer_title or "").split())).strip(" .")
    if writer and not is_question_title(writer):
        return writer
    text = without_report_back(own_words(message))
    text = re.sub(r"^(?:please\s+)?(?:can you|could you|would you|will you|i want you to)\s+", "", text, flags=re.I)
    text = re.sub(r"\b(?:please|pls)\s+", "", text, flags=re.I).strip()
    name = cleantext.clean_title(text)
    if name and not is_question_title(name):
        return name
    return work_name(text) if text else (task or "Request")


def failure_in_words(status: Dict[str, Any]) -> str:
    """A bounded cause from the failed system and error category, never an error dump."""
    category = _classify(status)
    cause_text = str(status.get("error") or status.get("final_status") or "")
    failed_tools = [status.get("failed_tool"), status.get("tool")] + re.findall(r"mcp__[\w-]+__[\w-]+", cause_text)
    candidates = [t for t in failed_tools if t] + list(reversed(status.get("tool_calls") or []))
    system = next((_system_for_tool(t) for t in candidates if _system_for_tool(t)), "")
    if not system and re.search(r"\bMac(?: link)?\b", cause_text, re.I):
        system = "Mac link"
    if category == "other" and _is_timeout(cause_text):
        category = "timeout"
    if category == "usage_limit":
        return "usage limit"
    if category == "buffer":
        return "input too large"
    if category == "timeout":
        return f"{system or 'Request'} timed out"
    if category == "refusal":
        return f"permission needed to {_denied_label(status)}"
    if category == "network":
        return f"{system or 'Service'} connection failed"
    error = str(status.get("error") or "")
    if "restart" in error.lower():
        return "interrupted by a restart"
    kind = re.search(r"\b([A-Z][A-Za-z]*(?:Error|Exception))\b", error)
    if kind:
        label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", kind[1]).lower()
        return f"{system + ': ' if system else ''}{label}"
    return f"{system + ' ' if system else ''}hit an error"


def next_step(status: Dict[str, Any]) -> str:
    """Actions are carried by buttons, never instructions in the message."""
    return ""


def failure_buttons(rid: int, status: Dict[str, Any]) -> list:
    if _classify(status) == "usage_limit":
        from .limithold import buttons
        return buttons()
    if status.get("timed_out") or owner_refused(status) or status.get("quota_fallback"):
        return []       # (the fallback caller's: held for the limit when it may run again, else never run again)
    # A run that stopped because no tool of its own can do the thing: the same run again cannot succeed, so no
    # Try again (2026-12-19: "none of my tools can delete Telegram messages", with a Try again under it).
    row = [] if no_capability(status) else [{"text": "Try again", "callback_data": f"follow:{rid}:retry"}]
    # When the message already is the run's own words there is nothing more to send.
    if has_partial_findings(status) and not run_own_explanation(status):
        row.append({"text": "Send what you have", "callback_data": f"follow:{rid}:partial"})
    if _classify(status) == "refusal":
        row.append({"text": f"Let it {_denied_label(status)}"[:60], "callback_data": f"follow:{rid}:allow"})
    return [row] if row else []


# A run's own closing words saying it has no tool for the thing ("None of my tools can delete ...", "no tool can
# ...", "I don't have a tool that ..."). Read only from the run's own explanation, never from an error.
_NO_CAPABILITY_RE = re.compile(
    r"\b(?:none of my tools|no tool(?:s)?(?: (?:i have|here|available|of mine))?(?: that)? (?:can|could|lets|will)"
    r"|(?:i|we) (?:do not|don't|have no) (?:have )?(?:a |any )?tools? (?:that|to|for|which) )", re.I)


def no_capability(status: Dict[str, Any]) -> bool:
    """Whether a failed run stopped because no tool it has can do what was asked: a structured mark on the status
    (no_capability), or the run's own explanation saying so. A retry of the same run cannot succeed."""
    if status.get("no_capability"):
        return True
    return bool(_NO_CAPABILITY_RE.search(run_own_explanation(status)))


def has_partial_findings(status: Dict[str, Any]) -> bool:
    """Whether the failed run left behind real narration worth offering, beyond
    the bare error itself."""
    final = str(status.get("final_status") or "").strip()
    return bool(final) and final != "(no status text)"


def run_own_explanation(status: Dict[str, Any]) -> str:
    """What a run said for itself when it stopped on its own: no exception, no
    limit -- it ran, could not go on, and explained. Its closing text, whole, with
    markdown marks and the STATUS line removed. "" otherwise. A run refused a tool
    that explained itself counts too: its words say what it could not reach and
    why, and are never swapped for a generic "permission needed" line (2026-12-19:
    a proof capture refused Read and Glob explained the whole state and he got
    "A request from 7:20 PM didn't go through")."""
    if status.get("error") or _classify(status) not in ("other", "refusal"):
        return ""
    final = str(status.get("final_status") or "").strip()
    if not final or final == "(no status text)":
        return ""
    lines = [ln for ln in final.splitlines() if not ln.strip().upper().startswith("STATUS:")]
    text = "\n".join(lines).strip()
    text = re.sub(r"[*_`#]+", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def owner_refused(status: Dict[str, Any]) -> bool:
    """True when the only thing that stopped the run is that the owner said no to a
    call he was asked about. That is his decision carried out, not a failure to fix."""
    denied = [d for d in (status.get("denied") or []) if isinstance(d, dict)]
    return bool(denied) and all(str(d.get("reason") or d.get("denied") or "") == f"{_OWNER_FIRST} refused" for d in denied)


def failure_message(summary: str, status: Dict[str, Any]) -> str:
    if status.get("timed_out"):
        return still_working_message()
    if _classify(status) == "usage_limit":
        from .limithold import notice_line
        return notice_line(usage_limit_reset_text(status))
    name = work_name(summary)
    if owner_refused(status):
        return f"{name}: skipped."
    own = run_own_explanation(status)
    if own:
        # The run itself stopped and said why (a name it could not match, a detail it needs). That
        # account is the answer; a generic "didn't go through — hit an error" hides it. This rule was
        # dropped on 2026-12-11 and a ten-second run that had explained itself reached a group as
        # "... didn't go through, hit an error." (2026-12-12). Restored.
        return own
    tries = int(status.get("tries") or 0)
    after = f" after {tries} tries" if tries > 1 else ""
    return f"{name} didn't go through{another_time(status.get('round'))}{after}: {failure_in_words(status)}."


def another_time(round_: Any) -> str:
    """What a failure he already heard of and asked to have tried again adds to its line, so the same sentence never
    reaches him twice: "" the first time, then " again", then the count."""
    n = int(round_ or 1)
    return "" if n < 2 else " again" if n == 2 else f" again, {n} times now"


def same_limit_message(status: Dict[str, Any]) -> str:
    from .limithold import notice_line
    return notice_line(usage_limit_reset_text(status))


def success_message(result: str) -> str:
    """The whole message for a finished request that succeeded: the result as
    is, without a leading 'Done.' when the result already reads as a sentence
    (starts capitalized, as the executor's own closing text normally does)."""
    text = (result or "").strip()
    if not text:
        return "Done."
    if text[0].isupper():
        return text
    return f"Done. {text}"


def still_here_line() -> str:
    """Said when neither reading of a direct message of his had words for him (gate/understand.py): one plain line,
    the instance's own (private/wording.yaml, `still_here`) or this one."""
    line = " ".join(str(_private("wording", "still_here", "Got it, I'm here.") or "").split())
    return line or "Got it, I'm here."


# What the floor under every direct message says when nothing else was said (gate/dmfloor.py), by what happened:
# the message was taken in and is still being worked on or waits on the owner; the turn ended with no words and
# nothing in hand; a request from it ended done, failed, stopped, declined or timed out. The instance's own lines
# (private/wording.yaml, `dm_floor`: a mapping of these keys) replace any of them.
DM_FLOOR_LINES = {
    "taken": "Got it. I'll come back to you on this.",
    "nothing": "Got your message.",
    "done": "Done. There was nothing more to report on that.",
    "failed": "I couldn't get that done.",
    "stopped": "That was stopped before it finished.",
    "declined": "I can't help with that one.",
    "expired": "That ran out of time before it could be done.",
}


def dm_floor_line(kind: str) -> str:
    own = _private("wording", "dm_floor", {}) or {}
    line = " ".join(str((own.get(kind) if isinstance(own, dict) else "") or DM_FLOOR_LINES.get(kind) or "").split())
    return line or DM_FLOOR_LINES["nothing"]


def still_working_message() -> str:
    """Said (never texted) when a run is taking longer than the live-call budget:
    the real answer still follows by text once the run actually finishes."""
    return "Still working on that one. I'll text you the answer."


# ---------------------------------------------------------------------------
# A message arriving while a request is still running: "is it working?" gets a
# status line built here, in code, never a model call; anything else keeps the
# existing follow-up behaviour but with a fixed line instead of a promise.
# ---------------------------------------------------------------------------

_FIXED_PROGRESS_PHRASES = {
    "are you working on this", "are you working on it", "status", "how's it going",
    "hows it going", "did you start", "any update", "any updates",
}
# A verb that names a new ask: a question-mark message built around one of these is
# a new request, not a progress check, even without a fixed phrase match.
_NEW_TASK_VERBS = (
    "book", "schedule", "send", "email", "text", "call", "cancel", "find", "look up",
    "set up", "create", "add", "remove", "delete", "move", "update", "change", "buy",
    "order", "pay", "write", "draft", "check on",
)


def is_fixed_progress_phrase(body: str) -> bool:
    """Whether `body` is one of the fixed, unambiguous progress phrases ("status",
    "any update?", ...) -- never the looser "ends in a question mark" guess
    is_progress_question also makes. Used once nothing is running any more: after
    a request has already finished, a short question-shaped message is just as
    likely to be a genuinely new ask ("when is it?", "actually 7?") as a check-in,
    so only an explicit, fixed phrase is read as "about the thing that just
    finished" -- the loose guess stays scoped to the one place it is safe: while
    a request is actually running and nothing else could be meant."""
    raw = (body or "").strip()
    if not raw:
        return False
    return raw.rstrip("?!. ").lower() in _FIXED_PROGRESS_PHRASES


def is_progress_question(body: str) -> bool:
    """Whether an inbound message, arriving while a request runs, is asking about
    progress rather than giving a new instruction. Code-only, on purpose: no model
    call decides this."""
    raw = (body or "").strip()
    if not raw:
        return False
    bare = raw.rstrip("?!. ").lower()
    if bare in _FIXED_PROGRESS_PHRASES:
        return True
    if raw.endswith("?") and not any(v in bare for v in _NEW_TASK_VERBS):
        return True
    return False


NOT_PROMISING_FOLLOWUP = "Noted. I will pick that up when this finishes."
# Said when a message that arrives while a request runs is handed to that running request.
STEER_ACK = "Got it, adding that."
# What the running request is told when it receives such a message.
def steer_note(sender_name: str, body: str) -> str:
    who = (sender_name or "The person who asked").strip()
    return (f"{who} sent this while you were working on the request above. It is part of the same "
            f"task: carry on and take it into account. It does not widen what you are allowed "
            f"to use; if it needs a tool you were not given, say so in your result.\n\n{body}")

def steered_additions(req: Any, texts: List[str]) -> str:
    """What a retry of `req` must carry besides its prompt: each message the run accepted as an
    addition while it ran (steer_note, the way the run itself was told), "" when there is none
    or the prompt already has it (a message merged into the request before it started)."""
    prompt = getattr(req, "prompt", "") or ""
    notes = []
    for text in texts:
        body = schedprop.strip_group_tag(text).strip()
        if body and body not in prompt:
            notes.append(steer_note(getattr(req, "sender_name", ""), body))
    return "\n\n" + "\n\n".join(notes) if notes else ""


def steered_words(texts: List[str]) -> str:
    """The same additions as the person's own words, set after a failed run's partial findings."""
    bodies = [schedprop.strip_group_tag(t).strip() for t in texts]
    bodies = [b for b in bodies if b]
    return "\n\n" + "\n".join("You added: " + b for b in bodies) if bodies else ""


_STOP_WORDS = r"(?:no+|stop|cancel|abort|nvm)"
# The ways he actually says it (2026-11-18: two short stop requests
# were filed as follow-ups while the run carried on). Whole message only, with
# his name for the assistant and a please allowed around it.
_STOP_SAID = (r"(?:no+|nope|nah|stop|stop it|stop that|stop this|stop doing that|stop now|cancel|cancel it|"
              r"cancel that|abort|nvm|never ?mind|forget it|forget that|drop it|quit|quit it|shut up|"
              r"be quiet|quiet|hush|enough|not now|not you|"
              r"(?:no+,? |nope,? |nah,? |please )?(?:do ?n[o']?t|dno'?t|dont) (?:do )?(?:that|this|it)|"
              r"(?:no+|nope|nah),? stop(?: it| that)?)")
_STOP_PLAIN_RE = re.compile(
    rf"^\s*(?:(?:hey |ok |okay )?blatbot[,:]?\s+)?(?:please\s+)?{_STOP_SAID}(?:\s+please)?(?:[,]?\s+blatbot)?\s*[.!]*\s*$",
    re.I)
# "blatbot ...", "@blatbot ...", any handle that ends in the name ("@my_blatbot ..."), with up
# to three short words before it ("hey ok blatbot ...").
_ADDRESSED_RE = re.compile(r"^\s*(?:[\w']{1,8}[,\s]+){0,3}@?\w*blatbot\b[,:]?\s+\S", re.I)


def addressed_to_assistant(body: str) -> bool:
    """He opened the message with the assistant's name: it is for the assistant, not
    for someone else in the room."""
    return bool(_ADDRESSED_RE.match(str(body or "")))


def steered_line(request_id: int, sent: List[str]) -> str:
    """He sent a new instruction while a request was running: that one is stopped and
    the new message is what gets done."""
    sent = _sent_names(sent)
    if sent:
        return (f"Stopped and switching to this. Already sent before the stop: "
                f"{'; '.join(sent)}.")
    return f"Stopped and switching to this."
_STOP_ID_AFTER_RE = re.compile(rf"^\s*#\s*(\d+)\s*[,:]?\s*{_STOP_WORDS}\s*[.!]*\s*$", re.I)
_STOP_ID_BEFORE_RE = re.compile(rf"^\s*{_STOP_WORDS}\s*#\s*(\d+)\s*[.!]*\s*$", re.I)


def parse_stop(body: str) -> tuple:
    """The owner telling a running request to stop, by code only. Returns (matched, id):
    a plain "no" / "stop" / "cancel" / "abort" / "nvm" (any case, optional
    punctuation) gives (True, None); "#520 no" or "stop #520" gives (True, 520);
    anything else (False, None)."""
    text = str(body or "")
    m = _STOP_ID_AFTER_RE.match(text) or _STOP_ID_BEFORE_RE.match(text)
    if m:
        return True, int(m.group(1))
    if _STOP_PLAIN_RE.match(text):
        return True, None
    return False, None


def parallel_stop_choice(summaries: List[str]) -> str:
    """Asked when a stop cannot be tied to one of several running requests. No ids."""
    return "Which one should I stop: " + ", or ".join(s.strip().rstrip(".") for s in summaries if s) + "?"


def parallel_progress_line(request_id: int, summary: str, progress: str) -> str:
    # The progress text already names the work; no ids.
    return progress


def _sent_names(sent: List[str]) -> List[str]:
    """What already went out, with any raw chat id left in it (a tool's own send records
    its target as given) read as "someone"."""
    uuid = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
    return [uuid.sub("someone", str(s)) for s in sent or []]


def stopped_line(request_id: int, sent: List[str]) -> str:
    """The one line the owner gets when a request is stopped."""
    sent = _sent_names(sent)
    if sent:
        return f"Stopped. Already sent before the stop: {'; '.join(sent)}."
    return f"Stopped. Nothing had been sent."


def stopped_work_line(title: str, sent: List[str]) -> str:
    """The one line for a stop: what was stopped, and what had already gone to someone else."""
    name = re.sub(r"^(@\w+[\s,:]+)+", "", " ".join(str(title or "").split())).strip(" .")    # not the handle he called it by
    head = f"Stopped: {name[:1].lower() + name[1:] if name[1:2].islower() else name}." if name else "Stopped."
    sent = _sent_names(sent)
    return f"{head} Already sent before the stop: {'; '.join(sent)}." if sent else f"{head} Nothing had been sent."


def ask_stop_line(request_id: int) -> str:
    return "Stop this work?"


def progress_status_line(started_at: float, latest_step: Optional[str], summary: str) -> str:
    """'Yes. Started <time>, <latest step>.' -- the latest step from the run's own
    recorded tool calls when any are available, else 'still working on <summary>'."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    started = datetime.fromtimestamp(started_at, ZoneInfo("America/New_York")).strftime("%-I:%M %p")
    step = latest_step or f"still working on {summary}"
    return f"Yes. Started {started}, {step}."


def latest_step_from_tool_calls(tool_calls: Optional[List[str]]) -> Optional[str]:
    """What a running request is doing, in plain words, from its last tool calls (STEPS); None when none of them is one
    that can be said plainly, and the caller then says only that it is still on it. Never a tool's name (the owner got
    "now working on memory episodes", 2026-12-23)."""
    for call in reversed([str(c) for c in tool_calls or []][-4:]):
        for pattern, said in _STEPS:
            if pattern.search(call):
                return said
    return None


# What a tool call is, said as what is being done; the first that matches. A call that matches none is not said.
_STEPS = tuple((re.compile(p, re.I), said) for p, said in (
    (r"(?:draft|send|reply)_?\w*(?:gmail|mail|message)|(?:gmail|mail)_?\w*(?:draft|send|reply)", "writing an email"),
    (r"gmail|_mail_|mail_messages|inbox", "reading your email"),
    (r"calendar|get_events|manage_event|freebusy", "looking at your calendar"),
    (r"change_code|start_agent", "having the code changed"),
    (r"code_(?:read|search|log)|__github|pull_request|repo", "reading the code"),
    (r"memory|episode|remember|knowledge", "looking through what we have said before"),
    (r"sheet|spreadsheet", "working in a spreadsheet"),
    (r"(?:^|_)(?:doc|docs|document)(?:_|$)|slides|deck", "working on a document"),
    (r"drive|dropbox|stored_file|(?:^|_)files?(?:_|$)", "looking through your files"),
    (r"telegram|imessage|whatsapp|(?:^|_)sms(?:_|$)", "reading your messages"),
    (r"websearch|webfetch|web_|browser|playwright", "looking on the web"),
    (r"granola|meeting|transcript", "reading your meeting notes"),
    (r"legal|policy_manual|uscis", "reading the law"),
))



# ---------------------------------------------------------------------------
# "try again" / "send what you have", said about a request that just failed.
# Recognizing the words and building the reply text live here; re-creating the
# request itself is `GateSessionManager.retry_request` in manager.py (it needs
# the store), since this module stays a pure-text module with no store access.
# ---------------------------------------------------------------------------

_TRY_AGAIN_PHRASES = {"try again", "try it again", "retry", "please try again", "run it again"}
_SEND_WHAT_YOU_HAVE_PHRASES = {
    "send what you have", "send me what you have", "share what you have",
    "give me what you have",
}

RETRY_WINDOW_HOURS = 12


def is_try_again(body: str) -> bool:
    return (body or "").strip().rstrip("?!. ").lower() in _TRY_AGAIN_PHRASES


def is_send_what_you_have(body: str) -> bool:
    return (body or "").strip().rstrip("?!. ").lower() in _SEND_WHAT_YOU_HAVE_PHRASES


# A small fixed list, whole-message match: the owner granting blanket permission
# for whatever the currently failed/running request needs, never a standing grant
# (see GateSessionManager._handle_blanket_permission in manager.py).
_EVERYTHING_PHRASES = {
    "you have my permission for everything",
    "you have my personal permission for everything",
    "you have permission for everything",
    "do whatever you need",
    "you're allowed to do all of it",
    "you are allowed to do all of it",
    "full permission",
    "go ahead with everything",
}


def is_blanket_permission(body: str) -> bool:
    return (body or "").strip().rstrip("?!. ").lower().replace("’", "'") in _EVERYTHING_PHRASES


def denied_scopes(status: Dict[str, Any]) -> List[str]:
    """Scope names behind each tool a failed run's status denied, de-duplicated --
    what "let it <label>" (item 3) and a blanket grant (item 4) narrow to when
    nothing more specific is named."""
    out: List[str] = []
    for tool in _denied_tools(status):
        sc = _tool_scope(tool)
        if sc and sc not in out:
            out.append(sc)
    return out


def within_retry_window(failed_at: Optional[float], now: float, hours: float = RETRY_WINDOW_HOURS) -> bool:
    """Whether a failure notice sent at `failed_at` is still within the window a
    "try again" or "send what you have" reply to it is honored."""
    if not failed_at:
        return False
    return 0 <= (now - failed_at) <= hours * 3600


def send_what_you_have_text(status: Dict[str, Any]) -> str:
    """The failed run's final status text, in full -- never summarized, never
    re-worded. The one place this module intentionally returns raw run text,
    because the person explicitly asked to see it."""
    text = str(status.get("final_status") or status.get("raw") or status.get("summary") or "").strip()
    return text or "There is nothing more to send; the run left no findings."


# ---------------------------------------------------------------------------
# Naming a request to the owner, and building a plain fallback title/summary
# for one, from a raw inbound message or an already-created request.
#
# A live phone call hands a request off with its whole transcript as
# original_message (build_delegation_query in live.py) -- a preamble, prior
# turns for context, then "What was just said (act on this):" followed by the
# caller's and Blatbot's own lines. Nothing here ever shows that preamble, a
# "blatbot:" line, a phone number, or text force-cut by length: when there is
# no real summary yet, the caller's own words stand in for one.
# ---------------------------------------------------------------------------

_HANDOFF_PREFIXES = ("live phone call with",)
_WHAT_WAS_SAID_MARKER = "What was just said (act on this):"
_CALLER_PREFIX = "caller:"


def _is_handoff_shaped(summary: str) -> bool:
    return (summary or "").strip().lower().startswith(_HANDOFF_PREFIXES)


def _is_cut_of(summary: str, original: str) -> bool:
    """Whether `summary` looks like a hard character slice of `original` rather
    than a real summary someone wrote: a strict, shorter prefix that does not
    end on a sentence boundary and stops mid-word (the next character in the
    source is itself a word character). A short summary that genuinely ends a
    sentence, or that just happens to be a prefix followed by a space or
    punctuation, is never flagged."""
    summary = (summary or "").strip()
    original = (original or "").strip()
    if not summary or not original or summary == original or len(summary) >= len(original):
        return False
    if not original.startswith(summary):
        return False
    if summary[-1:] in ".!?":
        return False
    next_char = original[len(summary):len(summary) + 1]
    return next_char.isalnum() or next_char == "'"


def caller_lines(transcript: str) -> List[str]:
    """The caller's own words from a voice hand-off transcript: every "caller:"
    line under "What was just said (act on this):", or every "caller:" line in
    the whole transcript when that section is missing. Never a "blatbot:" line,
    never the preamble above it."""
    text = transcript or ""
    if _WHAT_WAS_SAID_MARKER in text:
        text = text.split(_WHAT_WAS_SAID_MARKER, 1)[1]
    out: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.lower().startswith(_CALLER_PREFIX):
            said = line[len(_CALLER_PREFIX):].strip()
            if said:
                out.append(said)
    return out


# The routing tag the bridge puts in front of a group message ("[telegram group:
# <room> | from: <name> | your reply goes to ...]"). Context for the model, never
# part of what the request is called.
_GROUP_TAG_RE = re.compile(r"^\s*\[(?:telegram|imessage|sms|whatsapp) group:[^\]]*\]\s*")


def fallback_title_from_message(message: str) -> str:
    """A plain task/request title built in code from a raw inbound message,
    never cut by length: the caller's own words when the message is a voice
    hand-off transcript (see caller_lines), else the message itself,
    whitespace-collapsed and whole, without the bridge's group tag."""
    from . import ownertext
    from ..imagememory import NOTE_MARK
    message = (message or "").split(NOTE_MARK, 1)[0]   # the image reading is for judges, not a title
    text = " ".join(_GROUP_TAG_RE.sub("", ownertext.strip_group_tag(message or ""), count=1).split())
    if _is_handoff_shaped(text):
        lines = caller_lines(message)
        if lines:
            return " ".join(lines)
        return "a phone call"
    return text or "Untitled task"


def looks_like_fallback_title(title: Optional[str], message: str) -> bool:
    """Whether `title` is still exactly the code-built fallback above (never a
    real title a person or the router wrote), so a better title found later is
    free to replace it."""
    if title in (None, "", "Untitled task"):
        return True
    return title == fallback_title_from_message(message)


def _call_time_text(created_at: Any, timezone_name: str = "America/New_York") -> str:
    """"10:12 AM" for a call today, "Oct 13, 10:12 AM" otherwise; "" when unknown."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(timezone_name)
        at = datetime.fromtimestamp(float(created_at), tz)
    except (TypeError, ValueError, OSError):
        return ""
    clock = at.strftime("%I:%M %p").lstrip("0")
    if at.date() == datetime.now(tz).date():
        return clock
    return f"{at.strftime('%b')} {at.day}, {clock}"


_MAX_TITLE_LEN = 80


def is_call_request(req: Any) -> bool:
    """Whether `req` came from a phone call: its mode is voice, or its
    original message is a call hand-off (see _is_handoff_shaped). Either
    one is enough -- a call request is never named by its summary, whatever
    that summary says, because the summary of a call is often a speech
    transcript."""
    mode = str(getattr(req, "mode", "") or "")
    original = (getattr(req, "original_message", "") or "").strip()
    return mode == "voice" or _is_handoff_shaped(original) or _is_handoff_shaped(
        (getattr(req, "summary", "") or "").strip())


def _call_title(req: Any) -> str:
    when = _call_time_text(getattr(req, "created_at", None))
    return f"the request from the {when} call" if when else "the request from a call"


def _non_call_title(summary: str, created_at: Any) -> str:
    """A plain title for a non-call request's summary: the summary itself
    when it is short and a single sentence; otherwise its first sentence
    alone, if that sentence is 80 characters or fewer; otherwise a request
    is named by when it was asked rather than cut mid-sentence."""
    text = summary.strip()
    sentences = [s for s in _SENTENCE_PIECE_RE.split(text) if s.strip()]
    one_sentence = len(sentences) <= 1
    if len(text) <= _MAX_TITLE_LEN and one_sentence:
        return text
    first = (sentences[0].strip() if sentences else text)
    if first and len(first) <= _MAX_TITLE_LEN:
        return first
    when = _call_time_text(created_at)
    return f"a request from {when}" if when else "a request"


_SENTENCE_PIECE_RE = re.compile(r"(?<=[.!?])\s+")


def call_time_text(created_at: Any, timezone_name: str = "America/New_York") -> str:
    """Public wrapper for _call_time_text: "10:12 AM" for today, "Oct 13,
    10:12 AM" otherwise, "" when unknown. Used wherever a call is named by
    when it happened outside of a single request's own title (overview.py's
    usage-limit Stuck/Done-today collapsing, in particular)."""
    return _call_time_text(created_at, timezone_name)


def plain_title(store: Any, req: Any) -> str:
    """The request named to the owner, anywhere a request is named (overview
    rows, failure/success messages, the progress reply): a call request is
    always named by when it was asked (see is_call_request), whatever its
    summary says, because a speech transcript is never a title. A non-call
    request is named by its own summary when that already reads as plain
    text (see _non_call_title); a long or multi-sentence summary is named
    by its first sentence alone, or by when it was asked when even that
    sentence runs long -- never cut mid-sentence.

    `store` is accepted for parity with the rest of the console's
    contact-aware wording (and in case a future hand-off shape ever needs a
    contact lookup); plain_title itself never needs one; it only ever reads
    the caller's own spoken words or the request's own summary."""
    status = getattr(req, "status", None) or {}
    parent_id = status.get("action_parent_id") if isinstance(status, dict) else None
    if parent_id and store is not None and int(parent_id) != int(getattr(req, "id", 0) or 0):
        # A step of the assistant's own making (a capture of a build's proof, an offered action): named by the
        # work it is part of, never "a request from <time>" (he made no request then).
        try:
            parent = store.get_request(int(parent_id))
        except Exception:  # noqa: BLE001
            parent = None
        if parent is not None and not (getattr(parent, "status", None) or {}).get("action_parent_id"):
            work = plain_title(store, parent)
            if status.get("proof_capture"):
                return f"The proof for {work[:1].lower() + work[1:] if work[:2] != work[:2].upper() else work}"
            return work
    if is_call_request(req):
        return _call_title(req)
    summary = (getattr(req, "summary", "") or "").strip()
    original = (getattr(req, "original_message", "") or "").strip()
    if summary and not _is_cut_of(summary, original):
        return _non_call_title(summary, getattr(req, "created_at", None))
    # No usable summary at all: fall back to the call-shaped naming so a
    # request with nothing better named still gets a plain, whole title.
    return _call_title(req)


_CHANGING_TOOL_RE = re.compile(r"(^|_)(create|update|delete|manage|remove|write)(_|$)")


# The owner's standing rule for anything Blatbot writes to a person: no em dashes.
# The writers are told so; this is the floor under them, applied once at the
# send boundary (manager.send and the three send tools) so a dash that slips
# through a model never reaches a subject line or a text.
_DASH_LEAD_RE = re.compile(r"(?m)^([ \t]*)[\u2014\u2015][ \t]*")      # "— Blatbot" sign-off
_DASH_TAIL_RE = re.compile(r"(?m)[ \t]*[\u2014\u2015][ \t]*$")        # a dangling dash at line end
_DASH_MID_RE = re.compile(r"[ \t]*[\u2014\u2015][ \t]*")               # "check — results"
_EN_DASH_SPACED_RE = re.compile(r"[ \t]+\u2013[ \t]+")                  # " – " used as an em dash
_DOUBLE_PUNCT_RE = re.compile(r", ([,.;:!?])")


def plain_dashes(text: str) -> str:
    """The same text with every em dash written out as ordinary punctuation:
    a comma mid-sentence, a hyphen at the start of a line (a sign-off),
    nothing at the end of one. An en dash between words with spaces round it
    is the same mark in disguise and gets the same treatment; one inside a
    range (9–5, 2024–25) is left alone."""
    if not text or not any(ch in text for ch in "\u2014\u2015\u2013"):
        return text
    out = _DASH_LEAD_RE.sub(r"\1- ", text)
    out = _DASH_TAIL_RE.sub("", out)
    out = _DASH_MID_RE.sub(", ", out)
    out = _EN_DASH_SPACED_RE.sub(", ", out)
    return _DOUBLE_PUNCT_RE.sub(r"\1", out)


def truly_read_only(scope: str) -> bool:
    """A scope the registry marks `read` whose tools also cannot change anything.
    Some `read` scopes carry a create/update/manage tool (contacts, the calendars);
    a blanket "permission for everything" never adds those on its own."""
    from .scopes import READ_SCOPES, SCOPES
    if scope not in READ_SCOPES:
        return False
    tools = [t.rsplit("__", 1)[-1] for t in (SCOPES.get(scope) or {}).get("tools") or []]
    return not any(_CHANGING_TOOL_RE.search(t) for t in tools)


# ---------------------------------------------------------------------------
# Access and room-mode lines (accesscmd.py, the admin_* host tools, the "blatbot
# mode ..." command, and the console's person panel). Each states the resulting
# state, never the action, so a change, a repeat of it, and a read-back all read
# the same; "(was ...)" appears only when this very message changed something.
# Scopes are always named by their registry label, never their id.
# ---------------------------------------------------------------------------

NO_ROLE = "no role"
ASKS_FIRST = "asks you before doing anything"
COMMANDER_NOT_FROM_CHAT = "Commander stays with you alone; that does not change from chat."
ABILITY_UNKNOWN = "I can't tell which access that is."
MODE_UNKNOWN = "The modes are natural, mention and silent."

MODE_MEANING = {
    "natural": "speaks when it judges a message is for it",
    "mention": "speaks only when named",
    "silent": "never speaks",
}


def _and_list(items: List[str], joiner: str = "and") -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} {joiner} {items[1]}"
    return ", ".join(items[:-1]) + f", {joiner} " + items[-1]


def _registry_order(scopes: Any) -> List[str]:
    held = set(scopes or [])
    return [s for s in _scopes.SCOPES if s in held] + sorted(s for s in held if s not in _scopes.SCOPES)


def access_can_text(scopes: Any) -> str:
    """What a person may do without asking the owner, by label: "can look up and manage
    the club calendar", or ASKS_FIRST when that is nothing."""
    ordered = _registry_order(scopes)
    return ("can " + schedprop.labels(ordered)) if ordered else ASKS_FIRST


def access_line(name: str, roles: List[str], scopes: Any, *, old_roles: Optional[List[str]] = None,
                old_scopes: Any = None) -> str:
    """"Sam Rivera: teammate (was general); can look up the CRM."
    old_roles/old_scopes are what held before this message; equal (or None) means
    nothing changed and no "(was ...)" is added, so asking again reads the same."""
    role_text = _and_list(list(roles)) or NO_ROLE
    line = f"{name}: {role_text}"
    roles_changed = old_roles is not None and list(old_roles) != list(roles)
    if roles_changed:
        line += f" (was {_and_list(list(old_roles)) or NO_ROLE})"
    line += "; " + access_can_text(scopes)
    if not roles_changed and old_scopes is not None:
        before, after = set(old_scopes or []), set(scopes or [])
        added, removed = _registry_order(after - before), _registry_order(before - after)
        if not before and added:
            line += " (was nothing without asking)"
        elif added or removed:
            parts = (["new: " + schedprop.labels(added)] if added else []) + \
                    (["removed: " + schedprop.labels(removed)] if removed else [])
            line += " (" + "; ".join(parts) + ")"
    return line + "."


def commander_line(name: str) -> str:
    return f"{name}: commander; full control."


def commander_fixed(name: str) -> str:
    return f"{name}: commander; full control. That does not change from chat."


def person_not_found(text: str) -> str:
    name = ' '.join(str(text or '').split())
    return f"No one called {name} is in People yet." if name else "Who is that for?"


def person_ambiguous(text: str, names: List[str]) -> str:
    return f"Which {' '.join(str(text or '').split())}: {_and_list(sorted(names), 'or')}?"


def role_unknown(text: str, roles: List[str]) -> str:
    return (f"There is no role called {' '.join(str(text or '').split())}. "
            f"The roles are {_and_list(sorted(roles))}.")


def who_has_line(subject: str, holders: List[str]) -> str:
    """"Look up and manage the club calendar: Alex Kim and Sam Rivera." --
    everyone but the owner himself, who always has full control."""
    subject = " ".join(str(subject or "").split())
    subject = subject[:1].upper() + subject[1:]
    names = sorted({h for h in holders if h})
    return f"{subject}: {_and_list(names) if names else 'nobody but you'}."


def chat_not_found(text: str) -> str:
    return f"I could not find a group chat called {' '.join(str(text or '').split())}."


def mode_line(title: str, mode: str, *, old_mode: Optional[str] = None, default: bool = False) -> str:
    """"Weekend Hikers: mention, speaks only when named (was natural)." """
    line = f"{' '.join(str(title or 'This chat').split())}: {mode}, {MODE_MEANING.get(mode, mode)}"
    if default:
        line += " (the default)"
    if old_mode is not None and old_mode != mode:
        line += f" (was {old_mode})"
    return line + "."


NO_GROUP_CHATS = "I am not in any group chats yet."


def mode_all_line(count: int, mode: str) -> str:
    """"All 12 group chats: mention, speaks only when named." """
    return f"All {count} group chats: {mode}, {MODE_MEANING.get(mode, mode)}."


def mode_list(groups: List[Dict[str, Any]], only: str = "") -> str:
    """Every group chat by its mode, one line per mode: "mention: Chat A, Chat B"."""
    lines = []
    for mode in ("natural", "mention", "silent"):
        if only and mode != only:
            continue
        titles = [" ".join(str(g.get("title") or "").split()) for g in groups if g.get("response_mode") == mode]
        if titles:
            lines.append(f"{mode}: {', '.join(titles)}")
    if lines:
        return "\n".join(lines)
    return f"No group chats are on {only}." if only else NO_GROUP_CHATS


def setting_value_text(value: Any, kind: str = "") -> str:
    """A setting's value the way a person says it: on/off, 0.6 (never 0.60 or 1.0
    for 1), or the text itself, "blank" when empty."""
    if kind == "bool" or isinstance(value, bool):
        return "on" if value in (True, "1", "true", "on", 1) else "off"
    if kind == "number" or isinstance(value, (int, float)):
        try:
            f = float(value)
        except (TypeError, ValueError):
            return str(value)
        return str(int(f)) if f == int(f) else f"{f:g}"
    text = " ".join(str(value if value is not None else "").split())
    if kind == "choice" and text in _CHOICE_WORDS:
        return _CHOICE_WORDS[text]
    return text or "blank"


# A channel choice the way it is said ("Where updates arrive: Telegram (was iMessage).").
_CHOICE_WORDS = {"telegram": "Telegram", "imessage": "iMessage", "same": "same as updates"}


def setting_line(label: str, value: Any, kind: str = "", *, old_value: Any = None, changed: bool = False,
                 restart: bool = False) -> str:
    """"Bar for speaking in a group unprompted: 0.6 (was 0.45)." on a change, the same
    line without "(was ...)" when asked or already so. A knob the service reads only at
    start says so, on the change only."""
    now = setting_value_text(value, kind)
    line = f"{label}: {now}"
    if changed:
        before = setting_value_text(old_value, kind)
        if before != now:
            line += f" (was {before})"
            if restart:
                line += "; takes effect after a restart"
    return line + "."


def setting_unknown(text: str) -> str:
    return f"I don't have a setting called {' '.join(str(text or '').split())}. Ask for my settings to see them all."


def setting_refused(label: str, why: str) -> str:
    return f"{label}: unchanged; {why}."


def schedule_line(title: str, state_text: str, *, was: Optional[str] = None) -> str:
    """"Digest monitor: every 4 hours, next 4:24 AM." or "Digest monitor:
    paused (was running)." -- the schedule's state, the same line whether it was
    just changed or merely asked about; "(was ...)" only on a real change."""
    line = f"{' '.join(str(title or '').split())}: {state_text}"
    if was and was != state_text:
        line += f" (was {was})"
    return line + "."


# ---------------------------------------------------------------------------
# Guides and admin replies (admincmd.py): the console's pages, in chat. A guide is
# one line saying what the area is, the values that matter now, and the exact
# phrases to type, one per line. Every phrase shown here is checked by a test to be
# understood by admincmd.match() or accesscmd.match(), so a guide can never offer
# something that does not work. Plain words only: never a setting key or scope id.
# ---------------------------------------------------------------------------

GUIDE_INTRO = {
    "overview": "I can change anything the web console can, from here. Pick an area and I will show you what is set now and what to type.",
    "settings": "Settings are how I behave: when I speak up, what I ask you first, and which models I use.",
    "roles": "Roles decide what people can do without asking you. Each person holds one or more roles.",
    "schedules": "Schedules are the jobs I run on my own, like a daily check or a weekly summary.",
    "groups": "Group chats are the rooms I am in. Each one has a mode that says how freely I speak there.",
    "people": "People is the list of everyone I know, with the emails, numbers and handles I reach them on.",
    "requests": "Requests are things I am waiting on you to approve, and things that failed and can be retried.",
}

GUIDE_AREAS = ["settings", "roles", "schedules", "groups", "people", "requests"]


def guide(area: str, state: List[str], examples: List[str]) -> str:
    """The reply to "settings" / "roles" / ...: what the area is, what is set now, and
    the exact phrases to type, one per line."""
    parts = [GUIDE_INTRO.get(area, GUIDE_INTRO["overview"])]
    if state:
        parts.append("\n".join(state))
    if examples:
        parts.append("Type any of these:\n" + "\n".join(examples))
    return "\n\n".join(parts)


def guide_overview(examples: List[str]) -> str:
    return guide("overview", [], examples)


def undo_line(phrase: str) -> str:
    return f'To undo: {phrase}'


def setting_allowed_text(row: Dict[str, Any]) -> str:
    """What a setting accepts, in words: "a number from 0 to 1", "on or off", "one of
    opus, sonnet or haiku", "any text"."""
    kind = row.get("kind") or ""
    if kind == "bool":
        return "on or off"
    if kind == "number":
        lo, hi = row.get("min"), row.get("max")
        if lo is not None and hi is not None:
            return f"a number from {setting_value_text(lo, 'number')} to {setting_value_text(hi, 'number')}"
        return "a number"
    if kind == "choice":
        return "one of " + _and_list(list(row.get("choices") or []), "or")
    return "any text"


def setting_invalid(label: str, row: Dict[str, Any], example: str) -> str:
    """A value the setting does not accept: what it takes, and the phrase to type."""
    return f"{label} takes {setting_allowed_text(row)}."


def setting_unknown_guided(text: str) -> str:
    return f"I don't have a setting called {' '.join(str(text or '').split())}."


def role_line(name: str, scopes: Any, members: int, *, created: bool = False, old_scopes: Any = None) -> str:
    """"interns: asks you before doing anything; nobody holds it (new role)." The role's
    state now; "(new role)" or "(was ...)" appear only on the message that changed it."""
    who = "nobody holds it" if members == 0 else (f"{members} person holds it" if members == 1
                                                   else f"{members} people hold it")
    line = f"{name}: {access_can_text(scopes)}; {who}"
    if created:
        line += " (new role)"
    elif old_scopes is not None and set(old_scopes or []) != set(scopes or []):
        before = access_can_text(old_scopes)
        line += f" (was: {before})"
    return line + "."


def role_name_invalid(text: str) -> str:
    return "What should the role be called?"


def role_name_taken(name: str) -> str:
    return f"There is already a role called {name}."


def schedules_global_line(paused: bool, *, was: Optional[bool] = None) -> str:
    """"Every schedule is paused (was running)." Same line when asked again, without "(was)"."""
    line = "Every schedule is paused" if paused else "Every schedule is running"
    if was is not None and was != paused:
        line += " (was " + ("paused" if was else "running") + ")"
    line += "."
    if was is not None and was != paused:
        line += "\n" + undo_line("resume every schedule" if paused else "pause every schedule")
    return line


# ---------------------------------------------------------------------------
# Holds and the people / roles / requests replies (admincmd.py, second slice)
# ---------------------------------------------------------------------------

def hold_line(ask: str, request_id: int) -> str:
    """The question, waiting for his yes. No "#<id>" line (2026-12-10); a tap or reply answers it."""
    from . import ownertext
    return ownertext.compose("ask", "Needs your yes", body=ask, handle=ownertext.reply_handle(request_id))


def _names(names: List[str]) -> str:
    return _and_list([n for n in names if n])


def hold_role_delete(name: str, members: List[str]) -> str:
    if not members:
        return f"Delete the {name} role? Nobody holds it."
    return f"Delete the {name} role? It is held by {_names(members)}. They keep their other roles."


def role_gone_line(name: str, members: List[str]) -> str:
    tail = f"; {_names(members)} keep their other roles" if members else ""
    return f"The {name} role is deleted{tail}.\n" + undo_line(f"create a role called {name}")


def hold_role_grant(name: str, words: str, members: int) -> str:
    who = "nobody holds it yet" if members == 0 else (f"{members} person holds it" if members == 1
                                                      else f"{members} people hold it")
    return f"Let the {name} role {words}? That widens access ({who})."


def hold_person_remove(display: str, contacts: int) -> str:
    what = "" if contacts == 0 else (f" and its {contacts} contact" + ("" if contacts == 1 else "s"))
    return f"Remove {display} from People{what}?"


def person_removed_line(display: str) -> str:
    return f"{display} is no longer in People."


def hold_people_merge(a: str, b: str) -> str:
    return f"Merge {a} into {b}? Every contact of {a} moves to {b}, and {b}'s role stays as it is."


def people_merged_line(keep: str, merged: str) -> str:
    return f"{merged} is merged into {keep}."


def hold_schedule_stop(title: str) -> str:
    return f"End the {title} schedule for good?"


def change_refused(why: str) -> str:
    why = " ".join(str(why or "").split()).rstrip(".")
    return f"Nothing changed: {why}."


def person_name_missing() -> str:
    return "Person name?"


def person_line_plain(display: str, *, new: bool, was: Optional[str] = None) -> str:
    line = f"{display}: in People"
    if new:
        line += " (new)"
    if was and was != display:
        line += f" (was {was})"
    return line + "."


def person_note_line(display: str, note: str, *, was: Optional[str] = None) -> str:
    line = f"{display}: note is {note!r}".replace("'", "\"") if note else f"{display}: no note"
    if was is not None and was != note:
        line += f" (was {was!r})".replace("'", "\"") if was else " (was no note)"
    return line + "."


def contact_line(display: str, kind: str, value: str) -> str:
    return f"{display}: reachable on {kind} {value}."


def contact_gone_line(display: str, kind: str, value: str) -> str:
    return f"{display}: no longer reachable on {kind} {value}."


def contact_absent(display: str, value: str) -> str:
    return f"{display} has no contact {value} on file."


def contact_conflict(value: str, other: str) -> str:
    return f"{value} — already belongs to {other}."


def people_synced_line(total: int, added: int, result: Dict[str, Any]) -> str:
    line = f"People is in step with Inkbox: {total} people"
    if added:
        line += f" ({added} new)"
    return line + "."


def health_line(data: Dict[str, Any], *, pending: int) -> str:
    secs = int(data.get("uptime_seconds") or 0)
    up = (f"{secs // 86400} days" if secs >= 172800 else f"{secs // 3600} hours" if secs >= 7200
          else f"{max(1, secs // 60)} minutes")
    tunnel = "connected" if (data.get("tunnel") or {}).get("connected") else "not connected"
    errors = len(data.get("recent_errors") or [])
    interrupted = int(data.get("interrupted_runs") or 0)
    parts = [f"Up for {up}", f"my public link is {tunnel}",
             f"{interrupted} interrupted run" + ("" if interrupted == 1 else "s"),
             f"{errors} recent error" + ("" if errors == 1 else "s"),
             f"{pending} waiting on you"]
    return "; ".join(parts) + "."


def group_role_skipped(names: List[str]) -> str:
    return "Skipped (no unique person in People): " + _names(names) + "."


def hold_group_role(title: str, role: str, names: List[str], skipped: List[str]) -> str:
    ask = f"Give the {role} role to {_names(names)} in {title}? These are the members found in stored chat history."
    return ask + ("\n" + group_role_skipped(skipped) if skipped else "")


def access_question(labels: str) -> str:
    """The last line of an access ask to the owner: one plain question he answers with a yes or
    a no (a word, a tapback or an inline reply), with no ids and nothing to type back."""
    what = " ".join(str(labels or "").replace("—", ":").split()).rstrip(".")
    if not what:
        return f"Let {_ASSISTANT} have that access for this?"
    return f"Let {_ASSISTANT} {what} for this?"


_YES_WORDS = {"yes", "yeah", "yep", "yup", "ya", "yea", "y", "sure", "ok", "okay", "k", "approve",
              "approved", "absolutely", "definitely", "go", "granted", "allowed", "fine"}
_NO_WORDS = {"no", "nope", "nah", "n", "deny", "denied", "decline", "reject", "dont", "don't", "never"}
_YES_FILLER = {"please", "do", "it", "this", "that", "go", "ahead", "for", "sure", "ok", "okay", "thanks",
               "thank", "you", "fine", "allow", "let", "him", "them", "grant", "approved", "approve",
               "yes", "yeah", "go-ahead", "sounds", "good", "great", "now", "proceed", "continue", "and",
               "just", "all", "good"}
_NO_FILLER = {"thanks", "thank", "you", "dont", "don't", "do", "it", "that", "this", "not", "now", "please",
              "no", "way", "for", "stop", "skip", "leave", "alone", "drop"}
_YES_PHRASES = {"go ahead", "do it", "do this", "do that", "sounds good", "let it", "allow it", "grant it",
                "go for it", "proceed", "approve it"}


def yes_or_no(text: str) -> str:
    """"yes", "no" or "" for a short reply that plainly says one of them ("Yes, do this.",
    "go ahead", "nope, leave it"). Anything longer, any question, or any "but" is neither:
    it is a message, not an answer."""
    t = " ".join(str(text or "").lower().replace("’", "'").split())
    if not t or "?" in t or len(t) > 60:
        return ""
    words = [w for w in re.findall(r"[a-z']+", t)]
    if not words or len(words) > 6 or "but" in words or "wait" in words:
        return ""
    joined = " ".join(words)
    if words[0] in _YES_WORDS and all(w in _YES_FILLER or w in _YES_WORDS for w in words[1:]):
        return "yes"
    if any(joined == p or joined.startswith(p + " ") for p in _YES_PHRASES) and \
            all(w in _YES_FILLER or w in _YES_WORDS for w in words):
        return "yes"
    if words[0] in _NO_WORDS and all(w in _NO_FILLER or w in _NO_WORDS for w in words[1:]):
        return "no"
    return ""
