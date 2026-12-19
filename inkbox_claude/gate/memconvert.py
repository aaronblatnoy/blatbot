"""The episodes already in memory, as pointers: a dry run of what keeping pointers would change, and the step itself.

gate/mempointer.py makes every new episode of a pointer kind keep a pointer to its original. The episodes written
before it still keep whole copies. This module works out, for each of them, the pointer it would keep, from what is
already recorded (no model): the episode's own name and words, the ledgers' own state (which mailbox a key is, which
gateway chat a conversation is, who was on a mail), and the gateway's `messages`, `requests` and `meeting_notes` rows.

An episode gets its pointer only when the original that pointer would open is CONFIRMED to be the same thing: its
stored words are the original's words, and the times agree where both are recorded (confirm_words, TIME_S). A name
alone is never trusted: the store's row numbers began again from 1 when it moved to a new database, so many old
`msg-<n>` episodes share a name with a later, different message. One that cannot be confirmed (none or more than one
original matches) stays whole, counted under "the original could not be confirmed" and why. So does one whose words
are no longer than the pointer that would replace them (nothing saved).

The comparison, per kind (words are compared with whitespace as single spaces, after the "<who>: " the memory
service puts in front of every episode's words; an episode clipped at its writer's limit, ending "[clipped]", matches
an original that begins with the words it kept):

  msg      the stored row: the episode's words are the row's words (the bridge's group marker left out), or the words
           a later message added to that row; and the episode's time is within TIME_S of the row's (for added words:
           from the row's time to an hour after). The row with the episode's number is tried, and every row stored
           within TIME_S of the episode's time; exactly one must match. The pointer names the one that does.
  task     an msg episode that is a finished task's note ("Task #N ...\nResult:\n..."): the request's own record.
           Its summary is in the note's first line, its stored result is the note's result, and it was created before
           the note was written (a later request given the same number was not).
  granola  the stored meeting note: the words the graph was given (gate/meetingnotes.py body, without transcript and
           background), and the time it was held.
  wa       the gateway's own stored rows of the conversation's chat: every line of the day is a stored row of that chat
           with the same words, said within minutes of its time (whatsappledger.rows_hold, the rule that now keeps such
           a day from being written twice).
  gmail, tgacct   the mailbox, the owner's chat account: outside systems. Opened through their own read tools only with
           --open-outside (then the words opened must be the episode's); otherwise not confirmed.
  claude   the session file is on the owner's own computer, which this server never opens: never confirmed.

  inkbox-claude memory pointers                      the dry run: per kind, items, confirmed, not confirmed (by
                                                     reason), kept whole because shorter, and the characters now and
                                                     after. Changes nothing.
  inkbox-claude memory pointers --apply              the step: in resumable batches (--batch), each batch's words
                                                     first appended to a local backup file (--backup), then each
                                                     episode's content replaced only if it is still exactly those
                                                     words. A second run continues after the last episode done.
  inkbox-claude memory pointers --undo <backup>      puts every backed-up episode's words back (where it still keeps
                                                     the pointer written for it).

The facts and their ties to episodes are never touched: only an episode's content changes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import mempointer

logger = logging.getLogger(__name__)

PAGE = 200
BATCH = 100
TIME_S = 600.0                  # an episode's time and its original's agree to this (the store re-dates a row it
                                # learns arrived or was sent earlier; a number used again is weeks apart)
APPENDED_S = 3600.0             # words added to a stored row later are learned up to this long after the row
UNCONFIRMED = "the original could not be confirmed"
SHORTER = "its words are no longer than its pointer"
OUTSIDE = ("mail", "telegram")  # systems a dry run opens only with --open-outside
Q_SET = ("MATCH (e:Episodic {uuid: $id, group_id: $g}) WHERE e.content = $old "
         "SET e.content = $new RETURN e.uuid AS id")


# ---- what is already recorded -----------------------------------------------------------------------------------------
class Recorded:
    """The records a pointer is built from and confirmed against. Each lookup answers None when it does not know
    (tests pass fakes). open_outside: the mailbox and the chat account are opened to compare (reads only)."""

    def __init__(self, store: Any = None, *, mailboxes: Optional[Dict[str, Tuple[str, str]]] = None,
                 mail_people: Optional[Callable[[str], Any]] = None, ledger_chat: Optional[Callable[[str], Any]] = None,
                 open_outside: bool = False):
        self.store = store
        self._mailboxes = mailboxes
        self._mail_people = mail_people
        self._ledger_chat = ledger_chat
        self.open_outside = open_outside

    def message(self, message_id: int) -> Optional[Dict[str, Any]]:
        if self.store is None:
            return None
        from . import episodes
        return episodes.message_row(self.store, int(message_id))

    def messages_near(self, at: float, window: float = TIME_S) -> List[Dict[str, Any]]:
        """Every stored message (system rows too) within `window` seconds of a time."""
        if self.store is None:
            return []
        from . import episodes
        return episodes.message_rows(self.store, since=at - window, until=at + window, include_system=True, limit=200)

    def request(self, request_id: int) -> Any:
        try:
            return self.store.get_request(int(request_id)) if self.store is not None else None
        except Exception:  # noqa: BLE001
            return None

    def speaker(self, chat_id: str) -> str:
        try:
            return self.store.memory_speaker(chat_id) if self.store is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    def note(self, note_id: str) -> Optional[Dict[str, Any]]:
        if self.store is None:
            return None
        from . import meetingnotes
        return meetingnotes.get(self.store, note_id)

    def mailbox(self, key: str) -> Optional[Tuple[str, str]]:
        if self._mailboxes is None:
            from .. import mailledger
            self._mailboxes = {mailledger.account_key(s, a): (s, a) for s, a in mempointer._mailboxes()}
        return self._mailboxes.get(key)

    def mail_people(self, name: str) -> Any:
        if self._mail_people is None:
            from . import mailpeople
            self._mail_people = mailpeople.of
        return self._mail_people(name)

    def ledger_chat(self, name: str) -> Optional[str]:
        if self._ledger_chat is None:
            from . import brainaccess
            self._ledger_chat = brainaccess.ledger_chat
        return self._ledger_chat(name)

    def open(self, p: "mempointer.Pointer") -> Tuple[Optional[str], str]:
        """The original a pointer opens, through its system's own reader; an outside one only with open_outside."""
        if p.system in OUTSIDE and not self.open_outside:
            return None, "it lives outside and was not opened to compare (--open-outside opens it)"
        return mempointer.open_original(p, self.store)


