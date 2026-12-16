"""Saved texts: wording the owner asked to keep exactly (a message he sends, a template, a bio, a
signature). The long-term memory graph turns whatever it is given into short facts, so the
wording of a note written to it is gone; this table keeps the text itself, byte for byte, and
gives it back the same way.

  store.py        the saved_texts table and its methods (SQLite and Postgres)
  this module     the small API the rest uses, the owner's recall block, the two run tools
                  (saved_text_find, saved_text_save) and a command line

Command line (opens the store the way the running gateway does: config.read_config().gate_db_path,
from GATE_DB_PATH, a SQLite file or a postgresql:// address; run it with the gateway's environment):

  python -m inkbox_claude.gate.savedtexts add --title "LinkedIn note for club alumni" < note.txt
  python -m inkbox_claude.gate.savedtexts list
  python -m inkbox_claude.gate.savedtexts show 12

Only the owner's private turns are given saved texts (manager.GateSession.saved_texts_block), and the
two tools answer his own requests only.

Sharing one with a role (saved_text_share): the owner may let a role use one saved text, and take that back.
The call is always held for his yes on a card (permhook), from his own request only (never a schedule, a
goal, prepared work or anyone else's request), and every share and take-back is audited in the store
(saved_text_share_audit, undoable). A person who holds that role (by hand, or through a group chat bound to
it) is then given that text the way his own turns are given his (shared_block): in their own direct chat,
or in a chat bound to the role, never in any other group. Sharing sends nothing by itself, and a message
carrying a password from a shared text to anyone else is still held for him and shown masked (secretsend).
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

import argparse
import logging
import re
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import graphmem

logger = logging.getLogger(__name__)

HEADER = "SAVED TEXTS (exact wording, quote them unchanged):"
MAX_TEXTS = 3          # whole texts shown per turn
MAX_CHARS = 4000       # their characters together; a text that does not fit is named, never clipped
MAX_NAMED = 5          # titles named for the ones left out
OWNER_ONLY_MESSAGE = f"{_OWNER_FIRST}'s saved texts are his alone: only a request he wrote himself can use them."

FIND_DESCRIPTION = (
    f"FIND A TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD (a message he sends, a template, a bio, a signature): "
    "give words from its title or its wording; the best matches come back with their id, title and the "
    "full exact text. Quote the text unchanged: never reword, shorten or fix it. Read-only. His own "
    "requests only. Facts in long-term memory only summarize a saved text; this holds the words themselves."
)
FIND_SCHEMA = {"type": "object", "required": ["query"], "properties": {
    "query": {"type": "string", "description": "words from the title or the wording; leave short, a few words"},
    "limit": {"type": "integer", "description": "how many texts at most (default 3, up to 10)"}}}
SAVE_DESCRIPTION = (
    f"SAVE AN EXACT TEXT FOR {_OWNER_FIRST.upper()}, WORD FOR WORD, when he asks to save, keep or remember an exact "
    "message, template, bio or signature. `title` is his own words for what it is, short; `text` is the "
    "text exactly as he gave it (newlines, quotes, spacing, emoji unchanged; never rewritten, never "
    "summarized). Saving under a title that already exists replaces it and keeps the old wording "
    "retired. His own requests only."
)
SAVE_SCHEMA = {"type": "object", "required": ["title", "text"], "properties": {
    "title": {"type": "string", "description": "his words for what this text is, short"},
    "text": {"type": "string", "description": "the exact text, unchanged"}}}
PURPOSE = {
    "mcp__host__saved_text_find": f"FIND A TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP WORD FOR WORD (a message he sends, a template, a bio, a signature) and quote it unchanged. Read-only. Use it when he asks for exact wording that was saved.",
    "mcp__host__saved_text_save": f"SAVE AN EXACT TEXT {_OWNER_FIRST.upper()} ASKED TO KEEP, word for word, under his own words as the title. Never reword it.",
}
FIND_TOOL = "mcp__host__saved_text_find"
SAVE_TOOL = "mcp__host__saved_text_save"
SHARE_TOOL = "mcp__host__saved_text_share"
TOOLS = (FIND_TOOL, SAVE_TOOL)

SHARE_DESCRIPTION = (
    f"LET A ROLE USE ONE OF {_OWNER_FIRST.upper()}'S SAVED TEXTS, or take that back, when he asks for it (\"this should "
    "be accessible by the X role\", \"stop letting X see it\"). `id` is the saved text's number, or `title` words "
    "from its title (when he replies to the message it was saved from, it is the text saved then: match it by "
    "its title and time with saved_text_find); `role` is the role's name; `take_back` true takes the share away. Never quote the text itself "
    "here or in a group. Always waits for his yes on a card. His own requests only."
)
SHARE_SCHEMA = {"type": "object", "required": ["role"], "properties": {
    "id": {"type": "integer", "description": "the saved text's number"},
    "title": {"type": "string", "description": "words from its title, when the number is not known"},
    "role": {"type": "string", "description": "the role's name"},
    "take_back": {"type": "boolean", "description": "true to take the share away (default false)"}}}
PURPOSE[SHARE_TOOL] = (f"LET A ROLE USE ONE OF {_OWNER_FIRST.upper()}'S SAVED TEXTS, or take that back, by the text's "
                       "number and the role's name. Waits for his yes.")
SHARE_REFUSAL = (f"Only {_OWNER_FIRST}'s own request can share one of his saved texts with a role, and only after his "
                 "yes on a card. Do not try another route; say in one line that it was not done.")
SHARED_HEADER = f"SAVED TEXTS {_OWNER_FIRST.upper()} SHARED WITH YOUR ROLE (exact wording, quote them unchanged):"

# Labels that put a password or a code right after them ("Password: ...", "pin - 1234").
_SECRET_LABEL = re.compile(r"(?im)\b(?:password|passcode|passwd|pass ?phrase|pass|pwd|pw|pin|otp|secret|api ?key|"
                           r"token|security code|access code)\b\s*[:=\-]\s*(\S+)")


def _date_words(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def graph_note(title: str, ts: float) -> str:
    """The one statement the graph gets: that the text exists, never its wording."""
    return (f'An exact text titled "{title}" was saved on {_date_words(ts)}. It can be read back '
            f'word for word from saved texts.')


def save(store: Any, title: str, text: str, *, note_graph: bool = True) -> Dict[str, Any]:
    """Keep `text` exactly under `title`, then tell the graph it exists. The graph write never
    fails the save: whatever it does, the row is already stored. `graph` says whether it was accepted."""
    row = store.save_text(title, text)
    row["graph"] = False
    if note_graph and not row.get("unchanged"):
        try:
            row["graph"] = bool(graphmem.write_now(graphmem.episode("owner", "inbound", graph_note(row["title"], row["created_at"]))))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[savedtexts] graph note failed (the text is saved): %s", exc)
    return row


def find(store: Any, query: str, limit: int = MAX_TEXTS, strict: bool = False) -> List[Dict[str, Any]]:
    return store.search_texts(query, limit=limit, strict=strict)


def recall_block(store: Any, query: str) -> str:
    """The block of matching saved texts for one private turn of the owner's, or "". Whole texts only:
    at most MAX_TEXTS and MAX_CHARS together; a match that does not fit is named by title and id."""
    return _block(find(store, query, limit=MAX_TEXTS + MAX_NAMED, strict=True), HEADER)


def _block(matches: List[Dict[str, Any]], header: str) -> str:
    if not matches:
        return ""
    shown: List[str] = []
    named: List[str] = []
    used = 0
    count = 0
    for row in matches[:MAX_TEXTS + MAX_NAMED]:
        text = row["text"]
        if count < MAX_TEXTS and used + len(text) <= MAX_CHARS:
            used += len(text)
            count += 1
            shown.append(f'[saved text {row["id"]}] {row["title"]} (saved {_date_words(row["updated_at"])})\n'
                         f"<<<\n{text}\n>>>")
        else:
            named.append(f'[saved text {row["id"]}] {row["title"]}')
    if not shown and header != HEADER:
        return ""
    parts = [header] + shown
    if named and header == HEADER:
        parts.append("Too long to show here; read one with saved_text_find before quoting it:\n"
                     + "\n".join(named[:MAX_NAMED]))
    return "\n\n".join(parts)


def tool_find(args: Dict[str, Any], store: Any, owner_asked: bool) -> str:
    if not owner_asked:
        return "ERROR: " + OWNER_ONLY_MESSAGE
    query = " ".join(str((args or {}).get("query") or "").split())
    if not query:
        return "ERROR: a query is required"
    try:
        limit = max(1, min(int((args or {}).get("limit") or MAX_TEXTS), 10))
    except (TypeError, ValueError):
        limit = MAX_TEXTS
    rows = find(store, query, limit=limit)
    if not rows:
        return f"No saved text matches {query!r}."
    out = [HEADER]
    for row in rows:
        out.append(f'[saved text {row["id"]}] {row["title"]} (saved {_date_words(row["updated_at"])})\n'
                   f'<<<\n{row["text"]}\n>>>')
    return "\n\n".join(out)


def tool_save(args: Dict[str, Any], store: Any, owner_asked: bool) -> str:
    if not owner_asked:
        return "ERROR: " + OWNER_ONLY_MESSAGE
    try:
        row = save(store, str((args or {}).get("title") or ""), str((args or {}).get("text") or ""))
    except ValueError as exc:
        return f"ERROR: {exc}"
    if row.get("unchanged"):
        return f'Already saved under "{row["title"]}" (saved text {row["id"]}); nothing changed.'
    return (f'Saved word for word as "{row["title"]}" (saved text {row["id"]})'
            + (f"; the earlier wording under that title (saved text {row['replaced_id']}) is kept retired" if row.get("replaced_id") else "")
            + ".")


# ---- sharing one saved text with a role ----------------------------------------------------------------------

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


def resolve(store: Any, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The saved text a share call means: by its number, else the newest live text whose title holds the words
    given as `title` (so the run never has to read the text itself to name it). None when neither finds one."""
    args = args or {}
    if store is None:
        return None
    if args.get("id") not in (None, ""):
        try:
            return store.get_text(int(args.get("id")))
        except (TypeError, ValueError):
            return None
    title = " ".join(str(args.get("title") or "").split())
    if not title:
        return None
    words = [w for w in re.findall(r"\w+", title.lower()) if len(w) >= 3]
    rows = [r for r in store.list_texts() if words and all(w in r["title"].lower() for w in words)]
    return rows[0] if rows else None


