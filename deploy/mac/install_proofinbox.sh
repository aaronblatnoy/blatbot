#!/bin/bash
# One-time install on the Mac: the owner's reviews of a proof (Approve, Disapprove, Comment) go back into the Claude
# Code session here that sent the proof, by themselves (inkbox_claude/gate/proofinbox.py).
#  - Claude Code hooks in ~/.claude/settings.json (a timestamped copy is kept beside it first; only this file's own
#    entries are added or replaced, every other hook is left as it is): PreToolUse on Bash (a proof send must say
#    what Approve will do: --on-approve "<what it ships>" or --live), PostToolUse (claims each proof a session
#    sends; gives a busy session its review at its next tool round), Stop (keeps a session going with its review;
#    starts the idle watcher, asyncRewake; holds a turn's end while an approved proof is not reported acted
#    on) and UserPromptSubmit.
#  - a launchd KeepAlive job that asks the server every few seconds over ssh (BLATBOT_HOST; the server never reaches
#    in), writes each session's inbox, wakes idle sessions with no watcher, and reports every delivery back.
# The server half is ~/proof-shots/reviews-sync.sh there (it runs localproof.py --sync). Same ssh key as the other
# Mac jobs; no new secret. Usage: bash deploy/mac/install_proofinbox.sh   (from a checkout of this repo)
set -eu
PRIV="${GATE_INSTANCE_DIR:-$HOME/.config/blatbot/instance}/private/mac.env"
[ -f "$PRIV" ] && . "$PRIV"
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$HOME/.local/share/blatbot-proofinbox"
LABEL="${MAC_LABEL_PREFIX:-com.blatbot}.blatbot-proofinbox"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HOOK_PY="${PROOFINBOX_HOOK_PYTHON:-/usr/bin/python3}"     # the hooks: a python that starts fast
JOB_PY="${PROOFINBOX_PYTHON:-$(command -v python3)}"
CLAUDE_BIN="$(command -v claude || echo /opt/homebrew/bin/claude)"
SETTINGS="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json"
mkdir -p "$DIR"
cp "$HERE/../../inkbox_claude/gate/proofinbox.py" "$DIR/proofinbox.py"
cp "$HERE/../../inkbox_claude/gate/ccsend.py" "$DIR/ccsend.py"          # the checked hand-off (no model) that wakes an idle session
cp "$HERE/../../inkbox_claude/gate/ccsessions.py" "$DIR/ccsessions.py"
mkdir -p "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/proof-inbox" && chmod 700 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/proof-inbox"

if [ -f "$SETTINGS" ]; then cp -p "$SETTINGS" "$SETTINGS.bak-proofinbox-$(date +%Y%m%d-%H%M%S)"; fi
"$HOOK_PY" - "$SETTINGS" "$HOOK_PY" "$DIR/proofinbox.py" <<'PYEOF'
import json, os, sys
path, py, script = sys.argv[1:4]
try:
    data = json.load(open(path))
except FileNotFoundError:
    data = {}
hooks = data.setdefault("hooks", {})
mine = "proofinbox.py hook "
def cmd(mode):
    return f"{py} -S {script} hook {mode}"
for event in list(hooks):
    groups = []
    for group in hooks[event]:
        kept = [h for h in group.get("hooks", []) if mine not in str(h.get("command", ""))]
        if kept:
            groups.append(dict(group, hooks=kept))
        elif not group.get("hooks"):
            groups.append(group)
    hooks[event] = groups
hooks.setdefault("PreToolUse", []).append({"matcher": "Bash", "hooks": [{"type": "command", "command": cmd("pre"), "timeout": 5}]})
hooks.setdefault("PostToolUse", []).append({"hooks": [{"type": "command", "command": cmd("post"), "timeout": 5}]})
hooks.setdefault("UserPromptSubmit", []).append({"hooks": [{"type": "command", "command": cmd("prompt"), "timeout": 5}]})
hooks.setdefault("Stop", []).append({"hooks": [
    {"type": "command", "command": cmd("stop"), "timeout": 5},
    {"type": "command", "command": cmd("watch"), "asyncRewake": True, "timeout": 43200}]})
tmp = path + ".tmp-proofinbox"
with open(tmp, "w") as fh:
    json.dump(data, fh, indent=2)
    fh.write("\n")
json.load(open(tmp))
os.replace(tmp, path)
print("hooks in", path)
PYEOF

cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$JOB_PY</string><string>-u</string><string>$DIR/proofinbox.py</string><string>run</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin:$(dirname "$CLAUDE_BIN"):$(dirname "$JOB_PY")</string>
    <key>PROOF_INBOX_SSH_HOST</key><string>${BLATBOT_HOST:-server}</string>
    <key>CCSEND_CLAUDE_BIN</key><string>$CLAUDE_BIN</string>
    <key>CCSEND_RELAY_DIR</key><string>$DIR/relay</string>
    <key>HOME</key><string>$HOME</string>
  </dict>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>$DIR/job.err</string>
  <key>StandardOutPath</key><string>$DIR/job.out</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
for i in 1 2 3 4 5; do launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null && break; sleep 2; done
launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || { echo "could not load $LABEL" >&2; exit 1; }
echo "loaded $LABEL; log: ${CLAUDE_CONFIG_DIR:-$HOME/.claude}/proof-inbox/job.log"
