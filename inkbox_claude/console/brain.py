"""The console's Brain reads: the memory graph's episodes whole, and the files the bot keeps.

The console is the owner's (tailnet only, access.py), so every read here is the owner's view: the
same as his own run's memory reads (gate/episodes.py with groups None). What the console withholds
everywhere is withheld here too: text, names and files that may concern patient data come back as
withheld and are never served; credentials are masked (gate/cleantext.py).

  GET /console/api/memory/episodes        a page of episodes, newest first: q (words), person, chat
                                          (a chat handle), since / until (YYYY-MM-DD or seconds),
                                          cursor; or fact=<fact id> (the episodes one fact came from);
                                          or meaning=1 with q (the graph's own search)
  GET /console/api/memory/episode         one episode whole (ref), its files, what was learned from it,
                                          and the episodes just before and after it in its conversation. An
                                          episode that keeps a pointer (gate/mempointer.py) is read from its
                                          original, through the same reader and access rule as the bot's
                                          memory tool, and carries `pointer` (system, title, at, link, who,
                                          gist) and `original` ("opened", or "gone" with `original_why`, its
                                          words then being the gist); `source` is the pointer as one line
  GET /console/api/memory/brain/facets    the people and chats a search can be narrowed to
  GET /console/api/memory/files           a page of files, newest first: q, person, chat, since, until,
                                          cursor, or episode=<ref>
  GET /console/api/memory/file            one file's bytes by its handle (ref), shown in place when a
                                          browser can show it safely, else a download (download=1 forces it)
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..gate import episodes as E

FACET_ROWS = 4000


def _row(ep: Dict[str, Any], index: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """An episode as a list row: who, where, when and one line. The words stay for the opened view."""
    out = {k: ep[k] for k in ("id", "kind", "who", "where", "place", "at", "line", "withheld") if k in ep}
    if ep.get("pointer"):
        out["source"] = ep["pointer"].get("system", "")
    if ep.get("kind") == "mail" and ep.get("subject"):
        out["line"] = E.WITHHELD if ep.get("withheld") else ep["subject"]
    if index is not None and not ep.get("withheld"):
        out["files"] = len(E.files_of(ep, index)) + len(ep.get("mail_files") or [])
    return out


def _reader(store: Any, query: Dict[str, str]) -> Optional[List[str]]:
    """The reader the request names (as_kind, as_id) as their memory groups; None for the owner's own view."""
    from .brainperm import reader_groups
    try:
        return reader_groups(store, query)
    except Exception:  # noqa: BLE001 - a reader that cannot be resolved reads nothing
        return []


