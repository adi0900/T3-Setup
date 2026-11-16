#!/bin/bash
# cswitch installer: automatic Claude account switching for T3 Code on macOS.
#   curl -fsSL https://raw.githubusercontent.com/adi0900/T3-Setup/main/install.sh | bash
# Safe to run again at any time: finished steps are skipped.
set -uo pipefail

REPO_RAW="${CSWITCH_RAW:-https://raw.githubusercontent.com/adi0900/T3-Setup/main}"
APP="$HOME/Library/Application Support/ClaudeSwitch"
BIN="$HOME/.local/bin"
LABEL="com.cswitch.watch"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

TTY=0; { : </dev/tty; } 2>/dev/null && TTY=1
b() { printf "\n\033[1m%s\033[0m\n" "$*"; }
ok() { printf "  ✓ %s\n" "$*"; }
stop() { printf "\n  ✗ %s\n\n" "$*"; exit 1; }
# Ask a yes/no question on the keyboard (works even when piped from curl). No keyboard → "no".
# ask "question" Y|N  (second arg = answer when you just press Enter)
ask() { local a=""; [ $TTY = 1 ] || return 1; printf "  %s " "$1"; read -r a </dev/tty || return 1; a="${a:-$2}"; [[ "$a" =~ ^[Yy] ]]; }
run_tty() { if [ $TTY = 1 ]; then "$@" </dev/tty; else "$@" </dev/null; fi; }

b "1/6  Checking this Mac"
[ "$(uname)" = "Darwin" ] || stop "cswitch only works on macOS."
command -v python3 >/dev/null && python3 -c 1 2>/dev/null || stop "Python 3 is missing. Run:  xcode-select --install   then run this installer again."
[ -f "$HOME/.t3/userdata/settings.json" ] && [ -x "$HOME/.t3/bin/t3" ] \
  || stop "T3 Code isn't set up yet. Download it from https://t3.codes, open it once, then run this installer again."
ok "macOS, Python 3 and T3 Code found"

b "2/6  Claude Code"
export PATH="$BIN:$PATH"
if ! command -v claude >/dev/null; then
  echo "  Installing Claude Code (Anthropic's official installer)…"
  curl -fsSL https://claude.ai/install.sh | bash >/dev/null || stop "Couldn't install Claude Code. See https://claude.com/claude-code"
fi
ok "Claude Code installed"

b "3/6  Installing cswitch"
mkdir -p "$APP" "$BIN"
for f in cswitch.py open_private.sh; do
  if [ -f "$(dirname "$0")/$f" ] && [ "${CSWITCH_LOCAL:-}" = 1 ]; then cp "$(dirname "$0")/$f" "$APP/$f.new"
  else curl -fsSL "$REPO_RAW/$f" -o "$APP/$f.new" || stop "Couldn't download $f. Check your internet connection."; fi
  mv "$APP/$f.new" "$APP/$f"
done
mv -f "$APP/cswitch.py" "$APP/claude_switch.py"; chmod +x "$APP/claude_switch.py" "$APP/open_private.sh"
ln -sf "$APP/claude_switch.py" "$BIN/cswitch"
grep -qs '.local/bin' "$HOME/.zshrc" || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.zshrc"
ok "cswitch command installed"

b "4/6  Your Claude accounts"
CS="$APP/claude_switch.py"
accounts() { python3 -c "import json;print(len(json.load(open('$APP/state.json'))['accounts']))" 2>/dev/null || echo 0; }
if ! python3 "$CS" init >/dev/null 2>&1; then
  echo "  Sign in with your FIRST Claude account (a browser window will open)."
  [ $TTY = 1 ] || stop "Sign-in needs you. In the Terminal app run:  claude auth login   then run this installer again."
  run_tty claude auth login || stop "Sign-in didn't finish. Run this installer again."
  python3 "$CS" init || stop "Couldn't register your first account."
fi
ok "Claude 1: $(python3 -c "import json;print(json.load(open('$APP/state.json'))['accounts']['main'].get('email'))")"
n=$(accounts)
if [ "$n" -lt 2 ]; then
  if ask "Add your SECOND Claude account now? [Y/n]" Y; then
    run_tty python3 "$CS" login "acct2" || echo "  (skipped, you can run later:  cswitch login acct2)"
  fi
fi
n=$(accounts); k=$((n + 1))
while [ "$n" -ge 2 ]; do
  ask "Add another Claude account? [y/N]" N || break
  run_tty python3 "$CS" login "acct$k" || break
  n=$(accounts); k=$((n + 1))
done
n=$(accounts)
[ "$n" -ge 2 ] && ok "$n accounts ready" || echo "  ! Only 1 account so far. Add one later with:  cswitch login acct2"

b "5/6  Background job (runs only while T3 is open)"
PY="$(command -v python3)"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$CS</string><string>watch</string></array>
  <key>RunAtLoad</key><true/>
  <key>WatchPaths</key><array><string>$HOME/.t3/userdata/server-runtime.json</string></array>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>15</integer>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$APP/launchd.out</string>
  <key>StandardErrorPath</key><string>$APP/launchd.err</string>
</dict></plist>
EOF
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST" || stop "Couldn't start the background job."
ok "running: starts when T3 opens, stops when T3 quits"

b "6/6  Let cswitch move threads that are already open"
if security find-generic-password -s claude-switch-t3 >/dev/null 2>&1; then ok "already approved"
elif [ $TTY = 1 ]; then
  echo "  A T3 page will open in your browser: click Approve and choose Full access."
  python3 "$CS" connect || echo "  ! Not approved. Run later:  cswitch connect"
else echo "  ! Run this in Terminal to finish:  cswitch connect"; fi

b "Done 🎉"
python3 "$CS" status 2>/dev/null | head -8
cat <<'EOF'

  You don't need to do anything else. While T3 is open, cswitch checks every 2 minutes and
  moves your work to another account before one runs out.

  Useful commands (open a NEW Terminal window first):
    cswitch status            see every account's usage
    cswitch login acct3       add another account
    cswitch uninstall         remove cswitch
EOF
