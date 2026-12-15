"""Which of the owner's workstreams one request of his belongs to, and the scopes it starts with.

The owner (2026-12-15): his work is siloed by workstream. A request about a work contact starts with the
work mailbox, never the club's, the school's or every mailbox he has. Since reads are granted inside a run
without asking him (gate/permhook.py, manager.handle_access_ask), there is no reason to start wide: a run
that needs another system reads it then, with no card.

Which workstreams, and what each holds: the owner's own workstreams as the to-do log defines them
(gate/todos.py, private/todos.yaml: each gathers task workstreams under `from`, with its words and aliases),
when their entries list what they hold; otherwise the workstream rules' own streams (gate/workstreams.py, the
private rules file). Either way an entry may list the scope tree's `systems` and single `scopes` that are its
own, and a `description`. A scope no workstream lists is shared (the web, memory, stored files, the
assistant's own tools). With no workstream holding anything, nothing here changes a request.

Which workstream (`decide`), first answer wins:

* his own words in this message name one or more (the streams' words): those, all of them;
* the group chat it was said in belongs to one;
* his earlier words in the same short conversation name one;
* the people the conversation names: their role, the mailboxes their address writes through, and what the
  long-term memory knows of them (the teams and chats its facts were learned in, the mailbox a mail fact
  came from, the streams its words name); the task it continues, when that task sits in a stream;
* the scope judgment's own reading of which stream the message is about (one yes/no per stream, asked in
  the same call as the scope tree);
* the stream of the likeliest system the scope tree saw.

What it starts with (`narrow`): the scope tree's systems, limited to that stream's and the shared ones.
A shared system needs the tree's ordinary bar (not the owner's lower one), since a read it turns out to
need is granted in the run. A read ask starts with reads only; a write is added only when his message asks
for something to be done, and only inside the stream. Blatbot's own settings come only when his words are
about them. A system he names ("check my school email too", gate/ownernamed.py) is added after all this.

Nothing here touches anyone else's request: theirs still start from their roles, as before.
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

CONVERSATION_S = 30 * 60          # his earlier words count as the same conversation within this
PEOPLE_LIMIT = 4                  # people matched by name in one conversation
FACT_LIMIT = 12
STRONG_VOTE = 0.6                 # a person, or most of what memory knows, points at the stream


def enabled() -> bool:
    """WORKSTREAM_SCOPES (environment, on by default): start the owner's requests inside one workstream."""
    return str(os.getenv("WORKSTREAM_SCOPES", "1")).strip().lower() not in ("0", "false", "no", "off")


def _rules() -> Dict[str, Any]:
    """The workstreams a request is siloed by. The owner's own workstreams, as the to-do log defines them
    (gate/todos.py, private/todos.yaml), when they list what they hold; else the workstream rules' own."""
    from . import workstreams
    base = workstreams.load_rules()
    try:
        return _from_todos(base) or base
    except Exception as exc:  # noqa: BLE001 - an unreadable to-do file leaves the rules' own streams
        logger.warning("[workscope] to-do workstreams unreadable: %s", exc)
        return base


