"""Workstreams: the lines of work every task and goal belongs to.

The owner's rule (2026-12-10): the console's work is grouped by line of work, not by the chat a
message came through. A workstream is a named line of work (a product, a client or firm, a
class, a club, a recurring duty), never a chat. Every task and every goal belongs to exactly one.

How a task gets its workstream, once, when it is created (stored, never recomputed on a read):

* By rule, at once: an instance may ship a rules file (``deploy/workstreams/<instance>.yaml``, or
  ``WORKSTREAM_RULES``) naming its workstreams with the words and chats that mark each. The first
  workstream whose words appear in the task's title wins; then the chat it came through; a title
  that says nothing of its own ("try again", "yes", a photo) follows the task before it in the same
  chat; anything else goes to the rules' plain catch-all.
* By model, right after, for conversation tasks: the instance's own fast model (the same call path
  feed triage uses, ``prepare.ask_model``) picks one of the existing workstreams or names a new one
  of one to three words. Text that looks like patient data never reaches that call; such a task keeps
  its rule answer. ``WORKSTREAM_MODEL=0`` turns the model step off.

A workstream the owner moved a task into by hand is never changed again by either step.

Everything here is instance-agnostic: each gateway keeps its own workstreams in its own store.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS workstreams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0
);
"""
SCHEMA_PG = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY").replace(" REAL", " DOUBLE PRECISION")
_COLUMNS = (("tasks", "workstream_id", "BIGINT"), ("tasks", "workstream_by", "TEXT"), ("goals", "workstream_id", "BIGINT"),
            ("workstreams", "manual", "INTEGER NOT NULL DEFAULT 0"))   # manual: the owner made it in the console (a conversation)
BANNED = {"misc", "miscellaneous", "general", "other", "others", "stuff", "various", "uncategorized", "unsorted", "inbox"}
MAX_NAME = 32


def enabled() -> bool:
    """WORKSTREAMS (environment, on by default): assign a workstream to each new task."""
    return str(os.getenv("WORKSTREAMS", "1")).strip().lower() not in ("0", "false", "no", "off")


def model_enabled() -> bool:
    return enabled() and str(os.getenv("WORKSTREAM_MODEL", "1")).strip().lower() not in ("0", "false", "no", "off")


# -- storage --------------------------------------------------------------------------

def _has_column(store: Any, table: str, column: str) -> bool:
    if store._is_pg:
        row = store._db.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = ? AND column_name = ?", (table, column)).fetchone()
        return row is not None
    return any(str(r[1]) == column for r in store._db.execute(f"PRAGMA table_info({table})").fetchall())


def ensure(store: Any) -> bool:
    if getattr(store, "_workstreams_ready", False):
        return True
    try:
        from . import goals
        goals._ensure(store)
        with store._lock:
            store._db.executescript(SCHEMA_PG if store._is_pg else SCHEMA)
            for table, column, kind in _COLUMNS:
                if not _has_column(store, table, column):
                    store._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            store._db.execute("CREATE INDEX IF NOT EXISTS tasks_workstream ON tasks(workstream_id, updated_at)")
            store._db.commit()
        store._workstreams_ready = True
        return True
    except Exception as exc:
        try:
            store._db.rollback()
        except Exception:
            pass
        logger.warning("[workstreams] storage unavailable: %s", exc)
        return False


def _rows(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, params).fetchall()]


