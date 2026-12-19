#!/usr/bin/env bash
# Build the Starlink fleet SD card image: the latest Raspberry Pi OS Lite (64-bit)
# with the agent, receiver, web dashboard and a first-boot setup service added.
#
#   image/build-image.sh                     download the latest Pi OS Lite and build
#   image/build-image.sh --base FILE.img.xz  build from an image you already have
#
# Needs (Debian/Ubuntu): curl xz-utils e2fsprogs mtools python3 python3-pip
# Runs without root: it edits the image file with debugfs and mtools.
# Writes image/out/starlink-fleet-<date>.img.xz, its .sha256, and
# starlink-os-list.json (a Raspberry Pi Imager repository file).
#
# Set RELEASE_URL to where the .img.xz will be downloaded from (for the
# repository file), for example the GitHub release's download address.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
WORK="$HERE/work"
OUT="$HERE/out"
OS_LIST_URL="https://downloads.raspberrypi.com/os_list_imagingutility_v4.json"
OS_NAME="Raspberry Pi OS Lite (64-bit)"
LIB_VERSION="starlink-grpc-core==1.3.1"
PY_VERSION="3.13"   # Python in Raspberry Pi OS Trixie; the bundled wheels must match it
BASE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

for c in curl xz debugfs e2fsck mcopy mdir python3; do
  command -v "$c" >/dev/null || { echo "Missing $c. Install: curl xz-utils e2fsprogs mtools python3 python3-pip" >&2; exit 1; }
done
export MTOOLS_SKIP_CHECK=1
mkdir -p "$WORK" "$OUT"
step() { printf '\n==> %s\n' "$*"; }
in_fs() { grep -q '^Inode' <<<"$(debugfs -R "stat $2" "$1" 2>/dev/null)"; }   # image path -> exists?

# ------------------------------------------------------------------ base image
if [[ -z "$BASE" ]]; then
  step "Finding the latest $OS_NAME"
  curl -fsSL "$OS_LIST_URL" -o "$WORK/os_list.json"
  read -r URL SHA RELEASE < <(python3 - "$WORK/os_list.json" "$OS_NAME" <<'PY'
import json, sys
data, name = json.load(open(sys.argv[1])), sys.argv[2]
def walk(items):
    for o in items:
        if o.get("name") == name and o.get("url"):
            return o
        found = walk(o.get("subitems", []))
        if found:
            return found
o = walk(data["os_list"])
if not o:
    sys.exit(f"{name} not found in the Raspberry Pi OS list")
print(o["url"], o["extract_sha256"], o["release_date"])
PY
)
  BASE="$WORK/$(basename "$URL")"
  if [[ ! -s "$BASE" ]]; then
    step "Downloading $(basename "$URL")"
    curl -fsSL --retry 3 -o "$BASE.part" "$URL"
    mv "$BASE.part" "$BASE"
  fi
else
  SHA="" RELEASE="$(date +%F)"
fi

step "Unpacking the base image"
IMG="$WORK/starlink.img"
xz -dc -T0 "$BASE" >"$IMG"
if [[ -n "$SHA" ]]; then
  echo "$SHA  $IMG" | sha256sum -c --quiet - || { echo "The base image's checksum doesn't match." >&2; exit 1; }
  echo "    Checksum OK"
fi

read -r BOOT_START ROOT_START ROOT_SECTORS < <(python3 - "$IMG" <<'PY'
import struct, sys
mbr = open(sys.argv[1], "rb").read(512)
parts = []
for i in range(4):
    e = mbr[446 + 16 * i: 462 + 16 * i]
    if e[4]:
        parts.append((e[4],) + struct.unpack("<II", e[8:16]))
boot = next(p for p in parts if p[0] in (0x0b, 0x0c))
root = next(p for p in parts if p[0] == 0x83)
print(boot[1], root[1], root[2])
PY
)
echo "    Boot partition at sector $BOOT_START, root at $ROOT_START"

# ------------------------------------------------------------------ package
step "Collecting the Starlink package and Python wheels for Python $PY_VERSION (aarch64)"
STAGE="$WORK/stage"
rm -rf "$STAGE"
mkdir -p "$STAGE/opt/starlink-setup"
(cd "$REPO" && tar cf - --exclude='__pycache__' wizard.sh export-csv.sh setup-single-pi.sh README.md agent receiver incontrol updater VERSION) \
  | tar xf - -C "$STAGE/opt/starlink-setup"
python3 -m pip download -q -d "$STAGE/opt/starlink-setup/wheels" --only-binary=:all: \
  --platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64 \
  --python-version "$PY_VERSION" --implementation cp "$LIB_VERSION"
