#!/bin/sh
# Install the Mac side of the Blatbot skill and MCP sync as a launchd agent (per user, survives reboots).
#   sh deploy/mac/blatbot-sync/install.sh            install or refresh
#   sh deploy/mac/blatbot-sync/install.sh --remove   stop and remove (the server keeps what was synced)
# Needs: ssh access to the server (BLATBOT_HOST) without a prompt, rsync, python3.
set -eu
# The owner's own names for this Mac's jobs and his server come from the instance's private folder
# (private/mac.env: MAC_LABEL_PREFIX, BLATBOT_HOST); unset, the neutral defaults below are used.
PRIV="${GATE_INSTANCE_DIR:-$HOME/.config/blatbot/instance}/private/mac.env"
[ -f "$PRIV" ] && . "$PRIV"
HERE="$(cd "$(dirname "$0")" && pwd)"
LABEL="${MAC_LABEL_PREFIX:-com.blatbot}.blatbot-sync"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DEST="$HOME/.local/share/blatbot-sync"
UIDN="$(id -u)"

launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
if [ "${1:-}" = "--remove" ]; then
  rm -f "$PLIST"
  echo "removed $LABEL"
  exit 0
fi

PY="$(command -v python3 || true)"
for cand in "$HOME/miniconda3/bin/python3" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  [ -x "$cand" ] && { PY="$cand"; break; }
done
[ -n "$PY" ] || { echo "no python3 found" >&2; exit 1; }

mkdir -p "$DEST" "$HOME/Library/LaunchAgents"
cp "$HERE/blatbot_sync.py" "$DEST/blatbot_sync.py"
chmod 755 "$DEST/blatbot_sync.py"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DEST/blatbot_sync.py</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin</string>
    <key>HOME</key><string>$HOME</string>
    <key>BLATBOT_SYNC_HOST</key><string>${BLATBOT_HOST:-server}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>30</integer>
  <key>WatchPaths</key><array><string>$HOME/.claude/skills</string></array>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>$DEST/launchd.err</string>
  <key>StandardOutPath</key><string>$DEST/launchd.out</string>
</dict></plist>
EOF

launchctl bootstrap "gui/$UIDN" "$PLIST"
launchctl kickstart -k "gui/$UIDN/$LABEL" >/dev/null 2>&1 || true
echo "installed $LABEL (log: $DEST/sync.log)"
