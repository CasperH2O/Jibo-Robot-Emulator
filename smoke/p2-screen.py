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
"normal"; the profile's own mode is back in place for the next start.
Exit status 0 means every check passed.

The bridge is started without WebGL forwarding: what is checked is what the robot draws by
itself. smoke/p2-forwarding.py checks the drawing in a browser.

Not checked, because it needs a cloud the robot is paired with: that the main skill gets past
its start-up picture to the robot's face.
"""
import base64
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, services, emulator  # noqa: E402

BOOT_TIMEOUT = 2400  # seconds of our time
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def bridge(path, method='GET', timeout=150):
    request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return reply.read()
    except OSError:
        return None


def wait_for(condition, seconds, pause=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(pause)
    return None


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    running = '--running' in sys.argv  # check the robot as it is, without the boot-time numbers
    if bool(machine.status()) != running:
        raise SystemExit('Stop the virtual robot first: this check measures a boot. '
                         '(Or pass --running to check a robot that is already up.)' if not running
                         else 'The virtual robot is not running.')
    started = time.monotonic()
    # This check is about the robot's own drawing, so nothing is drawn for it in a browser.
    machine.profile.setdefault('screen', {})['forward_gl'] = False
    if not running:
        machine.start()
    elif json.loads(urllib.request.urlopen(f'http://127.0.0.1:{emulator.BRIDGE_PORT}/state').read()).get('gl'):
        raise SystemExit('The running robot forwards its WebGL to browsers; run this check from a stopped robot.')
    numbers = {'timescale': machine.timescale, 'measured_from_boot': not running}
    mode_file = '/var/jibo/mode.json'

    def set_mode(mode):
        try:
            return machine.execute(f"test -d /var/jibo && echo '{{\"mode\":\"{mode}\"}}' > {mode_file} "
                                   "&& sync", timeout=30)[0] == 0
        except (OSError, TimeoutError, RuntimeError, ValueError):
            return False  # the guest agent is not up yet

    if running:
        if machine.execute('/usr/bin/jibo-getmode')[1].strip() != 'normal':
            raise SystemExit('The running robot is not in mode "normal"; run this check from a stopped robot.')
    else:
        # The robot's start-up scripts read the mode some twenty seconds into the boot, on its
        # own clock. The guest agent is there from the third; write the mode before they look.
        if not wait_for(lambda: set_mode('normal'), 120, pause=1):
            raise SystemExit('Could not put the robot in mode "normal" during its boot.')

    def run(command, timeout=120):
        try:
            return machine.execute(command, timeout=timeout)
        except (OSError, TimeoutError, RuntimeError, ValueError) as error:
            return 1, str(error)

    screen = wait_for(lambda: json.loads(bridge('/screen') or b'null'), BOOT_TIMEOUT)
    check('the X server shows a picture on the virtual display', screen and
          (screen['width'], screen['height']) == (1280, 720), screen and f"{screen['width']} x {screen['height']}")
    code, out = run('pgrep -x X >/dev/null && grep -c "modeset(0): Output Virtual-0 connected" /var/log/Xorg.0.log')
    check('it is the robot\'s own X server on the generic display driver', code == 0, out.strip())
    code, out = run('grep -E "^N:|^H:" /proc/bus/input/devices | tr "\\n" " "')
    check('power key and touch screen are input devices 0 and 1',
          'as3722-input' in out and 'event0' in out and 'synaptics_dsx' in out and 'event1' in out)

    skill = wait_for(lambda: run('ps | grep -c "[e]lectron/electron .*skill-main.js"')[1].strip() not in ('', '0'),
                     BOOT_TIMEOUT - (time.monotonic() - started))
    numbers['skill_started_s'] = round(time.monotonic() - started)
    check('the system manager starts the skill runtime with the main skill', skill,
          f"after {numbers['skill_started_s']} s")

    # The skill's window is black until it draws its start-up picture, which lights about a
    # sixteenth of the screen. (In the developer modes the screen shows a "ready" mark before.)
    def lit():
        described = json.loads(bridge('/screen') or b'null')
        return described if described and 0.03 < described['lit'] < 0.2 else None

    drawn = wait_for(lit, 1500)
    numbers['first_picture_s'] = round(time.monotonic() - started)
    check('the skill draws on the screen', drawn, f"{drawn['lit']:.1%} of the screen lit, after "
          f"{numbers['first_picture_s']} s" if drawn else 'the screen stayed black')
    picture = bridge('/screen.png')
    if picture:
        (machine.run / 'p2-screen.png').write_bytes(picture)
    code, out = run('ps | grep "[e]lectron/electron" | grep -c -e "--type=renderer"')
    check('the skill runtime is still running, with a page', out.strip() not in ('', '0'), out.strip())
    code, out = run('grep -c "use-gl=osmesa" /proc/$(pgrep -f "electron.*skill-main.js" | head -1)/cmdline')
    check('it runs with the software renderer', code == 0)
    numbers['robot_time_s'] = round(float(run('cut -d" " -f1 /proc/uptime')[1] or 0))

    # A touch must reach the X server, through the robot's own touch driver, where it is made
    # (smoke/touch.py checks the panel and the driver in full).
    def pointer():
        """Where the touch driver last had the finger, in the screen's pixels: it keeps the
        panel's own 720 by 1280 and the X server stretches that over the screen."""
        out = run('DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority xinput query-state tslib 2>&1 | grep valuator | head -2')[1]
        at = [float(value) for value in re.findall(r'=([\d.]+)', out)]
        return [round(at[0] * 1280 / 720), round(at[1] * 720 / 1280)] if len(at) == 2 else at

    seen = []
    for x, y in ((300, 200), (1000, 600)):
        bridge(f'/touch?x={x}&y={y}', 'POST')
        time.sleep(0.3 * machine.timescale)
        bridge('/release', 'POST')
        time.sleep(machine.timescale)
        seen.append(pointer())
    check('a touch reaches the X server through the robot\'s touch driver, where the finger is',
          all(len(at) == 2 and abs(at[0] - x) <= 2 and abs(at[1] - y) <= 2
              for at, (x, y) in zip(seen, ((300, 200), (1000, 600)))), seen)

    # WebGL: show the test page in the robot's own Electron and look at the robot's screen.
    test = Path(__file__).resolve().parent / 'webgl-test'
    run('mkdir -p /tmp/webgl-test')
    for name in ('main.js', 'package.json', 'index.html'):
        encoded = base64.b64encode((test / name).read_bytes()).decode()
        run(f"node -e \"require('fs').writeFileSync('/tmp/webgl-test/{name}', "
            f"new Buffer(process.argv[1], 'base64'))\" {encoded}")
    run('chmod -R a+rX /tmp/webgl-test; (su jibo-skill -s /bin/sh -c "DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority '
        'XDG_CONFIG_HOME=/tmp/webgl-test-config /usr/bin/electron/electron-software-gl /tmp/webgl-test" '
        '> /tmp/webgl-test.log 2>&1 &)')

    def colours():
        points = {'webgl background': (60, 140), 'webgl triangle': (360, 300), '2D canvas': (960, 300)}
        seen = {name: json.loads(bridge(f'/screen/pixel?x={x}&y={y}') or b'{}').get('rgb')
                for name, (x, y) in points.items()}
        return seen if seen['2D canvas'] and seen['2D canvas'][0] > 150 else None

    seen = wait_for(colours, 900) or {}
    time.sleep(10 * machine.timescale)  # let a few frames be drawn
    seen = colours() or seen

    def near(colour, wanted):
        return bool(colour) and all(abs(a - b) <= 40 for a, b in zip(colour, wanted))

    check('WebGL in the skill runtime reaches the screen',
          near(seen.get('webgl background'), (26, 51, 178)) and near(seen.get('webgl triangle'), (26, 230, 51)),
          seen)
    picture = bridge('/screen.png')
    if picture:
        (machine.run / 'p2-webgl.png').write_bytes(picture)
    rate = json.loads(bridge('/screen/rate?seconds=60') or b'{}')
    numbers['webgl_frames_per_second'] = rate.get('changes_per_second')
    numbers['webgl_frames_per_robot_second'] = rate.get('changes_per_robot_second')
    print(f"info  WebGL: {rate.get('changes_per_second')} frames a second "
          f"({rate.get('changes_per_robot_second')} per second of the robot's own time)")
    run('for pid in $(pgrep -f "[w]ebgl-test"); do kill $pid; done')
    set_mode(machine.profile['mode'])  # for the next start
    code, out = run('head -1 /proc/stat; sleep 20; head -1 /proc/stat', timeout=60 * machine.timescale)
    try:
        first, second = ([int(v) for v in line.split()[1:]] for line in out.strip().splitlines())
        delta = [b - a for a, b in zip(first, second)]
        numbers['robot_cpu_idle_percent'] = round(100 * delta[3] / max(sum(delta), 1))
    except ValueError:
        numbers['robot_cpu_idle_percent'] = None
    print(f"info  the robot's processors are {numbers['robot_cpu_idle_percent']}% idle with the skill running")

    result = {'profile': machine.profile['name'], 'numbers': numbers, 'checks': checks,
              'registered': services.registry(), 'passed': all(c['ok'] for c in checks)}
    (machine.run / 'p2-screen.json').write_text(json.dumps(result, indent=2) + '\n')
    print('numbers', json.dumps(numbers))
    print('GO' if result['passed'] else 'NO-GO')
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
