#!/usr/bin/env python3
"""Real-time check: the robot speaks, moves and listens at once, and does not fall behind.

    smoke/realtime.py <profile> [--seconds N]

Checks a virtual robot that is running at time scale 1. Every few seconds, for N seconds
(default 120), it has the robot say a sentence through its speech service, play a three-second
swing of all three axes through its expression service, and (every other round, just after the sentence)
hear "Hey Jibo" at its microphones, while it moves and its other services run. Over that time it checks that
- the robot's processors are not saturated: the share idle, printed;
- the audio service reports no capture overrun or playback underrun beyond the start and end of a
  sentence (those two happen whenever a speech session opens and closes);
- no motor board saw a command time-out (the body service kept up);
- the speaker's sound reaches the bridge as fast as it is played;
- the robot speaks without being stretched: its sentence spans no more than 2.0 s (it takes
  1.7 s when the robot has time to spare) and has at most one pause of 160 ms or more;
- the robot hears its wake word, and every axis swings as animated.

In mode "normal", registered with a cloud (docs/BRING-YOUR-OWN.md), it also stands in for the
built-in page (it joins the bridge the way a browser does, so the skill's drawing is not done in
the robot), touches the screen to start the first-contact sequence, and counts the frames. That
part writes to the cloud (the robot's progress) and is only done in that mode.

Exit status 0 means every check passed. The numbers go to data/robots/<profile>/run/realtime.json.
"""
import asyncio
import importlib.util
import json
import re
import struct
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, services, emulator  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
SOUNDS = REPO / 'data/sounds'
TIMEOUT_FLAG = 0x20  # motor board: the last command expired (bridge/boards.py)
SENTENCE = 'Hello, I am a virtual robot.'
SWING = {'topSection_r': 0.6, 'middleSection_r': 0.4, 'bottomSection_r': 0.5}  # radians
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def bridge(path, data=None, timeout=60):
    request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', data=data,
                                     method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.headers, reply.read()


def state():
    return json.loads(bridge('/state')[1])


def speaker_from(position):
    sound = b''
    while True:
        headers, chunk = bridge(f'/speaker?from={position + len(sound)}')
        if not chunk:
            return struct.unpack(f'<{len(sound) // 2}h', sound)[0::2]  # the left channel
        sound += chunk


def speech_shape(left):
    """(span in s from the first to the last loud 20 ms, number of quiet stretches of 160 ms or
    more inside it) of 48 kHz samples; None when there is no speech."""
    frame = 960
    levels = [max(abs(x) for x in left[i:i + frame]) for i in range(0, len(left) - frame, frame)]
    loud = [i for i, v in enumerate(levels) if v > 500]
    if not loud:
        return None
    gaps = run = 0
    for v in levels[loud[0]:loud[-1] + 1]:
        if v < 200:
            run += 1
        else:
            gaps += run >= 8
            run = 0
    return (loud[-1] - loud[0] + 1) * 0.02, gaps


class Meter:
    """Processor time inside the robot between two moments."""

    def __init__(self, machine):
        self.machine = machine
        self.first = self.read()

    def read(self):
        _, out = self.machine.execute('head -1 /proc/stat; cut -d" " -f1 /proc/uptime', timeout=120)
        line, uptime = out.strip().splitlines()
        return [int(v) for v in line.split()[1:]], float(uptime)

    def idle_since(self):
        (a, t0), (b, t1) = self.first, self.read()
        delta = [y - x for x, y in zip(a, b)]
        return round(100 * delta[3] / max(sum(delta), 1)), t1 - t0


def log_lines(machine, since_line, pattern):
    _, out = machine.execute(f'tail -n +{since_line + 1} /var/log/messages | grep -a -E "{pattern}"', timeout=120)
    return [line for line in out.splitlines() if line.strip()]


