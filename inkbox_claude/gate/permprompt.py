"""A Claude Code session on the owner's own machine is stopped at a permission prompt: the text that says so carries
Yes and No, and his tap answers that one prompt.

The owner, 2026-12-24: he gets a text every time a session waits for his yes, and wants to answer it from there.

Three parties, and what each of them holds:

* the machine's own hook (outside this repository) knows the prompt. It makes the prompt's one-time id, asks for the
  text, then keeps polling for the answer for as long as the prompt is open, and says when it is not open any more.
* this module keeps one small record per prompt and sends the text through the one way everything reaches the owner
  (manager.send_to_approver). It never runs anything and never decides anything.
* Claude Code applies the answer, to the one prompt that hook run belongs to.

How the machine reaches it: POST /permission on the gateway's local socket (gate/localproof.py: mode 600, never TCP,
never the tunnel).

    {"op": "ask", "id": "<32 hex>", "session": "<name>", "agent": true, "tool": "Bash", "what": "<its description>",
     "command": "<the command, or the main argument>"}      sends the text, once per id
                                   "held": true when the prompt is not on screen there while it waits (a subagent's,
                                   which the machine holds back for his tap); the text is the same either way
    {"op": "poll", "id": ...}      {"ok": true, "state": "open|yes|no|terminal|gone"}; polling is also how this
                                   module knows that someone is there to act on a tap
    {"op": "close", "id": ..., "how": "terminal|gone"}      the prompt was answered there, or went away

A tap (``perm:<id>:y`` / ``perm:<id>:n``) counts only from the owner's own account, in his private chat, once, while
the record is open and its hook is still polling. Everything else changes nothing. Nothing is ever answered by time
passing: with no tap there is no answer.

How both read (the owner, 2027-01-01, of a question sent as one bold paragraph with its choices listed over the same
choices as buttons, and of an answered prompt with ten lines of script under it: "this is formatted poorly"): only the
first line is bold, and the labels. Every other line is a labelled one or an item of a list. A choice is its button, listed
as text only when it has something to say that its button does not. A command is its first line, and how many lines it has.

    <bold> Garden plans asks </bold>                  <bold> Garden plans needs a yes </bold>

    Question: Should the shed be green?               Tool: Bash
                                                      Does: Print one word
    Context:                                          Command: echo pineapple
    • The hedge is cut.                               Whole command: 12 lines
                                                      Asked by: one of its agents

Nothing says how to answer: the buttons are the controls, and his reply to a question counts as one. A question or a
choice's meaning longer than two lines is cut, with the whole of it behind More (gate/ownergate.py folded).

Once settled, the first line says how it ended and the session has a line of its own ("Session: Garden plans").

A question is different from a prompt when its machine is asleep: his answer to it is kept, and the hook is given it when
it polls again. A yes to run something is not kept: it is only ever for the moment he gives it.

A question the session asks him (several choices, not yes or no) goes the same way, one question a message:

    {"op": "ask", "id": ..., "session": ..., "question": "<the question>",
     "options": [{"label": ..., "description": ...}], "multi": false, "context": ["<a line>", ...]}
                                   one button an option (``perm:<id>:<n>``). With "multi" a tap picks or unpicks and
                                   a Done button (``perm:<id>:d``) sends what is picked. His reply to the message is
                                   an answer in his own words. "context": up to three short lines he needs to answer
                                   it. A question whose own words carry them, after " Context: •" with a bullet
                                   between them (an older hook), is read the same way.
    {"op": "poll", "id": ...}      once answered: {"ok": true, "state": "answered", "picked": [n, ...], "text": ""}
                                   "picked" counts from 0 in the order sent; "text" is his own words, when he replied
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ROUTE = "/permission"
PREFIX = "perm:"
KEY = "PERMISSION_PROMPTS"
KEEP_S = 3 * 24 * 3600           # a record older than this is forgotten (its buttons then say so)
ALIVE_S = 20.0                   # a hook that has not polled for this long is not there to act on a tap
WHAT_MAX, COMMAND_MAX = 200, 120
CONTEXT_MAX, CONTEXT_LINE_MAX = 3, 140
_CONTEXT_RE = re.compile(r"\s+Context:\s*(?=•)")     # where an older hook puts the context inside the question
YES, NO = "Yes", "No"
OPEN = "open"
STATES = (OPEN, "yes", "no", "answered", "terminal", "gone")
OPTIONS_MAX, LABEL_MAX, DESCRIPTION_MAX, QUESTION_MAX, REPLY_MAX = 8, 60, 300, 700, 2000
DONE = "Done"
UNREACHABLE = "The session can't be reached right now, so nothing was answered."
KEPT = "Kept. The session gets it when its machine is back."
BY_AGENT = "one of its agents"

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DATA_RE = re.compile(r"^perm:([0-9a-f]{32}):([ynd0-7])$")
_HEADS = {"yes": "Answered Yes", "no": "Answered No", "answered": "Answered", "terminal": "Answered in the terminal",
          "gone": "No longer waiting"}
_OPEN_PROMPT, _OPEN_QUESTION = "{session} needs a yes", "{session} asks"

_seen: Dict[str, float] = {}     # id -> when its hook last polled (this process only: it polls again after a restart)


class Refused(ValueError):
    """A request this route will not carry out (the reason is safe to show the caller)."""


# -- the words ----------------------------------------------------------------------------------------

def _clean(value: Any) -> str:
    """One line of visible characters: no control, invisible, direction-changing or private-use character can make
    a command read as another one."""
    text = " ".join(str(value or "").split())
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn"))


def _cut(text: str, limit: int) -> str:
    """Within `limit` characters, cut at the end of a word, and showing that it was cut."""
    if len(text) <= limit:
        return text
    room = text[:limit - 2]                 # the space before the mark, and the mark
    at = len(room) if text[limit - 2].isspace() else room.rfind(" ")
    return room[:at if at > limit // 2 else len(room)].rstrip(" ,;:") + " …"


def _shown(value: Any, limit: int) -> tuple:
    """(what is shown, whether that is all of it): credentials masked, ids out, cut at a word within `limit`."""
    from .. import logredact
    from . import ownertext
    whole = " ".join(str(value or "").split())
    text = _cut(" ".join(ownertext.strip_ids(logredact.redact(_clean(whole))).split()), limit)
    return text, text == whole


def _command(value: Any) -> tuple:
    """(the command's first line as it is shown, how many lines the whole of it has when that is not all of it, else 0):
    more lines, a longer one, a masked credential, a character that cannot be seen. Credentials are masked in the whole of
    it first, so one that runs over a line is never half shown."""
    from .. import logredact
    lines = [ln for ln in logredact.redact(str(value or "")).split("\n") if ln.strip()]
    if not lines:
        return "", 0
    first, _ = _shown(lines[0], COMMAND_MAX)
    return first, 0 if first == " ".join(str(value).split()) else len(lines)


def _question_words(fields: Dict[str, Any]) -> Dict[str, Any]:
    session, _ = _shown(fields.get("session"), 80)
    asked, context = " ".join(str(fields.get("question") or "").split()), fields.get("context")
    if context is None:
        asked, *above = _CONTEXT_RE.split(asked, maxsplit=1)
        context = above[0].split("•") if above else []
    context = [_shown(c, CONTEXT_LINE_MAX)[0] for c in context if isinstance(c, str)] if isinstance(
        context, (list, tuple)) else []
    context = [c for c in context if c][:CONTEXT_MAX]
    question, _ = _shown(asked, QUESTION_MAX)
    given = fields.get("options")
    if not question or not isinstance(given, list) or not 1 <= len(given) <= OPTIONS_MAX:
        raise Refused("a question has its words and its choices")
    options = []
    for o in given:
        o = o if isinstance(o, dict) else {}
        label, _ = _shown(o.get("label"), LABEL_MAX)
        if not label:
            raise Refused("every choice has a label")
        options.append({"label": label, "description": _shown(o.get("description"), DESCRIPTION_MAX)[0]})
    return {"session": session or "A session", "agent": bool(fields.get("agent")), "question": question,
            "options": options, "multi": fields.get("multi") is True, "context": context}


def is_question(rec: Dict[str, Any]) -> bool:
    return "options" in rec["words"]


def words(fields: Dict[str, Any]) -> Dict[str, Any]:
    """The parts of the text, from what the machine sent."""
    if "options" in fields:
        return _question_words(fields)
    session, _ = _shown(fields.get("session"), 80)
    tool, _ = _shown(fields.get("tool"), 80)
    what, _ = _shown(fields.get("what"), WHAT_MAX)
    command, lines = _command(fields.get("command"))
    if not (what or command):
        raise Refused("a permission prompt names what it would do")
    return {"session": session or "A session", "agent": bool(fields.get("agent")), "tool": tool or "Tool",
            "what": what, "command": command, "lines": lines}


def _labels(rec: Dict[str, Any]) -> str:
    return ", ".join(rec["words"]["options"][i]["label"] for i in rec.get("picked") or [])


def _laid(rec: Dict[str, Any], mark: tuple) -> str:
    """The message as it stands now, one line for each thing it says; `mark` goes around the first line and the labels."""
    w, state = rec["words"], rec["state"]
    asks = is_question(rec)

    def line(label: str, words: Any) -> List[str]:
        return [f"{mark[0]}{label}:{mark[1]} {words}"] if words else []
    head = (_OPEN_QUESTION if asks else _OPEN_PROMPT).format(session=w["session"]) if state == OPEN else _HEADS[state]
    out = [f"{mark[0]}{head}{mark[1]}", ""]
    if state != OPEN:
        out += line("Session", w["session"])
    if asks:
        out += line("Question", w["question"])
        if state == OPEN:
            if w.get("context"):
                out += ["", f"{mark[0]}Context:{mark[1]}"] + [f"• {c}" for c in w["context"]] + [""]
            for o in w["options"]:
                out += line(o["label"], o["description"])       # what a button has no room for; else the button says it
            out += line("Picked", _labels(rec)) + line("Asked by", w["agent"] and BY_AGENT)
            return "\n".join(out).strip()
        if state == "answered":
            out += line("Answer", _shown(rec.get("reply"), 400)[0] if rec.get("reply") else _labels(rec))
    else:
        # A record made before the lines were counted holds its command on one line: shown as short, with no count.
        out += line("Tool", w["tool"]) + line("Does", w["what"]) + line("Command", _cut(w["command"], COMMAND_MAX))
        n = int(w.get("lines") or 0)
        out += line("Whole command", n and f"{n} line{'s' if n != 1 else ''}")
    return "\n".join(out + line("Asked by", w["agent"] and BY_AGENT))


def text_of(rec: Dict[str, Any]) -> str:
    """The message in plain words, for a channel with no formatting."""
    return _laid(rec, ("", ""))


def as_card(rec: Dict[str, Any]) -> str:
    """The same words in a card's marks: the first line and the labels bold, which also makes Telegram show every other
    character as it is written (a * or a _ in a command is not formatting)."""
    from ..telegram import BOLD
    return _laid(rec, BOLD)


def buttons(pid: str, rec: Optional[Dict[str, Any]] = None) -> List[List[Dict[str, str]]]:
    if rec is not None and is_question(rec):
        rows = [[{"text": o["label"], "callback_data": f"{PREFIX}{pid}:{i}"}]
                for i, o in enumerate(rec["words"]["options"])]
        return rows + ([[{"text": DONE, "callback_data": f"{PREFIX}{pid}:d"}]] if rec["words"]["multi"] else [])
    return [[{"text": YES, "callback_data": f"{PREFIX}{pid}:y"}, {"text": NO, "callback_data": f"{PREFIX}{pid}:n"}]]


# -- the records --------------------------------------------------------------------------------------

def _load(store: Any) -> Dict[str, Dict[str, Any]]:
    try:
        rows = json.loads((store.settings() or {}).get(KEY) or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {k: v for k, v in rows.items() if isinstance(v, dict) and v.get("state") in STATES}


def _save(store: Any, rows: Dict[str, Dict[str, Any]]) -> None:
    old = time.time() - KEEP_S
    store.set_setting(KEY, json.dumps({k: v for k, v in rows.items() if float(v.get("at") or 0) >= old}))


def get(store: Any, pid: str) -> Optional[Dict[str, Any]]:
    return _load(store).get(pid)


def _move(store: Any, pid: str, state: str, *, over: tuple = (OPEN,), **more: Any) -> Optional[Dict[str, Any]]:
    """The record in its new state, or None when it is not in one of `over`. No await: of two answers one wins."""
    rows = _load(store)
    rec = rows.get(pid)
    if rec is None or rec["state"] not in over:
        return None
    rec.update(more, state=state, answered_at=time.time())
    _save(store, rows)
    return rec


# -- the machine's side -------------------------------------------------------------------------------

async def handle(manager: Any, payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise Refused("the request must be a JSON object")
    pid = str(payload.get("id") or "")
    if not _ID_RE.match(pid):
        raise Refused("a permission prompt has a one-time id")
    op = payload.get("op")
    if op == "ask":
        return await _ask(manager, pid, payload)
    rec = get(manager.store, pid)
    if rec is None:
        return {"ok": False, "error": "no such prompt"}
    if op == "poll":
        _seen[pid] = time.monotonic()
        out = {"ok": True, "state": rec["state"]}
        if rec["state"] == "answered":
            out.update(picked=rec.get("picked") or [], text=rec.get("reply") or "")
        return out
    if op == "close":
        how = payload.get("how")
        if how not in ("terminal", "gone"):
            raise Refused("a prompt closes as terminal or gone")
        # Also over his tap: the machine knows whether that tap was still in time, and the message says what happened.
        moved = _move(manager.store, pid, how, over=(OPEN, "yes", "no", "answered"))
        _seen.pop(pid, None)
        if moved is not None:
            await _settle(manager, pid, moved)
        return {"ok": True, "state": how if moved else rec["state"]}
    raise Refused("op is ask, poll or close")


async def _ask(manager: Any, pid: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    from . import ownergate, ownerroute
    rows = _load(manager.store)
    if pid in rows:
        return {"ok": True, "state": rows[pid]["state"]}         # asked again after a lost answer: never a second text
    if ownerroute.pick(manager, channel="telegram") != "telegram":
        raise Refused("the owner has no Telegram chat with the bot, so there are no buttons")
    rec = {"at": time.time(), "state": OPEN, "words": words(payload)}
    rows[pid] = rec
    _save(manager.store, rows)
    _seen[pid] = time.monotonic()
    sent = as_card(rec)
    await manager.send_to_approver(sent, kind="approval", exact=True, channel="telegram", unprompted=True,
                                   buttons=buttons(pid, rec),
                                   card_kind="session question" if is_question(rec) else "session prompt")
    from . import stalebuttons
    rows_sent = stalebuttons.rows_matching(manager, f'"callback_data": "{PREFIX}{pid}:', _ours(pid))
    if not rows_sent:
        _move(manager.store, pid, "gone")
        return {"ok": False, "error": "the text did not reach the owner's chat"}
    now = get(manager.store, pid) or rec
    if now["state"] != OPEN:
        await _settle(manager, pid, now)                         # answered there while the text was on its way
    elif rows_sent[0].get("text") not in (sent, ownergate.folded(sent)):
        # Some rule for what the assistant writes changed a word. This is not its writing: what he says yes to is what
        # the machine would run, so the message is put back to that, buttons and all.
        logger.warning("[permission] the text was changed on its way out; put back as it was")
        await stalebuttons.settle(manager, rows_sent[0], drop=lambda b: False, text=as_card(rec), html=False, force=True)
    logger.info("[permission] a session's prompt was sent to the owner with its buttons")
    return {"ok": True, "state": now["state"]}


def _ours(pid: str) -> Any:
    return lambda meta, b: str(b.get("callback_data") or "").startswith(f"{PREFIX}{pid}:")


def is_open_card(store: Any, meta: Any) -> bool:
    """Whether a message is itself the text of a prompt that is open: what it says is waiting for his yes really is, on
    its own buttons (gate/yescheck.py asks before it takes such a sentence out)."""
    for row in (meta or {}).get("telegram_buttons") or []:
        for b in row:
            m = _DATA_RE.match(str((b or {}).get("callback_data") or ""))
            if m and (get(store, m.group(1)) or {}).get("state") == OPEN:
                return True
    return False


async def _settle(manager: Any, pid: str, rec: Dict[str, Any], t: Optional[Dict[str, Any]] = None) -> None:
    """The message says what happened and loses its buttons, on Telegram and in its stored copy."""
    from . import stalebuttons
    if t is not None:
        row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
        await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"],
                                  drop=lambda b: True, text=as_card(rec), html=False, force=True)
        return
    if rec.get("message"):                                       # a tap has already taken its buttons off
        chat, message = rec["message"]
        row = manager.store.outbox_by_provider_id(f"tg:{chat}:{message}")
        await stalebuttons.settle(manager, row, chat_id=chat, message_id=message,
                                  drop=lambda b: True, text=as_card(rec), html=False, force=True)
        return
    for row in stalebuttons.rows_matching(manager, f'"callback_data": "{PREFIX}{pid}:', _ours(pid)):
        await stalebuttons.settle(manager, row, drop=lambda b: True, text=as_card(rec), html=False, force=True)


# -- his side -----------------------------------------------------------------------------------------

def _alive(pid: str) -> bool:
    return time.monotonic() - _seen.get(pid, float("-inf")) <= ALIVE_S


async def _choose(manager: Any, pid: str, rec: Dict[str, Any], word: str, t: Dict[str, Any],
                  say: Any) -> Dict[str, Any]:
    """A choice tapped under an open question. No await before the record is written."""
    w, picked = rec["words"], list(rec.get("picked") or [])
    if word == "d":
        if not w["multi"]:
            await say("That prompt is gone.")
            return {"result": "unknown"}
        if not picked:
            await say("Nothing is picked.")
            return {"result": "nothing"}
    else:
        n = int(word)
        if n >= len(w["options"]):
            await say("That prompt is gone.")
            return {"result": "unknown"}
        if w["multi"]:
            picked = sorted(set(picked) ^ {n})
            moved = _move(manager.store, pid, OPEN, picked=picked)
            from . import stalebuttons
            row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
            await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"],
                                      drop=lambda b: False, text=as_card(moved), html=False, force=True)
            await say()
            return {"result": "picked"}
        picked = [n]
    moved = _move(manager.store, pid, "answered", picked=picked, message=[str(t["chat_id"]), str(t["message_id"])])
    logger.info("[permission] the owner answered a question")
    await _settle(manager, pid, moved, t)
    await say("" if _alive(pid) else KEPT)
    return {"result": "answered"}


def _prompt_of(manager: Any, chat_id: str, message_id: str) -> str:
    """The prompt whose buttons a message still carries, "" when it is no such message."""
    from . import stalebuttons
    row = manager.store.outbox_by_provider_id(f"tg:{chat_id}:{message_id}")
    for line in stalebuttons.meta_of(row or {}).get("telegram_buttons") or []:
        for b in line:
            m = _DATA_RE.match(str((b or {}).get("callback_data") or ""))
            if m:
                return m.group(1)
    return ""


async def reply(manager: Any, u: Dict[str, Any]) -> bool:
    """His reply to an open question's message is its answer in his own words. True when it was taken as one;
    anything else is left to be read as the message it is."""
    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(u.get("from_id") or "") != owner or u.get("is_bot") or u.get("is_group") \
            or str(u.get("chat_id") or "") != owner or u.get("media"):
        return False
    mid = str((u.get("reply_to") or {}).get("message_id") or "")
    text = str(u.get("text") or "").strip()
    if not mid or not text or text.startswith("/"):
        return False
    pid = _prompt_of(manager, owner, mid)
    rec = get(manager.store, pid) if pid else None
    if rec is None or rec["state"] != OPEN or not is_question(rec):
        return False
    moved = _move(manager.store, pid, "answered", picked=[], reply=text[:REPLY_MAX], message=[owner, mid])
    logger.info("[permission] the owner answered a question in his own words")
    await _settle(manager, pid, moved)
    return True


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A button under a prompt's text: only the owner, in his own private chat, once, while it is open."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[permission] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot") \
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    m = _DATA_RE.match(str(t.get("data") or ""))
    rec = get(manager.store, m.group(1)) if m else None
    if m is None or rec is None or is_question(rec) == (m.group(2) in ("y", "n")):
        await say("That prompt is gone.")
        return {"result": "unknown"}
    pid = m.group(1)
    if rec["state"] != OPEN:
        await _settle(manager, pid, rec, t)
        await say("Already answered.")
        return {"result": "already", "state": rec["state"]}
    if not _alive(pid) and not is_question(rec):
        # Nobody is there to act on it. Not kept for later: a yes given now is never applied at some other time.
        await say(UNREACHABLE)
        return {"result": "unreachable"}
    if is_question(rec):
        return await _choose(manager, pid, rec, m.group(2), t, say)
    state = "yes" if m.group(2) == "y" else "no"
    # No await since the state was read: one tap counts.
    moved = _move(manager.store, pid, state, message=[str(t["chat_id"]), str(t["message_id"])])
    if moved is None:
        await say("Already answered.")
        return {"result": "already"}
    logger.info("[permission] the owner answered %s", state)
    await _settle(manager, pid, moved, t)
    await say()
    return {"result": state}
