#!/bin/sh
# install-nvidia-vulkan.sh - make the Tesla K80s visible to Vulkan system-wide.
#
# Run with:  sudo sh /home/livingroom/JAWBS/k80-investig-tools/install-nvidia-vulkan.sh
#
# What it does (and nothing else):
#   1. re-verifies the NVIDIA 470.256.02 installer against NVIDIA's published SHA-256
#   2. extracts it to a temporary directory
#   3. copies the four graphics libraries NVIDIA's Vulkan driver needs into
#      /usr/lib/x86_64-linux-gnu/ and creates the one symlink the existing
#      /etc/vulkan/icd.d/nvidia_icd.json already points at
#   4. refreshes the linker cache and installs the "vulkan-tools" package
#      (vulkaninfo), so the result can be checked
#
# It does not touch the kernel, the driver module, the bootloader, Wi-Fi, Bluetooth,
# or any existing file: all four libraries are currently absent, so nothing is
# overwritten.
#
# Undo:
#   sudo rm /usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.0 \
#            /usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.470.256.02 \
#            /usr/lib/x86_64-linux-gnu/libnvidia-glcore.so.470.256.02 \
#            /usr/lib/x86_64-linux-gnu/libnvidia-tls.so.470.256.02 \
#            /usr/lib/x86_64-linux-gnu/libnvidia-glsi.so.470.256.02
#   sudo ldconfig && sudo apt-get remove vulkan-tools
set -eu

RUN=/home/livingroom/JAWBS/k80-investig/nvidia-run/NVIDIA-Linux-x86_64-470.256.02.run
WANT=d6451862deb695bb0447f3b7cd6268f73e81168c10e2c10597ff3fa01349b1de   # published by NVIDIA
DEST=/usr/lib/x86_64-linux-gnu
LIBS="libGLX_nvidia.so.470.256.02 libnvidia-glcore.so.470.256.02 libnvidia-tls.so.470.256.02 libnvidia-glsi.so.470.256.02"

if [ "$(id -u)" -ne 0 ]; then
    echo "run this with sudo" >&2
    exit 1
fi

echo "1/4 verifying the installer package"
got=$(sha256sum "$RUN" | awk '{print $1}')
if [ "$got" != "$WANT" ]; then
    echo "checksum mismatch: $got" >&2
    exit 1
fi

echo "2/4 extracting to a temporary directory"
TMP=$(mktemp -d /tmp/nvidia-vulkan.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
sh "$RUN" --extract-only --target "$TMP" >/dev/null 2>&1

echo "3/4 installing the four graphics libraries"
for f in $LIBS; do
    install -m 0644 "$TMP/$f" "$DEST/$f"
    echo "   $DEST/$f"
done
ln -sfn libGLX_nvidia.so.470.256.02 "$DEST/libGLX_nvidia.so.0"
echo "   $DEST/libGLX_nvidia.so.0 -> libGLX_nvidia.so.470.256.02"
ldconfig

echo "4/4 installing vulkan-tools"
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends vulkan-tools

echo "done. Check with:  vulkaninfo --summary"
