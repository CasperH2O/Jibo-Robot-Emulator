#!/usr/bin/env python3
"""Touch check: a finger on the virtual screen is to the robot what one is on a real panel.

    smoke/touch.py <profile>

Checks a virtual robot that is running in a developer mode with its start-up over, and whose
bridge forwards WebGL (the last part asks the skill's page through it). It compares the robot's
input devices with those a robot has, touches the screen at five points and reads from the
robot's own X server where its pointer went down, drags a finger across and reads how the panel
reported it and what the X server made of it, rests a finger, and last touches a skill's page
and asks the page where it was clicked. The skill, the recordings and the finger are gone from
the robot afterwards, also when the check fails or is interrupted.

Exit status 0 means every check passed.
"""
import json
import re
import statistics
import time
from pathlib import Path

from common import EXECUTE_ERRORS, Bridge, Checks, arguments, robot, same_clock, take_off

SKILL = Path(__file__).resolve().parent / 'hello-skill'
# A robot's input devices as /proc/bus/input/devices lists them: name, product, version,
# properties, event types, keys, axes (docs/PROVENANCE.md).
DEVICES = [
    ('as3722-input', '0000', '0000', '0', '3', '100000 0 0 0', None),
    ('synaptics_dsx', '0003', '2060', '2', 'b', '420 0 0 0 0 0 8000 0 0 0 0', '2638000 3'),
    ('synaptics_dsx_stylus', '0003', '2060', '2', 'b', '403 0 0 0 0 0 0 0 0 0 0', '3'),
]
PANEL = (720, 1280)  # the panel's own coordinates run to one less than these
POINTS = [(640, 360), (40, 40), (1240, 40), (1240, 680), (40, 680)]
X = 'export DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority; '
# The two recorders in the robot, each with its own process number kept, so that only they are
# stopped afterwards.
RECORD = ('rm -f /dev/shm/touch-*; ' + X +
          '(evtest /dev/input/event1 > /dev/shm/touch-panel.txt 2>&1 & echo $! > /dev/shm/touch-panel.pid); '
          '(xinput test-xi2 --root > /dev/shm/touch-x.txt 2>&1 & echo $! > /dev/shm/touch-x.pid); sleep 1')
STOP = 'kill $(cat /dev/shm/touch-*.pid 2>/dev/null) 2>/dev/null; sleep 0.2'
checks = Checks()
check = checks.check


def devices(listing):
    """[(name, product, version, properties, event types, keys, axes)] of /proc/bus/input/devices."""
    found = []
    for block in listing.strip().split('\n\n'):
        def line(pattern):
            match = re.search(pattern, block, re.M)
            return match.group(1).strip() if match else None
        found.append((line(r'^N: Name="(.*)"'), line(r'Product=(\w+)'), line(r'Version=(\w+)'),
                      line(r'^B: PROP=(.*)'), line(r'^B: EV=(.*)'), line(r'^B: KEY=(.*)'), line(r'^B: ABS=(.*)')))
    return found


def panel_reports(text):
    """[(time, {code: value})] of an evtest recording: one entry per report of the panel."""
    reports, frame = [], {}
    for line in text.splitlines():
        match = re.match(r'Event: time ([\d.]+), (?:type \d+ \(\w+\), code \d+ \((\w+)\), value (-?\d+)|-+ SYN_REPORT)', line)
        if not match:
            continue
        if match.group(2):
            frame[match.group(2)] = int(match.group(3))
        else:
            reports.append((float(match.group(1)), frame))
            frame = {}
    return reports


def pointer_events(text):
    """[(kind, x, y)] of the X server's pointer events for its core pointer, from xinput test-xi2."""
    events = []
    for block in re.split(r'\n(?=EVENT)', text):
        kind = re.match(r'EVENT type \d+ \((Motion|ButtonPress|ButtonRelease)\)', block)
        root = re.search(r'root: ([\d.]+)/([\d.]+)', block)
        if kind and root and re.search(r'device: 2 ', block):
            events.append((kind.group(1), float(root.group(1)), float(root.group(2))))
    return events


