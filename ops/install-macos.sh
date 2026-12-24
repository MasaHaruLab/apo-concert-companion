#!/bin/bash
# Install concert-master on this Mac: venv, config, secrets file, event-driven launchd jobs.
# Safe to re-run. Usage: ops/install-macos.sh [--no-launchd]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY=""
for c in python3.13 python3.12 python3.11 /opt/homebrew/bin/python3 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Need Python >= 3.11 (brew install python@3.12)"; exit 1; }
"$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e .

[ -f config.toml ] || { cp config.example.toml config.toml; echo "created config.toml"; }
SECRETS="$HOME/.config/concert-master/secrets.env"
mkdir -p "$(dirname "$SECRETS")"
if [ ! -f "$SECRETS" ]; then
  cat > "$SECRETS" <<'EOS'
# concert-master secrets (never commit). chmod 600.
SPOTIFY_CLIENT_ID=
SPOTIFY_CLIENT_SECRET=
# Filled by `cm spotify auth` (stored in spotify-token.json) or paste an existing one:
SPOTIFY_REFRESH_TOKEN=
# Only if [llm].backend = "anthropic_api":
# ANTHROPIC_API_KEY=
# Only if reminders use smtp:
# SMTP_HOST=smtp.gmail.com
# SMTP_PORT=465
# SMTP_USER=
# SMTP_PASSWORD=
# X / LinkedIn posts after a WeChat article is published ([social]):
# X_API_KEY=
# X_API_SECRET=
# X_ACCESS_TOKEN=
# X_ACCESS_TOKEN_SECRET=
# LINKEDIN_CLIENT_ID=
# LINKEDIN_CLIENT_SECRET=
EOS
  chmod 600 "$SECRETS"
  echo "created $SECRETS (fill it in)"
fi

if [ "${1:-}" != "--no-launchd" ]; then
  # Scheduled work runs only when there is something to do: the October/November
  # season window.  Nothing polls all year.
  CLAUDE_DIR="$(dirname "$(command -v claude 2>/dev/null || echo /usr/local/bin/claude)")"
  CODEX_DIR="$(dirname "$(command -v codex 2>/dev/null || echo /usr/local/bin/codex)")"
  JOB_PATH="$CODEX_DIR:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
  BRANCH="${CM_GIT_BRANCH:-$(git -C "$ROOT" rev-parse --abbrev-ref HEAD)}"
  REMOTE="${CM_GIT_REMOTE:-origin}"
  mkdir -p "$ROOT/local/logs"
  render() {
    sed -e "s#__ROOT__#$ROOT#g" -e "s#__PATH__#$JOB_PATH#g" -e "s#__BRANCH__#$BRANCH#g" -e "s#__REMOTE__#$REMOTE#g" "$1" > "$2"
    launchctl bootout "gui/$(id -u)" "$2" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$2"
  }
  render ops/com.example.concert-master.season-window.plist.template \
         "$HOME/Library/LaunchAgents/com.example.concert-master.season-window.plist"
  echo "season window installed: October and November at 08:30, closes itself once the season is ready"
  render ops/com.example.concert-master.social.plist.template \
         "$HOME/Library/LaunchAgents/com.example.concert-master.social.plist"
  echo "social posts installed: checks twice a day whether a sent article is published ([social].enabled)"
  SPLIST="$HOME/Library/LaunchAgents/com.example.concert-master.serve.plist"
  sed -e "s#__ROOT__#$ROOT#g" -e "s#__PATH__#$CLAUDE_DIR:$CODEX_DIR:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin#g" \
      ops/com.example.concert-master.serve.plist.template > "$SPLIST"
  launchctl bootout "gui/$(id -u)" "$SPLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$SPLIST"
  echo "viewer installed: http://127.0.0.1:8787 starts at login and restarts if it stops"
fi
echo "next: .venv/bin/cm doctor"
