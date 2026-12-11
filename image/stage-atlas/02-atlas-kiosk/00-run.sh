#!/bin/bash -e
# Step 02-A: Configure auto-login on tty1 and disable unused services.

on_chroot << CHROOT
set -e

# ----------------------------------------------------------------
# Auto-login: atlas user logs in on tty1 without a password prompt.
# getty@tty1 is the standard console login service on systemd.
# ----------------------------------------------------------------
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf << UNIT
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin atlas --noclear %I \$TERM
Type=simple
UNIT

# ----------------------------------------------------------------
# Enable Bluetooth & PipeWire audio routing; disable unused services
# ----------------------------------------------------------------
systemctl enable bluetooth 2>/dev/null || true
rfkill unblock bluetooth 2>/dev/null || true
loginctl enable-linger atlas 2>/dev/null || true
sudo -u atlas systemctl --user enable pipewire.service pipewire-pulse.service wireplumber.service 2>/dev/null || true

# Auto-enable A2DP / autoswitch Bluetooth audio sinks in WirePlumber (0.4 Lua & 0.5 conf)
mkdir -p /etc/wireplumber/bluetooth.lua.d
cat > /etc/wireplumber/bluetooth.lua.d/51-atlas-bluetooth-autoswitch.lua << 'WP_LUA'
bluez_monitor.properties = bluez_monitor.properties or {}
bluez_monitor.properties["bluez5.enable-sbc-xq"] = true
bluez_monitor.properties["bluez5.enable-msbc"] = true
bluez_monitor.properties["bluez5.enable-hw-volume"] = true
bluez_monitor.properties["bluez5.autoswitch-profile"] = true
WP_LUA

mkdir -p /etc/wireplumber/wireplumber.conf.d
cat > /etc/wireplumber/wireplumber.conf.d/51-atlas-bluetooth-autoswitch.conf << 'WP_CONF'
monitor.bluez.properties = {
  bluez5.enable-sbc-xq = true
  bluez5.enable-msbc = true
  bluez5.enable-hw-volume = true
  bluez5.autoswitch-profile = true
}
WP_CONF

# Configure raspotify (Spotify Connect) to output through PipeWire/PulseAudio as "Atlas OS"
if [ -d /etc/raspotify ] || command -v librespot >/dev/null 2>&1; then
    mkdir -p /etc/raspotify
    cat > /etc/raspotify/conf << 'RASPOTIFY'
LIBRESPOT_NAME="Atlas OS"
LIBRESPOT_BACKEND="pulseaudio"
LIBRESPOT_BITRATE="320"
LIBRESPOT_DEVICE_TYPE="speaker"
RASPOTIFY
    systemctl enable raspotify 2>/dev/null || true
fi

systemctl disable avahi-daemon 2>/dev/null || true
systemctl disable triggerhappy 2>/dev/null || true
systemctl disable apt-daily.service 2>/dev/null || true
systemctl disable apt-daily-upgrade.service 2>/dev/null || true
systemctl disable man-db.timer 2>/dev/null || true

# ----------------------------------------------------------------
# Enable SSH with password authentication disabled (key-only)
# ----------------------------------------------------------------
mkdir -p /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/99-atlas-hardening.conf << 'SSHCONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
SSHCONF
systemctl enable ssh 2>/dev/null || true

echo "==> Auto-login and service config complete."
CHROOT