def episodes(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """With a reader named (as_kind, as_id), only the episodes that reader may read (episodes.allowed, through
    find, by_meaning and of_fact with the reader's groups); without one, exactly the owner's view."""
    q = str(query.get("q") or "").strip()[:200]
    limit = _int(query.get("limit"), E.PAGE, E.MAX_PAGE)
    groups = _reader(store, query)
    if groups is not None and not groups:
        return {"episodes": [], "next": ""}
    index = E._index()
    if query.get("fact"):
        found = E.of_fact(store, str(query.get("fact") or ""), groups=groups)
        return {"episodes": [_row(e, index) for e in found], "next": ""}
    if q and str(query.get("meaning") or "") in ("1", "true", "yes"):
        from ..gate import brainreads
        with brainreads.reading("recall", skip=True):   # the owner looking from the console is nobody's read
            found = E.by_meaning(store, q, groups=groups, limit=limit)
        return {"episodes": [_row(e, index) for e in found], "next": ""}
    page = E.find(store, q=q, person=str(query.get("person") or "")[:120], chat=str(query.get("chat") or "")[:120],
                  since=query.get("since"), until=query.get("until"), cursor=query.get("cursor"), limit=limit,
                  groups=groups)
    return {"episodes": [_row(e, index) for e in page["episodes"]], "next": page["next"]}


def episode(store: Any, ref: str, query: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    """One episode whole. With a reader named, None unless that reader may read it, and only the neighbours and
    learned facts that reader may read."""
    groups = _reader(store, query or {})
    if groups is not None and not groups:
        return None
    ep = E.get(store, ref, groups=groups)
    if ep is None:
        return None
    index = E._index()
    names = E.Names(store)
    out = E.public(ep)
    out.pop("_row", None)
    if ep.get("_pointer") is not None or ep.get("kind") == "item":
        out["source"] = E.source_line(ep)
    out["files"] = [E.public_file(f) for f in E.files_of(ep, index, names)]
    out["facts"] = [] if ep.get("withheld") else _fact_names(store, _readable_learned(groups, E.facts_of(ep)))
    from .brainperm import episode_access
    out.update(episode_access(store, ep))      # its access mark and who can read it (episodes.allowed)
    before, after = E.conversation(store, ep, 3, groups=groups)
    return {"episode": out, "before": [_row(e, index) for e in before], "after": [_row(e, index) for e in after]}


def _readable_learned(groups: Optional[List[str]], facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What was learned from an episode, cut to what one reader may read (brainreaders.readable, the live recall's
    filter, on each fact with all its episodes). None: all of it. Any doubt: none of it."""
    if groups is None or not facts:
        return facts
    from ..gate import brainreaders, memorigin
    try:
        # The facts as the memory service keeps them (POST /entity-edges/by-uuid, with their sources); not answered:
        # none of them.
        got, how = memorigin.read_facts([f.get("id") for f in facts])
        if how != "answered":
            return []
        ready, origins = brainreaders.prepare([dict(f, uuid=fid) for fid, f in got.items()])
        kept = {f["uuid"] for f in brainreaders.readable(groups, ready, origins)}
    except Exception:  # noqa: BLE001
        return []
    return [f for f in facts if f.get("id") in kept]


def _fact_names(store: Any, facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each fact's two nodes as the graph view names them: a phone number is the name the store knows for it, else none."""
    from .api import graph_names
    return [dict(f, nodes=graph_names(store, {"nodes": f["nodes"]})["nodes"]) if isinstance(f.get("nodes"), list) else f
            for f in facts]


def facets(store: Any) -> Dict[str, Any]:
    """Who and where, from the stored messages themselves: every chat with its name and channel, and
    every person who said something (a direct chat's person, a group's senders, the owner)."""
    names = E.Names(store)
    rows = E._rows(store, "SELECT chat_id, kind, mode, text, created_at, role FROM messages WHERE kind IN ('inbound','outbound') "
                          "ORDER BY created_at DESC LIMIT ?", [FACET_ROWS])
    chats: Dict[str, Dict[str, Any]] = {}
    people: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        r = dict(r, id=0)
        ep = E.from_message(r, names)
        if ep["withheld"]:
            continue
        key = ep["where"]["chat"]
        if key not in chats:
            chats[key] = {"key": key, "label": ep["where"]["label"], "channel": ep["where"]["channel"],
                          "group": ep["where"]["group"], "at": ep["at"]}
        who = ep["who"]
        # "Someone" (and "Someone A" in a group) is nobody's name: it would join different people in a filter.
        unnamed = who["name"] == E.UNKNOWN or who["name"].startswith(E.UNKNOWN + " ")
        if who["role"] != "bot" and who["name"] and not unnamed and who["name"] not in people:
            people[who["name"]] = {"name": who["name"], "role": who["role"], "at": ep["at"]}
    return {"chats": sorted(chats.values(), key=lambda c: -c["at"]),
            "people": sorted(people.values(), key=lambda p: (p["role"] != "owner", -p["at"]))}


def files(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """With a reader named (as_kind, as_id), only the files that reader may read (episodes.file_allowed: through
    the episode each came with); without one, exactly the owner's view."""
    groups = _reader(store, query)
    if groups is not None and not groups:
        return {"files": [], "next": ""}
    page = E.find_files(store, q=str(query.get("q") or "")[:200], person=str(query.get("person") or "")[:120],
                        chat=str(query.get("chat") or "")[:120], since=query.get("since"), until=query.get("until"),
                        cursor=query.get("cursor"), limit=_int(query.get("limit"), E.PAGE, E.MAX_PAGE),
                        episode=str(query.get("episode") or "")[:80], groups=groups)
    return {"files": [E.public_file(f) for f in page["files"]], "next": page["next"]}


def file_to_serve(ref: str, download: bool) -> Tuple[str, Dict[str, Any]]:
    """("ok", {path, mime, headers}), ("withheld", {}) or ("missing", {}). The path is the one the file
    store's own index holds for the handle; nothing the request sends is ever joined to a folder."""
    found = E.file_by_ref(str(ref or ""))
    if not found:
        return "missing", {}
    stored, ent, path = found
    row = E.file_row(stored, ent)
    if row["withheld"]:
        return "withheld", {}
    import os
    from urllib.parse import quote
    if os.path.getsize(path) > E.MAX_SERVE_BYTES:
        return "missing", {}
    mime = row["mime"]
    inline = row["inline"] and not download
    name = row["name"].replace("\r", " ").replace("\n", " ")
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name) or "file"
    disposition = f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
    headers = {"Content-Type": mime if inline else (mime if mime in E.INLINE_TYPES else "application/octet-stream"),
               "Content-Disposition": disposition, "X-Content-Type-Options": "nosniff",
               "Cache-Control": "private, max-age=3600"}
    if mime != "application/pdf":
        # A browser's own PDF viewer will not run under a locked-down policy; everything else shown in
        # place (pictures, sound, video, plain text) cannot run code, and this keeps it that way.
        headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox"
    return "ok", {"path": path, "headers": headers}


def _int(value: Any, default: int, cap: int) -> int:
    try:
        return max(1, min(cap, int(value)))
    except (TypeError, ValueError):
        return default
