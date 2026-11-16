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
      kernel["Linux 3.10.104 (ours) + stub drivers"]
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
service code keeps running unchanged.

| Hardware | Guest sees | Stub | Browser side |
|---|---|---|---|
| 3 motor boards on 2 serial ports | `/dev/ttyTHS0`, `/dev/ttyTHS1` on QEMU serial ports | Host emulator: motor model, LED ring, head touch pads, battery | Body and LED; head-pad clicks |
| IMU (SPI) | `/dev/spidev1.0` | Kernel stub reporting "upright" | Later: tilt, pick-up |
| Temperatures, fan, backlight | Plain files, through a configuration override | Static values; backlight sets screen brightness | none |
| Microphone array | Sound card `ADC` | Loopback card with the real card's name; guest agent pumps audio to the host | Microphone |
| Speaker | Sound card `TLV320DAC3100` | The same, reversed | Web Audio |
| 2 cameras + GPU image pipeline | A capture library replacing the GPU one | Frame feed carried into the guest | Webcam |
| Screen + GPU | X with a generic driver, 1280×720 | Screen stream | The real framebuffer on the head |
| Touchscreen, power button | `/dev/input/event1`, `event0` through uinput | Guest agent injects events | Clicks on the face; a button |
| Wi-Fi | `eth0` on QEMU's user network | none | none |
| Watchdog, Bluetooth | Software watchdog; ignored | none | none |
| Bootloader, A/B slots | Direct kernel boot | Launcher picks the root partition per boot | none |
| Cloud | Ordinary network; host names per profile | none in this repository | none |

Statuses: every row is **planned** until its phase's gate passes; the table gains a status
column then.

## Disk

A raw image with a GPT partition table, attached as an SD card so the guest names it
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
