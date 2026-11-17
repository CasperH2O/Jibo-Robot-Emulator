# jibo-robot-emulator

Boot Jibo's real robot software in an emulator, with a browser as its body.

The robot's actual OS image boots under QEMU with its own init, system manager, services and
skill runtime. Only the hardware is replaced: motor boards, microphones, speaker, cameras,
screen and touch become stubs that connect to a browser page.

**Status: early.** The robot's own init boots, all its native services start, its real motion
stack drives emulated motor boards, its real skill runtime draws on a virtual screen, and it
speaks and hears its wake word through a page in your browser (phases P0 to P3, the last two
in part). It runs in slow motion, drawing is very slow, and the robot's face and its answers
do not appear yet because they need a cloud the robot is paired with.

This repository contains **no robot software**. You download a community OS image or bring a
backup of your own robot; see [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md). It also ships
no cloud: the virtual robot talks to whichever server its profile points at.

## Quick start

On x86-64 Linux or WSL2 (Debian/Ubuntu), with Python 3.11+, `curl`, `e2fsprogs` and `sgdisk`:

```sh
scripts/setup                 # fetch pinned QEMU, kernel source and compilers into data/ (no root)
kernel/build.sh               # build the guest kernel (a few minutes)
gl/build.sh                   # build the software OpenGL library for the skill runtime (a few minutes)
scripts/fetch-image phoenix   # download the Phoenix OS image (800 MB), verify, unpack
scripts/build-disk phoenix    # a factory-fresh virtual robot disk
scripts/emu phoenix start      # boot, and start the host bridge (emulated motor boards)
scripts/emu phoenix console    # watch the robot's own init (Ctrl-] leaves)
scripts/emu phoenix exec 'ps'  # run a command in the robot as root
scripts/emu phoenix shell      # interactive root shell (Ctrl-] leaves)
scripts/emu phoenix stop
```

Then open **http://127.0.0.1:8290/** for the robot's screen, light ring, joint angles, touch
and sound. `smoke/p0-boot.py`, `p1-services.py`, `p2-screen.py` and `p3-body.py` (each with
the profile name, here `phoenix`) run the gate checks.

Things to know:

- **The robot runs in slow motion: twice slower than real time in the Phoenix profile.**
  Emulated processors are several times slower than the robot's, and its software has to keep
  up with its own clock. All services are up about five minutes after `start`; the very first boot of
  a new disk takes longer, because the robot checks and grows its filesystems.
  [docs/DEVIATIONS.md](docs/DEVIATIONS.md) explains, and lists every other difference from a
  real robot.
- **The robot's ports are on `127.0.0.1` at 20000 + the port number**: the service registry at
  `http://127.0.0.1:28181/registry`, the body service at 28282, and so on.
- **The emulated hardware's state** is at `http://127.0.0.1:8290/state`.
- **The robot starts in the developer mode `int-developer`:** all services run, the screen
  shows the robot's "ready" mark, and skills start when asked to. In mode `normal`, like a
  robot in use, the main skill starts by itself; without a cloud the robot is paired with it
  stops at its start-up picture, and while it draws, the robot is too busy to move well.

## Documents

| File | What it is |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Diagram, hardware boundaries, disk layout |
| [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md) | What is fetched for you, what you supply, host requirements |
| [docs/DEVIATIONS.md](docs/DEVIATIONS.md) | Every way the virtual robot differs from a real one |
| [docs/PROVENANCE.md](docs/PROVENANCE.md) | Where each fact about the robot can be checked |
| [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) | The clean-source rule, workflow, licences |

## Licence

MIT, see [LICENSE](LICENSE). Kernel code under `kernel/` is GPL-2.0.

Jibo is a trademark of its owner. This is an independent community project.
