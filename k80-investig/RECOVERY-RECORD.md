# K80 + NVIDIA 470.256.02: recovery record

- Date: 2026-11-24 (EST). Host: `livingroom-MS-7E51` (MSI MAG X870 TOMAHAWK WIFI, Ryzen 7 9800X3D).
- Investigation files: `/home/livingroom/JAWBS/k80-investig/` (`$K` below). Helper scripts:
  `/home/livingroom/JAWBS/k80-investig-tools/`.

## 0. Status

- **The requested kernel downgrade was not done.** Kernel 6.8.0-40-generic has no driver for this
  machine's Ethernet controller (section 3).
- **NVIDIA 470.256.02 is installed on the existing kernel 7.0.0-44** and both Tesla K80s compute
  correctly (sections 5 and 6). It was installed by the owner at 12:55 with the commands in section 5,
  after reviewing my proposal.
- **Persistent fix applied 2026-11-26 (section 13):** driver hardened (persistence daemon enabled,
  leftover 595 powerd masked, nvidia-drm modprobe silenced) and **GGUF AI inference now works
  persistently on the K80s via the Vulkan backend** (CUDA/Kepler is unsupported by modern llama.cpp;
  Vulkan is the working path). Verified with system config only, no environment overrides.
- **Wi-Fi, Bluetooth and Ethernet are unchanged** from the baseline taken before any change (section 6).
- **Reboot verification: done.** The owner rebooted three times (13:22, 13:25 and 13:26). On the boot
  that began at 13:27:48 the driver loaded on its own six seconds into the boot, both K80s passed the
  compute test again, and Wi-Fi, Bluetooth and Ethernet are working (section 12).

## 1. Baseline as found (snapshot: `$K/baseline-pre-change/`, with SHA256SUMS)

| Item | Value |
|---|---|
| OS | Ubuntu **26.04.1 LTS** (resolute), not 22.04 |
| Running kernel | **7.0.0-44-generic** (7.0.0-44.44). The only kernel installed |
| Boot | UEFI, **Secure Boot disabled**, GRUB 2.14. `GRUB_DEFAULT=0`, menu hidden, `GRUB_TIMEOUT=0` |
| Session | Local desktop (GNOME on Wayland, seat0), not SSH. `sudo` needs a password |
| Filesystems | `/` ext4 on `nvme0n1p1` (468 G, 96 G used); EFI partition vfat |
| Network | Wired `enp10s0` is the default route (10.0.0.18 via 10.0.0.1, DHCP), driver `r8169`, firmware `rtl8126a-3` |
| Wi-Fi | Qualcomm WCN7850 `17cb:1107`, driver `ath12k_wifi7_pci`, firmware `WLAN.HMT.1.1.c7-00108` (2026-03-06) |
| Bluetooth | USB `0489:e10a` (same card), `btusb`, controller `hci0` |
| GPUs | 2x Tesla K80 (`10de:102d`) at `03:00.0` and `04:00.0`. Before the change: no driver bound, no `nvidia-smi`, no `/dev/nvidia*` |
| NVIDIA leftovers from Ubuntu packages | `libnvidia-compute-590`, `libnvidia-compute-595` (595.99.02), `nvidia-kernel-common-595`, `nvidia-firmware-595`; CUDA 12.4 toolkit; `nvidia-container-toolkit 1.20.2` |

Wi-Fi and Bluetooth before the change: Wi-Fi driver bound, radio on, 56 access points visible, but not
associated and no saved Wi-Fi profile, so no traffic test was possible. Bluetooth controller powered,
service active, no paired devices, so no connection test was possible. Ethernet carried the connection.

The journal holds only the boot that began at 10:43, so there is no on-disk record of the earlier
kernel change that broke Wi-Fi and Bluetooth.

## 2. Where the request's assumptions differed from the machine

1. The request assumed Ubuntu 22.04. This is 26.04.1.
2. It treated 6.8.0-40 as the current or newer kernel. The machine runs 7.0.0-44.
3. "Ubuntu ships prebuilt NVIDIA 470 modules for 6.8" is correct, but only in the 22.04 archive.
   The 26.04 archive has no NVIDIA 470 package for any kernel.

## 3. Requested kernel 6.8.0-40-generic: available, but it cannot drive the Ethernet port

