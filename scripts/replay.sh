#!/usr/bin/env bash
# Replay the private case set against a commit, on the machine the bot runs on, before a restart.
#
#   REPLAY_HOST=<ssh host> scripts/replay.sh [CODE_REF] [runner options...]
#
# CODE_REF (default HEAD) is copied there with git archive (a clean tree, never the live checkout) and
# replayed with the tool from TOOL_REF (default: CODE_REF when it has the tool, else origin/blatbot), in the
# bot's own Python and environment. Prints the table; the exit code is the runner's (0: every case passed).
# Runner options pass through, e.g. --case f4-read-latest-email --jobs 2 --max-usd 3.
# REPLAY_DIR (a folder on the host) replays another private case set with its own frozen store.
set -euo pipefail
host="${REPLAY_HOST:?set REPLAY_HOST to the ssh host the bot runs on}"
ref="${1:-HEAD}"
[ $# -gt 0 ] && shift
remote_home='$HOME/blatbot'
py="${REPLAY_PYTHON:-$remote_home/app/.venv/bin/python}"
sha="$(git rev-parse --short=12 "$ref^{commit}")"
tool_ref="${TOOL_REF:-}"
if [ -z "$tool_ref" ]; then
  if git cat-file -e "$sha:inkbox_claude/gate/replay/runner.py" 2>/dev/null; then tool_ref="$sha"; else tool_ref="origin/blatbot"; fi
fi
tool_sha="$(git rev-parse --short=12 "$tool_ref^{commit}")"
base=/tmp/blatbot-replay-code
ship() {   # ship <sha>: a clean copy of that commit on the host, once
  ssh "$host" "test -d $base/$1" 2>/dev/null && return 0
  git archive --format=tar "$1" | ssh "$host" "umask 077; mkdir -p $base/$1.part && tar -x -C $base/$1.part && mv $base/$1.part $base/$1"
}
ssh "$host" "umask 077; mkdir -p $base"
ship "$sha"
ship "$tool_sha"
args=""
for a in "$@"; do args="$args $(printf '%q' "$a")"; done
dir=""
[ -n "${REPLAY_DIR:-}" ] && dir="--dir $(printf '%q' "$REPLAY_DIR")"
ssh "$host" "cd $base/$tool_sha && set -a && . $remote_home/.env && set +a && $py -m inkbox_claude.gate.replay $dir run --code $base/$sha --label $sha$args"
