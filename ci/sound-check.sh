#!/bin/bash
# Tries Soirée's surround sound against a real sound system, with stand-in speakers.
#
#   bash ci/sound-check.sh            (needs pipewire, wireplumber, python3 and dbus)
#
# No sound card or Bluetooth is needed: the "speakers" are outputs that go nowhere,
# and a recorder listens to what each one was sent and when.
here=$(cd "$(dirname "$0")/.." && pwd)
if [ -z "${INSIDE:-}" ]; then
    INSIDE=1 exec dbus-run-session -- bash "$0" "$@"
fi
export XDG_RUNTIME_DIR=$(mktemp -d /tmp/soiree-sound.XXXXXX); chmod 700 "$XDG_RUNTIME_DIR"
work=$(mktemp -d /tmp/soiree-sound-work.XXXXXX)
pipewire > "$work/pipewire.log" 2>&1 &
sleep 1
wireplumber > "$work/wireplumber.log" 2>&1 & manager=$!
sleep 2
if ! kill -0 $manager 2>/dev/null; then     # an old WirePlumber gives up without a login service: start its parts without Bluetooth
    wireplumber -c main.conf > "$work/wireplumber.log" 2>&1 &
    wireplumber -c policy.conf > "$work/wireplumber2.log" 2>&1 &
    sleep 3
fi
pipewire-pulse > "$work/pulse.log" 2>&1 &
sleep 1
echo "SOUND system: $(pipewire --version | tail -1 | tr -s ' '), $(wireplumber --version | tail -1 | tr -s ' ')"
PYTHONPATH="$here/system_files/usr/lib/nokaze" PYTHONDONTWRITEBYTECODE=1 python3 "$here/ci/sound-check.py" "$work"
result=$?
pkill -x pw-loopback; pkill -x pw-record; pkill -x pw-cat; pkill -f "pipewire -c"; pkill -f "^wireplumber"; pkill -x pipewire-pulse; pkill -x pipewire
rm -rf "$XDG_RUNTIME_DIR"
exit $result
