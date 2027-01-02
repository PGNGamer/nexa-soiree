#!/bin/bash
# Turns plain Fedora into Kuraboshi Soirée. Runs once, inside the image build.
set -euxo pipefail
gpu=${1:-standard}
fedora=$(rpm -E %fedora)

# --- Packages ---------------------------------------------------------------
rpmfusion=https://mirrors.rpmfusion.org
dnf -y install \
    "$rpmfusion/free/fedora/rpmfusion-free-release-$fedora.noarch.rpm" \
    "$rpmfusion/nonfree/fedora/rpmfusion-nonfree-release-$fedora.noarch.rpm"

packages=(
    # The TV session
    sway swaybg sway-config-minimal xorg-x11-server-Xwayland wtype playerctl chromium
    python3 python3-aiohttp python3-evdev python3-pillow python3-qrcode python3-numpy
    dbus-daemon polkit sudo jq
    # For the details in Developer mode
    pciutils dmidecode vulkan-tools mokutil
    # Boot screen
    plymouth plymouth-plugin-script plymouth-plugin-label plymouth-system-theme
    # Picture: Mesa, Vulkan and hardware video decoding
    mesa-dri-drivers mesa-vulkan-drivers mesa-va-drivers-freeworld libva-utils
    intel-media-driver vulkan-loader
    # Sound
    pipewire pipewire-utils pipewire-pulseaudio pipewire-alsa wireplumber alsa-sof-firmware alsa-ucm
    # Network and controllers
    NetworkManager-wifi wpa_supplicant wireless-regdb bluez steam-devices
    v4l-utils linuxconsoletools
    # Apps come from Flathub
    flatpak xdg-desktop-portal xdg-desktop-portal-gtk xdg-user-dirs
    # Fonts
    default-fonts-core-sans google-noto-sans-cjk-fonts google-noto-emoji-fonts
    google-noto-serif-fonts
    # Firmware for common graphics, Wi-Fi and Bluetooth chips
    linux-firmware amd-gpu-firmware amd-ucode-firmware intel-gpu-firmware nvidia-gpu-firmware
    iwlwifi-mvm-firmware iwlwifi-mld-firmware mt7xxx-firmware atheros-firmware realtek-firmware brcmfmac-firmware
)
# Fedora renames small packages now and then. Skip those, but insist on the core.
dnf -y install --setopt=install_weak_deps=False --skip-unavailable "${packages[@]}"
rpm -q sway chromium python3-aiohttp python3-evdev python3-pillow python3-qrcode python3-numpy pipewire pipewire-utils wireplumber \
    mesa-dri-drivers mesa-va-drivers-freeworld flatpak plymouth plymouth-plugin-script linux-firmware

# Fedora keeps the driver for Xbox-style controllers in an extra package. It has
# to match the kernel exactly.
dnf -y install "kernel-modules-extra-$(rpm -q --qf '%{VERSION}-%{RELEASE}\n' kernel-core | sort -V | tail -1)"
for driver in xpad hid-playstation hid-nintendo hid-steam uinput joydev btusb; do
    modinfo -k "$(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core | sort -V | tail -1)" "$driver" > /dev/null
done

if [ "$gpu" = nvidia ]; then
    dnf -y install --setopt=install_weak_deps=False \
        akmod-nvidia xorg-x11-drv-nvidia-cuda libva-nvidia-driver kernel-devel
    kernel=$(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core | tail -1)
    akmods --force --kernels "$kernel"
    modinfo -k "$kernel" nvidia > /dev/null     # stop here if the driver didn't build
    cat > /usr/lib/bootc/kargs.d/20-nvidia.toml <<'TOML'
kargs = ["rd.driver.blacklist=nouveau", "modprobe.blacklist=nouveau", "nvidia-drm.modeset=1"]
TOML
fi

