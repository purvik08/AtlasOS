#!/bin/bash
set -e
ATLAS_WIN="/mnt/d/AtlasOS"
PIGEN_DIR="/home/macbook/pi-gen"

echo "=== Fix 1: Remove recursive symlink ==="
rm -f "$ATLAS_WIN/image/stage-atlas/stage-atlas" && echo "OK: removed" || echo "INFO: not present"

echo "=== Fix 2: stage2 SKIP_IMAGES ==="
touch "$PIGEN_DIR/stage2/SKIP_IMAGES" && echo "OK"

echo "=== Fix 3: stage-atlas EXPORT_IMAGE ==="
printf 'IMG_SUFFIX=""\n' > "$ATLAS_WIN/image/stage-atlas/EXPORT_IMAGE"
echo "Written: $(cat $ATLAS_WIN/image/stage-atlas/EXPORT_IMAGE)"

echo "=== Fix 4: Empty userconf-pi packages ==="
printf '' > "$PIGEN_DIR/export-image/01-user-rename/00-packages"
echo "Cleared. Size: $(wc -c < $PIGEN_DIR/export-image/01-user-rename/00-packages) bytes"

echo "=== Fix 5: Ensure stage-atlas has SKIP_IMAGES removed (we want it to export) ==="
rm -f "$ATLAS_WIN/image/stage-atlas/SKIP_IMAGES" && echo "OK (no SKIP_IMAGES in stage-atlas)"

echo "=== Fix 6: Ensure initramfs-tools is added to atlas base ==="
# Check if already present
if grep -q "initramfs-tools" "$ATLAS_WIN/image/stage-atlas/00-atlas-base/00-run.sh"; then
    echo "initramfs-tools already in 00-atlas-base/00-run.sh"
else
    # Add initramfs-tools to the apt-get install line in 00-atlas-base
    sed -i 's/apt-get install -y/apt-get install -y initramfs-tools/' "$ATLAS_WIN/image/stage-atlas/00-atlas-base/00-run.sh" 2>/dev/null || echo "WARN: could not auto-patch, may need manual add"
    echo "Done"
fi

echo "=== Audit stage0/00-configure-apt/files ==="
ls -la "$PIGEN_DIR/stage0/00-configure-apt/files/"

echo "=== Audit export-image/05-finalise ==="
ls "$PIGEN_DIR/export-image/05-finalise/"
grep -r 'initramfs' "$PIGEN_DIR/export-image/05-finalise/" 2>/dev/null | head -5 || echo "no initramfs refs in 05-finalise"

echo "=== Audit stage0/02-firmware ==="
ls "$PIGEN_DIR/stage0/02-firmware/"
cat "$PIGEN_DIR/stage0/02-firmware/01-packages" 2>/dev/null | head -20 || echo "no 01-packages"
cat "$PIGEN_DIR/stage0/02-firmware/00-packages" 2>/dev/null | head -20 || echo "no 00-packages"

echo "=== Check 01-user-rename for SKIP option ==="
ls "$PIGEN_DIR/export-image/01-user-rename/"
cat "$PIGEN_DIR/export-image/01-user-rename/00-run.sh" 2>/dev/null | head -20 || echo "no 00-run.sh"

echo "=== All pre-flight fixes complete ==="
