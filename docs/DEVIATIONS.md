# Deviations from a real robot

Every way the virtual robot differs from a real one, by layer. A change that adds a difference
adds a line here in the same commit.

## Machine and kernel

| Real robot | Virtual robot | Why |
|---|---|---|
| NVIDIA Tegra K1 board, 4 × Cortex-A15, 2 GB RAM | QEMU `vexpress-a15`, Cortex-A15 | QEMU has no Tegra K1 machine |
| Vendor Linux 3.10.104 with board drivers | Upstream Linux 3.10.104 built for `vexpress-a15` | The vendor kernel supports only its own board |
| Bootloader loads the kernel from the root partition | QEMU loads our kernel directly | No bootloader is emulated |
| eMMC | SD card device, same `mmcblk0` naming | Closest device the machine offers |
| Console on `ttyS0` | Console on `ttyAMA0`; `/dev/ttyS0` is a link to it, so the robot's login prompt still appears | Different serial hardware |
| 4 CPU cores | 2 virtual cores | The machine description we use lists two; to be raised |
| Kernel loads driver modules from `/lib/modules` | Module loading is switched off; `modprobe` fails | Those modules were built for the robot's kernel and could crash this one. What we need is built in |
| Wi-Fi (`wlan0`), wired `eth0` unused | No Wi-Fi; `eth0` on QEMU's user network, using the robot's own static address 172.24.84.101 | No radio to emulate yet |
| GPU with the vendor X driver | No GPU; the X server gives up | Planned for P2 |
| Hardware watchdog | None; the robot's watchdog feeder exits | Planned for P1 |

## Boot

| Real robot | Virtual robot | Why |
|---|---|---|
| The kernel mounts the root partition and runs `/sbin/init` | Our `vhw/init.c` runs first from an initramfs, mounts the same root partition, then runs the same `/sbin/init` | The place to prepare virtual hardware without touching the partitions |
| No such thing | A root shell on the fourth serial port (`ttyAMA3`), started by `vhw/init.c` | Lets host tooling run commands in the guest. The robot's own login and SSH are untouched |

## Partitions

None. The six partitions hold exactly the bytes of the image or backup they came from, except
`var` (p5), which is per-robot state and is seeded by the profile (mode, later identity and
credentials) the way first-time setup would write it.