The exact packages are published in `jammy-updates` as `6.8.0-40.40~22.04.3`. The suite's `InRelease`
has a good signature from the Ubuntu Archive Automatic Signing Key (2018), the index files match the
hashes in it, and the three kernel `.deb` files matched their SHA-256 values
(`$K/evidence/checksums-and-versions.txt`).

Hardware support inside that kernel (full table: `$K/evidence/driver-support-current-vs-6.8.0-40.txt`;
the method was first run against the running kernel as a control and reproduced the working drivers):

| Device | Kernel 7.0.0-44 | Kernel 6.8.0-40 |
|---|---|---|
| Ethernet, Realtek RTL8126 `10ec:8126` | `r8169` | **No driver.** Its `r8169` covers 18 Realtek device IDs including the 2.5G `8125`, not this 5G part |
| Wi-Fi, Qualcomm WCN7850 `17cb:1107` | `ath12k_wifi7` | `ath12k` (alias matches); firmware compatibility unverified |
| Bluetooth, USB `0489:e10a` | `btusb` | `btusb` |
| USB4/Thunderbolt host, USB xHCI, AMD graphics, audio, NVMe, SATA, crypto, sensor | bound | a matching module alias for each |

Booting it would most likely have left the machine without its only network connection, so it was not
attempted. Installing it would also have required packages from another release's archive and would
have run this system's kernel-install hooks (`dracut`, `zz-update-grub`), which rewrite the initramfs
and bootloader configuration.

## 4. Patch project and compile test

- **Project:** <https://github.com/joanbm/nvidia-470xx-linux-mainline>, commit `926eb6d` (2026-11-22).
  170 stars, build CI, tracks the Arch AUR `nvidia-470xx-dkms` package. Pins NVIDIA 470.256.02 exactly.
- **Tesla K80:** listed in the driver's own `README.txt` ("Tesla K80 102D"). The module claims all
  NVIDIA devices of display class 03/00 and 03/02. Issue #9 on the project is a user with a Tesla K80
  reporting CUDA 11.4 working on the host and in Docker on kernel 6.17.9 with these patches.
- **For kernel 6.8.0-40** these patches are not needed: stock 470.256.02 builds on 6.8, and 22.04 also
  ships `linux-modules-nvidia-470-6.8.0-40-generic` (470.256.02).
- **Review:** 22 text patches; I read every changed line (`$K/patch-review-changed-lines.txt`). All
  are kernel-API compatibility edits citing the upstream commit, touching only NVIDIA's kernel-module
  source. No binaries, downloads or unrelated code. The project's scripts are short and transparent;
  I did not run them but repeated their steps by hand.
- **Installer package:** SHA-256 `d6451862...b1de` matches NVIDIA's published checksum; SHA-512
  `a837946d...8f88` matches the project's constant.
- **Compile test** against `/usr/src/linux-headers-7.0.0-44-generic`, gcc 15.2.0: 22 of 22 patches
  applied (six hunks with an offset up to 226 lines, one of those with fuzz 1, none rejected); 170
  objects, 0 errors, 60 non-fatal warnings.
- **Rejected candidate:** `haxllo/nvidia-470xx-linux-7.0` (12 stars, low-standing account, its own CI
  marks the Ubuntu path as a known failure).
- **The supplied link** was a Google favicon endpoint, not a project. Not used.

Three patches change behaviour: they switch off the kernel's `objtool` pass for NVIDIA's prebuilt
blobs, turn on `nvidia-drm` modesetting by default, and (on Linux 6.15 and newer) make the main `mmap`
path of the unified-memory module return `-ENOTSUPP`. The consequences are in section 7.

## 5. What was installed

Run by the owner at 12:55, from `/var/log/nvidia-installer.log`:

```sh
sudo apt-get install -y dkms                       # dkms 3.2.2-1ubuntu1
cd /home/livingroom/JAWBS/k80-investig/nvidia-src  # official 470.256.02 package with the 22 patches applied
sudo ./nvidia-installer --dkms --no-opengl-files --no-drm --no-peermem --no-wine-files \
     --no-install-compat32-libs --no-libglx-indirect --no-x-check --no-nouveau-check \
     --no-questions --ui=none
```

The installer noted an alternate install method and continued (the default answer), registered the
source with DKMS, found no conflicting files, and passed its post-install and runtime sanity checks.
`nvidia-drm` and `nvidia-peermem` were deliberately not installed.

