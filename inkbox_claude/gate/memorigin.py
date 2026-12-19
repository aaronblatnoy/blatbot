"""Where a memory item came from: its chat, established from the item itself and confirmed, never from a row number.

Long-term memory (gate/graphmem.py) shows a fact to a reader only when an item it was learned from came from a chat
that reader may read. A chat-message item is named `msg-<row number>` after the stored message it was written from.
The store's row numbers began again from 1 when it moved to a new database, so many old items share a name with a
later, unrelated row: the row that has an item's number today says nothing about where the item was said.

So an item's chat is established from what the item itself carries, in this order:

  1. its pointer, when it keeps one (gate/mempointer.py). A message pointer names a stored row, accepted only when that
     row is the message the pointer was written for (mempointer.same_row: the digests of its chat and of the opening of
     its words; a pointer written before it carried them, its time). A finished task's pointer names its request: the
     row the item is named after must be that task's note, its own context naming the same request number and
     creation time (gate/taskresult.py). The chat is that row's.
  2. otherwise the item's own stored fields in the graph (its name, its time, its words), confirmed against the stored
     rows by the conversion's own rule (gate/memconvert.py _confirm_message: the same words after normalising, its time
     within memconvert.TIME_S, exactly one row matching; an old task note was stored whole and confirms the same way).
     The chat is that row's.

In both, the chat the item's own source description names (`access chat:<chat>`, written with it) must be that chat
when it names one. An item with no time is never confirmed by its words. A row number alone never establishes a chat.

THE RULE (fails closed). An item whose chat cannot be confirmed comes from no chat a role or another person may read:

  a fact whose only sources are such items    is shown only to the owner in his own private chats (his recall reads
                                              every fact unfiltered, graphmem.search with groups=None); never in a
                                              group chat, the owner's own turn there included, and never to another
                                              person, whatever they hold (memory:all, memory:groups, memory:chat:...,
                                              memory:topic:..., a team, a role);
  a fact with at least one confirmed source   is shown as before: the unconfirmed item counts as no chat (it never
  a reader may read                           makes a fact readable, and a rule that needs every source readable, the
                                              team rule and a ledger-blended fact, refuses it); when its own record
                                              names one of a team's chats, the fact stays hidden from anyone outside
                                              the team (that only narrows);
  the graph or the store not answering in     the items are unconfirmed (the rule above). Any other error in working
  time, or failing                            out the origins gives a non-owner reader nothing (Unresolved).

Opening (gate/episodes.py): an item is opened only through its confirmed identity, the row it is confirmed to (which may
carry another number than its name); an unconfirmed item shows what the graph holds for it, to the owner only, and
never the row that merely has its number.

Cost: per call, one graph read for the items of the facts on hand (their words only for items not already known) and
one store read for their candidate rows. Confirmed origins are kept by the item's own
id (its graph uuid, not its name) for the life of the process; an origin that could not be confirmed is kept for
MISS_S; which items a fact has, for FACT_ITEMS_S. The reads run inside the caller's time budget (recall's own).

  inkbox-claude memory origins        a read-only report (cli): how many items share a name, how many are confirmed and
                                      how, how many are not and why, by kind. It prints no words and no identifiers.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import memconvert, mempointer

logger = logging.getLogger(__name__)

ITEM = re.compile(r"msg-(\d{1,11})")       # a chat-message item (a longer number is a time: no row, owner only)
DEFAULT_TIMEOUT = 3.0                       # seconds a call without its own budget waits for the origins
GRAPH_TIMEOUT = 5.0                         # the graph read's own limit (the caller stops waiting sooner)
FACT_ITEMS_S = 30.0                         # which items a fact was learned from, kept this long
MISS_S = 600.0                              # an origin that could not be confirmed, kept this long
CACHE_LIMIT = 50000
MAX_ROWS = 5000                             # candidate rows read at most in one store read
MAX_FACTS = 200                             # facts asked of the graph in one read
NO_TIME = "it has no time"
LABEL = "; access chat:"                    # the access label every message item's source description ends with


class Unresolved(RuntimeError):
    """The origins could not be worked out at all (not a slow graph: an error). The caller gives a non-owner
    reader nothing."""


@dataclass(frozen=True)
class Origin:
    """One chat-message item a fact was learned from, and where it was said."""
    name: str                     # msg-<n>
    id: str = ""                  # the item's own id in the graph ("" when the graph named none)
    chat: Optional[str] = None    # the chat it was said in, confirmed; None when not confirmed
    row: Optional[int] = None     # the stored row it is confirmed to (may differ from its name's number)
    how: str = ""                 # "pointer" or "words" when confirmed; else why not
    hint: str = ""                # the chat its own record names, not confirmed: it only ever narrows

    @property
    def confirmed(self) -> bool:
        return bool(self.chat)


# ---- registered lookups (the store registers itself; tests pass fakes) ------------------------------------------------
_lock = threading.RLock()
_store: Any = None
_graph_fn: Optional[Callable[[List[str], List[str]], List[Dict[str, Any]]]] = None
_graph_set = False
_resolver: Optional[Callable[[List[Dict[str, Any]], Optional[float]], List[List[Origin]]]] = None
_origins: Dict[str, Origin] = {}                        # item id -> its confirmed origin (process lifetime)
_misses: Dict[str, Tuple[float, Origin]] = {}           # item id -> (when, its unconfirmed origin)
_fact_items: Dict[str, Tuple[float, List[Tuple[str, str]]]] = {}   # fact uuid -> (checked at, [(item id, name)])
_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
_last_log = 0.0


def set_store(store: Any) -> None:
    """The gateway's store, whose rows and requests an item is confirmed against (Store registers itself)."""
    global _store
    _store = store


