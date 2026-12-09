"""The hook a coding agent's tmux session runs (gate/agentmux.py). Standard library only.

Claude Code calls it, from the settings file agentmux writes for each session, as

    python agenthook.py <session folder> <event> <mode> <default branch>

* stop / prompt: one JSON line appended to <session folder>/events.jsonl, so the gateway knows,
  without reading the screen, when a turn ended (and with what words) and when someone typed.
* guard (PreToolUse): refuses, with exit code 2 and the reason, a command that would get around
  a held write. In "pr" mode the merge is the owner's to approve, so `gh pr merge` is refused even
  when a person attached to the session types it; in every mode pushing to the default branch,
  deploying, restarting services and sending, posting or publishing through a connection are
  refused. Those wait for the owner's yes through the normal ask.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SEG = r"[^;&|\n]*"
_HELD = "waits for the owner's yes through the normal ask"


def _rules(mode: str, default: str) -> List[Tuple[str, str]]:
    branch = re.escape(default or "main")
    rules = [
        (rf"\bgit\s+push\b{_SEG}\s\+?(?:HEAD:|\S*:)?(?:refs/heads/)?{branch}(?:\s|$)",
         f"pushing to {default or 'main'} is not allowed here; push the PR branch"),
        (rf"\b(?:vercel|netlify|flyctl|fly|railway|wrangler|firebase|heroku|amplify)\b{_SEG}"
         r"(?:\bdeploy\b|\bup\b|\bpublish\b|--prod\b)", f"deploying {_HELD}"),
        (r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?deploy\b|\bmake\s+deploy\b", f"deploying {_HELD}"),
        (r"\bsystemctl\b|\bservice\s+\S+\s+(?:restart|stop|start)\b", "restarting services is not allowed here"),
        (r"\b(?:sendmail|mutt|msmtp)\b", f"sending mail {_HELD}"),
    ]
    if mode != "merge":
        rules += [
            (r"\bgh\s+pr\s+merge\b", f"merging the PR {_HELD}"),
            (rf"\bgh\s+api\b{_SEG}/pulls/\d+/merge\b", f"merging the PR {_HELD}"),
            (r"\bgh\s+pr\s+review\b" + _SEG + r"--approve\b", f"approving the PR {_HELD}"),
        ]
    return rules


_MCP_WRITE = re.compile(r"send|post|publish|reply|forward|merge|deploy|invite|transfer|pay", re.I)


def blocked(data: Dict[str, Any], mode: str, default: str) -> str:
    """The reason this tool call is refused, or "" when it may run."""
    tool = str(data.get("tool_name") or "")
    args = data.get("tool_input") or {}
    if tool.startswith("mcp__"):
        short = tool.split("__")[-1]
        return f"{short} {_HELD}" if _MCP_WRITE.search(short) else ""
    if tool != "Bash":
        return ""
    command = str(args.get("command") or "") if isinstance(args, dict) else ""
    for pattern, why in _rules(mode, default):
        if re.search(pattern, command, re.I):
            return why
    return ""


def record(folder: Path, entry: Dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "events.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def main(argv: List[str], stdin: Optional[str] = None) -> int:
    if len(argv) < 3:
        return 0
    folder, event = Path(argv[1]), argv[2]
    mode = argv[3] if len(argv) > 3 else "pr"
    default = argv[4] if len(argv) > 4 else "main"
    try:
        data = json.loads((sys.stdin.read() if stdin is None else stdin) or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if event == "guard":
        why = blocked(data, mode, default)
        if why:
            record(folder, {"event": "blocked", "at": time.time(), "tool": str(data.get("tool_name") or ""),
                            "why": why})
            print(f"Refused: {why}.", file=sys.stderr)
            return 2
        return 0
    entry: Dict[str, Any] = {"event": event, "at": time.time(),
                             "session_id": str(data.get("session_id") or ""),
                             "transcript": str(data.get("transcript_path") or "")}
    if event == "stop":
        entry["last"] = str(data.get("last_assistant_message") or "")[-8000:]
    record(folder, entry)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