ls "$STAGE/opt/starlink-setup/wheels" | sed 's/^/    /'
install -D -m 755 "$HERE/rootfs/starlink-firstboot" "$STAGE/usr/local/sbin/starlink-firstboot"
install -D -m 755 "$HERE/rootfs/starlink-status" "$STAGE/usr/local/sbin/starlink-status"
install -D -m 644 "$HERE/rootfs/starlink-firstboot.service" "$STAGE/etc/systemd/system/starlink-firstboot.service"
install -D -m 644 "$HERE/rootfs/starlink-login.sh" "$STAGE/etc/profile.d/starlink.sh"
find "$STAGE/opt/starlink-setup" -type d -exec chmod 755 {} + -o -type f -exec chmod go+r,go-w {} +

# ------------------------------------------------------------------ root file system
step "Adding the files to the root file system"
ROOTFS="$WORK/root.ext4"
dd if="$IMG" of="$ROOTFS" bs=512 skip="$ROOT_START" count="$ROOT_SECTORS" status=none
SCRIPT="$WORK/debugfs.cmd"
: >"$SCRIPT"
(cd "$STAGE" && find . -mindepth 1 -type d | sort) | while read -r d; do
  d="${d#.}"
  in_fs "$ROOTFS" "$d" || echo "mkdir $d" >>"$SCRIPT"
done
(cd "$STAGE" && find . -type f | sort) | while read -r f; do
  f="${f#.}"
  echo "rm $f" >>"$SCRIPT"            # replace if it already exists (harmless if not)
  echo "write $STAGE$f $f" >>"$SCRIPT"
done
echo "symlink /etc/systemd/system/multi-user.target.wants/starlink-firstboot.service /etc/systemd/system/starlink-firstboot.service" >>"$SCRIPT"
debugfs -w -f "$SCRIPT" "$ROOTFS" >"$WORK/debugfs.log" 2>&1
if grep -E 'Could not|Ext2 file|No such file|error' "$WORK/debugfs.log" | grep -v 'File not found by ext2_lookup' ; then
  echo "debugfs reported errors (see $WORK/debugfs.log)" >&2; exit 1
fi
e2fsck -fy "$ROOTFS" >"$WORK/e2fsck.log" 2>&1 || [[ $? -le 1 ]] || { cat "$WORK/e2fsck.log" >&2; exit 1; }
e2fsck -fn "$ROOTFS" >/dev/null 2>&1 || { echo "The root file system check failed." >&2; exit 1; }
for p in /opt/starlink-setup/wizard.sh /usr/local/sbin/starlink-firstboot /etc/systemd/system/multi-user.target.wants/starlink-firstboot.service; do
  in_fs "$ROOTFS" "$p" || { echo "Missing $p in the image" >&2; exit 1; }
done
dd if="$ROOTFS" of="$IMG" bs=512 seek="$ROOT_START" conv=notrunc status=none
rm -f "$ROOTFS"

# ------------------------------------------------------------------ boot partition
step "Adding starlink.txt to the boot partition"
sed 's/$/\r/' "$HERE/bootfs/starlink.txt" >"$WORK/starlink.txt"
mcopy -o -i "$IMG@@$((BOOT_START * 512))" "$WORK/starlink.txt" ::/starlink.txt
mdir -i "$IMG@@$((BOOT_START * 512))" ::/starlink.txt >/dev/null

# ------------------------------------------------------------------ output
NAME="starlink-fleet-$RELEASE"
step "Compressing $NAME.img.xz (takes a few minutes)"
EXTRACT_SIZE="$(stat -c %s "$IMG")"
EXTRACT_SHA="$(sha256sum "$IMG" | cut -d' ' -f1)"
xz -T0 -6 -c "$IMG" >"$OUT/$NAME.img.xz"
rm -f "$IMG"
(cd "$OUT" && sha256sum "$NAME.img.xz" >"$NAME.img.xz.sha256")
DL_SIZE="$(stat -c %s "$OUT/$NAME.img.xz")"
DL_SHA="$(cut -d' ' -f1 "$OUT/$NAME.img.xz.sha256")"
python3 - "$OUT/starlink-os-list.json" <<PY
import json, sys
url = "${RELEASE_URL:-https://example.invalid/replace-with-download-address}".rstrip("/") + "/$NAME.img.xz"
entry = {
    "name": "Starlink Fleet (Raspberry Pi OS Lite 64-bit)",
    "description": "Raspberry Pi OS Lite with the Starlink agent, receiver and web dashboard. Edit starlink.txt on the card before first boot.",
    "url": url,
    "icon": "https://downloads.raspberrypi.com/raspios_lite_arm64/Raspberry_Pi_OS_(64-bit).png",
    "release_date": "$RELEASE",
    "extract_size": $EXTRACT_SIZE,
    "extract_sha256": "$EXTRACT_SHA",
    "image_download_size": $DL_SIZE,
    "image_download_sha256": "$DL_SHA",
    "devices": ["pi5-64bit", "pi4-64bit", "pi3-64bit"],
    "init_format": "cloudinit-rpi",
}
json.dump({"os_list": [entry]}, open(sys.argv[1], "w"), indent=2)
PY
step "Done"
ls -la "$OUT"
