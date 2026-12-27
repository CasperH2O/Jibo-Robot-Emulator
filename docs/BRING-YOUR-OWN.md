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

## What a profile says

A profile is a file `profiles/<name>.json`; every script takes that name. Its settings:

| Setting | What it does | Without it |
|---|---|---|
| `"name"` | The virtual robot's name: its state is kept under `data/robots/<name>/`, and its made-up identity is `robot-emu-<name>`. Letters, digits, dashes and underscores, beginning with a letter or a digit, at most 40; no two profile files may have the same. A copy of a profile under another file name with its own `"name"` is another robot | required |
| `"description"` | For people | |
| `"image"` | Where the partitions come from. `"kind": "flash-archive"` is a downloaded OS image, pinned by address, size and SHA-256 (`scripts/fetch-image`); `"kind": "backup-set"` is a backup of your own robot (`scripts/import-backup`). The `"id"` names the directory under `data/images/`; profiles with the same id share the image, which is never changed | required |
| `"mode"` | The robot's mode on a newly built disk: `int-developer`, `developer`, `normal` or `oobe` | required for a downloaded image; a backup keeps the robot's own |
| `"identity"` | Values of your own for the made-up identity: `serial_number`, `name`, `cpuid`, `wifi_mac` | `VM0000000001`, `robot-emu-<name>`, and so on |
| `"strip_identity"` | For a backup: `true` gives the made-up identity and host name instead of the robot's own, removes its keys for a cloud and the Wi-Fi networks it knows, and checks that nothing else on the partition still names the robot (see below) | the clone is the robot it was copied from |
| `"internet"` | `false` keeps the robot from the internet: it reaches this machine and nothing else | the robot reaches the internet through its wired port |
| `"timescale"` | How many times slower than yours the robot's clock runs: 1, 2, 4, 8 or 16; 1 is real time ([DEVIATIONS.md](DEVIATIONS.md), Time). `ROBOTEMU_TIMESCALE` in the environment overrides it while it is set, with the same values | 4 |
| `"audio": {"speech_enhancement": false}` | Turns off the microphone array's processing, which the emulated processors cannot keep up with at time scale 1; at 2 they nearly can ([DEVIATIONS.md](DEVIATIONS.md), Configuration) | on, as on a robot |
| `"screen": {"forward_gl": false}` | The robot draws a skill's 3D graphics itself, whether or not a browser shows it ([DEVIATIONS.md](DEVIATIONS.md), Skill runtime) | a browser showing the robot draws them |
| `"cloud"` | Where the robot's cloud is; see [Giving the robot a cloud](#giving-the-robot-a-cloud) | the robot's host names are left alone |

`"mode"`, `"identity"` and `"strip_identity"` are used when the disk is built
(`scripts/build-disk`); the others at every start. `scripts/emu <profile> start --mode <mode>`
changes the mode of a disk that exists, from then on.

## A clone of your own robot

