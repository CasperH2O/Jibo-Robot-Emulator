# What is fetched for you, and what you bring

This repository contains no robot software. `scripts/setup` fetches the public build tools; a
profile obtains a robot image, or you supply one.

| Input | Where it comes from | In this repository |
|---|---|---|
| QEMU, Linux 3.10.104 source, ARM cross compiler, zig, make; Mesa and zlib sources and two Python build modules for the software OpenGL library | `scripts/setup` downloads them from their public homes. Every file is pinned by URL and SHA-256 in `setup/sources.lock.json`. | pins only |
| A robot OS image, one of: | | |
| · Phoenix OS full-flash image | `scripts/fetch-image phoenix` downloads it from the Phoenix service after you confirm. Pinned by SHA-256. | pins only |
| · A partition backup set of your own robot | You supply it (planned: `scripts/import-backup`). | never |
| A cloud for the robot to talk to | You run or choose it. A profile holds only its address. | never |
| Cloud account, robot identity, keys | Your own; a profile seeds them into the emulator's `/var`. | never |
| Built disks, snapshots, logs | Generated under `data/`, which git ignores. | never |

`scripts/setup --check` reports which inputs are present.

## Host requirements

- Linux on x86-64 (WSL2 works). Debian or Ubuntu for now: `scripts/setup` unpacks `.deb`
  files with `dpkg-deb`.
- Python 3.11 or newer, `curl`, `patch`, `e2fsprogs` (`debugfs`, `e2fsck`), `sgdisk`.
- No root, no KVM, no Docker needed. About 12 GB of free disk for one profile, and 2 GB of
  memory in `/dev/shm` for the virtual robot's memory.
