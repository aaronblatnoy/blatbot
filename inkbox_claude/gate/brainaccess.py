"""Access labels on long-term memory, and team isolation.

The owner's rule (2026-12-10): chats and a team's mail are written to the brain, reading it is gated by
role, a team's people read only that team's episodes and nobody outside the team reads them, and the
team is held through a role.

Every episode in the graph has an access label, decided from its name (the only thing a fact
carries back about where it came from) and written into its source description when it is stored:

  msg-<message id>          chat:<chat id>. The provenance rule in graphmem.readable_by: readable
                            by whoever may read that chat. The chat is the one confirmed from the
                            item itself (gate/memorigin.py), never the chat of whatever row has its
                            number now; an item whose chat is not confirmed is no chat (owner only
                            when it is a fact's only kind of source). When the chat is one of a team's chats
                            (a direct chat with a person holding the team's role, or a Telegram
                            chat on the team's list) it is also a team episode.
  tgacct-<chat>-<a>-<b>     team:<team>, chat members only, when the chat is on the team's list
                            (accountledger.py writes the list at every sweep); otherwise owner.
  gmail-<account key>-<id>  team:<team> when the mailbox is the team's (mailledger.team_for);
                            otherwise owner.
  wa-<conversation>-<a>-<b> chat:<chat id>, the gateway chat that WhatsApp conversation is
                            (whatsappledger.py writes the list at every sweep): read exactly like
                            that chat's own stored messages (msg-<id>); owner when the
                            conversation has no chat on the list.
  claude-<session>-<a>-<b>  owner (claudeledger.py: durable facts from the owner's Claude Code sessions).
  anything else             owner.

A team is held through a role: the role carries `memory:team:<team>` (the teams are the instance's own
setting, each on a role of the same name). A team's name may be its role's whole name, spaces included
("club exec": `memory:team:club exec`); names are compared in lower case with single spaces. The teams are
the private folder's list (brainaccess.yaml `teams`) plus every team a ledger mailbox names
(mailledger.yaml `mailboxes`), so a team mailbox always has its team. Who may read what, per fact (every supporting episode is checked, so a fact
blended from a team chat and a private one goes to neither side):

  owner (approver)          everything;
  a team member             only facts whose every episode is the team's and readable to them:
                            a team mailbox, a team Telegram chat they are a member of, or one of
                            their own chats that is a team chat. memory:all, memory:groups and
                            subject grants are ignored for them;
  anyone else               the provenance rule (graphmem.readable_by), minus any fact with an
                            episode that is a team's and minus any fact with a ledger or other
                            non-message episode (owner only). A team's chats are the team's alone
                            (the owner, 2026-12-14: "Team chats team-only"): no grant opens one to
                            anyone outside the team, memory:groups and memory:chat:<chat> included
                            (graphmem.groups_for_grants leaves the team's chats out of what those
                            open, team_chat_keys). The one exception is a group's own turn: inside
                            a team's group chat the bot still reads that group's own conversation,
                            to the people in that room.

Own correspondence (the owner, 2026-12-15: "everybody should have access to their own correspondences", with him
or with a team mailbox). Any person on record also reads the ledger episodes that are their own correspondence, team
or not, whatever else they hold:

  gmail-...                 one of their email addresses is on that message's From/To/Cc/Bcc (gate/mailpeople.py
                            keeps them per message, so a later message in the thread that went only to someone
                            else stays hidden). Every ledger mailbox: the owner's own and the team mailboxes.
  tgacct-<chat>-...         the chat is their one-to-one chat with the owner (the chat id is their Telegram id),
                            or a group whose member list (account-ledger.json, the access list) holds one of
                            their Telegram ids.
  wa-...                    unchanged: already read exactly where that chat's own messages are.

A group chat bound to a role (gate/chatroles.py, the owner's own setting, 2026-12-15: "if they're in the groupchat,
they should have access to the contents from the group chat"). Everyone in it now reads its stored contents, whatever
else they hold:

  tgacct-<chat>-...         the account ledger stores a bound chat like a team's chats (accountledger.py), marked
                            "bound" on its access list; its readers are who is in the chat now (Store.bound_chat_members:
                            the owner's account's last good list, at most chatroles.STALE_S old, plus whom the bot heard
                            since), never the list a failed sweep left behind. No good list: nobody but the owner.
  msg-<id> in the chat      the bot's own record of the chat: graphmem.groups_for_grants gives a member the chat's key and
                            BOUND_KEY + its key, and a team member reads it too (a bound chat that is also a team's chat
                            stays the team's alone).

A reader's addresses and Telegram ids are their person's contacts in the store (graphmem.groups_for_grants adds
them as `addr:<address>`, `tgmember:<id>` and `person:<person id>` keys); a contact that belongs to no person
gives nothing, and a mail episode with unknown participants gives nobody anything. The fact rule holds: a fact
learned from a ledger episode is read only when every one of its episodes is readable by that reader, so a fact
blended from their message and an unrelated one stays hidden.

A Granola call shared as a link in a Telegram chat (gate/sharednotes.py, the owner, 2026-12-15):

  granola-<note id>         the owner's alone, unless the note was shared: then also whoever may read a message it
                            was shared in, by the rules above (note_readable): a share the bot heard is read like that
                            stored message (msg-<id>), a share on the owner's own account like that chat's own
                            transcripts (tgacct-<chat>-...). Shared in several chats: the readers of each. A note from
                            his own account that nobody shared has no share and stays owner only.

A text the owner asked to keep word for word (gate/savedtexts.py):

  text-<id>                 the owner's, and whoever holds a role it is shared with now (text_readable, the one rule
                            for a kept text and everything learned from it). A broad memory grant (memory:all,
                            memory:groups, memory:chat:..., memory:topic:...) or a team never opens one.

Unknown names, unknown chats and any error give a non-owner nothing (fails closed). Read-only.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from inkbox_claude.instance import private

def norm(team: Any) -> str:
    """A team's name as compared everywhere: lower case, single spaces."""
    return " ".join(str(team or "").lower().split())


