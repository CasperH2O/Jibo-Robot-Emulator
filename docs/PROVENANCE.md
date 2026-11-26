# Provenance

Where each fact about the robot that this repository's code relies on can be checked. One line
per fact. "Image" means a robot OS image a developer can obtain (see
[BRING-YOUR-OWN.md](BRING-YOUR-OWN.md)); "robot" means observation on a real robot, for which
`tools/robot-collect.sh` gathers the output; "experiment" means something measured in the emulator
by feeding the robot's unmodified software an input and reading its own output.

## Disk and boot

| Fact | Used by | Source |
|---|---|---|
| Partition names and order (rootfsA, rootfsB, recovery, services, var, skills) and their mount points | `robotemu/disk.py` | Image: `/etc/fstab`; the partition names shown by the community flashing tools |
| Partition sizes: 1,024,000 KiB root slots, 51,200 recovery, 2,048,000 services, 512,000 var, 10,729,438 skills; disk 15,388,672 KiB | `robotemu/disk.py` | Robot: `/proc/partitions` |
| Both root slots hold a filesystem after flashing | `robotemu/disk.py` | Image: `/etc/first_boot_resize` in the var partition image resizes the filesystem on both |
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
| While `upgrade_available` is 1 the bootloader counts each start in `bootcount`, and past `bootlimit` runs its alternative start instead | `robotemu/boot.py` | U-Boot's public documentation of boot counting. That the alternative on a robot is the other root partition: the updater's own comment there ("recovery-booted back to the original partition"); what else it does: **to confirm on a robot** (`fw_printenv`) |
| An update package is a tar file with an optional `filesystem.tar.bz2` and optional `preinstall` and `postinstall` programs; it is handed over with `jibo-apply-update --source ... --subsystem os ...`, which records the work in `/var/jibo/ota.json` and restarts, and a start-up script continues it | `smoke/p6-update.py` | Image: `jibo-ota-updater/src/apply-update.js`, `apply_common.js`, `package-update.js`, `/etc/init.d/S72jibo-apply-update` |

## Main-board devices (`kernel/stubs/vhw-board.c`)

| Fact | Source |
|---|---|
| Thermal zones 0–5 and their types; hwmon0–6, their names, files and typical values; `backlight.9` with brightness 0–10; fan PWM file | Robot: `/sys/class/thermal`, `/sys/class/hwmon`, `/sys/class/backlight`. Image: the paths in `/usr/local/etc/jibo-body-service.json` |
| The body service switches the mode of `thermal_zone1` | Experiment: the service exits when that file cannot be written |
| GPIO lines 81, 82, 140, 144, 191 are driven by start-up scripts; line 84 is an input that reads high | Image: `/etc/init.d/S09wifi-enable`, `S39audio-enable`, `S63body-board-power`. Robot: `/sys/kernel/debug/gpio` |
| The inertial sensor is an ICM-20608-G on `/dev/spidev1.0` | Image: class and function names in `libJiboBodyService.so`, and its configuration file. Registers: the sensor's public register map |
| Which registers the robot reads and writes (0x3B–0x48 in one read, 0x6A–0x6C, 0x1B, 0x1C, 0x75) | Image: `libJiboBodyService.so` |
| Sound cards `ADC` (8 channels, 16 kHz), `TLV320DAC3100` (2 channels, 48 kHz), `Loopback`, `Dummy`, in this order | Robot: `/proc/asound`. Image: `/etc/asound.conf`, `/usr/local/etc/jibo-audio-service.json`, `/etc/init.d/S60alsaloopback` |
| Input devices: `event0` is the power key, `event1` the touch screen | Robot: `/proc/bus/input/devices` |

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
| Ticks per rotation: torso 33400, pelvis 30060, neck 11133 | Image: constants in the board firmware files `JB1004`, `JB1005` (`/usr/local/share/bodyboard_fw`). The neck's value: **to confirm on a robot** (ratio of `inc_pos` to `pos` in `/axis_state`) |
| Current is reported in sense counts of 1/1320 A; the limit of 3102 counts shows as 2.35 A | Experiment. The limit's value: **to confirm on a robot** (`cur_limit` in `/axis_state`) |
| Control flag 0x01 drives the motor and 0x80 asks for indexing; position commands are ignored before indexing; a command expires after its time-out, setting the time-out flag until the next command | Experiment for what the body service sends. How a board reacts: **to confirm on a robot** by the robot's own indexing behaviour |
| Motor constants in the configuration packet (back-EMF constant, winding resistance) | Image: constants in the board firmware files. The other configuration values a real board reports: **to confirm on a robot** (`/axis_tuning`); the emulator reports zeros |
| Battery: remaining capacity is estimated from the system voltage, 13.0 V empty to 16.4 V full of 2.6 Ah; it only falls on battery power and only rises on external power | Image: table in `libJiboBodyService.so` (`SOCEstimate`). Experiment: the body service's `/power` capacity for each voltage from 16.4 down to 12.8 V in steps of 0.2 (`bridge/boards.py` uses those points) |
| At an estimated capacity of zero the body service announces a shutdown and the robot powers itself off | Experiment: "Scheduled shutdown in 10 seconds!" in the robot's log at 13.0 V, then its own power-down |
| `/power` reports `source` from the charger's adapter-present bit, `vsys` from the pelvis board's system voltage, `charge_rate` from its output current in amperes | Experiment |
| A full battery lasts about 30 minutes off the charger | Image: the robot's own answer to the question, in the main skill's scripted responses (`SUP_GEN_BatteryLife`) |
| A battery temperature the pelvis board cannot measure (999) is taken as no battery, and locks motion out (lockout bit 1) | Experiment (`smoke/handling.py`) |
| Charger registers as a BQ24725A reports them: option word (bit 4: adapter present), charge current and voltage, input current, manufacturer id 0x0040, device id 0x000B | The charger's public data sheet. Experiment: the body service reports `EXTERNAL` and battery id 16395. Which chip a robot has: **to confirm on a robot** (`/power`) |
| Temperatures in degrees Celsius; voltages in millivolts; which board's values feed which body-service output | Experiment |
| Touch pads: a pad's count drops when touched | **To confirm on a robot** (`/touch`) |
| Which of the neck board's six touch keys is which pad of the body service | Image: `headTouchMapping` in `jibo-body-service.json`, read at run time. Experiment: each key pressed in turn (`smoke/handling.py`) |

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
| Input devices `as3722-input` (power key) and `synaptics_dsx` (touch, multi-touch slots, `BTN_TOUCH`) | `vhw/init.c` | Robot: `/proc/bus/input/devices`. The panel's coordinate ranges: **to confirm on a robot** |
| Electron 1.4.3 accepts `--use-gl=osmesa` and then loads `libosmesa.so` from its own directory | `gl/build.sh`, `robotemu/overrides.py` | Experiment: Electron's own error message names the path |
| The skill runtime reads the registry address and the skill's page from fixed argument positions | `robotemu/overrides.py` (the wrapper appends its switch) | Experiment |
| The skill runtime is started by the system manager with the executable and arguments in its configuration; skills are started by name through `/skill/launch` | `robotemu/overrides.py` | Image: `jibo-system-manager.json`, the system manager's own web console |
| The skill runtime is started with a debugging port, 9222, which listens inside the robot only and speaks the Chrome DevTools protocol; a script registered there with `Page.addScriptToEvaluateOnLoad` runs before a page's own scripts | `bridge/gl.py` | Image: the runtime's arguments in `jibo-system-manager.json`. The protocol: Chrome's public documentation. Experiment: the bridge's script is in place when the main skill makes its WebGL context |
| The main skill draws through one WebGL context on one canvas, and deletes its shaders once they are linked into a program | `bridge/gl_state.py` | Experiment |
| The skill started in each mode (`@be/be` in `normal`, `oobe-config` in `oobe`, none in the developer modes) | profiles | Image: `/usr/local/etc/jibo-ssm/jibo-ssm-<mode>.json` |
| The main skill waits for the secure-transfer service's `hasBackupData`, which needs the robot's loop from its cloud | `profiles/be.json` | Experiment. Image: `@be/be/index.js`, `jibo-sts/service/SecureTransferService.js` |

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

