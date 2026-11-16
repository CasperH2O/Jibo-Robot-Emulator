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
| Console on `ttyS0` | Console on `ttyAMA0` | Different serial hardware |

## Partitions

None. The six partitions hold exactly the bytes of the image or backup they came from, except
`var` (p5), which is per-robot state and is seeded by the profile (mode, later identity and
credentials) the way first-time setup would write it.
