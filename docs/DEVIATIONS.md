# Deviations from a real robot

Every way the virtual robot differs from a real one, by layer. A change that adds a difference
adds a line here in the same commit.

## Time

| Real robot | Virtual robot | Why |
|---|---|---|
| Runs in real time | By default the robot's clock runs **4 times slower** than ours (`vhw.timescale`). Everything the robot does takes four times as long to watch; inside the robot nothing is different | The emulated processors are several times slower than the robot's, and there can be at most four. Software that must keep up with real time (audio above all) otherwise falls behind, and services miss their start-up windows. Set `"timescale"` in a profile, or `ROBOTEMU_TIMESCALE`, to change it |
| Sets its clock from internet time servers | The time servers are removed from `/etc/ntp.conf` when the time scale is not 1 | They would keep correcting a clock that runs slow on purpose |

## Machine and kernel

| Real robot | Virtual robot | Why |
|---|---|---|
| NVIDIA Tegra K1 board, 4 × Cortex-A15, 2 GB RAM | QEMU `vexpress-a15`, 4 × Cortex-A15, 2 GB RAM | QEMU has no Tegra K1 machine |
| Vendor Linux 3.10.104 with board drivers | Upstream Linux 3.10.104 built for `vexpress-a15`, with our stand-in drivers (`kernel/stubs`) and three small patches (`kernel/patches`) | The vendor kernel supports only its own board |
| Bootloader loads the kernel from the root partition | QEMU loads our kernel directly | No bootloader is emulated |
| eMMC `mmcblk0` with boot areas `mmcblk0boot0/1` | A virtio disk that our kernel names `mmcblk0`; no boot areas, no MMC attributes in sysfs; 16 GiB instead of 14.7 | QEMU's SD card on this machine reads at under 1 MB/s |
| Console on `ttyS0` | Console on `ttyAMA0`; `/dev/ttyS0` is a link to it, so the robot's login prompt still appears | Different serial hardware |
| Kernel loads driver modules from `/lib/modules` | Module loading is switched off; `modprobe` fails | Those modules were built for the robot's kernel and could crash this one. What we need is built in |
| Wi-Fi (`wlan0`), wired `eth0` unused | No Wi-Fi; `eth0` on QEMU's user network, using the robot's own static address 172.24.84.101 | No radio to emulate yet |
| GPIO lines 0–255 on `gpiochip0` | Lines 16–255 on `gpiochip16`; lines 0–15 belong to the machine's own controller. Lines remember what is written and are connected to nothing | The machine's controller sits at number 0 |
| Hardware watchdog | The kernel's software watchdog | |
| GPU, panel mounted on its side, vendor X driver with rotation | No GPU. A display controller without a display (`kernel/stubs/vhw-display.c`), 1280×720 upright, on the kernel's generic mode-setting interface; the robot's X server drives it with its generic driver | The vendor driver needs the vendor's hardware |
| OpenGL on the GPU | The skill runtime draws with a software renderer (Mesa's off-screen library, built by `gl/build.sh`), many times slower. The vendor's GL extension is not loaded into the X server | No GPU |

## Emulated hardware

| Real robot | Virtual robot | Why |
|---|---|---|
| Three motor boards on two serial ports | An emulator on the host (`bridge/boards.py`) on the same ports. Motors follow commands exactly: no load, friction, current or faults. Boards name themselves "robot-emulator emulated board". Speed limits, PWM range and control gains are the emulator's own values | A model, not the boards' firmware |
| Battery, charger | Always on its charger with a full battery | |
| Temperature sensors, fan | Fixed values; the fan setting is remembered and does nothing | |
| Inertial sensor | Reports a robot standing upright and still, following the body's pose; never a fall, a tilt or a turn of the whole robot | |
| Microphone converter and speaker amplifier (sound cards `ADC`, `TLV320DAC3100`) | Loopback sound cards with the same card names. The bridge records the speaker card's other end and plays into the microphone card's other end, with the robot's own `arecord` and `aplay`. All six microphones hear the same sound; the two channels that carry the speaker's signal back for echo cancelling are silent. The cards' mixer controls are missing, so the robot's volume set-up scripts report errors | No such hardware |
| Power key, touch screen | Input devices with the same names, numbers and event types, created by the guest agent; the touch screen reports 1280×720 screen coordinates | No such hardware; the ranges a real panel reports are to be confirmed on a robot |
| Cameras | None; perception runs with its frame player selected, which stays idle | Planned for P4 |

## Boot

| Real robot | Virtual robot | Why |
|---|---|---|
| The kernel mounts the root partition and runs `/sbin/init` | Our `vhw/init.c` runs first from an initramfs, mounts the same root partition, then runs the same `/sbin/init` | The place to prepare virtual hardware without touching the partitions |
| No such thing | A root shell on the fourth serial port (`ttyAMA3`) and a guest agent on a virtio serial port, both started by `vhw/init.c` | Lets host tooling run commands and set sensor values in the guest. The robot's own login and SSH are untouched |
| Sound cards named by their drivers | `vhw/init.c` renames the loopback cards to `ADC`, `TLV320DAC3100` and `Loopback` before the robot's init starts | The robot's software opens the cards by name |

## Configuration

The partitions are not changed. At each start the launcher reads these files from the emulator's
disk, changes them as listed, and `vhw/init.c` mounts the result over the original inside the
running robot (`robotemu/overrides.py`).

| File | Change | Why |
|---|---|---|
| `/usr/local/etc/jibo-system-manager.json` | Start-up time-outs multiplied (by 12 at time scale 1, by 3 at the default 4) | Services start more slowly than on the robot |
| `/usr/local/etc/jibo-identity-service.json` | Face identifier `resnetfaceid` instead of `deepid` | `deepid` needs the robot's graphics processor |
| `/usr/local/etc/jibo-lps-service.json` | `CaptureSubsystem.player` set to true | The camera pipeline needs the graphics processor; see Cameras above |
| `/etc/ntp.conf` | Time servers removed, when the time scale is not 1 | See Time above |
| `/etc/X11/xorg.conf` | Driver `modesetting` instead of `nvidia`; the vendor's GLX extension disabled; no screen rotation | See GPU above |
| `/usr/local/etc/jibo-system-manager.json` | Also: the skill runtime is started through a wrapper that adds `--use-gl=osmesa` | See OpenGL above |

Two files are added next to the skill runtime, in `/usr/bin/electron/`: the software renderer
`libosmesa.so` and the wrapper `electron-software-gl`. The directory is on a read-only
partition, so `vhw/init.c` shadows it with an in-memory directory that has every original
entry mounted into it, plus the new files. The originals keep their paths and contents.

These mounts, and those of the overridden files, appear in the robot's mount table
(`/proc/mounts`), under `/dev/.vhw` and at the paths they cover.

## Partitions

None. The six partitions hold exactly the bytes of the image or backup they came from, except
`var` (p5), which is per-robot state and is seeded by the profile the way the factory and
first-time setup would write it: the robot mode (`int-developer` in the Phoenix profile), and an identity (serial number, name and
addresses that are recognisably made up, unless the profile supplies its own).

## Host

| Real robot | Virtual robot | Why |
|---|---|---|
| Services listen on the robot's address | Also reachable on the host at `127.0.0.1`, port 20000 + the robot's port (registry 28181, body 28282, …) | So a virtual robot does not collide with other software using the robot's port numbers |
| In mode `normal` the robot's firewall rejects connections to most services from outside | The bridge adds one firewall rule that accepts everything from the host (172.24.84.1 as the robot sees it) | The host's tools, and a browser acting as the robot's body, need to reach the robot's services |
