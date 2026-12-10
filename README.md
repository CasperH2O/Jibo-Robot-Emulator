# Jibo Robot Emulator

Boot Jibo's real robot software in an emulator, with a browser as its body.

An independent community project, not affiliated with or endorsed by the owner of the Jibo
trademark.

The robot's actual OS image boots under QEMU with its own init, system manager, services and
skill runtime. Only the hardware is replaced: motor boards, microphones, speaker, screen and
touch become stubs that connect to a browser page. It has no cameras yet: the robot is blind.

**Status.** Two robots run this way: the Phoenix OS image, and a copy of a real robot's backup
that was taken through the BE/5x1 community's upgrade inside the emulator, by the robot's own
updater. Each boots with its own init, starts all its native services, drives emulated motor
boards with its real motion stack, and speaks and hears its wake word through a page in your
browser. Registered with its cloud, each shows its main skill, which your browser draws from
the skill's own WebGL calls, and answers "Hey Jibo, what time is it". The robot can be tipped,
lifted, touched and taken off its charger; its disk can be kept and put back; skills can be
installed; and its own updater installs an OS update and restarts into it. The upgraded copy
takes later updates as a robot does, from the 5x1 update server with the robot's own updater:
brought to the latest 5x1 software that way, it is kept as a snapshot, a "golden master" that
every test starts from ([docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md)). The Phoenix
robot and the upgraded copy run at half speed (time scale 2), where the robot speaks, moves and
listens without falling behind. With our own build of QEMU the Phoenix robot reaches real time
(time scale 1) in its developer mode on a fast laptop that has nothing else to do, and does
not hold it: there two runs in five of our check passed, and with the laptop in use its
sentences were stretched in every boot ([docs/PERFORMANCE.md](docs/PERFORMANCE.md)). The microphone array's processing (beam forming,
echo cancelling) is off in the profiles: at real time it does not keep up yet, and at half speed
nearly. [docs/DEVIATIONS.md](docs/DEVIATIONS.md) lists every difference from a real robot.

This repository contains **no robot software**. You download a community OS image or bring a
backup of your own robot; see [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md). It also ships
no cloud: the virtual robot talks to whichever server its profile points at.

## What it cannot do

- **See.** It has no cameras: the robot tracks no face and takes no photo. A robot that was
  never set up stays in its first-time setup, which needs a camera; give it keys for a cloud
  instead ([docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md)).
- **Join a Wi-Fi network.** Its radio is simulated and finds no network. It reaches the
  internet through a wired port instead (`"internet": false` in a profile closes that).
- **Hear with its whole microphone array.** Beam forming and echo cancelling are off in the
  profiles: the emulated processors cannot keep up with them yet. It hears its wake word and
  what is said to it without them.
- **Be shared as a ready 5x1 robot.** A BE/5x1 robot in the emulator is a copy of a real
  robot's backup, upgraded by that robot's own updater; its disk holds robot software and is
  not for passing on. Everyone brings a backup of their own robot
  ([docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md)).

## Quick start

On x86-64 Linux or WSL2 (Ubuntu 24.04 is what it is built and tested on), with Python 3.11+,
`curl`, `patch`, `openssl`, `e2fsprogs` and `sgdisk`:

```sh
scripts/setup                 # fetch pinned QEMU, kernel source and compilers into data/ (no root)
kernel/build.sh               # build the guest kernel (a few minutes)
qemu/build.sh                 # build our QEMU (under two minutes; the robot runs more than twice as fast on it)
gl/build.sh                   # build the software OpenGL library for the skill runtime (a few minutes)
scripts/fetch-image phoenix   # download the Phoenix OS image (800 MB), verify, unpack
scripts/build-disk phoenix    # a factory-fresh virtual robot disk
scripts/emu phoenix start      # boot, and start the host bridge (emulated motor boards)
scripts/emu phoenix console    # watch the robot's own init (Ctrl-] leaves)
scripts/emu phoenix exec 'ps'  # run a command in the robot as root
scripts/emu phoenix shell      # interactive root shell (Ctrl-] leaves)
scripts/emu phoenix stop       # a clean shutdown; it waits for a robot that is still starting up
```

A robot that restarts itself (`reboot`, or its updater) comes back by itself, from the root
partition its bootloader settings name. `stop --timeout N` gives the shutdown N seconds
before the power is cut.

