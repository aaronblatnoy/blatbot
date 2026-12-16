#!/usr/bin/env python3
"""Keep in the brain what the assistant sent before gate/sentbrain.py existed. Add-only; safe to run again.

What it walks: every delivered Outbox row (the rows still hold their pictures, clips and files' paths), and the outbound lines the
Outbox never held (sent before it, or written by hand). For each it does what the live reader does for a new send
(gate/sentbrain.py): finds or writes the line, puts it in the graph if the graph does not hold it, keeps its files once, ties them to
the episode, writes what it was and who it went to, and follows each proof's reviews and words. Nothing is ever changed or removed:
an episode, a file or a line that exists is left as it is.

  --dry-run   (the default) reads the database and the graph read-only and prints what it WOULD do, by kind and by month. It opens
              no store, creates no table, writes no episode and keeps no file.
  --apply     does it. Run only after the gate that reads new sends is deployed (so what it adds and what the live reader adds
              are the same kind of record), and not while the owner is in the middle of using the bot.

Usage (on the server, from a checkout of this code; the bot's own folder is only read by --dry-run):
  python scripts/backfill_sent_episodes.py --env-file ~/blatbot/.env [--dry-run] [--since-days N] [--no-graph]
  python scripts/backfill_sent_episodes.py --env-file ~/blatbot/.env --apply

The env file is read for the few names it needs (the database, the graph); nothing else in it is read and no value is printed.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

GRAPH_WAIT_S = 900.0          # the most apply waits for the graph to take what it was handed

ENV_KEYS = ("GATE_DB_PATH", "MEMORY_GRAPH_CONTAINER", "MEMORY_GRAPH_GROUP", "MEMORY_GRAPH_URL", "MEMORY_GRAPH_USER",
            "MEMORY_GRAPH_PASSWORD", "GRAPHITI_GROUP", "GRAPHITI_URL", "GATE_INSTANCE_DIR", "FILE_STORE_DIR",
            "INKBOX_CLAUDE_HOME", "ASSISTANT_NAME", "OWNER_NAME", "FILE_STORE")


def load_env(path: str) -> None:
    """Put the few names this needs from an env file into the environment; never prints a value."""
    with open(os.path.expanduser(path), encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            key = key.strip().removeprefix("export ").strip()
            if sep and key in ENV_KEYS and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")


class Reader:
    """A read-only look at the gateway's database (sqlite or Postgres). Nothing it does can write."""

    def __init__(self, target: str):
        self.pg = target.startswith(("postgresql://", "postgres://"))
        if self.pg:
            import psycopg
            self.db = psycopg.connect(target, autocommit=True)
            self.db.execute("SET default_transaction_read_only = on")
        else:
            import sqlite3
            self.db = sqlite3.connect(f"file:{os.path.abspath(target)}?mode=ro", uri=True)

    def q(self, sql: str, params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        params = tuple(params)
        if self.pg:
            sql = sql.replace("%", "%%").replace("?", "%s") if params else sql
        cur = self.db.execute(sql, params if params else None) if self.pg else self.db.execute(sql, params)
        cols = [d[0] if not hasattr(d, "name") else d.name for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def month(ts: Any) -> str:
    return datetime.datetime.fromtimestamp(float(ts or 0), datetime.timezone.utc).strftime("%Y-%m")


def plan(outbox: List[Dict[str, Any]], messages: List[Dict[str, Any]], threads: Dict[str, Dict[str, Any]],
         graph_ids: Optional[Set[int]], *, items: Optional[Dict[str, Dict[str, Any]]] = None,
         exists: Callable[[str], bool] = os.path.exists, stealth: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None,
         ) -> Dict[str, Any]:
    """What applying would do, counted: pure over the rows it is given. `graph_ids` is the stored lines the graph holds (None when
    that could not be read: the graph column then says "unknown")."""
    from inkbox_claude.gate import graphmem, sentbrain
    items = items or {}
    used: Set[int] = set()
    out: Dict[str, Any] = {"rows": collections.Counter(), "by_month": collections.defaultdict(collections.Counter),
                           "actions": collections.defaultdict(collections.Counter), "files": collections.Counter(),
                           "steps": collections.Counter(), "stealth": collections.Counter(), "legacy": collections.Counter()}
    for row in outbox:
        meta = sentbrain.meta_of(row)
        if sentbrain.is_edit(meta) or str(row.get("last_error") or "") == "duplicate suppressed" or not str(row["text"] or "").strip():
            continue
        chat = str(row["chat_id"])
        tmeta = threads.get(chat) or {}
        owner = chat in sentbrain.OWNER_CHATS or (bool(tmeta.get("owner")) and not tmeta.get("group_title"))
        kind = sentbrain.classify(row, meta, owner_chat=owner)
        at = float(row.get("sent_at") or row.get("created_at") or 0)
        out["rows"][kind] += 1
        out["by_month"][month(at)][kind] += 1
        item = items.get(str(meta.get("proof_tick") or ""))
        priv = bool(stealth(meta, item or {})) if (stealth is not None and not owner) else False
        if priv:
            out["stealth"][kind] += 1
        lo, hi = float(row["created_at"]) - sentbrain.LINE_WINDOW_S, max(at, float(row["created_at"])) + 3600
        near = [m for m in messages if m["kind"] == "outbound" and lo <= float(m["created_at"]) <= hi]
        line = sentbrain.pick_line(near, "owner" if priv else chat, row["text"], used) if not priv else None
        asks = graphmem.is_chatter(row["text"])
        acts = out["actions"][kind]
        if line is None:
            acts["write the line and put it in the graph"] += 1
        else:
            used.add(line["id"])
            in_graph = None if graph_ids is None else (line["id"] in graph_ids)
            if line.get("role") == "ack":
                acts["line is a progress ack: left out"] += 1
            elif in_graph is True:
                acts["line is in the graph already: nothing to add"] += 1
            elif in_graph is None:
                acts["line exists; graph unknown" + (" (a card's words read as chatter: would be added)" if asks else "")] += 1
            else:
                acts["line exists, not in the graph: put it in"] += 1
        specs = sentbrain.file_specs(meta)
        for spec in specs:
            if spec.get("data"):
                out["files"]["attachment in the row: would be kept"] += 1
            elif exists(spec["path"]):
                out["files"]["would be kept (copied once, tied to its episode)"] += 1
            else:
                out["files"]["gone from disk: cannot be kept"] += 1
        if item:
            n = len(item.get("reviews") or []) + sum(1 for c in item.get("comments") or [] if str(c.get("text") or "").strip())
            if str(item.get("outbox_id") or "") == str(row["id"]):
                out["steps"]["a proof's reviews and words"] += n
    for m in messages:
        if m["kind"] != "outbound" or m["id"] in used or str(m.get("role") or "") == "ack":
            continue
        asks = graphmem.is_chatter(m["text"], m.get("role"))
        in_graph = None if graph_ids is None else (m["id"] in graph_ids)
        if in_graph is True or (in_graph is None and not asks):
            continue
        out["legacy"]["a line with no Outbox row, " + ("a card's words" if asks else "not in the graph")] += 1
        out["by_month"][month(m["created_at"])]["legacy line"] += 1
    return out


def read_all(reader: Reader, since: float) -> Dict[str, Any]:
    outbox = reader.q("SELECT id,chat_id,target,mode,kind,text,meta_json,created_at,sent_at,provider_message_id,last_error,status "
                      "FROM outbox WHERE status IN ('sent','delivered') AND mode<>'session' AND COALESCE(sent_at,created_at)>=? "
                      "ORDER BY id", (since,))
    messages = reader.q("SELECT id,chat_id,kind,mode,text,created_at,role FROM messages WHERE kind='outbound' AND created_at>=?",
                        (since - 60,))
    threads: Dict[str, Dict[str, Any]] = {}
    for t in reader.q("SELECT chat_id, meta_json FROM threads"):
        try:
            threads[str(t["chat_id"])] = json.loads(t["meta_json"] or "{}")
        except ValueError:
            threads[str(t["chat_id"])] = {}
    items: Dict[str, Dict[str, Any]] = {}
    for s in reader.q("SELECT name, value FROM settings WHERE name LIKE 'PROOF_TICK:%'"):
        try:
            items[str(s["name"]).split(":", 1)[1]] = json.loads(s["value"])
        except ValueError:
            pass
    return {"outbox": outbox, "messages": messages, "threads": threads, "items": items}


def stealth_checker(reader: Reader) -> Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]]:
    """Whether the work behind a send is a stealth workstream, read the way the gateway reads it (request -> task -> workstream, a
    proof's own sender and workstream), over the read-only connection. None when the private to-do folder is not here."""
    try:
        from inkbox_claude.gate import todos
        conf = todos.config()
        hidden = {todos._low(s["name"]) for s in conf["streams"] if s["stealth"]}
    except Exception:
        return None
    if not hidden:
        return lambda meta, item: False

    def ws_of_task(tid: Any) -> str:
        rows = reader.q("SELECT w.name AS name FROM tasks t JOIN workstreams w ON w.id=t.workstream_id WHERE t.id=?", (int(tid),))
        return str(rows[0]["name"]) if rows else ""

    def check(meta: Dict[str, Any], item: Dict[str, Any]) -> bool:
        names: List[str] = []
        try:
            for key in ("_request_id", "ask_request_id", "action_request_id"):
                if meta.get(key):
                    r = reader.q("SELECT task_id FROM requests WHERE id=?", (int(meta[key]),))
                    if r and r[0]["task_id"]:
                        names.append(ws_of_task(r[0]["task_id"]))
            frm = dict(item.get("from") or {})
            if frm.get("task_id"):
                names.append(ws_of_task(frm["task_id"]))
            if frm.get("request_id"):
                r = reader.q("SELECT task_id FROM requests WHERE id=?", (int(frm["request_id"]),))
                if r and r[0]["task_id"]:
                    names.append(ws_of_task(r[0]["task_id"]))
            if item.get("workstream"):
                names.append(str(item["workstream"]))
        except Exception:
            return True       # any doubt is stealth
        for n in names:
            if not n:
                continue
            placed, _skip = todos._from_task_ws(n, conf)
            if any(todos._low(c) in hidden for c in (placed, n) if c):
                return True
        return False
    return check


