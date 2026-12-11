#!/bin/sh
# The job workers as a macOS background service (launchd): they start at login, restart if they
# stop, and keep running when the terminal closes. Jobs a restart interrupted are picked up again
# (see backend/src/emotion_clips/services/jobs.py).
#   scripts/worker-service.sh install | uninstall | restart | status | logs
set -eu
LABEL="com.littra.emotion-clips.worker"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$REPO/data/logs/worker-service.log"
DOMAIN="gui/$(id -u)"

case "${1:-status}" in
install)
  mkdir -p "$HOME/Library/LaunchAgents" "$REPO/data/logs"
  cat >"$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/make</string><string>-C</string><string>$REPO</string><string>worker-run</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$(dirname "$(command -v uv)"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "Installed and started. Logs: $LOG"
  ;;
uninstall)
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Stopped and removed. make dev runs the workers again."
  ;;
restart)  # after code changes: the workers load the new code
  launchctl kickstart -k "$DOMAIN/$LABEL"
  echo "Restarted."
  ;;
status)
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    launchctl print "$DOMAIN/$LABEL" | grep -E "state =|pid =|last exit" | sed 's/^[[:space:]]*/  /'
  else
    echo "Not installed (make worker-service-install)."
  fi
  ;;
logs) tail -n 100 -f "$LOG" ;;
*) echo "usage: $0 install|uninstall|restart|status|logs" >&2; exit 2 ;;
esac
