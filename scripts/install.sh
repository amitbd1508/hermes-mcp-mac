#!/bin/bash
# Sets up hermes-mcp for the current macOS user. Safe to re-run.
# It does NOT load the LaunchAgent; the README tells you how (so you stay in control).
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_DIR="$HOME/.config/hermes-mcp"
ENV_FILE="$ENV_DIR/env"
LOG_DIR="$HOME/Library/Logs/hermes-mcp"
PLIST_DST="$HOME/Library/LaunchAgents/com.me.hermes-mcp.plist"

# The LaunchAgent is rendered with sed and is XML, so refuse paths that would break either.
case "$APP_DIR$HOME" in
  *[\#\&\<\>\"]*)
    echo "Please clone into a folder whose path has no # & < > or \" characters (got: $APP_DIR)." >&2
    exit 1
    ;;
esac

PY=""
for candidate in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.13 python3.12; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$(command -v "$candidate")"; break; fi
done
if [ -z "$PY" ]; then
  echo "Need Python 3.12 or 3.13 (e.g. brew install python@3.12)." >&2
  exit 1
fi

echo "==> Python: $PY"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  "$PY" -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements-dev.txt"

echo "==> Log directory: $LOG_DIR"
mkdir -p "$LOG_DIR"
chmod 700 "$LOG_DIR"

if [ ! -f "$ENV_FILE" ]; then
  echo "==> Creating $ENV_FILE (mode 600) with a new random token"
  mkdir -p "$ENV_DIR"
  chmod 700 "$ENV_DIR"
  TS_BIN="$(command -v tailscale || true)"
  [ -z "$TS_BIN" ] && [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ] && TS_BIN=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  TS_IP=""
  if [ -n "$TS_BIN" ]; then TS_IP="$("$TS_BIN" ip -4 2>/dev/null | head -n1 || true)"; fi
  if [ -z "$TS_IP" ]; then
    echo "    Could not read your Tailscale IP; edit BIND_ADDR in $ENV_FILE by hand." >&2
    TS_IP="100.x.y.z"
  fi
  {
    echo "BIND_ADDR=$TS_IP"
    echo "MCP_TOKEN=$(openssl rand -hex 32)"
    echo "# Recommended: your agent's Tailscale IP, so no other device can reach the tools or trip the lockout."
    echo "# ALLOWED_CLIENTS=100.x.y.z"
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
else
  echo "==> Keeping existing $ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

if [ ! -f "$APP_DIR/config.json" ]; then
  echo "==> Creating config.json from config.example.json: EDIT IT to list your projects"
  sed "s#/Users/YOURNAME#$HOME#g" "$APP_DIR/config.example.json" > "$APP_DIR/config.json"
fi
chmod 600 "$APP_DIR/config.json"

echo "==> Writing $PLIST_DST"
mkdir -p "$HOME/Library/LaunchAgents"
sed -e "s#__APP_DIR__#$APP_DIR#g" -e "s#__HOME__#$HOME#g" "$APP_DIR/launchd/com.me.hermes-mcp.plist.template" > "$PLIST_DST"
chmod 644 "$PLIST_DST"
plutil -lint "$PLIST_DST"

WATCHDOG_DST="$HOME/Library/LaunchAgents/com.me.hermes-mcp.watchdog.plist"
echo "==> Writing $WATCHDOG_DST (health check at 8:00, 14:00, 20:00)"
chmod 755 "$APP_DIR/scripts/watchdog.sh"
sed -e "s#__APP_DIR__#$APP_DIR#g" -e "s#__HOME__#$HOME#g" "$APP_DIR/launchd/com.me.hermes-mcp.watchdog.plist.template" > "$WATCHDOG_DST"
chmod 644 "$WATCHDOG_DST"
plutil -lint "$WATCHDOG_DST"

echo "==> Running tests"
(cd "$APP_DIR" && .venv/bin/python -m pytest -q tests)

echo "==> Checking configuration"
if "$APP_DIR/.venv/bin/python" -m hermes_mcp --env-file "$ENV_FILE" --config "$APP_DIR/config.json" --check; then
  echo
  echo "Ready. Load it with:"
  echo "  launchctl bootstrap gui/\$(id -u) $PLIST_DST"
  echo "(Already loaded from an earlier install? Run launchctl bootout gui/\$(id -u)/com.me.hermes-mcp first.)"
  echo "Then load the watchdog, which restarts the server if it stops answering:"
  echo "  launchctl bootstrap gui/\$(id -u) $WATCHDOG_DST"
else
  echo
  echo "Fix the configuration error above (usually config.json paths or BIND_ADDR), then re-run this script."
fi
