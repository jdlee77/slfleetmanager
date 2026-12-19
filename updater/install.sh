#!/usr/bin/env bash
# Install the software updater on a Starlink fleet Pi.
#   sudo ./install.sh              install, keeping any existing settings
#   sudo ./install.sh --upgrade    used by the updater itself: no first check
# A private repository needs a read-only GitHub token:
#   sudo starlink-update set-token      (paste it, then Enter)
set -euo pipefail
umask 022
HERE="$(cd "$(dirname "$0")" && pwd)"
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }

install -m 755 "$HERE/starlink-update" /usr/local/sbin/starlink-update
for u in starlink-update.service starlink-update.path starlink-update-check.service starlink-update-check.timer; do
  install -m 644 "$HERE/$u" "/etc/systemd/system/$u"
done
install -d -m 700 /etc/starlink-update
[[ -f /etc/starlink-update/config.toml ]] || install -m 600 "$HERE/config.example.toml" /etc/starlink-update/config.toml
install -d -m 755 /var/lib/starlink-update
if [[ -f "$HERE/../VERSION" && ! -f /opt/starlink-setup/VERSION && -d /opt/starlink-setup ]]; then
  install -m 644 "$HERE/../VERSION" /opt/starlink-setup/VERSION
fi
systemctl daemon-reload
systemctl enable --now starlink-update.path starlink-update-check.timer >/dev/null 2>&1 || true
# pick up new watched paths (v0.5 adds the agent's request file); a running update isn't affected
systemctl restart starlink-update.path >/dev/null 2>&1 || true
if [[ "${1:-}" != --upgrade ]]; then
  echo "Updater installed. It checks GitHub daily; the dashboard's Admin page shows the result."
  /usr/local/sbin/starlink-update check || echo "(First check failed; see the message above. A private repository needs: sudo starlink-update set-token)"
fi