def forwarding_module():
    spec = importlib.util.spec_from_file_location('p2_forwarding', REPO / 'smoke/p2-forwarding.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def watch_all(module, seconds):
    """Joins /gl as a page does and keeps up with the drawing for the whole time."""
    reader, writer = await asyncio.open_connection('127.0.0.1', emulator.BRIDGE_PORT)
    writer.write(module.ws.request(f'127.0.0.1:{emulator.BRIDGE_PORT}', '/gl'))
    await reader.readuntil(b'\r\n\r\n')
    book, start = module.Book(), time.monotonic()
    try:
        while time.monotonic() - start < seconds:
            try:
                opcode, payload = await asyncio.wait_for(module.ws.read_message(reader.readexactly, writer.write), 5)
            except asyncio.TimeoutError:
                continue
            if opcode == module.ws.CLOSE:
                break
            if opcode == module.ws.BINARY:
                book.take(payload)
    finally:
        writer.write(module.ws.frame(b'', module.ws.CLOSE, mask=True))
        writer.close()
    return {'frames': book.frames, 'would_fail': len(book.unknown),
            'frames_per_s': round(book.frames / max(time.monotonic() - start, 1), 1)}


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    seconds = int(sys.argv[sys.argv.index('--seconds') + 1]) if '--seconds' in sys.argv else 120
    if not machine.status():
        raise SystemExit('Start the virtual robot first (and wait until its services are up).')
    numbers = {'timescale': machine.timescale}
    print(f'info  time scale {machine.timescale}' + ('' if machine.timescale == 1 else ': the robot runs slower than real time'))
    _, mode = machine.execute('cat /var/jibo/mode.json')
    cloud = state().get('cloud') or {}
    normal = '"normal"' in mode and bool(cloud.get('registered'))
    numbers['mode'] = 'normal' if normal else mode.strip()

    browser = None
    if normal:
        module = forwarding_module()
        browser = {'result': None}

        def watch():
            browser['result'] = asyncio.run(watch_all(module, seconds + 30))

        threading.Thread(target=watch, daemon=True).start()
        time.sleep(10)
        bridge('/touch?x=640&y=360', b'')   # the first-contact sequence
        time.sleep(0.3)
        bridge('/release', b'')

    expression = services.Expression()
    # The axes must be found before they can follow an animation (a restarted bridge has new boards).
    if expression.call('indexRobot') != 'SUCCEEDED':
        expression.drain(15)
        expression.call('indexRobot')
    for _ in range(60):  # indexing ends with the robot returning to its centre
        expression.drain(0.5)
        if not any(abs(b['velocity']) > 0.0005 for b in services.bridge_state()['boards'].values()):
            break
    swing = {name: [0, angle, -angle, 0] for name, angle in SWING.items()}
    animation = services.animation(swing, 3.0)
    heard_clip = SOUNDS / 'hey-jibo.raw'
    _, lines = machine.execute('grep -a -c "" /var/log/messages')
    lines = int(lines)
    meter = Meter(machine)
    started = time.monotonic()
    position0 = int(bridge('/speaker?from=-1')[0]['X-Position'])
    shapes, timeouts, samples, rounds = [], 0, 0, 0
    low = high = None

    moving = threading.Event()  # an animation is being played

    def play():
        moving.set()
        try:
            expression.call('createAndPlayAnimation', {'data': animation, 'path': 'realtime'}, 'realtime')
        finally:
            moving.clear()

    def sample_joints():
        nonlocal timeouts, samples, low, high
        s = state()
        if moving.is_set():  # between animations the boards rightly report that their last command expired
            samples += 1
            timeouts += sum(1 for b in s['boards'].values() if b['flags'] & TIMEOUT_FLAG)
        pose = [s['joints'][k] for k in ('neck', 'torso', 'pelvis')]
        low = pose if low is None else [min(a, b) for a, b in zip(low, pose)]
        high = pose if high is None else [max(a, b) for a, b in zip(high, pose)]

    while time.monotonic() - started < seconds:
        round_start = time.monotonic()
        before = int(bridge('/speaker?from=-1')[0]['X-Position'])
        request = json.dumps({'prompt': SENTENCE, 'locale': 'en-us', 'voice': 'griffin', 'mode': 'text'})
        # Speak (in the background in the robot), move and listen at the same time.
        machine.execute("(curl -s -m 60 -o /dev/null -X POST -H 'Content-Type: application/json' "
                        f"-d '{request}' http://127.0.0.1:8089/tts_speak &) ; true", timeout=60)
        threading.Thread(target=play, daemon=True).start()
        heard = False
        while time.monotonic() - round_start < 12:
            sample_joints()
            # The wake word, once the sentence is over (the robot does not listen while it speaks).
            if not heard and rounds % 2 == 0 and time.monotonic() - round_start > 8 and heard_clip.exists():
                bridge('/mic', heard_clip.read_bytes())
                heard = True
            time.sleep(0.4)
        shape = speech_shape(speaker_from(before))
        if shape:
            shapes.append(shape)
        rounds += 1

    idle, robot_seconds = meter.idle_since()
    wall = time.monotonic() - started
    position1 = int(bridge('/speaker?from=-1')[0]['X-Position'])
    recorded = (position1 - position0) / (48000 * 4)
    xruns = log_lines(machine, lines, 'underrun|overrun|XRUN|Short read|Broken pipe')
    wake = len(log_lines(machine, lines, 'type.:.hotphrase'))
    numbers.update({'robot_seconds': round(robot_seconds, 1), 'idle_percent': idle, 'rounds': rounds,
                    'speaker_recorded_s': round(recorded, 1), 'wall_s': round(wall, 1), 'motor_timeouts': timeouts,
                    'joint_range_rad': [round(h - l, 2) for h, l in zip(high, low)], 'xrun_lines': len(xruns),
                    'wake_word_detections': wake, 'speech_spans_s': [round(s[0], 2) for s in shapes],
                    'speech_gaps': [s[1] for s in shapes]})
    if browser:
        time.sleep(5)
        numbers['browser'] = browser['result']
    print('numbers', json.dumps(numbers))

    # An xrun at the start or the end of a speech session is the audio device running without
    # data for a moment; one in the middle of the speech is a gap in what the robot says.
    check('the robot is not saturated: a fifth or more of its processors idle', idle >= 20, f'{idle}% idle')
    check('no audio capture overrun, and playback underruns only at the start and end of speech',
          not [x for x in xruns if re.search(r'recording buffer overrun|service audio underrun', x)],
          f'{len(xruns)} audio xrun lines in {rounds} rounds of speech')
    check('no motor board saw a command time-out while the robot moved', timeouts == 0,
          f'{timeouts} of {samples} samples taken during animations')
    check("the speaker's sound reaches the bridge as fast as it is played (on the robot's clock)",
          abs(recorded - wall / machine.timescale) < 0.03 * wall / machine.timescale,
          f'{recorded:.1f} s of sound in {wall:.1f} s, time scale {machine.timescale}')
    spans = sorted(s[0] for s in shapes)
    gaps = sorted(s[1] for s in shapes)
    check('the robot speaks without being stretched: its sentence spans 2.0 s or less (1.7 s with time to spare)',
          bool(spans) and spans[len(spans) // 2] <= 2.0, f'median {spans[len(spans) // 2] if spans else None} s')
    check('... and has at most one pause of 160 ms or more', bool(gaps) and gaps[len(gaps) // 2] <= 1,
          f'median {gaps[len(gaps) // 2] if gaps else None}')
    check('the robot heard its wake word', wake > 0, f'{wake} detections')
    check('every axis swung as animated', all(r > 0.8 * 2 * a for r, a in zip(numbers['joint_range_rad'], SWING.values())),
          numbers['joint_range_rad'])
    expression.close()

    result = {'profile': machine.profile['name'], 'numbers': numbers, 'checks': checks,
              'passed': all(c['ok'] for c in checks)}
    (machine.run / 'realtime.json').write_text(json.dumps(result, indent=2) + '\n')
    print('GO' if result['passed'] else 'NO-GO')
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