def set_graph(fn: Optional[Callable[[List[str], List[str]], List[Dict[str, Any]]]]) -> None:
    """How the items of facts are read from the graph: fn(fact uuids, known item ids) -> rows {fact, id, name,
    content, descr, at}, content and descr None for a known item. Tests pass a fake; None puts the graph store's own
    read back (console/memgraph.py fact_items)."""
    global _graph_fn, _graph_set
    _graph_fn, _graph_set = fn, fn is not None
    clear_cache()


def set_resolver(fn: Optional[Callable[[List[Dict[str, Any]], Optional[float]], List[List[Origin]]]]) -> None:
    """Replace the whole lookup (fn(facts, timeout) -> one list of Origin per fact). Only the test suite does this;
    None is the rule above."""
    global _resolver
    _resolver = fn


def clear_cache() -> None:
    with _lock:
        _origins.clear()
        _misses.clear()
        _fact_items.clear()


def _log(what: str, exc: Any) -> None:
    global _last_log
    now = time.monotonic()
    if now - _last_log > 60:
        _last_log = now
        logger.warning("[memorigin] %s (the items stay unconfirmed): %s", what, exc)


def _graph() -> Optional[Callable[[List[str], List[str]], List[Dict[str, Any]]]]:
    if _graph_set:
        return _graph_fn
    try:
        from ..console import memgraph
        if memgraph.available():
            return lambda facts, known: memgraph.fact_items(facts, known, timeout=GRAPH_TIMEOUT)
    except Exception:  # noqa: BLE001
        pass
    return None


def _executor() -> concurrent.futures.ThreadPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="memorigin")
        return _pool


# ---- one item's origin ------------------------------------------------------------------------------------------------
def is_item(name: Any) -> bool:
    return bool(ITEM.fullmatch(str(name or "")))


def record_chat(descr: Any) -> str:
    """The chat an item's own source description names (its access label, written last), or ""."""
    text = str(descr or "").strip()
    if LABEL not in text:
        return ""
    tail = text.rpartition(LABEL)[2].strip()
    return tail if tail and "\n" not in tail and len(tail) <= 300 else ""


class _Rows(memconvert.Recorded):
    """What one batch read of the store holds, answered as memconvert.Recorded answers (so the conversion's own rule
    confirms an item, unchanged). `complete` is False when the read was cut at MAX_ROWS: then a row it lacks is not
    known to be absent."""

    def __init__(self, store: Any, rows: List[Dict[str, Any]], complete: bool = True):
        super().__init__(store)
        self._by_id = {int(r["id"]): r for r in rows}
        self._near = sorted((r for r in rows if str(r.get("kind") or "") in ("inbound", "outbound", "system")
                             and str(r.get("role") or "") != "ack"), key=lambda r: float(r.get("created_at") or 0))
        self.complete = complete

    def message(self, message_id: int) -> Optional[Dict[str, Any]]:
        return self._by_id.get(int(message_id))

    def messages_near(self, at: float, window: float = memconvert.TIME_S) -> List[Dict[str, Any]]:
        return [r for r in self._near if at - window <= float(r.get("created_at") or 0) < at + window]


