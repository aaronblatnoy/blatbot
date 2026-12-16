"""Where a proof may be posted besides the owner's own chat, and who may act on it there.

The owner's ask (2026-12-15): one review item may be posted in several chats; when it is approved in one, the others
notice. Then: "this would ONLY be applicable to code reviews", and "ONLY when i explicitly say to also send to whatever
other group". So a destination other than his own chat ("me") is taken only when all of these hold:

  * the chat is listed in the instance's private allow-list (private/proofdest.yaml) and turned on for proofs;
  * the proof's declared action is of the code kind (a repository and a pull request or commit), and the chat's
    `kinds` list allows code. Code is the only kind a group ever takes, whatever the file says;
  * the proof carries `owner_said`: his own words asking for this piece of work to be posted there;
  * the proof does not belong to a stealth workstream (decided only from data the gateway has: the Blatbot request's
    or task's workstream, or an explicit `workstream` field; an explicit workstream Blatbot does not know refuses).

Nothing here sends anything; it reads the private file and the store.

private/proofdest.yaml (never in git; nothing in code names a chat):

  chats:
    - name: <the chat's name as Blatbot knows it>
      chat_id: "<Telegram chat id>"       pins the chat (preferred); without it the name must match exactly one
                                          known Telegram group
      proofs: true                        may receive proofs (false or absent: refused)
      kinds: [code]                       what may be posted there (only code is ever taken)
      approve: members                    who may Approve / Disapprove there: owner | role:<role name> | named | members
      comment: members                    who may Comment there: owner | role:<role name> | members

  named    only people the proof itself names in its `approvers` field, who also hold a role bound to that chat.
  members  anyone who taps from inside that chat.

The owner's own tap is accepted in every posting. A chat that is not listed is refused.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .. import instance

logger = logging.getLogger(__name__)

ME = "me"
ME_WORDS = ("me", "owner")
KINDS_ALLOWED = ("code",)          # the only kind a group ever takes (enforced here, whatever the file says)
APPROVE_RULES = ("owner", "named", "members")
COMMENT_RULES = ("owner", "members")
TO_MAX = 6
OWNER_SAID_MAX = 2000
APPROVERS_MAX = 20


class Refused(ValueError):
    """A destination this proof may not go to (the reason is safe to show the caller)."""


def _low(x: Any) -> str:
    return " ".join(str(x or "").split()).lower()


def _rule(raw: Any, allowed: tuple) -> str:
    """A rule as written in the file, checked; "" when it is not a known one (nobody but the owner then)."""
    rule = _low(raw)
    if rule in allowed:
        return rule
    if rule.startswith("role:") and _low(rule[5:]):
        return "role:" + _low(rule[5:])
    return ""


def _yes(raw: Any) -> bool:
    return raw is True or _low(raw) in ("yes", "true", "on", "1")


def config() -> List[Dict[str, Any]]:
    """The listed chats, checked: [{"name", "chat_id", "proofs", "kinds", "approve", "comment"}]."""
    raw = instance.private("proofdest", "chats", [])
    out: List[Dict[str, Any]] = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        name = " ".join(str(c.get("name") or "").split())
        chat_id = str(c.get("chat_id") or "").strip()
        if not name and not chat_id:
            continue
        kinds = c.get("kinds")
        kinds = [kinds] if isinstance(kinds, str) else kinds if isinstance(kinds, list) else []
        out.append({"name": name, "chat_id": chat_id, "proofs": _yes(c.get("proofs")),
                    "kinds": [k for k in (_low(x) for x in kinds) if k in KINDS_ALLOWED],
                    "approve": _rule(c.get("approve"), APPROVE_RULES) or "owner",
                    "comment": _rule(c.get("comment"), COMMENT_RULES) or "owner"})
    return out


def entry_for_chat(chat_id: Any) -> Optional[Dict[str, Any]]:
    """The listed, turned-on entry for this Telegram chat id, or None (fails closed)."""
    cid = str(chat_id or "").strip()
    for c in config():
        if c["chat_id"] and c["chat_id"] == cid and c["proofs"]:
            return c
    return None


def _entry_for_name(name: str) -> Optional[Dict[str, Any]]:
    want = _low(name)
    for c in config():
        if want and (_low(c["name"]) == want or c["chat_id"] == str(name).strip()):
            return c
    return None


def _chat_id_of(store: Any, entry: Dict[str, Any]) -> str:
    """The Telegram chat id of a listed chat: pinned in the file, else the one known Telegram group with exactly that
    name (never a near match)."""
    if entry.get("chat_id"):
        return str(entry["chat_id"])
    try:
        groups = store.known_group_chats()
    except Exception:  # noqa: BLE001
        groups = []
    hits = [g for g in groups if str(g.get("channel")) == "telegram" and _low(g.get("title")) == _low(entry["name"])]
    if len(hits) != 1:
        raise Refused(f"the chat “{entry['name']}” is listed for proofs but Blatbot cannot tell which chat it is")
    return str(hits[0]["chat_id"]).removeprefix("tg:")


def to_of(payload: Any) -> List[str]:
    """The destinations a proof names (`to`), checked; ["me"] when it names none."""
    raw = payload.get("to") if isinstance(payload, dict) else None
    if raw in (None, "", []):
        return [ME]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise Refused("to is a list of destinations: \"me\" and the names of chats turned on for proofs")
    out: List[str] = []
    for x in raw:
        name = ME if _low(x) in ME_WORDS else " ".join(x.split())
        if _low(name) not in [_low(o) for o in out]:
            out.append(name)
    if len(out) > TO_MAX:
        raise Refused(f"a proof goes to at most {TO_MAX} places")
    if ME not in out:
        out.insert(0, ME)            # his own chat is always the first posting
    else:
        out.remove(ME)
        out.insert(0, ME)
    return out


def _stealth_stream(store: Any, source: Dict[str, Any], workstream: str) -> Optional[str]:
    """The stealth to-do workstream this proof belongs to, or None. Read only from data the gateway has."""
    from . import todos
    conf = todos.config()
    stealth = {_low(s["name"]) for s in conf["streams"] if s["stealth"]}
    if workstream:
        name = todos.resolve(workstream, conf)
        if name is None:
            raise Refused(f"the workstream “{workstream}” is not one Blatbot knows")
        return name if _low(name) in stealth else None
    tid = 0
    try:
        if source.get("task_id"):
            tid = int(source["task_id"])
        elif source.get("request_id"):
            tid = int(store.task_id_for_request(int(source["request_id"])) or 0)
    except Exception:  # noqa: BLE001
        tid = 0
    if not tid:
        return None
    from . import workstreams
    try:
        ws_id, _ = workstreams.task_workstream(store, tid)
        ws = workstreams.by_id(store, ws_id) if ws_id is not None else None
    except Exception:  # noqa: BLE001
        ws = None
    name = str((ws or {}).get("name") or "")
    if not name:
        return None
    placed, _skip = todos._from_task_ws(name, conf)
    for cand in (placed, name):
        if cand and _low(cand) in stealth:
            return cand
    return None


def approvers_of(store: Any, payload: Any) -> List[Dict[str, str]]:
    """The people a proof names in `approvers` (for a chat whose Approve rule is `named`): each must be exactly one
    person Blatbot has a record for (by display name, or the person's id). [{"person_id", "name"}]."""
    raw = payload.get("approvers") if isinstance(payload, dict) else None
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or len(raw) > APPROVERS_MAX or not all(isinstance(x, str) and x.strip() for x in raw):
        raise Refused(f"approvers is a list of up to {APPROVERS_MAX} people's names")
    try:
        people = store.list_people()
    except Exception:  # noqa: BLE001
        people = []
    out: List[Dict[str, str]] = []
    for name in raw:
        hits = [p for p in people if p.get("id") == name.strip() or _low(p.get("display")) == _low(name)]
        if len(hits) != 1:
            raise Refused(f"approvers: “{' '.join(name.split())}” is not exactly one person Blatbot knows")
        if hits[0]["id"] not in [o["person_id"] for o in out]:
            out.append({"person_id": str(hits[0]["id"]), "name": str(hits[0].get("display") or "")})
    return out


def owner_said_of(payload: Any) -> str:
    raw = payload.get("owner_said") if isinstance(payload, dict) else None
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        raise Refused("owner_said is his own words, as text")
    words = " ".join(raw.split())
    if len(words) > OWNER_SAID_MAX:
        raise Refused(f"owner_said is at most {OWNER_SAID_MAX} characters")
    return words


def resolve(store: Any, payload: Dict[str, Any], *, source: Dict[str, Any], action: Optional[Dict[str, Any]],
            approvers: Optional[List[Dict[str, str]]] = None) -> List[Dict[str, Any]]:
    """Every posting a proof asks for, checked, in order (his own chat first): [{"to": "me"}] or, for a group,
    {"to", "name", "chat", "approve", "comment"}. Raises Refused for any destination that may not be used."""
    names = to_of(payload)
    out: List[Dict[str, Any]] = [{"to": ME}]
    groups = names[1:]
    if not groups:
        return out
    if not isinstance(action, dict) or action.get("kind") != "code":
        raise Refused("only a code review (a proof whose action names a repository and a pull request or commit) "
                      "may be posted outside the owner's own chat")
    if not owner_said_of(payload):
        raise Refused("a group posting needs his explicit ask: put his own words asking for this work to be posted "
                      "there in owner_said, quoted exactly")
    workstream = " ".join(str(payload.get("workstream") or "").split())
    stream = _stealth_stream(store, source, workstream)
    if stream is not None:
        raise Refused("this work belongs to a workstream that never leaves the owner's own chat; send it to \"me\" "
                      "only")
    seen = set()
    for name in groups:
        entry = _entry_for_name(name)
        if entry is None or not entry["proofs"]:
            raise Refused(f"the chat “{name}” is not turned on for proofs")
        if "code" not in entry["kinds"]:
            raise Refused(f"the chat “{name}” is not turned on for code reviews")
        chat = _chat_id_of(store, entry)
        if chat in seen:
            continue
        seen.add(chat)
        if entry["approve"] == "named" and not approvers:
            raise Refused(f"in “{entry['name'] or name}” only people the proof names may approve: give approvers")
        out.append({"to": name, "name": entry["name"] or name, "chat": chat, "approve": entry["approve"],
                    "comment": entry["comment"]})
    return out


# --- who may act --------------------------------------------------------------------------------------------

def who_words(rule: str, *, approvers: Optional[List[Dict[str, str]]] = None) -> str:
    """Who a rule lets act, in words (the owner always may)."""
    if rule == "members":
        return "people in this chat"
    if rule.startswith("role:"):
        return f"the owner or people with the role {rule[5:]}"
    if rule == "named":
        named = ", ".join(a.get("name") or "" for a in approvers or [] if a.get("name"))
        return f"the owner or {named}" if named else "the owner"
    return "the owner"


def bound_roles(store: Any, chat: str) -> List[str]:
    """The roles bound to this chat (gate/chatroles.py)."""
    from . import chatroles
    c = chatroles.norm_chat(chat)
    try:
        bindings = store.role_chat_bindings()
    except Exception:  # noqa: BLE001
        return []
    return sorted(role for role, rows in bindings.items() if any(r.get("chat") == c for r in rows))


def live_entry(posting: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The listed, turned-on entry a posting's chat has now (re-read each time), or None."""
    cid = str(posting.get("chat") or "")
    for c in config():
        if not c["proofs"]:
            continue
        if c["chat_id"] and c["chat_id"] == cid:
            return c
        if not c["chat_id"] and _low(c["name"]) and _low(c["name"]) == _low(posting.get("name")):
            return c
    return None


def rule_for(posting: Dict[str, Any], button: str) -> str:
    """The rule for "approve" (Approve and Disapprove) or "comment" in this posting, as the file says now; "owner" when
    the chat is no longer turned on."""
    entry = live_entry(posting)
    return str(entry[button]) if entry else "owner"


def allows(store: Any, button: str, who: Dict[str, Any], posting: Dict[str, Any],
           approvers: Optional[List[Dict[str, str]]] = None) -> bool:
    """Whether this person may press this button ("approve" or "comment") in this posting. The owner always may;
    anyone else only by the chat's rule as the file says now (turning a chat off stops its taps)."""
    if who.get("owner"):
        return True
    if who.get("is_bot") or not who.get("tg_id") or live_entry(posting) is None:
        return False
    rule = rule_for(posting, button)
    if rule == "members":
        return True
    held = [_low(r) for r in who.get("roles") or []]
    if rule.startswith("role:"):
        return rule[5:] in held
    if rule == "named" and button == "approve":
        if not who.get("person_id") or who["person_id"] not in [a.get("person_id") for a in approvers or []]:
            return False
        return any(r in held for r in bound_roles(store, str(posting.get("chat") or "")))
    return False


def describe(store: Any, postings: List[Dict[str, Any]], approvers: Optional[List[Dict[str, str]]] = None
             ) -> List[Dict[str, Any]]:
    """What a dry run reports: each destination and who could act in it."""
    out = []
    for p in postings:
        if p.get("to") == ME:
            out.append({"to": ME, "chat": "his own private chat", "approve": "the owner", "comment": "the owner"})
            continue
        row = {"to": p["to"], "chat": p["name"], "chat_id": p["chat"], "approve": who_words(p["approve"],
                                                                                         approvers=approvers),
               "comment": who_words(p["comment"]), "approve_rule": p["approve"], "comment_rule": p["comment"]}
        if p["approve"] == "named":
            row["bound_roles"] = bound_roles(store, p["chat"])
        out.append(row)
    return out
