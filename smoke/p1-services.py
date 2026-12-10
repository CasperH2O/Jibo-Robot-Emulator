#!/usr/bin/env python3
"""Services check: every native service runs, and the real motion stack moves the emulated body.

    smoke/p1-services.py <profile> [--running]

Boots the virtual robot (it must be stopped, unless --running) and checks that
- every service the robot registers is in its service registry;
- the real body service is talking to all three emulated motor boards, on wall power, with
  no motion lockout;
- the real expression service can index the robot, play an animation and set the light ring,
  with the emulated motors and LEDs following.
It leaves the robot running, its light ring as it was, and writes its numbers to
data/robots/<profile>/run/p1-services.json.
Exit status 0 means every check passed.
"""
import json
import threading
import time

from common import (BOARD_OF, SWING, Bridge, Checks, arguments, as_animated, idle_percent, index_robot, robot,
                    same_clock, settle, swing_animation, travelled)
from robotemu import services

BOOT_TIMEOUT = 1500  # seconds of our time; the robot's own clock may run several times slower
EXPECTED = services.STARTED
checks = Checks()
check = checks.check


def rejected(ports):
    """How many of the body service's frames the bridge's boards could not take, per serial port."""
    return {name: (port['dropped'], port['unknown']) for name, port in ports.items()}


def swing_once(expression, scale):
    """Play the test animation and watch the emulated motors: (the service's reply, how far
    each axis went)."""
    samples, stop = [], threading.Event()

    def sample():
        while not stop.wait(0.2):
            samples.append({name: board['turns'] for name, board in services.bridge_state()['boards'].items()})

    watcher = threading.Thread(target=sample, daemon=True)
    watcher.start()
    try:
        reply = expression.call('createAndPlayAnimation', {'data': swing_animation(), 'path': 'p1-smoke'}, 'p1-smoke')
        expression.drain(6 * scale)
    finally:
        stop.set()
        watcher.join()
    return reply, travelled(samples)


def move_and_light(machine, expression):
    """The checks of the motion stack and the light ring."""
    scale = machine.timescale
    result = index_robot(expression, scale)
    boards = services.bridge_state()['boards']
    check('the expression service indexes the robot', result == 'SUCCEEDED'
          and all(board['indexed'] for board in boards.values()), result)
    settle(expression, scale)
    axes = services.stream(8282, '/axis_state')
    check('no motion lockout (upright, battery present)', axes['lockout'] == 0, axes['lockout'])

    reply, travel = swing_once(expression, scale)
    if not all(travel[dof] >= 1.6 * angle for dof, angle in SWING.items()):
        # The robot was still busy with something else (right after start-up the expression
        # service is slow to begin an animation, and the window is only twice its length): once more.
        settle(expression, scale)
        reply, travel = swing_once(expression, scale)
    check('the expression service accepts and plays an animation', reply.get('playResult') == 'OK', reply.get('playResult'))
    for dof, angle in SWING.items():
        check(f'the {BOARD_OF[dof]} motor swings as animated', as_animated(travel, dof),
              f'{travel[dof]:.2f} rad, animated {2 * angle:.2f}')

    expression.call('setLEDColor', [0.2, 0.6, 1.0])
    expression.drain(2 * scale)
    led = services.bridge_state()['boards']['pelvis']['led']
    check('the light ring takes the colour set through the expression service',
          all(abs(a - b) < 0.05 for a, b in zip(led, [0.2, 0.6, 1.0])), [round(v, 2) for v in led])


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
    if running:
        same_clock(machine, Bridge(machine))
    else:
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
    _, out = machine.execute('cut -d" " -f1 /proc/uptime')
    numbers['all_services_robot_time_s'] = round(float(out or 0))
    print(f"info  the robot's own clock says {numbers['all_services_robot_time_s']} s since boot")

    state = services.bridge_state()
    boards = state['boards']
    check('all three motor boards are being polled and stream their state',
          all(board['streaming'] for board in boards.values()), list(boards))
    # A bridge that was already running has counted since it started: only what it rejects
    # from here on is this check's.
    before = rejected(state['ports']) if running else {name: (0, 0) for name in state['ports']}
    power = services.stream(8282, '/power')
    check('the body service sees wall power and a charged battery',
          power['source'] == 'EXTERNAL' and power['battery']['capacity'] > 2, power)

    led = boards['pelvis']['led']  # the light ring's colour now, to put back
    expression = services.Expression()
    try:
        move_and_light(machine, expression)
    finally:
        try:
            expression.call('setLEDColor', led)
        except (OSError, RuntimeError, TimeoutError, ValueError):
            pass  # the service has gone: nothing to put back through
        expression.close()
    after = rejected(services.bridge_state()['ports'])
    check('no frame from the body service was rejected', after == before,
          {name: {'dropped': after[name][0] - before[name][0], 'unknown': after[name][1] - before[name][1]}
           for name in after})

    numbers['robot_cpu_idle_percent'] = idle_percent(machine)
    print(f"info  the robot's processors are {numbers['robot_cpu_idle_percent']}% idle at rest")

    print('numbers', json.dumps(numbers))
    checks.finish(machine.run / 'p1-services.json', profile=machine.profile['name'], numbers=numbers,
                  registered=names)


if __name__ == '__main__':
    main()
