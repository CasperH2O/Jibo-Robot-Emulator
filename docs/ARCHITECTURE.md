# Architecture

Current architecture.

```mermaid
flowchart LR
  subgraph browser["Browser"]
    page["Built-in page: screen, joints, LEDs, controls and audio"]
    body3d["Optional jibo-web-sim: 3D body, screen and face touch"]
    gl["Draws skill WebGL graphics"]
  end

  subgraph host["Host (Linux / WSL)"]
    subgraph bridge["Python vhw bridge"]
      boards["Three motor-board emulators, battery and head pads"]
      imu["Inertial sensor model"]
      audio["Audio bridge"]
      scr["Screen, touch and WebGL forwarding"]
      gateway["Optional cloud gateway"]
    end
    launcher["Launcher: QEMU lifecycle, A/B boot, disks, snapshots and skills"]
    subgraph guest["QEMU vexpress-a15 (Cortex-A15), default 4 vCPU / 2 GB"]
      kernel["Linux 3.10.104 (ours) + stand-in drivers"]
      vhw["Initramfs: devices, overrides, input and guest agent"]
      parts["Jibo disk: p1…p6 + two emulated eMMC boot areas"]
      os["init → system manager → services → skill runtime"]
      kernel --> vhw --> parts --> os
    end
    launcher --> guest
    bridge <-->|"serial ports, virtio, shared memory, network forwards"| guest
  end

  cloud["Cloud outside this repository: Phoenix, 5x1, or none"]

  browser <-->|"HTTP / WebSocket virtual hardware API"| bridge
  guest -.->|"network, optionally via gateway"| cloud
```

The same picture as text:

```
 Browser
 ┌──────────────────────────────────────────────────────────────┐
 │ Built-in page                     Optional: jibo-web-sim     │
 │ • Screen, joint angles, LEDs      • 3D body and LED ring     │
 │ • Touch, head pads, power         • Screen on face; touch    │
 │ • Microphone and speaker                                     │
 │ Browser draws skill WebGL graphics when connected.           │
 └─────────────────────────────┬────────────────────────────────┘
                               │ HTTP / WebSocket virtual hardware API
                               │ localhost:8290
 Host (Linux / WSL)            ▼
 ┌──────────────────────────────────────────────────────────────┐
 │ Python vhw bridge                                            │
 │ • Three motor boards, LEDs, head pads, battery and charger   │
 │ • Inertial sensor model; microphone and speaker              │
 │ • Screen, touch, power and WebGL forwarding                  │
 │ • Optional cloud gateway                                    │
 │                                                              │
 │ Launcher: QEMU lifecycle, A/B boot selection, disks,         │
 │           snapshots and skill installation                   │
 │             │ serial ports · virtio · shared memory          │
 │             │ network forwarding                             │
 │             ▼                                                │
 │ ┌──────────────────────────────────────────────────────────┐ │
 │ │ QEMU vexpress-a15 / Cortex-A15; default 4 vCPU, 2 GB     │ │
 │ │ Linux 3.10.104 + virtual hardware drivers                │ │
 │ │ Initramfs: devices, overrides, input and guest agent     │ │
 │ │                                                          │ │
 │ │ Jibo disk: p1/p2 root A/B, p3 recovery, p4 services,    │ │
 │ │            p5 robot state, p6 skills and user data       │ │
 │ │            + two emulated eMMC boot areas                │ │
 │ │ init → system manager → services → skill runtime         │ │
 │ │ Software OpenGL; WebGL forwarded to connected browsers   │ │
 │ └───────────────────────────┬──────────────────────────────┘ │
 └─────────────────────────────┼────────────────────────────────┘
                               │ Network, optionally via gateway
                               ▼
 Cloud outside this repository: Phoenix, 5x1, or none.
```

The Phoenix profile can route cloud connections through the bridge's TLS gateway. The BE
profile uses a separate disk and a made-up identity; a clone has been upgraded to BE/5x1,
but 5x1 speech recognition remains unresolved. The clone profile retains the backup's
identity and state by default. There are no cameras, so the virtual robot cannot see or
scan QR codes. Docker packaging is planned.

## Hardware boundaries

Each row replaces one piece of hardware at the lowest practical boundary, so the robot's own
service code keeps running unchanged. "Works" means the phase's gate check passes with it.

