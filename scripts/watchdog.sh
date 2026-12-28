#!/bin/bash
# Health check for hermes-mcp, run by the LaunchAgent com.me.hermes-mcp.watchdog
# (8:00, 14:00 and 20:00 by default). Any HTTP answer, including 401, means healthy.
# No answer twice in a row means the server is hung or gone: restart it.
# Never prints or logs the token.
set -u
LABEL=com.me.hermes-mcp
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ENV_FILE="$HOME/.config/hermes-mcp/env"

read_env() { grep -E "^(export )?$1=" "$ENV_FILE" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d "\"' "; }
HOST="$(read_env BIND_ADDR)"
PORT="$(read_env PORT)"; PORT="${PORT:-8765}"
URL="http://$HOST:$PORT/mcp"
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
probe() { curl -s -m 10 -o /dev/null -w '%{http_code}' "$URL"; }

if [ -z "$HOST" ]; then log "BIND_ADDR missing from $ENV_FILE"; exit 1; fi

if ! launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  log "$LABEL not loaded, bootstrapping it"
  launchctl bootstrap "$DOMAIN" "$PLIST"
  sleep 15
fi

code="$(probe)"
if [ "$code" = "000" ]; then sleep 10; code="$(probe)"; fi
if [ "$code" != "000" ]; then log "healthy (HTTP $code)"; exit 0; fi

log "no answer from $URL, restarting $LABEL"
launchctl kickstart -k "$DOMAIN/$LABEL"
sleep 15
code="$(probe)"
if [ "$code" != "000" ]; then
  log "restarted OK (HTTP $code)"
else
  # The server prints why it refused to start (never the token) as "hermes-mcp: configuration error: ...".
  why="$(tail -n 1 "$HOME/Library/Logs/hermes-mcp/launchd.err.log" 2>/dev/null | grep '^hermes-mcp: ' | cut -c1-300)"
  log "still down after restart (${why:-is Tailscale connected?})"
  exit 1
fi
