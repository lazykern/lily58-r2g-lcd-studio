#!/bin/sh
# Start the studio (via its systemd user service if installed, else directly) and open it in the browser.
root=$(cd "$(dirname "$0")/.." && pwd)
if ! systemctl --user start lily58-lcd-studio.service 2>/dev/null; then
  (cd "$root" && nohup python3 studio/server.py >/dev/null 2>&1 &)
fi
for _ in 1 2 3 4 5 6 7 8 9 10; do
  python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8765/api/meta', timeout=1)" 2>/dev/null && break
  sleep 0.5
done
exec xdg-open http://127.0.0.1:8765
