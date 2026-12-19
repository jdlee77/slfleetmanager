#!/usr/bin/env bash
# Install the Starlink fleet receiver on a Debian, Ubuntu or Raspberry Pi OS machine.
#   sudo ./install.sh
# Creates a first agent token and prints it.
set -euo pipefail
umask 022   # the service user must be able to read what this installs
HERE="$(cd "$(dirname "$0")" && pwd)"
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }

id starlink-receiver &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin starlink-receiver
install -d -m 755 /opt/starlink-receiver
install -m 755 "$HERE/starlink_receiver.py" /opt/starlink-receiver/starlink_receiver.py
install -m 644 "$HERE/starlink_notify.py" /opt/starlink-receiver/starlink_notify.py
install -d -m 755 /opt/starlink-receiver/web
install -m 644 "$HERE"/web/* /opt/starlink-receiver/web/
[[ -f "$HERE/../VERSION" ]] && install -m 644 "$HERE/../VERSION" /opt/starlink-receiver/VERSION
install -d -m 750 -o root -g starlink-receiver /etc/starlink-receiver
if [[ ! -s /etc/starlink-receiver/tokens.txt ]]; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  echo "$TOKEN" > /etc/starlink-receiver/tokens.txt
  chown root:starlink-receiver /etc/starlink-receiver/tokens.txt
  chmod 640 /etc/starlink-receiver/tokens.txt
  echo "Agent token (put this in each agent's config.toml): $TOKEN"
fi
UNIT=/etc/systemd/system/starlink-receiver.service
OLD_HOST=""   # keep the listen address the wizard chose (an update mustn't cut off the dashboard)
[[ -f $UNIT ]] && OLD_HOST="$(grep -oE -- '--host [0-9.]+' "$UNIT" | head -1 | cut -d' ' -f2 || true)"
install -m 644 "$HERE/starlink-receiver.service" "$UNIT"
[[ -n $OLD_HOST ]] && sed -i -E "s/--host [0-9.]+/--host $OLD_HOST/" "$UNIT"
systemctl daemon-reload
systemctl enable --now starlink-receiver.service
echo "Receiver listening on 127.0.0.1:8080. Put HTTPS in front of it (see README)."
echo "For the web dashboard, set a password:"
echo "  python3 /opt/starlink-receiver/starlink_receiver.py hash-password | sudo tee /etc/starlink-receiver/dashboard.pw"
echo "  then: sudo chgrp starlink-receiver /etc/starlink-receiver/dashboard.pw && sudo systemctl restart starlink-receiver"