# ---- comparing words --------------------------------------------------------------------------------------------------
def _n(text: Any) -> str:
    return " ".join(str(text or "").split())


def _spoken(content: Any) -> List[str]:
    """The episode's words without the "<who>: " the memory service put in front: every split at a ": " in the
    first 200 characters of its first line (a name may itself hold one), as single-spaced text."""
    raw = str(content or "")
    first = raw.split("\n", 1)[0][:200]
    out, i = [], first.find(": ")
    while i > 0:
        out.append(_n(raw[i + 2:]))
        i = first.find(": ", i + 1)
    return out


def same_words(episode_words: str, original: Any) -> bool:
    """One episode's words (already without the speaker) against an original's: the same, or an episode clipped at
    its writer's limit ("... [clipped]") whose kept words begin the original."""
    a, b = _n(episode_words), _n(original)
    if not a or not b:
        return False
    if a == b:
        return True
    if a.endswith("[clipped]"):
        kept = a[:-len("[clipped]")].rstrip()
        return len(kept) >= 200 and b.startswith(kept)
    return False


def confirm_words(content: Any, original: Any) -> bool:
    return any(same_words(w, original) for w in _spoken(content))


def _ts(value: Any) -> Optional[float]:
    return mempointer._ts(value) if value not in (None, "") else None


def _msg_match(row: Dict[str, Any], content: str, at: Optional[float]) -> Tuple[bool, str]:
    """Whether one stored row is this msg episode's original (see the module's note), and if not, why."""
    whole = mempointer.row_words(row.get("text"))
    t = _ts(row.get("created_at"))
    if confirm_words(content, whole):
        if at is not None and t is not None and abs(at - t) > TIME_S:
            return False, "its time differs"
        return True, ""
    parts = str(row.get("text") or "").split("\n\n")
    for i in range(1, len(parts)):
        if confirm_words(content, "\n\n".join(parts[i:])):
            if at is not None and t is not None and not (t - TIME_S <= at <= t + APPENDED_S):
                return False, "its time differs"
            return True, ""
    return False, "its words differ"


