#!/bin/bash -e
# Atlas OS custom stage — runs after stage2 (minimal Debian + networking).
# No desktop is added. This stage installs everything Atlas OS needs.

# Copy the previous stage's rootfs into this stage's rootfs directory.
# This is REQUIRED by pi-gen: each stage must inherit the previous one's rootfs.
if [ ! -d "${ROOTFS_DIR}" ]; then
    copy_previous
fi

echo "============================================"
echo "  Atlas OS image stage starting"
echo "============================================"