def _write(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> int:
    with store._lock:
        cur = store._db.execute(sql, params)
        store._db.commit()
        return int(getattr(cur, "rowcount", 0) or 0)


def clean_name(name: Any) -> str:
    text = " ".join(str(name or "").replace("\n", " ").split()).strip(" .,:;-\"'")
    return text[:MAX_NAME].strip()


def valid_name(name: str) -> bool:
    words = name.split()
    return bool(name) and 1 <= len(words) <= 3 and name.lower() not in BANNED and not re.search(r"[0-9a-f]{8,}", name, re.I)


def all_workstreams(store: Any, *, archived: bool = False) -> List[Dict[str, Any]]:
    if not ensure(store):
        return []
    sql = "SELECT * FROM workstreams" + ("" if archived else " WHERE archived = 0") + " ORDER BY id"
    return _rows(store, sql)


def by_name(store: Any, name: str) -> Optional[Dict[str, Any]]:
    if not ensure(store):
        return None
    rows = _rows(store, "SELECT * FROM workstreams WHERE lower(name) = lower(?) ORDER BY archived, id LIMIT 1", (clean_name(name),))
    return rows[0] if rows else None


def by_id(store: Any, ws_id: Any) -> Optional[Dict[str, Any]]:
    if ws_id is None or not ensure(store):
        return None
    rows = _rows(store, "SELECT * FROM workstreams WHERE id = ?", (int(ws_id),))
    return rows[0] if rows else None


def create_manual(store: Any, name: str) -> Dict[str, Any]:
    """A conversation the owner made by hand in the console: a workstream marked manual (an existing one by that
    name becomes his conversation)."""
    ws = get_or_create(store, name)
    _write(store, "UPDATE workstreams SET manual = 1, updated_at = ? WHERE id = ?", (time.time(), ws["id"]))
    return by_id(store, ws["id"])  # type: ignore[return-value]


def get_or_create(store: Any, name: str) -> Dict[str, Any]:
    name = clean_name(name)
    if not valid_name(name):
        raise ValueError("a workstream is named in one to three plain words")
    found = by_name(store, name)
    if found:
        if found.get("archived"):
            _write(store, "UPDATE workstreams SET archived = 0, status = 'active', updated_at = ? WHERE id = ?", (time.time(), found["id"]))
            found = by_id(store, found["id"])
        return found  # type: ignore[return-value]
    now = time.time()
    with store._lock:
        if store._is_pg:
            row = store._db.execute("INSERT INTO workstreams(name, status, created_at, updated_at) VALUES(?, 'active', ?, ?) RETURNING id",
                                    (name, now, now)).fetchone()
            new_id = int(row["id"])
        else:
            new_id = int(store._db.execute("INSERT INTO workstreams(name, status, created_at, updated_at) VALUES(?, 'active', ?, ?)",
                                           (name, now, now)).lastrowid)
        store._db.commit()
    return by_id(store, new_id)  # type: ignore[return-value]


def task_workstream(store: Any, task_id: int) -> Tuple[Optional[int], str]:
    if not ensure(store):
        return None, ""
    rows = _rows(store, "SELECT workstream_id, workstream_by FROM tasks WHERE id = ?", (int(task_id),))
    if not rows:
        return None, ""
    return rows[0].get("workstream_id"), str(rows[0].get("workstream_by") or "")


def set_task(store: Any, task_id: int, name: str, by: str, *, force: bool = False) -> Optional[Dict[str, Any]]:
    """Put a task in a workstream. A task the owner moved by hand ("owner") keeps his choice unless forced."""
    if not ensure(store):
        return None
    current, current_by = task_workstream(store, task_id)
    if current_by == "owner" and not force:
        return by_id(store, current)
    ws = get_or_create(store, name)
    _write(store, "UPDATE tasks SET workstream_id = ?, workstream_by = ? WHERE id = ?", (int(ws["id"]), by, int(task_id)))
    _write(store, "UPDATE workstreams SET updated_at = ? WHERE id = ?", (time.time(), int(ws["id"])))
    return ws


def set_goal(store: Any, goal_id: int, name: str) -> Optional[Dict[str, Any]]:
    if not ensure(store):
        return None
    ws = get_or_create(store, name)
    _write(store, "UPDATE goals SET workstream_id = ? WHERE id = ?", (int(ws["id"]), int(goal_id)))
    return ws


def rename(store: Any, name: str, new_name: str) -> Dict[str, Any]:
    ws = by_name(store, name)
    if not ws:
        raise ValueError("no such workstream")
    new_name = clean_name(new_name)
    if not valid_name(new_name):
        raise ValueError("a workstream is named in one to three plain words")
    other = by_name(store, new_name)
    if other and int(other["id"]) != int(ws["id"]):
        if other.get("archived"):
            raise ValueError("an archived workstream already has that name")
        # The same name as another workstream: the two become one.
        _write(store, "UPDATE tasks SET workstream_id = ? WHERE workstream_id = ?", (int(other["id"]), int(ws["id"])))
        _write(store, "UPDATE goals SET workstream_id = ? WHERE workstream_id = ?", (int(other["id"]), int(ws["id"])))
        _write(store, "DELETE FROM workstreams WHERE id = ?", (int(ws["id"]),))
        return by_id(store, other["id"])  # type: ignore[return-value]
    _write(store, "UPDATE workstreams SET name = ?, updated_at = ? WHERE id = ?", (new_name, time.time(), int(ws["id"])))
    return by_id(store, ws["id"])  # type: ignore[return-value]


def archive(store: Any, name: str, archived: bool = True) -> Dict[str, Any]:
    ws = by_name(store, name)
    if not ws:
        raise ValueError("no such workstream")
    _write(store, "UPDATE workstreams SET archived = ?, status = ?, updated_at = ? WHERE id = ?",
           (1 if archived else 0, "archived" if archived else "active", time.time(), int(ws["id"])))
    return by_id(store, ws["id"])  # type: ignore[return-value]


def move_task(store: Any, task_id: int, name: str) -> Dict[str, Any]:
    if not store.get_task(int(task_id)):
        raise ValueError("no such session")
    ws = set_task(store, int(task_id), name, "owner", force=True)
    if not ws:
        raise ValueError("workstreams are unavailable")
    return ws


# -- rules ----------------------------------------------------------------------------

def _rules_path() -> Optional[Path]:
    explicit = str(os.getenv("WORKSTREAM_RULES") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    from .. import profile
    from ..instance import ASSISTANT
    # The instance's own rules live in its private folder; the repository holds none.
    return profile.deploy_file("workstreams", f"{ASSISTANT.lower()}.yaml")


_RULES_CACHE: Dict[str, Any] = {}


def load_rules(path: Optional[Path] = None) -> Dict[str, Any]:
    path = path or _rules_path()
    key = str(path)
    if key in _RULES_CACHE:
        return _RULES_CACHE[key]
    rules: Dict[str, Any] = {"streams": [], "fallback": "", "titles": {}}
    try:
        import yaml
        if path and path.exists():
            data = yaml.safe_load(path.read_text()) or {}
            rules["fallback"] = clean_name(data.get("fallback") or "")
            for s in data.get("streams") or []:
                name = clean_name(s.get("name"))
                if not valid_name(name):
                    continue
                words = [str(w).lower() for w in (s.get("words") or []) if str(w).strip()]
                rules["streams"].append({
                    "name": name,
                    "words": [re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])") for w in words],
                    "chats": {str(c).strip().lower() for c in (s.get("chats") or []) if str(c).strip()},
                    "titles": {str(t).strip().lower() for t in (s.get("titles") or []) if str(t).strip()},
                    # What the workstream holds (gate/workscope.py): the scope tree's systems and single
                    # scopes that are this line of work's own. A stream that names none holds nothing.
                    "systems": [str(x).strip() for x in (s.get("systems") or []) if str(x).strip()],
                    "scopes": [str(x).strip() for x in (s.get("scopes") or []) if str(x).strip()],
                    "description": " ".join(str(s.get("description") or "").split()),
                    "said": [str(w) for w in words][:30],
                })
    except Exception as exc:
        logger.warning("[workstreams] rules unreadable: %s", exc)
    _RULES_CACHE[key] = rules
    return rules


_GROUP_HEADER = re.compile(r"^\[[^\]]*\]\s*")
_NOISE = re.compile(r"^(?:---\s*the message this replies to|\[photo|\[attachments|\]\s*group)", re.I)


def _words_of(title: str) -> str:
    """The person's own words of a title: the routing header and the quoted reply are not theirs."""
    text = str(title or "")
    text = _GROUP_HEADER.sub("", text) if text.startswith("[telegram group") or text.startswith("[inkbox") else text
    return " ".join(text.lower().split())


def by_words(title: str, rules: Dict[str, Any]) -> str:
    words = _words_of(title)
    low = " ".join(str(title or "").lower().split())
    for s in rules["streams"]:
        if low in s["titles"]:
            return s["name"]
    for s in rules["streams"]:
        if any(p.search(words) for p in s["words"]):
            return s["name"]
    return ""


def by_chat(chat: str, rules: Dict[str, Any]) -> str:
    c = str(chat or "").strip().lower()
    if not c:
        return ""
    for s in rules["streams"]:
        if c in s["chats"]:
            return s["name"]
    return ""


def says_little(title: str) -> bool:
    """A title with nothing of its own to sort by: it follows the work before it in the same chat."""
    text = str(title or "").strip()
    if not text or _NOISE.match(text) or text.lower() == "untitled task":
        return True
    words = re.sub(r"@\w+", "", _words_of(text)).split()
    return len(words) <= 3


_HEADER_CHAT = re.compile(r"^\[(?:telegram|whatsapp|imessage)? ?group: ([^|\]]+)", re.I)


def chat_in_title(title: str) -> str:
    """A group message's routing header names its chat ("[telegram group: Acme Team Chat | ...")."""
    m = _HEADER_CHAT.match(str(title or ""))
    return m.group(1).strip() if m else ""


def guess(title: str, chat: str, rules: Dict[str, Any], *, previous: str = "", said: str = "") -> str:
    """The rule answer for one task: its own words, then its chat, then what was said to start it,
    then the task before it in the same chat (for a title that says little), then the catch-all."""
    chat = chat or chat_in_title(title)
    return (by_words(title, rules) or by_chat(chat, rules) or (by_words(said, rules) if said else "")
            or (previous if says_little(title) else "") or rules.get("fallback") or previous or "")


# -- labels ---------------------------------------------------------------------------

def task_chats(store: Any, task_ids: Optional[List[int]] = None) -> Dict[int, str]:
    """Each task's chat: the chat most of its asks came through."""
    sql = "SELECT task_id, chat_id, COUNT(*) AS n, MIN(id) AS first FROM requests WHERE task_id IS NOT NULL"
    params: Tuple[Any, ...] = ()
    if task_ids is not None:
        if not task_ids:
            return {}
        sql += " AND task_id IN (" + ",".join("?" for _ in task_ids) + ")"
        params = tuple(int(t) for t in task_ids)
    rows = _rows(store, sql + " GROUP BY task_id, chat_id", params)
    best: Dict[int, Tuple[int, int, str]] = {}
    for r in rows:
        tid = int(r["task_id"])
        cand = (int(r["n"]), -int(r["first"]), str(r["chat_id"] or ""))
        if tid not in best or cand > best[tid]:
            best[tid] = cand
    return {tid: v[2] for tid, v in best.items()}


def labeler(store: Any):
    from ..console import api as console_api
    return console_api._chat_labeler(store)


# -- assignment -----------------------------------------------------------------------

def assign_by_rules(store: Any, task_id: int, title: str, chat_label: str = "") -> str:
    """The immediate answer for a new task. Never raises."""
    if not enabled():
        return ""
    try:
        if not ensure(store):
            return ""
        rules = load_rules()
        previous = ""
        if chat_label:
            previous = _previous_in_chat(store, task_id, chat_label)
        name = guess(title, chat_label, rules, previous=previous) or _latest_name(store)
        if not name:
            return ""
        set_task(store, int(task_id), name, "rule")
        return name
    except Exception as exc:
        logger.warning("[workstreams] T%s not assigned: %s", task_id, exc)
        return ""


def _latest_name(store: Any) -> str:
    rows = _rows(store, "SELECT name FROM workstreams WHERE archived = 0 ORDER BY updated_at DESC LIMIT 1")
    return str(rows[0]["name"]) if rows else ""


def _previous_in_chat(store: Any, task_id: int, chat_label: str, within_s: float = 86400) -> str:
    """The workstream of the last task before this one that came through the same chat."""
    rows = _rows(store, "SELECT r.task_id, r.chat_id, t.workstream_id, t.created_at FROM requests r JOIN tasks t ON t.id = r.task_id "
                        "WHERE r.task_id < ? AND t.workstream_id IS NOT NULL ORDER BY r.id DESC LIMIT 200", (int(task_id),))
    if not rows:
        return ""
    label = labeler(store)
    me = _rows(store, "SELECT created_at FROM tasks WHERE id = ?", (int(task_id),))
    now = float(me[0]["created_at"]) if me else time.time()
    for r in rows:
        if now - float(r["created_at"] or 0) > within_s:
            break
        if label(str(r["chat_id"] or "")) == chat_label:
            ws = by_id(store, r["workstream_id"])
            if ws and not ws.get("archived"):
                return str(ws["name"])
    return ""


MODEL_SYSTEM = (
    "You sort one piece of work into the line of work it belongs to, and name it. A line of work is a product, a "
    "company or client, a class, a club, or a recurring duty; it is never the chat the work came through. "
    "You get the work's title, the chat it came through, and the existing lines of work with a few "
    "recent titles of each. Pick the existing line that fits. Only when none fits, name a new one in one "
    "to three plain words, the way the person would name it (a product's, firm's, class's or club's own "
    "name). Never answer Misc, General, Other, or a chat's name. Also give the work a short neutral title: three "
    "to six words that describe the task in plain words, like \"Push prospecting email batch\" or \"Fix outreach "
    "dashboard layout\". It describes the work; it never quotes the person, never repeats a typed secret, id or "
    "number, and never carries profanity, insults or the person's tone. "
    "Answer only JSON: {\"workstream\": \"<name>\", \"title\": \"<three to six words>\"}."
)

_PROFANE = re.compile(r"\b(?:fuck\w*|shit\w*|bitch\w*|asshole\w*|dick\w*|cunt\w*|nigg\w*|fag\w*|retard\w*|bastard\w*|damn\w*|crap\w*|piss\w*)\b", re.I)


def neutral_title(raw: Any) -> str:
    """The model's task title made safe to store: wrappers and secrets out, at most six whole words, no
    quotes. Empty when it is not a usable title (too short, profane, or only a quotation of the work)."""
    from . import cleantext
    t = cleantext.clean_text(str(raw or "")).strip().strip("\"'“”‘’`")
    t = " ".join(t.split())
    if not t or _PROFANE.search(t) or cleantext.MASK in t:
        return ""
    t = cleantext.whole_words(t, 6)
    if len(t.split()) < 2 or len(t) > 80:
        return ""
    return t[:1].upper() + t[1:]


def _phi(text: str) -> bool:
    from . import macfiles
    return bool(macfiles._PHI.search(str(text or "")))


async def refine(store: Any, task_id: int, title: str, chat_label: str = "", *, apply_workstream: bool = True) -> str:
    """The model's answer for a new task, through the instance's own fast model: its workstream and its
    neutral three-to-six-word title, in one call. The title is stored once (tasks.display_title, title_by
    "model") and never recomputed; a name the owner set by hand is never overwritten. Never raises."""
    if not model_enabled():
        return ""
    try:
        if not ensure(store) or _phi(title) or _phi(chat_label):
            return ""
        current, current_by = task_workstream(store, task_id)
        need_title = not store.title_by(task_id)
        if current_by == "owner" and not need_title:
            return ""
        streams = []
        for ws in all_workstreams(store)[:40]:
            if _phi(ws["name"]):
                continue   # a name the patient-data guard matches never reaches the model either
            recent = [str(r["title"]) for r in _rows(store, "SELECT title FROM tasks WHERE workstream_id = ? AND id <> ? "
                                                            "ORDER BY updated_at DESC LIMIT 3", (int(ws["id"]), int(task_id)))]
            streams.append({"name": ws["name"], "recent": [t[:100] for t in recent if not _phi(t)]})
        prompt = json.dumps({"work": str(title)[:300], "chat": chat_label, "workstreams": streams}, ensure_ascii=False)
        from .prepare import ask_model
        raw = await asyncio.wait_for(ask_model(MODEL_SYSTEM, prompt), timeout=60)
        match = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(match.group() if match else raw)
        if need_title:
            named = neutral_title(data.get("title"))
            if named:
                store.set_display_title(int(task_id), named, "model")
        if not apply_workstream:
            return ""
        name = clean_name(data.get("workstream"))
        known = {str(s["name"]).lower(): str(s["name"]) for s in streams}
        name = known.get(name.lower(), name)
        if not valid_name(name) or name.lower() == str(chat_label).lower():
            return ""
        if task_workstream(store, task_id)[1] == "owner":
            return ""
        set_task(store, int(task_id), name, "model")
        return name
    except Exception as exc:
        logger.warning("[workstreams] model sort of T%s skipped: %s", task_id, type(exc).__name__)
        return ""


def on_new_task(store: Any, task_id: int, title: str, chat_id: str = "") -> None:
    """A conversation task was just created: the rule answer now, the model's soon after."""
    if not enabled():
        return
    try:
        label = labeler(store)(str(chat_id or "")) if chat_id else ""
    except Exception:
        label = ""
    assign_by_rules(store, task_id, title, label)
    if not model_enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(refine(store, int(task_id), title, label), name=f"workstream-T{task_id}")


# -- backfill -------------------------------------------------------------------------

_SYSTEM_TITLES = {"goals", "blatbot suggestions", "feed updates", "prepared actions"}


def backfill(store: Any, *, rules: Optional[Dict[str, Any]] = None, dry: bool = False) -> Dict[str, Any]:
    """One pass over every task and goal without a workstream. Tasks in id order, so a title that
    says little follows the task before it in its chat."""
    if not ensure(store):
        raise RuntimeError("workstreams storage unavailable")
    rules = rules or load_rules()
    tasks = _rows(store, "SELECT id, title, created_at, workstream_id FROM tasks ORDER BY id")
    chats = task_chats(store)
    label = labeler(store)
    said: Dict[int, str] = {}
    for r in _rows(store, "SELECT task_id, text FROM task_events WHERE kind = 'inbound' ORDER BY id"):
        tid = int(r["task_id"])
        if len(said.get(tid, "")) < 1200:
            said[tid] = (said.get(tid, "") + " " + _GROUP_HEADER.sub("", str(r["text"] or "")))[:1200]
    last_in_chat: Dict[str, Tuple[str, float]] = {}
    plan: Dict[int, str] = {}
    for t in tasks:
        tid = int(t["id"])
        chat = label(chats.get(tid, "")) if chats.get(tid) else ""
        if t.get("workstream_id") is not None:
            ws = by_id(store, t["workstream_id"])
            if ws and chat:
                last_in_chat[chat] = (str(ws["name"]), float(t["created_at"] or 0))
            continue
        prev_name, prev_at = last_in_chat.get(chat, ("", 0.0)) if chat else ("", 0.0)
        previous = prev_name if float(t["created_at"] or 0) - prev_at <= 86400 else ""
        name = guess(str(t["title"] or ""), chat, rules, previous=previous, said=said.get(tid, ""))
        if not name:
            continue
        plan[tid] = name
        if chat:
            last_in_chat[chat] = (name, float(t["created_at"] or 0))
    goal_plan: Dict[int, str] = {}
    for g in _rows(store, "SELECT id, title, workstream_id FROM goals ORDER BY id"):
        if g.get("workstream_id") is not None:
            continue
        linked = _rows(store, "SELECT DISTINCT l.task_id, t.title FROM goal_links l JOIN tasks t ON t.id = l.task_id WHERE l.goal_id = ?", (int(g["id"]),))
        votes: Dict[str, int] = {}
        for row in linked:
            if str(row["title"] or "").strip().lower() in _SYSTEM_TITLES:
                continue
            name = plan.get(int(row["task_id"])) or (lambda w: str(w["name"]) if w else "")(
                by_id(store, (_rows(store, "SELECT workstream_id FROM tasks WHERE id = ?", (int(row["task_id"]),)) or [{}])[0].get("workstream_id")))
            if name:
                votes[name] = votes.get(name, 0) + 1
        name = max(votes.items(), key=lambda kv: kv[1])[0] if votes else (by_words(str(g["title"] or ""), rules) or rules.get("fallback") or "")
        if name:
            goal_plan[int(g["id"])] = name
    if not dry:
        for tid, name in plan.items():
            set_task(store, tid, name, "rule")
        for gid, name in goal_plan.items():
            set_goal(store, gid, name)
        # Each workstream's last activity is its newest task's.
        for ws in all_workstreams(store, archived=True):
            rows = _rows(store, "SELECT MAX(updated_at) AS at FROM tasks WHERE workstream_id = ?", (int(ws["id"]),))
            at = rows[0].get("at") if rows else None
            if at:
                _write(store, "UPDATE workstreams SET updated_at = ? WHERE id = ?", (float(at), int(ws["id"])))
    counts: Dict[str, int] = {}
    for name in plan.values():
        counts[name] = counts.get(name, 0) + 1
    return {"tasks": len(plan), "goals": goal_plan, "by_workstream": dict(sorted(counts.items(), key=lambda kv: -kv[1]))}


def main(argv: Optional[List[str]] = None) -> int:
    """python -m inkbox_claude.gate.workstreams backfill [--dry]"""
    import argparse
    from ..config import read_config
    from .store import Store
    p = argparse.ArgumentParser(prog="workstreams")
    p.add_argument("command", choices=["backfill", "list"])
    p.add_argument("--dry", action="store_true")
    args = p.parse_args(argv)
    cfg = read_config()
    store = Store(cfg.gate_db_path)
    if args.command == "backfill":
        print(json.dumps(backfill(store, dry=args.dry), indent=2))
    else:
        for ws in all_workstreams(store, archived=True):
            n = _rows(store, "SELECT COUNT(*) AS n FROM tasks WHERE workstream_id = ?", (int(ws["id"]),))[0]["n"]
            print(f"{ws['name']}\t{n}\t{'archived' if ws['archived'] else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
