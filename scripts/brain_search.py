"""Search Blatbot's long-term memory graph (owner view) from outside the gateway.

Two ways to run it on black-sky, both read-only:
  CLI:  .venv/bin/python scripts/brain_search.py "what did Mark say about the ANOS deck"
  MCP:  .venv/bin/python scripts/brain_search.py --mcp     (stdio; one tool, blatbot_brain_search)

Aaron's Claude Code on the Mac reaches it over ssh, e.g. in ~/.claude.json:
  "blatbot-brain": {"type": "stdio", "command": "ssh",
                    "args": ["black-sky", "~/blatbot/app/.venv/bin/python ~/blatbot/app/scripts/brain_search.py --mcp"]}

This is the owner's view (every chat): it is for Aaron's own sessions only. It needs no secret:
the graph listens on black-sky's loopback only (GRAPHITI_URL, default http://127.0.0.1:8009).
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

TOOL = {
    "name": "blatbot_brain_search",
    "description": ("Search Blatbot's long-term memory (a knowledge graph of Aaron's Blatbot chats and his own "
                    "Telegram conversations with the Corgi team). Returns dated facts with where they came from."),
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


def search(query: str, limit: int = 15) -> str:
    limit = max(1, min(int(limit or 15), 50))
    facts = graphmem.search(query, "owner", True, max_facts=limit, timeout=20.0)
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
            where.add(("Telegram: " + titles.get(m.group(1), m.group(1))) if m else "Blatbot chat")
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
    else:
        print(search(" ".join(sys.argv[1:])))
