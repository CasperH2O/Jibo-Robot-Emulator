# Architecture

Target design.

```mermaid
flowchart LR
  subgraph browser["Browser: the robot's body"]
    body3d["3D body + LED ring"]
    screen["Screen = emulator framebuffer"]
    touch["Touch, head pads, power button"]
    mic["Microphone"]
    spk["Speaker"]
    cam["Webcam"]
  end

  subgraph host["Host (Linux, WSL or a Docker container)"]
    subgraph bridge["vhw bridge"]
      boards["Motor-board emulator"]
      audio["Audio bridge"]
      camfeed["Camera frame feed"]
      scr["Screen + touch bridge"]
      launcher["Launcher: QEMU lifecycle, A/B slot choice"]
    end
    subgraph guest["QEMU vexpress-a15 (Cortex-A15)"]
      kernel["Linux 3.10.104 (ours) + stand-in drivers"]
      vhw["vhw layer: devices, overrides, guest agent"]
      parts["Pristine Jibo partitions p1…p6"]
      os["init → system manager → services → skill runtime"]
      kernel --> vhw --> parts --> os
    end
    bridge <-->|"serial ports, virtio, network forwards"| guest
  end

  cloud["Cloud: not part of this repository (Phoenix, 5x1, or none)"]

  browser <-->|"virtual hardware API"| bridge
  guest -.->|"plain network"| cloud
```

The same picture as text:

```
 Browser (built-in page, or another client)           Host (Linux / WSL / Docker container)
┌─────────────────────────────────┐   ┌──────────────────────────────────────────────────────┐
│ 3D body + LED ring  ◄───────────┼───┤ vhw bridge                                           │
│ screen = emulator framebuffer ◄───────┼───┤  ├ motor-board emulator (3 boards, serial packets)   │
│ touch / head pads / power ──────┼──►│  ├ audio bridge (8-ch mic in, speaker out)           │
│ microphone ─────────────────────┼──►│  ├ camera frame feed                                 │
│ speaker ◄───────────────────────┼───┤  ├ screen + touch bridge                             │
│ webcam ─────────────────────────┼──►│  └ launcher (QEMU lifecycle, A/B slot choice)        │
└─────────────────────────────────┘   │         │ serial ports · virtio · network forwards   │
        one documented                │ ┌───────▼──────────────────────────────────────────┐ │
        "virtual hardware API"        │ │ QEMU vexpress-a15, Cortex-A15                    │ │
                                      │ │ Linux 3.10.104 (ours) + stub drivers             │ │
                                      │ │ vhw layer: devices, a few overrides, guest agent │ │
                                      │ │ ── pristine Jibo partitions p1…p6 ──             │ │
                                      │ │ init → system manager → services → skill runtime │ │
                                      │ └──────────────────────────────────────────────────┘ │
                                      └───────────────────────────┬──────────────────────────┘
                                                                  │ plain network
                                      Cloud: not part of this repository. Phoenix, 5x1, or
                                      none; chosen by the active profile.
```

## Hardware boundaries

Each row replaces one piece of hardware at the lowest practical boundary, so the robot's own
service code keeps running unchanged. "Works" means the phase's gate check passes with it.

