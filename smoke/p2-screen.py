#!/usr/bin/env python3
"""P2 gate: the robot's own skill runtime draws on the virtual screen, WebGL included.

    smoke/p2-screen.py <profile> [--running]

Boots the virtual robot (it must be stopped, unless --running) in mode "normal", the mode in
which the robot starts its main skill itself, and checks that
- the robot's X server runs on the virtual display, 1280 x 720;
- the system manager starts the skill runtime (Electron) with the robot's main skill, and
  the skill draws on the screen;
- a touch reaches the X server where it is made;
- WebGL works in the skill runtime: a test page (smoke/webgl-test), started in the robot's own
  Electron, shows the expected colours on the robot's screen.
It measures the WebGL frame rate and how busy the robot's processors are, and writes its
numbers and screenshots to data/robots/<profile>/run/. It leaves the robot running in mode
"normal". The mode the robot's disk had is back in place for the next start, and the test page
is gone, also when the check fails or is interrupted.
Exit status 0 means every check passed.

The bridge is started without WebGL forwarding: what is checked is what the robot draws by
itself. smoke/p2-forwarding.py checks the drawing in a browser.

Not checked, because it needs a cloud the robot is paired with: that the main skill gets past
its start-up picture to the robot's face.
"""
import base64
import json
import re
import time
from pathlib import Path

from common import EXECUTE_ERRORS, Bridge, Checks, arguments, idle_percent, robot, same_clock, wait_for
from robotemu import overrides, services

BOOT_TIMEOUT = 2400  # seconds of our time
MODE_FILE = '/var/jibo/mode.json'
TEST_PAGE = Path(__file__).resolve().parent / 'webgl-test'
checks = Checks()
check = checks.check


def mode_in(content):
    """The mode a mode file names, or None."""
    try:
        return json.loads(content)['mode']
    except (TypeError, ValueError, KeyError):
        return None


def handlers(listing):
    """{input device name: its handlers} of /proc/bus/input/devices."""
    found = {}
    for block in listing.strip().split('\n\n'):
        name = re.search(r'^N: Name="(.*)"', block, re.M)
        handled = re.search(r'^H: Handlers=(.*)', block, re.M)
        if name and handled:
            found[name.group(1)] = handled.group(1).split()
    return found


def start_in_normal(machine):
    """Boot the stopped robot in mode "normal"; returns the mode file its disk had when that
    was another mode, to put back, or None."""
    try:
        kept = overrides.read(machine.profile, 'var', MODE_FILE[len('/var'):], missing_ok=True)
    except OSError:
        raise SystemExit(f"No disk yet: run scripts/build-disk {machine.profile['file']}") from None
    if mode_in(kept) is None:
        raise SystemExit("Could not read the robot's mode from its disk, so it could not be put back afterwards. "
                         'Start the robot in mode "normal" yourself and run this check with --running.')
    changed = mode_in(kept) != 'normal'
    machine.start(mode='normal' if changed else None)
    return kept if changed else None


def put_mode_back(machine, content):
    """Give the robot's disk the mode file it had: the mode of its next start."""
    try:
        machine.put(MODE_FILE, content, timeout=30)
        machine.execute('sync', timeout=30)
    except EXECUTE_ERRORS as error:
        print(f'info  the robot\'s mode for its next start is still "normal" ({error}): '
              f"scripts/emu {machine.profile['file']} start --mode {mode_in(content)} sets it back", flush=True)


