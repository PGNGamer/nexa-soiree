#!/bin/bash
# Starts something in a virtual PC, takes pictures of its screen, and for a
# disk image also collects the system log afterwards.
#   ci/boot-test.sh disk nokaze.qcow2 shots/
#   ci/boot-test.sh iso  nokaze.iso   shots/
set -euo pipefail
kind=$1 file=$(realpath "$2") out=$(realpath -m "$3")
mkdir -p "$out"
work=$(mktemp -d)
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
args=(-machine q35,accel=kvm -cpu host -smp 4 -m 8G -display none
    -drive "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd"
    -drive "if=pflash,format=raw,file=$work/vars.fd"
    -device virtio-vga,xres=1920,yres=1080 -device virtio-net-pci,netdev=n -netdev user,id=n
    -device qemu-xhci -device usb-kbd -device virtio-rng-pci
    -qmp "unix:$work/qmp,server=on,wait=off" -serial "file:$out/$kind-serial.txt")
if [ "$kind" = disk ]; then
    args+=(-drive "if=virtio,format=qcow2,file=$file")
    qemu-img resize -q "$file" 40G || true
    times=(8 14 45 75)
else
    qemu-img create -q -f qcow2 "$work/empty.qcow2" 40G
    args+=(-drive "if=virtio,format=qcow2,file=$work/empty.qcow2" -cdrom "$file" -boot d)
    times=(20 60 120 180)
fi
qemu-system-x86_64 "${args[@]}" &
qemu=$!

ask() {     # send one command to the virtual PC
    python3 - "$work/qmp" "$1" <<'PY'
import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(sys.argv[1]); f = s.makefile("rw")
f.readline()
for c in ({"execute": "qmp_capabilities"}, json.loads(sys.argv[2])):
    f.write(json.dumps(c) + "\n"); f.flush()
    while "event" in (r := json.loads(f.readline())): pass
    if "error" in r: sys.exit(str(r))
PY
}
passed=0
for t in "${times[@]}"; do
    sleep $((t - passed)); passed=$t
    ask "{\"execute\":\"screendump\",\"arguments\":{\"filename\":\"$out/$kind-${t}s.png\",\"format\":\"png\"}}" || echo "no picture at $t s"
done
press() {
    for key in "$@"; do
        ask "{\"execute\":\"send-key\",\"arguments\":{\"keys\":[{\"type\":\"qcode\",\"data\":\"$key\"}]}}" || true
        sleep 0.7
    done
}
picture() { ask "{\"execute\":\"screendump\",\"arguments\":{\"filename\":\"$out/$kind-$1.png\",\"format\":\"png\"}}" || true; }
if [ "$kind" = disk ]; then
    # Set it up the way a person would, with only a keyboard
    press down ret; sleep 1; press a l e x; picture walk1-name; press ret; sleep 2
    press down down ret; sleep 4; picture walk2-home
    press ret; sleep 25; picture walk3-store
    press right ret; sleep 3; press esc; sleep 2; picture walk4-added
    sleep 240; picture walk5-installed
    press ret; sleep 45; picture walk6-netflix
    press meta_l; sleep 4; picture walk7-back-home
    # Developer mode: every page of the system details
    press up right ret; sleep 1; press down down down down down down down down ret; sleep 1; press down ret
    sleep 9; picture walk8-details-system
    for page in processor memory graphics tv sound storage network remotes app software; do
        press down; sleep 3; picture "walk9-$page"
    done
    ask '{"execute":"system_powerdown"}' || true
    timeout 90 tail --pid=$qemu -f /dev/null || kill $qemu || true
    sudo modprobe nbd max_part=16
    sudo qemu-nbd -r -c /dev/nbd0 "$file"
    sleep 3; sudo partprobe /dev/nbd0 || true; sleep 1
    mkdir -p "$work/root"
    root=$(lsblk -nrbo NAME,SIZE /dev/nbd0 | sort -k2 -n | grep nbd0p | tail -1 | cut -d' ' -f1)
    sudo mount -o ro,noload "/dev/$root" "$work/root"
    journal=$(sudo find "$work/root/ostree/deploy" -maxdepth 5 -type d -path '*var/log/journal' | head -1)
    sudo journalctl -D "$journal" --no-pager -o short-monotonic > "$out/journal.txt" || true
    sudo umount "$work/root"; sudo qemu-nbd -d /dev/nbd0
    grep -q "efi: EFI v" "$out/journal.txt" && echo "UEFI: yes" || { echo "UEFI: NO"; exit 1; }
    # Soirée says this itself, 20 seconds after its home screen has loaded
    grep -q "COMMAND=.*nokaze-system healthy" "$out/journal.txt" && echo "HOME SCREEN: opened" || { echo "HOME SCREEN: did not open"; exit 1; }
else
    kill $qemu || true
fi
wait $qemu 2>/dev/null || true
ls -la "$out"
