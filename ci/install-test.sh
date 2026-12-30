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
user --name=david --gecos="A Person" --groups=wheel --password=test --plaintext
poweroff
KS
cat "$(dirname "$0")/../installer/finish.ks" >> "$work/ks.cfg"      # the same last step the real installer does
[ -z "${UPDATE_TEST:-}" ] || cat >> "$work/ks.cfg" <<'KS'
%post
# Only for this test: keep the pretend time, and check at four exactly
ln -sf /dev/null /etc/systemd/system/chronyd.service
for timer in nexa-update nokaze-update; do      # the installer under test may be an older one
    mkdir -p /etc/systemd/system/$timer.timer.d
    printf '[Timer]\nRandomizedDelaySec=0\n' > /etc/systemd/system/$timer.timer.d/test.conf
done
%end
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
look() {   # look inside the installed disk without starting it
    sudo modprobe nbd max_part=16
    sudo qemu-nbd -c /dev/nbd0 "$work/disk.qcow2"; sleep 3; sudo partprobe /dev/nbd0 || true; sleep 1
    mkdir -p "$work/esp" "$work/boot" "$work/root"
    sudo mount -o ro /dev/nbd0p1 "$work/esp"; sudo mount -o ro,noload /dev/nbd0p2 "$work/boot"; sudo mount -o ro,noload /dev/nbd0p3 "$work/root"
    echo "== partitions"; lsblk -f /dev/nbd0
    echo "== startup files"; sudo find "$work/esp" -type f | sed "s|$work||"; sudo find "$work/boot" -maxdepth 3 | sed "s|$work||" | head -40
    echo "== startup menu"; sudo cat "$work"/boot/loader*/entries/*.conf || true; sudo grep -n "timeout\|custom.cfg" "$work/boot/grub2/grub.cfg" || true
    echo "== startup menu setting"; sudo cat "$work/boot/grub2/custom.cfg" 2>/dev/null || echo "none"
    echo "== start mode"; sudo sh -c "ls -l $work/root/ostree/deploy/*/deploy/*/etc/systemd/system/default.target" | sed "s/.*default.target -> //" || true
    echo "== folders"; sudo sh -c "ls -la $work/root/ostree/deploy/*/var/home $work/root/ostree/deploy/*/var/lib | grep -i 'nexa\|nokaze'" || true
    echo "== users"; sudo sh -c "tail -n 4 $work/root/ostree/deploy/*/deploy/*/etc/passwd; grep -h 'nexa\|nokaze' $work/root/ostree/deploy/*/deploy/*/etc/group" | sed "s|$work||" || true
    echo "== mounts"; sudo cat "$work"/root/ostree/deploy/*/deploy/*/etc/fstab || true
    journal=$(sudo find "$work/root/ostree/deploy" -maxdepth 5 -type d -path '*var/log/journal' | head -1)
    if [ -n "$journal" ]; then sudo journalctl -D "$journal" --no-pager -o short-monotonic > "$out/installed-journal.txt" || true; fi
    sudo umount "$work/esp" "$work/boot" "$work/root"; sudo qemu-nbd -d /dev/nbd0; sleep 1
}
echo "::group::installed disk before its first start"; look || true; echo "::endgroup::"
rm -f "$work/qmp"
qemu-system-x86_64 "${common[@]}" -serial "file:$out/installed-serial.txt" &
qemu=$!
for t in 4 4 6 10 20 40 40; do sleep $t; n=$((${n:-0} + t)); picture "installed-start-${n}s"; done
kill -9 $qemu; wait $qemu 2>/dev/null || true
if [ "$(convert "$out/installed-start-124s.png" -format '%[fx:mean*1000>5]' info:)" = 1 ]; then
    echo "INSTALL: the installed disk shows a picture"
    # Start once more: by now the text menu should be hidden.
    rm -f "$work/qmp"
    qemu-system-x86_64 "${common[@]}" -serial "file:$out/second-serial.txt" & qemu=$!
    sleep 45; picture second-start-45s; kill -9 $qemu; wait $qemu 2>/dev/null || true
    if grep -a -q "GRUB version\|Booting \`" "$out/second-serial.txt"; then
        echo "MENU: STILL SHOWN on the second start"
    else
        echo "MENU: hidden on the second start"
    fi
    echo "::group::second start, text output"; sed 's/\x1b\[[0-9;?]*[A-Za-z]/ /g' "$out/second-serial.txt" | tr -s ' \n' | head -c 1500; echo; echo "::endgroup::"
    if [ -n "${UPDATE_TEST:-}" ]; then
        # Leave it alone from ten to four at night and see if it updates itself.
        # The clock is only ever moved within today, so secure connections work.
        rm -f "$work/qmp"
        night=$(date -u -d "TZ=\"America/Los_Angeles\" $(TZ=America/Los_Angeles date +%F) 03:50" +%FT%T)
        qemu-system-x86_64 "${common[@]}" -rtc "base=$night" & qemu=$!
        for m in $(seq 5 5 50); do sleep 300; picture "night-$(printf %02d "$m")min"; done
        kill -9 $qemu; wait $qemu 2>/dev/null || true
    fi
else
    echo "INSTALL: BLACK SCREEN. Starting once more with everything written to the log."
    sudo modprobe nbd max_part=16; sudo qemu-nbd -c /dev/nbd0 "$work/disk.qcow2"; sleep 3
    mkdir -p "$work/b"; sudo mount /dev/nbd0p2 "$work/b"
    sudo sed -i 's/quiet splash rhgb/systemd.journald.forward_to_console=1 console=ttyS0,115200/' "$work"/b/loader/entries/*.conf
    sudo umount "$work/b"; sudo qemu-nbd -d /dev/nbd0; sleep 1; rm -f "$work/qmp"
    qemu-system-x86_64 "${common[@]}" -serial "file:$out/installed-serial.txt" & qemu=$!
    sleep 75; kill -9 $qemu; wait $qemu 2>/dev/null || true
    echo "INSTALL: starting again with Soiree's user services always on (what: loginctl enable-linger nokaze)"
    sudo qemu-nbd -c /dev/nbd0 "$work/disk.qcow2"; sleep 3; mkdir -p "$work/r"; sudo mount /dev/nbd0p3 "$work/r"
    v=$(sudo find "$work/r/ostree/deploy" -maxdepth 2 -name var | head -1)
    sudo mkdir -p "$v/lib/systemd/linger"; sudo touch "$v/lib/systemd/linger/nokaze"
    sudo umount "$work/r"; sudo qemu-nbd -d /dev/nbd0; sleep 1; rm -f "$work/qmp"
    qemu-system-x86_64 "${common[@]}" & qemu=$!
    sleep 45; picture linger-45s; sleep 45; picture linger-90s; kill -9 $qemu; wait $qemu 2>/dev/null || true
fi
echo "::group::installed disk after its first start"; look || true; echo "::endgroup::"
if [ -n "${UPDATE_TEST:-}" ]; then
    echo "::group::update"
    grep -E "nokaze|nexa-update|nexa-system|finish an update|Reached target.*(Reboot|Power)|Linux version|Queued for next boot|bootc" "$out/installed-journal.txt" | cut -c1-220 | head -200 || true
    echo "::endgroup::"
    starts=$(sed -n '/finish an update/,$p' "$out/installed-journal.txt" | grep -c "nokaze-system healthy\|nexa-system healthy" || true)
    [ "$starts" -ge 1 ] && echo "UPDATE: it updated itself and the home screen opened again" || echo "UPDATE: DID NOT HAPPEN"
fi
echo "::group::installed system log"; head -4000 "$out/installed-journal.txt" || true; echo "::endgroup::"
echo "::group::installed serial"; tr -cd '\11\12\15\40-\176' < "$out/installed-serial.txt" | tail -2500 || true; echo "::endgroup::"