def share_card(store: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """What the card for one share call shows: the role, the text's title, who holds the role now. Never the text."""
    args = args or {}
    row = resolve(store, args)
    title = " ".join(str((row or {}).get("title") or "").split())
    role = _role_name(args.get("role"))
    try:
        sentence = holders_sentence(role_holders(store, role)) if store is not None and role else ""
    except Exception as exc:  # noqa: BLE001 - a card is never held back for its members line
        logger.warning("[savedtexts] holders of %r unreadable: %s", role, exc)
        sentence = ""
    return {"role": role, "title": title, "take_back": bool(args.get("take_back")), "sentence": sentence}


def tool_share(args: Dict[str, Any], store: Any, owner_asked: bool, by: str = "") -> str:
    """Runs only after his yes on the card (permhook holds every call). His own requests only."""
    if not owner_asked:
        return "ERROR: " + SHARE_REFUSAL
    args = args or {}
    take_back = bool(args.get("take_back"))
    row = resolve(store, args)
    if row is None:
        return "ERROR: no saved text matches; give its number as id (saved_text_find) or words from its title"
    text_id = int(row["id"])
    try:
        done = store.share_text(text_id, str(args.get("role") or ""), share=not take_back, by=by or "owner")
    except ValueError as exc:
        return f"ERROR: {exc}"
    role = _role_name(args.get("role"))
    if not done["changed"]:
        return (f'"{row["title"]}" was already ' + ("not shared with" if take_back else "shared with")
                + f" the {role} role; nothing changed.")
    return (f'The {role} role ' + ("no longer uses" if take_back else "can now use")
            + f' "{row["title"]}" (saved text {text_id}).')


def secret_values(text: str) -> List[str]:
    """The values written after a password-like label in a text ("Password: hunter22" gives "hunter22")."""
    out: List[str] = []
    for m in _SECRET_LABEL.finditer(str(text or "")):
        v = m.group(1).strip().strip(".,;\"'")
        if len(v) >= 4 and v not in out:
            out.append(v)
    return out


def guard_secrets(text: str) -> int:
    """Count every password-like value in a shared text as a stored secret (logredact), so a message carrying it to
    anyone else is held for the owner and shown masked (secretsend), and it is never logged. Returns how many."""
    from .. import logredact
    values = secret_values(text)
    for v in values:
        logredact.add_secret(v)
    return len(values)


def shared_block(store: Any, roles: List[str], query: str) -> str:
    """The saved texts shared with any of `roles` that match this turn's message, verbatim, laid out as the owner's
    own recall block; "" when none. A role member's turn only (manager.GateSession.saved_texts_block)."""
    allowed = {row["id"] for row in store.texts_shared_with(roles)}
    if not allowed:
        return ""
    matches = [r for r in find(store, query, limit=50, strict=True) if r["id"] in allowed]
    out = _block(matches, SHARED_HEADER)
    for row in matches[:MAX_TEXTS]:
        guard_secrets(row["text"])
    return out


def open_store() -> Any:
    """The store the running gateway uses: its configured database, SQLite file or Postgres."""
    from ..config import read_config
    from .store import Store
    return Store(read_config().gate_db_path)


def main(argv: Optional[List[str]] = None, store: Any = None, stdin: Any = None, out: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m inkbox_claude.gate.savedtexts")
    sub = ap.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="save the exact text read from stdin")
    add.add_argument("--title", required=True)
    sub.add_parser("list", help="list the live saved texts")
    show = sub.add_parser("show", help="print one saved text exactly")
    show.add_argument("id", type=int)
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
    row = store.get_text(args.id)
    if row is None:
        print(f"error: no saved text {args.id}", file=sys.stderr)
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
