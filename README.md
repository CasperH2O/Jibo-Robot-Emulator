# Jibo Robot Emulator

Emulator that runs the actual robot software of Jibo, the social robot, on a PC. This allows you to run a copy of your own Jibo, from a backup made with for example the [Jibo DFU Mod Toolkit](https://github.com/Paskooter/Jibo-DFU-Mod-Toolkit). The operating system, services, voice and skills are the ones from the robot. The hardware is emulated and can be seen and controlled from a web page.

<img src="docs/img/web-ui.png" alt="Web page of the emulator with the eye of a 5x1 robot" width="600"/>

Useful for trying out a skill or system update before putting it on a real Jibo, or to have a look at how the robot works inside.

Please note that this repository does not contain any robot software.

## Current state

The robot boots with all of its own services, moves its (virtual) body, talks, hears "Hey Jibo" and can be touched through the web page. With a cloud server it answers questions as well. Skills and system updates can be installed and the disk can be saved and restored using snapshots.

A few limitations to be aware of:

- No cameras, so Jibo is blind. No face tracking, no photos and the first time setup can't be completed.
- The Phoenix image runs at half speed (0.5x) by default. This is a limitation of my own laptop, an Intel Core i7-1370P with DDR5 memory, which can't hold real time. More powerful hardware should be able to, but I have not been able to test this. See [Speed](docs/USAGE.md#speed) on how to change it.
- No Wi-Fi, a wired network connection is emulated instead.
- The processing of the microphone array is turned off, so Jibo does not know which direction a voice comes from.
- One robot can run at a time.

For the full list of differences with a real robot, see [DEVIATIONS.md](docs/DEVIATIONS.md).

## How it works

The robot software runs in QEMU, which emulates the processor. A Python application, the bridge, pretends to be the hardware: motors, microphones, speaker, screen and touch. The web page connects to the bridge.

```mermaid
flowchart LR
  page["<b>Browser</b><br/>screen, touch, sound,<br/>joints and light ring"]
  subgraph computer["PC (Linux or WSL2)"]
    bridge["<b>Bridge</b><br/>emulated hardware"]
    subgraph emulator["QEMU"]
      robot["<b>Jibo software</b><br/>system, services, skills"]
    end
  end
  cloud["<b>Cloud server</b><br/>Phoenix, 5x1 or none"]
  page <--> bridge
  bridge <--> robot
  robot -.-> cloud
```

A more detailed version can be found in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Installation

Built and tested on Ubuntu 24.04, running in WSL2 on Windows 11. Requires an x86-64 processor and around 12 GB of disk space per robot.

First, install the required packages and get the repository:

```bash
sudo apt install git python3 curl patch openssl e2fsprogs gdisk bc perl xz-utils \
  zlib1g libpixman-1-0 libffi8 libpcre2-8-0
git clone https://github.com/CasperH2O/Jibo-Virtual-Machine.git
cd Jibo-Virtual-Machine
```

Then, download the build tools and build the kernel, QEMU and the graphics library. This only has to be done once, each build takes a few minutes:

```bash
scripts/setup
kernel/build.sh
qemu/build.sh
gl/build.sh
```

## Usage

The easiest way to start is with the Phoenix image, which can be downloaded. If your own Jibo runs 5x1 or Phoenix, you can also run a copy of him from a backup.

### Phoenix

To download the image (800 MB), create a robot from it and start it, run:

```bash
scripts/fetch-image phoenix
scripts/build-disk phoenix
scripts/emu phoenix start
```

Then open http://127.0.0.1:8290/ in your browser. Booting takes three to four minutes, the first time a bit longer.

Results in a green check mark on the screen. There is no eye yet, the robot is in developer mode and waits for a skill to be started.

To check if everything works, have the robot move, talk and listen by running:

```bash
smoke/p1-services.py phoenix --running
smoke/p3-body.py phoenix
```

Both should end with `GO`.

For the eye and to have questions answered, the robot needs a Phoenix server. See [Giving the robot a cloud](docs/BRING-YOUR-OWN.md#giving-the-robot-a-cloud).

### Your own Jibo

This runs a copy of your own Jibo from a backup. Your Jibo has to run 5x1 or Phoenix already and has to be past the first time setup. How to get him there is explained by the [Jibo Modding Guide](https://jibo.guide/) (5x1) and [Phoenix](https://jibo.io/), not here. The real robot and the backup are not changed.

**Backup**

Make a backup of your Jibo with the [Jibo DFU Mod Toolkit](https://github.com/Paskooter/Jibo-DFU-Mod-Toolkit). This is done over USB, the [guide](https://jibo.guide/mod/dfu-toolkit/) explains how to connect and back up your Jibo. Choose Backups > Back up every partition, since all six partitions are needed.

Results in a directory `Jibo-Backups/<robot name>/<date and time>` of around 16 GB, with a `backup-set.json` file and a directory for each partition. This is the directory to import, either as is or as a .zip. Backups made with BEep, the app of 5x1, have not been tested.

Please note that the backup contains personal data, such as the name of your Jibo and your Wi-Fi settings, so keep it to yourself.

**Create the copy**

The copy is the same robot as your Jibo, with the same name and keys. **Switch off the real one while the copy runs.**

To import the backup (directory or .zip), create the copy and start it, run:

```bash
scripts/import-backup 5x1-backup "<path to your backup>"
scripts/build-disk 5x1-backup
scripts/emu 5x1-backup start
```

For a Jibo that runs Phoenix, use `phoenix-backup` instead of `5x1-backup`.

Then open http://127.0.0.1:8290/ in your browser and keep it open. The copy starts the way your Jibo does. If he talks slowly or misses what you say, your computer can't keep up, see [Speed](docs/USAGE.md#speed).

What to expect from each, and how to give the copy a name of its own, can be found in [A copy of your own robot](docs/BRING-YOUR-OWN.md#a-copy-of-your-own-robot).

Please don't share the copy, it contains the robot software and your personal data.

### Stopping

To shut down the robot, run:

```bash
scripts/emu phoenix stop
```

Or with the name of your copy, for example `5x1-backup`, instead of `phoenix`.

## Documentation

- [USAGE.md](docs/USAGE.md), all commands: installing skills, snapshots, modes and speed.
- [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), for when something does not work.
- [BRING-YOUR-OWN.md](docs/BRING-YOUR-OWN.md), using your own backup, cloud server and settings.
- [ARCHITECTURE.md](docs/ARCHITECTURE.md), how it is built and the interface of the bridge.
- [DEVIATIONS.md](docs/DEVIATIONS.md), differences with a real robot.
- [PERFORMANCE.md](docs/PERFORMANCE.md), why it is slow and what has been tried.
- [CHECKS.md](docs/CHECKS.md), the test scripts.
- [PROVENANCE.md](docs/PROVENANCE.md), where the information on the robot comes from.
- [CONTRIBUTING.md](docs/CONTRIBUTING.md), want to help out? Great, start here.

## References

- [QEMU](https://www.qemu.org/), the emulator this project relies on, with some patches for speed.
- [Mesa](https://www.mesa3d.org/), for drawing without a graphics card.
- [5x1](https://5x1.com/) and [Phoenix](https://jibo.io/), the community projects that keep Jibo running.
- [Jibo Modding Guide](https://jibo.guide/), for modding a real Jibo.
- [Jibo DFU Mod Toolkit](https://github.com/Paskooter/Jibo-DFU-Mod-Toolkit), for making backups.

## License

MIT, see [LICENSE](LICENSE). With the exception of the changes to Linux (GPL-2.0) and QEMU (GPL-2.0-or-later), see [CONTRIBUTING.md](docs/CONTRIBUTING.md#licence).

This is a hobby project, not affiliated with or endorsed by the owner of the Jibo trademark.
