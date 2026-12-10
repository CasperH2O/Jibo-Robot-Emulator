#!/usr/bin/env python3
"""Real-time check: the robot speaks, moves and listens at once, and does not fall behind.

    smoke/realtime.py <profile> [--seconds N] [--first-contact]

Checks a running virtual robot at its time scale; at 1 this is the real-time check. Every
twelve seconds (longer at a time scale above 2, where the swing would not fit), for N seconds
(default 120), it has the robot say a sentence through its speech service, play a three-second
swing of all three axes through its expression service, and (every other round, just after the
sentence) hear "Hey Jibo" at its microphones, while it moves and its other services run. Over
that time it checks that
- the robot's processors are not saturated: the share idle, printed;
- the audio service reports no capture overrun or playback underrun beyond the start and end of a
  sentence (those two happen whenever a speech session opens and closes);
- no motor board reports a command time-out (the body service kept up) in the samples taken
  while it follows an animation: about five a second, from a board's first command of an
  animation on (a time-out shorter than the time between two samples can go unseen);
- the speaker's sound reaches the bridge as fast as it is played;
- the robot speaks without being stretched: the median of its sentences spans no more than 2.0 s
  (a sentence takes 1.7 s when the robot has time to spare) and has at most one pause of 160 ms
  or more; the longest sentence and the most pauses are reported with them;
- the robot hears its wake word every time, and every axis swings as animated every time.

The wake word is the robot's own voice saying it. The first run has the robot say it and keeps
the recording under data/sounds/, on this machine only.

In mode "normal", registered with a cloud (docs/BRING-YOUR-OWN.md), it also stands in for the
built-in page (it joins the bridge the way a browser does, so the skill's drawing is not done in
the robot) and checks the frames it is sent. With --first-contact it then touches the screen to
start the first-contact sequence. That writes to the cloud (the robot's progress), so it is
done only when asked for.

Exit status 0 means every check passed. The numbers go to data/robots/<profile>/run/realtime.json.
"""
import asyncio
import json
import re
import threading
import time

from common import (BOARD_OF, SENTENCE, SWING, SWING_SECONDS, Book, Bridge, Checks, arguments, as_animated,
                    follow_drawing, idle_share, index_robot, processor_times, robot, same_clock, settle,
                    speech_curl, swing_animation, travelled, wake_word)
from robotemu import services

ROUND = 12  # seconds of ours: a sentence, a swing and, every other time, the wake word
LISTEN = 8  # seconds of ours into a round at which the wake word is sent
TIMEOUT_FLAG = 0x20  # motor board: the last command expired (bridge/boards.py)
SAMPLE = 0.2  # seconds of ours between two looks at the boards: neither end of a swing is missed
# Seconds of the robot's time left out at each end of an animation: its first command is still
# on its way when the expression service accepts it, and after the last one the boards rightly
# report that it expired.
EDGE = 0.3
checks = Checks()
check = checks.check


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


