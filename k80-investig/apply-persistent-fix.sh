#!/bin/bash
# K80 persistent fix: A (driver hardening) + B (Vulkan/GGUF persistence)
# Reversible; see RECOVERY-RECORD.md section 13.
set -euo pipefail
K=/home/livingroom/JAWBS/k80-investig
LIB=/usr/lib/x86_64-linux-gnu
SRC=$K/nvidia-src
VER=470.256.02

echo "### 1. Install NVIDIA GLX/Vulkan driver libraries (B)"
for f in libGLX_nvidia libnvidia-glcore libnvidia-glsi libnvidia-tls; do
  cp -a "$SRC/$f.so.$VER" "$LIB/$f.so.$VER"
done
ln -sf libGLX_nvidia.so.$VER "$LIB/libGLX_nvidia.so.0"
ldconfig
echo "  installed: $(ls $LIB/libGLX_nvidia.so.0 $LIB/libnvidia-glcore.so.$VER $LIB/libnvidia-glsi.so.$VER $LIB/libnvidia-tls.so.$VER)"

echo "### 2. nvidia-drm module so udev modprobe succeeds (A, boot message)"
modprobe nvidia-drm 2>&1 || echo "  modprobe nvidia-drm returned nonzero (may be fine)"
echo "  nvidia-drm loaded: $(lsmod | grep -c '^nvidia_drm')"

echo "### 3. Enable persistence daemon (A)"
systemctl enable --now nvidia-persistenced 2>&1 || echo "  persistenced enable failed"
sleep 1
systemctl is-active nvidia-persistenced || true

echo "### 4. Mask leftover nvidia-powerd (595 daemon, API mismatch spam) (A)"
systemctl mask nvidia-powerd 2>&1 || true
systemctl stop nvidia-powerd 2>&1 || true

echo "### DONE"