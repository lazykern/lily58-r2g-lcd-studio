#!/bin/sh
# Installs the app-menu launcher and the systemd user services for the studio and the PC companion.
# Nothing is enabled unless you pass --enable-studio / --enable-companion.
#   ./packaging/install.sh [--enable-studio] [--enable-companion] [--udev]
# --udev installs packaging/70-lily58-lcd.rules (needs sudo) so you can open the keyboard without root.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
py=$("$here/python.sh")
"$py" -c "import PIL" 2>/dev/null || echo "warning: $py has no Pillow: run 'uv sync' in $root first" >&2
mkdir -p "$HOME/.config/systemd/user" "$HOME/.local/share/applications"
for unit in "$here/lily58-lcd-studio.service" "$root/companion/lily58-lcd-companion.service"; do
  sed -e "s#@ROOT@#$root#" -e "s#@PY@#$py#" "$unit" > "$HOME/.config/systemd/user/$(basename "$unit")"
done
sed "s#@ROOT@#$root#" "$here/lily58-lcd-studio.desktop" > "$HOME/.local/share/applications/lily58-lcd-studio.desktop"
systemctl --user daemon-reload
for arg in "$@"; do
  case "$arg" in
    --enable-studio) systemctl --user enable --now lily58-lcd-studio.service ;;
    --enable-companion) systemctl --user enable --now lily58-lcd-companion.service ;;
    --udev)
      sudo install -m 644 "$here/70-lily58-lcd.rules" /etc/udev/rules.d/70-lily58-lcd.rules
      sudo udevadm control --reload && sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=tty
      echo "udev rule installed; replug the keyboard" ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done
echo "Installed. Find 'Lily58 LCD Studio' in your app menu."
echo "  studio at login:    systemctl --user enable --now lily58-lcd-studio.service"
echo "  companion at login: systemctl --user enable --now lily58-lcd-companion.service"