def median(values):
    return sorted(values)[len(values) // 2]


class Meter:
    """Processor time inside the robot between two moments."""

    def __init__(self, machine):
        self.machine = machine
        self.first = self.read()

    def read(self):
        _, out = self.machine.execute('head -1 /proc/stat; cut -d" " -f1 /proc/uptime', timeout=120)
        line, uptime = out.strip().splitlines()
        return processor_times(line), float(uptime)

    def idle_since(self):
        (a, t0), (b, t1) = self.first, self.read()
        return idle_share(a, b), t1 - t0


class Motion:
    """Plays the test animation, and keeps what the emulated motor boards did meanwhile."""

    def __init__(self, bridge, expression, scale):
        self.bridge, self.expression, self.scale = bridge, expression, scale
        self.animation = swing_animation()
        self.window = None      # (from, to) on our clock: the boards are following an animation
        self.commanded = set()  # the boards that have had a command of that animation
        self.samples = self.timeout_samples = self.timeout_reports = 0
        self.turns = []         # this round's samples of where the motors are
        self.swings = []        # for each round over: how far each axis went
        self.low = self.high = None  # the joint angles' extremes over the whole run
        self.wanted, self.over, self.error = threading.Event(), threading.Event(), None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        """The one reader of the expression service's connection: plays an animation when asked,
        and reads the service's events in between (some seventy a second), so that they do
        not pile up in the robot."""
        try:
            while not self.over.is_set():
                if not self.wanted.is_set():
                    self.expression.drain(0.1)
                    continue
                self.wanted.clear()
                self.window, self.commanded = None, set()
                self.expression.call('createAndPlayAnimation', {'data': self.animation, 'path': 'realtime'}, 'realtime')
                accepted = time.monotonic()
                self.window = (accepted + EDGE * self.scale, accepted + (SWING_SECONDS - EDGE) * self.scale)
        except Exception as error:  # what ended it is a result of the check, not a crash of ours
            self.error = error

    def play(self):
        """Ask for one animation; its window opens when the expression service accepts it."""
        self.wanted.set()

    def stop(self):
        self.over.set()
        self.thread.join(30)

    def sample(self):
        state, now = self.bridge.state(), time.monotonic()
        boards = state['boards']
        self.turns.append({name: board['turns'] for name, board in boards.items()})
        pose = [state['joints'][name] for name in ('neck', 'torso', 'pelvis')]
        self.low = pose if self.low is None else [min(a, b) for a, b in zip(self.low, pose)]
        self.high = pose if self.high is None else [max(a, b) for a, b in zip(self.high, pose)]
        window = self.window
        if not window or not window[0] <= now < window[1]:
            return
        # Until its first command of this animation a board still reports the end of the one
        # before, rightly; from then on an expired command is the body service being late.
        self.samples += 1
        expired = {name for name, board in boards.items() if board['flags'] & TIMEOUT_FLAG}
        late = expired & self.commanded
        self.commanded |= set(boards) - expired
        self.timeout_reports += len(late)
        self.timeout_samples += bool(late)

    def end_round(self):
        self.swings.append(travelled(self.turns))
        self.turns = []


class StandIn:
    """Stands in for the built-in page: joins the bridge as a browser does and keeps up with
    the drawing until told to leave."""

    def __init__(self):
        self.book, self.leave, self.error = Book(), threading.Event(), None
        self.joined = self.left = time.monotonic()
        self.thread = threading.Thread(target=self._follow, daemon=True)
        self.thread.start()

    def _follow(self):
        try:
            asyncio.run(follow_drawing(self.book, lambda: not self.leave.is_set()))
        except Exception as error:  # whatever ended it is a result of the check, not a crash of ours
            self.error = error
        self.left = time.monotonic()

    def result(self):
        """Leave, and say what was drawn: frames, and the calls that would have failed."""
        self.leave.set()
        self.thread.join(30)
        return {'frames': self.book.frames, 'would_fail': len(self.book.unknown),
                'frames_per_s': round(self.book.frames / max(self.left - self.joined, 1), 1),
                'error': repr(self.error) if self.error else None}


def rounds_of(machine, bridge, motion, clip, seconds):
    """Speak, move and listen for `seconds`; returns (the shape of each sentence heard, rounds,
    wake words sent)."""
    shapes, rounds, sent = [], 0, 0
    # A round is as long at time scales 1 and 2. At a slower one the swing (three of the
    # robot's seconds) and the sentence would not fit in it, so the round stretches with them.
    length = max(ROUND, (SWING_SECONDS + 1) * machine.timescale)
    listen_at = max(LISTEN, 3 * machine.timescale)
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        round_start = time.monotonic()
        before = bridge.speaker_position()
        # Speak (in the background in the robot), move and listen at the same time. The
        # sentence's command keeps none of ours open: the bridge would wait for it to end.
        machine.execute(f'({speech_curl(SENTENCE)} >/dev/null 2>&1 &) ; true', timeout=60)
        motion.play()
        listen = rounds % 2 == 0
        while time.monotonic() - round_start < length:
            motion.sample()
            # The wake word, once the sentence is over (the robot does not listen while it speaks).
            if listen and time.monotonic() - round_start > listen_at:
                bridge.request('/mic', clip)
                sent, listen = sent + 1, False
            time.sleep(SAMPLE)
        motion.end_round()
        shape = speech_shape(bridge.speaker_since(before)[0::2])  # the left channel
        if shape:
            shapes.append(shape)
        rounds += 1
    return shapes, rounds, sent


def main():
    parser = arguments(__doc__)
    parser.add_argument('--seconds', type=int, default=120, help='how long to keep the robot busy (120)')
    parser.add_argument('--first-contact', action='store_true',
                        help='in mode "normal": touch the screen to start first contact, which the robot '
                             'records in its cloud')
    args, machine = robot(parser)
    if not machine.status():
        raise SystemExit('Start the virtual robot first (and wait until its services are up).')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    numbers = {'timescale': machine.timescale}
    print(f'info  time scale {machine.timescale}' + ('' if machine.timescale == 1 else ': the robot runs slower than real time'))
    mode = machine.execute('/usr/bin/jibo-getmode')[1].strip()  # the mode it runs in, not the next start's
    normal = mode == 'normal' and bool((bridge.state().get('cloud') or {}).get('registered'))
    numbers['mode'] = mode
    if args.first_contact and not normal:
        raise SystemExit('--first-contact is for a robot in mode "normal" that is registered with a cloud.')
    clip = wake_word(machine, bridge)

    browser = None
    if normal:
        browser = StandIn()
        time.sleep(10)
        if args.first_contact:
            print("info  touching the screen to start first contact: the robot's progress is written to its cloud")
            bridge.touch(640, 360)
            time.sleep(0.3)
            bridge.release()

    expression = services.Expression()
    try:
        # The axes must be found before they can follow an animation (a restarted bridge has new boards).
        index_robot(expression, machine.timescale)
        settle(expression, machine.timescale)
        motion = Motion(bridge, expression, machine.timescale)
        mark = machine.log_mark()
        meter = Meter(machine)
        started = time.monotonic()
        position0 = bridge.speaker_position()
        shapes, rounds, sent = rounds_of(machine, bridge, motion, clip, args.seconds)
        idle, robot_seconds = meter.idle_since()
        wall = time.monotonic() - started
        recorded = (bridge.speaker_position() - position0) / (48000 * 4)
        motion.stop()
    finally:
        expression.close()
        if browser:
            numbers['browser'] = browser.result()
    xruns = machine.log_since(mark, 'underrun|overrun|XRUN|Short read|Broken pipe')
    wake = len(machine.log_since(mark, 'type.:.hotphrase'))
    swings = [[round(swing[dof], 2) for dof in SWING] for swing in motion.swings]
    numbers.update({'robot_seconds': round(robot_seconds, 1), 'idle_percent': idle, 'rounds': rounds,
                    'speaker_recorded_s': round(recorded, 1), 'wall_s': round(wall, 1),
                    # Board reports of an expired command, the samples they were in, and all
                    # samples taken while the boards followed an animation.
                    'motor_timeouts': motion.timeout_reports, 'motor_timeout_samples': motion.timeout_samples,
                    'motor_samples': motion.samples,
                    'joint_range_rad': [round(h - l, 2) for h, l in zip(motion.high, motion.low)],
                    'swings_rad': swings, 'xrun_lines': len(xruns),
                    'wake_word_detections': wake, 'wake_words_sent': sent,
                    'speech_spans_s': [round(s[0], 2) for s in shapes], 'speech_gaps': [s[1] for s in shapes]})
    print('numbers', json.dumps(numbers))

    # An xrun at the start or the end of a speech session is the audio device running without
    # data for a moment; one in the middle of the speech is a gap in what the robot says.
    check('the robot is not saturated: a fifth or more of its processors idle', idle >= 20, f'{idle}% idle')
    check('no audio capture overrun, and playback underruns only at the start and end of speech',
          not [x for x in xruns if re.search(r'recording buffer overrun|service audio underrun', x)],
          f'{len(xruns)} audio xrun lines in {rounds} rounds of speech')
    check('no motor board reported a command time-out in the samples taken while it followed an animation',
          motion.samples > 0 and motion.timeout_samples == 0,
          f'{motion.timeout_samples} of {motion.samples} samples had one, {motion.timeout_reports} board reports in all')
    check("the speaker's sound reaches the bridge as fast as it is played (on the robot's clock)",
          abs(recorded - wall / machine.timescale) < 0.03 * wall / machine.timescale,
          f'{recorded:.1f} s of sound in {wall:.1f} s, time scale {machine.timescale}')
    spans, gaps = [s[0] for s in shapes], [s[1] for s in shapes]
    check('the robot speaks without being stretched: the median span of its sentences is 2.0 s or less '
          '(1.7 s with time to spare)', bool(spans) and median(spans) <= 2.0,
          f'median {median(spans):.2f} s, longest {max(spans):.2f} s, {len(spans)} sentences in {rounds} rounds'
          if spans else 'no sentence was heard')
    check('... and the median number of pauses of 160 ms or more in a sentence is at most one',
          bool(gaps) and median(gaps) <= 1, f'median {median(gaps)}, most {max(gaps)}' if gaps else 'no sentence was heard')
    check('the robot heard its wake word every time it was sent', wake >= sent > 0, f'{wake} detections, {sent} sent')
    check('every axis swung as animated in every animation',
          bool(motion.swings) and not motion.error
          and all(as_animated(swing, dof) for swing in motion.swings for dof in SWING),
          f'the expression service: {motion.error!r}' if motion.error else ', '.join(f'{BOARD_OF[dof]} {min(swing[dof] for swing in motion.swings):.2f} to '
                    f'{max(swing[dof] for swing in motion.swings):.2f} rad (animated {2 * angle:.2f})'
                    for dof, angle in SWING.items()) if motion.swings else 'no animation was played')
    if browser:
        seen = numbers['browser']
        check('the stand-in for the built-in page was sent frames of the skill\'s drawing',
              seen['frames'] > 0 and not seen['error'],
              seen['error'] or f"{seen['frames']} frames, {seen['frames_per_s']} a second")
        check('... and every call in them refers to something it was told about', seen['would_fail'] == 0,
              f"{seen['would_fail']} would fail" + (f', first: {browser.book.unknown[0]}' if browser.book.unknown else ''))

    checks.finish(machine.run / 'realtime.json', profile=machine.profile['name'], numbers=numbers)


if __name__ == '__main__':
    main()
