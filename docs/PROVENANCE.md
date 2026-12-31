# Provenance

Where each fact about the robot that this repository's code relies on can be checked. One line
per fact. "Image" means a robot OS image a developer can obtain (see
[BRING-YOUR-OWN.md](BRING-YOUR-OWN.md)); "robot" means observation on a real robot, for which
`tools/robot-collect.sh` gathers the output; "experiment" means something measured in the emulator
by feeding the robot's unmodified software an input and reading its own output.

`tools/robot-collect.sh` prints no keys, Wi-Fi settings or photos, and masks MAC addresses,
the values of the robot's identity file and its host name (those of six characters or more)
wherever they turn up. That is all it knows to mask: read its output before you share it.

## Disk and boot

| Fact | Used by | Source |
|---|---|---|
| Partition names and order (rootfsA, rootfsB, recovery, services, var, skills) and their mount points | `robotemu/disk.py` | Image: `/etc/fstab`; the partition names shown by the community flashing tools |
| The disk is 30,777,344 sectors (15,388,672 KiB). Its partitions follow each other from sector 34 to the last sector before the table's copy: 2,048,000 sectors for each root slot, 102,400 recovery, 4,096,000 services, 1,024,000 var, 21,458,877 skills | `robotemu/disk.py` | Robot: `/proc/partitions`, and `start` and `size` of each partition under `/sys/block/mmcblk0` |
| The kernel's command line: `console=ttyS0,115200 root=/dev/mmcblk0p<n> rw rootwait vt.global_cursor_default=0 net.ifnames=0` | `robotemu/emulator.py` | Robot: `/proc/cmdline`, and `set_bootargs` in the bootloader's settings |
| Both root slots hold a filesystem after flashing | `robotemu/disk.py` | Image: `/etc/first_boot_resize` in the var partition image resizes the filesystem on both |
| Four processors and 2 GB of memory | `robotemu/emulator.py` | Robot: the processors in `/proc/cpuinfo` and `MemTotal` in `/proc/meminfo`, both printed by `tools/robot-collect.sh` |
| Kernel version 3.10.104; tick rate 1000 with high-resolution timers | `kernel/` | Image: version string inside `/boot/jibo.fit`, `/lib/modules/3.10.104`, and the configuration embedded in that kernel |
| `/var/jibo/mode.json` gates the registry, X and the system manager | profiles | Image: `/etc/init.d/S69start-X11`, `S75jibo-service-registry`, `S78jibo-system-manager`, `/usr/bin/jibo-getmode` |
| `/var/jibo/identity.json` holds `serial_number`, `name`, `cpuid`, `wifi_mac` | `robotemu/disk.py` | Robot: field names of the file |
| The robot's console is `ttyS0` | `vhw/init.c` | Image: `/etc/inittab` |
| `eth0` has the static address 172.24.84.101/24 | `robotemu/emulator.py` | Image: `/etc/network/interfaces` in the var partition image |
| The watchdog is fed every 50 s | `kernel/config.fragment` (software watchdog) | Image: `/etc/inittab` |
| The eMMC chip has two boot areas of 4096 KiB, `mmcblk0boot0` and `mmcblk0boot1` | `kernel/patches/virtio-blk-boot-areas.patch`, `robotemu/boot.py` | Robot: `/proc/partitions` |
| The bootloader's settings are in `/dev/mmcblk0boot1` at 0x3fe000, 0x2000 bytes: a CRC-32 of the rest, then `name=value` strings | `robotemu/boot.py` | Image: `/etc/fw_env.config`. The format: U-Boot's public source and documentation. Experiment: settings written by the robot's `fw_setenv` are read by the launcher, and `smoke/p6-update.py` compares the two |
| A boot area is write-protected until 0 is written to `/sys/block/<area>/force_ro` | `kernel/patches/virtio-blk-boot-areas.patch` | Image: the updater does so before every `fw_setenv` (`jibo-ota-updater/src/apply_os.js`). The Linux MMC driver's public documentation |
| An OS update: the updater installs on the root partition not in use, sets `activeroot` (1 or 2), `upgrade_available` 1, `bootcount` 0 and `bootlimit` 1, and restarts; from the new root it expects `bootcount` 1, removes `upgrade_available`, and copies the new root over the old | `robotemu/boot.py`, `smoke/p6-update.py` | Image: `/usr/lib/node_modules/@jibo/jibo-ota-updater/src/apply_os.js` |
| While `upgrade_available` is not 0 the bootloader counts each start in `bootcount`, and otherwise takes the count as 1; past `bootlimit` it runs `altbootcmd` instead of `bootcmd` | `robotemu/boot.py` | U-Boot's public documentation and source of boot counting in its settings |
| A robot's `altbootcmd` is `run switchroot && run bootcmd`, `switchroot` makes `activeroot` 2 when it is 1 and 1 otherwise, and `bootcmd` saves the settings (in `set_board`) before it loads the kernel from the partition `activeroot` names. A robot with no update under way has `activeroot=1`, `bootcount=1`, `bootlimit=1` and no `upgrade_available`. `bootcmd` also plays a start-up sound from the first root partition | `robotemu/boot.py` | Robot: `fw_printenv` |
| A partition backup set: `backup-set.json` (`kind` "jibo-partition-backup-set", `status`, and per partition its `name`, `size_bytes`, `sha256` and the path of its `image`), with each image in a directory of the partition's name | `robotemu/image.py` | A backup set of a robot, as a community backup tool wrote it. Its partition sizes are the robot's, to the byte, and its `first_lba` values the start sectors above |
| An update package is a tar file with an optional `filesystem.tar.bz2` and optional `preinstall` and `postinstall` programs; it is handed over with `jibo-apply-update --source ... --subsystem os ...`, which records the work in `/var/jibo/ota.json` and restarts, and a start-up script continues it. It draws its progress on the screen, and is called with the display and its key named (`DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority`); without the key it ends in an error | `smoke/p6-update.py` | Image: `jibo-ota-updater/src/apply-update.js`, `gui.js`, `apply_common.js`, `package-update.js`, `/etc/init.d/S72jibo-apply-update`, `/usr/bin/startx` |
| The updater's list `/var/jibo/ota.json` holds `items` and `idx`, the item being worked on, null when all are installed. For a services update with a filesystem it unmounts `/usr/local`, makes a new filesystem on the partition, mounts and fills it; for a skill it empties the skill's directory first. It works from a start-up script that comes before the system manager's, and every path through it ends in a restart; the list is removed in the start after, once the system manager is registered. An update that failed is tried again only when `wlan0` reports its link up | `robotemu/overrides.py` (`updating`) | Image: `jibo-ota-updater/src/apply_common.js`, `apply_services.js`, `apply_skill.js`, `apply-update.js`, `work_state.js`; the order of `/etc/init.d` |

