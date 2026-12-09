#!/bin/bash
# K80 persistent fix part 2: finish A (driver hardening)
# Reversible; see RECOVERY-RECORD.md section 13.
set -euo pipefail
K=/home/livingroom/JAWBS/k80-investig
LIB=/usr/lib/x86_64-linux-gnu
VER=470.256.02

echo "### 1. Install remaining Vulkan lib (libnvidia-glvkspirv) (B)"
cp -a "$K/nvidia-src/libnvidia-glvkspirv.so.$VER" "$LIB/"
ldconfig
echo "  installed libnvidia-glvkspirv.so.$VER"

echo "### 2. Install + enable nvidia-persistenced systemd unit (A)"
cat > /etc/systemd/system/nvidia-persistenced.service <<'UNIT'
[Unit]
Description=NVIDIA Persistence Daemon
Wants=syslog.target
After=nvidia.service

[Service]
Type=forking
ExecStart=/usr/bin/nvidia-persistenced --user nvidia-persistenced
ExecStopPost=/bin/rm -rf /var/run/nvidia-persistenced
KillMode=process

[Install]
WantedBy=multi-user.target
UNIT
# nvidia-persistenced refuses --user unless the user exists; use root instead (simpler, safe)
sed -i 's/--user nvidia-persistenced/--user root/' /etc/systemd/system/nvidia-persistenced.service
systemctl daemon-reload
systemctl enable --now nvidia-persistenced
sleep 1
echo "  persistenced active: $(systemctl is-active nvidia-persistenced)"

echo "### 3. Stop nvidia-drm udev modprobe message (A)"
# nvidia-drm was deliberately not installed. The udev rule runs `modprobe nvidia-drm`,
# which fails noisily. Blacklist it so modprobe is a silent no-op (install /bin/true).
cat > /etc/modprobe.d/blacklist-nvidia-drm.conf <<'CONF'
# nvidia-drm intentionally not installed; silence the udev modprobe trigger
install nvidia-drm /bin/true
CONF
echo "  modprobe blacklist installed (nvidia-drm -> /bin/true)"

echo "### DONE part 2"