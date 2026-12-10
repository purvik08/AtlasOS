#!/bin/bash -e
# Step 02-D: Install root-owned first-boot provisioning script in /usr/lib/atlas/.

on_chroot << 'CHROOT'
set -e

install -d -m 755 -o root -g root /usr/lib/atlas
cat > /usr/lib/atlas/first-boot.sh << 'FIRSTBOOT'
#!/bin/bash
# Runs ONCE after flashing via atlas-firstboot.service (root-owned).
LOG=/var/log/atlas-first-boot.log
exec >> "$LOG" 2>&1
set -e

echo "[$(date)] First boot starting..."

# 1. Expand root filesystem
raspi-config --expand-rootfs 2>/dev/null || true

# 2. Hostname
hostnamectl set-hostname atlas-os

# 3. Regenerate SSH host keys
rm -f /etc/ssh/ssh_host_*
ssh-keygen -A

# 4. Ensure private app directories
mkdir -p /home/atlas/AtlasOS/{models,logs,data,plugins}
chmod 700 /home/atlas/AtlasOS/data
chown -R atlas:atlas /home/atlas/AtlasOS

# 5. Generate unique per-device password (written once to console, never logged)
ONE_TIME_PW=$(python3 -c "import secrets; print(secrets.token_urlsafe(12))")
echo "atlas:${ONE_TIME_PW}" | chpasswd
chage -d 0 atlas
printf '\n=== Atlas OS First Boot ===\nUser: atlas\nInitial one-time password: %s\n(Change required at first login; SSH uses key-only auth)\n===========================\n' "$ONE_TIME_PW" > /dev/tty1 2>/dev/null || true
unset ONE_TIME_PW

# 6. Write unique device ID
python3 -c "import uuid; open('/home/atlas/AtlasOS/.device-id','w').write(str(uuid.uuid4()))"

# 7. Self-disable so it never runs again
systemctl disable atlas-firstboot.service
echo "[$(date)] First boot complete."
FIRSTBOOT
chown root:root /usr/lib/atlas/first-boot.sh
chmod 755 /usr/lib/atlas/first-boot.sh

echo "==> Root-owned /usr/lib/atlas/first-boot.sh written."
CHROOT
