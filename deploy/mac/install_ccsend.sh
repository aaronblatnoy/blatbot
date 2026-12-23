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
SRC="$HERE/../../inkbox_claude"
# The files the link runs, beside each other in $DIR, and the one module they share (instance.py: the owner's own
# words, among them the names of places that may hold patient data, read from the private folder at run time).
#   ccsessions, ccsend: his sessions and the link itself        macfiles: reading this Mac's files (read-only)
#   ccwork: a session's turns, a file it made, continuing it    macmessages: this Mac's Messages
#   macctl: changing this Mac: files, a sandboxed command, opening in the background
NEW="$(mktemp -d)"
trap 'rm -rf "$NEW"' EXIT
for m in ccsessions ccsend macfiles ccwork macmessages macctl; do cp "$SRC/gate/$m.py" "$NEW/$m.py"; done
mkdir -p "$NEW/inkbox_claude"
cp "$SRC/instance.py" "$NEW/inkbox_claude/instance.py"
: > "$NEW/inkbox_claude/__init__.py"
# Checked before anything is replaced: every file loads with the python and the bare environment the link has, and no
# private word that refuses a place was lost (a private file that is there but unread would quietly refuse less).
env -i HOME="$HOME" PATH=/usr/bin:/bin ${GATE_INSTANCE_DIR:+GATE_INSTANCE_DIR="$GATE_INSTANCE_DIR"} "$PY" - "$NEW" <<'CHECK'
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import ccsend, ccsessions, ccwork, macctl, macfiles, macmessages  # noqa: F401
from inkbox_claude import instance
folder = instance.instance_dir()
for module, key, words in (("macfiles", "phi_words", macfiles._PHI_PRIVATE), ("macctl", "phi_any", macctl._PHI_PRIVATE)):
    there = (folder / "private" / f"{module}.yaml").exists() or (folder / "instance.json").exists()
    if there and not words:
        sys.exit(f"not installed: the private words of {module} ({key}) could not be read, so it would refuse less than before")
CHECK
mkdir -p "$DIR/inkbox_claude"
cp "$NEW"/*.py "$DIR/"
cp "$NEW"/inkbox_claude/*.py "$DIR/inkbox_claude/"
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
