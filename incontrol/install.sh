#!/usr/bin/env bash
# Install the Peplink InControl connector (usually on the receiver Pi).
#
#   sudo ./install.sh     install or upgrade; then edit the config and start it
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/starlink-incontrol
CONF=/etc/starlink-incontrol
USER_NAME=starlink-incontrol

[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
python3 -c 'import sys, tomllib; sys.exit(sys.version_info < (3, 11))' 2>/dev/null \
  || { echo "Needs Python 3.11 or later." >&2; exit 1; }

echo "==> Creating service user"
id "$USER_NAME" &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin "$USER_NAME"

echo "==> Installing connector to $APP"
install -d -m 755 "$APP"
install -m 755 "$HERE/starlink_incontrol.py" "$APP/starlink_incontrol.py"
ln -sf "$APP/starlink_incontrol.py" /usr/local/bin/starlink-incontrol

echo "==> Configuration in $CONF"
install -d -m 750 -o root -g "$USER_NAME" "$CONF"
if [[ ! -f "$CONF/config.toml" ]]; then
  install -m 640 -o root -g "$USER_NAME" "$HERE/config.example.toml" "$CONF/config.toml"
  # Fill in a receiver token when the receiver is on this Pi
  TOK=/etc/starlink-receiver/tokens.txt
  if [[ -r $TOK ]]; then
    t="$(grep -v '^\s*#' "$TOK" | awk 'NF{print $1; exit}')"
    [[ -n $t ]] && sed -i "/^\[receiver\]/,\$ s|^token = .*|token = \"$t\"|" "$CONF/config.toml" \
      && echo "    Using a receiver token from $TOK"
  fi
fi

install -m 644 "$HERE/starlink-incontrol.service" /etc/systemd/system/starlink-incontrol.service
systemctl daemon-reload

if grep -q CHANGE_ME "$CONF/config.toml"; then
  cat <<MSG

Next:
  1. In InControl 2: Account Information -> Client Application -> New Client.
  2. sudo nano $CONF/config.toml     (fill in every CHANGE_ME)
  3. sudo -u $USER_NAME starlink-incontrol --discover /tmp/ic.json   (check what InControl reports)
  4. sudo systemctl enable --now starlink-incontrol
MSG
else
  systemctl enable starlink-incontrol >/dev/null 2>&1 || true
  systemctl restart starlink-incontrol
  echo "==> Restarted starlink-incontrol"
fi
