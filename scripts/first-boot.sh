#!/bin/bash
# first-boot.sh
# Runs ONCE after a fresh flash via atlas-firstboot.service (installed root-owned in /usr/lib/atlas/).
# Disables itself after completing so it never runs again.

LOG=/var/log/atlas-first-boot.log
exec >> "$LOG" 2>&1
set -e

echo "========================================"
echo "  Atlas OS First Boot — $(date)"
echo "========================================"

# 1. Expand root filesystem
raspi-config --expand-rootfs 2>/dev/null || \
    echo "WARNING: raspi-config expand-rootfs failed (non-fatal)."

# 2. Hostname
hostnamectl set-hostname atlas-os

# 3. Regenerate SSH host keys — each device must have unique keys
rm -f /etc/ssh/ssh_host_*
ssh-keygen -A
echo "SSH host keys regenerated."

# 4. Ensure directory structure is present with private data dir
mkdir -p /home/atlas/AtlasOS/{models,logs,data,plugins}
chmod 700 /home/atlas/AtlasOS/data
chown -R atlas:atlas /home/atlas/AtlasOS

# 5. Generate unique per-device initial password (never logged)
ONE_TIME_PW=$(python3 -c "import secrets; print(secrets.token_urlsafe(12))")
echo "atlas:${ONE_TIME_PW}" | chpasswd
chage -d 0 atlas
printf '\n=== Atlas OS First Boot ===\nUser: atlas\nInitial one-time password: %s\n(Change required at first login; SSH uses key-only auth)\n===========================\n' "$ONE_TIME_PW" > /dev/tty1 2>/dev/null || true
unset ONE_TIME_PW

# 6. Write a unique device ID
python3 -c \
  "import uuid; open('/home/atlas/AtlasOS/.device-id','w').write(str(uuid.uuid4()))"

# 7. Self-disable — will not run again after this reboot
systemctl disable atlas-firstboot.service
echo "atlas-firstboot.service disabled."

echo "First boot complete. Rebooting in 3s..."
sleep 3
reboot
