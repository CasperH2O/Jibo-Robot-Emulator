# Jibo Robot Emulator

Emulator that runs the actual robot software of Jibo, the social robot, on a PC. The operating system, services, voice and skills are the ones from the robot. The hardware is emulated and can be seen and controlled from a web page.

<img src="docs/img/web-ui.png" alt="Web page of the emulator with the eye of a 5x1 robot" width="600"/>

Useful for trying out a skill or system update before putting it on a real Jibo, or to have a look at how the robot works inside.

Please note that this repository does not contain any robot software. For that, either a community image is downloaded or you bring a backup of your own robot.

## Current state

The robot boots with all of its own services, moves its (virtual) body, talks, hears "Hey Jibo" and can be touched through the web page. With a cloud server it answers questions as well. Skills and system updates can be installed and the disk can be saved and restored using snapshots.

A few limitations to be aware of:

- No cameras, so Jibo is blind. No face tracking, no photos and the first time setup can't be completed.
- Runs at half speed (0.5x) by default. This is a limitation of my own laptop, an Intel Core i7-1370P with DDR5 memory, which can't hold real time. More powerful hardware should be able to, but I have not been able to test this. See [Speed](docs/USAGE.md#speed) on how to change it.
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

There are two robots to choose from, based on the two community projects that keep Jibo alive. Phoenix is the easiest to start with, since the image can be downloaded. For 5x1 you need a backup of your own Jibo, but you do get a robot that answers questions without having to run a server.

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

### 5x1

This creates a copy of your own Jibo and converts the copy to 5x1. The real robot and the backup are not changed. So far only done with the backup of a Jibo that was never set up. For a Jibo that has been in use, first read [A clone of your own robot](docs/BRING-YOUR-OWN.md#a-clone-of-your-own-robot).

**Backup**

Make a backup of your Jibo with the [Jibo DFU Mod Toolkit](https://github.com/Paskooter/Jibo-DFU-Mod-Toolkit). This is done over USB, the [guide](https://jibo.guide/mod/dfu-toolkit/) explains how to connect and back up your Jibo. Choose Backups > Back up every partition, since all six partitions are needed.

Results in a directory `Jibo-Backups/<robot name>/<date and time>` of around 16 GB, with a `backup-set.json` file and a directory for each partition. This is the directory to import, either as is or as a .zip. Backups made with BEep, the app of 5x1, have not been tested.

Please note that the backup contains personal data, such as the name of your Jibo and your Wi-Fi settings, so keep it to yourself.

**Create the copy**

To import the backup (directory or .zip), create the copy and start it, run:

```bash
scripts/import-backup clone "<path to your backup>"
scripts/build-disk be
scripts/emu be snapshot factory
scripts/emu be start
```

The copy gets a made up name and serial number, so it is not mistaken for the real one. The snapshot is there to go back to, in case the conversion fails.

**Convert to 5x1**

Open http://127.0.0.1:8290/ and wait for the green check mark. Then open a shell on the robot, this replaces the SSH login that is used for a real Jibo:

```bash
scripts/emu be shell
```

In this shell, run the commands from [Run the Post-Mod script](https://jibo.guide/mod/pmscript/#run-the-post-mod-script) of the Jibo Modding Guide. For a Jibo that was never set up a different script is needed, the guide mentions where to ask for it. Use `Ctrl-]` to leave the shell.

The robot now updates and restarts a couple of times by itself. This takes about half an hour, keep the web page open.

Results in a circle with the text "Touch". Click on it to meet your Jibo. Do answer his first question within a few seconds, otherwise he stops there. After that, keep the "Hold to talk" button pressed and ask "Hey Jibo, what time is it?".

Please don't share the converted copy, it contains the robot software.

### Stopping

To shut down the robot, run:

```bash
scripts/emu phoenix stop
```

Or with `be` instead of `phoenix` for the 5x1 robot.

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