def _from_todos(base: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The to-do log's workstreams in the shape of the workstream rules: each with its own words and aliases,
    plus the words, chats and titles of the task workstreams it gathers (`from`), and what it holds
    (`systems:`, `scopes:` and `description:` on its entry). None when no entry lists anything it holds."""
    from inkbox_claude.instance import private
    from . import todos
    raw = {_low(r.get("name")): r for r in (private("todos", "workstreams", []) or []) if isinstance(r, dict)}
    if not any(r.get("systems") or r.get("scopes") for r in raw.values()):
        return None
    streams: List[Dict[str, Any]] = []
    for t in todos.config()["streams"]:
        r = raw.get(_low(t["name"])) or {}
        gathered = [s for s in base.get("streams") or [] if _low(s["name"]) in t["from"]]
        aliases = [re.compile(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])") for a in sorted(t["aliases"])]
        streams.append({
            "name": t["name"],
            "words": list(t["words"]) + aliases + [p for s in gathered for p in s.get("words") or []],
            "chats": set().union(*[s.get("chats") or set() for s in gathered]) if gathered else set(),
            "titles": set().union(*[s.get("titles") or set() for s in gathered]) if gathered else set(),
            "systems": [str(x).strip() for x in (r.get("systems") or []) if str(x).strip()],
            "scopes": [str(x).strip() for x in (r.get("scopes") or []) if str(x).strip()],
            "description": " ".join(str(r.get("description") or "").split()),
            "said": ([str(w) for w in (r.get("words") or [])] + [w for s in gathered for w in s.get("said") or []])[:30],
            "from": set(t["from"]),
        })
    return {**base, "streams": streams}


def system_scopes(sysname: str) -> List[str]:
    from .scopes import SCOPE_TREE_ALWAYS, SCOPE_TREE_LEAVES
    out = list(SCOPE_TREE_ALWAYS.get(sysname, []))
    for _, (_, grants) in SCOPE_TREE_LEAVES.get(sysname, {}).items():
        out += list(grants)  # type: ignore[arg-type]
    return list(dict.fromkeys(out))


def silos(rules: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    """Each stream that holds anything: its name -> the scopes it holds (registry scopes only). A scope two
    streams both list belongs to the first."""
    from .scopes import SCOPES
    rules = rules if rules is not None else _rules()
    out: Dict[str, List[str]] = {}
    taken: set = set()
    for s in rules.get("streams") or []:
        held: List[str] = []
        for sysname in s.get("systems") or []:
            held += system_scopes(sysname)
        held += list(s.get("scopes") or [])
        held = [x for x in dict.fromkeys(held) if x in SCOPES and x not in taken]
        if held:
            out[s["name"]] = held
            taken |= set(held)
    return out


def holders(silo: Dict[str, List[str]]) -> Dict[str, str]:
    return {sc: name for name, scs in silo.items() for sc in scs}


def active(rules: Optional[Dict[str, Any]] = None) -> bool:
    try:
        return enabled() and bool(silos(rules))
    except Exception as exc:  # noqa: BLE001 - unreadable rules: nothing is narrowed
        logger.warning("[workscope] rules unreadable: %s", exc)
        return False


# -- signals ---------------------------------------------------------------------------------------------

def _low(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def streams_in(text: Any, rules: Dict[str, Any], names: Iterable[str]) -> List[str]:
    """Every stream in `names` whose words (or exact titles) the text carries, in the rules' order."""
    from .workstreams import _words_of
    wanted = set(names)
    words = _words_of(str(text or ""))
    low = _low(text)
    out: List[str] = []
    if not words:
        return out
    for s in rules.get("streams") or []:
        if s["name"] not in wanted or s["name"] in out:
            continue
        if low in s.get("titles", set()) or any(p.search(words) for p in s.get("words") or []):
            out.append(s["name"])
    return out


def _named(name: Any, rules: Dict[str, Any], names: Iterable[str]) -> List[str]:
    """Streams a name refers to (a team, a role): the stream of that name, else the streams its words name."""
    low = _low(name)
    if not low:
        return []
    for n in names:
        if _low(n) == low:
            return [n]
    return streams_in(low, rules, names)


def stream_of_chat(label: str, rules: Dict[str, Any], names: Iterable[str]) -> str:
    from .workstreams import by_chat
    hit = by_chat(label, rules)
    return hit if hit in set(names) else ""


def earlier_words(prior: Iterable[Dict[str, Any]], now: Optional[float] = None, limit: int = 3) -> List[str]:
    """His own messages just before this one in the same conversation, newest last."""
    now = time.time() if now is None else now
    out: List[str] = []
    for m in reversed(list(prior or [])):
        if str(m.get("kind") or "") != "inbound":
            continue
        try:
            at = float(m.get("created_at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        if at and now - at > CONVERSATION_S:
            break
        text = str(m.get("text") or "").strip()
        if text and not text.startswith("---"):
            out.append(text)
        if len(out) >= limit:
            break
    return list(reversed(out))


def person_query(body: str, prior: Iterable[Dict[str, Any]], now: Optional[float] = None) -> str:
    """What the long-term memory is asked, to learn who the conversation is about: his earlier words in this
    conversation and this message."""
    parts = earlier_words(prior, now) + [str(body or "")]
    return " ".join(" ".join(parts).split())[:600]


_NOT_NAMES = {
    "will", "may", "mark", "bill", "art", "grace", "hope", "joy", "june", "april", "rose", "faith", "chase",
    "max", "rob", "pat", "sue", "jack", "frank", "ray", "dean", "guy", "drew", "gene", "sky", "summer",
    "august", "page", "earl", "lane", "the", "and", "you", "his", "her", "him", "say", "can", "see", "new",
    "read", "draft", "reply", "email", "mail", "team", "work", "school", "club", "home", "today", "help",
}


def _mailbox_streams(silo: Dict[str, List[str]]) -> Dict[str, Tuple[str, str]]:
    """Each ledger mailbox (gate/../mailledger.py) whose connection a stream holds: account key ->
    (stream, account address)."""
    from .scopes import SCOPES
    servers: Dict[str, str] = {}
    for name, scs in silo.items():
        for sc in scs:
            for tool in (SCOPES.get(sc) or {}).get("tools") or []:  # type: ignore[union-attr]
                parts = str(tool).split("__")
                if len(parts) >= 3 and parts[0] == "mcp":
                    servers.setdefault(parts[1], name)
    out: Dict[str, Tuple[str, str]] = {}
    try:
        from .. import mailledger
        for box in mailledger.mailboxes():
            stream = servers.get(str(box.get("server") or ""))
            if stream:
                out[mailledger.account_key(box["server"], box["account"])] = (stream, str(box["account"]).lower())
    except Exception as exc:  # noqa: BLE001 - no mail ledger: mail says nothing here
        logger.debug("[workscope] mailboxes unreadable: %s", exc)
    return out


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""


def people_votes(store: Any, text: str, rules: Dict[str, Any], silo: Dict[str, List[str]],
                 boxes: Dict[str, Tuple[str, str]]) -> Dict[str, float]:
    """The people the words name, from the people records: each matched person's role, and the mailboxes
    their addresses share a domain with or appear on (gate/mailpeople.py)."""
    words = set(re.findall(r"[a-z]+", _low(text)))
    if not words or store is None:
        return {}
    names = list(silo)
    try:
        with store._lock:
            rows = [dict(r) for r in store._db.execute(
                "SELECT id, display, role FROM persons WHERE merged_into IS NULL").fetchall()]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[workscope] people unreadable: %s", exc)
        return {}
    low_text = _low(text)
    hits: List[Dict[str, Any]] = []
    for r in rows:
        display = _low(r.get("display"))
        tokens = [t for t in re.findall(r"[a-z]+", display) if len(t) >= 3 and t not in _NOT_NAMES]
        if not tokens:
            continue
        full = bool(display) and len(display.split()) > 1 and re.search(r"(?<![a-z])" + re.escape(display) + r"(?![a-z])", low_text)
        if full or tokens[0] in words:
            hits.append({**r, "_full": bool(full)})
    if not hits:
        return {}
    if any(h["_full"] for h in hits):
        hits = [h for h in hits if h["_full"]]
    hits = hits[:PEOPLE_LIMIT]
    domains = {_domain(acct): stream for stream, acct in boxes.values() if _domain(acct)}
    addr_streams: Dict[str, set] = {}
    try:
        from . import mailpeople
        for episode, addrs in mailpeople._rows().items():
            m = re.match(r"gmail-([0-9a-f]{16})-", str(episode))
            box = boxes.get(m.group(1)) if m else None
            if box:
                for a in addrs:
                    addr_streams.setdefault(a, set()).add(box[0])
    except Exception as exc:  # noqa: BLE001 - no mail participants: mail says nothing here
        logger.debug("[workscope] mail participants unreadable: %s", exc)
    votes: Dict[str, float] = {}
    share = 1.0 / len(hits)
    for h in hits:
        got: List[str] = []
        try:
            from .accesscmd import role_names
            for role in role_names(h.get("role") or ""):
                got += _named(role, rules, names)
        except Exception:  # noqa: BLE001
            pass
        try:
            person = store.get_person(h["id"]) or {}
        except Exception:  # noqa: BLE001
            person = {}
        for c in person.get("contacts") or []:
            value = str(c.get("value") or "").lower()
            if "@" not in value:
                continue
            if _domain(value) in domains:
                got.append(domains[_domain(value)])
            got += sorted(addr_streams.get(value, ()))
        got = [g for g in dict.fromkeys(got) if g in silo]
        for g in got:
            votes[g] = votes.get(g, 0.0) + share / len(got)
    return votes


def names_in(conversation: str, facts: Iterable[Dict[str, Any]]) -> set:
    """The words of the conversation that are names: ones the facts write with a capital letter inside a
    sentence ("david" -> "Read emails from David ..."). Never the owner's or the assistant's own name."""
    from inkbox_claude.instance import ASSISTANT, OWNER_NAME
    own = set(re.findall(r"[a-z]+", _low(f"{OWNER_NAME} {ASSISTANT}")))
    said = {t for t in re.findall(r"[a-z]+", _low(conversation)) if len(t) >= 3 and t not in own}
    found: set = set()
    for f in facts or []:
        for m in re.finditer(r"(?<=[a-z0-9,;:'\)] )([A-Z][a-z]+)", str(f.get("fact") or "")):
            if m.group(1).lower() in said:
                found.add(m.group(1).lower())
    return found


def fact_votes(facts: Iterable[Dict[str, Any]], rules: Dict[str, Any], silo: Dict[str, List[str]],
               boxes: Dict[str, Tuple[str, str]], label_chat: Any = None, conversation: str = "") -> Dict[str, float]:
    """What the long-term memory knows of the people and things the conversation names: for each fact, the
    team its mail or ledger episodes belong to, the chats it was learned in, the mailbox a mail fact came
    from, and the streams its own words name. Better-ranked facts count more. When the conversation names
    someone the facts know, only the facts about them count: a fact that merely shares "draft" or "email"
    with the message says nothing about who it is about."""
    from . import graphmem
    names = list(silo)
    votes: Dict[str, float] = {}
    facts = list(facts or [])[:FACT_LIMIT]
    named = names_in(conversation, facts) if conversation else set()
    if named:
        facts = [f for f in facts if any(re.search(r"\b" + re.escape(n) + r"\b", _low(f.get("fact")))
                                         for n in named)]
    total = sum(1.0 / (rank + 1) for rank in range(len(facts))) or 1.0
    for rank, f in enumerate(facts):
        weight = (1.0 / (rank + 1)) / total      # all the facts together weigh as much as one person
        got: List[str] = []
        for ep in f.get("episodes") or []:
            m = re.match(r"gmail-([0-9a-f]{16})-", str(ep))
            if m and m.group(1) in boxes:
                got.append(boxes[m.group(1)][0])
        try:
            label = graphmem.fact_label(f)
        except Exception:  # noqa: BLE001
            label = {}
        for team in label.get("teams") or []:
            got += _named(team, rules, names)
        if label_chat is not None:
            for chat in label.get("chats") or []:
                try:
                    hit = stream_of_chat(label_chat(str(chat)), rules, names)
                except Exception:  # noqa: BLE001
                    hit = ""
                if hit:
                    got.append(hit)
        got += streams_in(f.get("fact") or "", rules, names)
        got = list(dict.fromkeys(got))
        for g in got:
            votes[g] = votes.get(g, 0.0) + weight / len(got)
    return votes


def task_stream(store: Any, task_id: Any, silo: Dict[str, List[str]],
                rules: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """(stream, how it was set) of the task this request continues, when that task sits in a stream (or in a
    task workstream a stream gathers)."""
    if not task_id or store is None:
        return "", ""
    try:
        from . import workstreams
        ws_id, by = workstreams.task_workstream(store, int(task_id))
        ws = workstreams.by_id(store, ws_id) if ws_id is not None else None
    except Exception:  # noqa: BLE001
        return "", ""
    name = str((ws or {}).get("name") or "")
    if name in silo:
        return name, by
    for s in (rules or {}).get("streams") or []:
        if s["name"] in silo and _low(name) in (s.get("from") or set()):
            return s["name"], by
    return "", ""


@dataclass
class Choice:
    streams: List[str] = field(default_factory=list)
    how: str = ""                  # words, chat, conversation, people, task, model, tree
    votes: Dict[str, float] = field(default_factory=dict)

    @property
    def known(self) -> bool:
        return bool(self.streams)


def decide(*, said: str, prior: Iterable[Dict[str, Any]] = (), chat_label: str = "", in_group: bool = False,
           store: Any = None, task_id: Any = None, facts: Iterable[Dict[str, Any]] = (),
           label_chat: Any = None, rules: Optional[Dict[str, Any]] = None,
           now: Optional[float] = None) -> Choice:
    """The stream a request belongs to, from everything but a model. Choice.known is False when nothing
    here says; the scope judgment then reads the message itself (`from_answers`)."""
    rules = rules if rules is not None else _rules()
    silo = silos(rules)
    names = list(silo)
    if not names:
        return Choice()
    said_streams = streams_in(said, rules, names)
    chat_stream = stream_of_chat(chat_label, rules, names) if (in_group and chat_label) else ""
    earlier = earlier_words(prior, now)
    votes: Dict[str, float] = {}
    boxes = _mailbox_streams(silo)
    conversation = " ".join(earlier + [str(said or "")])
    for source in (people_votes(store, conversation, rules, silo, boxes),
                   fact_votes(facts, rules, silo, boxes, label_chat, conversation)):
        for k, v in source.items():
            votes[k] = votes.get(k, 0.0) + v
    stream, by = task_stream(store, task_id, silo, rules)
    if stream:
        votes[stream] = votes.get(stream, 0.0) + (1.0 if by in ("owner", "rule") else 0.5)
    top = max(votes.items(), key=lambda kv: kv[1]) if votes else ("", 0.0)
    if said_streams:
        # His words name these. The one the people and things he talks about belong to comes too, when it
        # is plainly that ("read Dana's email and check my school email too").
        extra = [top[0]] if top[0] and top[0] not in said_streams and top[1] >= STRONG_VOTE else []
        return Choice(said_streams + extra, "words", votes)
    if chat_stream:
        return Choice([chat_stream], "chat", votes)
    for text in reversed(earlier):
        hit = streams_in(text, rules, names)
        if hit:
            return Choice(hit[:1], "conversation", votes)
    if top[0]:
        return Choice([top[0]], "people", votes)
    return Choice(votes=votes)


def stream_questions(rules: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """For the scope judgment: each stream that holds something, in words the model can judge by."""
    rules = rules if rules is not None else _rules()
    silo = silos(rules)
    out: Dict[str, str] = {}
    for s in rules.get("streams") or []:
        if s["name"] not in silo:
            continue
        said = ", ".join(s.get("said") or [])
        desc = s.get("description") or f"the owner's line of work called {s['name']}"
        out[s["name"]] = desc + (f" (marked by words like: {said})" if said else "")
    return out


def from_answers(stream_p: Dict[str, float], systems_p: Dict[str, float], silo: Dict[str, List[str]]) -> str:
    """The likeliest stream by the scope judgment's own reading: its yes for the stream itself, plus its
    yes for the likeliest system that stream holds. "" when it saw none."""
    hold = holders(silo)
    score: Dict[str, float] = {k: float(v) for k, v in (stream_p or {}).items() if k in silo and v > 0}
    best_sys: Dict[str, float] = {}
    for sysname, p in (systems_p or {}).items():
        owners = {hold.get(sc) for sc in system_scopes(sysname)} - {None}
        if len(owners) == 1:
            name = next(iter(owners))
            best_sys[name] = max(best_sys.get(name, 0.0), float(p))
    for name, p in best_sys.items():
        if p > 0:
            score[name] = score.get(name, 0.0) + p
    if not score:
        return ""
    return max(score.items(), key=lambda kv: kv[1])[0]


def context_line(streams: List[str], rules: Optional[Dict[str, Any]] = None) -> str:
    """One sentence for the scope judgment's state: which line of work this is and where its things live."""
    from .scopes import SCOPE_SYSTEM, SCOPE_TREE_SYSTEMS
    rules = rules if rules is not None else _rules()
    silo = silos(rules)
    systems: List[str] = []
    for name in streams:
        for sc in silo.get(name, []):
            sysname = SCOPE_SYSTEM.get(sc)
            if sysname and sysname not in systems:
                systems.append(sysname)
    where = "; ".join(SCOPE_TREE_SYSTEMS.get(s, s) for s in systems[:8])
    return (f"This request belongs to the owner's {' and '.join(streams)} work. Its mail, files, calendar and "
            f"records are in: {where}. Other lines of work's systems are not part of it.")


# -- the starting scopes ---------------------------------------------------------------------------------

_ADMIN_EXTRA = re.compile(r"\b(?:members?|people|person'?s|schedules?|pause|resume|assistant)\b", re.I)


def about_admin(text: str) -> bool:
    """His words are about the assistant's own settings, roles, people or access, or name the assistant."""
    from inkbox_claude.instance import ASSISTANT
    from .adminphrase import _ADMIN_WORD
    t = str(text or "")
    named = bool(ASSISTANT) and re.search(r"\b" + re.escape(str(ASSISTANT)) + r"\b", t, re.I)
    return bool(_ADMIN_WORD.search(t) or _ADMIN_EXTRA.search(t) or named)


def is_write(scope: str) -> bool:
    from .scopes import READ_SCOPES, DEFAULT_SCOPES
    from .ledgerfiles import SCOPE as STORED_FILES
    return scope not in READ_SCOPES and scope not in DEFAULT_SCOPES and scope != STORED_FILES


@dataclass
class Plan:
    """What an owner's request starts with, kept on the session so a follow-up's inherited scopes pass the
    same rule (decidegraph.inherit_scopes)."""
    streams: List[str] = field(default_factory=list)
    how: str = ""
    writes: Optional[bool] = None        # None: unknown, writes are not stripped
    others: set = field(default_factory=set)   # scopes other streams hold
    held: set = field(default_factory=set)     # scopes its own streams hold

    def keeps(self, scope: str) -> bool:
        if scope in self.others:
            return False
        if self.writes is False and is_write(scope):
            return False
        return True


def plan_for(streams: List[str], how: str, writes: Optional[bool], rules: Optional[Dict[str, Any]] = None) -> Plan:
    silo = silos(rules)
    others = {sc for name, scs in silo.items() if name not in streams for sc in scs}
    held = {sc for name in streams for sc in silo.get(name, [])}
    return Plan(list(streams), how, writes, others, held)


def narrow(answers: Dict[str, float], offered: Iterable[str], plan: Plan, *, assemble: Any,
           unrestricted: Iterable[str] = ()) -> List[str]:
    """The scope tree's answers, assembled again inside the plan's streams. The stream's own systems keep the
    owner's lower bar; a shared system needs the ordinary one; another stream's system is never a
    candidate. Nothing of the stream cleared any bar while another stream's did: the stream's likeliest
    system starts, reads only."""
    from .taskpick import SCOPE_MIN_YES, SCOPE_SECONDARY_MIN
    offered = list(offered)
    own: set = set()
    candidates: List[str] = []
    for sysname in offered:
        scs = system_scopes(sysname)
        if scs and all(sc in plan.others for sc in scs):
            continue
        candidates.append(sysname)
        if any(sc in plan.held for sc in scs):
            own.add(sysname)
    floors = {s: (SCOPE_SECONDARY_MIN if s in own else SCOPE_MIN_YES) for s in candidates}
    scopes, _probs, _chosen = assemble(answers, offered, generous=True, candidates=set(candidates), floors=floors)
    kept = [sc for sc in scopes if plan.keeps(sc)]
    if not any(sc in plan.held for sc in kept):
        dropped_other = any(sc in plan.others for sc in list(scopes) + list(unrestricted))
        if dropped_other and own:
            p_of = {s: float(answers.get(f"sys::{s}", 0.0)) for s in own}
            top = max(p_of.items(), key=lambda kv: kv[1])[0]
            add = [sc for sc in system_scopes(top) if not is_write(sc) and plan.keeps(sc)]
            kept += [sc for sc in add if sc not in kept]
    return kept

