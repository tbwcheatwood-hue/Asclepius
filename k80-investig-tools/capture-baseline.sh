#!/usr/bin/env bash
# Read-only system baseline capture. Changes nothing on the system.
# Usage: capture-baseline.sh OUTPUT_DIR
set -u
out="${1:?usage: capture-baseline.sh OUTPUT_DIR}"
if [ -e "$out" ] && [ -n "$(ls -A "$out" 2>/dev/null)" ]; then
  echo "refusing to write into non-empty directory: $out" >&2
  exit 1
fi
mkdir -p "$out"

run() { # run FILENAME COMMAND...
  local f="$out/$1"; shift
  {
    echo "# date: $(date --iso-8601=seconds)"
    echo "# command: $*"
    "$@"
    echo "# exit: $?"
  } > "$f" 2>&1
}

run uname.txt uname -a
run os-release.txt cat /etc/os-release
run cmdline.txt cat /proc/cmdline
run kernel-packages.txt sh -c "dpkg-query -W -f='\${db:Status-Abbrev} \${binary:Package} \${Version} \${source:Package} \${source:Version}\n' | grep -E 'linux-|nvidia|nouveau|bluez|network-manager|wpa|dkms|firmware|mesa|dracut|initramfs|grub'"
run dpkg-selections.txt dpkg --get-selections
run apt-holds.txt apt-mark showhold
run apt-sources.txt sh -c 'grep -rhvE "^\s*(#|$)" /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null'
run lspci-nnk.txt lspci -nnk
run lsusb.txt lsusb
run lsmod.txt lsmod
run drivers-bound.txt sh -c 'for d in /sys/bus/pci/devices/*; do printf "%s %s:%s driver=%s\n" "$(basename "$d")" "$(cat "$d/vendor")" "$(cat "$d/device")" "$(basename "$(readlink -f "$d/driver" 2>/dev/null)" 2>/dev/null)"; done'
run ip-addr.txt ip -br addr
run ip-route.txt ip route
run rfkill.txt rfkill list
run sysfs-rfkill.txt sh -c 'for d in /sys/class/rfkill/*; do echo "$d: name=$(cat "$d/name") type=$(cat "$d/type") soft=$(cat "$d/soft") hard=$(cat "$d/hard")"; done'
run nmcli-device.txt nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status
run nmcli-radio.txt nmcli radio
run nmcli-connections.txt nmcli -t -f NAME,TYPE,DEVICE,AUTOCONNECT connection show
# Count of visible access points only; no SSIDs/BSSIDs are recorded.
run wifi-scan-count.txt sh -c 'nmcli -f SSID,CHAN,RATE,SIGNAL device wifi list --rescan no | tail -n +2 | wc -l'
run bluetooth-show.txt bluetoothctl show
run bluetooth-service.txt systemctl status bluetooth --no-pager
run journal-kernel.txt journalctl -k -b --no-pager --no-hostname
run journal-errors.txt journalctl -b -p err --no-pager --no-hostname
run modinfo-ath12k-wifi7.txt sh -c 'modinfo ath12k_wifi7 | grep -vE "^(signer|sig_key|sig_hashalgo|retpoline)|^\s+[0-9A-F:]{20,}$"'
run modinfo-ath12k.txt sh -c 'modinfo ath12k | grep -vE "^(signer|sig_key|sig_hashalgo|retpoline)|^\s+[0-9A-F:]{20,}$"'
run modinfo-btusb.txt sh -c 'modinfo btusb | grep -vE "^(signer|sig_key|sig_hashalgo|retpoline)|^\s+[0-9A-F:]{20,}$"'
run boot-dir.txt sh -c 'ls -la /boot; ls /lib/modules'
run dev-nvidia.txt sh -c 'ls -la /dev/nvidia* 2>&1'
run nvidia-smi.txt sh -c 'command -v nvidia-smi || echo "nvidia-smi not installed"'
run mounts.txt sh -c 'grep -E "^[^ ]+ /( |boot|home)" /proc/mounts'
run secureboot.txt sh -c 'mokutil --sb-state; od -An -tu1 /sys/firmware/efi/efivars/SecureBoot-*'
run sessions.txt sh -c 'loginctl list-sessions --no-pager; echo "SSH_CONNECTION=${SSH_CONNECTION:-<unset>}"'
run connectivity.txt sh -c 'for u in http://archive.ubuntu.com/ubuntu/dists/ https://github.com/ https://us.download.nvidia.com/XFree86/Linux-x86_64/470.256.02/; do curl -sS -o /dev/null --max-time 15 -w "$u -> HTTP %{http_code} (%{time_total}s)\n" "$u"; done'

cp --parents /etc/default/grub "$out" 2>/dev/null
cp -r --parents /etc/default/grub.d /etc/modprobe.d "$out" 2>/dev/null

( cd "$out" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
echo "baseline written to $out"
ls -la "$out"