def panel_and_pointer(machine, bridge, run):
    """The checks of the panel's reports and of what the X server makes of them."""
    scale = machine.timescale

    def watched(actions, seconds):
        """Carry out `actions` while the robot records its panel's reports and its X server's
        pointer events; returns both."""
        run(RECORD)
        try:
            actions()
            time.sleep(seconds * scale)
        finally:
            run(STOP)
        return panel_reports(run('cat /dev/shm/touch-panel.txt')), pointer_events(run('cat /dev/shm/touch-x.txt'))

    found = devices(run('cat /proc/bus/input/devices'))
    check('the robot has a robot\'s three input devices, with their identifiers, keys and axes',
          found == DEVICES, [device for device in found if device not in DEVICES] or '')
    ranges = dict(re.findall(r'\((ABS_MT_POSITION_[XY])\)\s+Value\s+-?\d+\s+Min\s+0\s+Max\s+(\d+)',
                             run('(evtest /dev/input/event1 2>&1 & sleep 1; kill $!) | head -60')))
    check('the panel reports positions in a portrait panel\'s own coordinates',
          ranges == {'ABS_MT_POSITION_X': str(PANEL[0] - 1), 'ABS_MT_POSITION_Y': str(PANEL[1] - 1)}, ranges)
    drivers = run('grep "Using input driver" /var/log/Xorg.0.log')
    check('the X server reads it with the robot\'s own touch driver', "'tslib' for 'tslib'" in drivers)

    # Five taps: where does the X server's pointer go down?
    def taps():
        for x, y in POINTS:
            bridge.touch(x, y)
            time.sleep(0.15 * scale)
            bridge.release()
            time.sleep(0.4 * scale)

    reports, pointer = watched(taps, 1)
    presses = [(x, y) for kind, x, y in pointer if kind == 'ButtonPress']
    releases = [(x, y) for kind, x, y in pointer if kind == 'ButtonRelease']
    off = [max(abs(px - x), abs(py - y)) for (px, py), (x, y) in zip(presses, POINTS)]
    check('five taps: the pointer goes down five times, each within a pixel and a half of the finger',
          len(presses) == len(POINTS) and max(off) <= 1.5, [f'{x:.0f},{y:.0f}' for x, y in presses])
    check('... and comes up where it went down', releases == presses, len(releases))
    check('a tap is two reports of the panel: down with what changed of its position, and up',
          len(reports) == 2 * len(POINTS)
          and all(frame.get('BTN_TOUCH') == 1 and frame.get('ABS_MT_TRACKING_ID', -1) >= 0
                  for _, frame in reports[::2])
          and all(frame == {'ABS_MT_TRACKING_ID': -1, 'BTN_TOUCH': 0, 'BTN_TOOL_FINGER': 0} for _, frame in reports[1::2]),
          [sorted(frame) for _, frame in reports[:4]] if len(reports) != 2 * len(POINTS) else len(reports))
    check('the panel never reports on its single-touch axes, as a robot\'s does not',
          not any(code in frame for _, frame in reports for code in ('ABS_X', 'ABS_Y')))

    # A drag across the screen, the way the built-in page sends one: a point every 50 ms (of the
    # robot's time, so that the finger is as fast for a robot whose clock runs slow).
    start, end, count = (200, 150), (1100, 600), 12

    def drag():
        for step in range(count + 1):
            bridge.touch(start[0] + (end[0] - start[0]) * step // count, start[1] + (end[1] - start[1]) * step // count)
            time.sleep(0.05 * scale)
        bridge.release()

    reports, pointer = watched(drag, 1.5)
    gaps = [later - earlier for (earlier, _), (later, _) in zip(reports[1:-1], reports[2:-1])]
    median = statistics.median(gaps) if gaps else 0
    check('a moving finger is reported about every 9 ms of the robot\'s time, as on a robot',
          len(reports) > 30 and 0.008 <= median <= 0.011, f'{len(reports)} reports, median {median * 1000:.1f} ms')
    moves = [(x, y) for kind, x, y in pointer if kind == 'Motion']
    steps = [max(abs(bx - ax), abs(by - ay)) for (ax, ay), (bx, by) in zip(moves, moves[1:])]
    lifted = next(((x, y) for kind, x, y in pointer if kind == 'ButtonRelease'), None)
    check('the pointer follows it in small steps, from where it went down',
          len(moves) > 30 and max(steps) < 40
          and abs(moves[0][0] - start[0]) <= 1.5 and abs(moves[0][1] - start[1]) <= 1.5,
          f'{len(moves)} moves, largest step {max(steps, default=0):.0f}')
    # The robot's touch library smooths over the last few reports, so the pointer trails a
    # finger that is lifted while it moves, by about one report's way.
    check('... and is let go where the finger was lifted, give or take the touch library\'s smoothing',
          lifted and max(abs(lifted[0] - end[0]), abs(lifted[1] - end[1])) <= 2 * max(steps, default=0),
          lifted and f'{lifted[0]:.0f},{lifted[1]:.0f} for {end[0]},{end[1]}')

    # A finger that rests: one report when it comes down, nothing until it is lifted.
    def rest():
        bridge.touch(500, 300)
        time.sleep(1.5 * scale)
        bridge.release()

    reports, _ = watched(rest, 1)
    check('a resting finger is reported once, and once more when it is lifted', len(reports) == 2, len(reports))


def skill_page(machine, bridge):
    """What a skill sees: the page of the smallest skill, asked where it was clicked."""
    scale = machine.timescale
    name = json.loads((SKILL / 'package.json').read_text())['name']
    try:
        machine.install(SKILL)
        machine.launch(name)
        listening = None
        deadline = time.monotonic() + 120 * scale
        while time.monotonic() < deadline and listening != 'ok':
            time.sleep(3)
            try:
                listening = bridge.page(
                    "window.clicks = window.clicks || []; if (!window.listening) {"
                    " window.listening = true; for (const kind of ['mousedown', 'mouseup'])"
                    " addEventListener(kind, event => clicks.push([kind, event.clientX, event.clientY])); }"
                    " document.title.includes('hello') ? 'ok' : document.title")
            except OSError:
                listening = None
        if check('the skill\'s page is on the screen', listening == 'ok', listening):
            bridge.touch(900, 250)
            time.sleep(0.2 * scale)
            bridge.release()
            time.sleep(1 * scale)
            clicks = json.loads(bridge.page('JSON.stringify(clicks)') or '[]')
            check('the page is clicked where the finger touched',
                  [kind for kind, _, _ in clicks] == ['mousedown', 'mouseup']
                  and all(abs(x - 900) <= 2 and abs(y - 250) <= 2 for _, x, y in clicks), clicks)
    finally:
        take_off(machine, name)


def tidy(machine, bridge):
    """Lift the finger, stop the recorders and remove what they wrote."""
    try:
        bridge.release()
        machine.execute(STOP + '; rm -f /dev/shm/touch-*', timeout=60)
    except EXECUTE_ERRORS:
        pass  # the robot is not there to be tidied


def main():
    _, machine = robot(arguments(__doc__))
    scale = machine.timescale
    if not machine.status() or not machine.started(30):
        raise SystemExit('The virtual robot must be running, with its start-up over.')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    if not bridge.state().get('gl'):
        raise SystemExit('This robot was started without WebGL forwarding, which this check asks the '
                         "skill's page through.")

    def run(command, timeout=60):
        return machine.execute(command, timeout=timeout * scale)[1]

    try:
        panel_and_pointer(machine, bridge, run)
        skill_page(machine, bridge)
    finally:
        tidy(machine, bridge)
    checks.finish()


if __name__ == '__main__':
    main()
