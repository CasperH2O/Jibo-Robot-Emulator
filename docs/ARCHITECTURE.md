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
profile uses a separate disk and a made-up identity; its copy of a clone has been upgraded to
BE/5x1 and talks to the 5x1 cloud, which recognises what is said to it. The clone profile
retains the backup's identity and state by default. There are no cameras, so the virtual
robot cannot see or scan QR codes. Docker packaging is left out for now.

## Hardware boundaries

Each row replaces one piece of hardware at the lowest practical boundary, so the robot's own
service code keeps running unchanged. "Works" means a check in `smoke/` passes with it, named in the row where one check covers it.

| Hardware | Guest sees | Stand-in | Browser side | Status |
|---|---|---|---|---|
| 3 motor boards on 2 serial ports | `/dev/ttyTHS0`, `/dev/ttyTHS1` (links to the machine's serial ports); `/dev/ttyTHS2`, which nothing is wired to | `bridge/boards.py` on the host: motor model with indexing, light ring, a battery that runs down and charges, its charger, the head's touch pads; the boards' supply and boot lines, and their chip's bootloader, which takes a firmware (`bridge/board_bootloader.py`) | Joint angles and light ring; buttons for the head pads; a charge slider, "on its charger" and "battery in the robot" | Works: `smoke/p1-services.py`, `smoke/handling.py` |
| Inertial sensor (SPI) | `/dev/spidev1.0` | `kernel/stubs/vhw-board.c` models the chip's registers; the bridge sets what it measures and how fast it turns from the body's pose and from where the whole robot is (`bridge/imu.py`), through the guest agent | Sliders to tip and turn the whole robot; buttons to lift and drop it | Works: the body service reports the turning, the tipping (with its lockout) and the fall (`smoke/handling.py`) |
| Temperatures, fan, backlight, GPIO | The robot's own sysfs paths | `kernel/stubs/vhw-board.c`: fixed values, remembered settings (the backlight's value is remembered and has no effect); the lines that power the motor boards and select their bootloader are passed to the emulated boards | none | Works: `smoke/p1-services.py` |
| Watchdog | `/dev/watchdog` | The kernel's software watchdog | none | Works: `smoke/p1-services.py` |
| Microphone array | Sound card `ADC` | Loopback card with the real card's name; the bridge plays into its other end all the time with the robot's `aplay`: a faint noise, as a microphone in a room gives, and on it the sound clients send (`bridge/audio.py`) | Hold-to-talk | Works: the robot recognises its wake word in sound sent this way (`smoke/p3-body.py`) |
| Speaker | Sound card `TLV320DAC3100` | The same, reversed, with the robot's `arecord` | Played when the robot pauses | Works: the robot's voice is intelligible (`smoke/p3-body.py`) |
| Screen | The generic mode-setting interface, 1280×720 | `kernel/stubs/vhw-display.c`, which says where in guest memory the picture is (its file `scanout`, all zero while there is no picture and again once the controller is switched off); the host reads the picture from there (`bridge/screen.py`). Vertical blanking is a timer, 60 times a second, that runs only while something waits for it: a program that waits for it is held until the next tick | The real picture | Works: `smoke/p2-screen.py` |
| GPU (OpenGL) | `libosmesa.so` next to the skill runtime | Mesa's software renderer, built by `gl/build.sh`, when no browser is showing the robot | The skill's WebGL calls are carried out in the browser (`web/gl.js`) | Works: the eye at 5 to 10 frames a second in the browser; one frame every few seconds in the robot alone |
| Touch panel, its stylus input, power button | `/dev/input/event1`, `event2`, `event0` through uinput, with a robot's names, identifiers, keys, axes and ranges | Guest agent reports a finger as the panel does: in the portrait panel's own coordinates, about every 9 ms while it moves, not at all while it rests | Clicks and drags on the picture; a button | Works: the robot's own touch driver puts the pointer within a pixel and a half of the finger, and a skill's page is clicked there (`smoke/touch.py`) |
| 2 cameras + GPU image pipeline | Nothing | None: perception runs without cameras | none | Set aside: the image pipeline is robot code that needs the graphics processor |
| Wi-Fi | `wlan0`, a simulated radio of the kernel's with nothing in range, for the robot's own `wpa_supplicant`; the network itself is `eth0` on QEMU's user network | none | none | Works: an early OS, whose system manager needs it, starts its services |
| Bootloader, two root partitions | Direct kernel boot; the eMMC chip's boot areas `/dev/mmcblk0boot0` and `boot1` as virtio disks | The launcher does the bootloader's part at each start (`robotemu/boot.py`): it reads the settings the robot keeps in the second boot area, counts the start as a robot's bootloader does, switches to the other root partition when an OS on trial has passed its limit, saves the settings, and starts from the root partition they name. When the robot restarts itself, the bridge has the launcher start it again | none | Works: the robot's own updater installs on the other root partition and the robot restarts into it (`smoke/p6-update.py`) |
| Cloud | Its usual host names, over TLS | None in this repository. When a profile maps the names to servers of yours, a gateway in the bridge (`bridge/cloud.py`) carries the connections there | none | Works: the robot's services reach a local Phoenix and the main skill shows the eye |

