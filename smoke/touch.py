#!/usr/bin/env python3
"""Touch check: a finger on the virtual screen is to the robot what one is on a real panel.

    smoke/touch.py <profile>

Checks a virtual robot that is running in a developer mode with its start-up over. It compares
the robot's input devices with those a robot has, touches the screen at five points and reads
from the robot's own X server where its pointer went down, drags a finger across and reads how
the panel reported it and what the X server made of it, rests a finger, and last touches a
skill's page and asks the page where it was clicked.

Exit status 0 means every check passed.
"""
import json
import re
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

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
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def bridge(path, data=None, timeout=20):
    request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', data=data,
                                     method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return json.load(reply)


def page(expression):
    """The value of JavaScript evaluated in the skill's page in the robot."""
    reply = bridge('/gl/eval', expression.encode())
    return reply.get('result', {}).get('result', {}).get('value')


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


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    scale = machine.timescale
    if not machine.status() or not machine.started(30):
        raise SystemExit('The virtual robot must be running, with its start-up over.')

    def run(command, timeout=60):
        return machine.execute(command, timeout=timeout * scale)[1]

    def watched(actions, seconds):
        """Carry out `actions` while the robot records its panel's reports and its X server's
        pointer events; returns both."""
        run('killall evtest xinput 2>/dev/null; rm -f /dev/shm/touch-*.txt; ' + X +
            '(evtest /dev/input/event1 > /dev/shm/touch-panel.txt 2>&1 &); '
            '(xinput test-xi2 --root > /dev/shm/touch-x.txt 2>&1 &); sleep 1')
        actions()
        time.sleep(seconds * scale)
        run('killall evtest xinput; sleep 0.2')
        return panel_reports(run('cat /dev/shm/touch-panel.txt')), pointer_events(run('cat /dev/shm/touch-x.txt'))

    def touch(x, y):
        bridge(f'/touch?x={x}&y={y}', b'')

    def release():
        bridge('/release', b'')

    found = devices(run('cat /proc/bus/input/devices'))
    check('the robot has a robot\'s three input devices, with their identifiers, keys and axes',
          found == DEVICES, [device for device in found if device not in DEVICES] or '')
    ranges = dict(re.findall(r'\((ABS_MT_POSITION_[XY])\)\s+Value\s+-?\d+\s+Min\s+0\s+Max\s+(\d+)',
                             run('(evtest /dev/input/event1 2>&1 & sleep 1; killall evtest) | head -60')))
    check('the panel reports positions in a portrait panel\'s own coordinates',
          ranges == {'ABS_MT_POSITION_X': str(PANEL[0] - 1), 'ABS_MT_POSITION_Y': str(PANEL[1] - 1)}, ranges)
    drivers = run('grep "Using input driver" /var/log/Xorg.0.log')
    check('the X server reads it with the robot\'s own touch driver', "'tslib' for 'tslib'" in drivers)

    # Five taps: where does the X server's pointer go down?
    def taps():
        for x, y in POINTS:
            touch(x, y)
            time.sleep(0.15 * scale)
            release()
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
            touch(start[0] + (end[0] - start[0]) * step // count, start[1] + (end[1] - start[1]) * step // count)
            time.sleep(0.05 * scale)
        release()

    reports, pointer = watched(drag, 1.5)
    gaps = [later - earlier for (earlier, _), (later, _) in zip(reports[1:-1], reports[2:-1])]
    median = statistics.median(gaps) if gaps else 0
    check('a moving finger is reported about every 9 ms of the robot\'s time, as on a robot',
          len(reports) > 30 and 0.008 <= median <= 0.011, f'{len(reports)} reports, median {median * 1000:.1f} ms')
    moves = [(x, y) for kind, x, y in pointer if kind == 'Motion']
    steps = [max(abs(bx - ax), abs(by - ay)) for (ax, ay), (bx, by) in zip(moves, moves[1:])]
    lifted = next(((x, y) for kind, x, y in pointer if kind == 'ButtonRelease'), None)
    check('the pointer follows it in small steps, from where it went down',
          len(moves) > 30 and max(steps) < 40 and abs(moves[0][0] - start[0]) <= 1.5,
          f'{len(moves)} moves, largest step {max(steps, default=0):.0f}')
    # The robot's touch library smooths over the last few reports, so the pointer trails a
    # finger that is lifted while it moves, by about one report's way.
    check('... and is let go where the finger was lifted, give or take the touch library\'s smoothing',
          lifted and max(abs(lifted[0] - end[0]), abs(lifted[1] - end[1])) <= 2 * max(steps, default=0),
          lifted and f'{lifted[0]:.0f},{lifted[1]:.0f} for {end[0]},{end[1]}')

    # A finger that rests: one report when it comes down, nothing until it is lifted.
    def rest():
        touch(500, 300)
        time.sleep(1.5 * scale)
        release()

    reports, pointer = watched(rest, 1)
    check('a resting finger is reported once, and once more when it is lifted', len(reports) == 2, len(reports))

    # Last, what a skill sees: the page of the smallest skill, asked where it was clicked.
    name = machine.install(SKILL)
    machine.launch(name)
    try:
        listening = None
        deadline = time.monotonic() + 120 * scale
        while time.monotonic() < deadline and listening != 'ok':
            time.sleep(3)
            try:
                listening = page("window.clicks = window.clicks || []; if (!window.listening) {"
                                 " window.listening = true; for (const kind of ['mousedown', 'mouseup'])"
                                 " addEventListener(kind, event => clicks.push([kind, event.clientX, event.clientY])); }"
                                 " document.title.includes('hello') ? 'ok' : document.title")
            except OSError:
                listening = None
        if check('the skill\'s page is on the screen', listening == 'ok', listening):
            touch(900, 250)
            time.sleep(0.2 * scale)
            release()
            time.sleep(1 * scale)
            clicks = json.loads(page('JSON.stringify(clicks)') or '[]')
            check('the page is clicked where the finger touched',
                  [kind for kind, _, _ in clicks] == ['mousedown', 'mouseup']
                  and all(abs(x - 900) <= 2 and abs(y - 250) <= 2 for _, x, y in clicks), clicks)
    finally:
        machine.terminate(name)
        time.sleep(3 * scale)
        machine.uninstall(name)

    print('GO' if all(checks) else 'NO-GO')
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