### What it changed (541 files; list in `$K/evidence/installed-files.txt`)

**Kernel modules**, built by DKMS into `/lib/modules/7.0.0-44-generic/updates/dkms/`:
`nvidia.ko.zst`, `nvidia-uvm.ko.zst`, `nvidia-modeset.ko.zst`, all version 470.256.02, with source in
`/usr/src/nvidia-470.256.02/`. DKMS signed them with a key it generated at
`/var/lib/shim-signed/mok/MOK.priv` and `MOK.der`. That key is not trusted by the running kernel
(Secure Boot is off, nothing was enrolled), which produces a "module verification failed" message and
an "unsigned module" taint flag. Harmless: the kernel does not enforce signatures here.

**Driver user space** in `/usr/lib/x86_64-linux-gnu/`: `libcuda`, `libnvidia-ml`, `libnvidia-cfg`,
`libnvidia-ptxjitcompiler`, `libnvidia-nvvm`, `libnvidia-opencl`, `libnvidia-allocator`, plus video,
capture and VDPAU libraries. The entry points `libcuda.so.1`, `libnvidia-ml.so.1`,
`libnvidia-ptxjitcompiler.so.1`, `libnvidia-nvvm.so.4` and `libnvidia-opencl.so.1` now point at 470.256.02.

**Programs** in `/usr/bin/`: `nvidia-smi`, `nvidia-modprobe` (setuid root), `nvidia-persistenced`
(no service unit was installed, so it does not run), `nvidia-debugdump`, `nvidia-installer`,
`nvidia-uninstall`, `nvidia-bug-report.sh`, `nvidia-settings`, `nvidia-xconfig`, `nvidia-sleep.sh`,
`nvidia-cuda-mps-*`, `nvidia-ngx-updater`.

**Registration and hooks:** `/etc/OpenCL/vendors/nvidia.icd`; `/etc/vulkan/icd.d/nvidia_icd.json` and
`/etc/vulkan/implicit_layer.d/nvidia_layers.json`;
`/etc/systemd/system/systemd-suspend.service.requires/` and `systemd-hibernate.service.requires/`
entries for `nvidia-suspend`, `nvidia-resume` and `nvidia-hibernate`; updated `/etc/ld.so.cache`;
man pages, documentation, an application-menu entry for `nvidia-settings`, and
`/usr/lib/firmware/nvidia/470.256.02/gsp.bin` (unused by Kepler).

**Beyond what I predicted in the proposal:**

| Change | Effect |
|---|---|
| The installer removed five 595.99.02 library files that belong to Ubuntu's `libnvidia-compute-595` (`libcuda`, `libnvidia-ml`, `libnvidia-nvvm`, `libnvidia-opencl`, `libnvidia-ptxjitcompiler`) | The package database still lists them, so `dpkg -V` reports them missing. Host programs built for CUDA 12.4 are expected to fail from now on, since they load the 470 `libcuda` (not tested). They could not have used the K80 anyway |
| `/usr/lib/x86_64-linux-gnu/libOpenCL.so.1.0.0`, which belongs to `ocl-icd-libopencl1`, was replaced by NVIDIA's copy of the OpenCL loader | No other OpenCL implementation is installed, so nothing else is affected today. `dpkg -V` reports the file as modified |
| `/usr/lib/xorg/modules/drivers/nvidia_drv.so` was installed despite `--no-opengl-files` | Inert: the desktop runs GNOME on Wayland with Xwayland, and no Xorg server is running |
| `nvidia-suspend`, `nvidia-resume` and `nvidia-hibernate` services are enabled and hooked into system suspend and hibernate | Manual suspend now goes through the NVIDIA driver's sleep path. Untested. The desktop is set not to suspend when idle on mains power |
| The NVIDIA Vulkan registration files refer to `libGLX_nvidia.so.0`, which was not installed | Inert; at worst the Vulkan loader logs that it cannot load them |
| `nvidia-suspend.service`, `nvidia-resume.service`, `nvidia-sleep.sh` and `/usr/lib/systemd/system-sleep/nvidia`, owned by `nvidia-kernel-common-595`, were overwritten with 470 versions | `dpkg -V` reports them as modified |

The package set itself changed only by adding `dkms` (which also created the empty stub
`/etc/modprobe.d/dkms.conf`).