def configured_teams(listed: Any, mailboxes: Any) -> Tuple[str, ...]:
    """The teams: the listed ones, then each team a ledger mailbox names (in order, once each)."""
    names = [norm(t) for t in (listed or [])]
    names += [norm(m.get("team")) for m in (mailboxes or []) if isinstance(m, dict)]
    return tuple(dict.fromkeys(n for n in names if n))


TEAMS = configured_teams(private("brainaccess", "teams", []), private("mailledger", "mailboxes", []))
GRANT_PREFIX = "memory:team:"
TEAM_KEY = "team:"          # the key a team grant adds to a reader's memory groups
MEMBER_KEY = "tgmember:"    # one per Telegram id the reader holds (chat-member check)
ADDR_KEY = "addr:"          # one per email address on the reader's person (own correspondence)
PERSON_KEY = "person:"      # the reader's person on record (an override naming them, gate/brainoverrides.py)
BOUND_KEY = "boundchat:"    # one per bound group chat the reader is in now (its key follows: graphmem.group_for)
ROLE_KEY = "role:"          # one per role the reader holds now (a group chat: each role it is bound to); only a kept
                            # text shared with that role reads by it (text_readable)
CACHE_S = 60.0

_MSG = re.compile(r"msg-(\d{1,11})")
_TG = re.compile(r"tgacct-(-?\d+)-\d+-\d+")
_MAIL = re.compile(r"gmail-([0-9a-f]{16})-.+")
_WA = re.compile(r"wa-([0-9a-f]{12})-\d+-\d+")
_NOTE = re.compile(r"granola-([A-Za-z0-9_-]{4,80})")
_TEXT = re.compile(r"text-(\d{1,12})")


def known(team: Any) -> bool:
    return bool(norm(team)) and norm(team) in TEAMS


def grant(team: str) -> str:
    return GRANT_PREFIX + norm(team)


def grant_team(name: Any) -> str:
    """The team a `memory:team:<team>` entry names, or ""."""
    low = str(name or "").strip().lower()
    return norm(low[len(GRANT_PREFIX):]) if low.startswith(GRANT_PREFIX) else ""


def key(team: str) -> str:
    return TEAM_KEY + norm(team)


def member_key(telegram_id: Any) -> str:
    return MEMBER_KEY + str(telegram_id).strip()


def addr_key(address: Any) -> str:
    return ADDR_KEY + str(address or "").strip().lower()