def _candidate_rows(store: Any, numbers: Iterable[int], times: Iterable[float]) -> Tuple[List[Dict[str, Any]], bool]:
    """One store read: the rows with these numbers, and every row stored within memconvert.TIME_S of these times
    (bookkeeping and acks left out, as memconvert reads them). (rows, complete)."""
    from . import episodes
    nums = sorted({int(n) for n in numbers})[:MAX_ROWS]
    spans: List[List[float]] = []
    for t in sorted(float(x) for x in times):
        lo, hi = t - memconvert.TIME_S, t + memconvert.TIME_S
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])
    where, params = [], []
    if nums:
        where.append("id IN (" + ",".join("?" for _ in nums) + ")")
        params += nums
    if spans:
        where.append("(kind IN ('inbound','outbound','system') AND (role IS NULL OR role <> 'ack') AND ("
                     + " OR ".join("(created_at >= ? AND created_at < ?)" for _ in spans) + "))")
        params += [x for s in spans for x in s]
    if not where:
        return [], True
    rows = episodes._rows(store, f"SELECT {episodes._COLS} FROM messages WHERE {' OR '.join(where)} "
                                 "ORDER BY created_at, id LIMIT ?", params + [MAX_ROWS + 1])
    return rows[:MAX_ROWS], len(rows) <= MAX_ROWS


def _by_pointer(name: str, p: "mempointer.Pointer", rec: _Rows) -> Tuple[Optional[str], Optional[int], str, bool]:
    """(chat, row, how or why, definitive) for an item that keeps a pointer."""
    if p.system == "messages":
        mid = p.ids.get("message", "")
        if not mid.isdigit():
            return None, None, "its pointer names no stored row", True
        row = rec.message(int(mid))
        if not row:
            return None, None, "the row its pointer names is gone", rec.complete
        if not mempointer.same_row(p, row):
            return None, None, "the row its pointer names now holds another message", True
        return str(row.get("chat_id") or "") or None, int(row["id"]), "pointer", True
    if p.system == "requests":
        # A finished task's item is named after the note's one-line row in the chat it was kept in (gate/taskresult.py),
        # and that row's own context names the request, by its number and its creation time: both must be the pointer's.
        from . import taskresult
        rid, created = p.ids.get("request", ""), p.ids.get("created", "")
        if not rid.isdigit() or not created.isdigit():
            return None, None, "its pointer names no request", True
        row = rec.message(int(ITEM.fullmatch(name).group(1)))
        if not row:
            return None, None, "the row it is named after is gone", rec.complete
        ref = taskresult._context(row, rec.store)
        if str(ref.get("request") or "") != rid or str(ref.get("created") or "") != created:
            return None, None, "the row it is named after now holds another message", True
        return str(row.get("chat_id") or "") or None, int(row["id"]), "pointer", True
    return None, None, "its pointer names another system", True


def _by_words(name: str, content: str, at: Optional[float], rec: _Rows) -> Tuple[Optional[str], Optional[int], str, bool]:
    """(chat, row, how or why, definitive) for an item kept whole: the conversion's own rule (an old task note too: it
    was stored whole in its row)."""
    if at is None:
        return None, None, NO_TIME, True
    row, why = memconvert._confirm_message(int(ITEM.fullmatch(name).group(1)), content, at, rec)
    if row is not None:
        return str(row.get("chat_id") or "") or None, int(row["id"]), "words", True
    return None, None, why, rec.complete