## 6. Verification results on the boot when the driver was installed (began 10:43)

The reboot check is in section 12.

| Check | Result |
|---|---|
| `nvidia-smi` | Pass: two "Tesla K80", Driver Version 470.256.02, CUDA Version 11.4, 11441 MiB each |
| Module loaded and matching the driver | Pass: `/proc/driver/nvidia/version` reports kernel module 470.256.02; `modinfo` reports 470.256.02 with `vermagic 7.0.0-44-generic`; `libcuda.so.1` points at 470.256.02 |
| Modules loaded | `nvidia`, `nvidia_uvm`, `nvidia_modeset`. Both K80s bound to `nvidia`. `nouveau` is still loaded from boot but is not bound to them |
| DKMS | `nvidia/470.256.02, 7.0.0-44-generic, x86_64: installed` |
| Device nodes | `/dev/nvidia0`, `/dev/nvidia1`, `/dev/nvidiactl`, `/dev/nvidia-uvm`, `/dev/nvidia-uvm-tools`, `/dev/nvidia-modeset` exist. `nvidia-modprobe` was not needed |
| GPU health | ECC errors 0, retired pages 0 on both |
| Real compute, device 0 (03:00.0) | **Pass.** Vector-add kernel correct; 4,194,304 threads x 500,000 dependent multiply-adds in 3.05 s (1375 GFLOP/s); sampled results match a CPU reference within 1% |
| Real compute, device 1 (04:00.0) | **Pass.** Vector-add kernel correct; same load in 3.09 s (1356 GFLOP/s); results match the reference |
| Under load (sampled by `nvidia-smi`) | Both: 100% utilisation, 875 MHz. Device 0: 120-122 W, 73-74 C. Device 1: 119-127 W, 46-49 W. Limit is 149 W |
| Process visible to `nvidia-smi` | The test process listed on both GPUs, 71 MiB each |
| CUDA managed (unified) memory | **Not available.** `cuMemAllocManaged` fails on both GPUs; the kernel log shows the patch's "Unable to call vm_flags_(set|clear) on uvm_mmap" message |
| Kernel log, failures | No `RmInitAdapter` failures, no Xid errors, no oops |
| Kernel log, other | See section 7: one warning at module load, nine sanitizer reports |
| Kernel, `/boot`, GRUB config, held packages, mounts | Identical to the baseline |
| Addresses, routes, NetworkManager state, saved connections, radio state | Identical to the baseline |
| Wi-Fi driver and firmware | Unchanged. Scans normally (56 access points before, 62 and 54 in later scans). Still not associated |
| Bluetooth | Unchanged: controller powered, service active since boot. Still no paired device to test against |
| Ethernet and Internet | Up and working (same address and default route; HTTP 200 from archive.ubuntu.com and github.com) |
| AMD graphics, audio, NVMe, SATA, USB | Same drivers bound as before |

The compute test needs no CUDA toolkit and no root: hand-written PTX kernels run through the driver
API. Source: `k80-investig-tools/k80_driver_test.c` and `k80_kernels.ptx`. Output:
`$K/compile-check/sustained-run.log`, samples in `sustained-run-samples.txt`. Post-install snapshot:
`$K/baseline-post-install/`.

Not verified on that boot: anything after a reboot (covered in section 12), and still not verified:
a full CUDA 11.x toolchain build (for example in the CUDA 11.4 container); suspend and resume; Wi-Fi
traffic end to end. A Bluetooth connection was verified later (section 12).

## 7. Known issues and caveats

1. **Kernel warning at every module load:** "Unpatched return thunk in use. This should not happen!"
   (once per boot, `WARN_ONCE`). Cause: the patch that switches off the kernel's `objtool` pass, so the
   module carries none of the tables the kernel uses to rewrite indirect-branch and return sites. On
   this CPU the kernel reports Retbleed as "Not affected" and would have turned those sites into plain
   returns, so no protection that applies here is being bypassed. Effects: the warning, the
   "previously warned" taint flag, and slower returns inside NVIDIA's glue code. On a CPU that relies
   on return thunks it would be a real gap. Kernel taint is now `P W O E` (12801).
