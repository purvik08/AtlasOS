#!/bin/bash
# Clean pi-gen work dir and launch fresh build
set -e

PIGEN_DIR="/home/macbook/pi-gen"
LOG="/home/macbook/atlas-build.log"

echo "[$(date '+%H:%M:%S')] Cleaning partial export-image state..."
sudo rm -rf "$PIGEN_DIR/work/AtlasOS/export-image"
echo "[$(date '+%H:%M:%S')] Export state cleaned."

echo "[$(date '+%H:%M:%S')] Launching build..."
bash /mnt/d/AtlasOS/build-wsl.sh
