# Deviations from a real robot

Every way the virtual robot differs from a real one, by layer. A change that adds a difference
adds a line here in the same commit.

## Time

| Real robot | Virtual robot | Why |
|---|---|---|
| Runs in real time | **Real time** in the Phoenix profile (`"timescale": 1`). The robot's clock can be made to run slower than ours (`vhw.timescale`, a kernel patch): set `"timescale"` in a profile, or `ROBOTEMU_TIMESCALE`; a profile that does not say gets 4 | The emulated processors are several times slower than the robot's, and there can be at most four. With our own build of QEMU (see Emulator below) four of them keep up with the robot's services in real time, about 70% idle at rest, once the audio service's speech enhancement is off (see Configuration). They keep up with the speech service too, with about a tenth to spare, **while the host has nothing else to do**: a sentence that takes 1.7 s takes 1.8 to 2.0 s. That is in the developer mode; in mode `normal`, with the main skill running, it takes 2.4 to 2.6 s. A busy host, or the same host on a slower day, stretches it and puts pauses in it ([PERFORMANCE.md](PERFORMANCE.md)). A robot that must talk smoothly whatever the host does needs `"timescale": 2`. With the distribution's QEMU real time leaves a fifth idle at rest, which is not enough for anything: use 2, or 4 with speech enhancement on |
| Sets its clock from internet time servers | The time servers are removed from `/etc/ntp.conf` when the time scale is not 1 | They would keep correcting a clock that runs slow on purpose |

## Machine and kernel

