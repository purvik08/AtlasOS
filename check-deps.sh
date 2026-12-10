#!/bin/bash
echo "=== Checking pi-gen required binaries ==="
MISSING=0
for b in quilt parted realpath qemu-aarch64 debootstrap zerofree zip mkdosfs mke2fs capsh grep rsync xz curl xxd file git lsmod bc gpg pigz arch-test; do
    if command -v "$b" >/dev/null 2>&1; then
        echo "OK:      $b -> $(which $b)"
    else
        echo "MISSING: $b"
        MISSING=$((MISSING+1))
    fi
done
echo "=== $MISSING missing ==="
echo ""
echo "=== Installing missing packages ==="
sudo apt-get install -y --no-install-recommends \
    quilt parted qemu-user qemu-user-binfmt \
    debootstrap zerofree zip dosfstools e2fsprogs libcap2-bin pigz \
    rsync xz-utils curl xxd file bc gnupg2 binfmt-support arch-test \
    git coreutils kmod 2>&1 | grep -E '(Setting up|already installed|ERROR)' || true
echo ""
echo "=== Re-checking after install ==="
STILL_MISSING=0
for b in quilt parted realpath qemu-aarch64 debootstrap zerofree zip mkdosfs mke2fs capsh grep rsync xz curl xxd file git lsmod bc gpg pigz arch-test; do
    if command -v "$b" >/dev/null 2>&1; then
        echo "OK:      $b"
    else
        echo "MISSING: $b"
        STILL_MISSING=$((STILL_MISSING+1))
    fi
done
echo "=== $STILL_MISSING still missing ==="
