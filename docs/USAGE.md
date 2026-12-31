# Using the emulator

The examples use the robot `phoenix`; put the name of your own profile in its place.
`scripts/emu --help` lists every command.

## Start and stop

```sh
scripts/emu phoenix start     # start the robot, and the bridge that serves its page
scripts/emu phoenix status    # running or not
scripts/emu phoenix stop      # a clean shutdown
scripts/emu phoenix kill      # cut the power
```

- All services are up three to four minutes after `start`. The first start of a new disk takes
  longer: the robot checks and grows its filesystems.
- `stop` waits for a robot that is still starting up. `stop --timeout N` gives the shutdown N
  seconds before the power is cut.
- A robot that restarts itself (`reboot`, or its updater) comes back by itself.
- One robot runs at a time. `start` refuses while another one runs, and the other commands
  refuse unless the robot they name is the one running.

## The page

**http://127.0.0.1:8290/** is the robot's body.

- **Screen:** what the robot draws, and below it its light ring. Click or drag to touch it.
- **Body:** the angles of the head, the torso and the base.
- **Sound:** *Turn sound on* lets you hear the robot. Keep *Hold to talk* down while you speak; the
  robot hears you after you let go.
- **Controls:** the power button, the six touch pads on the head, tipping, turning, lifting and
  dropping the robot, its battery and its charger.
- **Status:** whether the bridge, the robot and its motor boards are connected.

Keep the page open while a skill is on the screen: your browser draws the skill's 3D graphics.
Without it the robot draws them itself, one frame every few seconds, and has little time left
for anything else.

## Developer mode and normal mode

| Mode | What the robot does |
|---|---|
| `int-developer` | All services run, the screen shows a green check mark, and a skill starts when you ask for it. The Phoenix robot starts this way |
| `normal` | Like a robot in use: the main skill starts by itself. Without keys for a cloud it stops at its start-up picture and does not listen for its wake word |

```sh
scripts/emu phoenix start --mode normal
```

The robot keeps the mode for later starts, until you give another one.

## Skills

On a running robot in a developer mode:

```sh
scripts/emu phoenix install <directory>    # a skill: a directory with a package.json
scripts/emu phoenix skills                 # what is installed, and what runs
scripts/emu phoenix launch <name>
scripts/emu phoenix terminate <name>
scripts/emu phoenix uninstall <name>
```

## Snapshots

A snapshot keeps the disk of a stopped robot, to go back to later:

```sh
scripts/emu phoenix snapshot fresh     # keep the disk as it is now
scripts/emu phoenix restore fresh      # put it back; what the disk holds now is lost
scripts/emu phoenix snapshots          # list them
scripts/emu phoenix forget fresh       # delete one
```

One taken right after `scripts/build-disk` is a factory reset in half a minute.

## Inside the robot

```sh
scripts/emu phoenix shell        # a root shell; Ctrl-] leaves
scripts/emu phoenix exec 'ps'    # one command, as root
scripts/emu phoenix console      # what its system says while it starts; Ctrl-] leaves
```

The robot's own ports are on `127.0.0.1` at 20000 + the port number: its service registry is
`http://127.0.0.1:28181/registry`, its body service is at 28282. The state of the emulated
hardware is at `http://127.0.0.1:8290/state`; [ARCHITECTURE.md](ARCHITECTURE.md#virtual-hardware-api)
describes the rest of that interface.

## Speed

The Phoenix image runs at half speed (`"timescale": 2` in its profile): its clock runs half as fast as
yours, and everything takes twice as long. That way it speaks, moves and listens without
falling behind.

A copy of your own robot runs in real time, which asks more of the computer. If it talks slowly or
misses what you say, set `"timescale"` to 2 in its profile. A laptop needed that for a 5x1 robot
([PERFORMANCE.md](PERFORMANCE.md#mode-normal-what-stretches-speech-2026-12-01)).

To try real time for one start:

```sh
ROBOTEMU_TIMESCALE=1 scripts/emu phoenix start
```

This needs our own QEMU (`qemu/build.sh`) and a fast computer with nothing else to do, and even
then it does not always hold: speech gets stretched and movements come late.
[PERFORMANCE.md](PERFORMANCE.md) has the measurements. A profile without a `"timescale"`, such as
`clone`, runs four times slower than real time.
