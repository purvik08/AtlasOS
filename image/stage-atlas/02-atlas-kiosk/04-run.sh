#!/bin/bash -e
# Step 02-E: Install hardened systemd service units.

on_chroot << 'CHROOT'
set -e

cat > /etc/systemd/system/atlas-firstboot.service << 'UNIT'
[Unit]
Description=Atlas OS First Boot Setup
After=network.target
ConditionPathExists=/usr/lib/atlas/first-boot.sh

[Service]
Type=oneshot
User=root
ExecStart=/usr/lib/atlas/first-boot.sh
RemainAfterExit=yes
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/atlas-api.service << 'UNIT'
[Unit]
Description=Atlas OS REST/WebSocket API
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=atlas
WorkingDirectory=/home/atlas/AtlasOS
Environment=ATLAS_CONFIG_PATH=/home/atlas/AtlasOS/configs/atlas.yaml
ExecStart=/home/atlas/AtlasOS/.venv/bin/python -m atlas.api.server
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/home/atlas/AtlasOS/data /home/atlas/AtlasOS/models /home/atlas/AtlasOS/logs /home/atlas/AtlasOS/plugins
StandardOutput=append:/home/atlas/AtlasOS/logs/api.log
StandardError=append:/home/atlas/AtlasOS/logs/api.log

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/atlas-kiosk.service << 'UNIT'
[Unit]
Description=Atlas OS Kiosk UI
After=graphical.target atlas-api.service
Wants=graphical.target
PartOf=graphical.target

[Service]
Type=simple
User=atlas
Environment=DISPLAY=:0
Environment=XAUTHORITY=/home/atlas/.Xauthority
Environment=ATLAS_KIOSK_FULLSCREEN=1
Environment=ATLAS_MODELS_DIR=/home/atlas/AtlasOS/models
WorkingDirectory=/home/atlas/AtlasOS
ExecStart=/home/atlas/AtlasOS/.venv/bin/python -m atlas.ui.kiosk.main
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/home/atlas/AtlasOS/data /home/atlas/AtlasOS/models /home/atlas/AtlasOS/logs
StandardOutput=append:/home/atlas/AtlasOS/logs/kiosk.log
StandardError=append:/home/atlas/AtlasOS/logs/kiosk.log

[Install]
WantedBy=graphical.target
UNIT

cat > /etc/systemd/system/atlas-helper.service << 'UNIT'
[Unit]
Description=Atlas OS Privileged Machine-Control Helper Daemon
Before=atlas-api.service atlas-kiosk.service
After=local-fs.target

[Service]
Type=simple
User=root
WorkingDirectory=/home/atlas/AtlasOS
Environment=ATLAS_DATA_DIR=/home/atlas/AtlasOS/data
Environment=ATLAS_HELPER_SOCKET=/run/atlas/helper.sock
Environment=ATLAS_HELPER_ALLOW_SHELL=0
RuntimeDirectory=atlas
RuntimeDirectoryMode=0755
ExecStart=/home/atlas/AtlasOS/.venv/bin/atlas-helper
Restart=on-failure
RestartSec=3
PrivateTmp=yes
StandardOutput=append:/home/atlas/AtlasOS/logs/helper.log
StandardError=append:/home/atlas/AtlasOS/logs/helper.log

[Install]
WantedBy=multi-user.target
UNIT

systemctl enable atlas-firstboot.service
systemctl enable atlas-helper.service
systemctl enable atlas-api.service
systemctl enable atlas-kiosk.service

echo "==> Hardened systemd service units installed and enabled."
CHROOT