def _confirm_message(number: int, content: str, at: Optional[float], rec: Recorded) -> Tuple[Optional[Dict[str, Any]], str]:
    """(the one stored row this episode's words and time confirm, "") or (None, why)."""
    rows: Dict[int, Dict[str, Any]] = {}
    own = rec.message(number)
    if own:
        rows[int(own["id"])] = own
    if at is not None:
        for r in rec.messages_near(at):
            rows.setdefault(int(r["id"]), r)
    hits, why_own = [], "no stored message has its words"
    for mid, r in rows.items():
        ok, why = _msg_match(r, content, at)
        if ok:
            hits.append(r)
        elif mid == number:
            why_own = why
    if len(hits) == 1:
        return hits[0], ""
    if len(hits) > 1:
        return None, "more than one stored message matches"
    return None, why_own


# ---- one episode's pointer ----------------------------------------------------------------------------------------------
def kind_for(row: Dict[str, Any]) -> str:
    """The kind an existing episode is counted as: its name's prefix, except an msg episode that is a finished
    task's note, which is its own kind ("task")."""
    from . import taskresult
    prefix = mempointer.kind_of(row.get("name")) or "(no prefix)"
    if prefix == "msg" and any(taskresult.split(w) for w in _spoken_raw(row.get("content"))):
        return "task"
    return prefix


def _spoken_raw(content: Any) -> List[str]:
    """As _spoken, with the line breaks kept (a task's note is read by its lines)."""
    raw = str(content or "")
    first = raw.split("\n", 1)[0][:200]
    out, i = [], first.find(": ")
    while i > 0:
        out.append(raw[i + 2:])
        i = first.find(": ", i + 1)
    return out


def pointer_for(row: Dict[str, Any], rec: Recorded) -> Tuple[Optional[mempointer.Pointer], str]:
    """(the pointer this existing episode would keep, "") or (None, why it stays whole). A pointer is given only
    for an original confirmed to be the same thing (see the module's note)."""
    from . import episodes, graphmem
    name = str(row.get("name") or "")
    content = str(row.get("content") or "")
    prefix = kind_for(row)
    k = mempointer.KINDS.get(prefix)
    at = _ts(row.get("at"))
    if k is None:
        return None, "not a kind in the table"
    if k.keep != "pointer":
        return None, "kept whole"
    if mempointer.is_pointer(content):
        return None, "already a pointer"
    if prefix == "task":
        return _task_pointer(content, at, rec)
    if prefix == "msg":
        m = re.fullmatch(r"msg-(\d+)", name)
        if not m or len(m.group(1)) >= 12:
            return None, "written without a message id"
        r, why = _confirm_message(int(m.group(1)), content, at, rec)
        if r is None:
            return None, f"{UNCONFIRMED}: {why}"
        from .ownertext import split_group_tag
        group, _, body = split_group_tag(str(r.get("text") or ""))
        who = _role_of(content) or (rec.speaker(str(r.get("chat_id") or "")) if r.get("kind") == "inbound" else "")
        return graphmem.message_pointer(int(r["id"]), created_at=r.get("created_at"), who=who,
                                        mode=str(r.get("mode") or ""), title=f"group chat {group}" if group else "",
                                        text=body.strip(), chat_id=str(r.get("chat_id") or ""),
                                        row_text=str(r.get("text") or "")), ""
    if prefix == "gmail":
        m = re.fullmatch(r"gmail-([0-9a-f]{16})-(.+)", name)
        if not m:
            return None, "unreadable name"
        box = rec.mailbox(m.group(1))
        if box is None:
            return None, "its mailbox is no longer listed"
        if not rec.mail_people(name):
            # Who was on a mail is read back from its stored words (gate/mailpeople.py backfill): without them kept,
            # its pointer would cost its readers their own correspondence.
            return None, "who was on it is not kept yet"
        fields, body = episodes._mail(_body_of(content))
        from .. import mailledger
        subject = fields.get("subject", "")
        p = mempointer.build("mail", connection=box[0], account=m.group(1), ids={"message": m.group(2)},
                             link=mailledger.mail_link(box[1], m.group(2)), at=row.get("at"),
                             who=[fields["from"]] if fields.get("from") else [], title=subject,
                             gist=mempointer.gist_of(body, title=subject))
        return _opened_confirms(p, content, rec)
    if prefix == "tgacct":
        m = re.fullmatch(r"tgacct-(-?\d+)-(\d+)-(\d+)", name)
        if not m:
            return None, "unreadable name"
        where, _day, lines = episodes._transcript(_body_of(content))
        from .. import accountledger
        p = mempointer.build("telegram", ids={"chat": m.group(1), "first": m.group(2), "last": m.group(3)},
                             link=accountledger.message_link(m.group(1), m.group(2)), at=row.get("at"),
                             who=[ln["who"] for ln in lines], title=where,
                             gist=mempointer.gist_of(lines[0]["text"] if lines else ""))
        return _opened_confirms(p, content, rec)
    if prefix == "wa":
        m = re.fullmatch(r"wa-([0-9a-f]{12})-(\d+)-(\d+)", name)
        if not m:
            return None, "unreadable name"
        chat = rec.ledger_chat(name)
        if not chat:
            return None, "no gateway chat on the ledger's list"
        where, day, lines = episodes._transcript(_body_of(content))
        from .. import whatsappledger
        said = [(episodes._local_ts(day, ln["hm"]) or float(m.group(2)), ln["text"]) for ln in lines]
        if not lines or not whatsappledger.rows_hold(rec.store, chat, said, float(m.group(2)), float(m.group(3))):
            return None, f"{UNCONFIRMED}: its messages are not all stored rows of its chat"
        return mempointer.build("whatsapp", connection="line",
                                ids={"conversation": m.group(1), "first": m.group(2), "last": m.group(3)},
                                at=row.get("at"), who=[ln["who"] for ln in lines], title=where,
                                gist=mempointer.gist_of(lines[0]["text"] if lines else "")), ""
    if prefix == "claude":
        m = re.fullmatch(r"claude-([0-9a-f-]{36})-(\d+)-(\d+)", name)
        if not m:
            return None, "unreadable name"
        head, _, rest = _body_of(content).partition("\n")
        facts = [ln[2:] for ln in rest.split("\n") if ln.startswith("- ")]
        hm = re.search(r", (.+), (\d{4}-\d{2}-\d{2}) \(times", head)
        p = mempointer.build("sessions", connection="Mac",
                             ids={"session": m.group(1), "first": m.group(2), "last": m.group(3)}, at=row.get("at"),
                             title=f"{hm.group(1)}, {hm.group(2)}" if hm else "",
                             gist=mempointer.gist_of(" ".join(facts)))
        return _opened_confirms(p, content, rec)
    if prefix == "granola":
        m = re.fullmatch(r"granola-([A-Za-z0-9_-]{4,80})", name)
        note = rec.note(m.group(1)) if m else None
        if not note:
            return None, f"{UNCONFIRMED}: no stored meeting note has its number"
        from . import meetingnotes
        if not confirm_words(content, meetingnotes.body(dict(note, transcript=None, context=""))):
            return None, f"{UNCONFIRMED}: its words differ"
        held = float(note.get("held_at") or 0) or None
        if at is not None and held is not None and abs(at - held) > TIME_S:
            return None, f"{UNCONFIRMED}: its time differs"
        return meetingnotes.pointer_of(note), ""
    return None, "no rule for this kind"


