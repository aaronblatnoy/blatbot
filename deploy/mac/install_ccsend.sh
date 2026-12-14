#!/bin/bash
# One-time install on the Mac: the link that lets Blatbot pass the owner's messages into his live Claude Code
# sessions here, read files on this Mac (read-only; secrets and patient data refused, see macfiles.py) and, with
# MESSAGES=1, read this Mac's Messages and send one text after the owner's yes (macmessages.py). A launchd KeepAlive
# job keeps one ssh connection open OUT to the server (BLATBOT_HOST; the server never reaches in); requests arrive down it within a second or two and each result goes back up it.
# Uses the same ssh key as the session snapshot push; no new secret.
# With CONTROL=1, Blatbot may also change files here and run sandboxed commands (macctl.py).
# Usage: [MESSAGES=1] [CONTROL=1] bash deploy/mac/install_ccsend.sh   (from a checkout of this repo; any Mac signed in to the
# owner's Apple ID). Messages and Contacts need Full Disk Access for the python it runs (CCSEND_PYTHON, default python3).
set -eu
# The owner's own names for this Mac's jobs and his server come from the instance's private folder
# (private/mac.env: MAC_LABEL_PREFIX, BLATBOT_HOST); unset, the neutral defaults below are used.
PRIV="${GATE_INSTANCE_DIR:-$HOME/.config/blatbot/instance}/private/mac.env"
[ -f "$PRIV" ] && . "$PRIV"
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$HOME/.local/share/blatbot-ccsend"
LABEL="${MAC_LABEL_PREFIX:-com.blatbot}.blatbot-ccsend"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="${CCSEND_PYTHON:-$(command -v python3)}"
CLAUDE_BIN="$(command -v claude || echo /opt/homebrew/bin/claude)"
mkdir -p "$DIR"
cp "$HERE/../../inkbox_claude/gate/ccsessions.py" "$DIR/ccsessions.py"
cp "$HERE/../../inkbox_claude/gate/ccsend.py" "$DIR/ccsend.py"
cp "$HERE/../../inkbox_claude/gate/macfiles.py" "$DIR/macfiles.py"   # Blatbot reading this Mac's files (read-only)
cp "$HERE/../../inkbox_claude/gate/ccwork.py" "$DIR/ccwork.py"   # a session's turns, a file it made (fetched with previews), continuing it
cp "$HERE/../../inkbox_claude/gate/macmessages.py" "$DIR/macmessages.py"   # this Mac's Messages (reads; a send only after the owner's yes)
cp "$HERE/../../inkbox_claude/gate/macctl.py" "$DIR/macctl.py"   # changing this Mac: files, a sandboxed command, opening in the background
# Messages is off unless this install says MESSAGES=1: the switch file is the Mac's own consent, apart from the gateway's.
if [ "${MESSAGES:-0}" = "1" ]; then touch "$DIR/messages.on"; else rm -f "$DIR/messages.on"; fi
# Changes (macctl.py) are off unless this install says CONTROL=1: the Mac's own consent, apart from the gateway's.
if [ "${CONTROL:-0}" = "1" ]; then touch "$DIR/control.on"; else rm -f "$DIR/control.on"; fi
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>-u</string><string>$DIR/ccsend.py</string><string>client</string><string>${BLATBOT_HOST:-server}</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin:$(dirname "$CLAUDE_BIN"):$(dirname "$PY")</string>
    <key>CCSEND_CLAUDE_BIN</key><string>$CLAUDE_BIN</string>
    <key>HOME</key><string>$HOME</string>
  </dict>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>$DIR/link.log</string>
  <key>StandardOutPath</key><string>$DIR/link.out</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
# bootout returns before the job is fully gone; a bootstrap right after it can fail (error 5). Retry briefly.
for i in 1 2 3 4 5; do launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null && break; sleep 2; done
launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || { echo "could not load $LABEL" >&2; exit 1; }
echo "loaded $LABEL; log: $DIR/link.log"
