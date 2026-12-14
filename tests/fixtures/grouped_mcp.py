"""A throwaway stdio MCP server whose tools come in groups chosen by `--tools a b ...`, the way a
Google Workspace server is started: notes (lookup_note, delete_note), mail (search_mail_messages),
cal (list_events). No network. When THROWAWAY_EXPECT is set it refuses to start unless
THROWAWAY_KEY equals it, so a test can prove a carried sign-in reached it.
"""
import json
import os
import sys

if os.environ.get("THROWAWAY_EXPECT") and os.environ.get("THROWAWAY_KEY") != os.environ.get("THROWAWAY_EXPECT"):
    sys.exit(3)

GROUPS = {
    "notes": [{"name": "lookup_note", "description": "Read a note by title."},
              {"name": "delete_note", "description": "Delete a note by title."}],
    "mail": [{"name": "search_mail_messages", "description": "Search the mailbox."}],
    "cal": [{"name": "list_events", "description": "List calendar events."}],
}

argv = sys.argv[1:]
chosen = []
if "--tools" in argv:
    for a in argv[argv.index("--tools") + 1:]:
        if a.startswith("-"):
            break
        chosen.append(a)
else:
    chosen = list(GROUPS)
TOOLS = [dict(t, inputSchema={"type": "object", "properties": {"title": {"type": "string"}}})
         for g in chosen for t in GROUPS.get(g, [])]

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        continue
    if method == "initialize":
        res = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
               "capabilities": {"tools": {}}, "serverInfo": {"name": "grouped", "version": "1"}}
    elif method == "tools/list":
        res = {"tools": TOOLS}
    elif method == "tools/call":
        args = msg["params"].get("arguments") or {}
        res = {"content": [{"type": "text", "text": f"{msg['params']['name']}: {args.get('title', '')}"}]}
    elif method == "ping":
        res = {}
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no"}}) + "\n")
        sys.stdout.flush()
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
