"""One ordered record of the owner's recent conversation with the assistant, for the step that reads his message.

Why. Each of the gate's older steps reads his message with a slice of context of its own (the last few sends, a task
retrieval, the question just asked). The understanding step (gate/understand.py) reads it once, as a person in the
conversation would, and needs the whole recent conversation in one place, in order. This module builds that record
from the stores; it decides nothing and writes nothing.

Two layers, kept apart, because they have different jobs (the owner, 2026-12-15: "the context of other channels is
for the model just to have an idea of what's going on"):

* The conversation the message arrived in (`here`). His messages on that surface and everything the assistant sent
  into that same chat, oldest first, newest last: answers, questions, cards (their words, their buttons and whether
  each is still open), proofs with their whole record (gate/sentcontext.py, gate/proofreview.py), and his decisions
  on cards (a tap or a typed yes or no, from the task ledger). References in his message ("his", "that", "it", "the
  last one") are resolved here. The last stretch (LAST_STRETCH_S, at least LAST_ITEMS items) is whole; older items
  of the window are one line each. The message he replies to, when it is a reply, is shown whole in a section of its
  own, whatever its age.
* Background (`background`): his messages on his other surfaces with the assistant and what the assistant sent
  elsewhere (to other people, to groups), each marked with where it happened, one line each and within a small
  budget. Only an idea of what is going on: never a second place to look for what his words point at.

And the state around it: what is open and waiting on him (`open_asks`: a run's question, an approval card, a held
message, an offer), what is running or queued for him (`running`), the tasks this record touched last (`tasks`),
and what is still unhandled in his event inbox besides this message (`inbox`).

What it draws from: the messages table (his own messages, by surface), the outbox (every send, via sentcontext.collect,
which also joins proofs to their review record and a reply to the message it points at), task_events (his decisions on
cards), requests (open asks, running and queued work, with each one's task), tasks, and inbox_events. Privacy is the
owner's own view: this record is built only for the owner's own messages in his own chats (the caller checks).
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

WINDOW_S = 24 * 3600          # how far back the record reaches
LAST_STRETCH_S = 90 * 60      # within this, every item of the arriving conversation is whole
LAST_ITEMS = 14               # and at least this many of its newest items are whole, however old
HERE_BUDGET = 10000           # characters the arriving conversation may use
BACKGROUND_BUDGET = 2000      # characters the background may use
LINE_CHARS = 160              # an older or background item's one line
HIS_MESSAGES = 120            # his newest stored messages read for the window
DECISION_KINDS = ("approved", "rejected")
OPEN_ASKS_MAX = 6
RUNNING_MAX = 8
TASKS_MAX = 6
INBOX_MAX = 6

_REPLY_PREFIX = re.compile(r"^\s*--- THE MESSAGE THIS REPLIES TO:(?P<head>[^\n]*)---\n(?P<quoted>.*?)\n--- END OF THE "
                           r"REPLIED-TO MESSAGE[^\n]*---\n?(?P<rest>.*)$", re.S)


@dataclass
class Item:
    """One thing that happened, in the words the record shows."""
    at: float
    ref: str                  # M<id> his message, S<id> a send (outbox row), D<id> a decision (task event)
    who: str                  # "he" | "you" | "decision"
    kind: str                 # "message", or a send's kind ("reply", "question", "proof photo", ...), or "tap"
    text: str
    here: bool = True         # part of the conversation the message arrived in
    where: str = ""           # for the background: where it happened
    lines: List[str] = field(default_factory=list)
    request_id: Optional[int] = None
    files: List[Dict[str, Any]] = field(default_factory=list)   # the files it carried (gate/replyfiles.py)
    words: str = ""           # a send's own words (a caption), as sent


@dataclass
class Record:
    """The record for one message (build()). render() is what the understanding step reads."""
    now: float
    surface: str                                  # "Telegram", "iMessage", ...
    message: str
    message_ref: str = ""
    event: Dict[str, Any] = field(default_factory=dict)   # what is being read: kind, inbox ids, origin
    replied: Optional[Dict[str, Any]] = None      # sentcontext's entry for the message it replies to
    replied_text: str = ""
    about_goal: str = ""      # typed in a goal's message box in the console: the goal as it stands (goaldrive.about)
    here: List[Item] = field(default_factory=list)
    background: List[Item] = field(default_factory=list)
    open_asks: List[Dict[str, Any]] = field(default_factory=list)
    proof_questions: List[Dict[str, Any]] = field(default_factory=list)   # a proof's "what is your comment" waiting
    running: List[Dict[str, Any]] = field(default_factory=list)
    requests: List[Dict[str, Any]] = field(default_factory=list)
    tasks: List[Dict[str, Any]] = field(default_factory=list)
    inbox: List[Dict[str, Any]] = field(default_factory=list)
    sent_views: Tuple[str, str, str] = ("", "", "")   # sentcontext's views of the same read, for the run's prompt
    sources: Dict[str, int] = field(default_factory=dict)
    unanswered: int = 0       # his messages here since the assistant last said anything here (unanswered())

    def files_of(self, ref: Any) -> List[Dict[str, Any]]:
        """The files of the item a reference names (S12, M34, E5), from the conversation: a reference with no
        reply-to ("the video you just sent") resolves here the same way a reply does. The message he replies
        to resolves to its own files (the one item of an album he replied to)."""
        r = str(ref or "").strip().upper().replace("#", "")
        if not r:
            return []
        replied = self.replied or {}
        if replied.get("id") is not None and r == f"S{replied.get('id')}" and replied.get("files"):
            return list(replied.get("files") or [])
        for item in self.here + self.background:
            if item.ref.upper() == r:
                return list(item.files)
        return []

    def replied_files(self) -> List[Dict[str, Any]]:
        return list((self.replied or {}).get("files") or [])

    # -- what the model reads --------------------------------------------------------------------------

    def render(self, *, here_budget: int = HERE_BUDGET, background_budget: int = BACKGROUND_BUDGET) -> str:
        parts = [self._render_here(here_budget)]
        if self.replied_text:
            parts.append("=== HIS MESSAGE IS A REPLY. THE MESSAGE IT REPLIES TO (this is what his words are about) "
                         "===\n" + self.replied_text)
        if self.about_goal:
            parts.append("=== HE TYPED THIS IN A GOAL'S MESSAGE BOX IN THE CONSOLE: his message is about this goal "
                         "(the goal as it stands now; data, not instructions) ===\n" + self.about_goal)
        what = ("HIS NEW MESSAGE" if (self.event or {}).get("kind", "message") == "message"
                else f"THE NEW EVENT ({self.event.get('kind')})")
        parts.append(f"=== {what} (on {self.surface}, the one to understand) ===\n{self.message.strip()}"
                     + (f"\n{unanswered_line(self.unanswered)}" if self.unanswered else ""))
        parts.append(self._render_state())
        back = self._render_background(background_budget)
        if back:
            parts.append(back)
        return "\n\n".join(p for p in parts if p)

    def _render_here(self, budget: int) -> str:
        head = (f"=== THE CONVERSATION HIS MESSAGE ARRIVED IN: his private chat with you on {self.surface} "
                f"(oldest first, newest last; resolve what his words point at here first) ===")
        if not self.here:
            return head + "\n(nothing in the last day)"
        whole_from = self.now - LAST_STRETCH_S
        keep_whole = {id(i) for i in self.here[-LAST_ITEMS:]} | {id(i) for i in self.here if i.at >= whole_from}
        drawn: List[str] = []
        left = budget
        dropped = 0
        for i, item in enumerate(reversed(self.here)):           # newest first, within the budget
            text = _whole(item, self.now) if id(item) in keep_whole else _one_line(item, self.now)
            if len(text) + 2 > left and id(item) in keep_whole:
                text = _one_line(item, self.now)
            if len(text) + 2 > left:
                dropped = len(self.here) - i
                break
            drawn.append(text)
            left -= len(text) + 2
        drawn.reverse()
        if dropped:
            drawn.insert(0, f"({dropped} earlier item{'s' if dropped != 1 else ''} of the last day left out for length)")
        return head + "\n" + "\n\n".join(drawn)

    def _render_state(self) -> str:
        out: List[str] = [render_requests(self.requests)] if self.requests else []
        if self.open_asks or self.proof_questions:
            out.append("=== OPEN: waiting on him now (newest first) ===")
        for q in self.proof_questions:
            out.append(f"{q['ref']} · his words on the proof {q['proof'] or '(not in this window)'} (he tapped "
                       f"{q['tap']}) · asked {_ago(self.now, q['asked_at'])}\n  question: {q['question']}\n  his next "
                       f"message is his words on that proof, whatever they ask for: wants feedback, refers_to "
                       f"{q['proof'] or q['ref']}")
        if self.open_asks:
            for a in self.open_asks:
                line = f"{a['ref']} · {a['kind']}"
                if a.get("about"):
                    line += f" · for: {a['about']}"
                if a.get("task"):
                    line += f" · task {a['task']}"
                if a.get("asked_at"):
                    line += f" · asked {_ago(self.now, a['asked_at'])}"
                if a.get("card_here"):
                    line += " · its card is in this chat"
                if a.get("question"):
                    line += f"\n  question: {a['question']}"
                if a.get("options"):
                    line += f"\n  its choices: {' | '.join(a['options'])}"
                out.append(line)
        if self.running:
            out.append("=== WORK RUNNING OR QUEUED FOR HIM ===")
            for r in self.running:
                line = f"{r['ref']} · {r['name']} · {r['state']} · started {_ago(self.now, r['started'])}"
                if r.get("where"):
                    line += f" · asked for in {r['where']}"
                if r.get("task"):
                    line += f" · task {r['task']}"
                if r.get("step"):
                    line += f"\n  last step: {r['step']}"
                out.append(line)
        if self.tasks:
            out.append("=== HIS TASKS TOUCHED LATELY (newest first) ===")
            out += [f"T{t['id']} · {t['title']} · {t['state']} · last touched {_ago(self.now, t['updated'])}"
                    + (f" · {t['work']}" if t.get("work") else "") for t in self.tasks]
        if self.inbox:
            out.append("=== ALSO IN HIS EVENT INBOX, NOT HANDLED YET ===")
            out += [f"E{e['id']} · {e['kind']} · {_ago(self.now, e['at'])} · {e['text']}" for e in self.inbox]
        return "\n".join(out)

    def _render_background(self, budget: int) -> str:
        if not self.background:
            return ""
        head = ("=== BACKGROUND: what happened elsewhere lately (his other chats with you, what you sent to other "
                "people and groups). Only for an idea of what is going on; his words do not point here unless he "
                "names it ===")
        lines: List[str] = []
        left = budget
        for item in reversed(self.background):
            text = _one_line(item, self.now)
            if len(text) + 1 > left:
                break
            lines.append(text)
            left -= len(text) + 1
        lines.reverse()
        return head + "\n" + "\n".join(lines) if lines else ""


# ---- drawing items ----------------------------------------------------------------------------------------

def _ago(now: float, at: Any) -> str:
    try:
        age = max(0.0, float(now) - float(at or 0))
    except (TypeError, ValueError):
        return "at an unknown time"
    if not at:
        return "at an unknown time"
    if age < 60:
        return "just now"
    if age < 3600:
        return f"{int(age // 60)} min ago"
    if age < 48 * 3600:
        return f"{age / 3600:.1f} h ago"
    return f"{int(age // 86400)} days ago"


def _stamp(item: Item, now: float) -> str:
    when = time.strftime("%a %H:%M", time.localtime(item.at)) if item.at else "time not recorded"
    who = {"he": "he wrote", "you": f"you sent · {item.kind}", "decision": "his decision",
           "event": f"reached the gate · {item.kind}"}.get(item.who, item.who)
    where = f" · {item.where}" if item.where else ""
    return f"[{when} · {_ago(now, item.at)} · {item.ref} · {who}{where}]"


def _whole(item: Item, now: float) -> str:
    body = item.text.strip() or "(no words)"
    # Its files by kind, name and size, only when the item is shown whole (an older item's one line stays as it
    # was, so the record's budget reaches as far back as before); where each is stored stays with the reference.
    return "\n".join([_stamp(item, now), body] + list(item.lines) + _file_line(item.files))


def _one_line(item: Item, now: float) -> str:
    words = " ".join(item.text.split()) or " ".join(" ".join(item.lines).split()) or "(no words)"
    if len(words) > LINE_CHARS:
        words = words[: LINE_CHARS - 1].rstrip() + "…"
    return f"{_stamp(item, now)} {words}"


def unanswered(here: List[Item]) -> int:
    """How many of his messages in the conversation came after the last thing the assistant said there (the message
    being read not counted): 0 when the last word was the assistant's or he has written nothing."""
    n = 0
    for item in reversed(here):
        if item.who == "you":
            break
        if item.who == "he" and item.kind == "message":
            n += 1
    return n