## Main-board devices (`kernel/stubs/vhw-board.c`)

| Fact | Source |
|---|---|
| Thermal zones 0–5 and their types; hwmon0–6, their names, files and typical values; `backlight.9` with brightness 0–10; fan PWM file | Robot: `/sys/class/thermal`, `/sys/class/hwmon`, `/sys/class/backlight`. Image: the paths in `/usr/local/etc/jibo-body-service.json` |
| The body service switches the mode of `thermal_zone1` | Experiment: the service exits when that file cannot be written |
| GPIO lines 81, 82, 140, 144, 191 are driven by start-up scripts; line 84 is an input that reads high | Image: `/etc/init.d/S09wifi-enable`, `S39audio-enable`, `S63body-board-power`. Robot: `/sys/kernel/debug/gpio` |
| The inertial sensor is an ICM-20608-G on `/dev/spidev1.0` | Image: class and function names in `libJiboBodyService.so`, and its configuration file. Registers: the sensor's public register map |
| Which registers the robot reads and writes (0x3B–0x48 in one read, 0x6A–0x6C, 0x1B, 0x1C, 0x75) | Image: `libJiboBodyService.so` |
| Sound cards `ADC` (8 channels, 16 kHz, periods of 160 frames in a buffer of 640), `TLV320DAC3100` (2 channels, 48 kHz, 480 in 1920), then `Loopback` and `Dummy`. The first two are numbered 0 and 1 in either order: one start of a robot had `ADC` first, another `TLV320DAC3100` | Robot: `/proc/asound` on two starts. Image: `/etc/asound.conf`, `/usr/local/etc/jibo-audio-service.json`, `/etc/init.d/S60alsaloopback` |
| Input devices: `event0` is the power key, `event1` the touch panel, `event2` the panel's stylus input; no `/dev/input/mice` or `mouse<n>` | Robot: `/proc/bus/input/devices`, `/dev/input` |
| A robot has `/dev/ttyTHS0`, `ttyTHS1` and `ttyTHS2`; the third was never opened on a robot in use. The robot's board utility opens it whatever board it is told to address, and ends when it cannot | Robot: `/dev` (the third port's access time is the start of the robot). Experiment: without the port `jibo-bbutil` prints "can't open serial port /dev/ttyTHS2" and sends nothing |
| GPIO line 81 is the boards' "recovery pin": a board powered on while it is high starts its bootloader. Line 82 is the supply of the torso's and the pelvis's board, line 140 that of the head's. The robot's start-up puts 81 low and the two supplies on, and its shutdown takes them off | Image: `/etc/init.d/S35body-board-power`; the help text of `/usr/bin/stm32flash` (option `-P`); `/usr/local/bin/boot0`, `boot1`, `head-on`, `head-off`, `torso-on`, `torso-off` |
| The device tree node `jibo-bodyboards` has a child for `head`, `torso` and `pelvis`, each with the properties `part` and `revision`, both text. The robot's boot image holds device trees for three kinds of robot: head `JB1003` revision 7 and torso `JB1004` revision 5 in all, pelvis `JB1005` revision 5 in two and `JB1017` revision 1 in one | Image: `/boot/jibo.fit`; `/usr/local/bin/jibo-bbfw-update`, which reads them and takes the firmware file `<part>_Rev_<revision>.bin`, for the torso `..._dc.bin`. Which of the three a robot has: its pelvis board's revision in `/axis_info` (1). `/proc/device-tree/jibo-bodyboards` itself is still **to confirm on a robot** (`tools/robot-collect.sh` reads it) |

