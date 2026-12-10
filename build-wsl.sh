#!/bin/bash
set -euo pipefail

ATLAS_WIN="/mnt/d/AtlasOS"
PIGEN_DIR="/home/macbook/pi-gen"
LOG="/home/macbook/atlas-build.log"
DEPLOY_DIR="$PIGEN_DIR/deploy"

log() { echo "[$(date '+%H:%M:%S')] $*" | tee -a "$LOG"; }

# Reset log
> "$LOG"
log "==> Starting Atlas OS image build in WSL Ubuntu"
log "==> Log file: $LOG"
log "==> Atlas source: $ATLAS_WIN"

# ---- 1. Install pi-gen host dependencies --------------------------------
log "==> Step 1: Installing pi-gen build dependencies..."
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq 2>&1 | tail -1
sudo apt-get install -y --no-install-recommends \
    quilt parted qemu-user qemu-user-binfmt \
    debootstrap zerofree zip dosfstools libcap2-bin pigz \
    grep rsync xz-utils file bc binfmt-support arch-test \
    git coreutils 2>&1 | grep -E '(Setting up|already installed|ERROR)' || true
log "    Dependencies installed."

# ---- 2. Register ARM64 binfmt so chroot can run aarch64 binaries --------
log "==> Step 2: Enabling ARM64 binfmt (qemu-user-static)..."
sudo update-binfmts --enable qemu-aarch64 2>/dev/null || true
# Fallback: manual registration
if ! test -e /proc/sys/fs/binfmt_misc/qemu-aarch64 2>/dev/null; then
    if test -f /usr/bin/qemu-aarch64-static; then
        echo ':qemu-aarch64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/usr/bin/qemu-aarch64-static:F' \
            | sudo tee /proc/sys/fs/binfmt_misc/register >/dev/null 2>&1 || true
    fi
fi
log "    binfmt status: $(cat /proc/sys/fs/binfmt_misc/status 2>/dev/null || echo unknown)"

# ---- 3. Clone pi-gen if not already present -----------------------------
log "==> Step 3: Setting up pi-gen..."
if [ ! -d "$PIGEN_DIR" ]; then
    git clone --depth=1 https://github.com/RPi-Distro/pi-gen.git "$PIGEN_DIR" 2>&1 | tail -3
    log "    pi-gen cloned to $PIGEN_DIR"
else
    log "    pi-gen already exists — pulling latest..."
    cd "$PIGEN_DIR" && git pull --ff-only 2>&1 | tail -1
fi

# ---- 4. Link Atlas config and stage into pi-gen -------------------------
log "==> Step 4: Linking Atlas OS config and stage-atlas..."
ln -sf "$ATLAS_WIN/image/config"      "$PIGEN_DIR/config"
ln -sf "$ATLAS_WIN/image/stage-atlas" "$PIGEN_DIR/stage-atlas"
log "    config -> $PIGEN_DIR/config"
log "    stage-atlas -> $PIGEN_DIR/stage-atlas"

# Skip stages 3-5 (desktop) — Atlas only uses stage0 stage1 stage2 stage-atlas
for stage in stage3 stage4 stage5; do
    if [ -d "$PIGEN_DIR/$stage" ]; then
        touch "$PIGEN_DIR/$stage/SKIP" "$PIGEN_DIR/$stage/SKIP_IMAGES"
        log "    Skipping $stage"
    fi
done

# Fast resume: If stage-atlas rootfs is already fully built, skip earlier stages and jump to export-image
if [ -d "$PIGEN_DIR/work/AtlasOS/stage-atlas/rootfs" ]; then
    log "==> Resuming build: stage-atlas rootfs already built, skipping stage0-stage-atlas..."
    touch "$PIGEN_DIR/stage0/SKIP" "$PIGEN_DIR/stage0/SKIP_IMAGES"
    touch "$PIGEN_DIR/stage1/SKIP" "$PIGEN_DIR/stage1/SKIP_IMAGES"
    touch "$PIGEN_DIR/stage2/SKIP" "$PIGEN_DIR/stage2/SKIP_IMAGES"
    touch "$PIGEN_DIR/stage-atlas/SKIP"
    # Clean partial export-image state from previous interrupted run
    rm -rf "$PIGEN_DIR/work/AtlasOS/export-image"
fi

# Make all stage-atlas scripts executable (Windows NTFS may strip +x)
find "$ATLAS_WIN/image/stage-atlas" -name "*.sh" -exec chmod +x {} \;
chmod +x "$ATLAS_WIN/image/stage-atlas/prerun.sh" 2>/dev/null || true

# ---- Pre-flight fixes -------------------------------------------------------
log "==> Pre-flight fixes..."

# Fix: Remove recursive symlink (build script creates ln -sf which makes stage-atlas/stage-atlas)
rm -f "$ATLAS_WIN/image/stage-atlas/stage-atlas"
log "    Removed recursive symlink (if any)"

# Fix: stage2 must NOT export an image (we only want stage-atlas to export)
touch "$PIGEN_DIR/stage2/SKIP_IMAGES"
log "    Added SKIP_IMAGES to stage2"

# Fix: stage-atlas MUST export the final image
printf 'IMG_SUFFIX=""\n' > "$ATLAS_WIN/image/stage-atlas/EXPORT_IMAGE"
log "    Created EXPORT_IMAGE in stage-atlas"

# Fix: export-image/01-user-rename tries to install userconf-pi (needs Raspbian packages)
# Since DISABLE_FIRST_BOOT_USER_RENAME=1, the packages are not needed
printf '' > "$PIGEN_DIR/export-image/01-user-rename/00-packages"
log "    Cleared userconf-pi from export-image/01-user-rename/00-packages"

log "    Pre-flight fixes complete."

# ---- 5. Run the build ---------------------------------------------------
log "==> Step 5: Starting pi-gen build..."
log "    This takes ~50 minutes. Watch progress with:"
log "    tail -f $LOG"
log ""
cd "$PIGEN_DIR"
sudo bash build.sh 2>&1 | tee -a "$LOG"

# ---- 6. Report result ---------------------------------------------------
log ""
IMG=$(ls -t "$DEPLOY_DIR"/AtlasOS*.img.xz 2>/dev/null | head -1 || true)
if [ -n "$IMG" ]; then
    SIZE=$(du -sh "$IMG" 2>/dev/null | cut -f1 || echo "?")
    log "========================================="
    log " BUILD SUCCESS!"
    log " Image : $IMG"
    log " Size  : $SIZE"
    log "========================================="
    log "==> Copying image to Windows (D:\\AtlasOS\\)..."
    cp "$IMG" /mnt/d/AtlasOS/
    WIMG=$(basename "$IMG")
    log " Windows path: D:\\AtlasOS\\$WIMG"
    log " Flash with Raspberry Pi Imager (Choose OS > Use custom > select the .img.xz)"
else
    log "========================================="
    log " BUILD FAILED — no .img.xz produced."
    log " Check log: $LOG"
    log "========================================="
    exit 1
fi