## The pieces we own

| Piece | Where | What it does |
|---|---|---|
| Launcher | `robotemu/`, `scripts/` | Fetches and unpacks an image, builds the disk, starts and stops QEMU and the bridge (a stop waits for the end of the robot's start-up), chooses the root partition as the bootloader would, keeps and restores snapshots of the disk, installs and starts skills through the robot's system manager |
| Kernel | `kernel/` | Upstream 3.10.104 configuration, two stand-in drivers (`stubs/`), eight small patches (`patches/`) |
| Software OpenGL | `gl/` | Builds Mesa's off-screen renderer for the skill runtime |
| Built-in page | `web/` | The robot's screen and body in a browser, served by the bridge. `gl-robot.js` is the script that reports a skill's WebGL calls from inside the robot; `gl.js` carries them out in the page |
| WebGL forwarding | `bridge/gl.py`, `bridge/gl_state.py`, `bridge/ws.py` | Puts the reporting script into the skill's pages, passes the calls to the browsers, and keeps what each context holds so a browser can join at any time |
| QEMU | `qemu/` | QEMU 8.2.2 from its pinned source with the patches in `qemu/patches/` (four at present: counters, the global lock left out where it only made the virtual processors wait, short ways for block lookups and floating point, and a measuring switch that is off by default), built by `qemu/build.sh`; the launcher uses it when it exists |
| Init and guest agent | `vhw/init.c` | Runs before the robot's init: names devices, mounts configuration overrides and added files, creates the input devices, serves a root shell, and carries out the bridge's requests inside the robot |
| Configuration overrides | `robotemu/overrides.py` | The few settings an emulator must change and the files it must add, computed from the emulator's disk at each start |
| Bridge | `bridge/` | On the host: the robot's restart when it asks for one, emulated motor boards, the inertial sensor's reading, sound, screen, touch, the browser's API, command execution in the guest, and the gateway to the profile's cloud. One log for all of it (`bridge/log.py`: a time stamp on each line, on standard output, which the launcher writes to `bridge.log`); a failure that keeps coming back is logged the first time and then once every ten minutes, with a count |
| Cloud settings | `robotemu/cloud.py` | From the profile's `cloud` section: the gateway's certificate authority, the robot's trust files with it appended, the hosts file and keys for the robot's own state |
| Checks | `smoke/` | Scripted checks of a running robot, and those that need none (`smoke/without-robot.py`) |

### Time scale

The emulated processors are several times slower than the robot's, and this machine type has
at most four. The robot's software has work that must keep up with real time, so our kernel can
let the robot's clock run slower than ours (`vhw.timescale=N`, `kernel/patches/timescale.patch`).
N is 1, 2, 4, 8 or 16: the scheduler's clock counts whole nanoseconds per tick of the
machine's counter, sixteen at time scale 1, and only those values divide them. The kernel
refuses any other value with a message and then does not scale time; the launcher refuses
one in a profile or in `ROBOTEMU_TIMESCALE` before it starts anything.
The bridge keeps the emulated hardware on the same slowed clock. The default is 4; the
Phoenix profile uses 2. Real time, 1, is reached with our own build of QEMU and with the audio
service's speech enhancement off (`"audio": {"speech_enhancement": false}` in the profile; see
[DEVIATIONS.md](DEVIATIONS.md)) on a fast host that has nothing else to do, and is not held
there. At real time the robot's processors are about 70% idle at rest
with our QEMU, and a fifth idle with the distribution's. [PERFORMANCE.md](PERFORMANCE.md) says why.

