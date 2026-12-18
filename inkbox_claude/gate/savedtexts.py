"""Texts the owner asked to keep word for word (a message he sends, a template, a bio, a signature): episodes of the
long-term memory graph like any other.

The owner (2026-12-16): "just do whatever graphiti does." Graphiti's model: it is given an episode, keeps the
episode's own words, and learns dated facts that point back to it. A kept text is such an episode, the way a stored
message, a Granola note and a ledger email already are:

  store.py        the `saved_texts` table: where the words are kept whole, byte for byte (the role `messages` and
                  `meeting_notes` play for their kinds). A change is a new row; the old one is kept retired.
  this module     keeping a text (save, the saved_text_save tool), giving it to the graph as the episode
                  `text-<id>` (graph_payload, write_to_graph, graph_sync), the per-turn block, sharing one with a
                  role (saved_text_share) and a command line
  episodes.py     the episode kind "text" (ref t-<id>): listed, found, opened and read back whole, by
                  memory_episodes, the console's episode views and the per-turn block
  brainaccess.py  text_readable: the one rule for who reads a kept text and every fact learned from it: the owner,
                  and whoever holds a role it is shared with now (in their own direct chat, or in a group chat bound
                  to that role); nobody else, whatever memory grant they hold; any error, nobody.

Command line (opens the store the way the running gateway does: config.read_config().gate_db_path, from
GATE_DB_PATH, a SQLite file or a postgresql:// address; run it with the gateway's environment):

  python -m inkbox_claude.gate.savedtexts add --title "Note for club alumni" < note.txt
  python -m inkbox_claude.gate.savedtexts list
  python -m inkbox_claude.gate.savedtexts show 12
  python -m inkbox_claude.gate.savedtexts graph-sync     # every live text the graph does not have yet; idempotent

Sharing one with a role (saved_text_share): the owner may let a role read one kept text, and take that back. The
call is always held for his yes on a card (permhook), from his own request only (never a schedule, a goal, prepared
work or anyone else's request), and every share and take-back is audited in the store (saved_text_share_audit,
undoable). Sharing sends nothing by itself, and a message carrying a password from a shared text to anyone else is
still held for him and shown masked (secretsend, secretreaders).
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

import argparse
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from . import graphmem

logger = logging.getLogger(__name__)

HEADER = f"TEXTS {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD (exact wording, quote them unchanged):"
SHARED_HEADER = (f"TEXTS {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD AND SHARED WITH YOUR ROLE "
                 "(exact wording, quote them unchanged):")
MAX_TEXTS = 3          # whole texts shown per turn
MAX_CHARS = 4000       # their characters together; a text that does not fit is named, never clipped
MAX_NAMED = 5          # titles named for the ones left out
OWNER_ONLY_MESSAGE = (f"Only a request {_OWNER_FIRST} wrote himself can keep a text word for word for him; "
                      "say in one line that it was not done.")

SAVE_DESCRIPTION = (
    f"KEEP AN EXACT TEXT FOR {_OWNER_FIRST.upper()}, WORD FOR WORD, when he asks to save, keep or remember an exact "
    "message, template, bio or signature. `title` is his own words for what it is, short; `text` is the "
    "text exactly as he gave it (newlines, quotes, spacing, emoji unchanged; never rewritten, never "
    "summarized). It becomes an episode of long-term memory, read back whole with memory_episodes. Keeping "
    "it under a title that already exists replaces it and keeps the old wording retired. His own requests only."
)
SAVE_SCHEMA = {"type": "object", "required": ["title", "text"], "properties": {
    "title": {"type": "string", "description": "his words for what this text is, short"},
    "text": {"type": "string", "description": "the exact text, unchanged"}}}
SAVE_TOOL = "mcp__host__saved_text_save"
SHARE_TOOL = "mcp__host__saved_text_share"
TOOLS = (SAVE_TOOL,)
PURPOSE = {
    SAVE_TOOL: (f"KEEP AN EXACT TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP, word for word, under his own words as the "
                "title; it becomes an episode of long-term memory (memory_episodes reads it back whole). Never reword it."),
}

SHARE_DESCRIPTION = (
    f"LET A ROLE READ ONE TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD, or take that back, when he asks for it "
    "(\"this should be accessible by the X role\", \"stop letting X see it\"). `id` is the text's number (the n of its "
    "episode t-n in memory_episodes), or `title` words from its title (when he replies to the message it was kept "
    "from, it is the text kept then: find it by its title and time with memory_episodes); `role` is the role's name; "
    "`take_back` true takes the share away. Never quote the text itself here or in a group. Always waits for his yes "
    "on a card. His own requests only."
)
SHARE_SCHEMA = {"type": "object", "required": ["role"], "properties": {
    "id": {"type": "integer", "description": "the kept text's number (t-<number> in memory_episodes)"},
    "title": {"type": "string", "description": "words from its title, when the number is not known"},
    "role": {"type": "string", "description": "the role's name"},
    "take_back": {"type": "boolean", "description": "true to take the share away (default false)"}}}
PURPOSE[SHARE_TOOL] = (f"LET A ROLE READ ONE TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD, or take that "
                       "back, by the text's number and the role's name. Waits for his yes.")
SHARE_REFUSAL = (f"Only {_OWNER_FIRST}'s own request can let a role read a text he asked to keep, and only after his "
                 "yes on a card. Do not try another route; say in one line that it was not done.")


def _date_words(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.strftime('%B')} {d.day}, {d.year}"


# ---- the graph is given the episode -------------------------------------------------------------------------------------
def graph_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    """One kept text as the episode the graph learns from, named text-<id>, at the time it was saved: the title on the
    first line, then the words. A pasted key of a well-known form (an API key, a token: logredact) is masked in the
    graph's copy only, exactly as the message path masks it before the graph (store.add_message); the table keeps
    every word, and every read back (episodes.py) comes from the table, whole."""
    from ..logredact import mask_credentials
    from . import brainaccess
    title = " ".join(str(row.get("title") or "").split())
    at = datetime.fromtimestamp(float(row.get("created_at") or time.time()), tz=timezone.utc).isoformat()
    owner = (os.getenv("OWNER_NAME") or "").strip() or "the owner"
    return {"group_id": graphmem.SHARED_GROUP, "messages": [{
        "name": f"text-{int(row['id'])}", "content": f"{title}\n{mask_credentials(str(row.get('text') or ''))}",
        "timestamp": at, "role_type": "user", "role": owner,
        "source_description": f"A text {owner} asked to keep word for word; "
                              + brainaccess.label_text("owner and the roles it is shared with"),
    }]}


def _graph_on() -> bool:
    try:
        return graphmem.enabled() and graphmem.backend() != graphmem.TEAM_BRAIN and not graphmem._local()
    except Exception:  # noqa: BLE001
        return False


def write_to_graph(store: Any, row: Dict[str, Any], post: Optional[Callable[[Dict[str, Any]], bool]] = None) -> bool:
    """Give one kept text to the graph as its episode; True when the graph accepted it (then marked, so graph_sync
    never writes it again). Never raises: whatever the graph does, the text is already kept."""
    try:
        ok = bool((post or graphmem.write_now)(graph_payload(row)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[savedtexts] graph write failed (the text is kept): %s", type(exc).__name__)
        return False
    if ok:
        try:
            store.mark_text_in_graph(int(row["id"]))
        except Exception as exc:  # noqa: BLE001 - written; the next sync may write it again
            logger.warning("[savedtexts] could not mark text %s as in the graph: %s", row.get("id"), type(exc).__name__)
    return ok


def graph_sync(store: Any, post: Optional[Callable[[Dict[str, Any]], bool]] = None) -> Dict[str, int]:
    """Give the graph every live kept text it does not have yet, oldest first; stop at the first refusal (the graph
    is not taking writes; the next run tries again). Idempotent: a text the graph accepted is never written again."""
    if post is None and not _graph_on():
        return {"written": 0, "left": len(store.texts_not_in_graph())}
    written = 0
    rows = store.texts_not_in_graph()
    for row in rows:
        if not write_to_graph(store, row, post):
            break
        written += 1
    return {"written": written, "left": len(rows) - written}


def save(store: Any, title: str, text: str, *, note_graph: bool = True) -> Dict[str, Any]:
    """Keep `text` exactly under `title`, then give it to the graph as its episode (a change is a new row, so a new
    episode). The graph write never fails the save. `graph` says whether the graph accepted it."""
    row = store.save_text(title, text)
    row["graph"] = False
    if note_graph and (not row.get("unchanged") or not row.get("graph_at")):
        from . import pointers
        if pointers.kind_on("text", cached=True):
            # Kept as a pointer, the write waits until the episode is really in the graph (up to a minute). This runs
            # inside a turn that answers him, so the write and its wait go to a thread of their own; the text is kept
            # already, and it is marked written once its episode exists.
            import threading
            threading.Thread(target=write_to_graph, args=(store, dict(row)), name="kept-text-graph", daemon=True).start()
            row["graph"] = None
        else:
            row["graph"] = write_to_graph(store, row)
    return row


# ---- the per-turn block: built from the episodes, under the one rule ---------------------------------------------------
def recall_block(store: Any, query: str, groups: Any = None) -> str:
    """The kept texts one turn's message means, whole, for a reader with these memory groups (None: the owner; anyone
    else: only those shared with a role they hold, brainaccess.text_readable through episodes.allowed), or "". At most
    MAX_TEXTS and MAX_CHARS together; for the owner a match that does not fit is named by title and episode."""
    from . import episodes
    eps = episodes.texts_matching(store, query, groups=groups, limit=MAX_TEXTS + MAX_NAMED)
    return _block(eps, HEADER if groups is None else SHARED_HEADER)


def _block(eps: List[Dict[str, Any]], header: str) -> str:
    if not eps:
        return ""
    shown: List[str] = []
    named: List[str] = []
    used = 0
    count = 0
    for ep in eps[:MAX_TEXTS + MAX_NAMED]:
        text = ep["text"]
        if count < MAX_TEXTS and used + len(text) <= MAX_CHARS:
            used += len(text)
            count += 1
            shown.append(f'[{ep["id"]}] "{ep["subject"]}" (kept {_date_words(ep["updated"] or ep["at"])})\n'
                         f"<<<\n{text}\n>>>")
        else:
            named.append(f'[{ep["id"]}] "{ep["subject"]}"')
    if not shown and header != HEADER:
        return ""
    parts = [header] + shown
    if named and header == HEADER:
        parts.append("Too long to show here; read one whole with memory_episodes (episode=<its id>) before quoting it:\n"
                     + "\n".join(named[:MAX_NAMED]))
    return "\n\n".join(parts)


# ---- keeping one: the owner's own requests only --------------------------------------------------------------------------
def tool_save(args: Dict[str, Any], store: Any, owner_asked: bool) -> str:
    if not owner_asked:
        return "ERROR: " + OWNER_ONLY_MESSAGE
    try:
        row = save(store, str((args or {}).get("title") or ""), str((args or {}).get("text") or ""))
    except ValueError as exc:
        return f"ERROR: {exc}"
    if row.get("unchanged"):
        return f'Already kept word for word as "{row["title"]}" (episode t-{row["id"]}); nothing changed.'
    return (f'Saved word for word as "{row["title"]}" (episode t-{row["id"]})'
            + (f"; the earlier wording under that title (episode t-{row['replaced_id']}) is kept retired"
               if row.get("replaced_id") else "")
            + ".")


# ---- sharing one with a role ----------------------------------------------------------------------------------------------
def _role_name(role: Any) -> str:
    return " ".join(str(role or "").split()).lower()


def role_holders(store: Any, role: str) -> List[str]:
    """The names of the people who hold `role` now: given by hand, or through a group chat bound to it
    (the console's own rule, console/api._role_members)."""
    from ..console import api as console_api
    names: List[str] = []
    for m in console_api._role_members(store, _role_name(role)):
        name = " ".join(str(m.get("person") or "").split())
        if name and name not in names:
            names.append(name)
    return names


def holders_sentence(names: List[str]) -> str:
    """One sentence naming who holds the role now."""
    if not names:
        return "Nobody holds that role now."
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{joined} {'holds' if len(names) == 1 else 'hold'} that role now."


def _text_number(value: Any) -> Optional[int]:
    s = str(value if value is not None else "").strip()
    m = re.fullmatch(r"(?:t-|text-)?(\d{1,12})", s)
    return int(m.group(1)) if m else None


def resolve(store: Any, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The kept text a share call means: by its number (t-12 taken too), else the newest live text whose title holds
    the words given as `title` (so the run never has to read the text itself to name it). None when neither finds one."""
    args = args or {}
    if store is None:
        return None
    if args.get("id") not in (None, ""):
        n = _text_number(args.get("id"))
        return store.get_text(n) if n is not None else None
    title = " ".join(str(args.get("title") or "").split())
    if not title:
        return None
    words = [w for w in re.findall(r"\w+", title.lower()) if len(w) >= 3]
    rows = [r for r in store.list_texts() if words and all(w in r["title"].lower() for w in words)]
    return rows[0] if rows else None


def share_card(store: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """What the card for one share call shows: the role, the text's title in quotes, who holds the role now. Never
    the text."""
    args = args or {}
    row = resolve(store, args)
    title = " ".join(str((row or {}).get("title") or "").split())
    role = _role_name(args.get("role"))
    try:
        sentence = holders_sentence(role_holders(store, role)) if store is not None and role else ""
    except Exception as exc:  # noqa: BLE001 - a card is never held back for its members line
        logger.warning("[savedtexts] holders of %r unreadable: %s", role, exc)
        sentence = ""
    return {"role": role, "title": f'"{title}"' if title else "", "take_back": bool(args.get("take_back")),
            "sentence": sentence}


def tool_share(args: Dict[str, Any], store: Any, owner_asked: bool, by: str = "") -> str:
    """Runs only after his yes on the card (permhook holds every call). His own requests only."""
    if not owner_asked:
        return "ERROR: " + SHARE_REFUSAL
    args = args or {}
    take_back = bool(args.get("take_back"))
    row = resolve(store, args)
    if row is None:
        return "ERROR: no kept text matches; give its number as id (t-<number> in memory_episodes) or words from its title"
    text_id = int(row["id"])
    try:
        done = store.share_text(text_id, str(args.get("role") or ""), share=not take_back, by=by or "owner")
    except ValueError as exc:
        return f"ERROR: {exc}"
    role = _role_name(args.get("role"))
    if not done["changed"]:
        return (f'"{row["title"]}" was already ' + ("not shared with" if take_back else "shared with")
                + f" the {role} role; nothing changed.")
    return (f'The {role} role ' + ("no longer reads" if take_back else "can now read")
            + f' "{row["title"]}" (episode t-{text_id}).')


def open_store() -> Any:
    """The store the running gateway uses: its configured database, SQLite file or Postgres."""
    from ..config import read_config
    from .store import Store
    return Store(read_config().gate_db_path)


def main(argv: Optional[List[str]] = None, store: Any = None, stdin: Any = None, out: Any = None,
         post: Optional[Callable[[Dict[str, Any]], bool]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m inkbox_claude.gate.savedtexts")
    sub = ap.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="keep the exact text read from stdin")
    add.add_argument("--title", required=True)
    sub.add_parser("list", help="list the live kept texts")
    show = sub.add_parser("show", help="print one kept text exactly")
    show.add_argument("id", type=int)
    sub.add_parser("graph-sync", help="give the memory graph every live kept text it does not have yet (idempotent)")
    args = ap.parse_args(argv)
    out = out or sys.stdout
    store = store or open_store()
    if args.command == "add":
        stream = stdin or sys.stdin
        # Bytes, not text mode: universal newlines would turn \r\n into \n.
        raw = stream.buffer.read().decode("utf-8") if hasattr(stream, "buffer") else stream.read()
        try:
            row = save(store, args.title, raw)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        out.write(f"{row['id']}\n")
        return 0
    if args.command == "list":
        for row in store.list_texts():
            out.write(f"{row['id']}\t{row['title']}\t{_date_words(row['updated_at'])}\t{len(row['text'])} characters\n")
        return 0
    if args.command == "graph-sync":
        if post is None and not _graph_on():
            print("error: no memory graph is configured here (GRAPHITI_URL)", file=sys.stderr)
            return 1
        done = graph_sync(store, post)
        out.write(f"written {done['written']}, left {done['left']}\n")
        return 0 if done["left"] == 0 else 1
    row = store.get_text(args.id)
    if row is None:
        print(f"error: no kept text {args.id}", file=sys.stderr)
        return 1
    if hasattr(out, "buffer"):
        out.flush()
        out.buffer.write(row["text"].encode("utf-8"))
        out.buffer.flush()
    else:
        out.write(row["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
