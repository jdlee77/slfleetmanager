#!/usr/bin/env bash
# Install the Starlink field agent on a Raspberry Pi (5, 4, 3 or Zero 2 W)
# running Raspberry Pi OS (Bookworm or later, 64-bit).
#
#   sudo ./install.sh              install or upgrade
#   sudo ./install.sh --readonly   also make the SD card read-only (run last,
#                                  after config.toml is final; needs a reboot)
set -euo pipefail
umask 022   # the service user must be able to read what this installs

HERE="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/starlink-agent
CONF=/etc/starlink-agent
USER_NAME=starlink-agent
LIB_VERSION="starlink-grpc-core==1.3.1"   # the version this agent was written against
# Prebuilt wheels for an offline install (the SD card image ships them here)
WHEELS="${STARLINK_WHEELS:-$HERE/../wheels}"

[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
[[ "$(uname -m)" == "aarch64" ]] || echo "Warning: expected a 64-bit OS (aarch64), found $(uname -m)." >&2

if python3 -c 'import venv, ensurepip' 2>/dev/null; then
  echo "==> Python and venv already installed"
else
  echo "==> Installing system packages"
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv >/dev/null
fi

echo "==> Creating service user"
id "$USER_NAME" &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin "$USER_NAME"

echo "==> Installing agent to $APP"
install -d -m 755 "$APP"
install -m 755 "$HERE/starlink_agent.py" "$APP/starlink_agent.py"
[[ -d "$APP/venv" ]] || python3 -m venv "$APP/venv"
if compgen -G "$WHEELS/starlink_grpc_core-*.whl" >/dev/null; then
  echo "    Using the bundled packages in $WHEELS (no internet needed)"
  "$APP/venv/bin/pip" install -q --no-index --find-links "$WHEELS" "$LIB_VERSION"
else
  "$APP/venv/bin/pip" install -q --upgrade pip
  "$APP/venv/bin/pip" install -q "$LIB_VERSION"
fi

echo "==> Configuration in $CONF"
install -d -m 750 -o root -g "$USER_NAME" "$CONF"
if [[ ! -f "$CONF/config.toml" ]]; then
  install -m 640 -o root -g "$USER_NAME" "$HERE/config.example.toml" "$CONF/config.toml"
  echo "    Created $CONF/config.toml from the example. Edit it before starting."
fi

echo "==> Hardware watchdog (reboots the Pi if the whole system hangs)"
if [[ -e /dev/watchdog ]]; then
  install -d /etc/systemd/system.conf.d
  cat > /etc/systemd/system.conf.d/10-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
EOF
  systemctl daemon-reexec
else
  echo "    /dev/watchdog not found; skipping. Add 'dtparam=watchdog=on' to /boot/firmware/config.txt and reboot."
fi

echo "==> Keeping logs small"
install -d /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/10-starlink-agent.conf <<'EOF'
[Journal]
SystemMaxUse=50M
RuntimeMaxUse=30M
EOF
systemctl restart systemd-journald

echo "==> Installing systemd service"
install -m 644 "$HERE/starlink-agent.service" /etc/systemd/system/starlink-agent.service
systemctl daemon-reload
systemctl enable starlink-agent.service >/dev/null

if grep -q 'token = "CHANGE-ME"' "$CONF/config.toml"; then
  echo
  echo "Installed, not started: set receiver_url, token and site in $CONF/config.toml, then run:"
  echo "    sudo systemctl start starlink-agent"
else
  systemctl restart starlink-agent.service
  echo "Agent restarted."
fi

echo
echo "Check the dish connection:  sudo -u $USER_NAME $APP/venv/bin/python $APP/starlink_agent.py --config $CONF/config.toml --once"
echo "Follow the logs:            journalctl -u starlink-agent -f"

if [[ "${1:-}" == "--readonly" ]]; then
  echo
  echo "==> Making the SD card read-only (overlay file system)"
  if grep -q '^spool_path' "$CONF/config.toml"; then
    sed -i 's/^spool_path/# spool_path/' "$CONF/config.toml"
    echo "    Turned off the on-disk queue (spool_path); readings queue in memory instead."
  fi
  install -d /etc/systemd/journald.conf.d
  printf '[Journal]\nStorage=volatile\n' > /etc/systemd/journald.conf.d/20-volatile.conf
  raspi-config nonint do_overlayfs 0
  echo "    Done. Reboot to apply. To change settings later: sudo raspi-config nonint do_overlayfs 1, reboot, edit, then re-enable."
fi