## Motor boards (`bridge/packets.py`, `bridge/boards.py`)

| Fact | Source |
|---|---|
| Frame layout, escape bytes, CRC-16 table, address byte | Image: `libJiboBodyService.so` (functions `PacketBuffer::checkCRC`, `BoardIO::write`). Experiment: the frames the body service sends decode with a correct checksum |
| Packet ids and payload layouts | Image: debug information in `libJiboBodyService.so` (`SPId`, `InfoStruct`, `MotorStateStruct`, …) |
| Board addresses: neck 1 on `ttyTHS0`; torso 2 and pelvis 3 on `ttyTHS1` | Image: `/usr/local/bin/jibo-bbfw-update`, `jibo-body-service.json`. Experiment: destinations of the frames sent on each port |
| Start-up exchange: info, motor configuration, limits, stream command with report periods in ms; fault query every few seconds; battery query to the pelvis board | Experiment |
| Status flags: indexed 0x01, enabled 0x02, braked 0x04, moving 0x08, stalled 0x10, time-out 0x20, fault 0x40 | Image: `/usr/local/bin/jibo-index-body` |
| Reported command mode: 0 idle, 1 PWM, 2 torque, 3 velocity, 4 trajectory, 5 position-velocity | Experiment: the mode the body service reports for each value |
| Positions are encoder ticks; the service turns them into radians with the ticks per rotation from the limits packet, the per-axis offset and direction from its configuration, wrapped to one turn | Experiment. Image: `jibo-body-service.json` |
| Ticks per rotation of the body: torso 33400, pelvis 30060, neck 11133. The motor's own encoder gives 1336 ticks per turn of the motor on all three boards | Image: constants in the board firmware files `JB1004`, `JB1005` (`/usr/local/share/bodyboard_fw`). Robot: `ticksPerRev` 1336 in `/axis_tuning`, which makes the torso's gearing 25 and the pelvis's 22.5. The neck's value fits a gearing of 25/3 (11133.3); measured directly it is still **to confirm on a robot** (two `/axis_state` messages of a moving neck: the change of `inc_pos` against that of `pos`) |
| A motor state report carries the position counted from power-on, the position counted from the index mark, and where the board's controller wants the motor, counted like the first | Experiment: the body service reports the first as `inc_pos` and derives `pos` from the second. Robot: `ref_pos` in `/axis_state` is within a few tens of ticks of `inc_pos` on a moving robot |
| Current is reported in sense counts of 1/1320 A; the limit of 3102 counts shows as 2.35 A. The drive level is reported in steps of 1/1999 of full | Experiment. Robot: `cur_limit` 2.35 in `/axis_state`; the three `cur` values there are whole counts of 1/1320 A, the three `pwm` values whole steps of 1/1999 |
| On an indexed robot the body service reports `vel_limit` 9.99999, `acc_limit` 30 and `mode` 7 for every axis, and `status` 3 at rest and 11 in motion | Robot: `/axis_state`. Experiment: the same values in the emulator |
| Control flag 0x01 drives the motor and 0x80 asks for indexing; position commands are ignored before indexing; a command expires after its time-out, setting the time-out flag until the next command | Experiment for what the body service sends. How a board reacts: **to confirm on a robot** by the robot's own indexing behaviour |
| The configuration packet of each board: the motor's constants (back-EMF constant, winding resistance), its encoder's ticks per turn, the controller's gains, limits and velocity filter | Image: the motor constants in the board firmware files. Robot: `/axis_tuning` |
| Board revisions: neck 7, torso 5, pelvis 1 | Robot: `/axis_info`. Image: the revision in the names of the firmware files |
| Battery: remaining capacity is estimated from the system voltage, 13.0 V empty to 16.4 V full of 2.6 Ah; it only falls on battery power and only rises on external power | Image: table in `libJiboBodyService.so` (`SOCEstimate`). Experiment: the body service's `/power` capacity for each voltage from 16.4 down to 12.8 V in steps of 0.2 (`bridge/boards.py` uses those points) |
| At an estimated capacity of zero the body service announces a shutdown and the robot powers itself off | Experiment: "Scheduled shutdown in 10 seconds!" in the robot's log at 13.0 V, then its own power-down |
| `/power` reports `source` from the charger's adapter-present bit, `vsys` from the pelvis board's system voltage, `charge_rate` from its output current in amperes | Experiment |
| On its charger with a full battery a robot reports a system voltage of 18.0 V, a charge rate of 0, its full capacity, and a battery temperature of 25 | Robot: `/power`. That the system runs from the adapter whenever one is present, whatever the battery holds: the charger's public data sheet (its selection of the system's power source). The voltage and the charge rate while a battery fills: **to confirm on a robot** (`/power` on the charger after a while off it) |
| A full battery lasts about 30 minutes off the charger | Image: the robot's own answer to the question, in the main skill's scripted responses (`SUP_GEN_BatteryLife`) |
| A battery temperature the pelvis board cannot measure (999) is taken as no battery, and locks motion out (lockout bit 1) | Experiment (`smoke/handling.py`) |
| Charger registers as a BQ24725A reports them: option word (bit 4: adapter present), charge current and voltage, input current, manufacturer id 0x0040, device id 0x000B | The charger's public data sheet. Experiment: the body service reports `EXTERNAL` and battery id 16395. Robot: `/power` reports the same id |
| Temperatures in degrees Celsius; voltages in millivolts; which board's values feed which body-service output: each board's motor temperature its own, the pelvis board's temperature the intake's, the neck board's the exhaust's, the neck board's hatch voltage `v_hatch` | Experiment: a different value forced into each board's report |
| A robot in use reports 42 degrees for the neck motor, 30 for the other two, 30 for the intake and the torso board, 33 for the exhaust, and 0.237 V on the sensor of its closed hatch | Robot: `/misc` |
| Touch pads: untouched, the six pads count 374, 388, 436, 212, 270 and 350, in the body service's order, which gives each touch key's count in the order of `headTouchMapping` | Robot: `/touch`. Experiment: a different count for each key |
| A pad's count drops when touched | **To confirm on a robot** (`/touch` with a hand on the head) |
| Which of the neck board's six touch keys is which pad of the body service | Image: `headTouchMapping` in `jibo-body-service.json`, read at run time. Experiment: each key pressed in turn (`smoke/handling.py`) |