2. **Sanitizer reports:** nine `UBSAN: array-index-out-of-bounds` reports in `nvidia-uvm`
   (`uvm_pmm_gpu.c`, `uvm_mmu.c`), each location once, during the first CUDA program. This kernel is
   built with strict array-bounds checking, which NVIDIA's open-source code inherits; NVIDIA uses
   zero-length trailing arrays (`uvm_gpu_chunk_t *subchunks[0]`), which that check reports on every
   access. I confirmed the reported line (2277) is such an access; the other eight are the same
   pattern by message. Harmless, but expect these stack traces in the journal after a reboot.
3. **Managed (unified) memory does not work** (verified, section 6). Ordinary device memory does.
4. **Device 1 reports 100% utilisation while idle**, with no process and idle-level power; device 0
   reports 0%. Both show 100% under real load. Do not trust device 1's utilisation figure. Cause not
   determined.
5. **Heat:** device 0 runs much warmer than device 1 (73-76 C idle in the active state, 62 C once it
   powers down; 74 C during the 3-second test). The K80 is passively cooled and depends on case
   airflow. Watch temperatures under a real sustained workload.
6. **Persistence mode is off** and no persistence daemon is installed: the GPUs power down to about
   30 W each when unused and take a moment to wake. That is the default and saves heat.
7. **The driver is end-of-life** and unsupported by NVIDIA on kernel 7.0.
8. **Workloads need CUDA 11.x.** The driver exposes CUDA 11.4. The host's CUDA 12.4 toolkit cannot
   compile for the K80 (`nvcc -arch=sm_37` is rejected), and CUDA 12 containers cannot drive it.
9. **Suspend and hibernate** now run NVIDIA's sleep hooks and are untested. Automatic suspend when
   idle is off for mains power in the desktop settings.
10. **Future kernel updates** make DKMS rebuild the module. The series covers kernels up to 7.4; if a
    later kernel breaks the build, the K80s are unavailable on that kernel and the system still boots
    and networks normally.
11. **Secure Boot:** if it is ever enabled, the module will not load unless the DKMS key is enrolled.
12. **Two harmless messages at every boot.** `NVRM: API mismatch: the client has the version 595.99.02`
    comes from `nvidia-powerd`, a daemon left over from Ubuntu's 595 packages: it starts, cannot talk
    to the driver, and exits. `nvidia: Process '/sbin/modprobe nvidia-drm' failed with exit code 1`
    comes from Ubuntu's udev rule, which tries to load `nvidia-drm`; that module was deliberately
    not installed.
13. **Sanitizer reports recur after each reboot**, the first time a program creates CUDA contexts
    (nine reports, each location once per boot).

## 8. Rollback

**Back to the state in section 1:**

```sh
sudo nvidia-installer --uninstall          # removes the installer's files, restores what it backed up
sudo dkms remove nvidia/470.256.02 --all   # if still listed by: dkms status
sudo apt-get remove -y dkms                # optional
```

The installer keeps its backups under `/var/lib/nvidia/`, which only root can read, so I could not
confirm from outside that the removed 595 libraries are there. If they are not restored, this puts
the Ubuntu package's files back:

```sh
sudo apt-get install --reinstall libnvidia-compute-595 nvidia-kernel-common-595 ocl-icd-libopencl1
```

The kernel was never changed, so no boot entry or bootloader change needs undoing.

**If the machine fails to boot after a reboot with the driver installed:** hold `Esc` (or `Shift`)
during boot to show the GRUB menu, edit the top entry, and add
`module_blacklist=nvidia,nvidia_uvm,nvidia_modeset` to the kernel command line. It will boot as it did
before the driver. Then uninstall as above.

## 9. Optional follow-ups (all need root; none is required for the K80s to work)

1. **The reboot check is done** (section 12). Nothing else is required for the K80s to work.
2. **Remove the kernel warning** by rebuilding with the `objtool` pass left on. On this exact kernel
   that builds with 0 errors (about 34,000 non-fatal warnings about NVIDIA's blob); I built it in
   user space but have never loaded it:

   ```sh
   sudo sed -i '/^nvidia\.o nvidia-modeset\.o: override objtool-enabled =$/d' /usr/src/nvidia-470.256.02/Kbuild
   sudo dkms remove nvidia/470.256.02 --all
   sudo dkms add nvidia/470.256.02 && sudo dkms build nvidia/470.256.02 && sudo dkms install nvidia/470.256.02
   # then reboot, or with nothing using the GPUs: sudo modprobe -r nvidia_uvm nvidia_modeset nvidia
   ```

   To undo: put the line back and rebuild the same way.
3. **Restore Ubuntu's OpenCL loader** (NVIDIA's OpenCL should keep working with it; unverified):
   `sudo apt-get install --reinstall ocl-icd-libopencl1`.
