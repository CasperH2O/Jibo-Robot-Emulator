#!/usr/bin/env python3
"""Handling check: the robot's own body service notices being turned, tipped, dropped, touched
on the head and taken off its charger.

    smoke/handling.py <profile>

Checks a virtual robot that is running with every service started. Through the bridge it turns
the whole robot, tips it, lets it fall, touches each pad on its head, takes it off its charger
with a half-full battery and takes the battery out, and reads what the robot's body service
reports each time: the turning rate and the "up" direction of its inertial sensor, its motion
lockout, its touch pads and its power source. It leaves the robot upright, on its charger, with
a full battery and no pad touched, also when it fails or is interrupted.

Exit status 0 means every check passed. The numbers go to data/robots/<profile>/run/handling.json.
"""
import json
import math
import threading
import time

from common import Bridge, Checks, arguments, index_robot, robot, same_clock, wait_for
from robotemu import services, emulator
from robotemu.ws import WebSocket

NOT_UPRIGHT, FALLING, NO_BATTERY = 2, 4, 1  # the body service's lockout bits, as seen in each case
checks = Checks()
check = checks.check


class NoReports(Exception):
    """The body service sent nothing on one of its streams for as long as it was watched."""


def watch(seconds):
    """The body service's inertial and axis reports over some of our seconds, as two lists."""
    end = time.monotonic() + seconds

    def collect(path, into):
        with WebSocket(services.HOST, emulator.host_port(8282), path, 30) as stream:
            while time.monotonic() < end:
                into.append(stream.receive_json())

    inertial, axes = [], []
    readers = [threading.Thread(target=collect, args=reader, daemon=True)
               for reader in (('/imu', inertial), ('/axis_state', axes))]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(seconds + 40)
    if not inertial or not axes:
        raise NoReports('no inertial reports' if not inertial else 'no axis reports')
    return inertial, axes


