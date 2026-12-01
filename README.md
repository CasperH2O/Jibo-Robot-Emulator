# jibo-robot-emulator

Boot Jibo's real robot software in an emulator, with a browser as its body.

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
installed; and its own updater installs an OS update and restarts into it. The Phoenix robot
runs in real time on a laptop, with our own build of QEMU, and speaks without stuttering as
long as the laptop has nothing else to do ([docs/PERFORMANCE.md](docs/PERFORMANCE.md)); in
mode `normal` both are better at half speed. [docs/DEVIATIONS.md](docs/DEVIATIONS.md) lists every difference from a
real robot.

This repository contains **no robot software**. You download a community OS image or bring a
backup of your own robot; see [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md). It also ships
no cloud: the virtual robot talks to whichever server its profile points at.

## Quick start

On x86-64 Linux or WSL2 (Debian/Ubuntu), with Python 3.11+, `curl`, `e2fsprogs` and `sgdisk`:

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
partition its bootloader settings name.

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

Then open **http://127.0.0.1:8290/** for the robot's screen, light ring, joint angles, touch
and sound, and to handle the robot: touch its head, tip, turn, lift or drop it, take it off its
charger. `smoke/p0-boot.py`, `p1-services.py`, `p2-screen.py`, `p2-forwarding.py` and
`p3-body.py` (each with the profile name, here `phoenix`) run the gate checks on a robot,
`smoke/realtime.py` checks that it speaks, moves and listens at once without falling behind,
`smoke/handling.py` that it notices being turned, tipped, dropped, touched and unplugged,
`smoke/touch.py` that a finger on the screen is reported as a real panel reports one and lands
where it is put,
`smoke/skill-install.py` that a skill can be installed, started and removed,
`smoke/p6-update.py` that the robot's own updater installs an OS update and restarts into it, and
`smoke/fp-equal.py` that our QEMU's shorter floating-point arithmetic changes no result;
`smoke/cloud-gateway.py`, `smoke/gl-state.py`, `smoke/bootloader.py` and `smoke/board-flash.py`
(the emulated motor boards take a firmware as the robot's updater gives them one) need no robot;
`smoke/without-robot.py` runs those four and `scripts/publication-check` in one go, on a fresh
checkout, and is what CI runs.

The robot can also have a 3D body: jibo-web-sim, opened with `?backend=robot-vm` (its branch
`feat/robot-vm-backend`), follows the virtual robot's joints and light ring, shows its screen
on the 3D face and passes touches on the face back to it.

Things to know:

- **The robot runs in real time in the Phoenix profile, if you built our QEMU** (`qemu/build.sh`):
  about 70% of its processor time is free at rest. Its speech synthesis keeps up with little to
  spare: on a host that is busy with something else its sentences stretch and get pauses, and
  in mode `normal`, with the main skill running, they take about one and a half times their
  length. For a robot that must talk smoothly there or whatever else the host does, and with
  the distribution's QEMU, set `"timescale": 2` in the profile (the robot's clock then runs slower than yours and
  everything takes twice as long).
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
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Diagram, hardware boundaries, disk layout |
| [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md) | What is fetched for you, what you supply, host requirements |
| [docs/DEVIATIONS.md](docs/DEVIATIONS.md) | Every way the virtual robot differs from a real one |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Where the robot's time goes, what was tried, what could bring real time |
| [docs/PROVENANCE.md](docs/PROVENANCE.md) | Where each fact about the robot can be checked |
| [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) | The clean-source rule, workflow, licences |

## Licence

MIT, see [LICENSE](LICENSE). Kernel code under `kernel/` is GPL-2.0.

Jibo is a trademark of its owner. This is an independent community project.
