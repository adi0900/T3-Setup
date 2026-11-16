#!/bin/sh
# Open a sign-in link in a PRIVATE window, so the browser doesn't reuse the account you're already signed in to.
url="$1"
for app in "Google Chrome" "Brave Browser" "Microsoft Edge" "Arc" "Comet" "Chromium"; do
  if [ -d "/Applications/$app.app" ] || [ -d "$HOME/Applications/$app.app" ]; then
    flag="--incognito"; [ "$app" = "Microsoft Edge" ] && flag="--inprivate"
    open -na "$app" --args $flag "$url" && exit 0
  fi
done
if [ -d "/Applications/Firefox.app" ]; then open -na Firefox --args -private-window "$url" && exit 0; fi
# Safari has no command for private windows: open normally and explain.
open "$url"
osascript -e 'display notification "If Safari signs you in to the wrong account: File > New Private Window, then paste the link from Terminal." with title "cswitch"' >/dev/null 2>&1
