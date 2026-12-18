"""The episodes already in memory, as pointers: a dry run of what keeping pointers would change, and the step itself.

gate/mempointer.py makes every new episode of a pointer kind keep a pointer to its original. The episodes written
before it still keep whole copies. This module works out, for each of them, the pointer it would keep, from what is
already recorded and nothing else (no model, no outside system): the episode's own name and words, the ledgers' own
state (which mailbox a key is, which gateway chat a conversation is, who was on a mail), and the gateway's `messages`
and `meeting_notes` rows. One that cannot get a pointer stays whole, with the reason.

  inkbox-claude memory pointers                      the dry run: per kind, how many episodes, how many get a
                                                     pointer, how many cannot and why, and the characters replaced.
                                                     Changes nothing.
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
Q_SET = ("MATCH (e:Episodic {uuid: $id, group_id: $g}) WHERE e.content = $old "
         "SET e.content = $new RETURN e.uuid AS id")


# ---- what is already recorded -----------------------------------------------------------------------------------------
class Recorded:
    """The records a pointer is built from. Each lookup answers None when it does not know (tests pass fakes)."""

    def __init__(self, store: Any = None, *, mailboxes: Optional[Dict[str, Tuple[str, str]]] = None,
                 mail_people: Optional[Callable[[str], Any]] = None, ledger_chat: Optional[Callable[[str], Any]] = None):
        self.store = store
        self._mailboxes = mailboxes
        self._mail_people = mail_people
        self._ledger_chat = ledger_chat

    def message(self, message_id: int) -> Optional[Dict[str, Any]]:
        if self.store is None:
            return None
        from . import episodes
        return episodes.message_row(self.store, int(message_id))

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


# ---- one episode's pointer ----------------------------------------------------------------------------------------------
def pointer_for(row: Dict[str, Any], rec: Recorded) -> Tuple[Optional[mempointer.Pointer], str]:
    """(the pointer this existing episode would keep, "") or (None, why it stays whole)."""
    from . import episodes, graphmem
    name = str(row.get("name") or "")
    content = str(row.get("content") or "")
    prefix = mempointer.kind_of(name)
    k = mempointer.KINDS.get(prefix)
    if k is None:
        return None, "not a kind in the table"
    if k.keep != "pointer":
        return None, "kept whole"
    if mempointer.is_pointer(content):
        return None, "already a pointer"
    if prefix == "msg":
        m = re.fullmatch(r"msg-(\d+)", name)
        if not m or len(m.group(1)) >= 12:
            return None, "written without a message id"
        r = rec.message(int(m.group(1)))
        if not r:
            return None, "no stored message row"
        from .ownertext import split_group_tag
        group, _, body = split_group_tag(str(r.get("text") or ""))
        who = _role_of(content) or (rec.speaker(str(r.get("chat_id") or "")) if r.get("kind") == "inbound" else "")
        return graphmem.message_pointer(int(m.group(1)), created_at=r.get("created_at"), who=who,
                                        mode=str(r.get("mode") or ""), title=f"group chat {group}" if group else "",
                                        text=body.strip()), ""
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
        return mempointer.build("mail", connection=box[0], account=m.group(1), ids={"message": m.group(2)},
                                link=mailledger.mail_link(box[1], m.group(2)), at=row.get("at"),
                                who=[fields["from"]] if fields.get("from") else [], title=subject,
                                gist=mempointer.gist_of(body, title=subject)), ""
    if prefix == "tgacct":
        m = re.fullmatch(r"tgacct-(-?\d+)-(\d+)-(\d+)", name)
        if not m:
            return None, "unreadable name"
        where, _day, lines = episodes._transcript(_body_of(content))
        from .. import accountledger
        return mempointer.build("telegram", ids={"chat": m.group(1), "first": m.group(2), "last": m.group(3)},
                                link=accountledger.message_link(m.group(1), m.group(2)), at=row.get("at"),
                                who=[ln["who"] for ln in lines], title=where,
                                gist=mempointer.gist_of(lines[0]["text"] if lines else "")), ""
    if prefix == "wa":
        m = re.fullmatch(r"wa-([0-9a-f]{12})-(\d+)-(\d+)", name)
        if not m:
            return None, "unreadable name"
        if not rec.ledger_chat(name):
            return None, "no gateway chat on the ledger's list"
        where, _day, lines = episodes._transcript(_body_of(content))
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
        return mempointer.build("sessions", connection="Mac",
                                ids={"session": m.group(1), "first": m.group(2), "last": m.group(3)}, at=row.get("at"),
                                title=f"{hm.group(1)}, {hm.group(2)}" if hm else "",
                                gist=mempointer.gist_of(" ".join(facts))), ""
    if prefix == "granola":
        m = re.fullmatch(r"granola-([A-Za-z0-9_-]{4,80})", name)
        note = rec.note(m.group(1)) if m else None
        if not note:
            return None, "no meeting_notes row"
        from . import meetingnotes
        return meetingnotes.pointer_of(note), ""
    return None, "no rule for this kind"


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
    """(per kind: items, pointer, cannot {why: n}, chars_now, chars_after; the changes: {id, name, old, new})."""
    report: Dict[str, Dict[str, Any]] = {}
    changes: List[Dict[str, Any]] = []
    for row in rows:
        name = str(row.get("name") or "")
        prefix = mempointer.kind_of(name) or "(no prefix)"
        k = mempointer.KINDS.get(prefix)
        r = report.setdefault(prefix, {"keep": k.keep if k else "unknown", "items": 0, "pointer": 0, "cannot": {},
                                       "chars_now": 0, "chars_after": 0})
        r["items"] += 1
        if not k or k.keep != "pointer":
            continue
        try:
            p, why = pointer_for(row, rec)
        except Exception as exc:  # noqa: BLE001 - one unreadable episode stays whole, the rest go on
            p, why = None, f"could not be read ({type(exc).__name__})"
        if p is not None and not mempointer.valid(p):
            p, why = None, "its pointer would not be valid"
        if p is None:
            r["cannot"][why] = r["cannot"].get(why, 0) + 1
            continue
        new = mempointer.render(p)
        old = str(row.get("content") or "")
        r["pointer"] += 1
        r["chars_now"] += len(old)
        r["chars_after"] += len(new)
        changes.append({"id": str(row.get("id") or ""), "name": name, "old": old, "new": new})
    return report, changes


def text_report(report: Dict[str, Dict[str, Any]]) -> str:
    lines = [f"{'kind':<10}{'keep':<9}{'items':>7}{'pointer':>9}{'cannot':>8}{'chars now':>12}{'after':>10}"]
    for prefix in sorted(report, key=lambda p: -report[p]["items"]):
        r = report[prefix]
        cannot = sum(r["cannot"].values())
        lines.append(f"{prefix:<10}{r['keep']:<9}{r['items']:>7}{r['pointer']:>9}{cannot:>8}"
                     f"{r['chars_now']:>12}{r['chars_after']:>10}")
        for why, n in sorted(r["cannot"].items(), key=lambda x: -x[1]):
            lines.append(f"{'':<10}stays whole: {why} ({n})")
    total_now = sum(r["chars_now"] for r in report.values())
    total_after = sum(r["chars_after"] for r in report.values())
    lines.append(f"characters replaced: {total_now} -> {total_after}")
    return "\n".join(lines)


# ---- the graph: read pages, set one episode's content ------------------------------------------------------------------
class Graph:
    """The memory graph's episodes (Neo4j, through the console's connection): pages read with its read-only query, one
    content set with Q_SET (only when the content is still what was read). Tests pass a fake."""

    def page(self, after: str, limit: int) -> List[Dict[str, Any]]:
        from ..console import memgraph
        return memgraph.episode_page(after=after, limit=limit)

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


def all_rows(graph: Any, page: int = PAGE, after: str = "") -> Iterable[Dict[str, Any]]:
    while True:
        rows = graph.page(after, page)
        for r in rows:
            yield r
        if len(rows) < page:
            return
        after = str(rows[-1]["name"])


def dry_run(graph: Any, rec: Recorded) -> Dict[str, Dict[str, Any]]:
    report, _ = tally(all_rows(graph), rec)
    return report


def apply(graph: Any, rec: Recorded, *, backup: Path, state: Path, batch: int = BATCH,
          max_batches: int = 0) -> Dict[str, Any]:
    """Replace each episode's words with its pointer, a batch at a time: the batch's words appended to `backup` first
    (one JSON line per episode, flushed to disk), then each one set only if it still holds exactly those words. `state`
    keeps the last name done, so a second run goes on from there. Returns the counts."""
    after = ""
    if state.exists():
        after = str(json.loads(state.read_text(encoding="utf-8") or "{}").get("after") or "")
    done = {"replaced": 0, "changed_since": 0, "batches": 0, "after": after}
    while True:
        rows = graph.page(after, batch)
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
        after = str(rows[-1]["name"])
        state.write_text(json.dumps({"after": after, "at": time.time()}), encoding="utf-8")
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
    rec = Recorded(Store(db) if db else None)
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
