#!/usr/bin/env bash
# Save the receiver's four dashboard files to a folder.
#   sudo ./export-csv.sh ~/fleet-export
set -euo pipefail
OUT="${1:-./fleet-export}"
RECEIVER="${RECEIVER:-http://127.0.0.1:8080}"
TOKEN="$(awk '!/^#/ && NF {print; exit}' /etc/starlink-receiver/tokens.txt)"
mkdir -p "$OUT"
for f in terminals hourly outages events; do
  curl -fsS -H "Authorization: Bearer $TOKEN" "$RECEIVER/v1/$f.csv" -o "$OUT/$f.csv"
  echo "$OUT/$f.csv  ($(($(wc -l < "$OUT/$f.csv") - 1)) rows)"
done
[[ -n "${SUDO_USER:-}" ]] && chown -R "$SUDO_USER": "$OUT" || true