def median(values):
    return sorted(values)[len(values) // 2]


def rounded(vector):
    return [round(value, 2) for value in vector]


def as_it_should_be(post):
    """Upright and still, on its charger with a full battery, no pad on its head touched."""
    post('/tilt?roll=0&pitch=0&yaw=0&seconds=0')
    post('/battery?docked=1&level=1&present=1')
    for pad in range(6):
        post(f'/pad?index={pad}&down=0')


def handle(machine, post, expression, numbers):
    """Everything that is done to the robot, and what its body service made of it."""
    scale = machine.timescale
    inertial, axes = watch(2 * scale)
    up = inertial[-1]['up']
    check('standing still, the sensor says up is up and nothing is locked out',
          up[2] > 0.99 and axes[-1]['lockout'] == 0, f"up {rounded(up)}, lockout {axes[-1]['lockout']}")

    # Turned by hand, a quarter turn in one second: the gyroscope's reading, in the robot's axes.
    post('/tilt?yaw=90&seconds=1')
    inertial, _ = watch(1.0 * scale)
    turning = [m['gyro'] for m in inertial if abs(m['gyro'][2]) > 0.3]
    rate = median([g[2] for g in turning]) if turning else 0.0
    off_axis = max((max(abs(g[0]), abs(g[1])) for g in turning), default=0.0)
    numbers['turn_rate_rad_s'] = round(rate, 3)
    check('turned a quarter turn in a second, the body service reports that turning rate about "up"',
          abs(rate - math.pi / 2) < 0.2 and off_axis < 0.2, f'{rate:.2f} rad/s about up, {off_axis:.2f} beside it')
    inertial, _ = watch(3.0 * scale)
    check('... and that the robot is being moved', any(m['moving'] for m in inertial))
    post('/tilt?yaw=0&seconds=1')
    expression.drain(4 * scale)

    # The head turning by itself also turns the sensor; the body service takes its own motion
    # out again, so what it reports stays near zero (but for a sample where the head's speed
    # jumps: the sensor's reading reaches the robot a few hundredths of a second after the
    # motor board's).
    swing = services.animation({'topSection_r': [0, 0.6, -0.6, 0]}, 3.0)
    expression.call('createAndPlayAnimation', {'data': swing, 'path': 'handling-smoke'}, 'handling-smoke')
    inertial, _ = watch(4.0 * scale)
    turning = [m for m in inertial if math.hypot(*m['raw_gyro']) > 0.3]
    raw = median([math.hypot(*m['raw_gyro']) for m in turning]) if turning else 0.0
    left = median([math.hypot(*m['gyro']) for m in turning]) if turning else 0.0
    numbers['head_turn_raw_rad_s'], numbers['head_turn_reported_rad_s'] = round(raw, 3), round(left, 3)
    check('while the head turns, the sensor turns with it and the body service reports the robot still',
          len(turning) > 20 and left < 0.2 * raw, f'sensor {raw:.2f} rad/s, reported {left:.2f} (medians)')
    expression.drain(3 * scale)

    # Tipped sideways: a little, then too far, then back.
    post('/tilt?roll=30&seconds=1')
    inertial, axes = watch(3.0 * scale)
    up = inertial[-1]['up']
    check('tipped 30 degrees sideways, "up" leans 30 degrees and the robot may still move',
          abs(up[1] - 0.5) < 0.05 and abs(up[2] - 0.866) < 0.05 and axes[-1]['lockout'] == 0,
          f"up {rounded(up)}, lockout {axes[-1]['lockout']}")
    post('/tilt?roll=60&seconds=1')
    _, axes = watch(3.0 * scale)
    check('tipped 60 degrees, the body service locks motion out as not upright',
          axes[-1]['lockout'] & NOT_UPRIGHT, axes[-1]['lockout'])
    post('/tilt?roll=0&seconds=1')
    _, axes = watch(4.0 * scale)
    check('upright again, the lockout ends', axes[-1]['lockout'] == 0, axes[-1]['lockout'])

    # In free fall the sensor measures nothing.
    post('/push?z=-1&seconds=1.5')
    _, axes = watch(1.5 * scale)
    check('in free fall, the body service locks motion out as falling',
          any(a['lockout'] & FALLING for a in axes), sorted({a['lockout'] for a in axes}))
    _, axes = watch(4.0 * scale)
    check('at rest again, the lockout ends', axes[-1]['lockout'] == 0, axes[-1]['lockout'])

    # Each pad on the head, by the body service's own numbering.
    seen = []
    for pad in range(6):
        post(f'/pad?index={pad}&down=1')
        time.sleep(1.5 * scale)
        seen.append(services.stream(8282, '/touch')['pad_state'])
        post(f'/pad?index={pad}&down=0')
    check('each of the six head pads is felt, and only that one',
          all(state == [index == pad for index in range(6)] for pad, state in enumerate(seen)),
          [''.join('x' if touched else '.' for touched in state) for state in seen])

    power_and_battery(scale, post, numbers)


def power_and_battery(scale, post, numbers):
    """Off the charger with a half-full battery, back on, and without a battery."""
    last = {}  # the latest answer of the body service, for the line that reports it

    def share(power):
        return power['battery']['capacity'] / power['battery']['max_capacity']

    def on_battery():
        last['power'] = power = services.stream(8282, '/power', messages=1)
        level = services.bridge_state()['boards']['pelvis']['battery']['level']  # it runs down meanwhile
        # About half by the robot's own count, and what the emulated battery holds by now.
        return power['source'] == 'BATTERY' and abs(share(power) - level) < 0.04 and 0.4 <= share(power) <= 0.55

    post('/battery?docked=0&level=0.5')
    ok = wait_for(on_battery, 90 * scale, 3)
    power = last['power']
    numbers['half_full_reported'] = round(share(power), 3)
    check('off its charger with a half-full battery, the body service reports battery power and about half',
          ok, f"{power['source']}, {power['vsys']:.2f} V, {numbers['half_full_reported']:.0%}")
    post('/battery?docked=1')

    def charging():
        last['power'] = power = services.stream(8282, '/power', messages=1)
        return power['source'] == 'EXTERNAL' and power['battery']['charge_rate'] >= 0.1

    ok = wait_for(charging, 20 * scale, 2)
    power = last['power']
    check('back on its charger, it reports external power and a charging current',
          ok, f"{power['source']}, {power['battery']['charge_rate']:.2f} A")

    def lockout(wanted):
        last['lockout'] = services.stream(8282, '/axis_state', messages=1)['lockout']
        return wanted(last['lockout'])

    # Without a battery the robot may not move.
    post('/battery?present=0')
    ok = wait_for(lambda: lockout(lambda value: value & NO_BATTERY), 10 * scale, 1)
    check('with the battery taken out, the body service locks motion out', ok, last['lockout'])
    post('/battery?present=1&level=1')
    ok = wait_for(lambda: lockout(lambda value: value == 0), 10 * scale, 1)
    check('with the battery back, the lockout ends', ok, last['lockout'])


def main():
    _, machine = robot(arguments(__doc__))
    scale = machine.timescale
    if not machine.status() or not services.STARTED <= set(services.registry() or []):
        raise SystemExit('The virtual robot must be running with every service started.')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    numbers = {'timescale': scale}

    def post(path):
        return bridge.json(path, b'', timeout=5)

    expression = services.Expression()
    try:
        # The body service says which way is up only for a robot that knows where its axes are.
        if not all(board['indexed'] for board in services.bridge_state()['boards'].values()):
            result = index_robot(expression, scale)
            check('the expression service indexes the robot', result == 'SUCCEEDED', result)
        as_it_should_be(post)
        expression.drain(8 * scale)
        handle(machine, post, expression, numbers)
    except NoReports as error:
        check('the body service keeps reporting while the robot is handled', False, error)
    finally:
        try:
            as_it_should_be(post)
        except OSError as error:
            print(f'info  the robot could not be put back upright, on its charger and untouched: {error}', flush=True)
        expression.close()

    print('numbers', json.dumps(numbers))
    checks.finish(machine.run / 'handling.json', profile=machine.profile['name'], numbers=numbers)


if __name__ == '__main__':
    main()
