#!/bin/bash
# Harden persistenced unit for clean reboot (remove bogus After=nvidia.service).
set -euo pipefail
cat > /etc/systemd/system/nvidia-persistenced.service <<'UNIT'
[Unit]
Description=NVIDIA Persistence Daemon
Wants=syslog.target
After=systemd-modules-load.service

[Service]
Type=forking
ExecStart=/usr/bin/nvidia-persistenced --user root
ExecStopPost=/bin/rm -rf /var/run/nvidia-persistenced
KillMode=process
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl restart nvidia-persistenced
echo "persistenced: $(systemctl is-active nvidia-persistenced), enabled: $(systemctl is-enabled nvidia-persistenced)"