def person_key(person_id: Any) -> str:
    return PERSON_KEY + str(person_id or "").strip()


def bound_key(chat_memory_key: str) -> str:
    return BOUND_KEY + str(chat_memory_key or "")


def addrs_in(groups: Any) -> Set[str]:
    return {g[len(ADDR_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(ADDR_KEY) and "@" in g}


def teams_in(groups: Any) -> Set[str]:
    return {g[len(TEAM_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(TEAM_KEY) and known(g[len(TEAM_KEY):])}


def members_in(groups: Any) -> Set[str]:
    return {g[len(MEMBER_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(MEMBER_KEY)}


def role_key(role: Any) -> str:
    return ROLE_KEY + norm(role)


def role_keys(roles: Iterable[Any]) -> List[str]:
    """The reader keys for the roles a reader holds (graphmem.groups_for_grants, graphmem.chat_role_keys)."""
    return list(dict.fromkeys(role_key(r) for r in roles or [] if norm(r)))


def roles_in(groups: Any) -> Set[str]:
    return {g[len(ROLE_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(ROLE_KEY) and g[len(ROLE_KEY):]}


def label_text(label: str) -> str:
    """The access label as stored in an episode's source description."""
    return f"access {label}"


# --- the team lists ---------------------------------------------------------------------------

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": -1e9, "tg": {}, "mail": {}, "chats": {}, "wa": {}, "tgm": {}}
_team_chats_lookup: Optional[Callable[[str], Iterable[str]]] = None
_bound_lookup: Optional[Callable[[], Dict[str, Set[str]]]] = None
_note_shares_lookup: Optional[Callable[[str], Iterable[Dict[str, Any]]]] = None
_text_shares_lookup: Optional[Callable[[int], Iterable[str]]] = None


def set_note_shares_lookup(fn: Optional[Callable[[str], Iterable[Dict[str, Any]]]]) -> None:
    """Where a kept Granola note was shared (the store registers Store.note_shares)."""
    global _note_shares_lookup
    _note_shares_lookup = fn


def set_text_shares_lookup(fn: Optional[Callable[[int], Iterable[str]]]) -> None:
    """The roles a kept text is shared with now (the store registers Store.text_share_roles: a live text's only)."""
    global _text_shares_lookup
    _text_shares_lookup = fn


def set_bound_lookup(fn: Optional[Callable[[], Dict[str, Set[str]]]]) -> None:
    """Who is in each bound group chat now (the store registers Store.bound_chat_members)."""
    global _bound_lookup
    _bound_lookup = fn
    clear_cache()


def bound_members() -> Optional[Dict[str, Set[str]]]:
    """Bound chat (Telegram id) -> the Telegram ids in it now. None when it cannot be worked out (fails closed: a bound
    chat's transcripts then reach nobody but the owner)."""
    if _bound_lookup is None:
        return {}
    try:
        return {str(k): {str(i) for i in v} for k, v in (_bound_lookup() or {}).items()}
    except Exception:  # noqa: BLE001 - fails closed
        return None


def set_team_chats_lookup(fn: Optional[Callable[[str], Iterable[str]]]) -> None:
    """How a team's own Blatbot chats are found (the store registers Store.team_memory_chats:
    the direct chats of the people holding the team's role)."""
    global _team_chats_lookup
    _team_chats_lookup = fn
    clear_cache()


def clear_cache() -> None:
    with _lock:
        _cache["at"] = -1e9


def ledger_access_path() -> Path:
    from ..config import state_dir
    return state_dir() / "account-ledger.json"


def _load_tg() -> Dict[str, Dict[str, Any]]:
    """Telegram chat id -> {"team": ..., "members": [ids]}, as the account ledger last wrote it.
    A missing or unreadable file means no team chats (nothing is admitted from it)."""
    try:
        data = json.loads(ledger_access_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for chat, v in ((data or {}).get("access") or {}).items():
        if isinstance(v, dict) and known(v.get("team")):
            out[str(chat)] = {"team": norm(v["team"]),
                              "members": [str(m) for m in v.get("members") or []]}
    return out


def _load_tg_members() -> Optional[Dict[str, Set[str]]]:
    """Telegram chat id -> member ids, for every chat on the account ledger's access list, team or not (own
    correspondence). None when the file is missing or unreadable: then no transcript reaches anyone by
    correspondence, a one-to-one chat included (fails closed)."""
    try:
        data = json.loads(ledger_access_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    access = data.get("access") if isinstance(data, dict) else None
    if not isinstance(access, dict):
        return None
    out = {str(chat): {str(m) for m in v.get("members") or []} for chat, v in access.items() if isinstance(v, dict)}
    bound = None
    for chat, v in access.items():
        if isinstance(v, dict) and v.get("bound"):
            # A bound chat is read by who is in it now, never by the list a failed sweep left behind.
            if bound is None:
                bound = bound_members()
            out[str(chat)] = set((bound or {}).get(str(chat)) or set())
    return out


def _load_mail() -> Dict[str, str]:
    from .. import mailledger
    out = {}
    try:
        pairs = mailledger.accounts()
    except Exception:  # noqa: BLE001 - a bad setting labels no mailbox as a team's
        return {}
    try:
        pairs = list(dict.fromkeys(list(pairs) + [(m["server"], m["account"]) for m in mailledger.mailboxes()]))
    except Exception:  # noqa: BLE001
        return {}
    for server, account in pairs:
        team = norm(mailledger.team_for(server, account))
        if team and known(team):
            out[mailledger.account_key(server, account)] = team
    return out


def _load_wa() -> Dict[str, str]:
    """WhatsApp conversation key -> the gateway chat it is, as the WhatsApp ledger last wrote it.
    A missing or unreadable file, or a conversation with no chat, admits nothing (owner only)."""
    from ..config import state_dir
    try:
        data = json.loads((state_dir() / "whatsapp-ledger.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    access = data.get("access") if isinstance(data, dict) else None
    out = {}
    for key, v in (access if isinstance(access, dict) else {}).items():
        if isinstance(v, dict) and str(v.get("chat") or "").strip():
            out[str(key)] = str(v["chat"]).strip()
    return out


def _lists() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    now = time.monotonic()
    with _lock:
        if now - float(_cache["at"]) < CACHE_S:
            return _cache["tg"], _cache["mail"]
    tg, mail, wa, tgm = _load_tg(), _load_mail(), _load_wa(), _load_tg_members()
    with _lock:
        _cache.update(at=now, tg=tg, mail=mail, chats={}, wa=wa, tgm=tgm)
    return tg, mail


def ledger_chat(name: Any) -> Optional[str]:
    """The gateway chat a WhatsApp ledger episode (wa-...) was said in, or None (any other name, or a
    conversation with no chat on the ledger's list)."""
    m = _WA.fullmatch(str(name or ""))
    if not m:
        return None
    _lists()
    with _lock:
        return (_cache.get("wa") or {}).get(m.group(1)) or None


def _team_chats(team: str) -> Set[str]:
    """A team's own chats: its people's direct chats with the assistant, and its Telegram chats.
    Asked only when a fact comes from a stored message; an error propagates (fails closed)."""
    tg, _ = _lists()
    with _lock:
        got = _cache["chats"].get(team)
    if got is not None:
        return got
    own = set(_team_chats_lookup(team) or []) if _team_chats_lookup is not None else set()
    own |= {f"tg:{c}" for c, v in tg.items() if v["team"] == team}
    with _lock:
        _cache["chats"][team] = own
    return own


def team_chat_keys(chat_key: Callable[[str], str]) -> Set[str]:
    """The memory keys (chat_key, graphmem.group_for) of every known team's chats: its people's direct chats
    and its Telegram chats. A grant held outside the team never opens these. Raises on a lookup error (the
    caller fails closed)."""
    out: Set[str] = set()
    for team in TEAMS:
        out |= {chat_key(c) for c in _team_chats(team)}
    return out


# --- per episode ------------------------------------------------------------------------------

def classify(name: str, msg_chat: Optional[str] = None) -> Tuple[str, Optional[str], Any]:
    """(kind, team, detail) for one episode name. kind is "msg" (detail = its chat id, or None
    when unknown), "tg" (detail = member ids), "mail", or "other". team is the team the episode
    belongs to, or None (a private chat, or owner only for ledger kinds)."""
    tg, mail = _lists()
    name = str(name or "")
    m = _MSG.fullmatch(name)
    if m:
        team = next((t for t in TEAMS if msg_chat and msg_chat in _team_chats(t)), None)
        return "msg", team, msg_chat
    m = _TG.fullmatch(name)
    if m:
        v = tg.get(m.group(1))
        return "tg", (v or {}).get("team"), set((v or {}).get("members") or [])
    m = _MAIL.fullmatch(name)
    if m:
        return "mail", mail.get(m.group(1)), None
    m = _NOTE.fullmatch(name)
    if m:
        return "note", None, m.group(1)
    m = _TEXT.fullmatch(name)
    if m:
        return "text", None, m.group(1)
    if _WA.fullmatch(name):
        chat = ledger_chat(name)
        if chat:
            team = next((t for t in TEAMS if chat in _team_chats(t)), None)
            return "msg", team, chat
    return "other", None, None


def correspondent(name: str, allowed: Set[str]) -> bool:
    """Whether a ledger episode is this reader's own correspondence (see the module's notes): a mail message
    one of their addresses is on, or a Telegram transcript of their one-to-one chat with the owner or of a
    listed group they are a member of. Anything else, unknown participants included, is False."""
    name = str(name or "")
    if _MAIL.fullmatch(name):
        mine = addrs_in(allowed)
        if not mine:
            return False
        from . import mailpeople
        people = mailpeople.of(name)
        return bool(people and mine & set(people))
    m = _TG.fullmatch(name)
    if m:
        ids = members_in(allowed)
        chat = m.group(1)
        if not ids:
            return False
        _lists()
        with _lock:
            listed = _cache.get("tgm")
        if listed is None:
            return False
        if not chat.startswith("-") and chat in ids:
            return True             # their one-to-one chat with the owner: the chat id is theirs
        return bool(ids & (listed.get(chat) or set()))
    return False


def note_readable(name: str, allowed: Set[str], chat_key: Callable[[str], str]) -> bool:
    """Whether a reader (not the owner) may read a kept Granola note: it was shared in a message they may read
    (see the module's notes). No share, an unknown share or any error: False."""
    m = _NOTE.fullmatch(str(name or ""))
    if not m or _note_shares_lookup is None or not allowed:
        return False
    from .graphmem import ALL_CHATS
    try:
        shares = list(_note_shares_lookup(m.group(1)) or [])
    except Exception:  # noqa: BLE001 - fails closed
        return False
    for sh in shares:
        chat, via, mid = str(sh.get("chat") or ""), str(sh.get("via") or ""), str(sh.get("message_id") or "")
        if not chat or not mid.isdigit():
            continue
        if via == "bot":
            base = chat_key(chat) in allowed or ALL_CHATS in allowed
            ok = fact_allowed({"episodes": [f"msg-{mid}"]}, {int(mid): chat}, allowed, chat_key, base)
        elif via == "account" and re.fullmatch(r"-?\d+", chat):
            ok = fact_allowed({"episodes": [f"tgacct-{chat}-{mid}-{mid}"]}, {}, allowed, chat_key, False)
        else:
            ok = False
        if ok:
            return True
    return False


def text_id(name: Any) -> Optional[int]:
    """The kept text a `text-<id>` episode name is, or None."""
    m = _TEXT.fullmatch(str(name or ""))
    return int(m.group(1)) if m else None


def text_readable(name: Any, allowed: Any) -> bool:
    """THE rule for a text the owner asked to keep word for word (gate/savedtexts.py), episode `text-<id>`, and for
    every fact learned from it. Every reader of one goes through here: the episode list and read (episodes.allowed),
    the facts (graphmem.readable_by, through fact_allowed), the per-turn block and the tools (both through episodes),
    the secret hold (secretreaders) and the console's View as (brainreaders).

      allowed None      the owner: every kept text, retired ones included;
      anyone else       only a live text shared with a role they hold now (ROLE_KEY in their memory groups: in a
                        direct chat every role they hold, by hand or through a bound group chat; in a group chat the
                        roles that chat is bound to; graphmem.groups_for_grants and graphmem.chat_role_keys). No
                        other key opens one: memory:all, memory:groups, memory:chat:..., memory:topic:... and a
                        team grant do not;
      any error         nobody (fails closed).

    A reader it admits reads the text whole."""
    if allowed is None:
        return True
    tid = text_id(name)
    if tid is None or _text_shares_lookup is None:
        return False
    try:
        roles = roles_in(allowed)
        if not roles:
            return False
        shared = {norm(r) for r in (_text_shares_lookup(tid) or [])}
    except Exception:  # noqa: BLE001 - fails closed
        return False
    return bool(roles & shared)


def _member_of(chat: str, members: Set[str]) -> bool:
    """A Telegram group the reader is a member of, on the team's list (its own bot chat)."""
    tg, _ = _lists()
    v = tg.get(chat[3:]) if str(chat).startswith("tg:") else None
    return bool(v and members & set(v.get("members") or ()))


def team_label(team: Optional[str]) -> str:
    return key(team) if team else "owner"


def _episodes(fact: Dict[str, Any], msg_chats: Dict[int, str], origins: Optional[Iterable[Any]]) -> List[Tuple[str, str, Optional[str], Any]]:
    """(name, kind, team, detail) per episode of a fact. With `origins` (gate/memorigin.py: the fact's chat-message
    items, each with the chat confirmed from the item itself, or none) those items stand for its msg-<n> names: an
    unconfirmed one has no chat, and a team's chat its own record names makes it that team's (it only narrows)."""
    names = [str(n) for n in fact.get("episodes") or []]
    if origins is None:
        out = []
        for n in names:
            m = _MSG.fullmatch(n)
            chat = msg_chats.get(int(m.group(1))) if m else None
            out.append((n,) + classify(n, chat))
        return out
    out = [(n,) + classify(n) for n in names if not _MSG.fullmatch(n)]
    for o in origins:
        kind, team, detail = classify(o.name, o.chat or None)
        if not o.chat and o.hint:
            team = classify(o.name, o.hint)[1]
        out.append((o.name, kind, team, detail))
    return out


def fact_allowed(fact: Dict[str, Any], msg_chats: Dict[int, str], allowed: Set[str],
                 chat_key: Callable[[str], str], base_ok: bool, origins: Optional[Iterable[Any]] = None) -> bool:
    """The team rule for one fact, given the provenance answer (base_ok) for non-team readers. A fact's chat-message
    items are read from `origins` when given (graphmem.readable_by: never from a row number), else from msg_chats (a
    stored row read as itself: its own chat)."""
    eps = _episodes(fact, msg_chats, origins)
    if not eps:
        return False
    teams = teams_in(allowed)
    members = members_in(allowed)
    if teams:
        for n, kind, team, detail in eps:
            if kind in ("tg", "mail") and correspondent(n, allowed):
                continue                # their own correspondence, whosever mailbox or chat it is
            if kind == "note" and note_readable(n, allowed, chat_key):
                continue                # a call shared in a chat they may read
            if kind == "text" and text_readable(n, allowed):
                continue                # a kept text shared with a role they hold
            if kind == "msg" and not team and detail and bound_key(chat_key(detail)) in allowed:
                continue                # a bound chat they are in now: its own messages
            if team not in teams:
                return False
            if kind == "msg" and not (detail and (chat_key(detail) in allowed or _member_of(detail, members))):
                return False
            if kind == "tg" and not (members & set(detail or ())):
                return False
            if kind not in ("msg", "tg", "mail"):
                return False
        return True
    if any(kind != "msg" for _, kind, _, _ in eps):
        # Learned from a ledger episode: every one of its episodes must be this reader's to read, so a fact blended
        # from their own message and an unrelated one stays hidden.
        from .graphmem import ALL_CHATS
        for n, kind, team, detail in eps:
            if kind == "msg":
                if not (detail and (chat_key(detail) in allowed or (ALL_CHATS in allowed and not team))):
                    return False
            elif not ((kind in ("tg", "mail") and correspondent(n, allowed))
                      or (kind == "note" and note_readable(n, allowed, chat_key))
                      or (kind == "text" and text_readable(n, allowed))):
                return False        # ledger and other episodes: owner only, unless their own correspondence, a shared
                                    # call or a kept text shared with their role
        return True
    if not base_ok:
        return False
    for _, kind, team, detail in eps:
        if team and not (detail and chat_key(detail) in allowed):
            return False            # a team's chat this reader may not read
    return True
