#!/usr/bin/env bash
# Build the software update bundle that Pis install from a GitHub release:
#   dist/starlink-fleet-v<VERSION>.tar.gz and its .sha256
#   ./build-bundle.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(tr -d ' \n' <"$HERE/VERSION")"
TAG="v$VERSION"
OUT="${OUT:-$HERE/dist}"
mkdir -p "$OUT"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/starlink-fleet"
(cd "$HERE" && tar cf - --exclude='__pycache__' --exclude='*.pyc' \
  VERSION README.md wizard.sh export-csv.sh setup-single-pi.sh agent receiver incontrol updater) \
  | tar xf - -C "$stage/starlink-fleet"
name="starlink-fleet-$TAG.tar.gz"
# fixed owner and times, so the same source gives the same file
tar -C "$stage" --sort=name --owner=0 --group=0 --numeric-owner --mtime='2026-01-01 00:00Z' -cf - starlink-fleet \
  | gzip -n -9 >"$OUT/$name"
(cd "$OUT" && sha256sum "$name" >"$name.sha256")
echo "Built $OUT/$name ($(du -h "$OUT/$name" | cut -f1))"
