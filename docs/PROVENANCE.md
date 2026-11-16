# Provenance

Where each fact about the robot that this repository's code relies on can be checked. One line
per fact. "Image" means a robot OS image a developer can obtain (see
[BRING-YOUR-OWN.md](BRING-YOUR-OWN.md)); "robot" means observation on a real robot.

| Fact | Used by | Source |
|---|---|---|
| Partition names and order (rootfsA, rootfsB, recovery, services, var, skills) and their mount points | `scripts/build-disk` | Image: `/etc/fstab`; the partition names shown by the community flashing tools |
| Kernel version 3.10.104 | `kernel/` | Image: version string inside `/boot/jibo.fit`, and `/lib/modules/3.10.104` |
| `/var/jibo/mode.json` gates the registry, X and the system manager | profiles | Image: `/etc/init.d/S69start-X11`, `S75jibo-service-registry`, `S78jibo-system-manager`, `/usr/bin/jibo-getmode` |
| The robot's console is `ttyS0` | `vhw/init.c` | Image: `/etc/inittab` |
| `eth0` has the static address 172.24.84.101/24 | `robotemu/emulator.py` | Image: `/etc/network/interfaces` in the var partition image |
| Both root slots hold a filesystem after flashing | `robotemu/disk.py` | Image: `/etc/first_boot_resize` in the var partition image resizes the filesystem on both |
| var is 500 MiB and skills is 10,991,139,328 bytes | `robotemu/disk.py` | README of the community DFU flashing toolkit |
| rootfsA and rootfsB are 1000 MiB, recovery 50 MiB, services 2000 MiB | `robotemu/disk.py` | **To confirm on a robot** (`cat /proc/partitions`). The images fit either way, and the robot's first boot grows each filesystem to its partition |
