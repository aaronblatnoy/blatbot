"""Access labels on long-term memory, and team isolation.

The owner's rule (2026-12-10): chats and a team's mail are written to the brain, reading it is gated by
role, a team's people read only that team's episodes and nobody outside the team reads them, and the
team is held through a role.

Every episode in the graph has an access label, decided from its name (the only thing a fact
carries back about where it came from) and written into its source description when it is stored:

  msg-<message id>          chat:<chat id>. The provenance rule in graphmem.readable_by: readable
                            by whoever may read that chat. When the chat is one of a team's chats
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
CACHE_S = 60.0

_MSG = re.compile(r"msg-(\d{1,11})")
_TG = re.compile(r"tgacct-(-?\d+)-\d+-\d+")
_MAIL = re.compile(r"gmail-([0-9a-f]{16})-.+")
_WA = re.compile(r"wa-([0-9a-f]{12})-\d+-\d+")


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


def teams_in(groups: Any) -> Set[str]:
    return {g[len(TEAM_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(TEAM_KEY) and known(g[len(TEAM_KEY):])}


def members_in(groups: Any) -> Set[str]:
    return {g[len(MEMBER_KEY):] for g in (str(x or "") for x in groups or []) if g.startswith(MEMBER_KEY)}


def label_text(label: str) -> str:
    """The access label as stored in an episode's source description."""
    return f"access {label}"


# --- the team lists ---------------------------------------------------------------------------

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": -1e9, "tg": {}, "mail": {}, "chats": {}, "wa": {}}
_team_chats_lookup: Optional[Callable[[str], Iterable[str]]] = None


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
    tg, mail, wa = _load_tg(), _load_mail(), _load_wa()
    with _lock:
        _cache.update(at=now, tg=tg, mail=mail, chats={}, wa=wa)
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
    if _WA.fullmatch(name):
        chat = ledger_chat(name)
        if chat:
            team = next((t for t in TEAMS if chat in _team_chats(t)), None)
            return "msg", team, chat
    return "other", None, None


def _member_of(chat: str, members: Set[str]) -> bool:
    """A Telegram group the reader is a member of, on the team's list (its own bot chat)."""
    tg, _ = _lists()
    v = tg.get(chat[3:]) if str(chat).startswith("tg:") else None
    return bool(v and members & set(v.get("members") or ()))


def team_label(team: Optional[str]) -> str:
    return key(team) if team else "owner"


def fact_allowed(fact: Dict[str, Any], msg_chats: Dict[int, str], allowed: Set[str],
                 chat_key: Callable[[str], str], base_ok: bool) -> bool:
    """The team rule for one fact, given the provenance answer (base_ok) for non-team readers."""
    names = [str(n) for n in fact.get("episodes") or []]
    if not names:
        return False
    teams = teams_in(allowed)
    members = members_in(allowed)
    if not teams and not base_ok:
        return False
    eps = []
    for n in names:
        m = _MSG.fullmatch(n)
        chat = msg_chats.get(int(m.group(1))) if m else None
        eps.append(classify(n, chat))
    if teams:
        for kind, team, detail in eps:
            if team not in teams:
                return False
            if kind == "msg" and not (detail and (chat_key(detail) in allowed or _member_of(detail, members))):
                return False
            if kind == "tg" and not (members & set(detail or ())):
                return False
            if kind not in ("msg", "tg", "mail"):
                return False
        return True
    if not base_ok:
        return False
    for kind, team, detail in eps:
        if kind != "msg":
            return False            # ledger and other episodes: owner only
        if team and not (detail and chat_key(detail) in allowed):
            return False            # a team's chat this reader may not read
    return True
