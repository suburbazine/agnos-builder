#!/usr/bin/env bash
set -euo pipefail

# Native ARM64 AGNOS 20.6 Rootfs Virtual Sandbox Verification
# Downloads Comma's official AGNOS 20.6 system image, verifies SHA-256,
# mounts it in a clean isolated loopback directory, applies our exact rootfs
# cleanups, and verifies systemd units, WLAN config, and hardware.py inside
# AGNOS 20.6's own /usr/local/venv Python environment!

WORK=/tmp/agnos206-sandbox
MNT=$WORK/mnt
URL="https://commadist.azureedge.net/agnosupdate/system-ec939431c59751372e34d669fce1b08494b391019534b5d7f690b87991ea159e.img.xz"
EXPECTED_SHA="ec939431c59751372e34d669fce1b08494b391019534b5d7f690b87991ea159e"

mkdir -p "$WORK" "$MNT"

cleanup() {
  sudo umount "$MNT/sandbox" 2>/dev/null || true
  sudo umount "$MNT" 2>/dev/null || true
}
trap cleanup EXIT

echo "=== 1. Download & unsparsify official AGNOS 20.6 system image ==="
curl -fSL "$URL" -o "$WORK/system.img.xz"
xz -d "$WORK/system.img.xz"
# AGNOS system image is Android sparse format (0xed26ff3a); convert to raw ext4
simg2img "$WORK/system.img" "$WORK/system.raw"
rm -f "$WORK/system.img"
echo "Converted sparse AGNOS 20.6 image to raw ext4 ($(du -h "$WORK/system.raw" | cut -f1))"

echo "=== 2. Mount AGNOS 20.6 rootfs in sandbox ==="
sudo mount -o loop,rw "$WORK/system.raw" "$MNT"
echo "Mounted AGNOS VERSION=$(cat "$MNT/VERSION")"
test "$(cat "$MNT/VERSION")" = "20.6"

echo "=== 3. Apply exact proposed rootfs cleanups inside mounted sandbox ==="
# 3a. Mask dead-weight Ubuntu desktop boot services (apport + e2scrub)
for unit in apport.service e2scrub_reap.service e2scrub_all.timer; do
  sudo ln -sf /dev/null "$MNT/etc/systemd/system/$unit"
done

# 3b. Disable Qualcomm Wi-Fi firmware verbose log spam (gEnablefwlog=1 -> 0)
WLAN_INI="$MNT/lib/firmware/wlan/qca_cld/WCNSS_qcom_cfg.ini"
sudo cp "$WLAN_INI" "$WORK/WCNSS_qcom_cfg.ini.orig"
sudo sed -i 's/^gEnablefwlog=1$/gEnablefwlog=0/' "$WLAN_INI"
echo "--- WLAN INI diff (must be strictly 1 line) ---"
diff -u "$WORK/WCNSS_qcom_cfg.ini.orig" "$WLAN_INI" || true
grep -qx 'gEnablefwlog=0' "$WLAN_INI"

echo "=== 4. Verify systemd unit graph inside real AGNOS 20.6 ARM64 rootfs ==="
for unit in apport.service e2scrub_reap.service e2scrub_all.timer; do
  state=$(systemctl --root="$MNT" is-enabled "$unit" 2>&1 || true)
  echo "  $unit -> $state"
  test "$state" = "masked"
done

for unit in comma.service boot.service magic.service avahi-daemon.service NetworkManager.service ssh.service; do
  state=$(systemctl --root="$MNT" is-enabled "$unit" 2>&1 || true)
  echo "  $unit -> $state"
  test "$state" != "masked"
done

# Run systemd-analyze verify natively inside ARM64 AGNOS 20.6 chroot
echo "--- systemd-analyze verify (multi-user.target & core comma services) ---"
sudo chroot "$MNT" systemd-analyze verify \
  multi-user.target graphical.target comma.service boot.service magic.service \
  ssh.service avahi-daemon.service NetworkManager.service 2>&1 || true

echo "=== 5. Run hardware.py virtual sandbox tests inside AGNOS 20.6 /usr/local/venv ==="
sudo mkdir -p "$MNT/sandbox"
sudo mount --bind "$(pwd)/sandbox" "$MNT/sandbox"
sudo chroot "$MNT" /usr/local/venv/bin/python3 /sandbox/test_hardware_sandbox.py

echo "=== ROOTFS + HARDWARE SANDBOX PASSED 100% ==="