def _opened_confirms(p: mempointer.Pointer, content: str, rec: Recorded) -> Tuple[Optional[mempointer.Pointer], str]:
    """The pointer, when the original it opens holds the episode's words; else why not."""
    text, why = rec.open(p)
    if text is None:
        return None, f"{UNCONFIRMED}: {why}"
    if not confirm_words(content, text):
        return None, f"{UNCONFIRMED}: its words differ"
    return p, ""


def _task_pointer(content: str, at: Optional[float], rec: Recorded) -> Tuple[Optional[mempointer.Pointer], str]:
    from . import taskresult
    parts = next((x for x in (taskresult.split(w) for w in _spoken_raw(content)) if x), None)
    if parts is None:
        return None, "no rule for this kind"
    rid, head, result = parts
    req = rec.request(rid)
    if req is None:
        return None, f"{UNCONFIRMED}: no request has its number"
    status = getattr(req, "status", None) or {}
    stored = [taskresult.result_of(req), str(status.get("summary") or status.get("error") or "").strip()]
    summary = _n(getattr(req, "summary", ""))
    if (summary and summary not in _n(head)) or not any(same_words(result, s) for s in stored if s):
        return None, f"{UNCONFIRMED}: its words differ"
    created = float(getattr(req, "created_at", 0) or 0)
    if at is not None and created and created > at + TIME_S:
        return None, f"{UNCONFIRMED}: its time differs"
    return taskresult.pointer_of(req, taskresult.result_of(req), at=at), ""