| Hardware | Guest sees | Stand-in | Browser side | Status |
|---|---|---|---|---|
| 3 motor boards on 2 serial ports | `/dev/ttyTHS0`, `/dev/ttyTHS1` (links to the machine's serial ports); `/dev/ttyTHS2`, which nothing is wired to | `bridge/boards.py` on the host: motor model with indexing, light ring, a battery that runs down and charges, its charger, the head's touch pads; the boards' supply and boot lines, and their chip's bootloader, which takes a firmware (`bridge/board_bootloader.py`) | Joint angles and light ring; buttons for the head pads; a charge slider, "on its charger" and "battery in the robot" | Works: `smoke/p1-services.py`, `smoke/handling.py` |
| Inertial sensor (SPI) | `/dev/spidev1.0` | `kernel/stubs/vhw-board.c` models the chip's registers; the bridge sets what it measures and how fast it turns from the body's pose and from where the whole robot is (`bridge/imu.py`), through the guest agent | Sliders to tip and turn the whole robot; buttons to lift and drop it | Works: the body service reports the turning, the tipping (with its lockout) and the fall (`smoke/handling.py`) |
| Temperatures, fan, backlight, GPIO | The robot's own sysfs paths | `kernel/stubs/vhw-board.c`: fixed values, remembered settings; the lines that power the motor boards and select their bootloader are passed to the emulated boards | Backlight sets screen brightness | Works (P1) |
| Watchdog | `/dev/watchdog` | The kernel's software watchdog | none | Works (P1) |
| Microphone array | Sound card `ADC` | Loopback card with the real card's name; the bridge plays into its other end all the time with the robot's `aplay`: a faint noise, as a microphone in a room gives, and on it the sound clients send (`bridge/audio.py`) | Hold-to-talk | Works (P3): the robot recognises its wake word in sound sent this way |
| Speaker | Sound card `TLV320DAC3100` | The same, reversed, with the robot's `arecord` | Played when the robot pauses | Works (P3): the robot's voice is intelligible |
| Screen | The generic mode-setting interface, 1280×720 | `kernel/stubs/vhw-display.c`; the host reads the picture from guest memory (`bridge/screen.py`) | The real picture | Works (P2) |
| GPU (OpenGL) | `libosmesa.so` next to the skill runtime | Mesa's software renderer, built by `gl/build.sh`, when no browser is showing the robot | The skill's WebGL calls are carried out in the browser (`web/gl.js`) | Works: the eye at 5 to 10 frames a second in the browser; one frame every few seconds in the robot alone |
| Touch panel, its stylus input, power button | `/dev/input/event1`, `event2`, `event0` through uinput, with a robot's names, identifiers, keys, axes and ranges | Guest agent reports a finger as the panel does: in the portrait panel's own coordinates, about every 9 ms while it moves, not at all while it rests | Clicks and drags on the picture; a button | Works: the robot's own touch driver puts the pointer within a pixel and a half of the finger, and a skill's page is clicked there (`smoke/touch.py`) |
| 2 cameras + GPU image pipeline | Nothing | None: perception runs without cameras | none | Set aside: the image pipeline is robot code that needs the graphics processor |
| Wi-Fi | `wlan0`, a simulated radio of the kernel's with nothing in range, for the robot's own `wpa_supplicant`; the network itself is `eth0` on QEMU's user network | none | none | Works: an early OS, whose system manager needs it, starts its services |
| Bootloader, two root partitions | Direct kernel boot; the eMMC chip's boot areas `/dev/mmcblk0boot0` and `boot1` as virtio disks | The launcher does the bootloader's part at each start (`robotemu/boot.py`): it reads the settings the robot keeps in the second boot area, counts the start as a robot's bootloader does, switches to the other root partition when an OS on trial has passed its limit, saves the settings, and starts from the root partition they name. When the robot restarts itself, the bridge has the launcher start it again | none | Works (P6): the robot's own updater installs on the other root partition and the robot restarts into it (`smoke/p6-update.py`) |
| Cloud | Its usual host names, over TLS | None in this repository. When a profile maps the names to servers of yours, a gateway in the bridge (`bridge/cloud.py`) carries the connections there | none | Works: the robot's services reach a local Phoenix and the main skill shows the eye |

## The pieces we own

| Piece | Where | What it does |
|---|---|---|
| Launcher | `robotemu/`, `scripts/` | Fetches and unpacks an image, builds the disk, starts and stops QEMU and the bridge (a stop waits for the end of the robot's start-up), chooses the root partition as the bootloader would, keeps and restores snapshots of the disk, installs and starts skills through the robot's system manager |
| Kernel | `kernel/` | Upstream 3.10.104 configuration, two stand-in drivers (`stubs/`), eight small patches (`patches/`) |
| Software OpenGL | `gl/` | Builds Mesa's off-screen renderer for the skill runtime |
| Built-in page | `web/` | The robot's screen and body in a browser, served by the bridge. `gl-robot.js` is the script that reports a skill's WebGL calls from inside the robot; `gl.js` carries them out in the page |
| WebGL forwarding | `bridge/gl.py`, `bridge/gl_state.py`, `bridge/ws.py` | Puts the reporting script into the skill's pages, passes the calls to the browsers, and keeps what each context holds so a browser can join at any time |
| QEMU | `qemu/` | QEMU 8.2.2 from its pinned source with one patch (counters, and the global lock left out where it only made the virtual processors wait), built by `qemu/build.sh`; the launcher uses it when it exists |
| Init and guest agent | `vhw/init.c` | Runs before the robot's init: names devices, mounts configuration overrides and added files, creates the input devices, serves a root shell, and carries out the bridge's requests inside the robot |
| Configuration overrides | `robotemu/overrides.py` | The few settings an emulator must change and the files it must add, computed from the emulator's disk at each start |
| Bridge | `bridge/` | On the host: the robot's restart when it asks for one, emulated motor boards, the inertial sensor's reading, sound, screen, touch, the browser's API, command execution in the guest, and the gateway to the profile's cloud |
| Cloud settings | `robotemu/cloud.py` | From the profile's `cloud` section: the gateway's certificate authority, the robot's trust files with it appended, the hosts file and keys for the robot's own state |
| Gate checks | `smoke/` | One scripted check per phase |

### Time scale

The emulated processors are several times slower than the robot's, and this machine type has
at most four. The robot's software has work that must keep up with real time, so our kernel can
let the robot's clock run slower than ours (`vhw.timescale=N`, `kernel/patches/timescale.patch`).
The bridge keeps the emulated hardware on the same slowed clock. The default is 4; the
Phoenix profile uses 1, real time, which works with our own build of QEMU and with the audio
service's speech enhancement off (`"audio": {"speech_enhancement": false}` in the profile; see
[DEVIATIONS.md](DEVIATIONS.md)). At real time the robot's processors are about 70% idle at rest
with our QEMU, and a fifth idle with the distribution's. [PERFORMANCE.md](PERFORMANCE.md) says why.

### Guest agent protocol

Lines over a virtio serial port (`agent.sock` on the host side), spoken by `vhw/init.c` and
`bridge/__main__.py`.

| Direction | Line | Meaning |
|---|---|---|
| to the robot | `accel X Y Z` | What the inertial sensor measures, in milli-g |
| to the robot | `gyro X Y Z` | And in milli-degrees per second |
| to the robot | `run ID COMMAND` | Run a shell command as root |
| to the robot | `pipe ID COMMAND` | The same, with an input the host can write to |
| to the robot | `feed ID HEX` | Input for command ID, hex-encoded |
| to the robot | `shut ID` | End of input for command ID |
| to the robot | `touch X Y` | A finger touches the screen at this point, or moves there; the agent has it travel there in the panel's reports |
| to the robot | `release` | The finger lifts, once it has arrived |
| to the robot | `power 1` / `power 0` | The power key goes down / up |
| from the robot | `out ID HEX` | Output of command ID, hex-encoded |
| from the robot | `end ID STATUS` | Command ID finished with this exit status |
| from the robot | `gpio LINE=LEVEL/CHANGES ...` | The main board's GPIO lines that are high or were ever driven, with how often each has changed: sent once the host has spoken, and at every change. Lines 81, 82 and 140 select the motor boards' bootloader and power them |

### Virtual hardware API

The bridge's HTTP interface on `127.0.0.1:8290` is the one interface between the virtual
robot's hardware and the outside: the built-in page uses nothing else, and another client
(a richer 3D body, a test) can use the same requests. It is plain HTTP with polling; nothing
needs a library.

Who may use it: the bridge listens on this machine only, but every page open in a browser
here can send it requests, so it looks at where a request comes from (`who_asks` in
`bridge/__main__.py`). Tools without a browser and the built-in page may use everything. A
page served from another port on this machine (a simulator, say) may use everything except
the four requests that act inside the robot (`/exec`, `/put`, `/gl/eval`, `/override`), and gets the
headers that let it read the answers. A page from anywhere else, or a request for a name
that merely resolves to this machine, gets 403.

| Request | Answer |
|---|---|
| `GET /` | The built-in page (`web/index.html`): screen, light ring, joint angles, touch, power button, sound. `GET /?view=screen` is the same page with nothing but the screen, filling the window, for a client that shows the robot its own way and puts the screen in a frame (`&sound=1` also asks it to play the robot's voice) |
| `GET /state` | JSON: `cloud` (the gateway's routes and counters, `streams` being the robot's speech-hub and notification connections; or null), `gl` (where the skill's WebGL is drawn: browsers connected, pages with the script, batches passed), `joints` (neck, torso, pelvis angles in radians, as the robot's body service reports them), `boards` (per board: position in turns, velocity, mode, flags, `led` as red, green, blue from 0 to 1, packet counts, `powered`, `bootloader` (it is in its chip's bootloader), `firmware` (how often it was given one, and the bytes written to its flash); the pelvis board also `battery`: `docked`, `level` from 0 to 1, `present`, `volts`), `pads` (the six head pads, touched or not), `base` (where the whole robot is: `roll`, `pitch`, `yaw` in degrees, and the `push` on it in g), `screen` size, `agent`, `timescale` |
| `GET /screen.png` | The robot's screen now, 1280 × 720 |
| `GET /screen` | JSON: its size, the share of it that is lit, a checksum that changes when the picture does |
| `GET /screen/pixel?x=&y=` | JSON: the colour of one point |
| `GET /screen/rate?seconds=N` | JSON: how often the picture changes, measured over N seconds |
| `POST /touch?x=&y=` | A finger touches the screen at that pixel (of 1280 × 720), or moves there from where it was, in the time since it was last told where to be (at most a tenth of a second) |
| `POST /release` | The finger lifts, once it has arrived |
| `POST /power?down=1` | The power key goes down (1) or up (0) |
| `POST /pad?index=N&down=1` | One of the six touch pads on the head (0 to 5, the body service's numbering) is touched (1) or let go (0) |
| `POST /tilt?roll=&pitch=&yaw=&seconds=` | The whole robot is tipped or turned: the angles of its base in degrees (roll about the axis pointing forward, pitch about the one pointing left, yaw about the one pointing up; those left out stay as they are), reached at a steady pace over `seconds` of the robot's time (0.5 when left out) |
| `POST /push?x=&y=&z=&seconds=` | The whole robot is accelerated, in g along the world's axes (z is up; -1 is free fall), for `seconds` of the robot's time (0.2 when left out) |
| `POST /battery?docked=&level=&present=` | The robot is put on its charger (1) or taken off (0); the battery is `level` full (0 to 1); the battery is in the robot (1) or taken out (0). Off the charger the level runs down, and at an empty battery the robot switches itself off |
| `GET /speaker?from=N` | What the robot's speaker played from byte position N on: 48 kHz, 2 channels, 16-bit little-endian. The header `X-Position` gives the position of the first byte returned; ask next for that plus the length. `from=-1` starts at "now" |
| `POST /mic` | The body is sound for the robot's microphones: 16 kHz, 1 channel, 16-bit little-endian. It is played to all six microphones, on their noise, about 0.2 s of the robot's time after it arrives |
| `GET /gl` (WebSocket) | For a page showing the robot: first a batch that rebuilds what the skill's WebGL contexts hold, then every batch of calls as the skill makes them. The format is described in `bridge/gl_state.py` |
| `GET /gl/robot` (WebSocket) | For the script in the skill's page: it sends the batches |
| `POST /gl/eval` | For tooling: evaluates the body as JavaScript in the skill's page; the debugging protocol's reply as JSON |
| `POST /exec?timeout=S` | For tooling: runs the body as a shell command in the guest as root; JSON `status` and `output` |
| `POST /put?path=P` | For tooling: the body becomes the file P in the guest (an absolute path), written as root |

Sound follows the robot's clock. With the time scale at 2, a sentence the robot speaks for
two seconds arrives over four; the built-in page collects it until the robot pauses and
then plays it at normal speed. Sound sent to the microphones is taken in at the robot's pace
as well, so a client sends a whole utterance and the bridge feeds it. The microphones are
never silent: a robot that hears exact silence sends its speech hub next to nothing, since
silence compresses to almost nothing, and the end of a sentence then stays in the robot
waiting for sound to follow it.

## Disk

A raw image of the size of the robot's eMMC chip (15,388,672 KiB) with a robot's GPT partition
table, sector for sector: the first partition starts at sector 34 and the last ends where the
table's copy begins. It is attached as a virtio disk that our kernel names `mmcblk0` like the
robot's eMMC. (A disk built before 2026-11-27 has its partitions from 1 MiB on a 16 GiB disk and
keeps working; `scripts/build-disk <profile> --force` makes a new one.)

| Partition | Name | Mount | Notes |
|---|---|---|---|
| p1 | rootfsA | `/` | remounted read-only by the robot's own init |
| p2 | rootfsB | none | the other update slot |
| p3 | recovery | none | unused |
| p4 | services | `/usr/local` | read-only |
| p5 | var | `/var` | per-robot state |
| p6 | skills | `/opt` | skills, photos, home directories |

Beside it, two files of 4 MiB each are the eMMC chip's boot areas (`boot0.img`, `boot1.img`,
`mmcblk0boot0` and `mmcblk0boot1` in the robot). The robot keeps its bootloader's settings in the
last 8 KiB of the second. A snapshot holds all three.
