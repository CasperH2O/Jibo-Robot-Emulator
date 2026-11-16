# Provenance

Where each fact about the robot that this repository's code relies on can be checked. One line
per fact. "Image" means a robot OS image a developer can obtain (see
[BRING-YOUR-OWN.md](BRING-YOUR-OWN.md)); "robot" means observation on a real robot.

| Fact | Used by | Source |
|---|---|---|
| Partition names and order (rootfsA, rootfsB, recovery, services, var, skills) and their mount points | `scripts/build-disk` | Image: `/etc/fstab`; the partition names shown by the community flashing tools |
| Kernel version 3.10.104 | `kernel/` | Image: version string inside `/boot/jibo.fit`, and `/lib/modules/3.10.104` |
| `/var/jibo/mode.json` gates the registry, X and the system manager | profiles | Image: `/etc/init.d/S69start-X11`, `S75jibo-service-registry`, `S78jibo-system-manager`, `/usr/bin/jibo-getmode` |