4. **If you use manual suspend,** test it with nothing unsaved, or switch the NVIDIA sleep hooks off:
   `sudo systemctl mask nvidia-suspend.service nvidia-resume.service nvidia-hibernate.service`.
5. **Decide what to do with the CUDA 12.4 packages.** They remain installed, keep `libnvidia-compute-590`
   and `-595` as dependencies, and can no longer run programs on the host.
6. **A full toolchain test** (optional; my driver-API test already proved the GPUs compute):

   ```sh
   sudo docker run --rm --gpus all \
        -v /home/livingroom/JAWBS/k80-investig-tools:/t:ro -w /tmp \
        nvidia/cuda:11.4.3-devel-ubuntu20.04 \
        bash -c "nvcc -arch=sm_37 -o t /t/k80_cuda_test.cu && ./t"
   ```

   `k80_cuda_test.cu` is a plain CUDA C++ version of the same test (about 90 lines; compile-checked
   only against a newer GPU generation, since the host toolkit cannot target the K80).

## 10. Corrections to my own earlier statements and missteps

None of these changed the system; all are recorded so they are not repeated.

- My proposal said the installer would not touch graphics-stack files. It replaced the OpenCL loader
  and installed the Xorg driver file (section 5).
- My proposal did not foresee the removal of the 595 library files, the signing key, or the sleep hooks.
- An early query of the package index returned nothing because of a faulty pattern; redone with a
  proper parser.
- `modprobe --alias` does not exist here; the first replacement for it hung on USB patterns and was
  rewritten with a linear matcher.
- I looked for the built modules in the wrong subfolders and reported them missing; they are in `kernel/`.
- Two greps mis-counted because of padded `modinfo` output; redone.
- In the compute test I loaded legacy 32-bit driver entry points (reported 4 GiB instead of 11.4 GiB),
  declared too few registers in the PTX, passed the JIT log size as a pointer (crashed my own test
  process), and used a wrong plausibility bound. Each was found from the evidence and fixed.
- I printed an ELF file to the terminal by mistake while listing installed files.
- After the reboots I briefly treated three boots and two crash reports as a possible crash. The
  owner confirmed the reboots were deliberate; the crash reports were then traced to logout.
- My first two attempts to decode the crash files failed (a marker line, then per-line base64
  encoding); the third worked. One check of mine counted systemd's summary line as a failed unit;
  the true count was zero.

## 11. Files

| Path (under `$K` unless stated) | Content |
|---|---|
| `baseline-pre-change/`, `baseline-post-install/`, `baseline-post-reboot/` | System snapshots before the change, after the install, and after the reboots, with SHA256SUMS |
| `evidence/checksums-and-versions.txt` | Checksums of the installer, every patch, the built modules, and the 22.04 packages inspected |
| `evidence/driver-support-current-vs-6.8.0-40.txt` | Per-device driver comparison between the two kernels |
| `evidence/installed-files.txt` | Every file the installation wrote |
| `nvidia-run/NVIDIA-Linux-x86_64-470.256.02.run` | Verified installer (about 260 MB) |
| `nvidia-src/` | Extracted package with the 22 patches applied, as installed |
| `nvidia-src-objtool-test/` | User-space build with the `objtool` bypass left out (`build-objtool-enabled.log`) |
| `jammy-kernel-6.8.0-40-debs/`, `jammy-kernel-6.8.0-40-root/` | The 22.04 kernel packages and the unpacked module tree |
| `patch-review-changed-lines.txt`, `build.log`, `patch-apply.log` | Patch review and first compile test |
| `compile-check/sustained-run.log`, `compile-check/sustained-run-samples.txt`, `compile-check/sustained-run-post-reboot.log` | Compute test output, `nvidia-smi` samples, and the repeat run after the reboots |
| `repo-joanbm-470xx-linux-mainline/`, `repo-haxllo-470xx-linux-7.0/` | The two patch projects (second one rejected) |
| `/home/livingroom/JAWBS/k80-investig-tools/` | `capture-baseline.sh`, `k80_driver_test.c`, `k80_kernels.ptx`, `k80_cuda_test.cu`, `apport_core.py`, lookup helpers |