def _body_of(content: str) -> str:
    """The episode's words without the service's "<role>: " in front (POST /messages stores who said it first)."""
    for lead in ("Owner mail: ", "Claude Code session: ", "Meeting notes: "):
        if content.startswith(lead):
            return content[len(lead):]
    m = re.match(r"(?:Telegram|WhatsApp) (?:direct chat with .+?|group chat .+?): (?=(?:Telegram|WhatsApp) )", content)
    return content[m.end():] if m else content


def _role_of(content: str) -> str:
    m = re.match(r"([^:\n]{1,120}): ", content)
    return m.group(1).strip() if m else ""


# ---- the dry run -------------------------------------------------------------------------------------------------------
def tally(rows: Iterable[Dict[str, Any]], rec: Recorded) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """(per kind: items, confirmed, not_confirmed {why: n}, shorter, already, chars_now, chars_after; the changes:
    {id, name, old, new}). chars_now is every item's words; chars_after the same with each change made."""
    report: Dict[str, Dict[str, Any]] = {}
    changes: List[Dict[str, Any]] = []
    for row in rows:
        prefix = kind_for(row)
        k = mempointer.KINDS.get(prefix)
        old = str(row.get("content") or "")
        r = report.setdefault(prefix, {"keep": k.keep if k else "unknown", "items": 0, "confirmed": 0,
                                       "not_confirmed": {}, "shorter": 0, "already": 0,
                                       "chars_now": 0, "chars_after": 0})
        r["items"] += 1
        r["chars_now"] += len(old)
        r["chars_after"] += len(old)
        if not k or k.keep != "pointer":
            continue
        try:
            p, why = pointer_for(row, rec)
        except Exception as exc:  # noqa: BLE001 - one unreadable episode stays whole, the rest go on
            p, why = None, f"{UNCONFIRMED}: it could not be read ({type(exc).__name__})"
        if p is not None and not mempointer.valid(p):
            p, why = None, "its pointer would not be valid"
        if p is None:
            if why == "already a pointer":
                r["already"] += 1
            else:
                r["not_confirmed"][why] = r["not_confirmed"].get(why, 0) + 1
            continue
        r["confirmed"] += 1
        new = mempointer.render(p)
        if mempointer.shorter_than_pointer(old, new):
            r["shorter"] += 1
            continue
        r["chars_after"] += len(new) - len(old)
        changes.append({"id": str(row.get("id") or ""), "name": str(row.get("name") or ""), "old": old, "new": new})
    return report, changes


def text_report(report: Dict[str, Dict[str, Any]]) -> str:
    lines = [f"{'kind':<9}{'keep':<9}{'items':>7}{'confirmed':>11}{'not conf.':>11}{'shorter':>9}"
             f"{'chars now':>12}{'after':>11}"]
    for prefix in sorted(report, key=lambda p: -report[p]["items"]):
        r = report[prefix]
        lines.append(f"{prefix:<9}{r['keep']:<9}{r['items']:>7}{r['confirmed']:>11}"
                     f"{sum(r['not_confirmed'].values()):>11}{r['shorter']:>9}{r['chars_now']:>12}{r['chars_after']:>11}")
        if r.get("already"):
            lines.append(f"{'':<9}already a pointer ({r['already']})")
        for why, n in sorted(r["not_confirmed"].items(), key=lambda x: (-x[1], x[0])):
            lines.append(f"{'':<9}stays whole: {why} ({n})")
        if r["shorter"]:
            lines.append(f"{'':<9}stays whole: {SHORTER} ({r['shorter']})")
    total_now = sum(r["chars_now"] for r in report.values())
    total_after = sum(r["chars_after"] for r in report.values())
    lines.append(f"characters: {total_now} -> {total_after}")
    return "\n".join(lines)


# ---- the graph: read pages, set one episode's content ------------------------------------------------------------------
class Graph:
    """The memory graph's episodes (Neo4j, through the console's connection): pages read with its read-only query, one
    content set with Q_SET (only when the content is still what was read). Tests pass a fake."""

    def page(self, after: str, limit: int, after_id: str = "") -> List[Dict[str, Any]]:
        """Episodes in (name, id) order after the episode (after, after_id): many episodes share a name."""
        from ..console import memgraph
        return memgraph.episode_page(after=after, limit=limit, after_id=after_id)

    def set_content(self, uuid: str, old: str, new: str) -> bool:
        import base64
        import urllib.request
        from ..console import memgraph
        base, user, password = memgraph.connection()
        body = json.dumps({"statements": [{"statement": Q_SET, "parameters": {
            "id": uuid, "g": memgraph.group(), "old": old, "new": new}}]}).encode()
        req = urllib.request.Request(base + "/db/neo4j/tx/commit", data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()})
        with urllib.request.urlopen(req, timeout=memgraph.QUERY_TIMEOUT) as resp:
            data = json.loads(resp.read() or b"{}")
        if data.get("errors"):
            raise RuntimeError("the graph refused the change")
        return bool(((data.get("results") or [{}])[0].get("data") or []))