def graph_ids() -> Optional[Set[int]]:
    """The stored lines the graph holds (episodes named msg-<id>), or None when the graph cannot be read."""
    try:
        from inkbox_claude.console import memgraph
        if not memgraph.available():
            return None
        return {int(n[4:]) for n in memgraph.episode_names("msg-") if n[4:].isdigit()}
    except Exception as exc:  # noqa: BLE001
        print(f"graph not read ({type(exc).__name__}); the graph column is unknown", file=sys.stderr)
        return None


def show(result: Dict[str, Any], *, graph_read: bool) -> None:
    print("kind of thing sent (delivered Outbox rows):")
    for kind in sorted(result["rows"], key=lambda k: -result["rows"][k]):
        print(f"  {kind:8} {result['rows'][kind]:5}")
    print("what applying would do:")
    for kind in sorted(result["actions"]):
        for what, n in sorted(result["actions"][kind].items(), key=lambda kv: -kv[1]):
            print(f"  {kind:8} {n:5}  {what}")
    print("files:")
    for what, n in sorted(result["files"].items()):
        print(f"  {n:5}  {what}")
    print("steps after a proof:", dict(result["steps"]) or "none")
    print("kept private to him (stealth work to another chat):", dict(result["stealth"]) or "none")
    print("lines with no Outbox row:", dict(result["legacy"]) or "none")
    print("by month:")
    for mon in sorted(result["by_month"]):
        print(f"  {mon}  " + ", ".join(f"{k} {v}" for k, v in sorted(result["by_month"][mon].items())))
    if not graph_read:
        print("(the graph was not read: whether a line is in it is unknown)")


