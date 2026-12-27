# Troubleshooting

The logs of a robot are in `data/robots/<profile>/run/`: `qemu.log` (the emulator), `bridge.log` (the
page and the emulated hardware) and `console.log` (the robot's own system). The logs of the start
before end in `.previous`. The robot's console may name its identity: read a log before you share it.

## Building

| What you see | What to do |
|---|---|
| Something is missing | `scripts/setup --check` lists the downloads and most of the tools. The [README](../README.md#installation) has the full list of packages |
| `kernel/patches/... does not apply` | The kernel source was patched by an earlier version. Remove `data/system/linux-3.10.104`, then run `scripts/setup` and `kernel/build.sh` again |
| `qemu/build.sh` says a library is missing | Install the package it names. The build is made for Ubuntu 24.04 |
| `gl/build.sh` says to run `kernel/build.sh` first | Build the kernel first: it sets up the compiler that both use |

## Starting

| What you see | What to do |
|---|---|
| `The virtual robot ... is running` | One robot runs at a time. Stop the other one |
| `Something else answers on port 8290` | Another program uses the bridge's port. Close it |
| `QEMU exited with ...` | Read `qemu.log`. The robot's memory needs 2 GB free in `/dev/shm` (`df -h /dev/shm`); under WSL2, give WSL more memory |
| It takes longer than four minutes | The first start of a new disk does. So does a computer that is busy, and the `clone` profile, which runs at a quarter of real time |
| It seems to hang | `scripts/emu <profile> console` shows what its system says. If nothing moves for a long time, `scripts/emu <profile> kill` and start again |

## The screen

| What you see | What to do |
|---|---|
| A green check mark and no eye | That is right in developer mode. See [the modes](USAGE.md#developer-mode-and-normal-mode) |
| It stays at its start-up picture in mode `normal` | The robot has no keys for a cloud. [Give it one](BRING-YOUR-OWN.md#giving-the-robot-a-cloud) |
| The eye is missing or hardly moves | Keep the page open, with *Draw the robot's 3D graphics in this browser* ticked. After you open the page it can take up to a minute |
| It stays in its first-time set-up | Set-up needs a camera, which the emulator does not have. Use a robot that is past it, or [convert the copy to 5x1](../README.md#5x1) |

## Speaking and listening

| What you see | What to do |
|---|---|
| No sound | Press *Turn sound on*. The page plays a sentence once the robot has finished it |
| It does not hear "Hey Jibo" | Let go of *Hold to talk* when you have finished: only then does the robot hear you. In mode `normal` it does not listen until it has a cloud and its first meeting is over |
| Its speech is slow or has gaps | The computer cannot keep up. Close other programs, and use a `"timescale"` of 2 or more |
| It hears its name and does not answer | It has no cloud, or cannot reach it. `cloud` in `http://127.0.0.1:8290/state` shows the connections of a profile that names its own servers |
| A 5x1 robot stops after "what's your name?" | It got no answer in time. Restart the robot, and answer within a few seconds |

## The conversion to 5x1

| What you see | What to do |
|---|---|
| `scripts/build-disk be` says a file still names the robot | The backup is of a robot that was in use, and a log or a setting holds its old name. No disk is built, so that the copy is never taken for your robot. See [A clone of your own robot](BRING-YOUR-OWN.md#a-clone-of-your-own-robot) |
| `jibo-body-service must be terminated` | The script went on too soon. Run it again |
| A download stops | Run the script again |
| It keeps restarting and never gets further | An update that failed cannot be tried again in the emulator. `scripts/emu be kill`, `scripts/emu be restore factory`, and start over |

## Stopping

| What you see | What to do |
|---|---|
| `stop` takes minutes | It waits for a robot that is still starting up |
| `stop` ends in a power cut | This happens in mode `normal`. Before you take a snapshot, [shut it down in developer mode](BRING-YOUR-OWN.md#a-clone-of-your-own-robot) |
