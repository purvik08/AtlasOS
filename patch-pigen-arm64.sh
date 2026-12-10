#!/bin/bash
# Patches pi-gen's scripts/common and stage0/prerun.sh to build
# an arm64 (aarch64) image using Debian's official mirror instead of
# the armhf-only Raspbian mirror.

PIGEN="/home/macbook/pi-gen"

echo "=== Patching scripts/common: armhf -> arm64, remove Raspbian keyring ==="

# Replace the bootstrap function with an arm64-aware one
cat > "$PIGEN/scripts/common" << 'COMMON'
log (){
	date +"[%T] $*" | tee -a "${LOG_FILE}"
}
export -f log

bootstrap(){
	local BOOTSTRAP_CMD=debootstrap
	local BOOTSTRAP_ARGS=()

	export http_proxy=${APT_PROXY}

	BOOTSTRAP_ARGS+=(--arch arm64)
	BOOTSTRAP_ARGS+=(--components "main,contrib,non-free,non-free-firmware")
	BOOTSTRAP_ARGS+=(--exclude=info,ifupdown)
	BOOTSTRAP_ARGS+=(--include=ca-certificates)
	BOOTSTRAP_ARGS+=("$@")
	printf -v BOOTSTRAP_STR '%q ' "${BOOTSTRAP_ARGS[@]}"

	# Use capsh without setarch linux32 (that forces 32-bit — wrong for arm64)
	capsh $CAPSH_ARG -- -c "'${BOOTSTRAP_CMD}' $BOOTSTRAP_STR" || true

	# https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=1050719
	rm -f wget-log*

	if [ -d "$2/debootstrap" ] && ! rmdir "$2/debootstrap"; then
		cp "$2/debootstrap/debootstrap.log" "${STAGE_WORK_DIR}"
		log "bootstrap failed: please check ${STAGE_WORK_DIR}/debootstrap.log"
		return 1
	fi
}
export -f bootstrap

copy_previous(){
	if [ ! -d "${PREV_ROOTFS_DIR}" ]; then
		echo "Previous stage rootfs not found"
		false
	fi
	mkdir -p "${ROOTFS_DIR}"
	rsync -aHAXx --numeric-ids --exclude var/cache/apt/archives "${PREV_ROOTFS_DIR}/" "${ROOTFS_DIR}/"
}
export -f copy_previous
COMMON

echo "=== Patching stage0/prerun.sh: use Debian arm64 mirror ==="

cat > "$PIGEN/stage0/prerun.sh" << 'PRERUN'
#!/bin/bash -e

# Use Debian's official arm64 mirror (not Raspbian which is armhf-only)
DEBIAN_MIRROR="http://deb.debian.org/debian"

if [ ! -d "${ROOTFS_DIR}" ]; then
	bootstrap ${RELEASE} "${ROOTFS_DIR}" "${DEBIAN_MIRROR}"
fi
PRERUN

echo "=== Verifying patches ==="
echo "--- scripts/common (first 10 lines) ---"
head -10 "$PIGEN/scripts/common"
echo "--- stage0/prerun.sh ---"
cat "$PIGEN/stage0/prerun.sh"

echo "=== Cleaning old work dir ==="
sudo rm -rf "$PIGEN/work"
echo "Work dir cleaned."

echo "=== All patches applied. Ready to build. ==="