A backup set, as the [Jibo DFU Mod Toolkit](https://github.com/Paskooter/Jibo-DFU-Mod-Toolkit)
writes one (*Back up every partition*), is a `backup-set.json` and one image
per partition of the robot. The `clone` profile builds a virtual robot from it:

```sh
scripts/import-backup clone ~/backups/2026-01-01_00-00-00Z.zip
scripts/build-disk clone
scripts/emu clone start
```

- The clone **is** your robot as it was: its mode, name, serial number, and any keys for a
  cloud. Do not let both be online as the same robot. `"strip_identity": true` in the profile
  gives the clone a made-up identity and host name and removes the keys and the Wi-Fi
  networks when the disk is built; `"mode"` gives it a mode other than the robot's.
- What `"strip_identity"` does to the copy of the var partition: the files that say who the
  robot is (its identity, its keys, its host name and hosts file, its Wi-Fi settings) are
  overwritten on the partition before they are replaced or removed, since removing a file
  leaves what was in it. Then the whole partition is searched for the robot's old serial
  number, name, processor id, Wi-Fi address, host name and cloud keys, as its files give them
  once the partition's journal has been played back: what is found in space nothing uses is
  overwritten too. If a file in use still names the robot (a log, say, or a setting kept in
  its Wi-Fi or hosts file), no disk is built, and the message says which kind of value is in
  which file, never the value itself. Nor is a disk built from a backup whose identity or key
  file cannot be read: what it holds could not be searched for. A value shorter than six
  characters cannot be told from ordinary text and is not searched for; the build says so.
- The backup holds no bootloader settings, so the clone starts from its first root partition.
- Without a `"timescale"` the clone's clock runs four times slower than yours. An OS from 2018
  on keeps up at 2, as in the Phoenix profile, and at 1 on a fast host with nothing else to
  do; an earlier one does not keep up at 1
  ([DEVIATIONS.md](DEVIATIONS.md), Time).
- A robot that was never set up shows its first-time set-up and stays there: set-up needs a
  camera, which the virtual robot lacks.
- To keep several clones, copy `profiles/clone.json` under another name with that `"name"`.
  With the same image `"id"` they are built from the same backup, which is never changed;
  each has its own disk. `profiles/be.json` is such a copy, for the upgrade of a robot that
  was never set up to BE/5x1.
- A clone reaches the internet, as a robot does through its Wi-Fi
  ([DEVIATIONS.md](DEVIATIONS.md), Machine and kernel). What a clone tells a server, it tells it
  as the robot it was copied from: give it a made-up identity (`"strip_identity": true`) unless
  that robot is switched off for good. `"internet": false` in its profile keeps the way out
  closed by giving the robot no default route: a setting inside the robot, not a wall. Do not
  rely on it to contain an image you do not trust.
- The upgrade to BE/5x1 that its community describes for a robot that was never set up can be
  done on such a copy, step by step in the [README](../README.md#5x1): start it in the developer mode the upgrade asks for, and run the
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
  ([DEVIATIONS.md](DEVIATIONS.md), Configuration). At 1 the BE software leaves the robot
  no time to spare: it speaks 1.7 times slower than it should, and the 5x1 cloud takes
  4 to 26 seconds over a question.
- In mode `normal`, keep the built-in page open in a browser from the start, or anything else
  that joins the bridge as a page does. Without one the robot draws BE's graphics itself and BE
  falls behind: a first touch is lost, and a spoken request is answered with a greeting.
- An upgraded copy takes a later update as a robot does, with the robot's own updater. In the
  copy (`scripts/emu be shell`), as root: `jibo-get-update` asks the update server for a
  package newer than the one installed, `jibo-download-update` fetches it, and
  `jibo-apply-update` hands it over, called with the display and its key
  (`DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority`). The robot then restarts twice by itself. BE's own
  panel offers the same updates and cannot install them in the copy. Take a snapshot first, as for the upgrade.
- Keep the finished copy as a snapshot and start every test from it:
  `scripts/emu be snapshot <name>` once, `scripts/emu be restore <name>` before each test. A
  stop in mode `normal` can end in a power cut. For a snapshot of a robot that was shut down
  cleanly and starts in mode `normal`: start it in the developer mode
  (`scripts/emu be start --mode int-developer`), write the mode back in the robot
  (`echo '{"mode": "normal"}' > /var/jibo/mode.json`), and stop it. A snapshot belongs to its
  profile; another profile cannot take it yet.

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

- Linux on x86-64 (WSL2 works). It is built and tested on Ubuntu 24.04: `scripts/setup`
  unpacks pinned `.deb` files of that release with `dpkg-deb`, and `qemu/build.sh` links
  against that release's libraries.
- Python 3.11 or newer, `curl`, `patch`, `openssl` (for a profile that maps cloud host names),
  `e2fsprogs` (`debugfs`, `e2fsck`), `sgdisk` (package `gdisk`), and `bc` and `perl` for
  `kernel/build.sh`. `scripts/setup --check` lists which of these tools are missing.
- For `qemu/build.sh` also these packages of the system: `zlib1g`, `libpixman-1-0`, `libffi8`,
  `libpcre2-8-0`, and `/usr/bin/python3`. It stops and names what is missing. The binary is
  compiled for a fixed processor, x86-64-v2, so that it runs on any x86-64 host of the last
  fifteen years; `QEMU_MCPU` names another. After a change to `qemu/patches/` it unpacks the
  source afresh and builds again.
- No root, no KVM, no Docker needed. About 12 GB of free disk for one profile, and 2 GB of
  memory in `/dev/shm` for the virtual robot's memory.
