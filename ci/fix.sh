#!/bin/bash
# Repairs a Soirée PC installed from the first USB installer (December 25, 2026):
# opens the home screen, and allows gamepads, sound and the phone remote.
# Safe to run more than once. Changes nothing else.
#   curl -fL https://raw.githubusercontent.com/PGNGamer/nexa-soiree/main/ci/fix.sh | sudo bash
main() {
    set -euo pipefail
    root=${FIX_ROOT:-}
    if [ -z "$root" ]; then
        [ "$(id -u)" = 0 ] || { echo "Put sudo in front of bash."; exit 1; }
        id nexa > /dev/null || { echo "This PC isn't running Soiree."; exit 1; }
    fi
    cp -n "$root/etc/group" "$root/etc/group.before-fix" 2> /dev/null || true
    for group in input video render audio; do
        grep -q "^$group:" "$root/etc/group" && continue
        # Fedora keeps these in /usr/lib/group, where nobody can be added to them
        grep "^$group:" "$root/usr/lib/group" >> "$root/etc/group"
    done
    usermod ${root:+-P "$root"} -aG input,video,render,audio nexa
    [ -n "$root" ] && return
    loginctl enable-linger nexa
    echo
    id nexa
    echo "Controllers plugged in or connected right now:"
    grep -iE '^N: Name=.*(8bitdo|x-box|xbox|gamepad|controller|joystick)' /proc/bus/input/devices || echo "  none found"
    echo
    echo "Done. Restart with:  sudo reboot"
}
main
