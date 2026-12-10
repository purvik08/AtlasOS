#!/bin/bash
# Surgical patches to pi-gen scripts/common for arm64 builds

COMMON="/home/macbook/pi-gen/scripts/common"

echo "=== Restoring original scripts/common ==="
cd /home/macbook/pi-gen
git checkout -- scripts/common

echo "=== Patching arch: armhf -> arm64 ==="
sed -i 's/--arch armhf/--arch arm64/' "$COMMON"

echo "=== Removing Raspbian keyring line ==="
sed -i '/--keyring.*raspberrypi.gpg/d' "$COMMON"

echo "=== Removing setarch linux32 from bootstrap() ==="
# Line looks like: setarch linux32 capsh $CAPSH_ARG -- -c "'${BOOTSTRAP_CMD}' $BOOTSTRAP_STR" || true
python3 -c "
import re, sys
with open('$COMMON', 'r') as f:
    content = f.read()

# Remove 'setarch linux32 ' prefix from both occurrences
content = content.replace('setarch linux32 capsh', 'capsh')

with open('$COMMON', 'w') as f:
    f.write(content)
print('setarch linux32 removed')
"

echo "=== Verifying patches ==="
grep -n 'armhf\|keyring.*raspberrypi\|setarch\|arch arm64\|capsh.*CAPSH' "$COMMON" | head -20

echo "=== Also patching stage0/prerun.sh to use Debian mirror ==="
cat > /home/macbook/pi-gen/stage0/prerun.sh << 'PRERUN'
#!/bin/bash -e

# Atlas OS override: use Debian arm64 mirror instead of Raspbian (armhf only)
DEBIAN_MIRROR="http://deb.debian.org/debian"

if [ ! -d "${ROOTFS_DIR}" ]; then
    bootstrap ${RELEASE} "${ROOTFS_DIR}" "${DEBIAN_MIRROR}"
fi
PRERUN

echo "=== stage0/prerun.sh ==="
cat /home/macbook/pi-gen/stage0/prerun.sh

echo "=== Cleaning work dir ==="
sudo rm -rf /home/macbook/pi-gen/work
echo "Done. Work dir cleaned."
