#!/usr/bin/env python3
"""P1 gate: every native service runs, and the real motion stack moves the emulated body.

    smoke/p1-services.py <profile> [--running]

Boots the virtual robot (it must be stopped, unless --running) and checks that
- every service the robot registers is in its service registry;
- the real body service is talking to all three emulated motor boards, on wall power, with
  no motion lockout;
- the real expression service can index the robot, play an animation and set the light ring,
  with the emulated motors and LEDs following.
It leaves the robot running, and writes its numbers to data/robots/<profile>/run/p1-services.json.
Exit status 0 means every check passed.
"""
import json
import math
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, services, emulator  # noqa: E402

BOOT_TIMEOUT = 1500  # seconds of our time; the robot's own clock may run several times slower
# Registered by a robot that has started completely (the skill runtime's own records come
# with the screen, in P2).
EXPECTED = {'audio', 'body', 'expression', 'identity', 'jetstream', 'lps', 'media', 'media-manager',
            'secure-transfer', 'server', 'skills-service', 'system-manager',
            'system-monitoring-service', 'tts'}
SWING = {'topSection_r': 0.6, 'middleSection_r': 0.4, 'bottomSection_r': 0.5}  # radians
BOARD_OF = {'topSection_r': 'neck', 'middleSection_r': 'torso', 'bottomSection_r': 'pelvis'}
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    running = '--running' in sys.argv  # check the robot as it is, without the boot-time numbers
    if bool(machine.status()) != running:
        raise SystemExit('Stop the virtual robot first: this check measures a boot. '
                         '(Or pass --running to check a robot that is already up.)' if not running
                         else 'The virtual robot is not running.')
    started = time.monotonic()
    if not running:
        machine.start()
    numbers = {'timescale': machine.timescale, 'measured_from_boot': not running}
    names = []
    while time.monotonic() - started < BOOT_TIMEOUT:
        names = services.registry() or []
        if EXPECTED <= set(names):
            numbers['all_services_s'] = round(time.monotonic() - started)
            break
        time.sleep(5)
    check('every expected service is registered', EXPECTED <= set(names),
          f"after {numbers.get('all_services_s', '?')} s" if EXPECTED <= set(names)
          else 'missing: ' + ', '.join(sorted(EXPECTED - set(names))))
    code, out = machine.execute('cut -d" " -f1 /proc/uptime')
    numbers['all_services_robot_time_s'] = round(float(out or 0))
    print(f"info  the robot's own clock says {numbers['all_services_robot_time_s']} s since boot")

    state = services.bridge_state()
    boards = state['boards']
    check('all three motor boards are being polled and stream their state',
          all(board['streaming'] for board in boards.values()), list(boards))
    check('no frame from the body service was rejected',
          all(port == {'dropped': 0, 'unknown': 0} for port in state['ports'].values()), state['ports'])
    power = services.stream(8282, '/power')
    check('the body service sees wall power and a charged battery',
          power['source'] == 'EXTERNAL' and power['battery']['capacity'] > 2, power)

    expression = services.Expression()
    result = expression.call('indexRobot')
    if result != 'SUCCEEDED':  # a busy robot can miss the ten seconds it allows itself
        expression.drain(15 * machine.timescale)
        result = expression.call('indexRobot')
    boards = services.bridge_state()['boards']
    check('the expression service indexes the robot', result == 'SUCCEEDED'
          and all(board['indexed'] for board in boards.values()), result)
    def settle():
        """Wait until the robot has finished moving (after indexing it returns to its centre)."""
        still = 0
        for _ in range(240):
            expression.drain(0.5)
            moving = any(abs(board['velocity']) > 0.0005 for board in services.bridge_state()['boards'].values())
            still = 0 if moving else still + 1
            if still >= 2 * machine.timescale:
                return

    settle()
    axes = services.stream(8282, '/axis_state')
    check('no motion lockout (upright, battery present)', axes['lockout'] == 0, axes['lockout'])

    # Play a three-second swing of all three axes and watch the emulated motors.
    def swing_once():
        samples, stop = [], threading.Event()

        def sample():
            while not stop.wait(0.2):
                samples.append({name: board['turns'] for name, board in services.bridge_state()['boards'].items()})

        watcher = threading.Thread(target=sample, daemon=True)
        watcher.start()
        swing = {name: [0, angle, -angle, 0] for name, angle in SWING.items()}
        reply = expression.call('createAndPlayAnimation',
                                {'data': services.animation(swing, 3.0), 'path': 'p1-smoke'}, 'p1-smoke')
        expression.drain(6 * machine.timescale)
        stop.set()
        watcher.join()
        return reply, {dof: (max(s[BOARD_OF[dof]] for s in samples) - min(s[BOARD_OF[dof]] for s in samples))
                       * 2 * math.pi for dof in SWING}

    reply, travelled = swing_once()
    if any(travelled[dof] < 1.6 * angle for dof, angle in SWING.items()):
        # The robot was still busy with something else (right after start-up the expression
        # service is slow to begin an animation, and the window is only twice its length): once more.
        settle()
        reply, travelled = swing_once()
    check('the expression service accepts and plays an animation', reply.get('playResult') == 'OK', reply.get('playResult'))
    for dof, angle in SWING.items():
        check(f'the {BOARD_OF[dof]} motor swings as animated', 1.6 * angle < travelled[dof] < 2.4 * angle,
              f'{travelled[dof]:.2f} rad, animated {2 * angle:.2f}')

    expression.call('setLEDColor', [0.2, 0.6, 1.0])
    expression.drain(2 * machine.timescale)
    led = services.bridge_state()['boards']['pelvis']['led']
    check('the light ring takes the colour set through the expression service',
          all(abs(a - b) < 0.05 for a, b in zip(led, [0.2, 0.6, 1.0])), [round(v, 2) for v in led])
    expression.call('setLEDColor', [0, 0, 0])
    expression.close()

    code, out = machine.execute('head -1 /proc/stat; sleep 20; head -1 /proc/stat', timeout=60 * machine.timescale)
    first, second = ([int(v) for v in line.split()[1:]] for line in out.strip().splitlines())
    delta = [b - a for a, b in zip(first, second)]
    numbers['robot_cpu_idle_percent'] = round(100 * delta[3] / max(sum(delta), 1))
    print(f"info  the robot's processors are {numbers['robot_cpu_idle_percent']}% idle at rest")

    result = {'profile': machine.profile['name'], 'numbers': numbers, 'checks': checks,
              'registered': names, 'passed': all(c['ok'] for c in checks)}
    (machine.run / 'p1-services.json').write_text(json.dumps(result, indent=2) + '\n')
    print('numbers', json.dumps(numbers))
    print('GO' if result['passed'] else 'NO-GO')
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