| Hardware | Guest sees | Stand-in | Browser side | Status |
|---|---|---|---|---|
| 3 motor boards on 2 serial ports | `/dev/ttyTHS0`, `/dev/ttyTHS1` (links to the machine's serial ports) | `bridge/boards.py` on the host: motor model with indexing, light ring, battery and charger, touch pads | Body and LED; head-pad clicks | Works (P1); browser side P3 |
| Inertial sensor (SPI) | `/dev/spidev1.0` | `kernel/stubs/vhw-board.c` models the chip's registers; the bridge sets its reading from the body's pose (`bridge/imu.py`) through the guest agent | Later: tilt, pick-up | Works (P1): upright and still |
| Temperatures, fan, backlight, GPIO | The robot's own sysfs paths | `kernel/stubs/vhw-board.c`: fixed values, remembered settings | Backlight sets screen brightness | Works (P1) |
| Watchdog | `/dev/watchdog` | The kernel's software watchdog | none | Works (P1) |
| Microphone array | Sound card `ADC` | Loopback card with the real card's name; the guest agent will pump audio to the host | Microphone | Card present (P1); sound P3 |
| Speaker | Sound card `TLV320DAC3100` | The same, reversed | Web Audio | Card present (P1); sound P3 |
| Screen + GPU | The generic mode-setting interface, 1280×720 | `kernel/stubs/vhw-display.c`; the host reads the picture from guest memory | The real picture on the head | P2 |
| Touchscreen, power button | `/dev/input/event1`, `event0` through uinput | Guest agent injects events | Clicks on the face; a button | P2 |
| 2 cameras + GPU image pipeline | A capture library replacing the GPU one | Frame feed carried into the guest | Webcam | P4; until then perception runs without cameras |
| Wi-Fi | `eth0` on QEMU's user network | none | none | Works (P0) |
| Bootloader, A/B slots | Direct kernel boot | Launcher picks the root partition per boot | none | P6 |
| Cloud | Ordinary network; host names per profile | none in this repository | none | P3 |

## The pieces we own

| Piece | Where | What it does |
|---|---|---|
| Launcher | `robotemu/`, `scripts/` | Fetches and unpacks an image, builds the disk, starts and stops QEMU and the bridge |
| Kernel | `kernel/` | Upstream 3.10.104 configuration, two stand-in drivers (`stubs/`), three small patches (`patches/`) |
| Init and guest agent | `vhw/init.c` | Runs before the robot's init: names devices, mounts configuration overrides, serves a root shell, and carries out the bridge's requests inside the robot |
| Configuration overrides | `robotemu/overrides.py` | The few settings an emulator must change, computed from the emulator's disk at each start |
| Bridge | `bridge/` | On the host: emulated motor boards, the inertial sensor's reading, command execution in the guest; later sound, screen, touch and the browser's API |
| Gate checks | `smoke/` | One scripted check per phase |

### Time scale

The emulated processors are several times slower than the robot's, and this machine type has
at most four. The robot's software has work that must keep up with real time, so our kernel can
let the robot's clock run slower than ours (`vhw.timescale=N`, `kernel/patches/timescale.patch`).
The bridge keeps the emulated hardware on the same slowed clock. The default is 4.

### Guest agent protocol

Lines over a virtio serial port (`agent.sock` on the host side), spoken by `vhw/init.c` and
`bridge/__main__.py`.

| Direction | Line | Meaning |
|---|---|---|
| to the robot | `accel X Y Z` | What the inertial sensor measures, in milli-g |
| to the robot | `gyro X Y Z` | And in milli-degrees per second |
| to the robot | `run ID COMMAND` | Run a shell command as root |
| from the robot | `out ID HEX` | Output of command ID, hex-encoded |
| from the robot | `end ID STATUS` | Command ID finished with this exit status |

### Bridge HTTP interface

For tooling, on `127.0.0.1:8290`. The browser's interface (P3) will be documented here too.

| Request | Answer |
|---|---|
| `GET /state` | The emulated boards: position in turns, velocity, mode, flags, LED colour, packet counts |
| `POST /exec?timeout=S` with a command as body | `{"status": exit status, "output": text}` from the guest |

## Disk

A raw image with a GPT partition table, attached as a virtio disk that our kernel names
`mmcblk0` like the robot's eMMC.

| Partition | Name | Mount | Notes |
|---|---|---|---|
| p1 | rootfsA | `/` | remounted read-only by the robot's own init |
| p2 | rootfsB | none | the other update slot |
| p3 | recovery | none | unused |
| p4 | services | `/usr/local` | read-only |
| p5 | var | `/var` | per-robot state |
| p6 | skills | `/opt` | skills, photos, home directories |

## Virtual hardware API

Not designed yet (P3). It will be the single interface between the bridge and any browser
client, documented here.
