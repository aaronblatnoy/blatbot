"""Search Blatbot's long-term memory graph (owner view) from outside the gateway.

Two ways to run it on the server, both read-only:
  CLI:  .venv/bin/python scripts/brain_search.py "what did Sam say about the launch deck"
  MCP:  .venv/bin/python scripts/brain_search.py --mcp     (stdio; one tool, blatbot_brain_search)

The owner's Claude Code on the Mac reaches it over ssh, e.g. in ~/.claude.json:
  "blatbot-brain": {"type": "stdio", "command": "ssh",
                    "args": ["<server>", "~/blatbot/app/.venv/bin/python ~/blatbot/app/scripts/brain_search.py --mcp"]}

This is the owner's view (every chat): it is for the owner's own sessions only. It needs no secret:
the graph listens on the server's loopback only (GRAPHITI_URL, default http://127.0.0.1:8009).

To see what someone else would get, search as them (the same rule their own turns use,
graphmem.readable_groups + gate/brainaccess.py; needs the gate database, so load ~/blatbot/.env):
  .venv/bin/python scripts/brain_search.py --as <person id or name> "query"
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GRAPHITI_URL", "http://127.0.0.1:8009")
os.environ.setdefault("MEMORY_BACKEND", "graphiti")

from inkbox_claude.gate import graphmem  # noqa: E402
from inkbox_claude.instance import OWNER_FIRST, private  # noqa: E402

TEAM_MAIL = str(private("brain_search", "mail_label", "Team mail"))

TOOL = {
    "name": "blatbot_brain_search",
    "description": (f"Search Blatbot's long-term memory (a knowledge graph of {OWNER_FIRST}'s Blatbot chats and his own "
                    f"Telegram conversations with {private('brain_search', 'team_label', 'his team')}). "
                    "Returns dated facts with where they came from."),
    "inputSchema": {"type": "object", "properties": {
        "query": {"type": "string", "description": "What to look for, in plain words."},
        "limit": {"type": "integer", "description": "Most facts to return (default 15, at most 50)."}},
        "required": ["query"]},
}


def _chat_titles() -> dict:
    home = Path(os.getenv("INKBOX_CLAUDE_HOME") or (Path.home() / ".inkbox-claude"))
    try:
        return {k: v.get("title") or k for k, v in
                (json.loads((home / "account-ledger.json").read_text()).get("chats") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def reader_groups(who: str):
    """(label, memory groups) for a person on record, decided exactly as their own direct-chat
    turn would be. Raises when the person is not found or the name is ambiguous."""
    from inkbox_claude.gate.store import Store
    store = Store(os.environ["GATE_DB_PATH"])
    people = store.list_people()
    hits = [p for p in people if p["id"] == who] or [
        p for p in people if who.lower() in str(p.get("display") or "").lower()]
    if len(hits) != 1:
        raise SystemExit(f"{len(hits)} people match {who!r}")
    p = hits[0]
    handles = [("telegram:" + c["value"]) if c["kind"] == "telegram" else c["value"]
               for c in p.get("contacts") or [] if c["kind"] in ("telegram", "email", "phone")]
    chats = store.memory_chats_for_person(p["id"])
    groups = graphmem.readable_groups(store, chats[0] if chats else f"check:{p['id']}",
                                      is_approver=False, is_group=False, handles=handles)
    return f"{p.get('display')} ({p.get('role') or 'no role'})", groups


def search(query: str, limit: int = 15, groups=graphmem._ALL) -> str:
    limit = max(1, min(int(limit or 15), 50))
    if groups is graphmem._ALL:
        facts = graphmem.search(query, "owner", True, max_facts=limit, timeout=20.0)
    else:
        facts = graphmem.search(query, "", False, max_facts=limit, timeout=20.0, groups=groups)
    if not facts:
        return "No facts found."
    titles = _chat_titles()
    lines = []
    for f in facts:
        since = str(f.get("valid_at") or f.get("created_at") or "")[:10]
        ended = str(f.get("invalid_at") or "")[:10]
        where = set()
        for e in f.get("episodes") or []:
            m = re.fullmatch(r"tgacct-(-?\d+)-\d+-\d+", str(e))
            where.add(("Telegram: " + titles.get(m.group(1), m.group(1))) if m else
                      TEAM_MAIL if str(e).startswith("gmail-") else "Blatbot chat")
        when = f"{since}" + (f" to {ended}, no longer current" if ended else "")
        lines.append(f"- {' '.join(str(f.get('fact') or '').split())} ({when}; {', '.join(sorted(where)) or 'unknown'})")
    return "\n".join(lines)


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def serve() -> None:
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue                      # notifications need no answer
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
            _send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": ver, "capabilities": {"tools": {}},
                "serverInfo": {"name": "blatbot-brain", "version": "1"}}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [TOOL]}})
        elif method == "tools/call":
            p = msg.get("params") or {}
            args = p.get("arguments") or {}
            if p.get("name") != TOOL["name"] or not str(args.get("query") or "").strip():
                _send({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": "Unknown tool or empty query."}], "isError": True}})
                continue
            text = search(str(args["query"]), args.get("limit") or 15)
            _send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}})


if __name__ == "__main__":
    if sys.argv[1:] == ["--mcp"]:
        serve()
    elif sys.argv[1:2] == ["--as"] and len(sys.argv) > 3:
        label, groups = reader_groups(sys.argv[2])
        print(f"as {label}:")
        print(search(" ".join(sys.argv[3:]), groups=groups))
    else:
        print(search(" ".join(sys.argv[1:])))