# --- Our files --------------------------------------------------------------
cp -a --no-preserve=ownership /ctx/system_files/. /
chmod 0440 /etc/sudoers.d/nokaze
chmod 0755 /usr/bin/nokaze-* /usr/libexec/nokaze/*
name=$(jq -r .name /usr/lib/nokaze/nokaze_tv/product.json)

# Create the TV's user now. The installer makes the owner's account before the
# first start, and it would otherwise get the number (1000) that this one needs.
# Fedora keeps these groups in /usr/lib/group, where nobody can be added to them
for group in input video render audio; do
    grep -q "^$group:" /etc/group || grep "^$group:" /usr/lib/group >> /etc/group
done
systemd-sysusers /usr/lib/sysusers.d/nokaze.conf
[ "$(id -u nokaze)" = 1000 ]
for group in input video render audio; do id -nG nokaze | grep -qw "$group"; done

# Our own name on the boot menu and in system details. ID stays "fedora" so
# that Fedora's update tools keep working.
sed -i -e "s|^PRETTY_NAME=.*|PRETTY_NAME=\"$name\"|" \
       -e 's|^DEFAULT_HOSTNAME=.*|DEFAULT_HOSTNAME="soiree"|' \
       -e '/^VARIANT=/d;/^VARIANT_ID=/d;/^LOGO=/d;/^HOME_URL=/d;/^SUPPORT_URL=/d;/^BUG_REPORT_URL=/d' /usr/lib/os-release
echo 'VARIANT_ID=kuraboshi-soiree' >> /usr/lib/os-release

# Keep our own name on the network instead of one the router hands out
install -d /usr/lib/NetworkManager/conf.d
printf '[main]\nhostname-mode=none\n' > /usr/lib/NetworkManager/conf.d/20-nokaze.conf

# The interface fonts, for the on-screen banners
install -Dm644 /usr/lib/nokaze/nokaze_tv/web/fonts/hanken.woff2 /usr/share/fonts/nokaze/hanken.woff2
fc-cache -f || true

# --- Services ---------------------------------------------------------------
systemctl set-default graphical.target
systemctl enable nokaze-session.service nokaze-rename.service nokaze-boot-menu.service nokaze-boot-check.service nokaze-boot-retry.timer nokaze-update.timer \
    NetworkManager.service bluetooth.service
systemctl --global enable nokaze-apps-update.timer pipewire.socket pipewire-pulse.socket wireplumber.service
# Not needed on a TV. bootc's own updater restarts without asking, so ours replaces it.
systemctl disable sshd.service || true
systemctl mask getty@tty1.service kmsconvt@tty1.service
# Would apply the installer's read-only setting to the whole drive
systemctl mask systemd-remount-fs.service
systemctl mask flatpak-add-fedora-repos.service
systemctl mask bootc-fetch-apply-updates.timer systemd-networkd-wait-online.service

# --- Boot screen ------------------------------------------------------------
kernel=$(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core | sort -V | tail -1)
echo 'add_dracutmodules+=" plymouth "' > /usr/lib/dracut/dracut.conf.d/50-nokaze.conf
mkdir -p "$(realpath -m /root)"      # dracut expects the folder /root points to
DRACUT_NO_XATTR=1 dracut --force --no-hostonly --reproducible --zstd \
    --kver "$kernel" --add ostree "/usr/lib/modules/$kernel/initramfs.img"
contents=$(lsinitrd "/usr/lib/modules/$kernel/initramfs.img")
for needed in themes/nokaze/logo.png themes/nokaze/nokaze.script plymouth/script.so; do
    grep -qF "$needed" <<< "$contents" || { echo "The boot screen is missing $needed"; exit 1; }
done

# --- Checks: better to fail here than on the TV ------------------------------
PYTHONPATH=/usr/lib/nokaze PYTHONDONTWRITEBYTECODE=1 python3 -c 'import nokaze_tv.core, nokaze_tv.server, evdev, qrcode'
for tool in sway swaybg swaynag chromium-browser wtype playerctl wpctl cec-ctl inputattach nmcli bluetoothctl flatpak bootc jq skopeo; do
    command -v "$tool"
done
visudo -cf /etc/sudoers.d/nokaze
systemd-analyze verify /usr/lib/systemd/system/nokaze-{session,rename,boot-menu,boot-check,boot-retry,update}.service

dnf clean all
rm -rf /var/cache/* /var/log/* /var/lib/dnf /run/* 2>/dev/null || true