The investigation files take about 3.2 GB and are safe to delete once you no longer need them.

## 12. Reboot verification (13:22 to 13:36 on 2026-11-24)

The owner rebooted three times: at 13:22, 13:25 and 13:26. All three boots ended through systemd's
normal reboot path (logind "The system will reboot now!", filesystem unmounted cleanly), and the root
filesystem was reported clean on the way back up. There was no kernel crash.

### The boot that began at 13:27:48 (snapshot: `$K/baseline-post-reboot/`)

| Check | Result |
|---|---|
| Driver loads on its own | **Pass.** `nvidia` loaded at 6.06 s, both K80s enabled by 6.32 s, `nvidia-uvm` by 6.99 s. That is before Bluetooth (7.88 s) and networking (8.58 s) came up. Nobody had to run anything |
| `nvidia-smi` | Pass: two "Tesla K80", driver 470.256.02, 11441 MiB each |
| Module and DKMS | Pass: `nvidia`, `nvidia_uvm`, `nvidia_modeset` loaded from `updates/dkms`, version 470.256.02; `dkms status` reports installed |
| Device nodes | Pass: `/dev/nvidia0`, `/dev/nvidia1`, `/dev/nvidiactl`, `/dev/nvidia-uvm` |
| Real compute | **Pass on both GPUs:** device 0 in 3.07 s (1367 GFLOP/s), device 1 in 3.08 s (1361 GFLOP/s), results matching the CPU reference |
| Kernel log | The expected single warning at module load and nine sanitizer reports (from the compute test). No `RmInitAdapter` failure, no Xid, no oops |
| System health | 0 failed systemd units; Docker active with its container interfaces back; display still on the AMD adapter in a Wayland session |
| Kernel, command line, routes, saved connections, radio state | Identical to the original baseline |
| Ethernet and Internet | Pass: same address 10.0.0.18, same default route, HTTP 200 from archive.ubuntu.com and github.com |
| Wi-Fi | Pass: same driver and firmware, initialised in the same order as the original boot, radio on, scanning (48 to 62 access points across scans). Still not associated, so no traffic test |
| Bluetooth | **Pass, end to end:** controller powered, service active, and a Bluetooth keyboard and a Bluetooth mouse are connected and registered as live input devices |
| Other drivers | Unchanged: AMD graphics, audio, NVMe, SATA, USB4/Thunderbolt, USB controllers all bound as before |
| Loaded modules | Differences: `nouveau` and its two helpers are no longer loaded (blacklisted since the driver was installed), the three NVIDIA modules are new, `uhid` is new (Bluetooth keyboard and mouse), and `uas`, `usb_storage`, `exfat`, `inet_diag`, `tcp_diag` are absent because the device or tool that loads them is not in use |

### Differences from the morning baseline that are not NVIDIA-related

- **Bluetooth controller mode.** The controller is now discoverable, pairable and scanning, with extra
  services registered. The GNOME Bluetooth settings panel is open, which is what puts it in that
  state. The keyboard and mouse were not paired when the morning baseline was taken.
- **A USB flash disk is no longer connected.** "General USB Flash Disk" (`21c4:3000`) was the 19th USB
  device this morning. The other 18 are identical, USB enumeration had zero errors, and all six USB
  controllers kept their drivers. It looks unplugged; if it is still in a port, that port needs checking.
- Docker gave its container interfaces new names after the restart, and the uptime, process ID and
  scan-count fields naturally differ.

### Two crash reports in `/var/crash` during the reboots (not caused by the driver)

`_opt_ZCode_zcode.1000.crash` (13:22:07) and `_opt_LM-Studio_lm-studio.1000.crash` (13:25:33), both
SIGTRAP. Each is dated within one second of a reboot request. Both apps log the same sequence as the
session closed: their network service was killed, then "GPU process launch failed: error_code=1002"
repeatedly, and LM Studio ends with "FATAL ... GPU process isn't usable. Goodbye." That is how
Chromium-based applications terminate when their helper processes are killed at logout. In the ZCode
process that crashed, 124 shared libraries were loaded and none were from the NVIDIA driver. ZCode
did not produce a report on the second reboot, so it is a logout race, not a fixed behaviour. The two
reports can be deleted.

