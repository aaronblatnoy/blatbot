#!/bin/bash
# One-time install on the Mac: the `proof_send` tool for Claude Code (inkbox_claude/proofmcp.py), so a session sends the
# owner a proof as typed fields instead of a command line: the words are never part of a shell command, and the
# session sending it is attached by the tool, not typed.
#  - the tool server is ONE standard-library file, copied beside the proof inbox's own files (it does not depend on a
#    checkout of this repo staying on any branch): ~/.local/share/blatbot-proofinbox/proofmcp.py
#  - it is registered with Claude Code for this user (user scope) under the name `proof`; no other entry is touched.
#    Sessions that are already running pick the tool up when they restart.
# The server and its paths come from the environment the tool server runs in (PROOF_SSH_HOST, PROOF_REMOTE_APP,
# PROOF_REMOTE_SOCKET, PROOF_REMOTE_INBOX: see the top of proofmcp.py). PROOF_SSH_HOST defaults to BLATBOT_HOST from
# private/mac.env, as the other Mac jobs do; every one of these that is set is registered with the entry.
# Usage: bash deploy/mac/install_proofmcp.sh   (from a checkout of this repo)
set -eu
PRIV="${GATE_INSTANCE_DIR:-$HOME/.config/blatbot/instance}/private/mac.env"
[ -f "$PRIV" ] && . "$PRIV"
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$HOME/.local/share/blatbot-proofinbox"
PY="${PROOFMCP_PYTHON:-$(command -v python3)}"
NAME="${PROOFMCP_NAME:-proof}"
mkdir -p "$DIR"
if [ -f "$DIR/proofmcp.py" ]; then cp -p "$DIR/proofmcp.py" "$DIR/proofmcp.py.bak-$(date +%Y%m%d-%H%M%S)"; fi
cp "$HERE/../../inkbox_claude/proofmcp.py" "$DIR/proofmcp.py"
PROOF_SSH_HOST="${PROOF_SSH_HOST:-${BLATBOT_HOST:-}}"
ENVARGS=()
for v in PROOF_SSH_HOST PROOF_SSH_OPTS PROOF_REMOTE_APP PROOF_REMOTE_SOCKET PROOF_REMOTE_INBOX PROOF_INBOX_HOST; do
  [ -n "${!v:-}" ] && ENVARGS+=(-e "$v=${!v}")
done
claude mcp remove --scope user "$NAME" >/dev/null 2>&1 || true
claude mcp add --scope user "$NAME" ${ENVARGS[@]+"${ENVARGS[@]}"} -- "$PY" "$DIR/proofmcp.py"
claude mcp get "$NAME" | head -8