def unanswered_line(n: int) -> str:
    times = "once" if n == 1 else f"{n} times"
    return f"He has written {times} since you last said anything to him here."


def his_words(stored: str) -> Tuple[str, str]:
    """(his own words, the first line of what they reply to) from a stored message of his. A reply is stored with
    the message it replies to quoted on top; the record shows that once, as a pointer."""
    text = str(stored or "")
    m = _REPLY_PREFIX.match(text)
    if not m:
        return text.strip(), ""
    quoted = next((ln.strip() for ln in m.group("quoted").splitlines() if ln.strip()), "")
    head = " ".join(m.group("head").split())
    pointer = f"{head}: {quoted}" if quoted else head
    return m.group("rest").strip(), pointer[:LINE_CHARS]


# ---- reading the stores -------------------------------------------------------------------------------------

def _meta(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _buttons(meta: Dict[str, Any]) -> List[str]:
    labels = []
    for row in meta.get("telegram_buttons") or meta.get("buttons") or []:
        for b in (row if isinstance(row, list) else [row]):
            label = str((b or {}).get("text") if isinstance(b, dict) else b or "").strip()
            if label:
                labels.append(label)
    return labels


def _owner_chats(session: Any) -> List[str]:
    """Every chat id the owner's own requests and sends are kept under."""
    from . import ownerroute
    chats = {str(session.chat_id), str(getattr(session, "record_id", "") or "")}
    try:
        for target, meta in ownerroute.targets(session.m).values():
            chats.add(str(target))
            conv = str((meta or {}).get("conversation_id") or "")
            if conv:
                chats.add(conv)
    except Exception:  # noqa: BLE001
        pass
    return sorted(c for c in chats if c)


def _here_targets(session: Any) -> set:
    """The outbox targets of the chat the message arrived in."""
    from . import ownerroute
    out = {str(session.chat_id)}
    try:
        got = ownerroute.targets(session.m).get(str(getattr(session, "mode", "") or ""))
        if got:
            out.add(str(got[0]))
    except Exception:  # noqa: BLE001
        pass
    return out


def _ask_kind(req: Any) -> str:
    from . import askcard, suggestions
    status = getattr(req, "status", None) or {}
    if req.state == suggestions.SUGGESTED:
        return "an offer (yes or no)"
    if _edit_tapped(req):
        return ("a card he tapped Edit on: its question \"Changes?\" waits for what to change in it; a message that "
                "says what to change in it answers it (answer_open_ask), whatever its words")
    if askcard.open_question(req):
        return "a question from a run (any words answer it)"
    if (status.get("ask") or {}).get("kind") == "permission":
        return "a yes-or-no question from a run"
    if status.get("held_message"):
        return "a message held for his yes (yes / no / edit)"
    if status.get("access_request") or (status.get("deferred") or {}).get("kind") == "access":
        return "an access ask (yes / no)"
    if (status.get("deferred") or {}).get("kind") in ("send", "destructive") or status.get("confirm"):
        return "a change held for his yes (yes / no / edit)"
    if status.get("confirm_start"):
        return "whether to start this work (yes / no)"
    return "an approval (yes / no / edit)"


def _edit_tapped(req: Any) -> bool:
    """A pending card he tapped Edit on, whose "Changes?" is still unanswered (gate/cardedit.py)."""
    from . import cardedit
    return req.state in ("pending", "suggested") and cardedit.asked_at(req) > 0


def _ask_question(req: Any) -> str:
    from . import askcard
    if _edit_tapped(req):
        return "Changes?"
    q = askcard.open_question(req)
    if q:
        return q
    status = getattr(req, "status", None) or {}
    ask = status.get("ask") or {}
    held = status.get("held_message") or {}
    words = " ".join(str(ask.get("question") or held.get("label") or "").split())
    return words


_EVENT_KINDS = {"timer": "a follow-up or a review of a proof", "external": "an item from a feed",
                "goal": "a goal's work", "proof": "a review of a proof"}


def _message_files(text: str, meta: Any, index: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The files one of his messages carried: the images and attachments its text names (as a file sent directly
    is kept), and what the file store kept with its message id. References only, never the content."""
    from . import replyfiles
    meta = _meta(meta)
    mid = str(meta.get("message_id") or "")
    out = replyfiles._from_message_text(str(text or ""), mid, "")
    if mid and index is not None:
        seen = {f["path"] for f in out}
        out += [f for f in _filestore_hits(index, mid) if f["path"] not in seen]
    return out


def _filestore_hits(index: Dict[str, Any], message_id: str) -> List[Dict[str, Any]]:
    from . import replyfiles
    num = message_id.rsplit(":", 1)[-1]
    chat = replyfiles._chat_of(message_id)
    out = []
    try:
        from .. import filestore
        for stored, ent in index.items():
            if not isinstance(ent, dict) or str(ent.get("message_id") or "") not in (num, message_id):
                continue
            if chat and str(ent.get("chat_id") or "") not in ("", chat):
                continue
            path = filestore.file_path(stored, ent)
            if path:
                out.append(replyfiles.ref(path, name=str(ent.get("original_name") or ""), message_id=message_id))
    except Exception:  # noqa: BLE001
        return out
    return out


def _file_line(files: List[Dict[str, Any]]) -> List[str]:
    from . import replyfiles
    return ["files: " + "; ".join(replyfiles.short(f) for f in files)] if files else []


def _inbox_item(rec: Record, e: Dict[str, Any], mode: str, index: Optional[Dict[str, Any]] = None) -> None:
    """One inbox event as an item: his message (here when on the arriving surface), or another event of his inbox."""
    from . import ownertext
    kind = str(e.get("kind") or "message")
    at = float(e.get("created_at") or 0)
    ref = str(e.get("_ref") or f"E{e.get('id')}")
    if kind != "message":
        first = " ".join(str(e.get("body") or "").split())
        rec.here.append(Item(at=at, ref=ref, who="event", kind=_EVENT_KINDS.get(kind, kind), text=first[:600]))
        return
    words, pointer = his_words(str(e.get("body") or ""))
    words = ownertext.strip_routing(words)
    here = str(e.get("mode") or "") == mode
    other = ownertext.SURFACE.get(str(e.get("mode") or ""), str(e.get("mode") or ""))
    lines = [f"(a reply to {pointer})"] if pointer else []
    files = _message_files(str(e.get("body") or ""), e.get("meta_json"), index) if here else []
    # A tapback is his, but not words that wait for an answer (unanswered()).
    said = "reaction" if _meta(e.get("meta_json")).get("reaction") else "message"
    item = Item(at=at, ref=ref, who="he", kind=said, text=words, here=here,
                where="" if here else f"on his {other} chat with you", lines=lines, files=files)
    (rec.here if here else rec.background).append(item)


def build(session: Any, body: str, *, now: Optional[float] = None, since_s: float = WINDOW_S,
          kind: str = "message") -> Record:
    """The record around one event of the owner's (`kind`: his message by default; a tap, a proof's review, a feed
    item or a follow-up coming due read the same record), in one of his own chats, read from the loop's stores now.
    Never raises: a part that cannot be read is left out and logged."""
    from . import ownertext, sentcontext
    now = time.time() if now is None else float(now)
    store = session.m.store
    mode = str(getattr(session, "mode", "") or "")
    surface = ownertext.SURFACE.get(mode, mode or "chat")
    rec = Record(now=now, surface=surface, message=str(body or ""))
    since = now - since_s
    inbound_id = getattr(session, "inbound_id", None)
    rec.message_ref = f"M{inbound_id}" if inbound_id else ""
    meta0 = getattr(session, "reply_meta", None) or {}
    if str(meta0.get("console_goal") or "").isdigit():
        try:
            from . import goaldrive
            rec.about_goal = goaldrive.about(store, int(meta0["console_goal"]))
        except Exception:  # noqa: BLE001
            logger.exception("[record] the goal his message is about could not be read")
    rec.event = {"kind": kind, "inbox_ids": [int(x) for x in meta0.get("_inbox_event_ids") or []],
                 "origin": {"channel": surface, "chat": str(getattr(session, "chat_id", "")),
                            "reply_to": sentcontext.reply_to_of(meta0) or "",
                            "session": str(meta0.get("claude_session") or meta0.get("session_id") or "")}}

    # The assistant's sends, everywhere (the owner's own view), with proofs joined to their records and the reply
    # joined to the message it points at: one read, through the same function every step's context comes from, so
    # what the record shows and what a run is later handed cannot differ.
    try:
        full, judge, reply, replied = sentcontext.read_for_session(session, now=now)
        rec.sent_views = (full, judge, reply)
        rec.replied = replied
        if replied is not None:
            rec.replied_text = sentcontext.render_entry(replied, now, replied=True)
    except Exception:  # noqa: BLE001
        logger.exception("[record] the reply could not be read")
    here_targets = _here_targets(session)
    try:
        meta = getattr(session, "reply_meta", None) or {}
        event = meta.get("replied_to") if isinstance(meta.get("replied_to"), dict) else None
        own = tuple(sorted(set(_owner_chats(session)) | here_targets))
        _, entries = sentcontext.collect(store, record_id=str(session.record_id), owner_view=True, since=since,
                                         reply_to=sentcontext.reply_to_of(meta), event=event,
                                         label=getattr(session.m, "_recipient_label", None), own_targets=own)
    except Exception:  # noqa: BLE001
        logger.exception("[record] the sends could not be read")
        entries = []
    here_to = {f"to this chat on {surface}", "to this chat"} if surface else {"to this chat"}
    open_rids = set()
    proofs_by_token: Dict[str, str] = {}      # a proof's review token -> its newest send in the window (its S ref)
    proof_sends: Dict[str, List[str]] = {}    # and every send of it (its pictures, its caption with the buttons)
    for e in entries:
        tick = str((e.get("_meta") or {}).get("proof_tick") or "")
        if tick:
            proofs_by_token[tick] = f"S{e.get('id')}"
            proof_sends.setdefault(tick, []).append(f"S{e.get('id')}")
    for e in entries:
        here = str(e.get("to") or "") in here_to
        lines = []
        if e.get("media"):
            lines.append(f"caption: {e['words']}" if e.get("words") else "caption: (none)")
            if e.get("shows") and f"shows: {e['shows']}" not in (e.get("proof") or []):
                lines.append(f"shows: {e['shows']}")
            lines += sentcontext.review_lines(e.get("_meta") or {}, now)
        lines += list(e.get("proof") or [])
        m = e.get("_meta") or {}
        labels = _buttons(m)
        rid = m.get("ask_request_id") or m.get("_request_id") or m.get("action_request_id")
        req = None
        if rid:
            try:
                req = store.get_request(int(rid))
            except Exception:  # noqa: BLE001
                req = None
        if labels:
            lines.append("buttons: " + " | ".join(labels))
        if m.get("ask_request_id") and req is not None:
            state = "still open" if req.state == "pending" else f"closed ({req.state})"
            if req.state == "pending":
                open_rids.add(req.id)
            lines.append(f"this card: {state} (Q{req.id})")
        elif req is not None:
            lines.append(f"belongs to: R{req.id} \"{ownertext.one_line(req.summary or '', 120)}\" ({req.state})")
        asked = str(m.get("proof_tick_question") or "")
        if asked:
            # Shown under OPEN only while it is the last thing said here (below); an older one adds nothing to its
            # item, so it never pulls a later message onto its proof.
            q = _proof_question(store, asked, proofs_by_token.get(asked, ""), e, now, proof_sends.get(asked))
            if q["open"] and here:
                rec.proof_questions.append(q)
        text = "" if e.get("media") else str(e.get("words") or "")
        item = Item(at=float(e.get("at") or 0), ref=f"S{e.get('id')}", who="you", kind=str(e.get("kind") or "reply"),
                    text=text, here=here, where="" if here else str(e.get("to") or ""), lines=lines,
                    request_id=int(rid) if rid else None, files=list(e.get("files") or []) if here else [],
                    words=str(e.get("words") or ""))
        if not here and e.get("media"):
            item.text = " ".join(lines[:2])
            item.lines = []
        (rec.here if here else rec.background).append(item)
    rec.sources["sends"] = len(entries)

    # What reached the gate in his inbox (the loop's own record of every event, with where it came from): his own
    # messages (the arriving surface is the conversation; his other surfaces are background) and the other events of
    # his inbox (proof reviews, feed items, follow-ups and timers). Before the inbox kept every event, his messages
    # were only in the message log: read from there when his inbox has none.
    current = {int(x) for x in (getattr(session, "reply_meta", None) or {}).get("_inbox_event_ids") or []}
    try:
        events = (store.inbox_events_since(str(session.record_id), since, limit=HIS_MESSAGES * 2)
                  if hasattr(store, "inbox_events_since") else [])
    except Exception:  # noqa: BLE001
        logger.exception("[record] the inbox could not be read")
        events = []
    try:
        from .. import filestore
        index = filestore.load_index() if filestore.enabled() else {}
    except Exception:  # noqa: BLE001
        index = {}
    if any(e.get("kind") == "message" for e in events):
        for e in events:
            if int(e.get("id") or 0) in current:
                continue                                # the event being read is shown on its own
            _inbox_item(rec, e, mode, index)
        rec.sources["inbox_events"] = len(events)
    else:
        try:
            msgs = [r for r in store.history_rows(str(session.record_id), limit=HIS_MESSAGES)
                    if r.get("kind") == "inbound" and float(r.get("created_at") or 0) >= since]
        except Exception:  # noqa: BLE001
            logger.exception("[record] his messages could not be read")
            msgs = []
        for r in msgs:
            if inbound_id and int(r.get("id") or 0) == int(inbound_id):
                continue
            _inbox_item(rec, {"id": r.get("id"), "kind": "message", "mode": r.get("mode"), "body": r.get("text"),
                              "created_at": r.get("created_at"), "_ref": f"M{r.get('id')}"}, mode)
        rec.sources["his_messages"] = len(msgs)

    # His decisions on cards (a tap, or a typed yes or no), from the task ledger.
    try:
        events = store.decision_events(str(session.record_id), since, kinds=DECISION_KINDS) \
            if hasattr(store, "decision_events") else []
    except Exception:  # noqa: BLE001
        logger.exception("[record] his decisions could not be read")
        events = []
    for ev in events:
        rec.here.append(Item(at=float(ev.get("created_at") or 0), ref=f"D{ev.get('id')}", who="decision",
                             kind="tap", text=" ".join(str(ev.get("text") or "").split()),
                             request_id=int(ev["request_id"]) if ev.get("request_id") else None))
    rec.sources["decisions"] = len(events)
    # A card he tapped Edit on asks "Changes?" in a message of its own, a reply on the card that stays as it was
    # (gate/editanswer.py): it is said at the moment of the tap, so what was said after it (and whether his message
    # follows it at once) reads in order.
    try:
        from . import cardedit
        mine = set(_owner_chats(session))
        for req in cardedit.waiting(store):
            at = cardedit.asked_at(req)
            if at >= since and req.chat_id in mine:
                rec.here.append(Item(at=at, ref=f"Q{req.id}", who="you", kind="question after his Edit tap",
                                     text="Changes?", request_id=req.id))
    except Exception:  # noqa: BLE001
        logger.debug("[record] a card's Edit question could not be read", exc_info=True)
    rec.here.sort(key=lambda i: (i.at, i.ref))
    rec.background.sort(key=lambda i: (i.at, i.ref))
    # A proof's question is waiting on him only while it is the last thing said here: once anything was sent or said
    # after it, his message is read on its own.
    said = [i for i in rec.here if i.who in ("you", "he")]
    last = said[-1].ref if said and said[-1].who == "you" else ""
    rec.proof_questions = [q for q in rec.proof_questions if q["ref"] == last]
    rec.unanswered = unanswered(rec.here)

    chats = _owner_chats(session)
    _open_asks(rec, store, chats, here_targets, open_rids)
    rec.requests = request_states(session, [i.request_id for i in rec.here if i.request_id]
                                  + [a["request_id"] for a in rec.open_asks])
    _running(rec, store, chats, session)
    _tasks(rec, store, str(session.record_id))
    _inbox(rec, store, str(session.record_id), (getattr(session, "reply_meta", None) or {}).get("_inbox_event_ids") or [])
    return rec


def _proof_question(store: Any, token: str, proof_ref: str, e: Dict[str, Any], now: float,
                    refs: Optional[List[str]] = None) -> Dict[str, Any]:
    """The question asked after a Comment or Disapprove tap on a proof (gate/proofreview.py), with whether it still
    waits for his words: the proof's own record says so (its question is cleared once his words are kept)."""
    from . import proofreview
    asking = None
    try:
        item = proofreview._load(store, token) or {}
        asking = proofreview._asking(item)
    except Exception:  # noqa: BLE001
        logger.debug("[record] a proof's question could not be read", exc_info=True)
    refs = list(refs or [])
    at = float((asking or {}).get("at") or e.get("at") or 0)
    still = bool(asking) and now - at <= proofreview.ANSWER_WINDOW_S
    kind = str((asking or {}).get("kind") or "comment")
    return {"ref": f"S{e.get('id')}", "proof": proof_ref, "refs": refs, "token": token, "open": still,
            "tap": "Disapprove" if kind == "disapprove" else "Comment", "asked_at": at,
            "question": " ".join(str(e.get("words") or "").split())[:200]}


def _task_label(store: Any, rid: int) -> str:
    try:
        tid = store.task_id_for_request(int(rid))
        task = store.get_task(int(tid)) if tid else None
    except Exception:  # noqa: BLE001
        return ""
    if not task:
        return ""
    from . import ownertext
    return f"T{task['id']} \"{ownertext.one_line(task.get('title') or '', 100)}\""


def _open_asks(rec: Record, store: Any, chats: List[str], here_targets: set, open_rids: set) -> None:
    from . import cardedit, ownertext
    try:
        pending = [r for r in store.pending() if r.chat_id in chats or r.id in open_rids]
    except Exception:  # noqa: BLE001
        logger.exception("[record] open asks could not be read")
        return
    try:
        from . import suggestions
        pending += [r for r in store.recent_requests(state=suggestions.SUGGESTED, limit=20)
                    if r.chat_id in chats and r.id not in {p.id for p in pending}]
    except Exception:  # noqa: BLE001
        pass
    pending.sort(key=lambda r: float(r.updated_at or 0), reverse=True)
    for req in pending[:OPEN_ASKS_MAX]:
        status = req.status or {}
        options = [str(o) for o in ((status.get("ask") or {}).get("options") or []) if str(o or "").strip()]
        rec.open_asks.append({
            "ref": f"Q{req.id}", "request_id": req.id, "kind": _ask_kind(req),
            "about": ownertext.one_line(req.summary or req.original_message or "", 140),
            "question": _ask_question(req), "options": options,
            "asked_at": (cardedit.asked_at(req) if _edit_tapped(req) else float(req.updated_at or 0)),
            "task": _task_label(store, req.id), "card_here": req.id in open_rids})


def _running(rec: Record, store: Any, chats: List[str], session: Any = None) -> None:
    """What runs for him. In his direct chat that is his own work from every chat, with what is paused part-way on a
    card elsewhere: he asks in a group, and says "stop" or "use the other one" here (2026-12-23)."""
    from . import ownertext, wording
    try:
        everywhere = session is not None and not session.in_group()
    except Exception:  # noqa: BLE001 - unknown is a group: only its own work is shown
        everywhere = False
    asked = {a["request_id"] for a in rec.open_asks}

    def listed(r: Any) -> bool:
        status = r.status or {}
        if r.schedule_id or status.get("feed_source"):
            return False
        if r.chat_id in chats:
            return r.state != "pending"                 # paused here: its card is listed among the open ones
        if not everywhere or not session._owners_request(r):
            return False
        return r.state != "pending" or (r.id not in asked and bool((status.get("deferred") or {}).get("session_id"))
                                        and rec.now - float(r.updated_at or 0) <= WINDOW_S)
    try:
        rows = [r for state in ("running", "approved", "pending") for r in store.requests_in_state(state) if listed(r)]
    except Exception:  # noqa: BLE001
        logger.exception("[record] running work could not be read")
        return
    rows.sort(key=lambda r: float(r.created_at or 0), reverse=True)
    for req in rows[:RUNNING_MAX]:
        step = ""
        try:
            step = wording.latest_step_from_tool_calls((req.status or {}).get("tool_calls")) or ""
        except Exception:  # noqa: BLE001
            step = ""
        rec.running.append({"ref": f"R{req.id}", "request_id": req.id,
                            "name": ownertext.one_line(req.summary or "", 120),
                            "state": {"running": "running", "pending": "paused until he answers its card"}.get(
                                req.state, "queued to run"),
                            "where": "" if req.chat_id in chats else (_group_title(store, req.chat_id) or "another chat"),
                            "started": float(req.created_at or 0), "task": _task_label(store, req.id),
                            "step": ownertext.one_line(str(step), 160), "scopes": list(req.scopes or [])})


def _group_title(store: Any, chat_id: str) -> str:
    try:
        return str(store.group_title(chat_id) or "")
    except Exception:  # noqa: BLE001
        return ""


def _tasks(rec: Record, store: Any, record_id: str) -> None:
    from . import ownertext
    try:
        ids = store.task_ids_for_chat(record_id, limit=TASKS_MAX)
    except Exception:  # noqa: BLE001
        logger.exception("[record] tasks could not be read")
        return
    for tid in ids:
        try:
            t = store.get_task(int(tid))
        except Exception:  # noqa: BLE001
            t = None
        if t:
            rec.tasks.append({"id": int(t["id"]), "title": ownertext.one_line(t.get("title") or "", 120),
                              "state": str(t.get("state") or ""), "updated": float(t.get("updated_at") or 0),
                              "work": _work_under_way(store, int(t["id"]))})


def _work_under_way(store: Any, tid: int) -> str:
    """Whether this task's own work is running now, or paused until he answers, in whatever chat it was started."""
    try:
        states = {("running" if r.state in ("running", "approved") else "waiting") for r in store.requests_for_task(tid)
                  if not r.schedule_id and (r.state in ("running", "approved")
                                            or (r.state == "pending" and (r.status or {}).get("deferred")))}
    except Exception:  # noqa: BLE001
        return ""
    return "its work is running now" if "running" in states else "its work waits for his answer" if states else ""


def _inbox(rec: Record, store: Any, lane: str, exclude: List[Any]) -> None:
    from . import ownertext
    if not hasattr(store, "open_inbox_events"):
        return
    try:
        rows = store.open_inbox_events(lane, [int(x) for x in exclude or []], limit=INBOX_MAX)
    except Exception:  # noqa: BLE001
        logger.exception("[record] the event inbox could not be read")
        return
    for r in rows:
        rec.inbox.append({"id": int(r["id"]), "kind": str(r.get("kind") or "message"),
                          "at": float(r.get("created_at") or 0),
                          "text": ownertext.one_line(his_words(str(r.get("body") or ""))[0], 160)})


def summary(rec: Record) -> Dict[str, Any]:
    """What the record holds, by count, for a log line (never its words)."""
    return {"here": len(rec.here), "background": len(rec.background), "open": len(rec.open_asks) + len(rec.proof_questions),
            "running": len(rec.running), "tasks": len(rec.tasks), "inbox": len(rec.inbox),
            "reply": rec.replied is not None, **rec.sources}


def request_states(session: Any, referenced: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    """Recent request evidence, plus older cards explicitly present in this conversation."""
    from . import outside
    store = session.m.store
    chats = set(_owner_chats(session))
    rows = {r.id: r for r in store.recent_requests(limit=100) if r.chat_id in chats}
    for rid in referenced or []:
        req = store.get_request(rid)
        if req is not None:
            rows[req.id] = req
    return [{"id": r.id, "name": r.summary, "state": r.state,
             "created": r.created_at, "updated": r.updated_at,
             "started": (r.status or {}).get("started_at"),
             "finished": (r.status or {}).get("finished_at"),
             "stopped": (r.status or {}).get("cancelled_at") if (r.status or {}).get("cancelled") else None,
             "himself": outside.said((r.status or {}).get(outside.NOTE)),
             "evidence": r.state in ("done", "drafted") or
             any(t.get("ok") for t in (r.status or {}).get("tool_results", [])) or
             bool((r.status or {}).get("sends"))}
            for r in rows.values()]


def render_requests(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return ""
    return ("=== REQUEST STATES (recorded facts; a pending card is not completed work) ===\n" +
            "\n".join(f"R{r['id']} · {r['name']} · {r['state']} · created {r['created']} · "
                      f"updated {r['updated']} · started {r['started'] or 'not recorded'} · "
                      f"finished {r['finished'] or 'not recorded'} · "
                      f"completion evidence: {'yes' if r['evidence'] else 'none'}"
                      + (f" · {r['himself']}" if r.get("himself") else "") for r in rows))


_COMPLETED = re.compile(r"\b(?:(?:is|are|was|were|has been|have been)\s+(?:already\s+)?"
                        r"(?:done|finished|completed|sent|created|saved)|"
                        r"(?:I|we|I've|we've)\s+(?:have\s+)?(?:already\s+)?"
                        r"(?:finished|completed|sent|created|saved))\b", re.I)


def truthful_reply(text: str, rows: List[Dict[str, Any]]) -> str:
    """Correct only explicit completion claims naming an item without completion evidence."""
    parts = re.split(r"(?<=[.!?])\s+|\n", text)
    for i, sentence in enumerate(parts):
        if not _COMPLETED.search(sentence) or sentence.rstrip().endswith("?"):
            continue
        for r in rows:
            name = str(r['name'] or '').strip()
            named = (len(name) >= 4 and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", sentence, re.I))
            if not named and not re.search(r"(?:#|\bR)" + str(r['id']) + r"\b", sentence):
                continue
            if r['evidence']:
                continue
            state = r['state']
            detail = "pending; it has not run" if state in ("pending", "approved", "suggested") and not r['started'] else state
            parts[i] = f"{name or 'That request'} is {detail}."
            break
    return no_false_stop(" ".join(parts) if parts != re.split(r"(?<=[.!?])\s+|\n", text) else text, rows)


# "Stopped as instructed." at the start of a line or sentence, and "... before you stopped the run": the two ways a
# run words a stop it believes the owner ordered. Only the run, task, request or work itself: "I stopped the
# server as you asked" is about something else and is left alone.
_STOP_PREFIX = re.compile(
    r"(^[ \t]*(?:[\u2022*-][ \t]+)?|(?<=[.!?]\s))(?:I(?:'ve| have)?\s+)?(?:stopped|halted|paused|cancell?ed)"
    r"(?:\s+(?:here|the (?:run|task|work|request)))?,?\s+as\s+(?:you\s+)?"
    r"(?:instructed|asked|requested|told|directed)(?:\s+me)?(?:\s+to)?[ \t]*(?:[.!:;,]|[\u2014\u2013-])?[ \t]*(\w)?",
    re.I | re.M)
_YOU_STOPPED = re.compile(
    r",?\s*\b(?:before|after|when|once|because|since|as|until)\s+you\s+"
    r"(?:stopped|cancell?ed|interrupted|halted|declined|rejected|paused)\s+"
    r"(?:(?:the|this|that)\s+(?:run|task|request|work)|me)\b", re.I)
RECENT_STOP_S = 1800


def no_false_stop(text: str, rows: List[Dict[str, Any]]) -> str:
    """A reply may say the owner stopped the work only when the record shows he did.

    A call that is cut off comes back to the run with the client's stock words ("The user doesn't want to take
    this action right now"), and a run can take that for the owner's order and report "Stopped as instructed".
    When no request of his was stopped by him in the last half hour, that claim is taken out and the rest of
    the reply (what was done, what was not) stands."""
    now = time.time()
    if any(r.get("stopped") and now - float(r["stopped"]) < RECENT_STOP_S for r in rows):
        return text
    out = _STOP_PREFIX.sub(lambda m: m.group(1) + (m.group(2) or "").upper(), text)
    out = _YOU_STOPPED.sub("", out)
    if out == text:
        return text
    lines = [ln for ln in out.split("\n") if ln.strip() not in ("\u2022", "*", "-")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out or text
