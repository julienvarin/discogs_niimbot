#!/bin/bash
# Executable inside "Discogs Labels.app" (build_app.sh fills in __REPO__).
#
# Click the icon: if the app is already running, reopen its page; otherwise
# ask for the Discogs token on first use, start print_labels_api.py --app in
# the background, and report startup errors in a dialog. The launcher itself
# exits right away, so the Dock icon is a plain launcher.

REPO="__REPO__"
STATE="$HOME/.discogs_niimbot_app"
LOG="$HOME/Library/Logs/DiscogsLabels.log"
TOKEN_FILE="$HOME/.discogs_token"

alert() {
  /usr/bin/osascript -e "display alert \"Discogs Labels\" message \"$1\" as critical" >/dev/null 2>&1
}

open_page() {
  if [[ -d "/Applications/Google Chrome.app" && "${DISCOGS_APP_BROWSER:-chrome}" == "chrome" ]]; then
    /usr/bin/open -na "Google Chrome" --args --app="$1"
  else
    /usr/bin/open "$1"
  fi
}

if [[ ! -d "$REPO" ]]; then
  alert "Can't find the project folder at $REPO. Re-run macos/build_app.sh."
  exit 1
fi

# Already running → just bring the page back
if [[ -f "$STATE" ]]; then
  read -r PID URL < "$STATE"
  if [[ -n "${PID:-}" ]] && kill -0 "$PID" 2>/dev/null; then
    open_page "$URL"
    exit 0
  fi
fi

# First run: ask for the Discogs token
if [[ ! -s "$TOKEN_FILE" ]]; then
  TOKEN=$(/usr/bin/osascript -e 'text returned of (display dialog "Paste your Discogs personal token.\n\nCreate one at discogs.com/settings/developers (Generate new token)." default answer "" with title "Discogs Labels" with hidden answer)' 2>/dev/null) || exit 0
  TOKEN="$(echo "$TOKEN" | tr -d '[:space:]')"
  [[ -n "$TOKEN" ]] || exit 0
  umask 077
  printf '%s' "$TOKEN" > "$TOKEN_FILE"
fi

# Python: the project's venv first, then common installs (Finder apps get a minimal PATH)
PY=""
for c in "$REPO/venv/bin/python3" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [[ -x "$c" ]]; then PY="$c"; break; fi
done
if [[ -z "$PY" ]]; then
  alert "No Python 3 found. Create the venv in $REPO (see README)."
  exit 1
fi

mkdir -p "$(dirname "$LOG")"
cd "$REPO" || exit 1
{ echo; echo "=== $(date) ==="; } >> "$LOG"
nohup "$PY" print_labels_api.py --app >> "$LOG" 2>&1 &
CHILD=$!

# Wait for the server to come up (it opens the page itself); report early crashes
for _ in $(seq 1 60); do
  if ! kill -0 "$CHILD" 2>/dev/null; then
    MSG=$(tail -n 4 "$LOG" | tr '"' "'" | tr '\n' ' ')
    alert "It stopped while starting: $MSG  (Full log: ~/Library/Logs/DiscogsLabels.log)"
    exit 1
  fi
  if [[ -f "$STATE" ]] && read -r PID _ < "$STATE" && [[ "$PID" == "$CHILD" ]]; then
    exit 0
  fi
  sleep 0.5
done
exit 0