### Guest agent protocol

Lines over a virtio serial port (`agent.sock` on the host side), spoken by `vhw/init.c` and
`bridge/__main__.py`.

| Direction | Line | Meaning |
|---|---|---|
| to the robot | `hello` | The first line the bridge sends after every connect. The agent ends every command and connection an earlier host left, lifts the finger and lets go of the power key. No answer |
| to the robot | `accel X Y Z` | What the inertial sensor measures, in milli-g |
| to the robot | `gyro X Y Z` | And in milli-degrees per second |
| to the robot | `run ID COMMAND` | Run a shell command as root, in a process group of its own |
| to the robot | `pipe ID COMMAND` | The same, with an input the host can write to |
| to the robot | `feed ID HEX` | Input for command ID, hex-encoded: at most 2048 bytes a line (the bridge sends 1920) |
| to the robot | `shut ID` | End of input for command ID |
| to the robot | `tcp ID PORT` | Connect to a TCP port on the robot itself (127.0.0.1). From then on the connection is "command" ID: `feed` sends to it, `out` is what it answers, `shut` closes it |
| to the robot | `kill ID` | End command ID now, with its whole process group; the answer is `end ID 137`. The bridge sends it when a command or a `/put` is not done in time |
| to the robot | `touch X Y` | A finger touches the screen at this point, or moves there; the agent has it travel there in the panel's reports |
| to the robot | `release` | The finger lifts, once it has arrived |
| to the robot | `power 1` / `power 0` | The power key goes down / up |
| from the robot | `out ID HEX` | Output of command ID, hex-encoded |
| from the robot | `end ID STATUS` | Command ID finished with this exit status. 126: it could not be started (no free place among the agent's 16, or the connection was refused). 125 where it would be 0: some of its input was dropped, because the command was too slow to take it. 137: it was ended by `kill` |
| from the robot | `gpio LINE=LEVEL/CHANGES ...` | The main board's GPIO lines that are high or were ever driven, with how often each has changed: sent once the host has spoken, and at every change. Lines 81, 82 and 140 select the motor boards' bootloader and power them |

The agent keeps its port open for as long as the robot runs, and writes to the robot's console
only when something changes: `agent: serving on ...` once, `agent: the host is connected` and
`agent: the host has gone`. When the host goes, every command and connection it started ends,
with its whole process group, and the finger and the power key are let go.

### Virtual hardware API

The bridge's HTTP interface on `127.0.0.1:8290` is the one interface between the virtual
robot's hardware and the outside: the built-in page uses nothing else, and another client
(a richer 3D body, a test) can use the same requests. It is plain HTTP with polling; nothing
needs a library.

Who may use it: the bridge listens on this machine only, but every page open in a browser
here can send it requests, so it looks at where a request comes from (`who_asks` in
`bridge/__main__.py`). A browser says so with an `Origin` header, or, for a request without
one, by marking it `Sec-Fetch-Site: cross-site`.

- Tools without a browser and the built-in page may use everything. The four requests that
  act inside the robot (`/exec`, `/put`, `/gl/eval`, `/override`, all POST) also need the
  header `X-Robot-Emulator-Token` with the contents of `bridge.token` in the run directory: a file
  only this machine's user can read (mode 0600), new at every start of the bridge. Without
  it they get 403. A program can claim any origin, and one inside the robot reaches this
  port too; the token is what it lacks.
- A page served from another port on this machine (a simulator, say) may use everything
  except those four, and gets the headers that let it read the answers.
- The skill's page in the robot, which reaches the bridge at the host's address as the robot
  sees it, may use `/gl/robot` and nothing else; nobody else may use `/gl/robot`.
- Everything else gets 403: a page from anywhere else, a request without an `Origin` that the
  browser marks cross-site (unless it is a link being followed, or comes from a page served
  from this machine), and a request for a name that merely resolves to this machine.

| Request | Answer |
|---|---|
| `GET /` | The built-in page (`web/index.html`): screen, light ring, joint angles, touch, power button, sound. `GET /?view=screen` is the same page with nothing but the screen, filling the window, for a client that shows the robot its own way and puts the screen in a frame (`&sound=1` also asks it to play the robot's voice) |
| `GET /gl.js`, `GET /gl-robot.js` | The built-in page's script that carries out a skill's WebGL calls, and the script the bridge puts into the skill's pages (other files of `web/` are served the same way) |
| `GET /state` | JSON: `run` (the run directory the bridge was started with: which robot it is the body of), `cloud` (the gateway's routes and counters, `streams` being the robot's speech-hub and notification connections; or null), `gl` (where the skill's WebGL is drawn: browsers connected, pages with the script, batches passed), `joints` (neck, torso, pelvis angles in radians, as the robot's body service reports them), `boards` (per board: `address`, position in `turns`, `velocity`, `mode`, `flags`, `indexed`, `command`, `streaming`, `led` as red, green, blue from 0 to 1, packet counts, `powered`, `bootloader` (it is in its chip's bootloader), `firmware` (how often it was given one, and the bytes written to its flash); the pelvis board also `battery`: `docked`, `level` from 0 to 1, `present`, `volts`; the neck board also `keys`, its six touch keys), `ports` (per board serial port: frames `dropped` for a bad checksum or no frame at all, and `unknown` packets, for no board that would take them), `pads` (the six head pads, touched or not), `base` (where the whole robot is: `roll`, `pitch`, `yaw` in degrees, and the `push` on it in g), `screen` size, `agent` (the guest agent is connected), `timescale` |
| `GET /screen.png` | The robot's screen now, 1280 × 720; 404 while nothing is displayed |
| `GET /screen` | JSON: its size, the share of it that is lit, a checksum that changes when the picture does |
| `GET /screen/pixel?x=&y=` | JSON: the colour of one point |
| `GET /screen/rate?seconds=N` | JSON: how often the picture changes, measured over N seconds (10 when left out; more than 0, at most 120) |
| `POST /touch?x=&y=` | A finger touches the screen at that pixel (of 1280 × 720), or moves there from where it was, in the time since it was last told where to be (at most a tenth of a second). A finger that is not lifted is let go 30 s of the robot's time after its last `/touch` |
| `POST /release` | The finger lifts, once it has arrived |
| `POST /power?down=1` | The power key goes down (1) or up (0). A key held down is let go after 30 s of the robot's time, as the finger is |
| `POST /pad?index=N&down=1` | One of the six touch pads on the head (0 to 5, the body service's numbering) is touched (1) or let go (0) |
| `POST /tilt?roll=&pitch=&yaw=&seconds=` | The whole robot is tipped or turned: the angles of its base in degrees (roll about the axis pointing forward, pitch about the one pointing left, yaw about the one pointing up; those left out stay as they are), reached at a steady pace over `seconds` of the robot's time (0.5 when left out) |
| `POST /push?x=&y=&z=&seconds=` | The whole robot is accelerated, in g along the world's axes (z is up; -1 is free fall), for `seconds` of the robot's time (0.2 when left out) |
| `POST /battery?docked=&level=&present=` | The robot is put on its charger (1) or taken off (0); the battery is `level` full (0 to 1); the battery is in the robot (1) or taken out (0). Off the charger the level runs down, and at an empty battery the robot switches itself off |
| `GET /speaker?from=N` | What the robot's speaker played from byte position N on: 48 kHz, 2 channels, 16-bit little-endian, at most 1 MiB per answer; the last two minutes are kept. The header `X-Position` gives the position of the first byte returned; ask next for that plus the length. `from=-1` starts at "now" |
| `POST /mic` | The body (at most 8 MiB) is sound for the robot's microphones: 16 kHz, 1 channel, 16-bit little-endian. It is played to all six microphones, on their noise, about 0.2 s of the robot's time after it arrives. JSON `queued_seconds`: all the sound now waiting for the microphones. When more than 120 s would be waiting, 429, and nothing is taken |
| `GET /gl` (WebSocket) | For a page showing the robot: first a batch that rebuilds what the skill's WebGL contexts hold, then every batch of calls as the skill makes them. The format is described in `bridge/gl_state.py`. Text messages `{"robot": true}` or `false` say whether a skill's page is connected |
| `GET /gl/robot` (WebSocket) | For the script in the skill's page: it sends the batches. Text messages `{"remote": true}` or `false` tell it whether a browser is drawing |
| `POST /gl/eval?timeout=S` | For tooling: evaluates the body (at most 4 MiB) as JavaScript in the skill's page; the debugging protocol's reply as JSON. S is 60 when left out |
| `POST /exec?timeout=S` | For tooling: runs the body, one line of at most 3,500 bytes, as a shell command in the guest as root; JSON `status` and `output`, and `"truncated": true` when the output was longer than 16 MiB and the rest was left out. S is 120 when left out, at most 3600; a command that is not done by then is ended in the guest (with everything it started) and the answer is 504 |
| `POST /put?path=P&timeout=S` | For tooling: the body (at most 512 MiB) becomes the file P in the guest (an absolute path without quotes), written as root. The guest counts what it wrote: JSON `{"status": 0, "bytes": N}` only when all of it arrived; otherwise 500 with `error`, `status` and `bytes`, or 504 when it was not done in S seconds (120 when left out) |
| `POST /override?board=B&packet=NAME&FIELD=V` | For tooling, a diagnostic: forces fields of one kind of report of board B (`neck`, `torso`, `pelvis`) to the values given; the names are those of `bridge/packets.py`. Without fields it clears that packet's overrides. A value its field cannot hold is a 400 |

The other requests take a body of at most 64 KiB and at most 100 headers. A request that is
refused gets JSON `{"error": ...}` (except a 403 for a caller who may not ask at all, which
has no body), with one of these statuses:

| Status | When |
|---|---|
| 400 | A parameter is missing or not what it should be; for `/exec`, a command of more than one line or 3,500 bytes |
| 403 | The caller may not make this request, or the token is missing or wrong |
| 404 | No such request, or not with this method; or nothing to answer it with (no picture, WebGL not forwarded) |
| 413 | The body is larger than the request takes |
| 429 | The microphones have more sound waiting than they take |
| 500 | The bridge or the guest failed to do it; the JSON says why |
| 503 | The guest agent is not connected; for `/gl/eval`, no skill page to evaluate in |
| 504 | The guest did not finish `/exec` or `/put` in time, or the skill's page did not answer `/gl/eval` in time |

Sound follows the robot's clock. With the time scale at 2, a sentence the robot speaks for
two seconds arrives over four; the built-in page collects it until the robot pauses, or for
15 seconds of sound at most, and then plays it at normal speed. Sound sent to the microphones is taken in at the robot's pace
as well, so a client sends a whole utterance and the bridge feeds it. The microphones are
never silent: a robot that hears exact silence sends its speech hub next to nothing, since
silence compresses to almost nothing, and the end of a sentence then stays in the robot
waiting for sound to follow it.

## Disk

A raw image of the size of the robot's eMMC chip (15,388,672 KiB) with a robot's GPT partition
table, sector for sector: the first partition starts at sector 34 and the last ends where the
table's copy begins. It is attached as a virtio disk that our kernel names `mmcblk0` like the
robot's eMMC.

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

## Run directory

Each virtual robot has its directory `data/robots/<profile>/`, readable by its owner only, and in
it `run/`, where the launcher and the bridge keep what belongs to one start. The guest's memory
is the file `/dev/shm/robot-emu-<name>.ram`, also its owner's only, which the bridge removes
when the robot has switched itself off.

| File | What it is |
|---|---|
| `console.log`, `shell.log` | What the robot writes on its console and on the root shell's port |
| `qemu.log`, `bridge.log` | What QEMU and the bridge say |
| `*.log.previous` | The same logs of the start before: each log begins anew at a start (`bridge.log` at a start of the bridge), and one earlier is kept. The motor boards' serial ports are not logged |
| `launch.json` | What was started: QEMU's command line, its process id, when, and the time scale. Whether a robot runs is read from it, and only a process with that very command line counts |
| `lock` | Held while a command starts the robot or changes its disk, so that two cannot do so at once |
| `bridge.token` | The token for the requests that act inside the robot (mode 0600, new at every start of the bridge) |
| `*.sock` | QEMU's serial ports, its guest agent port and its two control sockets |
| `initramfs.cpio`, `cloud.json` | This start's initramfs (with its configuration overrides and seeded files) and the gateway's settings |
| `p0-boot.json`, `realtime.json`, ... | The numbers of the checks in `smoke/` that write them |

Only one virtual robot runs at a time: the bridge's port and the robot's forwarded ports are
fixed. A start refuses while another profile's robot runs. The commands of `scripts/emu` and
the tools in `tools/` that talk to a robot refuse unless the profile named is the one running,
and those that go through the bridge also unless its own bridge is the one that answers (the
bridge's `/state` names its run directory).
