# jibo-robot-emulator

Boot Jibo's real robot software in an emulator, with a browser as its body.

The robot's actual OS image boots under QEMU with its own init, system manager, services and
skill runtime. Only the hardware is replaced: motor boards, microphones, speaker, cameras,
screen and touch become stubs that connect to a browser page.

**Status: early. P0 (the real init boots) is in progress.**

This repository contains **no robot software**. You download a community OS image or bring a
backup of your own robot; see [docs/BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md). It also ships
no cloud: the virtual robot talks to whichever server its profile points at.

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
