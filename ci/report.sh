#!/bin/bash
# Prints a short summary of a Soirée PC's Bluetooth and display state, small enough
# to photograph in one go. It only reads, changes nothing, and sends nothing anywhere.
#   curl -fL https://raw.githubusercontent.com/PGNGamer/nexa-soiree/main/ci/report.sh | sudo bash
main() {
    cut=${COLUMNS:-118}
    short() { cut -c1-"$cut"; }
    log() { journalctl -b --no-pager -o cat "$@" 2>/dev/null; }
    echo "== Soiree $(bootc status --json 2>/dev/null | jq -r '.status.booted.image | "\(.version // "?") built \(.timestamp[0:16]) \(.imageDigest[7:19])"' 2>/dev/null), kernel $(uname -r), up $(cut -d' ' -f1 /proc/uptime | cut -d. -f1)s"
    echo "== Bluetooth: $(bluetoothctl show 2>&1 | grep -E 'Powered|Pairable' | tr -s '\t\n' ' ')"
    for mac in $(bluetoothctl devices 2>/dev/null | cut -d' ' -f2); do
        info=$(bluetoothctl info "$mac" 2>&1)
        echo "$mac $(grep -m1 Name <<<"$info" | sed 's/.*Name: //') |$(grep -E '^\s*(Paired|Bonded|Trusted|Connected):' <<<"$info" | tr -s '\t\n' ' ')" | short
        for f in /var/lib/bluetooth/*/"$mac"/info; do
            [ -f "$f" ] && echo "   saved: $(grep -o '^\[[A-Za-z]*\]' "$f" | tr -d '[]' | tr '\n' ' ')"
        done
    done
    echo "   remote as input: $(grep -c -i 'Name=.*hisense' /proc/bus/input/devices) part(s)"
    log | grep -i -E "bluetoothd\[|Bluetooth: hci|nokaze.*(pair|bt:)" | grep -v -i "sap\|vcp\|mcp\|bap\|csip\|micp\|Battery" | tail -9 | short
    echo "== Display"
    for c in /sys/class/drm/card*-*; do
        [ "$(cat "$c/status" 2>/dev/null)" = connected ] || continue
        name=$(basename "$c"); port=${name#card*-}
        echo "$name: connected, $(cat "$c/enabled" 2>/dev/null), kernel's first mode $(head -1 "$c/modes" 2>/dev/null)"
        for d in /sys/kernel/debug/dri/*/"$port"; do      # how the cable link itself was set up
            [ -r "$d/link_settings" ] && echo "   link: $(tr -s ' \n' ' ' < "$d/link_settings" | short)"
            [ -r "$d/output_bpc" ] && echo "   color depth: $(tr -s ' \n' ' ' < "$d/output_bpc")"
        done
    done
    uid=$(id -u nokaze 2>/dev/null || id -u nexa 2>/dev/null)
    sock=$(ls /run/user/"$uid"/sway-ipc.* 2>/dev/null | head -1)
    [ -n "$sock" ] && SWAYSOCK=$sock swaymsg -t get_outputs -r 2>/dev/null | jq -r '.[] | "\(.name) \(.make) \(.model): now \(.current_mode.width)x\(.current_mode.height)@\(.current_mode.refresh), active \(.active), power \(.power), fastest listed \([.modes[].refresh] | max)"' | short
    log -u nokaze-session | grep -v "^$" | tail -7 | short
    log -k | grep -i -E "amdgpu|\[drm" | grep -i -E "fail|error|timeout|link|train|hpd|unsupported|pcon|frl|dsc" | tail -8 | short    echo "== Last app opened"
    home=$(getent passwd nokaze | cut -d: -f6)
    tail -c 4000 "$home/.cache/nokaze/app.log" 2>/dev/null | grep -v "^$" | tail -8 | short
}
main
