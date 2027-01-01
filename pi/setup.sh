#!/bin/bash
# Runs inside the Raspberry Pi OS image while it is being built (pi/build-image.sh).
# Turns Raspberry Pi OS Lite into a Soirée box: installs what Soirée needs and
# makes it start straight into the home screen.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive

. /etc/os-release
echo "BASE $PRETTY_NAME, kernel packages: $(dpkg-query -W -f '${Package} ' 'linux-image-*' 2>/dev/null)"

# --- Software -----------------------------------------------------------------
apt-get update -q
apt-get install -yq --no-install-recommends -o Dpkg::Options::=--force-confold \
    sway swaybg xwayland wtype playerctl grim \
    python3 python3-aiohttp python3-evdev python3-pil python3-qrcode python3-numpy \
    flatpak plymouth plymouth-themes pipewire pipewire-bin pipewire-pulse wireplumber \
    bluez network-manager dbus-user-session libpam-systemd sudo jq v4l-utils curl ca-certificates \
    libgl1-mesa-dri libegl1 libgles2 fonts-noto-core fonts-noto-color-emoji fontconfig
# Chrome for ARM, from Google's own package list. It carries the part that
# Netflix and the other streaming sites need.
apt-get install -yq --no-install-recommends -o Dpkg::Options::=--force-confold google-chrome-stable
google-chrome-stable --version

# --- The TV's user --------------------------------------------------------------
# A system account, so number 1000 stays free: Raspberry Pi Imager gives that to the account you set up there.
for group in video input render audio; do getent group "$group" > /dev/null || groupadd -r "$group"; done
id nokaze > /dev/null 2>&1 || useradd --system --create-home -c TV -s /bin/bash -G video,input,render,audio nokaze
mkdir -p /var/lib/systemd/linger /var/lib/nokaze
touch /var/lib/systemd/linger/nokaze            # its background services start with the box
install -Dm644 /usr/lib/nokaze/nokaze_tv/web/fonts/hanken.woff2 /usr/share/fonts/nokaze/hanken.woff2
fc-cache -f || true
chmod 440 /etc/sudoers.d/nokaze
visudo -cf /etc/sudoers.d/nokaze

# --- Start into Soirée ------------------------------------------------------------
systemctl enable nokaze-session.service NetworkManager.service bluetooth.service
systemctl --global enable nokaze-apps-update.timer pipewire.socket pipewire-pulse.socket wireplumber.service
systemctl mask getty@tty1.service
# Raspberry Pi OS asks for a user name on the screen at first start. A TV has no keyboard.
systemctl list-unit-files 'userconf*' 'cloud-*' --no-legend || true
systemctl mask userconfig.service || true

# --- Wi-Fi ----------------------------------------------------------------------------
# Raspberry Pi OS keeps Wi-Fi switched off until it knows the country. Soirée has no
# screen for that yet, so start with the United States and leave the radio on.
rm -f /var/lib/systemd/rfkill/*wlan* /var/lib/systemd/rfkill/*:wlan 2>/dev/null || true
WIFI_COUNTRY=US

# --- Boot screen ------------------------------------------------------------------
mv /etc/nokaze/plymouthd.conf /etc/plymouth/plymouthd.conf
plymouth-set-default-theme nokaze
boot=/boot/firmware
sed -i 's/ quiet\b//; s/ splash\b//; s/ plymouth.ignore-serial-consoles\b//; s/ cfg80211.ieee80211_regdom=[A-Z]*//' $boot/cmdline.txt
# One line. The serial console is named in it, and Plymouth shows plain text when it sees one.
sed -i '1 s/$/ quiet splash plymouth.ignore-serial-consoles vt.global_cursor_default=0 loglevel=3 logo.nologo cfg80211.ieee80211_regdom='$WIFI_COUNTRY'/' $boot/cmdline.txt
grep -q '^disable_splash=1' $boot/config.txt || printf '\n# Soirée: no rainbow square before the logo\ndisable_splash=1\n' >> $boot/config.txt
echo "CMDLINE $(cat $boot/cmdline.txt)"
update-initramfs -u -k all || update-initramfs -u || true

# --- Smaller image ----------------------------------------------------------------
apt-get clean
rm -rf /var/lib/apt/lists/*
echo "SETUP done: $(dpkg-query -W -f '${Package} ${Version}\n' sway google-chrome-stable python3-aiohttp flatpak plymouth | tr '\n' ';')"
