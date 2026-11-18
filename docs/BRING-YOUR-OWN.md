# What is fetched for you, and what you bring

This repository contains no robot software. `scripts/setup` fetches the public build tools; a
profile obtains a robot image, or you supply one.

| Input | Where it comes from | In this repository |
|---|---|---|
| QEMU (the distribution's build, and the source of ours with the packages to build it), Linux 3.10.104 source, ARM cross compiler, zig, make, `perf`; Mesa and zlib sources and two Python build modules for the software OpenGL library | `scripts/setup` downloads them from their public homes. Every file is pinned by URL and SHA-256 in `setup/sources.lock.json`. | pins only |
| A robot OS image, one of: | | |
| · Phoenix OS full-flash image | `scripts/fetch-image phoenix` downloads it from the Phoenix service after you confirm. Pinned by SHA-256. | pins only |
| · A partition backup set of your own robot | You supply it (planned: `scripts/import-backup`). | never |
| A cloud for the robot to talk to | You run or choose it. A profile holds only its address. | never |
| Cloud account, robot identity, keys | Your own; a profile seeds them into the emulator's `/var`. | never |
| Built disks, snapshots, logs | Generated under `data/`, which git ignores. | never |

`scripts/setup --check` reports which inputs are present.

## Giving the robot a cloud

A profile's `cloud` section says where the robot's cloud is; this repository starts no server.

```json
"cloud": {
  "hosts": {"api.jibo.io": "http://127.0.0.1:9012", "neo-hub.jibo.io": "http://127.0.0.1:9000"},
  "credentials": "cloud/credentials.json",
  "trust": ["/etc/ssl/certs/ca-certificates.crt"]
}
```

- **`hosts`**: each host name the robot uses for its cloud, and the plain-HTTP address of the
  server that should answer for it. The Phoenix profile maps the three names of the Phoenix
  image to a Phoenix server on this machine at its usual ports. Leave `hosts` empty to let the
  robot reach the real names on the internet.
- **`credentials`**: a file under `data/robots/<profile>/` holding the keys your cloud issued when
  you registered a robot there: `{"accessKeyId": "...", "secretAccessKey": "...", "region": "api"}`.
  Register the robot under the name in its identity, `robot-emu-<profile>`. Until the file
  exists the robot behaves as one that was never set up: the main skill waits at its start-up
  picture. The file never leaves `data/`.
- **`trust`**: the files on the robot that list the certificate authorities it trusts.

[DEVIATIONS.md](DEVIATIONS.md) says what the launcher does with these. After a change, stop
and start the emulator.

## Host requirements

- Linux on x86-64 (WSL2 works). Debian or Ubuntu for now: `scripts/setup` unpacks `.deb`
  files with `dpkg-deb`.
- Python 3.11 or newer, `curl`, `patch`, `e2fsprogs` (`debugfs`, `e2fsck`), `sgdisk`.
- No root, no KVM, no Docker needed. About 12 GB of free disk for one profile, and 2 GB of
  memory in `/dev/shm` for the virtual robot's memory.