def look(machine, bridge, running, started, numbers):
    """The gate's checks of a robot that is starting, or running, in mode "normal"."""
    def run(command, timeout=120):
        try:
            return machine.execute(command, timeout=timeout)
        except EXECUTE_ERRORS as error:
            return 1, str(error)

    screen = wait_for(lambda: json.loads(bridge.fetch('/screen') or b'null'), BOOT_TIMEOUT, pause=5)
    code, out = run('/usr/bin/jibo-getmode')
    if not running and code == 0 and out.strip() != 'normal':
        raise SystemExit(f'The robot did not start in mode "normal": it is in mode {out.strip()!r}.')
    check('the X server shows a picture on the virtual display', screen and
          (screen['width'], screen['height']) == (1280, 720), screen and f"{screen['width']} x {screen['height']}")
    code, out = run('pgrep -x X >/dev/null && grep -c "modeset(0): Output Virtual-0 connected" /var/log/Xorg.0.log')
    check('it is the robot\'s own X server on the generic display driver', code == 0, out.strip())
    code, out = run('cat /proc/bus/input/devices')
    devices = handlers(out) if code == 0 else {}
    check('power key and touch screen are input devices 0 and 1',
          'event0' in devices.get('as3722-input', ()) and 'event1' in devices.get('synaptics_dsx', ()),
          {name: ' '.join(devices[name]) for name in ('as3722-input', 'synaptics_dsx') if name in devices})

    skill = wait_for(lambda: run('ps | grep -c "[e]lectron/electron .*skill-main.js"')[1].strip() not in ('', '0'),
                     BOOT_TIMEOUT - (time.monotonic() - started), pause=5)
    numbers['skill_started_s'] = round(time.monotonic() - started)
    check('the system manager starts the skill runtime with the main skill', skill,
          f"after {numbers['skill_started_s']} s")

    # The skill's window is black until it draws its start-up picture, which lights about a
    # sixteenth of the screen. (In the developer modes the screen shows a "ready" mark before.)
    def lit():
        described = json.loads(bridge.fetch('/screen') or b'null')
        return described if described and 0.03 < described['lit'] < 0.2 else None

    drawn = wait_for(lit, 1500, pause=5)
    numbers['first_picture_s'] = round(time.monotonic() - started)
    check('the skill draws on the screen', drawn, f"{drawn['lit']:.1%} of the screen lit, after "
          f"{numbers['first_picture_s']} s" if drawn else 'the screen stayed black')
    picture = bridge.fetch('/screen.png')
    if picture:
        (machine.run / 'p2-screen.png').write_bytes(picture)
    code, out = run('ps | grep "[e]lectron/electron" | grep -c -e "--type=renderer"')
    check('the skill runtime is still running, with a page', out.strip() not in ('', '0'), out.strip())
    # The bracket keeps the search from matching the shell that runs it.
    code, out = run('pid=$(pgrep -f "[e]lectron.*skill-main.js" | head -1); test -n "$pid" '
                    '&& grep -c "use-gl=osmesa" /proc/$pid/cmdline')
    check('it runs with the software renderer', code == 0)
    numbers['robot_time_s'] = round(float(run('cut -d" " -f1 /proc/uptime')[1] or 0))

    touches(machine, bridge, run)
    webgl(machine, bridge, run, numbers)


def touches(machine, bridge, run):
    """A touch must reach the X server, through the robot's own touch driver, where it is made
    (smoke/touch.py checks the panel and the driver in full)."""
    def pointer():
        """Where the touch driver last had the finger, in the screen's pixels: it keeps the
        panel's own 720 by 1280 and the X server stretches that over the screen."""
        out = run('DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority xinput query-state tslib 2>&1 | grep valuator | head -2')[1]
        at = [float(value) for value in re.findall(r'=([\d.]+)', out)]
        return [round(at[0] * 1280 / 720), round(at[1] * 720 / 1280)] if len(at) == 2 else at

    seen = []
    try:
        for x, y in ((300, 200), (1000, 600)):
            bridge.fetch(f'/touch?x={x}&y={y}', b'')
            time.sleep(0.3 * machine.timescale)
            bridge.fetch('/release', b'')
            time.sleep(machine.timescale)
            seen.append(pointer())
    finally:
        bridge.fetch('/release', b'')  # no finger stays on the screen
    check('a touch reaches the X server through the robot\'s touch driver, where the finger is',
          all(len(at) == 2 and abs(at[0] - x) <= 2 and abs(at[1] - y) <= 2
              for at, (x, y) in zip(seen, ((300, 200), (1000, 600)))), seen)


