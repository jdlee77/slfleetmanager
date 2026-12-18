#!/usr/bin/env bash
# Build dist/starlink-setup.sh: one file that contains this whole package
# and starts the setup wizard when run.
#   ./build-installer.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/dist/starlink-setup.sh"
mkdir -p "$HERE/dist"

payload="$(mktemp)"
trap 'rm -f "$payload"' EXIT
tar -C "$(dirname "$HERE")" -czf "$payload" \
  --exclude='__pycache__' --exclude='dist' --exclude='*.pyc' "$(basename "$HERE")"

cat >"$OUT" <<'HEADER'
#!/usr/bin/env bash
# Starlink fleet monitoring: one-file installer.
#
#   sudo bash starlink-setup.sh
#
# Unpacks the agent, receiver and setup wizard, then starts the wizard.
# Everything the wizard needs is inside this file (below the __PAYLOAD__ line).
set -euo pipefail
if [[ $EUID -ne 0 && "${DRY_RUN:-0}" != 1 ]]; then
  echo "Run with sudo:  sudo bash $0" >&2
  exit 1
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
line="$(awk '/^__PAYLOAD__$/ {print NR + 1; exit}' "$0")"
tail -n +"$line" "$0" | base64 -d | tar -xzf - -C "$work"
bash "$work/starlink-agent/wizard.sh" "$@"
exit $?
__PAYLOAD__
HEADER
base64 "$payload" >>"$OUT"
chmod +x "$OUT"
echo "Built $OUT ($(du -h "$OUT" | cut -f1))"
