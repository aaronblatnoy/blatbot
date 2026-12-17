"""A key in a message to people who may already read where it came from goes out whole.

The owner (2026-12-16): "if some episode is accessible to that person/role then they should be able to access it,
not much more complicated than that." Access is the permission: the secret hold (gate/secretsend.py) does not
stand between a person and an item they may read.

released(store, value, readers) is True only when EVERY secret in the message is in an item that EVERY reader may
read. Who may read an item is never decided here, only looked up through the rules that already decide it:

  a saved text      shared with a role the reader holds now (store.texts_shared_with; a person's roles from
                    store.trust_for, a group chat's from the roles it is bound to, as manager.shared_roles);
  a message         its episode passes episodes.allowed for the reader's memory groups (graphmem.readable_groups,
                    the rule every live turn uses: a person's own chats and grants, a group's own conversation).

Everything else stays held, masked, exactly as before: a stored secret (a connection's key, a sign-in token, a
secret in this process's settings) whatever it sits in; a key found in no item the gate keeps (the run read it
somewhere else, a mail ledger, a file); a key in an item some reader may not read (the owner's own chats, another
person's); a message to several people where one of them may not read it; any reader the gate cannot place; any
error (fails closed). Build proof is not touched here.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional

from .. import logredact

logger = logging.getLogger(__name__)

MAX_MESSAGES = 50          # messages holding one value that are checked


def _strings(value: Any) -> Iterable[str]:
    from .secretsend import _strings as strings
    return strings(value)


def values(value: Any) -> Optional[List[str]]:
    """The secrets in a message (text or a call's arguments) that an item could hold: the pasted keys
    (logredact's well-known prefixes). None when it carries a stored secret, which is never released."""
    from . import secretsend
    secretsend.register_settings()
    out: List[str] = []
    for s in _strings(value):
        if any(v in s for v in logredact._KNOWN):
            return None
        for m in logredact._CREDENTIAL.finditer(s):
            if m.group(0) not in out:
                out.append(m.group(0))
    return out


def reader(store: Any, chat: str, *, handles: Iterable[str] = (), is_group: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """One recipient as a reader: their memory groups (graphmem.readable_groups) and the roles they hold now
    (a group chat: the roles it is bound to). None when they cannot be placed."""
    from . import chatroles, graphmem, knowledge
    from .store import role_names
    chat = str(chat or "").strip()
    handles = [str(h) for h in handles if str(h or "").strip()]
    if not chat and not handles:
        return None
    try:
        if is_group is None:
            # A stored group route, or a Telegram group's own id (always negative).
            group = bool(chat) and (knowledge.chat_is_group(store, chat) or bool(chatroles.norm_chat(chat)))
        else:
            group = bool(is_group)
        if group:
            c = chatroles.norm_chat(chat)
            roles = sorted(r for r, rows in store.role_chat_bindings().items()
                           if c and any(chatroles.norm_chat(b.get("chat")) == c for b in rows))
            return {"groups": [graphmem.group_for(chat)], "roles": roles}
        own = chat or handles[0]
        if own.lower().startswith("tg:") and own[3:].isdigit():
            handles.append("telegram:" + own[3:])
        handles = list(dict.fromkeys([own] + handles))
        groups = graphmem.readable_groups(store, own, is_approver=False, is_group=False, handles=handles)
        roles = role_names(store.trust_for(handles).get("role"))
        return {"groups": groups, "roles": roles}
    except Exception as exc:  # noqa: BLE001 - a reader the gate cannot place reads nothing
        logger.info("[secretreaders] reader unresolved: %s: %s", type(exc).__name__, exc)
        return None


def _text_readable(store: Any, value: str, readers: List[Dict[str, Any]]) -> bool:
    shares = store.text_shares()
    for row in store.list_texts():
        if value in row["text"]:
            roles = set(shares.get(row["id"]) or [])
            if roles and all(roles & set(r.get("roles") or []) for r in readers):
                return True
    return False


def _message_readable(store: Any, value: str, readers: List[Dict[str, Any]]) -> bool:
    from . import episodes
    with store._lock:
        rows = store._db.execute("SELECT id, text FROM messages WHERE text LIKE ? ORDER BY id DESC LIMIT ?",
                                 (f"%{value}%", MAX_MESSAGES)).fetchall()
    for r in rows:
        if value not in str(r["text"] or ""):
            continue
        ep = episodes.get(store, episodes.msg_ref(int(r["id"])))
        if ep and all(episodes.allowed(ep, rd.get("groups")) for rd in readers):
            return True
    return False


def released(store: Any, value: Any, readers: List[Optional[Dict[str, Any]]]) -> bool:
    """Whether every secret in `value` comes from an item every one of `readers` may read (then it goes out whole,
    unheld). False on any doubt."""
    if store is None or not readers or any(r is None for r in readers):
        return False
    try:
        vals = values(value)
        if not vals:
            return False
        for v in vals:
            if not (_text_readable(store, v, readers) or _message_readable(store, v, readers)):
                return False
        return True
    except Exception as exc:  # noqa: BLE001 - fails closed: held as before
        logger.info("[secretreaders] check failed closed: %s: %s", type(exc).__name__, exc)
        return False


def released_to(store: Any, value: Any, recipients: Iterable[str], *, is_owner: Any = None) -> bool:
    """released() for a call's recipients (addresses, numbers, chat keys). The owner among them reads everything;
    anyone else is placed by their handle."""
    readers = []
    for r in recipients or []:
        if is_owner is not None and is_owner(r):
            continue
        readers.append(reader(store, r, handles=[r]))
    return bool(readers) and released(store, value, readers)