def _resolve(items: List[Dict[str, Any]], store: Any) -> Dict[str, Tuple[Origin, bool]]:
    """item id -> (origin, definitive) for graph rows {id, name, content, descr, at}. A store that cannot be read
    leaves every item unconfirmed (not definitive)."""
    out: Dict[str, Tuple[Origin, bool]] = {}
    parsed = []
    numbers: List[int] = []
    times: List[float] = []
    for it in items:
        iid, name = str(it.get("id") or ""), str(it.get("name") or "")
        content = str(it.get("content") or "")
        hint = record_chat(it.get("descr"))
        at = memconvert._ts(it.get("at"))
        p = mempointer.parse(content)
        parsed.append((iid, name, content, hint, at, p))
        if p is not None:
            if p.system == "messages" and p.ids.get("message", "").isdigit():
                numbers.append(int(p.ids["message"]))
            elif p.system == "requests":
                numbers.append(int(ITEM.fullmatch(name).group(1)))
        else:
            numbers.append(int(ITEM.fullmatch(name).group(1)))
            if at is not None:
                times.append(at)
    if store is None:
        for iid, name, _c, hint, _a, _p in parsed:
            out[iid] = (Origin(name=name, id=iid, how="the store cannot be asked", hint=hint), False)
        return out
    try:
        rows, complete = _candidate_rows(store, numbers, times)
    except Exception as exc:  # noqa: BLE001 - fails closed: unconfirmed
        _log("store read failed", exc)
        for iid, name, _c, hint, _a, _p in parsed:
            out[iid] = (Origin(name=name, id=iid, how="the store did not answer", hint=hint), False)
        return out
    rec = _Rows(store, rows, complete)
    for iid, name, content, hint, at, p in parsed:
        try:
            chat, row, how, definitive = _by_pointer(name, p, rec) if p is not None else _by_words(name, content, at, rec)
        except Exception as exc:  # noqa: BLE001 - one unreadable item stays unconfirmed
            chat, row, how, definitive = None, None, f"it could not be read ({type(exc).__name__})", False
        if chat and hint and chat != hint:
            chat, row, how, definitive = None, None, "its own record names another chat", True
        out[iid] = (Origin(name=name, id=iid, chat=chat, row=row if chat else None, how=how,
                           hint="" if chat else hint), definitive)
    return out


# ---- the facts on hand ------------------------------------------------------------------------------------------------
def _valid(iid: str, now: float) -> Optional[Origin]:
    got = _origins.get(iid)
    if got is not None:
        return got
    miss = _misses.get(iid)
    if miss is not None and now - miss[0] < MISS_S:
        return miss[1]
    return None


def _names(fact: Dict[str, Any]) -> List[str]:
    return [str(n) for n in fact.get("episodes") or [] if is_item(n)]


def _fresh(uuid: str, now: float) -> bool:
    entry = _fact_items.get(uuid)
    return bool(entry) and now - entry[0] < FACT_ITEMS_S and all(_valid(i, now) for i, _ in entry[1])


def _fill(uuids: List[str]) -> None:
    """Read these facts' items from the graph and work out the origins not yet known (runs in the pool)."""
    graph = _graph()
    if graph is None:
        raise RuntimeError("the graph store cannot be asked")
    now = time.time()
    with _lock:
        known = sorted({i for u in uuids for i, _ in (_fact_items.get(u) or (0, []))[1] if _valid(i, now)})
    rows = graph(list(uuids), known) or []
    items: Dict[str, Tuple[str, str]] = {}
    new: Dict[str, Dict[str, Any]] = {}
    by_fact: Dict[str, List[Tuple[str, str]]] = {u: [] for u in uuids}
    for r in rows:
        iid, name, fact = str(r.get("id") or ""), str(r.get("name") or ""), str(r.get("fact") or "")
        if not iid or not is_item(name) or fact not in by_fact:
            continue
        if (iid, name) not in by_fact[fact]:
            by_fact[fact].append((iid, name))
        items[iid] = (iid, name)
        if r.get("content") is not None and _valid(iid, now) is None:
            new[iid] = r
    got = _resolve(list(new.values()), _store) if new else {}
    with _lock:
        if len(_origins) > CACHE_LIMIT:
            _origins.clear()
        if len(_misses) > CACHE_LIMIT or len(_fact_items) > CACHE_LIMIT:
            _misses.clear()
            _fact_items.clear()
        for iid, (origin, definitive) in got.items():
            if origin.confirmed:
                _origins[iid] = origin            # an item's chat never changes: kept for the process's life
            elif definitive:
                _misses[iid] = (now, origin)
        stamp = time.time()
        for u, its in by_fact.items():
            if all(_valid(i, stamp) for i, _ in its):
                _fact_items[u] = (stamp, its)
            else:
                _fact_items.pop(u, None)          # something was not worked out: asked again next time


