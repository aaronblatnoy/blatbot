"""A finished task's result is kept once: on the request's own record.

When a task finished, the gateway used to store its whole result again as a system message in the chat
("Task #N done: <summary>\\nResult:\\n<result>"), and that message became a memory episode, so the same words lived
in the request's record, the task events, the message row and the graph (the owner's rule of 2026-12-18: "we
shouldn't be duplicative with information that's already stored").

Now the chat keeps one line, "Task #N done: <summary> -> <the result's first line>", and the row's context names the
request it stands for (CONTEXT_KEY: the request's number, its creation time and the note's first line). The whole
result is read from the request's record wherever the message is read:

  expanded_text()   a stored row's words as every reader of the chat's messages sees them: a result line is the note
                    it stands for, rebuilt from the request's record (store.history, store.history_rows, the episode
                    views in gate/episodes.py and the memory pointer reader of a stored message); any other row as
                    stored. A request whose number now holds another request (numbers can be used again) leaves the
                    line as it is.
  note_of()         a request's result as the note the chat used to store (the memory pointer reader of a task).
  pointer_of()      the memory episode's pointer (gate/mempointer.py KINDS "task"): the request's number and creation
                    time, its title and the first sentences of the result. The graph still learns from the whole note.

Existing rows are never rewritten: an old row still holds its whole note and reads as before.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional, Tuple

CONTEXT_KEY = "result_of"
LINE_CHARS = 200
_NOTE = re.compile(r"(Task #(\d+)\b[^\n]*)\nResult:\n(.*)\Z", re.S)


def split(note: Any) -> Optional[Tuple[int, str, str]]:
    """(request number, the note's first line, the result) of a task result note, or None for any other text."""
    m = _NOTE.match(str(note or ""))
    if not m:
        return None
    return int(m.group(2)), " ".join(m.group(1).split()), m.group(3)


def clean_result(text: Any) -> str:
    """A run's result as the notes carry it (manager._clean_result: no STATUS line, a tool's write result as one plain
    sentence)."""
    from . import cleantext
    text = cleantext.plain_write_result(str(text or ""))
    lines = [ln for ln in text.strip().splitlines() if not ln.strip().upper().startswith("STATUS:")]
    return "\n".join(lines).strip()


def result_of(req: Any) -> str:
    """The result the request's own record keeps: its status's summary, else its error, cleaned as a note."""
    status = getattr(req, "status", None) or {}
    return clean_result(status.get("summary") or status.get("error") or "")


def line_of(head: str, result: str) -> str:
    """The one line the chat keeps: the note's first line and the result's first line that says something."""
    first = next((" ".join(ln.split()) for ln in str(result or "").splitlines() if ln.strip()), "")
    if len(first) > LINE_CHARS:
        first = first[:LINE_CHARS].rsplit(" ", 1)[0] + "..."
    return f"{head} -> {first}" if first else head


def context_of(req: Any, head: str) -> Dict[str, Any]:
    return {"request": int(req.id), "created": int(float(getattr(req, "created_at", 0) or 0)), "head": head}


def note_of(req: Any, head: str = "") -> str:
    """The request's result as the chat's note: its first line (as stored, else rebuilt), then the result."""
    if not head:
        ok = bool((getattr(req, "status", None) or {}).get("ok")) or getattr(req, "state", "") == "done"
        head = " ".join(f"Task #{int(req.id)} {'done' if ok else 'failed'}: {getattr(req, 'summary', '') or ''}".split())
    from ..logredact import mask_credentials
    # Masked as the stored note was (Store.add_message): a pasted key never reaches a reader of the chat.
    return mask_credentials(f"{head}\nResult:\n{result_of(req)}")


def _context(row: Dict[str, Any], store: Any) -> Dict[str, Any]:
    raw = row.get("context_json")
    if raw is None and store is not None and row.get("id") and hasattr(store, "message_context"):
        raw = store.message_context(int(row["id"]))
    try:
        ctx = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (TypeError, ValueError):
        return {}
    got = ctx.get(CONTEXT_KEY)
    return got if isinstance(got, dict) else {}


def expanded_text(store: Any, row: Dict[str, Any]) -> str:
    """A stored row's words as a reader sees them (see the module's note). Never raises."""
    text = str(row.get("text") or "")
    if str(row.get("kind") or "") != "system":
        return text
    try:
        ref = _context(row, store)
        if not ref or store is None:
            return text
        req = store.get_request(int(ref["request"]))
        if req is None or int(float(getattr(req, "created_at", 0) or 0)) != int(ref.get("created") or -1):
            return text
        return note_of(req, str(ref.get("head") or ""))
    except Exception:  # noqa: BLE001 - the line is still what the chat keeps
        return text


def pointer_of(req: Any, result: str, at: Any = None) -> Any:
    from . import mempointer
    title = " ".join(str(getattr(req, "summary", "") or "").split())
    return mempointer.build("requests", ids={"request": int(req.id),
                                             "created": int(float(getattr(req, "created_at", 0) or 0))},
                            at=at, title=title, gist=mempointer.gist_of(result, title=title))
