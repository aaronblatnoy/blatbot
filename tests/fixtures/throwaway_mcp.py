"""A throwaway stdio MCP server for the connection tests: two tools, no network.

lookup_note (read) echoes its text; delete_note (write) pretends to delete. When THROWAWAY_KEY
is set in its environment the server refuses to start unless it equals THROWAWAY_EXPECT, so a
test can prove the stored secret reached it through mcplaunch.
"""
import json
import os
import sys

if os.environ.get("THROWAWAY_EXPECT") and os.environ.get("THROWAWAY_KEY") != os.environ.get("THROWAWAY_EXPECT"):
    sys.exit(3)

TOOLS = [
    {"name": "lookup_note", "description": "Read a note by title.",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}},
    {"name": "delete_note", "description": "Delete a note by title.",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}},
]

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
               "capabilities": {"tools": {}}, "serverInfo": {"name": "throwaway", "version": "1"}}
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
