#!/bin/bash
# Installs from the USB image onto an empty virtual disk, all by itself, then
# starts that disk. Uses UEFI throughout, like a real PC.
#   ci/install-test.sh soiree.iso ghcr.io/owner/image:latest shots/
set -euo pipefail
iso=$(realpath "$1") image=$2 out=$(realpath -m "$3")
mkdir -p "$out"
work=$(mktemp -d)
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
qemu-img create -q -f qcow2 "$work/disk.qcow2" 50G
# The installer follows a ks.cfg by itself if it finds a drive named OEMDRV.
# Only this test has one. The USB image never picks or erases a drive alone.
cat > "$work/ks.cfg" <<KS
text
lang en_US.UTF-8
keyboard us
timezone America/Los_Angeles --utc
bootc --source-imgref containers-storage:$image --target-imgref $image
ignoredisk --only-use=vda
zerombr
clearpart --all --initlabel --disklabel gpt
autopart --type=plain
rootpw --lock
poweroff
KS
xorriso -as mkisofs -quiet -V OEMDRV -o "$work/ks.iso" "$work/ks.cfg"
common=(-machine "q35,accel=kvm" -cpu host -smp 4 -m 8G -display none
    -drive "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd"
    -drive "if=pflash,format=raw,file=$work/vars.fd"
    -device "virtio-vga,xres=1920,yres=1080" -device "virtio-net-pci,netdev=n" -netdev "user,id=n"
    -device qemu-xhci -device usb-kbd -device virtio-rng-pci
    -drive "if=virtio,format=qcow2,file=$work/disk.qcow2" -qmp "unix:$work/qmp,server=on,wait=off")
picture() {
    python3 - "$work/qmp" "$out/$1.png" <<'PY' || true
import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(sys.argv[1]); f = s.makefile("rw"); f.readline()
for c in ({"execute": "qmp_capabilities"}, {"execute": "screendump", "arguments": {"filename": sys.argv[2], "format": "png"}}):
    f.write(json.dumps(c) + "\n"); f.flush()
    while "event" in json.loads(f.readline()): pass
PY
}
qemu-system-x86_64 "${common[@]}" -cdrom "$iso" -drive "media=cdrom,file=$work/ks.iso" -boot d &
qemu=$!
for i in $(seq 1 40); do
    sleep 30
    kill -0 $qemu 2>/dev/null || break
    picture now
    # The same picture for four minutes means it stopped with a message
    sum=$(md5sum < "$out/now.png"); [ "$sum" = "${last:-}" ] && same=$((same + 1)) || same=0; last=$sum
    [ $((i % 4)) = 2 ] && cp "$out/now.png" "$out/install-$((i * 30))s.png"
    [ "$same" -lt 8 ] || break
done
rm -f "$out/now.png"
if kill -0 $qemu 2>/dev/null; then echo "INSTALL: stopped or did not finish after $((i * 30)) seconds"; picture install-stuck; kill $qemu; exit 1; fi
echo "INSTALL: finished after about $((i * 30)) seconds"
rm -f "$work/qmp"
qemu-system-x86_64 "${common[@]}" &
qemu=$!
sleep 14; picture installed-start-14s
sleep 60; picture installed-start-74s; sleep 30; picture installed-start-104s
kill $qemu; wait $qemu 2>/dev/null || true