def apply(target: str, since: float) -> int:
    from inkbox_claude.gate import graphmem, sentbrain
    from inkbox_claude.gate.store import Store
    store = Store(target)
    ids = graph_ids()
    check = (lambda mid: mid in ids) if ids is not None else None
    n = {"rows": 0, "lines": 0, "errors": 0}
    for row in store._db.execute("SELECT id FROM outbox WHERE status IN ('sent','delivered') AND mode<>'session' "
                                 "AND COALESCE(sent_at,created_at)>=? ORDER BY id", (since,)).fetchall():
        try:
            if sentbrain.process(store, int(row["id"]), in_graph=check):
                n["rows"] += 1
        except Exception as exc:  # noqa: BLE001
            n["errors"] += 1
            print(f"outbox row {row['id']}: {type(exc).__name__}", file=sys.stderr)
    for row in store._db.execute("SELECT id FROM messages WHERE kind='outbound' AND created_at>=? ORDER BY id", (since - 60,)).fetchall():
        try:
            if sentbrain.keep_message(store, int(row["id"]), in_graph=check) == "kept":
                n["lines"] += 1
        except Exception as exc:  # noqa: BLE001
            n["errors"] += 1
            print(f"message {row['id']}: {type(exc).__name__}", file=sys.stderr)
    wait = time.time() + GRAPH_WAIT_S
    while graphmem._queue.unfinished_tasks and time.time() < wait:     # what was handed to the graph is written before this ends
        time.sleep(0.5)
    print(f"kept {n['rows']} sent things and {n['lines']} lines that had no Outbox row; {n['errors']} errors")
    return 1 if n["errors"] else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", help="the bot's env file (read only for the database and graph names)")
    ap.add_argument("--db", help="the database: a sqlite file or a postgresql:// address (default: GATE_DB_PATH)")
    ap.add_argument("--since-days", type=float, default=0, help="only what was sent in the last N days (default: everything)")
    ap.add_argument("--no-graph", action="store_true", help="do not read the graph")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="count only (the default)")
    mode.add_argument("--apply", action="store_true", help="do it")
    args = ap.parse_args(argv)
    if args.env_file:
        load_env(args.env_file)
    target = args.db or os.environ.get("GATE_DB_PATH") or ""
    if not target:
        print("no database: give --db or --env-file", file=sys.stderr)
        return 2
    since = time.time() - args.since_days * 86400 if args.since_days else 0.0
    if args.apply:
        return apply(target, since)
    reader = Reader(target)
    data = read_all(reader, since)
    ids = None if args.no_graph else graph_ids()
    result = plan(data["outbox"], data["messages"], data["threads"], ids, items=data["items"], stealth=stealth_checker(reader))
    show(result, graph_read=ids is not None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