### Housekeeping

- I removed `_usr_lib_cargo_bin_coreutils_timeout.1000.crash`, which my own faulty test produced at
  13:09, and the two copies of the core dumps I extracted for analysis (2.2 GB). The two application
  reports above were left in place.
- `nvidia-powerd` and the udev `nvidia-drm` message are in section 7, item 12. **Both now fixed**
  (section 13).

## 13. Persistent fix (2026-11-26): driver hardening + GGUF inference via Vulkan

Owner approved and ran two scripts as root: `apply-persistent-fix.sh` and `apply-persistent-fix2.sh`
(both in `$K`). All steps verified with system configuration only — no `LD_LIBRARY_PATH`, no
`VK_ICD_FILENAMES` override.

### Why Vulkan, not CUDA
K80 is Kepler **sm_37**, exposed as **CUDA 11.4**. Modern llama.cpp (build b12678) dropped Kepler for
its CUDA backend (needs sm_50+ / CUDA 11.7+). The working backend is **Vulkan**. The 470 driver's
Vulkan ICD had been registered but was non-functional because the installer ran with
`--no-opengl-files`, so `libGLX_nvidia.so.0` and its dependencies did not exist.

### B — GGUF inference (Vulkan) made persistent
Installed the 470.256.02 GL/Vulkan libraries the installer had skipped, into
`/usr/lib/x86_64-linux-gnu/`, then `ldconfig`:
`libGLX_nvidia.so.470.256.02` (+ `libGLX_nvidia.so.0` symlink), `libnvidia-glcore`,
`libnvidia-glsi`, `libnvidia-tls`, `libnvidia-glvkspirv`. The existing
`/etc/vulkan/icd.d/nvidia_icd.json` (library_path `libGLX_nvidia.so.0`) now resolves.
Verified: `vulkan_enum` reports both K80s (api 1.2.175, 11520 MiB each); llama.cpp loads
Qwen2.5-0.5B-Q4_0 and generates on `Vulkan0 (Tesla K80)` at ~40-140 t/s depending on prompt length.

### A — driver hardening
- **Persistence daemon:** created `/etc/systemd/system/nvidia-persistenced.service` (runs
  `/usr/bin/nvidia-persistenced --user root`, Type=forking) and `systemctl enable --now`. Result:
  `persistence_mode=Enabled` on both K80s; idle power-cycling and the phantom 100 %-util / 81 °C
  idle readings (section 7.4/7.5) are gone.
- **Leftover 595 `nvidia-powerd`:** `systemctl mask nvidia-powerd` (the "API mismatch 595.99.02"
  message, section 7.12).
- **`nvidia-drm` boot message:** `nvidia-drm` was deliberately not installed (section 5). The udev
  rule `/lib/udev/rules.d/71-nvidia.rules` runs `modprobe nvidia-drm`, which failed noisily. Added
  `/etc/modprobe.d/blacklist-nvidia-drm.conf` with `install nvidia-drm /bin/true` so the trigger is a
  silent no-op. (The package udev rule is untouched.)

### Rollback (section 13)
```sh
sudo systemctl disable --now nvidia-persistenced
sudo rm /etc/systemd/system/nvidia-persistenced.service
sudo systemctl unmask nvidia-powerd
sudo rm /etc/modprobe.d/blacklist-nvidia-drm.conf
sudo rm /usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.0 \
        /usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.470.256.02 \
        /usr/lib/x86_64-linux-gnu/libnvidia-glcore.so.470.256.02 \
        /usr/lib/x86_64-linux-gnu/libnvidia-glsi.so.470.256.02 \
        /usr/lib/x86_64-linux-gnu/libnvidia-tls.so.470.256.02 \
        /usr/lib/x86_64-linux-gnu/libnvidia-glvkspirv.so.470.256.02
sudo ldconfig
```

### How to run GGUF inference from now on
Use a llama.cpp Vulkan build (staged: `$K/llamacpp-vulkan-test/extracted/llama-b12678`). No special
environment is needed; the system Vulkan ICD now finds the K80s. Example:
```sh
cd $K/llamacpp-vulkan-test/extracted/llama-b12678
./llama cli -m /path/to/model.gguf -p "..." -n 32 --temp 0
# optional: GGML_VK_VISIBLE_DEVICES=0 (or 1) to pin a specific K80
```
