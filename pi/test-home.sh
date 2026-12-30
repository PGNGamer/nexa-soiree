#!/bin/bash
# Runs inside the built image, as the TV's user, on an ARM computer that is not
# a Pi. Starts the window manager with no screen, then Soirée, and reports
# whether the home screen connected. It proves the image's own software works
# on ARM. It does not prove anything about the Pi's own hardware.
export XDG_RUNTIME_DIR=/tmp/soiree-run HOME=/home/nokaze
mkdir -p -m 700 "$XDG_RUNTIME_DIR"; cd "$HOME"
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland
sway --version
sway -C -c /etc/nokaze/sway.conf && echo "SETTINGS: the window manager accepts them" || echo "SETTINGS: the window manager rejects them"
grep -v '^exec ' /etc/nokaze/sway.conf > /tmp/sway.conf
echo 'output HEADLESS-1 mode 1920x1080@60Hz' >> /tmp/sway.conf
sway -c /tmp/sway.conf > /tmp/sway.log 2>&1 &
sleep 4
export SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.* 2>/dev/null | head -1) WAYLAND_DISPLAY=wayland-1
[ -S "$SWAYSOCK" ] || { echo "HOME SCREEN: the window manager did not start"; tail -20 /tmp/sway.log; exit 1; }
printf '#!/bin/sh\necho "$1" >> /tmp/helper.log\n[ "$1" = status ] && exit 1\nexit 0\n' > /tmp/helper; chmod +x /tmp/helper
NOKAZE_HELPER=/tmp/helper NOKAZE_SHELL_BROWSER="google-chrome-stable --no-sandbox --test-type" PYTHONPATH=/usr/lib/nokaze PYTHONDONTWRITEBYTECODE=1 \
    python3 -m nokaze_tv > /tmp/core.log 2>&1 &
for _ in $(seq 45); do sleep 2; grep -q healthy /tmp/helper.log 2>/dev/null && break; done
grim -t jpeg -q 70 /tmp/home.jpg 2>/dev/null && echo "PICTURE pi-home $(base64 -w0 /tmp/home.jpg)"
if grep -q healthy /tmp/helper.log 2>/dev/null; then
    echo "HOME SCREEN: opened on ARM"
else
    echo "HOME SCREEN: did not open"
    echo "--- window manager: $(pgrep -a -x sway || echo not running)"; tail -15 /tmp/sway.log
    echo "--- Soirée"; grep -v crashpad /tmp/core.log | tail -15
    echo "--- machine: $(uname -r), page size $(getconf PAGESIZE), $(grep -m1 -i 'address sizes\|CPU part' /proc/cpuinfo | tr -s ' \t' ' ')"
    try() {
        echo "--- $*"
        timeout 25 "$@" about:blank > /tmp/try.log 2>&1; code=$?
        grep -v "^$" /tmp/try.log | tail -8 | cut -c1-220; echo "    ended with $code"
    }
    if command -v strace > /dev/null; then
        echo "--- the browser's last requests to the system"
        strace -f -o /tmp/st.log google-chrome-stable --no-sandbox --test-type --headless=new --user-data-dir=/tmp/alone-st --dump-dom about:blank > /dev/null 2>&1
        echo "lines: $(wc -l < /tmp/st.log)"
        grep -n "SIGTRAP" /tmp/st.log | head -3
        pid=$(grep -m1 "SIGTRAP" /tmp/st.log | cut -d' ' -f1)
        echo "--- the last 45 of process $pid"; grep "^$pid " /tmp/st.log | tail -45 | cut -c1-230
        echo "--- failed requests"; grep -E "= -1 E(PERM|NOSYS|INVAL|ACCES|NOMEM)" /tmp/st.log | grep -v "ioctl\|readlink\|ENOENT" | tail -25 | cut -c1-230
    fi
    exit 1
fi
grep -v "^$" /tmp/core.log | grep -i -E "error|traceback|refused|not installed" | head -10
exit 0