def _assemble(fact: Dict[str, Any], now: float) -> List[Origin]:
    """One fact's chat-message items with their origins: the graph's items when this fact's were read in time, and an
    unconfirmed one for every item name the fact carries that they do not cover."""
    names = _names(fact)
    if not names:
        return []
    out: List[Origin] = []
    uuid = str(fact.get("uuid") or "")
    entry = _fact_items.get(uuid) if uuid else None
    if entry and now - entry[0] < FACT_ITEMS_S:
        for iid, name in entry[1]:
            out.append(_valid(iid, now) or Origin(name=name, id=iid, how="not worked out in time"))
    have = {o.name for o in out}
    for n in dict.fromkeys(names):
        if n not in have:
            out.append(Origin(name=n, how="the graph gave no item for it in time"))
    return out


def of_facts(facts: Sequence[Dict[str, Any]], timeout: Optional[float] = None) -> List[List[Origin]]:
    """For each fact, its chat-message items with their origins (see the module's note); [] for a fact with none.
    Waits at most `timeout` seconds (DEFAULT_TIMEOUT when not given); what is not worked out by then is unconfirmed.
    Raises Unresolved on any other failure (the caller gives a non-owner reader nothing)."""
    facts = list(facts or [])
    if _resolver is not None:
        try:
            got = [list(x) for x in _resolver(facts, timeout)]
        except Exception as exc:  # noqa: BLE001
            raise Unresolved(f"the origin lookup failed ({type(exc).__name__})") from None
        if len(got) != len(facts):
            raise Unresolved("the origin lookup answered for other facts")
        return got
    try:
        budget = DEFAULT_TIMEOUT if timeout is None else max(0.0, float(timeout))
        now = time.time()
        with _lock:
            pending = list(dict.fromkeys(str(f.get("uuid")) for f in facts
                                         if f.get("uuid") and _names(f) and not _fresh(str(f.get("uuid")), now)))
        for i in range(0, len(pending), MAX_FACTS):
            batch = pending[i:i + MAX_FACTS]
            left = budget - (time.time() - now)
            if left <= 0:
                _log("origin lookup", "out of time")
                break
            try:
                _executor().submit(_fill, batch).result(timeout=left)
            except concurrent.futures.TimeoutError:
                _log("origin lookup", "not in time")      # it goes on: what it works out is there next time
                break
            except Exception as exc:  # noqa: BLE001 - a graph or store that cannot be asked: unconfirmed
                _log("origin lookup", exc)
                break
        at = time.time()
        with _lock:
            return [_assemble(f, at) for f in facts]
    except Exception as exc:  # noqa: BLE001
        raise Unresolved(f"the origins could not be worked out ({type(exc).__name__})") from None


def origin_unknown(fact: Dict[str, Any], origins: Sequence[Origin]) -> bool:
    """True when every source of the fact is a chat-message item whose chat is not confirmed: then the fact is the
    owner's alone, in his own chats (the rule above)."""
    names = [str(n) for n in fact.get("episodes") or []]
    if any(not is_item(n) for n in names):
        return False
    return not any(o.confirmed for o in origins)


def item_ref(origin: Origin) -> str:
    """The handle that opens this item (gate/episodes.py get): its own graph id, never its name."""
    return f"g-{origin.id}" if origin.id else ""


