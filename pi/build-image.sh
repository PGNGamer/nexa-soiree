#!/bin/bash
# Builds the Soirée image for a Raspberry Pi 5.
#
#   sudo pi/build-image.sh OUT_FOLDER [compress]
#
# Run on an ARM64 Linux computer (GitHub's ARM runners are). It takes the
# official Raspberry Pi OS Lite image, puts Soirée in it, checks that the home
# screen opens, and leaves OUT_FOLDER/soiree-pi5.img (.xz with "compress").
set -euo pipefail
out=$(realpath -m "${1:-out}"); compress=${2:-}
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d /var/tmp/soiree-pi.XXXXXX); root=$work/root
mkdir -p "$out" "$root"
[ "$(uname -m)" = aarch64 ] || { echo "This needs an ARM64 computer."; exit 1; }

# --- The official image, checked against its published fingerprint ---------------
url=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://downloads.raspberrypi.com/raspios_lite_arm64_latest)
echo "BASE IMAGE $url"
curl -fL --retry 3 -o "$work/base.img.xz" "$url"
want=$(curl -fsSL "$url.sha256" | cut -d' ' -f1)
have=$(sha256sum "$work/base.img.xz" | cut -d' ' -f1)
[ -n "$want" ] && [ "$want" = "$have" ] || { echo "The download doesn't match its fingerprint."; exit 1; }
xz -d -T0 "$work/base.img.xz"
img=$work/base.img

# --- Room for Soirée ---------------------------------------------------------------
truncate -s +4G "$img"
parted -s "$img" resizepart 2 100%
loop=$(losetup -fP --show "$img")
cleanup() {
    for m in tmp run dev/shm dev/pts dev proc sys boot/firmware ""; do mountpoint -q "$root/$m" && umount -l "$root/$m"; done
    losetup -d "$loop" 2>/dev/null || true
}
trap cleanup EXIT
e2fsck -fy "${loop}p2" > /dev/null || true
resize2fs "${loop}p2" > /dev/null
mount "${loop}p2" "$root"
mount "${loop}p1" "$root/boot/firmware"

# --- Soirée's own files: the same ones the PC image uses -----------------------------
sys=$here/system_files
mkdir -p "$root/usr/lib/nokaze" "$root/usr/libexec/nokaze" "$root/etc/nokaze" "$root/usr/share/plymouth/themes" \
         "$root/usr/share/wireplumber/wireplumber.conf.d" "$root/usr/lib/systemd/user" "$root/etc/plymouth"
cp -a "$sys/usr/lib/nokaze/." "$root/usr/lib/nokaze/"
find "$root/usr/lib/nokaze" -name __pycache__ -prune -exec rm -rf {} +
install -m755 "$sys/usr/bin/nokaze-ctl" "$sys/usr/bin/nokaze-session" "$root/usr/bin/"
install -m644 "$sys/etc/nokaze/sway.conf" "$root/etc/nokaze/"
install -m644 "$sys/etc/pam.d/nokaze-session" "$root/etc/pam.d/"
install -m440 "$sys/etc/sudoers.d/nokaze" "$root/etc/sudoers.d/"
install -m644 "$sys/etc/plymouth/plymouthd.conf" "$root/etc/nokaze/plymouthd.conf"     # put in place after Plymouth is installed
cp -a "$sys/usr/share/plymouth/themes/nokaze" "$root/usr/share/plymouth/themes/"
cp -a "$sys/usr/share/wireplumber/wireplumber.conf.d/." "$root/usr/share/wireplumber/wireplumber.conf.d/"
install -m644 "$sys/usr/lib/systemd/system/nokaze-session.service" "$root/usr/lib/systemd/system/"
install -m644 "$sys"/usr/lib/systemd/user/nokaze-* "$root/usr/lib/systemd/user/"
cp -a "$here/pi/files/." "$root/"           # what differs on a Pi
printf '%s\n' "${SOIREE_VERSION:-by hand}" > "$root/etc/nokaze/version"

# --- Google's package list for Chrome, with its signing key ------------------------
curl -fsSL https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor > "$root/usr/share/keyrings/google-chrome.gpg"
echo "deb [arch=arm64 signed-by=/usr/share/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
    > "$root/etc/apt/sources.list.d/google-chrome.list"

# --- Set it up from the inside -------------------------------------------------------
for m in dev dev/pts proc sys; do mount --bind "/$m" "$root/$m"; done
# Memory-only folders, as on a running system. Chrome needs a shared-memory folder it can write to.
mount -t tmpfs -o mode=1777 tmpfs "$root/dev/shm"
mount -t tmpfs -o mode=755 tmpfs "$root/run"
mount -t tmpfs -o mode=1777 tmpfs "$root/tmp"
mv "$root/etc/resolv.conf" "$work/resolv.conf.kept" 2>/dev/null || true
cp /etc/resolv.conf "$root/etc/resolv.conf"
install -m755 "$here/pi/setup.sh" "$here/pi/test-home.sh" "$root/tmp/"
# With none of this computer's own settings: GitHub's point at folders that don't exist inside the image.
clean="env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 TERM=dumb"
chroot "$root" $clean /bin/bash /tmp/setup.sh

# --- Does the home screen open? ------------------------------------------------------
result=0
chroot --userspec=nokaze:nokaze "$root" $clean /bin/bash /tmp/test-home.sh || result=1
[ "$result" = 0 ] || { echo "--- what the computer's own log says"; dmesg 2>/dev/null | grep -i -E "chrome|chromium|segfault|trap|sigill" | tail -8 | cut -c1-220; }
pkill -f "python3 -m nokaze_tv" || true; pkill -x sway || true; pkill -f google-chrome || true; sleep 2
rm -rf "$root/home/nokaze/.config" "$root/home/nokaze/.cache" "$root/home/nokaze/.local" "$root/home/nokaze/.pki"
rm -f "$root/etc/resolv.conf"; [ -e "$work/resolv.conf.kept" ] || [ -L "$work/resolv.conf.kept" ] && mv "$work/resolv.conf.kept" "$root/etc/resolv.conf"
[ "$result" = 0 ] || { echo "Not keeping an image whose home screen did not open."; exit 1; }

# --- Finish --------------------------------------------------------------------------
echo "IMAGE uses $(df -h --output=used "$root" | tail -1 | tr -d ' ') of $(df -h --output=size "$root" | tail -1 | tr -d ' ')"
for m in tmp run dev/shm dev/pts dev proc sys boot/firmware ""; do mountpoint -q "$root/$m" && umount "$root/$m"; done
e2fsck -fy "${loop}p2" > /dev/null 2>&1 || true
cleanup; trap - EXIT
mv "$img" "$out/soiree-pi5.img"
if [ "$compress" = compress ]; then
    xz -T0 -3 "$out/soiree-pi5.img"
    (cd "$out" && sha256sum soiree-pi5.img.xz > soiree-pi5.img.xz.sha256 && ls -lh soiree-pi5.img.xz)
fi
rm -rf "$work"
echo "PI IMAGE: built"