## Cloud

| Fact | Used by | Source |
|---|---|---|
| `/etc/hosts` is a link into the var partition | `robotemu/cloud.py` | Image: the link itself |
| The robot's keys are in `/var/jibo/credentials.json` with the fields `accessKeyId`, `secretAccessKey`, `region`; first-time setup obtains them for the robot's name | `robotemu/cloud.py` | Image: `oobe-config/behaviors/oobe/cloud-init.js` |
| The cloud names follow from the region: `https://{region}.jibo.io` and `wss://{region}-socket.jibo.io` for the cloud client; the speech hub's name per region | `profiles/phoenix.json` | Image: `@jibo/jibo-server-client/lib/region_config.json`, `jibo-jetstream-service.json`, `jibo-server-service.json` |
| The cloud client trusts only the authorities in `lib/http/phoenix-ca.pem` beside it (six copies); native services use the system bundle | `profiles/phoenix.json` (`cloud.trust`) | Image: `@jibo/jibo-server-client/lib/http/node.js`; `/etc/ssl/cert.pem`. Experiment: with the emulator's authority appended, the robot's services complete their requests |
| Requests are signed with AWS Signature Version 4 | `bridge/cloud.py` | Image: the `aws4` module and the client's signers. The algorithm: Amazon's public documentation and test vectors. Experiment: the gateway reproduces every signature the robot sends |
| The touch library passes a touch on only when further samples follow | `vhw/init.c` | Image: `/etc/ts.conf` (variance and dejitter filters). Experiment: the X server reports the button down only when the finger is reported repeatedly |
| With keys for a cloud that knows it, the main skill leaves its start-up picture and shows "Touch", then the eye | `profiles/be.json` | Experiment |

## Sound

| Fact | Used by | Source |
|---|---|---|
| The audio service captures 8 channels at 16 kHz from `hw:ADC` and plays 2 channels at 48 kHz to `hw:TLV320DAC3100`; channels 0 to 5 are the microphones | `bridge/audio.py` | Robot: `/proc/asound`. Image: `jibo-audio-service.json`. Experiment: sound played to all six microphone channels is recognised |
| The image has `arecord` and `aplay` | `bridge/audio.py` | Image: `/usr/bin` |
| The robot sets the microphone converter's and the amplifier's mixer controls by number at start-up | `kernel/patches/aloop-without-controls.patch` | Image: `/root/InAudioSetup.sh`, `/root/OutAudioSetup.sh`, run by `/etc/init.d/S57alsa-volume`. Experiment: on a stock loopback card control 1 then reads 80000 and the card captures a quarter too fast |
| `AudioService.useMMFx` switches the microphone-array processing on and off; the wake word is recognised either way | `robotemu/overrides.py` | Image: the key in `jibo-audio-service.json`. Experiment: `smoke/p3-body.py` passes with it off; the audio service's busiest thread goes from 64% of an emulated processor to 2% |
| The speech service takes `POST /tts_speak` with `prompt`, `locale`, `voice` and `mode` on port 8089 | `smoke/p3-body.py` | Image: strings in `libJiboTTSService.so`. Experiment |
| A recognised wake word is logged by the audio service as a detection of type `hotphrase` | `smoke/p3-body.py` | Experiment |
