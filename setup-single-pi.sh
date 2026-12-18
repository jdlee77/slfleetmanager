#!/usr/bin/env bash
# Install the receiver and the agent on one Raspberry Pi 5 and connect them.
#
#   sudo ./setup-single-pi.sh --site "Home" --region "Central" --dish-name "Gen2"
#
# Safe to run again: it keeps the existing token, database and settings you
# didn't pass on the command line.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SITE="" REGION="" DISH=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --site) SITE="$2"; shift 2 ;;
    --region) REGION="$2"; shift 2 ;;
    --dish-name) DISH="$2"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }

CONF=/etc/starlink-agent/config.toml
TOKENS=/etc/starlink-receiver/tokens.txt

echo "######## Receiver"
"$HERE/receiver/install.sh"
TOKEN="$(awk '!/^#/ && NF {print; exit}' "$TOKENS")"

echo
echo "######## Agent"
"$HERE/agent/install.sh"

echo
echo "######## Connecting agent to the local receiver"
python3 - "$CONF" "$TOKEN" "$SITE" "$REGION" "$DISH" <<'EOF'
import re, sys
path, token, site, region, dish = sys.argv[1:]
s = open(path).read()
def setkey(s, key, value):
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    return re.sub(rf'(?m)^{key}\s*=.*$', f'{key} = "{value}"', s, count=1)
s = setkey(s, "receiver_url", "http://127.0.0.1:8080/v1/readings")
s = setkey(s, "token", token)
if site: s = setkey(s, "site", site)
if region: s = setkey(s, "region", region)
if dish: s = re.sub(r'(?m)(\[\[dish\]\]\s*\nname\s*=\s*)".*?"', lambda m: m.group(1) + '"' + dish.replace('"', '') + '"', s, count=1)
open(path, "w").write(s)
EOF
systemctl restart starlink-agent.service

echo
echo "######## Checking"
sleep 3
systemctl --no-pager --lines=0 status starlink-receiver.service starlink-agent.service | grep -E '●|Active:' || true
echo
echo "Dish reading:"
sudo -u starlink-agent /opt/starlink-agent/venv/bin/python /opt/starlink-agent/starlink_agent.py --config "$CONF" --once \
  | grep -E '"(dish_name|reachable|terminal_id|state|software_version|latency_ms)"' || true
echo
echo "Done. Readings reach the receiver every 60 seconds."
echo "Export the dashboard files:  sudo $HERE/export-csv.sh ~/fleet-export"
echo "Follow the logs:             journalctl -u starlink-agent -u starlink-receiver -f"
