# What is fetched for you, and what you bring

This repository contains no robot software. `scripts/setup` fetches the public build tools; a
profile obtains a robot image, or you supply one.

| Input | Where it comes from | In this repository |
|---|---|---|
| QEMU (the distribution's build, and the source of ours with the packages to build it), Linux 3.10.104 source, ARM cross compiler, zig, make, `perf`; Mesa and zlib sources and two Python build modules for the software OpenGL library | `scripts/setup` downloads them from their public homes. Every file is pinned by URL and SHA-256 in `setup/sources.lock.json`. | pins only |
| A robot OS image, one of: | | |
| · Phoenix OS full-flash image | `scripts/fetch-image phoenix` downloads it from the Phoenix service after you confirm. Pinned by SHA-256. | pins only |
| · A partition backup set of your own robot | You supply it: `scripts/import-backup clone <the set, a directory or a .zip>` checks every partition image against the set's own sizes and checksums and copies it under `data/`. | never |
| A cloud for the robot to talk to | You run or choose it. A profile holds only its address. | never |
| Cloud account, robot identity, keys | Your own; a profile seeds them into the emulator's `/var`. | never |
| Built disks, snapshots, logs | Generated under `data/`, which git ignores. | never |

`scripts/setup --check` reports which inputs are present.

## A clone of your own robot

A backup set, as the community's backup tools write one, is a `backup-set.json` and one image
per partition of the robot. The `clone` profile builds a virtual robot from it:

```sh
scripts/import-backup clone ~/backups/2026-01-01_00-00-00Z.zip
scripts/build-disk clone
scripts/emu clone start
```

- The clone **is** your robot as it was: its mode, name, serial number, and any keys for a
  cloud. Do not let both be online as the same robot. `"strip_identity": true` in the profile
  gives the clone a made-up identity and host name and removes the keys when the disk is built; `"mode"`
  gives it a mode other than the robot's.
- The backup holds no bootloader settings, so the clone starts from its first root partition.
- Without a `"timescale"` the clone's clock runs four times slower than yours. An OS from 2018
  on can run at 1, as the Phoenix profile does; an earlier one cannot
  ([DEVIATIONS.md](DEVIATIONS.md), Time).
- A robot that was never set up shows its first-time set-up and stays there: set-up needs a
  camera, which the virtual robot lacks.
- To keep several clones, copy `profiles/clone.json` under another name with that `"name"`.
  With the same image `"id"` they are built from the same backup, which is never changed;
  each has its own disk. `profiles/be.json` is such a copy, for the upgrade of a robot that
  was never set up to BE/5x1.
- A clone reaches the host and nothing else. `"internet": true` in its profile gives it a way
  out, as a robot has through its Wi-Fi ([DEVIATIONS.md](DEVIATIONS.md), Machine and kernel).
  Give it a made-up identity first (`"strip_identity": true`) unless the robot itself is
  switched off for good: what a clone tells a server, it tells it as that robot.
- The upgrade to BE/5x1 that its community describes for a robot that was never set up can be
  done on such a copy: start it in the developer mode the upgrade asks for, and run the
  community's commands in it (`scripts/emu be shell`). The robot's own updater then restarts
  the copy three times; about half an hour at time scale 2. Take a snapshot first
  (`scripts/emu be snapshot factory`): an update that fails cannot be tried again in a
  virtual robot. Afterwards the copy runs the BE software in mode
  `normal`. It speaks, moves and hears its wake word; what is said to it after that goes to
  the 5x1 cloud, which recognises it: BE's first meeting and its tutorial go through, and
  "Hey Jibo, what time is it" is answered. Answer its
  first question, "what's your name?", within a few seconds: left unanswered, the first
  meeting stops there until BE is started again.
- For the upgraded copy, as for the Phoenix image, `"audio": {"speech_enhancement": false}`
  and a `"timescale"` of 2 for mode `normal` are the settings to start from
  ([DEVIATIONS.md](DEVIATIONS.md), Configuration).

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