One virtual robot runs at a time: the bridge's port and the robot's forwarded ports are fixed.
`start` refuses while another profile's robot runs, and `exec`, `install`, `skills`, `launch`
and the other commands that talk to a robot, like the tools in `tools/`, refuse unless the
profile they name is the one running.

A robot of your own can be cloned from a partition backup set: `scripts/import-backup clone
<the set>`, `scripts/build-disk clone`, `scripts/emu clone start`
([docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md)). A copy of such a clone can go through the
BE/5x1 community's upgrade with the robot's own updater (`profiles/be.json`); what works on
the upgraded copy is in [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md).

Once it is stopped, `scripts/emu phoenix snapshot fresh` keeps the disk as it is, and
`scripts/emu phoenix restore fresh` puts it back later (`snapshots` lists them, `forget` deletes
one): a snapshot taken right after `build-disk` is a factory reset in half a minute. On a
running robot in a developer mode, `scripts/emu phoenix install <directory>` puts a skill on it,
`launch <name>` and `terminate <name>` start and end one, `skills` lists them, `uninstall
<name>` removes one.

Then open **http://127.0.0.1:8290/**, the built-in web page. It is the robot's body:

![The web page with the 5x1 robot's eye on its screen](docs/img/web-ui.png)

- **Screen:** what the robot draws, here BE's eye, and below it the robot's light ring. Click
  or drag on the screen to touch it. The page draws the skill's 3D graphics, and has to stay
  open for that.
- **Body:** the three joint angles: head, torso and base.
- **Sound:** hear the robot speak, and talk to it with a hold-to-talk button.
- **Controls:** the power button, the six head pads, and handling: tip the robot sideways or
  forward, turn it, lift it, drop it, set its battery and take it off its charger.
- **Status:** the bridge, the guest agent, the motor boards and the screen.

The same state is at `http://127.0.0.1:8290/state`.

The checks in `smoke/` take the profile name (here `phoenix`) and need a robot's image. Each
says at its top what it checks and what it needs (all but `fp-equal.py` also with `--help`),
prints PASS and FAIL lines, and ends with GO or NO-GO. A check on a running robot (but
`fp-equal.py`, which counts no time) stops when the robot's time scale is not the one the
profile, or `ROBOTEMU_TIMESCALE`, gives now.

| Check | What it checks | The robot | What it changes |
|---|---|---|---|
| `p0-boot.py` | The robot's own init brings up its registry and system manager, then every service | Stopped: it starts it | Shuts the robot down again, also when it fails or is interrupted |
| `p1-services.py` | Every service runs, and the real motion stack moves the emulated body | Stopped: it starts it; or running, with `--running` | Leaves it running, its light ring as it found it |
| `p2-screen.py` | The skill runtime draws on the virtual screen, WebGL included | Stopped: it starts it in mode `normal`, drawing by itself; or running, with `--running` | Leaves it running in mode `normal`; the disk's own mode is back in place for the next start |
| `p2-forwarding.py` | A browser can draw the skill's WebGL | Running in mode `normal`, with the bridge forwarding WebGL | Nothing |
| `p3-body.py` | The robot's voice reaches the bridge, and it hears its wake word | Running, in a developer mode | Nothing |
| `realtime.py` | It speaks, moves and listens at once without falling behind | Running; at time scale 1 for real time | The first run records the wake word in the robot's voice, in `data/sounds/hey-jibo.raw`. In mode `normal`, registered with a cloud, `--first-contact` starts the main skill's first contact, which writes to the cloud account |
| `handling.py` | It notices being turned, tipped, dropped, touched and unplugged | Running, every service up | Leaves it upright, on its charger, with a full battery |
| `touch.py` | A finger on the screen is reported as a real panel reports one, and lands where it is put | Running in a developer mode, with the bridge forwarding WebGL | Nothing left behind |
| `skill-install.py` | A skill can be installed, started and removed | Running in a developer mode | Takes its skill off again |
| `p6-update.py` | The robot's own updater installs an OS update and restarts into it | Stopped: it starts it | Keeps the snapshot `before-p6-update`, puts the disk back, and deletes the snapshot only once the disk equals it. A run that was killed leaves it: the next run refuses until it has been restored and forgotten |
| `fp-equal.py` | Our QEMU's short floating-point arithmetic changes no result | Running, on our QEMU build | Nothing |

`smoke/common.py` is what these share; it is not a check. `smoke/cloud-gateway.py`,
`smoke/gl-state.py`, `smoke/bootloader.py`, `smoke/board-flash.py` (the emulated motor boards
take a firmware as the robot's updater gives them one) and `smoke/disk-copy.py` (the copy that
snapshots are made with) need no robot; `smoke/without-robot.py` runs those five and
`scripts/publication-check` in one go. A checkout is enough for it, with `git`, `bash` and
`openssl` on the machine (and `node` for the page scripts, which it otherwise skips and says so).

The robot can also have a 3D body: jibo-web-sim, opened with `?backend=robot-vm` (its branch
`feat/robot-vm-backend`), follows the virtual robot's joints and light ring, shows its screen
on the 3D face and passes touches on the face back to it.

Things to know:

- **The robot runs at half speed in the Phoenix profile** (`"timescale": 2`): its clock runs
  half as fast as yours and everything takes twice as long. There it has room: nearly nine
  tenths of its processor time is free at rest, and it speaks, moves and listens at once
  without falling behind.
  **Real time is `"timescale": 1`** in the profile, or `ROBOTEMU_TIMESCALE=1` for one start,
  and needs our QEMU (`qemu/build.sh`) and a fast host with nothing else to do. About 70% of
  the robot's processor time is then free at rest, and its speech synthesis keeps up with
  little to spare. On our laptop (an Intel Core i7-1370P with DDR5 memory, under Windows 11
  with WSL2) left alone, 50 of 125 two-minute runs of `smoke/realtime.py`
  passed every check: the robot heard its wake word and spoke in all of them, but in one boot
  in four its sentences were stretched, and commands to its motors were late in bursts. With
  the laptop in use its sentences took a quarter longer in every boot, and in mode `normal`,
  with the main skill running, they take about one and a half times their length
  ([docs/PERFORMANCE.md](docs/PERFORMANCE.md)).
  Emulated processors are several times slower than the robot's, and its software has to keep
  up with its own clock. All services are up three to four minutes after `start`; the very first boot of
  a new disk takes longer, because the robot checks and grows its filesystems.
  [docs/DEVIATIONS.md](docs/DEVIATIONS.md) explains, and lists every other difference from a
  real robot.
- **The robot's ports are on `127.0.0.1` at 20000 + the port number**: the service registry at
  `http://127.0.0.1:28181/registry`, the body service at 28282, and so on.
- **The emulated hardware's state** is at `http://127.0.0.1:8290/state`.
- **The robot starts in the developer mode `int-developer`:** all services run, the screen
  shows the robot's "ready" mark, and skills start when asked to. `scripts/emu phoenix start
  --mode normal` boots it like a robot in use, from then on: the main skill starts by itself.
  Without keys for a cloud ([docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md)) it stops at its
  start-up picture, and it does not listen for its wake word there.
- **Keep the built-in page open** (`http://127.0.0.1:8290/`) while a skill is on the screen:
  the browser then draws the skill's 3D graphics. Without it the robot draws them itself, a
  frame every few seconds, and has little time left for anything else.

## Documents

| File | What it is |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Diagram, hardware boundaries, the bridge's requests, disk layout, run directory |
| [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md) | What is fetched for you, what you supply, host requirements |
| [docs/DEVIATIONS.md](docs/DEVIATIONS.md) | Every way the virtual robot differs from a real one |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Where the robot's time goes, what was tried, what could bring real time |
| [docs/PROVENANCE.md](docs/PROVENANCE.md) | Where each fact about the robot can be checked |
| [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) | The clean-source rule, workflow, licences |

## Licence

MIT, see [LICENSE](LICENSE), except two kinds of change to other projects' code:

- `kernel/patches/` and `kernel/stubs/`, changes to and additions for Linux: GPL-2.0. Each
  file carries the line `SPDX-License-Identifier: GPL-2.0`.
- `qemu/patches/`, changes to QEMU: GPL-2.0-or-later. Each patch carries the line
  `SPDX-License-Identifier: GPL-2.0-or-later`, and so does each file a patch adds.

The text of the GPL is in [LICENSES/GPL-2.0.txt](LICENSES/GPL-2.0.txt). The build scripts
`kernel/build.sh` and `qemu/build.sh` and the kernel's `kernel/config.fragment` are MIT and
say so in an SPDX line.

Jibo is a trademark of its owner. This is an independent community project.