| Real robot | Virtual robot | Why |
|---|---|---|
| NVIDIA Tegra K1 board, 4 × Cortex-A15, 2 GB RAM | QEMU `vexpress-a15`, 4 × Cortex-A15, 2 GB RAM. The machine's device tree describes two processors; a patch adds the other two (`four-cpus.patch`) | QEMU has no Tegra K1 machine |
| Vendor Linux 3.10.104 with board drivers | Upstream Linux 3.10.104 built for `vexpress-a15`, with our stand-in drivers (`kernel/stubs`) and six small patches (`kernel/patches`), each of which says why it exists | The vendor kernel supports only its own board |
| Bootloader (U-Boot) reads its settings, counts the start, plays a start-up sound, and loads the kernel from the root partition they name | No bootloader runs. QEMU loads our kernel directly, always the same one, whichever root partition is started: a kernel that an update puts on a root partition is not used. The launcher does what the commands in a robot's settings do (`robotemu/boot.py`): the count of the start in `bootcount` (one more for an OS on trial, `upgrade_available` 1; otherwise 1), past `bootlimit` the other root partition written into `activeroot`, the settings saved, and a start from the partition `activeroot` names. It does this whatever commands the settings block itself holds: they are not run. A robot whose settings were never written starts from the first root partition and none are written (a robot's bootloader would write its built-in ones). No start-up sound is played | The vendor bootloader is for the vendor's board. The commands are a robot's own (`fw_printenv`, [PROVENANCE.md](PROVENANCE.md)) |
| A restart goes through the bootloader again | A restart asked for by the robot ends QEMU; the bridge, which hears why, has the launcher start the robot again, with the root partition chosen anew. About two seconds pass between the two, and the configuration overrides are computed again from the disk | The root partition is given on the kernel's command line, which QEMU cannot change while it runs |
| Storage is an eMMC chip on the board's SD/MMC controller: `mmcblk0`, with boot areas `mmcblk0boot0/1` | **Not an MMC device at all.** The disk is a virtio disk, a kind of storage that exists only in virtual machines. One kernel patch (`virtio-blk-as-mmcblk.patch`) gives it the name `mmcblk0`, so the six partitions have the robot's device names and nothing on the partitions changes. The chip's two boot areas are two more virtio disks, named `mmcblk0boot0` and `mmcblk0boot1` by their serial numbers (`virtio-blk-boot-areas.patch`), 4 MiB each, write-protected until their `force_ro` file is cleared, as on a robot. The disk has the chip's size and a robot's partition table, sector for sector (one built before 2026-11-27 is 16 GiB with partitions from 1 MiB, until it is built again). What is missing: everything under `/sys/class/mmc_host` and the chip's attributes in sysfs (name, serial number, wear), and MMC commands. The device numbers differ (major 254 instead of 179) | Speed only. QEMU can emulate an SD card on this machine, which would be the robot's kind of storage, but it read 8 MiB in 20 s; a boot reached the system manager after 132 s on it and after 72 s on the virtio disk. To go back, attach the image with QEMU's `-sd` and leave the patch out |
| Console on `ttyS0` | Console on `ttyAMA0`; `/dev/ttyS0` is a link to it, so the robot's login prompt still appears | Different serial hardware |
| Kernel loads driver modules from `/lib/modules` | Module loading is switched off; `modprobe` fails | Those modules were built for the robot's kernel and could crash this one. What we need is built in |
| Wi-Fi (`wlan0`), wired `eth0` unused | No Wi-Fi; `eth0` on QEMU's user network, using the robot's own static address 172.24.84.101 | No radio to emulate yet |
| GPIO lines 0–255 on `gpiochip0` | Lines 16–255 on `gpiochip16`; lines 0–15 belong to the machine's own controller. Lines remember what is written and are connected to nothing | The machine's controller sits at number 0 |
| Hardware watchdog | The kernel's software watchdog | |
| GPU, panel mounted on its side, vendor X driver with rotation | No GPU. A display controller without a display (`kernel/stubs/vhw-display.c`), 1280×720 upright, on the kernel's generic mode-setting interface; the robot's X server drives it with its generic driver | The vendor driver needs the vendor's hardware |
| OpenGL on the GPU | The skill runtime draws with a software renderer (Mesa's off-screen library, built by `gl/build.sh`), many times slower. The vendor's GL extension is not loaded into the X server. While a browser is showing the robot, the skill's WebGL is drawn in that browser instead; see Skill runtime below | No GPU |

## Emulator

| Real robot | Virtual robot | Why |
|---|---|---|
| Cortex-A15 cores with a hardware counter and event monitor | QEMU 8.2.2 emulating a Cortex-A15, built from the pinned source with our two patches (`qemu/build.sh`, `qemu/patches`). The distribution's build of the same version runs the robot too, at less than half the speed | Speed. The first patch changes no behaviour the robot can observe: QEMU's global lock is no longer taken for reads of the timer counter, for system calls and aborts, for the robot's own interrupt lines, and for the monitor's hooks at a change of exception level while no counter is enabled (the hooks only bring counters up to date, which count nothing then). A processor that has no lock to wait for runs the same instructions; it just waits less. `RV_BQL_ALL=1` in QEMU's environment puts the lock back in all those places |
| The smallest page of a Cortex-A15's memory management is 4 KB | The same; QEMU's own bookkeeping now also uses 4 KB pages for this board (it used 1 KB, its minimum for any ARM machine). `RV_PAGE_1K=1` in QEMU's environment puts 1 KB back | Speed. No guest on these processors can ask for a smaller page than 4 KB, so nothing it does depends on it |
| Arithmetic in the processor's floating-point unit | VFP add, subtract, multiply and divide take the host processor's result directly, in exactly the cases in which QEMU's own softfloat takes it from the host anyway (inexact already raised, rounding to nearest, ordinary operands and an ordinary result); every other case goes through softfloat as before | Speed (the second patch, switch 4). `smoke/fp-equal.py` runs the four operations in the robot both ways, over special values and pseudo-random operands in eight states of the FPSCR, and compares results and status flags: identical |
| A TLB whose entries carry the address-space number (ASID), so a process switch does not empty it | QEMU's TLB is still emptied at each write of the address-space number. Its jump caches (where it remembers which translated block belongs to an address) no longer are: each entry is marked with the address space it was found in, or as valid in all of them when the page table marks the page global and the block lies within that page. They are emptied, or lose a page's entries, on the same invalidations by the guest as before | Speed (the second patch, switch 16). A guest that follows the architecture's rule, invalidate before an address-space number is used for other memory, sees no difference; the robot's kernel does. One that breaks the rule would run stale code here as it could on a real processor, where stock QEMU forgives it |
| none | The rest of the second patch is in how QEMU waits and looks things up, and has nothing a guest could see: a thread tries for the global lock for 50 µs before it sleeps for it (switch 1); the lookup of the next translated block is answered from one jump cache entry (2); a write of the CPSR recomputes QEMU's internal flags only when a bit they depend on changed (8). `RV_FLAGS` in QEMU's environment is the sum of the switches to leave on (0: none), and the monitor command `rv FLAGS` changes 1 to 8 while the robot runs | Speed, and the switches for measuring one change against another on one boot ([PERFORMANCE.md](PERFORMANCE.md)) |
| none | The monitor command `info jit` also prints counters per virtual processor, and which places in QEMU took the global lock | For measuring (`tools/rvmeasure.py`) |

## Emulated hardware

| Real robot | Virtual robot | Why |
|---|---|---|
| Three motor boards on two serial ports | An emulator on the host (`bridge/boards.py`) on the same ports. Motors follow commands exactly: no load, friction, current or faults, so the current, the drive level and the controller's integrator always read zero, and the position a board's controller aims for is always the position it has. Boards name themselves "robot-emulator emulated board" where a robot's give their firmware and protocol versions. Board revisions, control settings, encoder counts, the current limit and the drive level's range are those a robot reports; the boards' own speed and acceleration limits are the emulator's values (the body service asks for less) | A model, not the boards' firmware |
| Battery, charger | A charge level, not a cell: off the charger it runs down evenly, from full to empty in 30 minutes of the robot's time whatever the robot does, and on the charger it fills in 90 at a fixed 2 A. Off the charger the system voltage is the battery's: for a level, the one at which the robot itself reports that share of its capacity. On the charger it is the adapter's 18.0 V whatever the battery holds, so the robot's own estimate reads full as soon as it is put back. The charger's registers show an adapter present or not and are otherwise fixed. A robot starts on its charger with a full battery; `POST /battery` and the built-in page change that | A model with values of its own. The 30 minutes are what the robot says of itself, the 18.0 V and no charging current are what a robot with a full battery reports on its charger; the charging current and time of a battery that is filling, and the system voltage meanwhile, are to be confirmed on a robot |
| Temperature sensors, hatch sensor, fan | Fixed values, the boards' ones being those a robot in use reported, its hatch closed; the fan setting is remembered and does nothing | |
| Inertial sensor | Measures gravity and turning as a sensor in the head would, for the body's pose and for where the whole robot is; it stands upright and still until `POST /tilt` or `POST /push` (or the built-in page) tips, turns, lifts or drops it. No noise, no offset, no vibration from the motors. Its reading reaches the robot a few hundredths of a second after the motor boards' reports of the same motion, so where a joint's speed jumps the body service sees the robot "moved" for one sample | A model. Readings pass from the bridge through the guest agent 50 times a second |
| Microphone converter and speaker amplifier (sound cards `ADC`, `TLV320DAC3100`, numbered 0 and 1 in whichever order their drivers came up at that start) | Loopback sound cards with the same card names, always `ADC` first. The bridge records the speaker card's other end and plays into the microphone card's other end, with the robot's own `arecord` and `aplay`. All six microphones hear the same sound; the two channels that carry the speaker's signal back for echo cancelling are silent. The two cards have no mixer controls at all, so the robot's volume set-up scripts report errors | No such hardware. A loopback card's own controls are left out (`aloop-without-controls.patch`) because the robot sets the real chips' controls by number, and the same numbers on a loopback card change how fast it runs |
| Power key, touch panel, the panel's stylus input | Input devices created by the guest agent, with a robot's names, numbers, identifiers, keys, axes and ranges. One finger, reported as the panel reports one: a contact with its position in the portrait panel's own 720×1280 coordinates, then what changed, about every 9 ms while the finger moves and not at all while it rests. A finger told to be somewhere else travels there in such reports, in the time since it was last told (at most 0.1 s), and is lifted when it has arrived. Width and length of the contact are fixed. The stylus input never reports. Where a finger is on the panel for a point of the screen differs from a robot: there the picture is turned a quarter and the robot's touch driver turns the finger's position with it; here the picture is upright (see GPU above), the driver only stretches the panel's coordinates over the screen, and the finger is put where that leads to the point meant | No such hardware. The robot's touch library throws away a report far from the one before it when none near it follows, so a finger cannot jump. Second fingers, and the stylus input's ranges, are not modelled |
| Touch pads on the head | Six keys on the emulated neck board, pressed with `POST /pad` or the built-in page. An untouched pad reports the count a robot's pad does, a touched one three sevenths of it | Which pad is where on the head, and the count a touched pad gives, are to be confirmed on a robot |
| Cameras | None; perception runs with its frame player selected, which stays idle. The robot sees nothing: no face is tracked, no photo taken | The robot's capture library processes the sensors' data on the graphics processor; no stand-in has been found that leaves the robot's code as it is |

## Skill runtime

Unless the profile has `"screen": {"forward_gl": false}`.

| Real robot | Virtual robot | Why |
|---|---|---|
| A skill's page runs only the skill's scripts | The bridge puts one script of ours (`web/gl-robot.js`) into every page the skill runtime loads, before the page's own scripts, through the runtime's own debugging port. No file is changed. The script wraps `getContext`, `requestAnimationFrame` and the functions of each WebGL context, and reports the skill's WebGL calls to the bridge | To draw the skill's 3D graphics with a real graphics processor: the one of the browser showing the robot |
| WebGL draws on the robot's screen | Only while no browser is showing the robot. While one is, the calls that produce pixels (draw, clear) are carried out in that browser and left out in the robot: the robot's own screen (`/screen.png`) then shows the page without its 3D graphics, and the built-in page lays the two over each other, treating the robot's black as see-through. A skill that reads pixels back gets none. Everything else is still carried out in the robot as well, and its answers are what the skill sees (limits, extensions, shader results): those of the software renderer, not of your graphics processor | About 10 frames a second instead of one every few seconds. After a browser connects or leaves, the change takes until the robot has finished the frames it was drawing, up to a minute |
| The debugging port takes one debugger | The bridge holds that place for as long as it runs, so a debugger of your own cannot attach to a skill's page | The script must be registered for each page the runtime loads |
| A texture a skill drew into stays as drawn | A browser that connects later starts with that texture empty, until the skill draws into it again; everything else a context holds is rebuilt for it (`bridge/gl_state.py`) | The bridge keeps what a context holds, not every frame ever drawn |

## Boot

| Real robot | Virtual robot | Why |
|---|---|---|
| The kernel mounts the root partition and runs `/sbin/init` | Our `vhw/init.c` runs first from an initramfs, mounts the same root partition, then runs the same `/sbin/init` | The place to prepare virtual hardware without touching the partitions |
| No such thing | A root shell on the fourth serial port (`ttyAMA3`) and a guest agent on a virtio serial port, both started by `vhw/init.c` | Lets host tooling run commands, set sensor values and reach services that listen only inside the robot. The robot's own login and SSH are untouched |
| Sound cards named by their drivers | `vhw/init.c` renames the loopback cards to `ADC`, `TLV320DAC3100` and `Loopback` before the robot's init starts | The robot's software opens the cards by name |
| The kernel's command line is the bootloader's: console, root partition, `rw rootwait vt.global_cursor_default=0 net.ifnames=0` | The same, with our console's name, and after it the settings of our stand-ins (`vhw.shell`, `vhw.agent`, `vhw.timescale`, and the order of the sound cards); `/proc/cmdline` shows them | They are how the launcher tells our kernel and `vhw/init.c` what to set up |

## Configuration

The partitions are not changed. At each start the launcher reads these files from the emulator's
disk, changes them as listed, and `vhw/init.c` mounts the result over the original inside the
running robot (`robotemu/overrides.py`).

| File | Change | Why |
|---|---|---|
| `/usr/local/etc/jibo-system-manager.json` | Start-up time-outs multiplied (by 12 at time scale 1, by 3 at the default 4). A side effect: the system manager acts on a shutdown only between two services' starts, so a shutdown asked for while it waits for one can take as long as that service's time-out, twelve minutes here for the last one against one minute on a robot. `scripts/emu stop` therefore waits for the end of start-up before it asks; a `poweroff` typed in the robot does not | Services start more slowly than on the robot |
| `/usr/local/etc/jibo-identity-service.json` | Face identifier `resnetfaceid` instead of `deepid` | `deepid` needs the robot's graphics processor |
| `/usr/local/etc/jibo-lps-service.json` | `CaptureSubsystem.player` set to true | The camera pipeline needs the graphics processor; see Cameras above |
| `/usr/local/etc/jibo-audio-service.json` | Only when the profile has `"audio": {"speech_enhancement": false}`, as the Phoenix profile does: `useMMFx` set to false, which switches off the microphone-array processing (beam forming, echo cancelling, the direction a sound comes from). The wake word and speech still work | That stage is floating-point signal processing, the slowest kind of code to emulate. With the distribution's QEMU its one thread needs more than two processors at real time, which alone forces time scale 4. With our QEMU it takes 85% of one, and the audio service still overruns about 29 times a second and the wake word is lost. In an emulator it has little to work on anyway (see the microphones above) |
| `/etc/ntp.conf` | Time servers removed, when the time scale is not 1 | See Time above |
| `/etc/X11/xorg.conf` | Driver `modesetting` instead of `nvidia`; the vendor's GLX extension disabled; no screen rotation | See GPU above |
| `/usr/local/etc/jibo-system-manager.json` | Also: the skill runtime is started through a wrapper that adds `--use-gl=osmesa` | See OpenGL above |

Two files are added next to the skill runtime, in `/usr/bin/electron/`: the software renderer
`libosmesa.so` and the wrapper `electron-software-gl`. The directory is on a read-only
partition, so `vhw/init.c` shadows it with an in-memory directory that has every original
entry mounted into it, plus the new files. The originals keep their paths and contents.

These mounts, and those of the overridden files, appear in the robot's mount table
(`/proc/mounts`), under `/dev/.vhw` and at the paths they cover.

## Cloud

Only when the profile maps cloud host names to servers (`cloud.hosts`), as the Phoenix profile
does. Without that the robot is left alone and reaches whatever its names resolve to.

| Real robot | Virtual robot | Why |
|---|---|---|
| The robot's cloud names (`api.jibo.io`, `api-socket.jibo.io`, `neo-hub.jibo.io` in the Phoenix image) resolve on the internet | The profile's names are in the robot's hosts file (`/var/etc/hosts`, part of its own state), pointing at 172.24.84.2. QEMU hands connections to that address, port 443, to a gateway in the bridge (`bridge/cloud.py`), which passes each on to the server the profile gives for its name | To use a server of your own, the way a robot owner repoints a robot |
| The servers present certificates from public authorities | The gateway presents a certificate for those names from an authority made for this emulator (`data/robots/<profile>/cloud/`) | The robot's connections are TLS; a server of your own on loopback is plain HTTP |
| The robot trusts the authorities in its trust files | That authority is appended to the trust files the profile lists (`cloud.trust`: the system bundle and the six copies of the cloud client's own file in the Phoenix image), mounted over the originals. The robot's `curl` without options reads a different store and does not trust the gateway | So the robot's own checks pass without being switched off |
| Signed requests carry the time on the robot's clock | When the time scale is not 1, the gateway signs each signed request again with the robot's key and the host's time, after checking that it can reproduce the robot's own signature. Each request gets its own connection | The robot's clock runs slow on purpose; a server rejects a signature more than minutes away from its own time |
| The robot's keys come from first-time setup with a phone | The keys the cloud issued for the robot's name are written to `/var/jibo/credentials.json` at each start, from a file you supply (`cloud.credentials`) | First-time setup needs Wi-Fi and a camera, which the emulator lacks |

## Partitions

None. The six partitions hold exactly the bytes of the image or backup they came from, except
`var` (p5), which is per-robot state. The profile seeds it the way the factory and first-time
setup would write it: at disk build, the robot mode (`int-developer` in the Phoenix profile)
and an identity (serial number, name and addresses that are recognisably made up, unless the
profile supplies its own); at each start, the cloud's host names and keys above. These are
written into `var` by `vhw/init.c`, not mounted over it, so the robot can change them as its own.

## Host

| Real robot | Virtual robot | Why |
|---|---|---|
| Services listen on the robot's address | Also reachable on the host at `127.0.0.1`, port 20000 + the robot's port (registry 28181, body 28282, …) | So a virtual robot does not collide with other software using the robot's port numbers |
| In mode `normal` the robot's firewall rejects connections to most services from outside | The bridge adds one firewall rule that accepts everything from the host (172.24.84.1 as the robot sees it) | The host's tools, and a browser acting as the robot's body, need to reach the robot's services |
