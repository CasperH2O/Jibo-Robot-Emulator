# The checks

The scripts in `smoke/` check the emulator. Each says at its top what it checks and what it needs,
prints PASS and FAIL lines, and ends with GO or NO-GO.

## Without a robot

```sh
smoke/without-robot.py
```

This needs only a checkout, with `git`, `bash` and `openssl` (and `node` for the page's scripts,
which it otherwise skips and says so, and Chrome or Chromium for what the page shows, likewise).
It runs `cloud-gateway.py`, `gl-state.py`, `page-layers.py` (what the built-in page shows of the
robot's screen and the skill's 3D graphics), `strip-identity.py` (a made-up identity leaves nothing
of the old one; needs e2fsprogs), `bootloader.py`,
`board-flash.py` (the emulated motor boards take a firmware as the robot's updater gives them
one), `disk-copy.py` (the copy that snapshots are made with) and `scripts/publication-check`.

## With a robot

These take the name of a profile, for example `smoke/p3-body.py phoenix`.

| Check | What it checks | The robot | What it changes |
|---|---|---|---|
| `p0-boot.py` | The robot's own init brings up its registry and system manager, then every service | Stopped: it starts it | Shuts the robot down again, also when it fails or is interrupted |
| `p1-services.py` | Every service runs, and the real motion stack moves the emulated body | Stopped: it starts it; or running, with `--running` | Leaves it running, its light ring as it found it |
| `p2-screen.py` | The skill runtime draws on the virtual screen, WebGL included | Stopped: it starts it in mode `normal`, drawing by itself; or running, with `--running` | Leaves it running in mode `normal`; the disk's own mode is back in place for the next start |
| `p2-forwarding.py` | A browser can draw the skill's WebGL | Running in mode `normal`, with the bridge forwarding WebGL | Nothing |
| `p3-body.py` | The robot's voice reaches the bridge, and it hears its wake word | Running, in a developer mode | Nothing |
| `realtime.py` | It speaks, moves and listens at once without falling behind | Running; at time scale 1 for real time | The first run records the wake word in the robot's voice, in `data/sounds/hey-jibo.raw`. In mode `normal`, registered with a cloud, `--first-contact` starts the main skill's first contact, which writes to the cloud account |
| `handling.py` | It notices being turned, tipped, dropped, touched and unplugged | Running, every service up | Leaves it upright, on its charger, with a full battery |
| `touch.py` | A finger on the screen is reported as a real panel reports one, and lands where it is put | Running in a developer mode, with the bridge forwarding WebGL | Nothing left behind |
| `skill-install.py` | A skill can be installed, started and removed | Running in a developer mode | Takes its skill off again |
| `p6-update.py` | The robot's own updater installs an OS update and restarts into it | Stopped: it starts it | Keeps the snapshot `before-p6-update`, puts the disk back, and deletes the snapshot only once the disk equals it. A run that was killed leaves it: the next run refuses until it has been restored and forgotten |
| `fp-equal.py` | Our QEMU's short floating-point arithmetic changes no result | Running, on our QEMU build | Nothing |

- A check on a running robot stops when the robot's time scale is not the one its profile, or
  `ROBOTEMU_TIMESCALE`, gives now. `fp-equal.py` counts no time and does not look at it.
- All but `fp-equal.py` explain themselves with `--help`.
- `smoke/common.py` is what the checks share; it is not a check.