## The boards' bootloader (`bridge/board_bootloader.py`, `bridge/boards.py`)

| Fact | Source |
|---|---|
| How the robot gives its boards a firmware: boot line high, both supplies off and on, boot line low; its flashing tool writes the head's board on `ttyTHS0` and the torso's on `ttyTHS1` at once (erase 32 pages, write, read back, start at the beginning of the flash); its board utility sends the torso's board `info` and `flashmode`; the flashing tool writes the pelvis's board on `ttyTHS1`; the torso's supply goes off and on | Image: `/usr/local/bin/jibo-bbfw-update` |
| It does so in every update of the services, and stops for a running body service | Image: `jibo-ota-updater/src/apply_services.js`, `jibo-bbfw-update` |
| The boards' microcontroller is an STM32 with 64 KB of flash from 0x08000000 in pages of 2 KB, 16 KB of memory from 0x20000000, and a Cortex-M3 or M4 core: of the chips the robot's flashing tool knows, the one it calls "STM32F302x4(6/8)", product 0x439 | Image: the firmware files in `/usr/local/share/bodyboard_fw` (59 to 64 KB each; the first word, the stack's top, is 0x20004000; the vectors lie in 0x0800xxxx and include the memory, bus and usage faults that only those cores have); the 32 pages the updater has erased; the list of chips in `/usr/bin/stm32flash`. Inferred, so **to confirm on a robot**: the flashing tool prints the product it finds when it runs |
| The bootloader's protocol: a first byte 7F, commands as a byte and its complement, 79 for yes and 1F for no; the commands and their framing; from protocol version 3.0 on a chip erases with the extended command | ST's public application note AN3155. The version this model reports, 3.1, and its list of commands are the model's choice of what such a chip has: the version and commands of a real board are **to confirm on a robot** (the flashing tool prints the version) |
| The chip's memory map: the bootloader's own code from 0x1FFFD800, option bytes at 0x1FFFF800 | ST's public reference manual for the chip |
| Packet 29, `FLASH_MODE`, sent to the torso's board: it then passes the bare line through to the board behind it | Image: debug information in `/usr/local/bin/jibo-bbutil` (`P_FLASH_MODE`, `FlashModeStruct`), the command file `/usr/local/bin/flashmode`, and the order of `jibo-bbfw-update`. That the torso's board passes the line both ways until its supply is switched is this model's reading of that order: **to confirm on a robot** only by its working there |
| The robot's own tools give all three emulated boards their firmware | Experiment: `jibo-bbfw-update` run in a virtual robot ends with "All finished!", and the boards hold 61,144, 60,004 and 64,236 bytes, the sizes of the three files |

## Body geometry (`bridge/imu.py`)

| Fact | Source |
|---|---|
| The chip reports +1 g along an axis that points up, and turning by the right-hand rule about the same three axes | The sensor's public data sheet (orientation of axes and polarity of rotation). Experiment: turned about "up" at a known rate, the body service reports that rate about its own up axis with the right sign (`smoke/handling.py`) |
| The body service takes the turning that its own joints cause out of the gyroscope's reading before it reports it, so the sensor has to turn with the head | Experiment: with the head turning at 0.66 rad/s the body service reports 0.03 rad/s (`smoke/handling.py`) |
| Motion lockout bits in `/axis_state`: 2 when "up" leans too far (set below 0.7 of upright, cleared above 0.9), 4 while the sensor measures almost nothing (free fall) | Experiment (`smoke/handling.py`). Image: the thresholds are `imu.tip_start_thresh`, `tip_end_thresh` and `imu.fallDetector` in `jibo-body-service.json` |
| The sensor's orientation as a function of the three joint angles: a chain of rotations about tilted axes | Experiment: fitted to the body service's own `/imu` output at eight poses, to within 0.0002. The tilt angles and axis offsets themselves are read at run time from the image's `jibo-kinematic-model.json` and `jibo-body-service.json`; they are not in this repository |

## Screen and skill runtime

| Fact | Used by | Source |
|---|---|---|
| The X server has a generic `modesetting` driver besides the vendor's; its configuration names the vendor driver, loads the vendor GLX extension and rotates the panel | `kernel/stubs/vhw-display.c`, `robotemu/overrides.py` | Image: `/usr/lib/xorg/modules/drivers`, `/etc/X11/xorg.conf`. Robot: X log |
| The X server's touch driver crashes when `/dev/input/event1` is missing | `vhw/init.c` | Experiment |
| Input devices `as3722-input` (power key), `synaptics_dsx` (the touch panel) and `synaptics_dsx_stylus`: their identifiers, physical paths, properties, keys and axes | `vhw/init.c`, `smoke/touch.py` | Robot: `/proc/bus/input/devices` |
| The panel reports positions from 0 to 719 across and 0 to 1279 along, in ten multi-touch slots, with a contact's width and length. A finger coming down is one report: tracking id, `BTN_TOUCH`, `BTN_TOOL_FINGER`, position, width and length, as far as each differs from the last; a finger going up one: tracking id -1 and the two keys. A moving finger is reported every 8 to 9 ms (median 8.8), a resting one not at all (a finger held for 2.7 s: one report). The single-touch axes it names are never reported | `vhw/init.c` | Robot: `evtest /dev/input/event1` while touching the screen. The stylus input's ranges: **to confirm on a robot** (`evtest /dev/input/event2`); the panel's are used |
| A robot's X server reads the panel with the driver `tslib` named in its configuration, besides `synaptics` for the same device and `evdev` for the stylus input and the power key; nothing holds the panel for itself | `vhw/init.c` | Image: `/etc/X11/xorg.conf`. Robot: X log; `evtest` receives the panel's reports while X runs. Experiment: the same drivers attach in the emulator |
| The touch driver takes a finger's position from the multi-touch position reports, a touch from `BTN_TOUCH`, and scales the panel's 720×1280 to the screen; it turns the position when the screen is turned | `vhw/init.c` | Image: `Width` and `Height` in `/etc/X11/xorg.conf`; the driver imports the X server's `RRGetRotation`. Experiment: with reports as the panel's, the X server's pointer goes down within a pixel and a half of where the finger is put, at five points, and a skill's page is clicked there (`smoke/touch.py`) |
| The touch library drops a report that is far from the one before it unless the next is near it, and smooths over the last few | `vhw/init.c` | Image: `/etc/ts.conf` (`variance delta=30`, `dejitter delta=100`). Experiment: a finger reported 190 units away in one report and then lifted is let go where it went down; a finger lifted while moving 18 pixels a report is let go 19 pixels behind |
| Electron 1.4.3 accepts `--use-gl=osmesa` and then loads `libosmesa.so` from its own directory | `gl/build.sh`, `robotemu/overrides.py` | Experiment: Electron's own error message names the path |
| The skill runtime reads the registry address and the skill's page from fixed argument positions | `robotemu/overrides.py` (the wrapper appends its switch) | Experiment |
| The skill runtime is started by the system manager with the executable and arguments in its configuration; skills are started by name through `/skill/launch` | `robotemu/overrides.py` | Image: `jibo-system-manager.json`, the system manager's own web console |
| The skill runtime is started with a debugging port, 9222, which listens inside the robot only and speaks the Chrome DevTools protocol; a script registered there with `Page.addScriptToEvaluateOnLoad` runs before a page's own scripts | `bridge/gl.py` | Image: the runtime's arguments in `jibo-system-manager.json`. The protocol: Chrome's public documentation. Experiment: the bridge's script is in place when the main skill makes its WebGL context |
| The main skill draws through one WebGL context on one canvas, and deletes its shaders once they are linked into a program | `bridge/gl_state.py` | Experiment |
| The skill started in each mode (`@be/be` in `normal`, `oobe-config` in `oobe`, none in the developer modes) | profiles | Image: `/usr/local/etc/jibo-ssm/jibo-ssm-<mode>.json` |
| The main skill waits for the secure-transfer service's `hasBackupData`, which needs the robot's loop from its cloud | `profiles/5x1-backup.json` | Experiment. Image: `@be/be/index.js`, `jibo-sts/service/SecureTransferService.js` |

## Services

| Fact | Used by | Source |
|---|---|---|
| Remote-call messages (`type`, `messageId`, `instanceId`, `methodName`, `args`) and the expression service's methods `indexRobot`, `createAndPlayAnimation`, `setLEDColor` on port 10015 | `robotemu/services.py` | Image: `jibo-ssm/lib/expression-process.js`, `jibo-service-framework` |
| Animation format: `DOFAnimation` with channels per joint (`topSection_r`, `middleSection_r`, `bottomSection_r`) | `robotemu/services.py` | Image: the `.anim` files shipped with the skills |
| The face identifier `deepid` needs the graphics processor; `resnetfaceid` does not | `robotemu/overrides.py` | Experiment: the identity service stops with a CUDA error, and starts with the other identifier |
| Perception starts without cameras when `CaptureSubsystem.player` is true | `robotemu/overrides.py` | Experiment. Image: the key is in `jibo-lps-service.json` |
| The system manager waits `startup_timeout` for each service before starting the next | `robotemu/overrides.py` | Experiment. Image: `jibo-system-manager.json` |
| The system manager answers `GET /service/list` on port 8585 with its services (`name`, `enabled`, `running`), and only once it is not in the middle of starting them; a shutdown asked for before that is not acted on until the service it waits for reports or times out | `robotemu/emulator.py` (`started`, `stop`) | Image: the request is the one its own web console makes (`/usr/local/var/www/system`). Experiment: asked 8 s after power-on, the answer comes when the last service is up, and a shutdown then takes a minute; asked for the moment the last service registers, a shutdown hung for the three minutes we gave it |
| `GET /skill/list`, and `POST /skill/launch` and `/skill/terminate` with a skill's name | `robotemu/emulator.py` | Image: the same web console. Experiment (`smoke/skill-install.py`) |
| A developer's skills live in `/opt/jibo/Skills`, one directory each with a `package.json` (`name`, `version`, `jibo.main`), owned by the user `jibo-skill` | `robotemu/emulator.py` (`install`) | Image: `skill.path.devs` in `jibo-system-manager.json`; the skills that come with the image. Experiment: a directory put there is listed at once |
| The skill runtime shows a skill's window when its page sends it `init-done` | `smoke/hello-skill` | Image: `/usr/local/bin/jibo-ssm/lib/skills-main-process.js`. Experiment: without it the page loads and stays hidden |

## An early OS (release 3.3.4 of 2017, from a robot that was never set up)

| Fact | Used by | Source |
|---|---|---|
| Its system manager ends at start-up, before it starts any service, when `wpa_supplicant` does not answer on its control socket for `wlan0`; with the socket there it goes on, connected to a network or not | `kernel/config.fragment` (a simulated radio), `robotemu/emulator.py` | Experiment: without a `wlan0` it logs "Unable to connect to wpa_supplicant" and exits with status 70 a minute later; with the kernel's simulated radio it starts all its services. Image: `wifi.wpa` in `jibo-system-manager.json` |
| The robot's own start-up brings `wlan0` up and runs `wpa_supplicant` on it with the settings in `/var/etc/wpa_supplicant.conf` | the same | Image: `/etc/network/interfaces`, `/usr/sbin/wireless-startup`, `/etc/init.d/S40network` |
| Its system manager has one time-out for the start of every service, `service.startup_event_timeout`, and no list of services to ask for; it answers 404 to `GET /service/list` | `robotemu/overrides.py`, `robotemu/emulator.py` (`started`) | Image: `jibo-system-manager.json`. Experiment |
| Its skill runtime is Electron 1.0.1 in `/usr/local/electron`, started by the system manager both for a skill and as the service that runs the skills; it takes `--use-gl=osmesa` as the later one does | `robotemu/overrides.py` | Image: `jibo-system-manager.json`, `/usr/local/electron/version`. Experiment: both start with the software renderer |
| A skill runtime says which it is in the `User-Agent` of its debugging port's `/json/version` ("Electron/1.0.1" here, "Electron/1.4.3" in the Phoenix image). In this one a script evaluated in one of its windows before the window's first page has arrived, or registered to run in every page, leaves that page without its own script paths, and the skill in it does not load; `Page.getResourceTree` and the `Page.frameNavigated` event tell which page a window has without running anything | `bridge/gl.py` | Experiment: with the script put in early the page's module is the runtime's own start-up script and 15 modules are loaded; put in after the page arrived, the page's module is the page and the set-up skill loads its 559 modules and draws. The protocol: Chrome's public documentation |
| It passes all sound through PulseAudio, in sinks of PulseAudio's own, which takes about three emulated processors at time scale 1 once the services run | `profiles/clone.json` (no time scale of its own) | Image: `/etc/pulse/system.pa`, `/etc/asound.conf`. Experiment: processor time per process over ten seconds |
| Its start-up lists two public name servers before any network is joined; a default route and further name servers come from the Wi-Fi network's DHCP answer, and the wired port has an address and no route | `vhw/init.c` (`vhw.gateway`), `robotemu/emulator.py` | Image: `/etc/init.d/S04dns-prime`, `/etc/network/interfaces` in the var partition image, `/usr/share/udhcpc/default.script`. Experiment: with the route added the robot resolves names and fetches a page |
| In mode `oobe` it starts its set-up skill by itself, which finds the robot's axes and then shows where to go on with a phone and a QR code | `profiles/5x1-backup.json` | Experiment: the three boards indexed, and the screen as a browser drew it |

## Cloud

| Fact | Used by | Source |
|---|---|---|
| `/etc/hosts` is a link into the var partition | `robotemu/cloud.py` | Image: the link itself |
| The robot's keys are in `/var/jibo/credentials.json` with the fields `accessKeyId`, `secretAccessKey`, `region`; first-time setup obtains them for the robot's name | `robotemu/cloud.py` | Image: `oobe-config/behaviors/oobe/cloud-init.js` |
| The cloud names follow from the region: `https://{region}.jibo.io` and `wss://{region}-socket.jibo.io` for the cloud client; the speech hub's name per region | `profiles/phoenix.json` | Image: `@jibo/jibo-server-client/lib/region_config.json`, `jibo-jetstream-service.json`, `jibo-server-service.json` |
| The cloud client trusts only the authorities in `lib/http/phoenix-ca.pem` beside it (six copies); native services use the system bundle | `profiles/phoenix.json` (`cloud.trust`) | Image: `@jibo/jibo-server-client/lib/http/node.js`; `/etc/ssl/cert.pem`. Experiment: with the emulator's authority appended, the robot's services complete their requests |
| Requests are signed with AWS Signature Version 4 | `bridge/cloud.py` | Image: the `aws4` module and the client's signers. The algorithm: Amazon's public documentation and test vectors. Experiment: the gateway reproduces every signature the robot sends |
| With keys for a cloud that knows it, the main skill leaves its start-up picture and shows "Touch", then the eye | `profiles/5x1-backup.json` | Experiment |

## Sound

| Fact | Used by | Source |
|---|---|---|
| The audio service captures 8 channels at 16 kHz from `hw:ADC` and plays 2 channels at 48 kHz to `hw:TLV320DAC3100`; channels 0 to 5 are the microphones | `bridge/audio.py` | Robot: `/proc/asound`. Image: `jibo-audio-service.json`. Experiment: sound played to all six microphone channels is recognised |
| The image has `arecord` and `aplay` | `bridge/audio.py` | Image: `/usr/bin` |
| The robot sets the microphone converter's and the amplifier's mixer controls by number at start-up | `kernel/patches/aloop-without-controls.patch` | Image: `/root/InAudioSetup.sh`, `/root/OutAudioSetup.sh`, run by `/etc/init.d/S57alsa-volume`. Experiment: on a stock loopback card control 1 then reads 80000 and the card captures a quarter too fast |
| `AudioService.useMMFx` switches the microphone-array processing on and off; the wake word is recognised either way | `robotemu/overrides.py` | Image: the key in `jibo-audio-service.json`. Experiment: `smoke/p3-body.py` passes with it off; the audio service's busiest thread goes from 64% of an emulated processor to 2% |
| The speech service takes `POST /tts_speak` with `prompt`, `locale`, `voice` and `mode` on port 8089 | `smoke/p3-body.py` | Image: strings in `libJiboTTSService.so`. Experiment |
| A recognised wake word is logged by the audio service as a detection of type `hotphrase` | `smoke/p3-body.py` | Experiment |
| The listening service sends a speech hub Ogg Opus at 64 kbit/s, variable rate, at up to 1.2 times real time | `bridge/audio.py` (the microphones' noise) | Image: `HubClient` in `/usr/local/etc/jibo-jetstream-service.json` |
| It sends a page of sound once about 4.2 KB have gathered, or 255 packets (5.1 s). Exact silence is 3 bytes a packet, so a silent turn sends nothing, and the end of a sentence waits in the robot for sound to follow it | `bridge/audio.py` | Experiment: the robot's traffic to the hub, captured in the robot with its `tcpdump`, in a turn with nothing said, with a one-second answer, and with speech throughout; the packet sizes from libopus on the same sound |
| The 5x1 speech hub closes a listening turn as "no input" when fewer than three pages of sound have reached it nine seconds after the turn opened, wants 8,500 bytes in three pages before it recognises anything, and does not use the time limit for the start of speech that the robot sends | `bridge/audio.py` | The hub's public source: github.com/Jibo-Revival-Group/BEefy, `WebSocketTurnFinalizationService.cs`, commit 39d8a5e. Experiment |
| The level of the microphones' noise, about -61 dBFS | `bridge/audio.py` | Chosen, not measured: to confirm on a robot in a quiet room |
