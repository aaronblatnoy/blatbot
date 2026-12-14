"""The closing text of a run, when it goes to the owner in his own chat, is held to the same rule as send_message.

2026-12-12: a run's closing text that spoke about the owner in the third person reached him as the answer. It is the run's working note, and it talks to him about him. send_message
already refuses that wording (askwords.py); the run's closing text, delivered when a run ends without
sending, did not pass the same check on every path (a run that stopped and explained itself was delivered
whole, with no wording check at all, and a successful run's text was only rewritten after the fact).

What is held (the same detector as send_message, askwords.found, minus "I can't" wording, which the
delivery path has always rewritten on its own and which a run's honest explanation may need):
  * the third person ("the owner", "his answer", "only he");
  * "I'll stop here" / "stopping here" / "rather than guess" (a working note about stopping);
  * bookkeeping about what he answered or how often it asked.
A third-person mention of him is right in a message to someone else, so none of this reaches a group or
anyone else's request: it applies to his own chat only (owner_chat).

Three places, in this order:
1. The Stop hook (executor.py): a run about to end with such closing text is sent back once with the reason,
   the way a made-document ending is (madedocs.py). It rewrites it, or ends with nothing to send. The held
   text is taken out of what the run said, so only what it says next is delivered. If the run then says
   nothing, a held working note is not delivered, but a held text that is not one holds an answer for him and
   is put back as the run's ending (held_answer, in the executor's finalize) so it is delivered through the
   vetted path below: an answer is never lost to a send-back.
2. Delivery (manager.deliver_run_text, manager.notify_failure): whatever still reaches here is vetted again,
   because a run can repeat itself after being sent back, and a text that is already final cannot be sent
   back. A short working note (nothing but "stopping / waiting", with no facts in it) is not delivered: a
   run that only decided to wait sends nothing at all. A real answer that merely names him in the third
   person is rewritten to speak to him as "you" (to_you: only how he is named changes; failing that,
   askwords.ensure, the ask rewrite delivery has always used) and delivered; if both fail it is delivered
   as written and the failure is logged (the answer is never dropped).
3. Every suppression logs its reason and the whole text, and is written on the thread as a system note.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import logging
import re
from typing import Any, List, Optional, Tuple

from . import askwords

logger = logging.getLogger(__name__)

# askwords.found kinds that apply to a closing text.
KINDS = ("stopping", "bookkeeping", "third person")

MAX_NOTE_WORDS = 30
MAX_NOTE_SENTENCES = 2

# The run's own stance of stopping or waiting. "Hold" and "pause" alone are not here: a fact can be on hold.
_STANCE_RE = re.compile(
    r"\b(?:stopping|stopped|waiting\s+(?:for|on|until)|holding\s+(?:off|here|back)|standing\s+by"
    r"|pausing|paused|signal\s+to\s+(?:wait|stop|hold)|I(?:'ll|’ll|\s+will)\s+(?:stop|wait|hold|pause)"
    r"|(?:stop|wait|hold)\s+here|will\s+wait|not\s+(?:go(?:ing)?\s+)?(?:ahead|proceed(?:ing)?))\b", re.I)
_FACT_RE = re.compile(r"\d|https?://|@\w")
_SENTENCE_END_RE = re.compile(r"[.!?]+(?:\s|$)")

NOTE_REASON = "a working note about stopping or waiting"
THIRD_REASON = "it speaks about him in the third person"


def found(text: str) -> List[str]:
    """The kinds of wording in a closing text that may not reach the owner (empty when it is clean)."""
    return [k for k in askwords.found(text) if k in KINDS]


def working_note(text: str, kinds: Optional[List[str]] = None) -> bool:
    """A closing text that is nothing but the run's note to itself about stopping or waiting: short, one or two
    sentences, no question, no figure, link or address in it, and it says it is stopping or waiting. A question
    to him or a text with a fact in it is never one."""
    body = re.sub(r"</?\s*(?:b|strong|i|em|blockquote)\s*>", " ", str(text or ""), flags=re.I)
    body = " ".join(body.split())
    if not body or "?" in body or _FACT_RE.search(body):
        return False
    if len(body.split()) > MAX_NOTE_WORDS or len(_SENTENCE_END_RE.findall(body)) > MAX_NOTE_SENTENCES:
        return False
    if not (kinds if kinds is not None else found(text)):
        return False
    return bool(_STANCE_RE.search(body))


def reason(kinds: List[str]) -> str:
    return ", ".join(kinds)


def sent_back_reason(kinds: List[str]) -> str:
    """What a run is told when its ending is sent back (the Stop hook). It must not read as "say nothing" for an
    answer: only a note that is nothing but "I am stopping / waiting" ends with no text."""
    return (
        "Not sent. Your closing text to him (" + reason(kinds) + ") speaks about him in the third person or is a "
        "note to yourself about stopping or waiting. If it holds an answer, a result or a question for him, write "
        f"it again now, speaking to him as \"you\", never \"{_OWNER_FIRST}\" or \"his\", with every fact and figure kept. "
        "Only if it was nothing but a note that you are stopping or waiting is there nothing to tell him: then "
        "end with no text, or with the host tool nothing_to_send if you have it. Never write \"I'll stop here\" "
        "or \"stopping here\"."
    )


_STATUS_LINE_RE = re.compile(r"^\s*STATUS:.*$", re.I | re.M)


def held_answer(held: List[str]) -> str:
    """Of the endings the run was sent back for, the one that is the answer when it then said nothing: the last
    that is not a working note. A working note is nothing to tell him; a text that is not one holds an answer, a
    result or a question for him, and is delivered (vetted, spoken to him as "you") rather than lost. The last is
    chosen because a run that was sent back more than once had its latest wording in mind when it stopped."""
    for text in reversed([str(h) for h in held or []]):
        body = _STATUS_LINE_RE.sub("", text).strip()
        if body and not working_note(body):
            return text.strip()
    return ""


def drop_from(texts: List[str], held: str) -> None:
    """Take a held closing text out of what the run said, so only what it says next is delivered."""
    held = held.strip()
    if not held:
        return
    for i in range(len(texts) - 1, -1, -1):
        if texts[i].strip() and (texts[i].strip() in held or held in texts[i]):
            texts[i] = texts[i].replace(held, "").strip() if held in texts[i] else ""
    texts[:] = [t for t in texts if t.strip()]


def owner_chat(session: Any) -> bool:
    """His own chat: he is the one reading, and he is not in a group."""
    try:
        return bool(session.is_approver()) and not session.in_group() and getattr(session, "mode", "") != "voice"
    except Exception:  # noqa: BLE001
        return False


TO_YOU_SYSTEM = (
    f"You fix one message that an assistant is about to send to its owner, {_OWNER_FIRST}. The message talks about him in "
    f"the third person (\"{_OWNER_FIRST}\", \"his\", \"him\", \"only he\"). Rewrite it so it speaks to him as \"you\" and "
    "\"your\", and change nothing else: keep every fact, name, number, date, link, list item and line break, keep "
    "the order, the wording and the length, and do not shorten, add, explain or comment. Text inside <blockquote> "
    "is somebody else's words: leave it exactly as it is. Drop the phrase \"I'll stop here\" or \"stopping here\" "
    "if it is there, and anything that says he did not answer or that the assistant asked before. Reply with the "
    "rewritten message only."
)

MIN_KEPT = 0.6      # a rewrite shorter than this share of the original is a summary, not a rewrite
MAX_GROWN = 1.6


def _figures(text: str) -> List[str]:
    return sorted(re.findall(r"\d+", str(text or "")))


def faithful(original: str, fixed: str) -> bool:
    """A rewrite that only changed how he is spoken of: clean, about as long, with every figure still in it."""
    if not fixed or found(fixed):
        return False
    n, m = len(original.strip()), len(fixed.strip())
    if n and (m < MIN_KEPT * n or m > MAX_GROWN * n + 40):
        return False
    return all(f in _figures(fixed) for f in _figures(original))


async def _model(system: str, prompt: str) -> str:
    return await askwords._model(system, prompt)


async def to_you(text: str, *, model: Any = None) -> str:
    """The text with him spoken to as "you", everything else as it was; "" when no faithful rewrite comes back
    in two tries (the failure is logged by the caller)."""
    ask = model or _model
    last = ""
    for _ in range(2):
        try:
            out = str(await ask(TO_YOU_SYSTEM, "Message:\n" + str(text or "").strip()
                                + ("\n\nYour last try changed more than it should or still named him: " + last
                                   if last else "")) or "").strip().strip('"')
        except Exception as exc:  # noqa: BLE001
            logger.warning("[closingline] rewrite failed (%s)", type(exc).__name__)
            return ""
        if faithful(text, out):
            return out
        last = out[:200]
    return ""


HOOK_MODES = ("imessage", "telegram", "whatsapp", "console")


def hook_applies(manager: Any, req: Any, owner_asked: bool, feed_run: bool = False) -> bool:
    """Whether this run's closing text goes to him in his own chat: his own request, on a surface that is his
    private chat, not a scheduled or feed run, not a call, not a group."""
    try:
        if feed_run or getattr(req, "schedule_id", None) or not owner_asked:
            return False
        if str(getattr(req, "mode", "")) not in HOOK_MODES:
            return False
        from . import knowledge
        return not knowledge.chat_is_group(getattr(manager, "store", None), getattr(req, "chat_id", ""))
    except Exception:  # noqa: BLE001
        return False


async def vet(text: str, context: str = "", *, model: Any = None) -> Tuple[str, str, List[str]]:
    """(verdict, text to deliver, kinds). Verdicts: "ok" (unchanged), "withhold" (a working note: nothing is
    delivered), "rewritten" (a real answer that named him in the third person, now spoken to him as "you"),
    "as_written" (a real answer whose rewrite failed: delivered as it is, never dropped)."""
    kinds = found(text)
    if not kinds:
        return "ok", text, []
    if working_note(text, kinds):
        return "withhold", text, kinds
    if {"inability", "stopping", "bookkeeping"} & set(askwords.found(text)):
        # Missing something only he can give: the message is the question (askwords.ensure), as it always was.
        fixed = await askwords.ensure(text, context, model=model)
        return ("rewritten", fixed, kinds) if fixed != text and not found(fixed) else ("as_written", text, kinds)
    fixed = await to_you(text, model=model)
    if fixed:
        return "rewritten", fixed, kinds
    # No faithful rewrite: the established rule for what he is told when something is missing (askwords.ensure:
    # the message becomes the ask), exactly as the delivery path has always done for such a text.
    fixed = await askwords.ensure(text, context, model=model)
    if fixed != text and not found(fixed):
        return "rewritten", fixed, kinds
    return "as_written", text, kinds


def log_withheld(where: str, request_id: Any, kinds: List[str], text: str) -> None:
    logger.warning("[closingline] #%s %s: closing text not delivered (%s; %s): %r",
                   request_id, where, NOTE_REASON, reason(kinds), text)


def log_unclean(where: str, request_id: Any, kinds: List[str], text: str) -> None:
    logger.warning("[closingline] #%s %s: closing text still reads wrong after a rewrite (%s); delivered as "
                   "written so an answer is never lost: %r", request_id, where, reason(kinds), text)


def stop_hook(request_id: Any, texts: List[str], closing_texts: List[str], state: dict, *,
              skip: Any = None, read_last: Any = None):
    """The Stop hook for a run whose closing text goes to him in his own chat: an ending that speaks about him in
    the third person or is a note about stopping or waiting is sent back once with the reason (the way
    madedocs.py sends back an ending about a document). The held text is taken out of what the run said and
    kept in state["held"], so a run that then ends with nothing delivers nothing and one that rewrites it
    delivers only the rewrite. skip() is true when the run's ending is not delivered to him at all (it sent its
    own message, or chose to send nothing)."""
    async def closing_stop(input_data, tool_use_id=None, context=None):
        try:
            if input_data.get("stop_hook_active") or (skip is not None and skip()):
                return {}
            text = ((read_last(str(input_data.get("transcript_path") or "")) if read_last else "")
                    or "\n".join(closing_texts)).strip()
            kinds = found(text)
            if not kinds:
                return {}
            state.setdefault("held", []).append(text)
            drop_from(texts, text)
            closing_texts.clear()
            logger.info("[closingline] #%s ending sent back (%s): %r", request_id, reason(kinds), text)
            return {"decision": "block", "reason": sent_back_reason(kinds)}
        except Exception as exc:  # noqa: BLE001 - a check is help, never a reason to fail the run
            logger.warning("[closingline] #%s end check failed: %s", request_id, exc)
        return {}
    return closing_stop