def webgl(machine, bridge, run, numbers):
    """Show the test page in the robot's own Electron and look at the robot's screen."""
    run('mkdir -p /tmp/webgl-test')
    for name in ('main.js', 'package.json', 'index.html'):
        encoded = base64.b64encode((TEST_PAGE / name).read_bytes()).decode()
        run(f"node -e \"require('fs').writeFileSync('/tmp/webgl-test/{name}', "
            f"new Buffer(process.argv[1], 'base64'))\" {encoded}")
    run('chmod -R a+rX /tmp/webgl-test; (su jibo-skill -s /bin/sh -c "DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority '
        'XDG_CONFIG_HOME=/tmp/webgl-test-config /usr/bin/electron/electron-software-gl /tmp/webgl-test" '
        '> /tmp/webgl-test.log 2>&1 &)')

    def colours():
        points = {'webgl background': (60, 140), 'webgl triangle': (360, 300), '2D canvas': (960, 300)}
        seen = {name: json.loads(bridge.fetch(f'/screen/pixel?x={x}&y={y}') or b'{}').get('rgb')
                for name, (x, y) in points.items()}
        return seen if seen['2D canvas'] and seen['2D canvas'][0] > 150 else None

    seen = wait_for(colours, 900, pause=5) or {}
    time.sleep(10 * machine.timescale)  # let a few frames be drawn
    seen = colours() or seen

    def near(colour, wanted):
        return bool(colour) and all(abs(a - b) <= 40 for a, b in zip(colour, wanted))

    check('WebGL in the skill runtime reaches the screen',
          near(seen.get('webgl background'), (26, 51, 178)) and near(seen.get('webgl triangle'), (26, 230, 51)),
          seen)
    picture = bridge.fetch('/screen.png')
    if picture:
        (machine.run / 'p2-webgl.png').write_bytes(picture)
    rate = json.loads(bridge.fetch('/screen/rate?seconds=60') or b'{}')
    numbers['webgl_frames_per_second'] = rate.get('changes_per_second')
    numbers['webgl_frames_per_robot_second'] = rate.get('changes_per_robot_second')
    print(f"info  WebGL: {rate.get('changes_per_second')} frames a second "
          f"({rate.get('changes_per_robot_second')} per second of the robot's own time)")


def end_test_page(machine):
    """Close the test page and take its files off the robot; nothing to do when it never ran."""
    try:
        machine.execute('for pid in $(pgrep -f "[w]ebgl-test"); do kill $pid; done; '
                        'rm -rf /tmp/webgl-test /tmp/webgl-test-config /tmp/webgl-test.log', timeout=60)
    except EXECUTE_ERRORS:
        pass  # the robot is not there to be tidied


def main():
    parser = arguments(__doc__)
    parser.add_argument('--running', action='store_true',
                        help='check the robot as it is, without the boot-time numbers')
    args, machine = robot(parser)
    running = args.running
    if bool(machine.status()) != running:
        raise SystemExit('Stop the virtual robot first: this check measures a boot. '
                         '(Or pass --running to check a robot that is already up.)' if not running
                         else 'The virtual robot is not running.')
    started = time.monotonic()
    bridge = Bridge(machine)
    # This check is about the robot's own drawing, so nothing is drawn for it in a browser.
    machine.profile.setdefault('screen', {})['forward_gl'] = False
    mode_file = None  # the mode file to put back, when this check changes the mode
    if running:
        same_clock(machine, bridge)
        if bridge.state().get('gl'):
            raise SystemExit('The running robot forwards its WebGL to browsers; run this check from a stopped robot.')
        if machine.execute('/usr/bin/jibo-getmode')[1].strip() != 'normal':
            raise SystemExit('The running robot is not in mode "normal"; run this check from a stopped robot.')
    else:
        mode_file = start_in_normal(machine)
    numbers = {'timescale': machine.timescale, 'measured_from_boot': not running}
    try:
        look(machine, bridge, running, started, numbers)
        end_test_page(machine)
        numbers['robot_cpu_idle_percent'] = idle_percent(machine)
        print(f"info  the robot's processors are {numbers['robot_cpu_idle_percent']}% idle with the skill running")
    finally:
        end_test_page(machine)
        if mode_file is not None:
            put_mode_back(machine, mode_file)

    print('numbers', json.dumps(numbers))
    checks.finish(machine.run / 'p2-screen.json', profile=machine.profile['name'], numbers=numbers,
                  registered=services.registry())


if __name__ == '__main__':
    main()