def all_rows(graph: Any, page: int = PAGE, after: str = "", after_id: str = "") -> Iterable[Dict[str, Any]]:
    """Every episode once, in (name, id) order: the cursor is the last episode's name AND id, so a page boundary
    inside a run of episodes sharing one name skips none of them."""
    while True:
        rows = graph.page(after, page, after_id)
        for r in rows:
            yield r
        if len(rows) < page:
            return
        after, after_id = str(rows[-1]["name"]), str(rows[-1].get("id") or "")


def dry_run(graph: Any, rec: Recorded) -> Dict[str, Dict[str, Any]]:
    report, _ = tally(all_rows(graph), rec)
    return report


def apply(graph: Any, rec: Recorded, *, backup: Path, state: Path, batch: int = BATCH,
          max_batches: int = 0) -> Dict[str, Any]:
    """Replace each episode's words with its pointer, a batch at a time: the batch's words appended to `backup` first
    (one JSON line per episode, flushed to disk), then each one set only if it still holds exactly those words. `state`
    keeps the last name done, so a second run goes on from there. Returns the counts."""
    after, after_id = "", ""
    if state.exists():
        saved = json.loads(state.read_text(encoding="utf-8") or "{}")
        after, after_id = str(saved.get("after") or ""), str(saved.get("after_id") or "")
    done = {"replaced": 0, "changed_since": 0, "batches": 0, "after": after}
    while True:
        rows = graph.page(after, batch, after_id)
        if not rows:
            break
        _, changes = tally(rows, rec)
        if changes:
            with backup.open("a", encoding="utf-8") as fh:
                for c in changes:
                    fh.write(json.dumps({"id": c["id"], "name": c["name"], "content": c["old"], "pointer": c["new"],
                                         "at": time.time()}, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        for c in changes:
            if graph.set_content(c["id"], c["old"], c["new"]):
                done["replaced"] += 1
            else:
                done["changed_since"] += 1
        after, after_id = str(rows[-1]["name"]), str(rows[-1].get("id") or "")
        state.write_text(json.dumps({"after": after, "after_id": after_id, "at": time.time()}), encoding="utf-8")
        done["batches"] += 1
        done["after"] = after
        if len(rows) < batch or (max_batches and done["batches"] >= max_batches):
            break
    return done


def undo(graph: Any, backup: Path) -> Dict[str, int]:
    """Every backed-up episode's words put back, where it still keeps the pointer written for it."""
    out = {"restored": 0, "skipped": 0}
    for line in backup.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        b = json.loads(line)
        if graph.set_content(str(b["id"]), str(b["pointer"]), str(b["content"])):
            out["restored"] += 1
        else:
            out["skipped"] += 1
    return out


# ---- the command --------------------------------------------------------------------------------------------------------
def cli(args: Any) -> int:
    from .store import Store
    db = getattr(args, "db", "") or os.getenv("GATE_PG_URL") or os.getenv("GATE_DB_PATH") or ""
    graph = Graph()
    if getattr(args, "undo", ""):
        print(json.dumps(undo(graph, Path(args.undo)), indent=1))
        return 0
    rec = Recorded(Store(db) if db else None, open_outside=bool(getattr(args, "open_outside", False)))
    if not getattr(args, "apply", False):
        report = dry_run(graph, rec)
        print(json.dumps(report, indent=1, sort_keys=True) if getattr(args, "json", False) else text_report(report))
        print("dry run: nothing was changed (--apply makes the change, with a backup first)")
        return 0
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = Path(getattr(args, "backup", "") or f"memory-pointers-backup-{stamp}.jsonl")
    state = Path(getattr(args, "state", "") or "memory-pointers.state.json")
    print(json.dumps(apply(graph, rec, backup=backup, state=state, batch=max(1, int(getattr(args, "batch", BATCH) or BATCH)),
                           max_batches=int(getattr(args, "max_batches", 0) or 0)), indent=1))
    print(f"backup: {backup} (undo: inkbox-claude memory pointers --undo {backup})")
    return 0
