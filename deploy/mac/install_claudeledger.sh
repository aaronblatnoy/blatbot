#!/bin/bash
# One-time install on the Mac: copies the Claude ledger, writes its launchd job (every 30 minutes), loads it.
# Usage: bash deploy/mac/install_claudeledger.sh   (from a checkout of this repo)
# Needs private/claudeledger.yaml in the instance's private folder (skip_words, drop_words, owner_first);
# without it the job collects nothing.
set -eu
PRIV_DIR="${GATE_INSTANCE_DIR:-$HOME/.config/blatbot/instance}/private"
[ -f "$PRIV_DIR/mac.env" ] && . "$PRIV_DIR/mac.env"
[ -f "$PRIV_DIR/claudeledger.yaml" ] || { echo "missing $PRIV_DIR/claudeledger.yaml" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$HOME/.local/share/blatbot-claudeledger"
LABEL="${MAC_LABEL_PREFIX:-com.blatbot}.blatbot-claudeledger"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="${CLAUDE_LEDGER_PYTHON:-$(command -v python3)}"
"$PY" -c 'import yaml' || { echo "$PY has no yaml module" >&2; exit 1; }
mkdir -p "$DIR"
cp "$HERE/../../inkbox_claude/gate/claudeledger.py" "$DIR/claudeledger.py"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DIR/claudeledger.py</string><string>push</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/local/bin:$(dirname "$PY")</string>
    <key>HOME</key><string>$HOME</string>
    <key>BLATBOT_HOST</key><string>${BLATBOT_HOST:-server}</string>
  </dict>
  <key>StartInterval</key><integer>1800</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>$DIR/push.err</string>
  <key>StandardOutPath</key><string>$DIR/push.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "loaded $LABEL; runs every 30 min; log: $DIR/push.log"