# ---- opening one item by its identity (gate/episodes.py) ----------------------------------------------------------------
def of_items(rows: List[Dict[str, Any]], timeout: Optional[float] = None) -> Dict[str, Origin]:
    """item id -> origin for graph rows the caller already holds whole ({id, name, content, descr, at}): the cache,
    then the rule above for the rest, inside `timeout`. A row not worked out in time is unconfirmed."""
    rows = [r for r in rows or [] if r.get("id") and is_item(r.get("name"))]
    now = time.time()
    with _lock:
        out = {str(r["id"]): o for r in rows for o in [_valid(str(r["id"]), now)] if o is not None}
    todo = [r for r in rows if str(r["id"]) not in out]
    if todo:
        budget = DEFAULT_TIMEOUT if timeout is None else max(0.0, float(timeout))
        try:
            got = _executor().submit(_resolve, todo, _store).result(timeout=budget)
        except Exception as exc:  # noqa: BLE001 - slow or failing: unconfirmed
            _log("item lookup", exc)
            got = {}
        with _lock:
            for iid, (origin, definitive) in got.items():
                if origin.confirmed:
                    _origins[iid] = origin
                elif definitive:
                    _misses[iid] = (time.time(), origin)
        for r in todo:
            iid = str(r["id"])
            out[iid] = got[iid][0] if iid in got else Origin(name=str(r.get("name")), id=iid,
                                                              how="not worked out in time",
                                                              hint=record_chat(r.get("descr")))
    return out


# ---- the report (inkbox-claude memory origins) ----------------------------------------------------------------------
def report(graph: Any, store: Any, page: int = memconvert.PAGE) -> Dict[str, Any]:
    """Counts only: items that share a name with another item, and per kind (msg, task) how many are confirmed (and
    how) and how many are not (and why). Read-only: it sets nothing and caches nothing."""
    rows: List[Dict[str, Any]] = []
    names: Dict[str, int] = {}
    for r in memconvert.all_rows(graph, page=page):
        if not is_item(r.get("name")):
            continue
        rows.append({k: r.get(k) for k in ("id", "name", "content", "descr", "at")})
        names[str(r["name"])] = names.get(str(r["name"]), 0) + 1
    out: Dict[str, Any] = {"items": len(rows), "names": len(names),
                           "sharing_a_name": sum(n for n in names.values() if n > 1),
                           "names_shared": sum(1 for n in names.values() if n > 1), "kinds": {}}
    for i in range(0, len(rows), 200):
        batch = rows[i:i + 200]
        got = _resolve(batch, store)
        for r in batch:
            origin, _definitive = got[str(r["id"])]
            p = mempointer.parse(r.get("content"))
            kind = "task" if memconvert.kind_for(r) == "task" or (p is not None and p.system == "requests") else "msg"
            k = out["kinds"].setdefault(kind, {"items": 0, "confirmed": {}, "unconfirmed": {},
                                               "sharing_a_name": 0})
            k["items"] += 1
            if names[str(r["name"])] > 1:
                k["sharing_a_name"] += 1
            bucket = k["confirmed"] if origin.confirmed else k["unconfirmed"]
            bucket[origin.how] = bucket.get(origin.how, 0) + 1
    out["graph"] = "read"
    return out


def text_report(rep: Dict[str, Any]) -> str:
    lines = [f"chat-message items: {rep['items']} under {rep['names']} names; "
             f"{rep['sharing_a_name']} share a name with another item ({rep['names_shared']} names)"]
    lines.append(f"{'kind':<7}{'items':>8}{'confirmed':>11}{'unconf.':>9}{'share a name':>14}")
    for kind in sorted(rep["kinds"]):
        k = rep["kinds"][kind]
        lines.append(f"{kind:<7}{k['items']:>8}{sum(k['confirmed'].values()):>11}{sum(k['unconfirmed'].values()):>9}"
                     f"{k['sharing_a_name']:>14}")
        for how, n in sorted(k["confirmed"].items(), key=lambda x: (-x[1], x[0])):
            lines.append(f"{'':<7}confirmed by its {how} ({n})")
        for why, n in sorted(k["unconfirmed"].items(), key=lambda x: (-x[1], x[0])):
            lines.append(f"{'':<7}not confirmed: {why} ({n})")
    return "\n".join(lines)


def cli(args: Any) -> int:
    """inkbox-claude memory origins: the report above. Reads the graph and the store; writes nothing."""
    import os
    from .store import Store
    db = getattr(args, "db", "") or os.getenv("GATE_PG_URL") or os.getenv("GATE_DB_PATH") or ""
    store = Store(db) if db else None
    rep = report(memconvert.Graph(), store)
    print(json.dumps(rep, indent=1, sort_keys=True) if getattr(args, "json", False) else text_report(rep))
    print("read only: nothing was changed")
    return 0
